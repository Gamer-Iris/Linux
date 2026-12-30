######################################################################################################################################################
# ファイル   : collect_keys.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

from pathlib import Path
import sys
import argparse
import base64
import hashlib
import io
import json
import os
import re
import uuid
import shlex
import subprocess
import tarfile
import tempfile

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

import yaml
from security.ssh_keys import SetupError; from security.ssh_keys import load_hosts
from security.ssh_keys import askpass_environment
from security.ssh_client import select_ssh, private_file
from core.automation_runtime import private_write
from core import operation_receipts







NAMES = tuple(f'pve-0{index}' for index in range(1, 7)) + ('ubuntu-101', 'ubuntu-201', 'ubuntu-301')


######################################################################################################################################################
# private_directory 関数
# 保存先を新しく作り、所有者以外から秘密鍵を読めないようにする。
# @param  path               : 保存先の絶対パス
# @return なし
######################################################################################################################################################
def private_directory(path):
    direct(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == 'nt':
        # OpenSSHがPythonのmode=0700によるOWNER RIGHTSを拒否するため、本人の明示ACLに替える。
        script = "$ErrorActionPreference='Stop'; $sid=[System.Security.Principal.WindowsIdentity]::GetCurrent().User; $a=[System.IO.Directory]::GetAccessControl($env:LINUX_KEY_FOLDER); if($a.GetOwner([System.Security.Principal.SecurityIdentifier]).Value -notin @($sid.Value,'S-1-5-32-544')) {exit 1}; $a.SetAccessRuleProtection($true,$false); foreach($r in $a.GetAccessRules($true,$false,[System.Security.Principal.SecurityIdentifier])) {if($r.AccessControlType -eq 'Allow' -and $r.IdentityReference.Value -notin @($sid.Value,'S-1-5-18','S-1-5-32-544','S-1-3-4')) {exit 1}}; foreach($r in $a.GetAccessRules($true,$false,[System.Security.Principal.SecurityIdentifier])) {$a.RemoveAccessRuleSpecific($r)}; $r=[System.Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow'); $a.AddAccessRule($r); [System.IO.Directory]::SetAccessControl($env:LINUX_KEY_FOLDER,$a); $a=[System.IO.Directory]::GetAccessControl($env:LINUX_KEY_FOLDER); if(@($a.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier]) | Where-Object {$_.AccessControlType -eq 'Allow' -and $_.IdentityReference.Value -ne $sid.Value}).Count) {exit 1}"
        acl = subprocess.run(
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
            env=dict(os.environ, LINUX_KEY_FOLDER=str(path)), capture_output=True, timeout=30
        )
        if acl.returncode:
            raise SetupError('保存先に別のユーザーの読取り権限が残っています')
    else:
        if path.stat().st_uid != os.getuid():
            raise SetupError('保存先の所有者が違います')
        if sys.platform == 'darwin':
            subprocess.run(['chmod', '-N', str(path)], check=True, capture_output=True)
        path.chmod(0o700)
        if path.stat().st_mode & 0o077:
            raise SetupError('保存先に別のユーザーの権限が残っています')


######################################################################################################################################################
# direct 関数
# リンクや別の場所へ転送するフォルダを経由しない。
######################################################################################################################################################
def direct(path):
    for item in (path, *path.parents):
        if sys.platform == 'darwin' and item in (Path('/var'), Path('/tmp')) and item.resolve() == Path('/private') / item.name:
            continue
        if item.is_symlink() or (item.exists() and getattr(item.lstat(), 'st_file_attributes', 0) & 1024):
            raise SetupError('鍵と記録の保存先にリンクは使えません')


######################################################################################################################################################
# key_state 関数
# 保存先ごとに利用者専用の記録を分け、鍵本体は置かない。
######################################################################################################################################################
def key_state(keys):
    direct(keys.absolute())
    if os.name == 'nt':
        base = Path(os.environ['LOCALAPPDATA'])
    elif sys.platform == 'darwin':
        base = Path.home() / 'Library/Application Support'
    else:
        base = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
    identity = os.path.normcase(str(keys.resolve()))
    state = base / 'linux-setup/collections' / hashlib.sha256(identity.encode()).hexdigest()
    direct(state)
    if not base.is_absolute() or state == keys.resolve() or keys.resolve() in state.parents or state in keys.resolve().parents:
        raise SetupError('鍵と利用者ごとの記録は別のフォルダにしてください')
    return state


######################################################################################################################################################
# known_option 関数
# SSH設定の空白を区切りにせず、接続先記録を一つだけ指定する。
######################################################################################################################################################
def known_option(path):
    value = path.as_posix()
    if any(char in value for char in '"\r\n$%\\'):
        raise SetupError('接続先記録のパスに使えない文字があります')
    return 'UserKnownHostsFile="' + value + '"'


######################################################################################################################################################
# key_names 関数
# 9台分の決められたファイルだけを対象にする。
######################################################################################################################################################
def key_names():
    return [name + '/' + part for name in NAMES for part in ('id_ed25519', 'id_ed25519.pub')]


######################################################################################################################################################
# digest 関数
# 保存先のすり替えや、別の用途のファイルとの共有を拒否する。
######################################################################################################################################################
def digest(path):
    direct(path)
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_nlink != 1:
        raise SetupError('鍵は共有していない通常ファイルにしてください')
    return hashlib.sha256(path.read_bytes()).hexdigest()


######################################################################################################################################################
# verify_files 関数
# 保存した鍵と接続先記録を全件読み直す。
######################################################################################################################################################
def verify_files(keys, known, hashes):
    if set(hashes) != set(key_names()) | {'known_hosts'}:
        raise SetupError('保存済みの鍵の一覧が不正です')
    for name, expected in hashes.items():
        path = known if name == 'known_hosts' else keys / name
        if not expected or digest(path) != expected:
            raise SetupError('保存済みの鍵の照合に失敗しました')


######################################################################################################################################################
# verify_pair 関数
# 鍵の回収と移行で同じ公開鍵の照合を行う。
######################################################################################################################################################
def verify_pair(binary, key):
    keygen = Path(binary).with_name('ssh-keygen.exe' if os.name == 'nt' else 'ssh-keygen')
    result = subprocess.run([str(keygen) if keygen.is_file() else 'ssh-keygen', '-y', '-P', '', '-f', str(key)], capture_output=True, check=True, timeout=20)
    if result.stdout.split()[:2] != key.with_suffix('.pub').read_bytes().split()[:2]:
        raise SetupError('秘密鍵と公開鍵が一致しません')


######################################################################################################################################################
# unpack_keys 関数
# 受け取る前にフォルダと空ファイルを保護し、保存後に公開鍵との対応も確かめる。
######################################################################################################################################################
def unpack_keys(archive, stage, known, binary, expected_hashes=None):
    names = key_names()
    expected = {'login-keys/' + name for name in names} | {'known_hosts'}
    with tarfile.open(fileobj=io.BytesIO(archive), mode='r:') as stream:
        members = stream.getmembers()
        if len(members) != len(expected) or {item.name for item in members} != expected:
            raise SetupError('受け取った鍵の台数またはファイル名が違います')
        if any(not item.isfile() or not 0 < item.size <= 1048576 for item in members):
            raise SetupError('鍵の控えに通常ファイル以外が含まれています')
        data = {item.name.removeprefix('login-keys/'): stream.extractfile(item).read() for item in members}
    if b'PRIVATE KEY' in data['known_hosts'] or any(value in data['known_hosts'] for name, value in data.items() if name.endswith('id_ed25519')):
        raise SetupError('接続先記録の内容が違います')
    hashes = {name: hashlib.sha256(value).hexdigest() for name, value in data.items()}
    if expected_hashes and expected_hashes != hashes:
        raise SetupError('回収途中にサーバーの鍵が変わりました')
    private_write(known, data['known_hosts'])
    for name in NAMES:
        folder = stage / name
        private_directory(folder)
        key = folder / 'id_ed25519'
        for path in (key, key.with_suffix('.pub')):
            direct(path)
            path.unlink(missing_ok=True)
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, 'wb') as output:
                if path == key:
                    private_file(path)
                output.write(data[name + '/' + path.name])
                output.flush()
                os.fsync(output.fileno())
        verify_pair(binary, key)
    operation_receipts.public_fingerprints(stage)
    verify_files(stage, known, hashes)
    return hashes


######################################################################################################################################################
# verify_connections 関数
# 新しい鍵で全台の名前を確認し、前後の内容が同じことを確かめる。
######################################################################################################################################################
def verify_connections(binary, hosts, keys, known, hashes):
    verify_files(keys, known, hashes)
    for host in hosts:
        key = keys / host['name'] / 'id_ed25519'
        private_file(key)
        ssh(
            binary, host, known, 'set -eu\n[ "$(hostname -s)" = ' + shlex.quote(host['name']) + ' ]\n',
            ['-i', str(key), '-o', 'StrictHostKeyChecking=yes', '-o', 'BatchMode=yes', '-o', 'PreferredAuthentications=publickey']
        )
    verify_files(keys, known, hashes)


######################################################################################################################################################
# place 関数
# 中断したファイルは元の値と新しい値のどちらかだけを認める。
######################################################################################################################################################
def place(keys, stage, plan, hashes):
    old = plan['old']
    for name in key_names():
        target = keys / name
        previous = stage / name
        backup = previous.with_name(previous.name + '.old')
        current = digest(target)
        if current == hashes[name]:
            if old[name] != current and not plan.get('checked') and digest(backup) != old[name]:
                raise SetupError('以前の鍵の控えが変わっています')
            continue
        if old[name] and digest(backup) is None and current == old[name]:
            os.replace(target, backup)
        if digest(target) is not None or digest(backup) != old[name] or digest(previous) != hashes[name]:
            raise SetupError('差し替え中に鍵が変わりました。控えを残します')
        os.replace(previous, target)


######################################################################################################################################################
# clear_stage 関数
# 照合が終わった今回の一時ファイルだけを削除する。
######################################################################################################################################################
def clear_stage(stage, plan):
    for name in key_names():
        path = stage / name
        for item, expected in ((path, plan['hashes'][name]), (path.with_name(path.name + '.old'), plan['old'][name])):
            actual = digest(item)
            if actual is not None:
                if actual != expected:
                    raise SetupError('一時ファイルの内容が変わりました')
                item.unlink()
    for name in NAMES:
        if (stage / name).exists():
            (stage / name).rmdir()
    if stage.exists():
        stage.rmdir()


######################################################################################################################################################
# install_keys 関数
# 全台の認証後に差し替えを開始し、配置後の再照合までは旧鍵も保持する。
######################################################################################################################################################
def install_keys(archive, binary, hosts, keys, state, identity, rebuild):
    pending = state / 'pending.json'
    receipt = state / 'collected.json'
    known = state / 'known_hosts'
    if not archive:
        if pending.exists() or not receipt.exists():
            raise SetupError('回収途中のサーバーの鍵を確認できません')
        saved = json.loads(receipt.read_text(encoding='utf-8'))
        if saved['hosts'] != identity:
            raise SetupError('保存済みの鍵と接続先が一致しません')
        verify_connections(binary, hosts, keys, known, saved['hashes'])
        return saved['hashes']
    if pending.exists():
        plan = json.loads(pending.read_text(encoding='utf-8'))
        if plan['hosts'] != identity or plan['rebuild'] != str(rebuild) or not re.fullmatch('[0-9a-f]{32}', plan['id']):
            raise SetupError('中断した回収と同じ対象と解体記録を指定してください')
    else:
        old = {name: digest(keys / name) for name in key_names()}
        plan = dict(hosts=identity, rebuild=str(rebuild), id=uuid.uuid4().hex, old=old)
        private_write(pending, json.dumps(plan))
    stage = keys / 'pve-01' / ('.collect-' + plan['id'])
    candidate = state / 'next-known-hosts'
    private_directory(stage)
    hashes = unpack_keys(archive, stage, candidate, binary, plan.get('hashes'))
    verify_connections(binary, hosts, stage, candidate, hashes)
    if 'hashes' not in plan:
        changed = {name.split('/')[0] for name, value in plan['old'].items() if value and value != hashes[name]}
        if changed and (not sys.stdin.isatty() or input(f'{len(changed)}台の以前の鍵を差し替える場合は REPLACE と入力してください: ') != 'REPLACE'):
            plan['hashes'] = hashes
            clear_stage(stage, plan)
            pending.unlink()
            candidate.unlink()
            raise SetupError('差し替えを中止しました。以前の鍵は残しています')
        if rebuild:
            from confirmation.recovery.confirmation_rebuild import before_replace
            before_replace(rebuild, keys, state, binary, hosts, hashes)
        plan['hashes'] = hashes
        private_write(pending, json.dumps(plan))
    place(keys, stage, plan, hashes)
    os.replace(candidate, known)
    verify_connections(binary, hosts, keys, known, hashes)
    private_write(receipt, json.dumps({'hosts': identity, 'hashes': hashes}))
    private_write(pending, json.dumps(dict(plan, checked=True)))
    clear_stage(stage, plan)
    pending.unlink()
    return hashes


######################################################################################################################################################
# ssh 関数
# 明示した認証だけで接続し、サーバーの本文を画面やログへ出さない。
# @param  binary             : OpenSSHの実行ファイル
# @param  host               : 接続先の設定
# @param  known              : 今回の接続先記録
# @param  script             : サーバーへ送る本文
# @param  options            : 認証の追加引数
# @param  env                : askpass用の環境
# @param  root               : 初回root認証を使うか
# @param  command            : サーバー上の固定した入口
# @param  failure_messages   : 接続失敗・実行先失敗の固定文（省略時は鍵回収用）
# @return 値                  : 標準出力のバイト列
######################################################################################################################################################
def ssh(binary, host, known, script, options, env=None, root=False, command='bash -s', failure_messages=None):
    args = [
        binary, '-F', 'none', '-T', '-o', 'IdentityAgent=none', '-o', 'IdentitiesOnly=yes',
        '-o', 'ConnectTimeout=15', '-o', 'NumberOfPasswordPrompts=1', '-o', 'GlobalKnownHostsFile=/dev/null',
        '-o', known_option(known), *options,
        ('root' if root else host['user']) + '@' + host['ip'], command
    ]
    result = subprocess.run(args, input=script.encode(), capture_output=True, timeout=3600, env=env)
    if result.returncode:
        if failure_messages is not None:
            raise SetupError(failure_messages[0 if result.returncode == 255 else 1])
        raise SetupError('鍵の転送または接続確認が失敗しました。元の控えは削除しません')
    return result.stdout


######################################################################################################################################################
# confirmed_hosts 関数
# 別経路で入力した指紋と一致するホスト公開鍵だけを採用する。
######################################################################################################################################################
def confirmed_hosts(binary, hosts):
    if not sys.stdin.isatty():
        raise SetupError('各サーバーのコンソールで指紋を確認してください')
    scanner = Path(binary).with_name('ssh-keyscan.exe' if os.name == 'nt' else 'ssh-keyscan')
    lines = []
    for host in hosts:
        pin = input(host['name'] + ' のコンソールで確認したED25519の指紋（SHA256:から）: ').strip()
        result = subprocess.run(
            [str(scanner) if scanner.is_file() else 'ssh-keyscan', '-T', '15', '-t', 'ed25519', host['ip']],
            check=True, capture_output=True, timeout=20
        )
        fields = result.stdout.decode('ascii').split()
        if len(fields) != 3 or fields[:2] != [host['ip'], 'ssh-ed25519']:
            raise SetupError('接続先のホスト公開鍵を確認できません')
        data = base64.b64decode(fields[2], validate=True)
        actual = 'SHA256:' + base64.b64encode(hashlib.sha256(data).digest()).decode().rstrip('=')
        if pin != actual:
            raise SetupError('接続先の指紋が違います。記録を保存せず停止しました')
        lines.append(' '.join(fields) + '\n')
    return ''.join(lines).encode()


######################################################################################################################################################
# restore_hosts 関数
# 移行先で9台の既存鍵と接続を検証し、照合記録だけを復元する。
######################################################################################################################################################
def restore_hosts(source, binary, hosts, keys, state, work, identity):
    known = state / 'known_hosts'
    receipt = state / 'collected.json'
    if digest(known) or digest(state / 'pending.json') or digest(state / 'rebuild.json'):
        raise SetupError('既存の接続先記録や回収・再構築の途中の記録は変更できません')
    hashes = {name: digest(keys / name) for name in key_names()}
    if not all(hashes.values()):
        raise SetupError('回収した9台の鍵が必要です')
    operation_receipts.public_fingerprints(keys)
    if digest(receipt):
        saved = json.loads(receipt.read_bytes())
        if saved['hosts'] != identity or any(saved['hashes'][name] != value for name, value in hashes.items()):
            raise SetupError('保存済みの鍵または接続先が違います')
    candidate = work / 'known_hosts'
    if source:
        folder = Path(source).absolute()
        old = folder / 'collected.json'
        if digest(folder / 'pending.json') or digest(folder / 'rebuild.json') or not digest(old) or not digest(folder / 'known_hosts'):
            raise SetupError('回収が完了した接続先記録が必要です')
        private_file(old)
        private_file(folder / 'known_hosts')
        saved = json.loads(old.read_bytes())
        if saved['hosts'] != identity:
            raise SetupError('移行元と接続先が違います')
        private_write(candidate, (folder / 'known_hosts').read_bytes())
        hashes = saved['hashes']
    else:
        private_write(candidate, confirmed_hosts(binary, hosts))
        hashes['known_hosts'] = digest(candidate)
        for name in NAMES:
            key = keys / name / 'id_ed25519'
            private_file(key)
            verify_pair(binary, key)
    verify_connections(binary, hosts, keys, candidate, hashes)
    private_write(receipt, json.dumps({'hosts': identity, 'hashes': hashes}))
    os.replace(candidate, known)
    print('9台の照合記録を復元しました。接続鍵は変更していません')


######################################################################################################################################################
# main 関数
# 9台の鍵を照合してから差し替え、承認された場合だけサーバーの控えを消す。
# @return なし
######################################################################################################################################################
def main():
    from teardown.teardown import exclusive
    parser = argparse.ArgumentParser(description='9台の鍵を保存先直下のサーバー名のフォルダへ回収する', allow_abbrev=False)
    if any(arg.split('=', 1)[0] == '--backup' for arg in sys.argv[1:]):
        parser.error('--backup は廃止しました。--destination だけを指定してください')
    parser.add_argument('--settings', required=True, type=Path)
    parser.add_argument('--destination', required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--rebuild-state', type=Path, help='再構築時は解体に使った記録フォルダを指定する')
    mode.add_argument('--restore-hosts', nargs='?', const='', metavar='DIR', help='旧記録フォルダまたは別経路の指紋で照合記録だけを復元する')
    args = parser.parse_args()
    keys = args.destination.absolute()
    state = key_state(keys)
    private_directory(state)
    if args.rebuild_state:
        args.rebuild_state = args.rebuild_state.resolve()
    binary = select_ssh()
    data = yaml.safe_load(args.settings.read_text(encoding='utf-8'))
    hosts = load_hosts(data, ['proxmox', 'control_plane', 'workers'])
    if tuple(host['name'] for host in hosts) != NAMES:
        raise SetupError('鍵の回収対象が指定の9台ではありません')
    physical = hosts[0]
    with exclusive(state), tempfile.TemporaryDirectory(dir=state) as temporary:
        identity = [{field: host[field] for field in ('name', 'ip', 'user')} for host in hosts]
        work = Path(temporary)
        private_directory(work)
        if args.restore_hosts is not None:
            restore_hosts(args.restore_hosts, binary, hosts, keys, state, work, identity)
            return
        for name in NAMES:
            private_directory(keys / name)
        marker = state / 'rebuild.json'
        if marker.exists() and str(args.rebuild_state) != json.loads(marker.read_text(encoding='utf-8'))['folder']:
            raise SetupError('--rebuild-state に解体時の記録フォルダを指定してください')
        confirmation = operation_receipts.start(state / 'receipts', 'keys')
        env = askpass_environment(work, physical['root_password'])
        options = ['-o', 'StrictHostKeyChecking=accept-new', '-o', 'PreferredAuthentications=password', '-o', 'PubkeyAuthentication=no']
        names = [f'login-keys/{name}/{key}' for name in NAMES for key in ('id_ed25519', 'id_ed25519.pub')]
        script = 'set -eu\n[ "$(hostname -s)" = pve-01 ]\ncd /root/linux-setup\ntest -f handed-over\nif test -f login-keys/pve-01/id_ed25519; then tar -cf - -- ' + ' '.join(names + ['known_hosts']) + '; fi\n'
        archive = ssh(binary, physical, work / 'known_hosts', script, options, env, root=True)
        hashes = install_keys(archive, binary, hosts, keys, state, identity, args.rebuild_state)
        known = state / 'known_hosts'
        from proxmox import settings_check, without_root_passwords
        transferred = without_root_passwords(args.settings.read_text(encoding='utf-8')) + '\n'
        controller = next(host for host in hosts if host['name'] == 'ubuntu-101')
        verify = 'set -eu\n[ "$(hostname -s)" = ubuntu-101 ]\n' + settings_check(transferred.encode())
        ssh(binary, controller, known, verify, ['-i', str(keys / 'ubuntu-101/id_ed25519'), '-o', 'StrictHostKeyChecking=yes', '-o', 'BatchMode=yes'])
        if not sys.stdin.isatty() or input('保存と9台への接続が合格しました。サーバーの控えとpve-01の設定原本を消す場合は DELETE と入力してください: ') != 'DELETE':
            raise SetupError('保存は完了しました。サーバーの控えは残しています')
        verify_files(keys, known, hashes)
        checks = '\n'.join(f'if test -e {shlex.quote(name)}; then printf \'%s  %s\\n\' {shlex.quote(hashes[name.removeprefix("login-keys/")])} {shlex.quote(name)} | sha256sum -c - >/dev/null; fi' for name in names)
        original_check = '\noriginal=/root/Linux/platforms/settings/settings_secret.yml\ntest ! -L "$original"\nif test -e "$original"; then\n'
        original_check += settings_check(args.settings.read_bytes(), original=True) + 'fi\n'
        cleanup = 'set -eu\n[ "$(hostname -s)" = pve-01 ]\ncd /root/linux-setup\ntest -f handed-over\n' + checks + original_check + 'rm -f -- "$original"\npython3 /var/lib/linux-setup-baseline/runtime.py checkpoint\nrm -f -- ' + ' '.join(name for name in names if not name.endswith('.pub')) + '\n'
        ssh(binary, physical, known, cleanup, [option if option != 'StrictHostKeyChecking=accept-new' else 'StrictHostKeyChecking=yes' for option in options], env, root=True)
        absent = 'set -eu\n[ "$(hostname -s)" = pve-01 ]\n'
        paths = ['/root/linux-setup/' + name for name in names if not name.endswith('.pub')]
        paths.append('/root/Linux/platforms/settings/settings_secret.yml')
        absent += '\n'.join('test ! -e ' + shlex.quote(path) + ' && test ! -L ' + shlex.quote(path) for path in paths) + '\n'
        ssh(binary, physical, known, absent, [option if option != 'StrictHostKeyChecking=accept-new' else 'StrictHostKeyChecking=yes' for option in options], env, root=True)
        try:
            operation_receipts.finish(
                confirmation, fingerprints=operation_receipts.public_fingerprints(keys), copies_verified=1,
                connections_verified=dict.fromkeys(NAMES, True), server_private_absent=True
            )
            from confirmation.recovery.confirmation_handover import record_script
            ssh(binary, controller, known, record_script({'H03-10': 'OK'}, 'collect-keys'), ['-i', str(keys / 'ubuntu-101/id_ed25519'), '-o', 'StrictHostKeyChecking=yes', '-o', 'BatchMode=yes'])
        except Exception:
            operation_receipts.warning()
        if args.rebuild_state:
            try:
                from confirmation.recovery.confirmation_rebuild import after as confirmation_rebuilt
                confirmation_rebuilt(args.rebuild_state, keys, binary, hosts, lambda body: ssh(binary, controller, known, body, ['-i', str(keys / 'ubuntu-101/id_ed25519'), '-o', 'StrictHostKeyChecking=yes', '-o', 'BatchMode=yes']))
                marker.unlink(missing_ok=True)
            except Exception:
                operation_receipts.warning()
    print('9台の鍵の保存・接続確認と、サーバーの控えの削除が完了しました')


if __name__ == '__main__':
    try:
        main()
    except SetupError as error:
        raise SystemExit(str(error)) from None
    except (EOFError, OSError, ValueError, KeyError, subprocess.SubprocessError, tarfile.TarError, yaml.YAMLError):
        print('鍵の回収を停止しました。秘密の内容は表示しません', file=sys.stderr)
        raise SystemExit(1)
