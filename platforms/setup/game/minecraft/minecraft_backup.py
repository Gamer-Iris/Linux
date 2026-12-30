######################################################################################################################################################
# ファイル   : minecraft_backup.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Minecraftを稼働させたまま、専用の暗号化領域へ6時間ごとに退避する。"""
import datetime
import hashlib
import hmac
import json
import re

from apps import ROOT, kubectl, resource
from core.automation_runtime import private_write
from backup.backup_operations import open_store; from backup.backup_operations import new_run
from backup.backup_store import Store; from backup.backup_store import RUN_PATTERN; from backup.backup_store import register_artifacts; from backup.backup_store import checksum
from security.ssh_keys import SetupError




SERVER_NAMES = ('minecraft-server1', 'minecraft-server2')
ARCHIVE = r"""set -eu
cd /data
test -d world && test ! -L world
( trap '' HUP; sleep 930; rcon-cli save-on >/dev/null ) </dev/null >/dev/null 2>&1 &
watchdog=$!
trap 'rc=$?; if rcon-cli save-on >/dev/null; then kill "$watchdog" 2>/dev/null || true; else echo SAVE_RESUME_FAILED >&2; test "$rc" -ne 0 || rc=1; fi; exit "$rc"' EXIT
trap 'exit 143' TERM HUP INT
rcon-cli save-off >/dev/null
rcon-cli save-all flush >/dev/null
timeout --signal=TERM --kill-after=15s 900 tar --sparse --exclude=./logs --exclude=./cache --exclude=./.cache --exclude=./plugins/BlueMap/web --exclude=./plugins/BlueMap/maps-data -cpf - .
"""


######################################################################################################################################################
# GameStoreクラス
# 日次世代と別の領域を、同じ暗号化と作成記録で管理する。
######################################################################################################################################################
class GameStore(Store):
    ##################################################################################################################################################
    # targetメソッド
    # 専用世代だけを受け入れ、作成前に親の所有一覧へ登録する。
    ##################################################################################################################################################
    def target(self, run, name):
        if not re.fullmatch(RUN_PATTERN, run) or not re.fullmatch(r'[a-z0-9_-]+', name):
            raise SetupError('ゲーム退避の識別子が正しくありません')
        parent = self.folder / 'minecraft-six-hour'
        folder = parent / run
        target = folder / (name + '.gpg')
        if any(path.is_symlink() for path in (parent, folder, target, target.with_suffix('.json'))):
            raise SetupError('ゲーム退避の保存先がリンクです')
        if parent.resolve().parent != self.folder.resolve() or folder.resolve().parent != parent.resolve():
            raise SetupError('ゲーム退避の保存先が専用領域の外です')
        if not self.read_only:
            register_artifacts(self.folder, [parent, folder, target, target.with_suffix('.json')])
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        return target


######################################################################################################################################################
# database_summary 関数
# ゲームの版とDBの構造、行数と検体を値を含めずに照合する。
######################################################################################################################################################
def database_summary(settings):
    from backup import backup_database
    tables = backup_database.catalogue(settings)
    structure = {db: {name: row['schema_sha256'] for name, row in rows.items()} for db, rows in tables.items()}
    jars = ROOT / 'platforms/kubernetes/apps/minecraft/settings/minecraft-jars.lock.json'
    identity = [structure, settings['versions'], settings['applications']['minecraft'], checksum(jars), backup_database.accounts(settings)]
    return {
        'identity': hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest(),
        'rows': hashlib.sha256(json.dumps(tables, sort_keys=True).encode()).hexdigest(),
        'samples': hashlib.sha256(json.dumps(backup_database.sample_digests(tables), sort_keys=True).encode()).hexdigest()
    }


######################################################################################################################################################
# source 関数
# 現環境のゲーム退避だけを識別し、世代と両サーバーの暗号文を認証する。
######################################################################################################################################################
def source(store, run, uid):
    from backup import degraded
    folder = store.folder / 'minecraft-six-hour' / run
    if folder.parent.is_symlink() or folder.is_symlink():
        raise SetupError('ゲーム退避の世代がリンクです')
    if not folder.exists():
        return store, degraded.source_plan(store, run, uid)
    marker = folder / 'complete.json'
    if marker.is_symlink() or not marker.is_file() or any((store.folder / name).exists() for name in (run, 'degraded-' + run)):
        raise SetupError('ゲーム退避の完了世代を一意に確認できません')
    plan = json.loads(marker.read_text())
    if (
        plan.get('purpose') != 'minecraft-six-hour' or plan.get('cluster_uid') != uid or plan.get('run') != run
        or plan.get('backup_complete') is not True or plan.get('full') is not False
        or not hmac.compare_digest(plan.get('authentication', ''), degraded.signature(store, plan))
    ):
        raise SetupError('ゲーム退避の所有、世代または認証が一致しません')
    result = GameStore(store.settings, store.state, store.folder, read_only=True)
    if set(plan['records']) != set(SERVER_NAMES) or [item['key'] for item in plan['volumes']] != list(SERVER_NAMES):
        raise SetupError('ゲーム退避の対象が一致しません')
    for name in SERVER_NAMES:
        path = result.target(run, name)
        item = plan['records'][name]
        if json.loads(path.with_suffix('.json').read_text()) != item or checksum(path) != item['ciphertext_sha256']:
            raise SetupError('ゲーム退避の暗号文または照合記録が違います')
    result.verified_run, result.verified_records = run, plan['records']
    return result, plan


######################################################################################################################################################
# recover 関数
# 中断記録が残ったサーバーで保存を再開し、全て成功した後だけ記録を消す。
######################################################################################################################################################
def recover(state):
    pending = state / 'minecraft-backup-pending.json'
    if not pending.exists():
        return
    saved = json.loads(pending.read_text())
    if saved['cluster_uid'] != resource('namespace', 'kube-system')['metadata']['uid'] or not set(saved['servers']) <= set(SERVER_NAMES):
        raise SetupError('中断したゲーム退避の対象が違います')
    failed = []
    for name in saved['servers']:
        try:
            kubectl('-n', 'minecraft', 'exec', 'deployment/' + name, '-c', name, '--', 'rcon-cli', 'save-on')
        except (SetupError, OSError):
            failed.append(name)
    if failed:
        raise SetupError('Minecraftの保存再開を確認できません: ' + '、'.join(failed))
    if 'run' in saved:
        run = saved['run']
        if not re.fullmatch(RUN_PATTERN, run):
            raise SetupError('中断したゲーム退避の世代が不正です')
        if not saved.get('complete'):
            work = state / 'operations' / run
            work.mkdir(mode=0o700, parents=True, exist_ok=True)
            private_write(work / 'backup-incomplete.json', json.dumps(dict(saved, incomplete=True, backup_complete=False, game=True)))
    pending.unlink()


######################################################################################################################################################
# prune 関数
# 作成目録と一致する7日超の専用世代だけを自動で消す。
######################################################################################################################################################
def prune(store, now):
    parent = store.folder / 'minecraft-six-hour'
    if not parent.exists():
        return
    if parent.is_symlink():
        raise SetupError('ゲーム退避の保存先がリンクです')
    protected = set()
    if isinstance(store, GameStore):
        for name in ('restore-pending.json', 'apps-verified.json'):
            path = store.state / name
            if path.exists():
                record = json.loads(path.read_text())
                protected.add(record.get('source_run', record.get('run')))
    for folder in sorted(parent.iterdir()):
        if folder.name in protected:
            continue
        if folder.is_symlink() or not folder.is_dir() or not re.fullmatch(RUN_PATTERN, folder.name):
            raise SetupError('ゲーム退避の領域に管理外の物があります')
        marker = folder / 'complete.json'
        if not marker.exists():
            continue
        if marker.is_symlink():
            raise SetupError('ゲーム退避の完了記録がリンクです')
        record = json.loads(marker.read_text())
        if record.get('purpose') != 'minecraft-six-hour' or record.get('cluster_uid') != store.folder.name or record.get('run') != folder.name:
            raise SetupError('ゲーム退避の完了記録が対象と違います')
        if now - record['completed_at'] <= 7 * 86400:
            continue
        if 'authentication' in record:
            from backup.degraded import signature
            if not hmac.compare_digest(record['authentication'], signature(store, record)):
                raise SetupError('ゲーム退避の認証が違います。削除しません')
        paths = list(folder.iterdir())
        if {p.name for p in paths} - (set(record['files']) | {'complete.json'}):
            raise SetupError('ゲーム退避に未登録のファイルがあります。削除しません')
        if any(p.is_symlink() or not p.is_file() for p in paths):
            raise SetupError('ゲーム退避の内容が変わっています')
        for path in paths:
            if path.name != 'complete.json' and checksum(path) != record['files'][path.name]:
                raise SetupError('ゲーム退避のchecksumが違います。削除しません')
        for path in paths:
            if path.name != 'complete.json':
                path.unlink()
        marker.unlink()
        folder.rmdir()


######################################################################################################################################################
# backup 関数
# 停止せず保存をflushして退避し、転送失敗でも両サーバーの保存を再開する。
######################################################################################################################################################
def backup(settings, state):
    recover(state)
    original = open_store(settings, state)
    store = GameStore(settings, state, original.folder)
    run = new_run()
    pending = state / 'minecraft-backup-pending.json'
    from backup import backup_volumes, degraded
    inventory = backup_volumes.inventory(settings)
    targets = [dict(item, key=item['name'][:-4]) for item in inventory if item['namespace'] == 'minecraft' and item['name'] in {name + '-pvc' for name in SERVER_NAMES}]
    database = next(item for item in inventory if item['namespace'] == 'mariadb-phpmyadmin' and item['name'] == 'mariadb-phpmyadmin-pvc')
    comparison = database_summary(settings)
    saved = {'cluster_uid': store.folder.name, 'run': run, 'servers': []}
    private_write(pending, json.dumps(saved))
    failure = None
    try:
        for name in SERVER_NAMES:
            saved['servers'].append(name)
            private_write(pending, json.dumps(saved))
            store.export(run, name, ['kubectl', '-n', 'minecraft', 'exec', '-i', 'deployment/' + name, '-c', name, '--', 'sh', '-s'], data=ARCHIVE.encode())
        folder = store.folder / 'minecraft-six-hour' / run
        marker = folder / 'complete.json'
        expected = {name + ext for name in SERVER_NAMES for ext in ('.gpg', '.json')}
        if {p.name for p in folder.iterdir()} != expected or any(p.is_symlink() or not p.is_file() for p in folder.iterdir()):
            raise SetupError('ゲーム退避に管理外のファイルがあります')
        record = dict(
            purpose='minecraft-six-hour', run=run, cluster_uid=store.folder.name, completed_at=datetime.datetime.now(datetime.timezone.utc).timestamp(),
            files={name: checksum(folder / name) for name in expected}, volumes=targets, database=database, comparison=comparison,
            full=False, backup_complete=True, records={name: store.written[run, name] for name in SERVER_NAMES}
        )
        record['authentication'] = degraded.signature(store, record)
        register_artifacts(store.folder, [marker])
        private_write(marker, json.dumps(record))
        if json.loads(marker.read_text()) != record:
            raise SetupError('ゲーム退避の完了記録を読み戻せません')
        saved['complete'] = True
        private_write(pending, json.dumps(saved))
    except Exception as error:
        failure = error
    try:
        recover(state)
    except Exception as error:
        if failure:
            raise SetupError('Minecraftの退避と保存の再開に失敗しました。中断記録を残しました') from error
        raise
    if failure:
        raise failure
    private_write(state / 'latest-minecraft-backup', run + '\n')
    prune(store, datetime.datetime.now(datetime.timezone.utc).timestamp())
    try:
        sent = [name for name in saved['servers'] if (run, name) in store.written]
        return dict(
            servers=sent, save_on=len(saved['servers']) if not pending.exists() else None,
            readback=sum(checksum(folder / (name + '.gpg')) == store.written[run, name]['ciphertext_sha256'] for name in sent),
            completed=record['completed_at'], db_sources=sum(name.startswith('database') for _, name in store.written)
        )
    except Exception:
        return None
