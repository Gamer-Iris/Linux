######################################################################################################################################################
# ファイル   : credentials.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Resume password changes using a private baseline and durable phase records."""
import hashlib
import json
import re
import time

import yaml
from maintenance.optional_services import services
import apps
from security import credential_apps
from backup import backup_store
from game.minecraft import minecraft_initial as minecraft
from security.application_secrets import apply as apply_secrets
from core.automation_runtime import command; from core.automation_runtime import configure_diagnostics; from core.automation_runtime import private_write; from core.automation_runtime import privileged
from backup.backup_operations import new_run; from backup.backup_operations import run_backup
from core.operations_runtime import Quiesce; from core.operations_runtime import Remote
from security.ssh_keys import SetupError; from security.ssh_keys import with_values






ALLOWED = re.compile(r'(password|nodes\.(control_plane|workers|proxmox)\.\d+\.password|databases\.(root_password|database[1-3]\.password)|applications\.(navidrome)\.admin_password|app_secrets\.(monitoring\.grafana_admin_password|minecraft\.rcon_password_server[12])|argocd\.admin_password|smb\.password|backup\.smb_password)')


######################################################################################################################################################
# backup_authentication 関数
# OS認証も変更する場合だけ現在通るsudo認証を選び、SMBの新旧認証と分けて使う。
######################################################################################################################################################
def backup_authentication(before, after):
    passwords = [((item.get('nodes', {}).get('control_plane') or [{}])[0].get('password') or item.get('password')) for item in (before, after)]
    if passwords[0] == passwords[1]:
        return before
    for current in (after, before):
        try:
            privileged(current, ['true'], timeout=15)
            return current
        except SetupError:
            continue
    raise SetupError('共有の切替に使う現在のOS認証を確認できません')


######################################################################################################################################################
# reconnect_backup 関数
# 旧認証で退避済みの世代を新しい接続で読み、失敗時は旧認証へ戻す。
# @note   認証先そのもののパスワードは変更しない。旧認証でも接続できない場合は停止して知らせる。
######################################################################################################################################################
def reconnect_backup(before, after, state):
    uid = (state / 'cluster-uid').read_text().strip()
    run = (state / 'latest-full-backup').read_text().strip()
    if not re.fullmatch(backup_store.RUN_PATTERN, run):
        raise SetupError('退避した世代の記録が不正です')
    authentication = backup_authentication(before, after)
    previous = dict(authentication, backup=before['backup'])
    updated = dict(authentication, backup=after['backup'])
    try:
        backup_store.unmount_store(previous)
        folder = backup_store.mount_store(updated, uid, read_only=True)
        store = backup_store.Store(updated, state, folder)
        store.read(run, 'settings')
    except Exception as error:
        try:
            backup_store.unmount_store(updated)
            backup_store.mount_store(previous, uid, read_only=True)
        except Exception:
            raise SetupError('新旧どちらのバックアップ認証も確認できません。同じ設定と記録を保ち、共有の認証を復旧してください') from None
        raise SetupError('新しいバックアップ認証を確認できないため旧認証へ戻しました。同じ設定で再開してください') from error


######################################################################################################################################################
# leaves 関数
# 入れ子の辞書とリストを、項目パスから値への対応へ平坦化する。
# @param  value              : 比較する設定
# @param  prefix             : 再帰中の項目パス
# @return 値                  : 葉の項目パスと値の辞書
######################################################################################################################################################
def leaves(value, prefix=''):
    if isinstance(value, dict):
        return {path: item for key, child in value.items() for path, item in leaves(child, (prefix + '.' if prefix else '') + str(key)).items()}
    if isinstance(value, list):
        return {path: item for key, child in enumerate(value) for path, item in leaves(child, prefix + '.' + str(key)).items()}
    return {prefix: value}


######################################################################################################################################################
# changes 関数
# 新旧設定の差を求め、許可したパスワード項目と入力形式だけを通す。
# @param  before             : 変更前の設定
# @param  after              : 変更後の設定
# @return 値                  : 変更項目名の一覧。構成変更や不正な認証値はSetupError
######################################################################################################################################################
def changes(before, after):
    old, new = leaves(before), leaves(after)
    changed = sorted(key for key in old.keys() | new.keys() if old.get(key) != new.get(key))
    invalid = [key for key in changed if not ALLOWED.fullmatch(key)]
    if invalid:
        raise SetupError('パスワード変更と同時に変更できない項目: ' + ', '.join(invalid))
    for key in changed:
        if not isinstance(new.get(key), str) or len(new[key]) < 16 or any(char in new[key] for char in '\r\n\x00'):
            raise SetupError('16文字以上で改行を含まない新しいパスワードを記入してください: ' + key)
    return changed


######################################################################################################################################################
# os_password 関数
# 専用SSH鍵で接続し、現在通るsudo認証を探してOSユーザーのパスワードを変更・再確認する。
# @param  before             : 旧設定
# @param  after              : 新設定
# @param  name               : 対象ホスト名
# @return なし
# @note   変更済みの場合も新しい認証を使って再実行できる。
######################################################################################################################################################
def os_password(before, after, name):
    old, new = Remote(before), Remote(after)
    target = new.hosts[name]
    if old.hosts[name]['password'] == target['password']:
        return
    # SSHには検証済みの新しい鍵を使い、標準入力でsudoを確認する。
    selected = None
    for remote in (new, old):
        payload = remote.hosts[name]['password'].encode() + b'\n'
        script = with_values('[ "$(hostname -s)" = "$EXPECTED" ] || exit 41\nsudo -k -S -p "" true\n', EXPECTED=name)
        # bash -cの引数はコードだけにし、パスワードは標準入力だけで渡す。
        import shlex
        result = command(remote.base(name) + ['bash -c ' + shlex.quote(script)], data=payload, accepted=(0, 1))
        if result.returncode == 0:
            selected = remote
            break
    if selected is None:
        raise SetupError('変更前後のsudo認証を確認できません: ' + name)
    selected.run(name, with_values('printf "%s:%s\\n" "$USER_NAME" "$NEW_PASSWORD" | chpasswd\n', USER_NAME=target['user'], NEW_PASSWORD=target['password']))
    script = with_values('[ "$(hostname -s)" = "$EXPECTED" ] || exit 41\nsudo -k -S -p "" true\n', EXPECTED=name)
    import shlex
    command(new.base(name) + ['bash -c ' + shlex.quote(script)], data=target['password'].encode() + b'\n')


######################################################################################################################################################
# distribute 関数
# 管理VMへ設定原本を置き、それ以外には台別の通知設定だけを配る。
# @param  settings           : 配布先と認証の設定
# @param  content            : コメントを保つ設定原本のバイト列
# @return なし
# @note   各ファイルは所有者限定で置換する。
######################################################################################################################################################
def distribute(settings, content):
    from core.settings_scope import for_host
    remote = Remote(settings)
    for name in sorted(remote.hosts, key=lambda value: value == 'ubuntu-101'):
        # 古い認証情報の写しは残さず、原子的な書込みでコメントも保つ。
        script = with_values(
            r'''set -euo pipefail
umask 077
[ "$(hostname -s)" = "$EXPECTED" ]
python3 -c 'import os,pathlib,sys,tempfile
p=pathlib.Path.home()/"Linux/platforms/settings/settings_secret.yml"
assert p.parent.is_dir() and not p.is_symlink()
fd,candidate=tempfile.mkstemp(dir=p.parent,prefix=".settings-")
with os.fdopen(fd,"wb") as f: f.write(sys.stdin.buffer.read()); f.flush(); os.fsync(f.fileno())
os.replace(candidate,p)
os.chmod(p,0o600)'
''', EXPECTED=name
        )
        import shlex
        scoped = content if name == 'ubuntu-101' else yaml.safe_dump(for_host(settings, name), allow_unicode=True).encode()
        command(remote.base(name) + ['bash -c ' + shlex.quote(script)], data=scoped)


######################################################################################################################################################
# rotate_steps 関数
# 旧設定のfull退避後、公開を閉じてアプリ・DB・OS認証を段階的に変更し、完了原本を更新する。
# @param  settings           : 新しい設定
# @param  state              : 旧原本と中断記録の保存先
# @return なし
# @note   中断後に新旧設定が変わった場合は再開を拒否する。
######################################################################################################################################################
def rotate_steps(settings, state):
    baseline = state / 'current-settings.yml'
    if not baseline.is_file() or baseline.is_symlink():
        raise SetupError('初期設定完了時の設定の記録がありません')
    previous_content, content = baseline.read_bytes(), apps.SETTINGS.read_bytes()
    before = yaml.safe_load(previous_content)
    changed = changes(before, settings)
    if not changed:
        pending = state / 'credentials-pending.json'
        completed = state / 'credentials-complete.json'
        if pending.exists() and completed.exists() and json.loads(completed.read_text()) == json.loads(pending.read_text()):
            pending.unlink()
        print('変更されたパスワードはありません', flush=True)
        return
    configure_diagnostics({'before': before, 'after': settings}, state / 'logs')
    errors = apps.validate_app_settings(settings)
    if errors:
        raise SetupError('設定を確認してください: ' + ', '.join(errors))
    pending = state / 'credentials-pending.json'
    expected = hashlib.sha256(content).hexdigest()
    if pending.exists():
        plan = json.loads(pending.read_text())
        if plan['settings_sha256'] != expected or plan['before_sha256'] != hashlib.sha256(previous_content).hexdigest():
            raise SetupError('中断後に設定が変わっています。変更を始めた設定に戻してください')
    else:
        from core.operations_runtime import operation_origin
        plan = {'run': new_run(), 'origin': operation_origin(settings), 'settings_sha256': expected, 'before_sha256': hashlib.sha256(previous_content).hexdigest(), 'complete': []}
        private_write(pending, json.dumps(plan))

    ##################################################################################################################################################
    # step 関数
    # 成功した変更だけを記録し、再実行では完了済みの段階を繰り返さない。
    # @param  name               : 段階名
    # @param  action             : その段階の処理
    # @return なし
    # @note   失敗した段階は完了一覧へ入れない。
    ##################################################################################################################################################
    def step(name, action):
        if name not in plan['complete']:
            action()
            plan['complete'].append(name)
            private_write(pending, json.dumps(plan))
    step('backup', lambda: run_backup(before, state, full=True, settings_content=previous_content))
    if 'backup.smb_password' in changed:
        step('backup-authentication', lambda: reconnect_backup(before, settings, state))
    work = state / 'operations' / plan['run']
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    quiet = Quiesce(settings, work, plan['run'], 'credentials')
    if 'resume' not in plan['complete']:
        quiet.acquire()
        for item in quiet.saved['workloads']:
            if item['namespace'] == 'cloudflare':
                quiet.check_uid(item['kind'], item['name'], item['namespace'], item['uid'])
                apps.kubectl('-n', 'cloudflare', 'scale', item['kind'] + '/' + item['name'], '--replicas=0')
        for _ in range(60):
            if not apps.resource('pods', namespace='cloudflare')['items']:
                break
            time.sleep(5)
        else:
            raise SetupError('CloudflareのPodが停止しません。パスワードは変更しません')
        for name in services(settings, ('navidrome', 'grafana', 'argocd')):
            step(name, lambda name=name: getattr(credential_apps, name)(before, settings))
        if 'configuration' not in plan['complete']:
            quiet.stop()
            step('database', lambda: credential_apps.database(before, settings))
            apply_secrets(settings)
            minecraft.verify_volumes(state / 'minecraft')
            minecraft.maintenance_pod()
            minecraft.configure_plugins(settings)
            # 補助Podを再検証し、そのPodだけを削除する。
            minecraft.maintenance_pod()
            apps.kubectl('-n', 'minecraft', 'delete', 'pod', minecraft.POD, '--wait=true', '--timeout=300s')
            quiet.stop(database=True)
            step('configuration', lambda: None)

        ##############################################################################################################################################
        # check 関数
        # 変更後の管理者認証とMinecraftの実状態を確認してから公開を戻す。
        # @return なし
        # @note   検査失敗は復帰を中断する。
        ##############################################################################################################################################
        def check():
            for name in services(settings, ('navidrome', 'grafana')):
                getattr(apps, name)(settings, verify_only=True)
            minecraft.verify_runtime()
        step('resume', lambda: quiet.resume(checks=check))
    for name in sorted(Remote(settings).hosts, key=lambda value: value == 'ubuntu-101'):
        step('password-' + name, lambda name=name: os_password(before, settings, name))
    step('distribute', lambda: distribute(settings, content))
    private_write(state / 'minecraft/plan', minecraft.digest(json.dumps({'minecraft': settings['applications']['minecraft'], 'databases': settings['databases']}, sort_keys=True).encode()))
    private_write(state / 'apps-ready', json.dumps({'settings_sha256': expected}))
    # 基準を変える前に完了を記録し、再試行でも両方の処理を終えられるようにする。
    private_write(state / 'credentials-complete.json', json.dumps(plan))
    private_write(baseline, content)
    pending.unlink()
    print('パスワードの変更と新しい認証の確認が完了しました。新しい設定でoperationsを実行し、復元検査を更新してください', flush=True)


######################################################################################################################################################
# rotate 関数
# SMB認証の切替後に後続処理が失敗した場合も、旧認証へ戻して同じ記録から再開する。
######################################################################################################################################################
def rotate(settings, state):
    baseline = state / 'current-settings.yml'
    previous = baseline.read_bytes() if baseline.is_file() and not baseline.is_symlink() else None
    try:
        rotate_steps(settings, state)
    except Exception:
        pending = state / 'credentials-pending.json'
        if previous is not None and pending.is_file() and baseline.read_bytes() == previous:
            plan = json.loads(pending.read_text())
            if 'backup-authentication' in plan.get('complete', []):
                before = yaml.safe_load(previous)
                try:
                    authentication = backup_authentication(before, settings)
                    backup_store.unmount_store(dict(authentication, backup=settings['backup']))
                    backup_store.mount_store(dict(authentication, backup=before['backup']), (state / 'cluster-uid').read_text().strip(), read_only=True)
                except Exception:
                    raise SetupError('後続処理と旧SMB認証への復帰が未完了です。設定と中断記録を保ち、共有の認証を復旧してください') from None
                plan['complete'].remove('backup-authentication')
                private_write(pending, json.dumps(plan))
        raise
