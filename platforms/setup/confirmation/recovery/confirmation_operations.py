######################################################################################################################################################
# ファイル   : confirmation_operations.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""運用入口が残した検証済み記録を、現在の設定と照合する。"""
import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
import re

import yaml
from apps import SETTINGS
from maintenance.optional_services import services
from backup.backup_store import RUN_PATTERN
from security.ssh_keys import SetupError


######################################################################################################################################################
# exclusive 関数
# 共有の運用排他を取り、通常の退避や保守と重ねない。
######################################################################################################################################################
@contextmanager
def exclusive(state):
    from core.operation_lock import acquire
    from core.automation_runtime import private_write
    path = state / 'running.lock'
    if path.is_symlink():
        raise SetupError('運用の排他ファイルが不正です')
    if not path.exists():
        private_write(path, '')
    with path.open('a') as stream:
        acquire(stream)
        yield


######################################################################################################################################################
# private_json 関数
# 所有者限定の運用記録だけを読み、内容を出力しない。
######################################################################################################################################################
def private_json(path):
    if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
        raise SetupError('運用の検証記録がありません')
    return json.loads(path.read_text(encoding='utf-8'))


######################################################################################################################################################
# restore_record 関数
# 対象DB、三台のVM、全保存領域の完了を現在の設定に結び付ける。
######################################################################################################################################################
def restore_record(state, fingerprint):
    verified = private_json(state / 'restore-verified.json')
    run = verified.get('run', '')
    if not re.fullmatch(RUN_PATTERN, run) or verified.get('settings_sha256') != fingerprint:
        raise SetupError('復元検査と現在の設定が違います')
    backup = full_source(state, verified)
    if not backup or verified.get('checked', {}).get('cluster_uid') != backup['cluster_uid']:
        raise SetupError('全量退避の世代または環境が違います')
    if backup.get('settings_sha256') != fingerprint or backup.get('backup_complete') is not True or backup.get('full') is not True:
        raise SetupError('全量バックアップの完了を確認できません')
    if not backup.get('volumes') or set(backup.get('complete_volumes', [])) != {item['key'] for item in backup['volumes']}:
        raise SetupError('保存領域のバックアップが不足しています')
    from backup.backup_virtual_machines import TARGETS
    machines = backup.get('vms', [])
    actual = {(item.get('vmid'), item.get('node'), item.get('restore_vmid')) for item in machines}
    if len(machines) != 3 or actual != set(TARGETS) or not backup.get('database', {}).get('catalogue') or not backup.get('etcd'):
        raise SetupError('DB、VM、etcdの検査対象が不足しています')
    return True


######################################################################################################################################################
# full_source 関数
# 今回の復元元を同じ環境の全量退避の目録と照合する。
######################################################################################################################################################
def full_source(state, value):
    run = value.get('source_run', value.get('run'))
    if value.get('source_uid') or not re.fullmatch(RUN_PATTERN, run or ''):
        return
    source = private_json(state / 'operations' / run / 'backup-complete.json')
    uid = (state / 'cluster-uid').read_text().strip()
    if not uid or source.get('cluster_uid') != uid or source.get('run') != run or source.get('full') is not True or source.get('backup_complete') is not True:
        return
    if value.get('source_hash') == hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest():
        return source


######################################################################################################################################################
# probe 関数
# 未実施と壊れた完了記録を区別し、合格を手入力で受け取らない。
######################################################################################################################################################
def probe(state):
    content = SETTINGS.read_bytes()
    fingerprint = hashlib.sha256(content).hexdigest()
    result = {}
    if (state / 'restore-verified.json').exists():
        try:
            restore_record(state, fingerprint)
            verified = private_json(state / 'restore-verified.json')
            backup = private_json(state / 'operations' / verified['run'] / 'backup-complete.json')
            checks = restore_checks(backup, verified.get('checked'))
        except Exception:
            checks = {}
        numbers = ['B01-01', 'B01-02']
        numbers += ['B02-' + str(i).zfill(2) for i in range(1, 4)]
        numbers += ['B03-' + str(i).zfill(2) for i in range(1, 4)]
        numbers += ['B04-' + str(i).zfill(2) for i in range(1, 6)]
        for number in numbers:
            result[number] = {'status': '未確認' if number not in checks else 'OK' if checks[number] else 'NG', 'reason': '対象別に全量退避と隔離先の実測を照合'}
    result.update(completed_operations(state, fingerprint, yaml.safe_load(content) or {}))
    return result


######################################################################################################################################################
# completed_operations 関数
# 実際の完了記録と原本がそろう操作だけを判定する。
######################################################################################################################################################
def completed_operations(state, fingerprint, settings=None, *, restoration=None):
    settings = settings or {}
    result = {}
    for filename, numbers, field, required in (
        ('settings-complete.json', ('O01-01', 'O12-01'), 'sha256', {'backup', 'distribute', 'notice'}),
        ('credentials-complete.json', ('O12-02',), 'settings_sha256', {'backup', 'navidrome', 'grafana', 'argocd', 'database', 'configuration', 'resume', 'distribute'} | {'password-' + name for name in ('pve-01', 'pve-02', 'pve-03', 'pve-04', 'pve-05', 'pve-06', 'ubuntu-101', 'ubuntu-201', 'ubuntu-301')}),
        ('update-complete.json', ('O03-01',), 'settings_sha256', None)
    ):
        path = state / filename
        if not path.exists():
            continue
        try:
            value = private_json(path)
            valid = value.get(field) == fingerprint and bool(re.fullmatch(RUN_PATTERN, value.get('run', '')))
            if required is not None:
                valid = valid and set(services(settings, required)) <= set(value.get('complete', []))
                valid = valid and hashlib.sha256((state / 'current-settings.yml').read_bytes()).hexdigest() == fingerprint
                valid = valid and not (state / filename.replace('-complete', '-pending')).exists()
            else:
                from maintenance.update_operations import ORDER
                valid = valid and value.get('complete') == list(ORDER) and not (state / 'update-pending.json').exists()
                valid = valid and all(value.get('hosts', {}).get(name, {}).get('packages') is True and (value['hosts'][name].get('reboot') is False or value['hosts'][name].get('recovered') is True) for name in ORDER)
            if filename == 'settings-complete.json':
                valid = valid and private_json(state / 'operations-ready').get('settings_sha256') == fingerprint
        except Exception:
            valid = False
        for number in numbers:
            matched = valid and (not number.startswith('O12-') or controller_origin(value, state))
            if matched and number == 'O12-02':
                matched = rotation(state, value)
            result[number] = {'status': '未確認' if matched is None else 'OK' if matched else 'NG', 'reason': '起動元・完了段階と現設定を照合' if number.startswith('O12-') else '完了段階と現設定を照合'}
    restorations = sorted((state / 'operations').glob('*/restore-complete.json'), key=lambda path: path.parent.name, reverse=True)
    if restoration is not None:
        restorations = [restoration]
    if restorations:
        try:
            value = private_json(restorations[0])
            try:
                source = full_source(state, value)
            except (SetupError, OSError, ValueError):
                return result
            if not source or not value.get('source_run'):
                return result
            targets = value.get('targets', [])
            valid = value.get('settings_sha256') == fingerprint and bool(targets)
            expected = [item for item in source['volumes'] if (item['namespace'], item['name']) != ('navidrome', 'navidrome-music-pvc')]
            valid = valid and targets == expected and len(targets) == len({item['key'] for item in targets})
            valid = valid and set(value.get('complete', [])) == {item['key'] for item in targets}
            valid = valid and value.get('configured') is True
            valid = valid and not (state / 'restore-pending.json').exists()
            valid = valid and value.get('run') == restorations[0].parent.name and bool(re.fullmatch(RUN_PATTERN, value['run']))
        except Exception:
            valid = False
        restored = valid and all(item.get('content_sha256') and value.get('verified_volumes', {}).get(item['key']) == item['content_sha256'] for item in targets)
        ready = valid and value.get('database_ready') is True and value.get('verified_apps') == list(services(settings, ('navidrome', 'grafana', 'homepage', 'minecraft')))
        if restored:
            checks = value.get('database_comparison', {})
            restored = all(checks.get(key) is True for key in ('structure', 'samples'))
        if ready:
            checks = value.get('resumption', {})
            ready = all(checks.get(key) is True for key in services(settings, ('game', 'permit', 'git', 'argo', 'tunnel', 'grafana', 'navidrome', 'database')))
        for number, passed, reason in (
            ('B05-01', restored, '全対象の復元後の内容を退避世代と照合'),
            ('B05-02', ready, '認証の再設定と各アプリの再開を照合'),
            ('O12-03', restored and ready and not value.get('source_uid') and controller_origin(value, state), '同じ環境での復元と管理機の起動元を照合')
        ):
            result[number] = {'status': '未確認' if passed is None else 'OK' if passed else 'NG', 'reason': reason}
    return result


######################################################################################################################################################
# notifications 関数
# 試験番号をそろえて開始と終了を通知し、種別ごとに受信記録を照合する。
######################################################################################################################################################
def notifications(settings):
    from maintenance.health_operations import notify
    import uuid
    if not settings.get('appnotice', {}).get('enabled'):
        return {}
    run = uuid.uuid4().hex
    receipts = {}
    for key, status in (('N03-01', 'START'), ('N03-02', 'END')):
        try:
            row = notify(settings, 'test-confirmation', status, run, receipt=True)
            if row and row.get('program') == 'linux-test-confirmation' and row.get('status') == status and str(row.get('id', '')).isdigit():
                receipts[key] = str(row['id'])
            else:
                receipts[key] = None if not row else False
        except Exception:
            receipts[key] = False
    return {key: receipt and list(receipts.values()).count(receipt) == 1 for key, receipt in receipts.items()}


######################################################################################################################################################
# timers 関数
# 運用で設定したtimerが有効かつ稼働中であることを調べる。
######################################################################################################################################################
def timers(settings, state):
    from maintenance.schedules import inspect_units
    rows = inspect_units(settings, state)
    return bool(rows) and all(value is True for value in rows.values())


######################################################################################################################################################
# host_archives 関数
# 九台の退避を復号して読み切り、平文を展開せず必須の設定を確認する。
######################################################################################################################################################
def host_archives(settings, state):
    from backup.backup_store import Store; from backup.backup_store import mount_store; from backup.backup_store import unmount_store
    from core.operations_runtime import Remote
    fingerprint = hashlib.sha256(SETTINGS.read_bytes()).hexdigest()
    run = (state / 'latest-full-backup').read_text().strip()
    if not re.fullmatch(RUN_PATTERN, run):
        raise SetupError('全量退避の記録が不正です')
    plan = private_json(state / 'operations' / run / 'backup-complete.json')
    if plan.get('backup_complete') is not True or plan.get('full') is not True or plan.get('settings_sha256') != fingerprint:
        raise SetupError('現在の全量退避が必要です')
    uid = (state / 'cluster-uid').read_text().strip()
    if plan.get('cluster_uid') != uid:
        raise SetupError('別の環境の退避です')
    program = '''import sys,tarfile,pathlib
try:
    names=set()
    with tarfile.open(fileobj=sys.stdin.buffer,mode='r|') as archive:
        for member in archive:
            name=member.name.removeprefix('./'); path=pathlib.PurePosixPath(name)
            assert not path.is_absolute() and '..' not in path.parts
            names.add(name.rstrip('/'))
            if member.isfile():
                source=archive.extractfile(member)
                while source.read(1048576): pass
    while sys.stdin.buffer.read(1048576): pass
    assert {'etc/passwd','etc/group','etc/ssh','etc/ufw','var/lib/linux-setup'} <= names
except Exception: sys.exit(1)
'''
    hosts = sorted(Remote(settings).hosts)
    if len(hosts) != 9:
        raise SetupError('退避を確認する機器が九台ではありません')
    try:
        store = Store(settings, state, mount_store(settings, uid, read_only=True), read_only=True)
        from backup.degraded import source_plan
        if source_plan(store, run, uid) != plan:
            raise SetupError('検査対象と退避目録が違います')
        for host in hosts:
            store.restore(run, 'config-' + host, ['python3', '-c', program])
    finally:
        unmount_store(settings)
    return True


######################################################################################################################################################
# restored_resources_absent 関数
# 削除記録だけに頼らず、namespace、PV、検査VMの不存在を読み直す。
######################################################################################################################################################
def restored_resources_absent(settings, state):
    from apps import kubectl
    from core.operations_runtime import Remote
    from backup.backup_virtual_machines import TARGETS
    paths = sorted((state / 'operations').glob('*/cleanup-complete'))
    if not paths:
        return False
    remote = Remote(settings)
    for marker in paths:
        saved = private_json(marker.with_name('cleanup.json'))
        run = saved.get('run', '')
        if not re.fullmatch(RUN_PATTERN, run) or marker.parent.name != run or saved.get('cluster_uid') != (state / 'cluster-uid').read_text().strip():
            return False
        if kubectl('get', 'namespace', 'linux-restore-' + run.lower(), '--ignore-not-found=true', '-o', 'name').stdout.strip():
            return False
        for name, _ in saved['volumes']:
            if kubectl('get', 'pv', name, '--ignore-not-found=true', '-o', 'name').stdout.strip():
                return False
    for _, node, target in TARGETS:
        rows = json.loads(remote.run(node, 'pvesh get /cluster/resources --type vm --output-format json\n').stdout)
        if any(row.get('vmid') == target for row in rows):
            return False
    return True


######################################################################################################################################################
# restore_checks 関数
# 同じ退避世代の対象ごとに、隔離先の実測と退避時の目録を照合する。
######################################################################################################################################################
def restore_checks(backup, measured):
    from backup.backup_virtual_machines import TARGETS
    result = {}
    if not measured or measured.get('cluster_uid') != backup.get('cluster_uid'):
        return result
    tables = backup['database']['catalogue']
    databases = measured.get('databases', {})
    for index in range(1, 4):
        row = databases.get(str(index))
        if row:
            if not row.get('tables') or tables.get(row['name']) != row['tables']:
                result[f'B02-{index:02}'] = False
            elif row.get('sample'):
                result[f'B02-{index:02}'] = row['sample'] == backup['database'].get('samples', {}).get(row['name'])
    stops = [row for row in backup.get('stops', []) if row.get('group') == 'database']
    resumed = len(stops) == 1 and stops[0].get('resumed_at', '') > stops[0]['started_at']
    if len(databases) == 3 and len(result) == 3:
        result['B01-01'] = resumed and set(tables) == {row['name'] for row in databases.values()} and all(result.values())
    volumes = {item['name']: item for item in backup['volumes'] if item['namespace'] == 'minecraft'}
    for index, name in enumerate(('proxy', 'server1', 'server2'), 1):
        item = volumes.get('minecraft-' + name + '-pvc')
        if item and item['key'] in measured.get('volumes', {}):
            row = measured['volumes'][item['key']]
            claim = 'check-' + hashlib.sha256(item['key'].encode()).hexdigest()[:16]
            result[f'B03-{index:02}'] = row == {'claim': claim, 'digest': item['content_sha256']}
    if all(f'B03-{index:02}' in result for index in range(1, 4)):
        result['B01-02'] = resumed and 'minecraft' in stops[0]['namespaces'] and all(result[f'B03-{i:02}'] for i in range(1, 4))
    for index, (source, _, target) in enumerate(TARGETS, 1):
        if str(source) in measured.get('vms', {}):
            result[f'B04-{index:02}'] = measured['vms'][str(source)] == target
    if measured.get('etcd') and 'revision' in measured:
        if measured['revision'] < backup['etcd']['snapshot']['revision'] + 1000000000:
            result['B04-04'] = False
        elif 'isolated_api' in measured:
            result['B04-04'] = measured['isolated_api'] == {'pool_count': 2, 'pools_match': True, 'secret_decrypted': True}
    sealed = measured.get('sealed', {})
    if isinstance(sealed, dict) and set(backup.get('sealed_expected', {})) == {'minecraft', 'homepage'} and backup.get('sealed_fingerprints') and sealed.get('fingerprints') and sealed.get('secrets'):
        valid = backup['sealed_fingerprints'] == sealed['fingerprints'] and backup['sealed_expected'] == sealed['secrets']
        valid = valid and all(re.fullmatch('[0-9a-f]{64}', key) for key in sealed['fingerprints'])
        for name in ('minecraft', 'homepage'):
            secret = sealed['secrets'].get(name, {})
            valid = valid and secret.get('length', 0) > 0 and bool(re.fullmatch('[0-9a-f]{64}', secret.get('sha256', '')))
        result['B04-05'] = valid
    return result


######################################################################################################################################################
# controller_origin 関数
# 作業の記録と、管理機上に配置した実行元を照合する。
######################################################################################################################################################
def controller_origin(value, state):
    from core.automation_runtime import load_settings
    origin = value.get('origin', {})
    if origin.get('incomplete') or not origin.get('cluster') or not origin.get('storage'):
        return None
    hosts = {f'pve-0{i}' for i in range(1, 7)} | {'ubuntu-101', 'ubuntu-201', 'ubuntu-301'}
    try:
        from core.operations_runtime import operation_origin
        current = operation_origin(load_settings(SETTINGS))
        if current.get('incomplete') or not current.get('dependencies'):
            return None
        storage = current['storage']
        return (
            origin == current and origin['host'] == 'ubuntu-101' and origin['setup'] == str(Path(__file__).resolve().parents[2])
            and origin['local'] == ['hosts', 'identity', 'kube', 'settings'] and origin['relay'] == []
            and sorted(origin['direct']) == sorted(hosts) and origin['storage'] == storage
            and origin['cluster'] == (state / 'cluster-uid').read_text().strip()
        )
    except Exception:
        return None


######################################################################################################################################################
# resumption 関数
# 復旧後の公開停止と変更した認証を照合し、結果だけを作業記録へ渡す。
######################################################################################################################################################
def resumption(state, old, settings):
    from confirmation.run.confirmation_collect import game_closed
    from confirmation.configuration.confirmation_credentials import accounts, application, database, pair
    result = {}
    try:
        result['game'] = game_closed(settings)
        result.update(web_closure(state))
        previous = accounts(old)
        for name, (username, after) in accounts(settings).items():
            before = previous[name][1]
            result[name] = pair(lambda value: application(name, username, value), before, after) if before != after else application(name, username, after)
        result['database'] = database(settings['databases']['root_password'], 'root')
    except Exception:
        return result
    return result


######################################################################################################################################################
# web_closure 関数
# 閉鎖後の許可、登録された資材、同期先と実配備を同時に照合する。
######################################################################################################################################################
def web_closure(state):
    from network.publication import MANIFEST, ROOT, resource
    from core.automation_runtime import command
    result = {}
    result['permit'] = all(not (state / name).exists() for name in ('published', 'production-published.json', 'publication-test.json'))
    app = resource('application', 'cloudflare', 'argocd')['status']
    revision = command(['git', 'rev-parse', 'HEAD'], cwd=ROOT).stdout.decode().strip()
    name = MANIFEST.relative_to(ROOT).as_posix()
    git = command(['git', 'show', revision + ':' + name], cwd=ROOT).stdout
    result['git'] = git == MANIFEST.read_bytes() and re.findall(rb'(?m)^  replicas: ([0-9]+)$', git) == [b'0']
    result['argo'] = app['sync']['revision'] == revision and app['sync']['status'] == 'Synced'
    deployed = resource('deployment', 'cloudflare', 'cloudflare')
    result['tunnel'] = deployed['spec']['replicas'] == 0 and deployed['status'].get('replicas', 0) == 0
    return result


######################################################################################################################################################
# rotation 関数
# 変更した認証先だけについて同じ作業の実測を照合する。
######################################################################################################################################################
def rotation(state, plan):
    from confirmation.run import confirmation_records as records
    try:
        folder, key = records.storage(state)
        proof = records.load(folder, key, 'rotation.json')
        if proof['plan'] != records.digest(plan) or not proof['checks'] or not records.measured(proof):
            return None
        values = list(proof['checks'].values())
        return False if False in values else True if all(v is True for v in values) else None
    except Exception:
        return None
