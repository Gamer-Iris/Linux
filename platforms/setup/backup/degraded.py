######################################################################################################################################################
# ファイル   : degraded.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""移設中の退避と旧UIDの復元を検証する。"""
import datetime
from backup.offline_recovery import authenticate, components, manifest_tag
import json

from apps import verify_cluster
from backup.backup_store import checksum
from core.automation_runtime import private_write
from core.operations_runtime import Remote
from security.ssh_keys import SetupError


######################################################################################################################################################
# controller_host 関数
# 過半数側で所有印と稼働中の101の配置を照合する。
######################################################################################################################################################
def controller_host(settings):
    remote = Remote(settings)
    script = 'python3 -B /var/lib/linux-setup/incident_isolation.py backup-location\n'
    try:
        observation = remote.run('pve-02', script, timeout=30, read_only=True)
    except (SetupError, OSError):
        observation = remote.run('pve-03', script, timeout=30, read_only=True)
    host = json.loads(observation.stdout)
    from maintenance.recovery_guest import displaced, maintenance
    if host not in ('pve-01', 'pve-02', 'pve-03') or displaced() != (host != 'pve-01') or maintenance():
        raise SetupError('101の配置、所有または保守状態を確認できません')
    return host


######################################################################################################################################################
# notice 関数
# 物理機を経由せず通知し、失敗は保存結果から分けて記録する。
######################################################################################################################################################
def notice(settings, state, action, status, details=''):
    from maintenance.health_operations import security_notify
    try:
        security_notify(dict(settings, appnotice={}), action, status, details)
        return True if settings.get('features', {}).get('discord', True) else None
    except Exception as error:
        print('縮退運用の通知が未送信です', flush=True)
        try:
            private_write(state / ('degraded-notice-' + action + '-' + status), datetime.datetime.now(datetime.timezone.utc).isoformat())
        except (OSError, SetupError):
            print('通知失敗の記録を保存できません', flush=True)
        from urllib.error import HTTPError
        if isinstance(error, (HTTPError, SetupError)):
            return False


######################################################################################################################################################
# failed 関数
# 連続失敗回数を再起動後も引き継ぐ。
######################################################################################################################################################
def failed(settings, state):
    path = state / 'degraded-failures'
    count = int(path.read_text()) + 1 if path.exists() else 1
    private_write(path, str(count))
    message = f'要緊急対応　縮退退避が{count}回連続で失敗。保存先と容量を確認してください' if count >= 2 else ''
    return notice(settings, state, 'backup', 'FAILED', message)


######################################################################################################################################################
# scheduled 関数
# 日曜を含む毎日の退避とゲームの保存を振り分ける。
######################################################################################################################################################
def scheduled(settings, state, action, host):
    from backup.backup_operations import run_backup
    from game.minecraft.minecraft_backup import backup
    direct = dict(settings, appnotice={})
    from confirmation.run import confirmation_capture as capture
    daily = action == 'backup'
    ticket = capture.start(settings, state, 'degraded-daily' if daily else 'degraded-minecraft')
    before = capture.observe(markers, state) if ticket else None
    notice(settings, state, action, 'START')
    try:
        verify_cluster(settings, state)
        if action == 'backup':
            measurement = {}
            run = run_backup(direct, state, degraded_host=host, **({'measurement': measurement} if ticket else {}))
            (state / 'degraded-failures').unlink(missing_ok=True)
        else:
            game = backup(direct, state)
    except (Exception, KeyboardInterrupt) as error:
        error.failure_sent = failed(settings, state) if daily else notice(settings, state, action, 'FAILED')
        raise
    delivered = notice(settings, state, action, 'END')
    if ticket:
        facts = capture.observe(daily_sample, state, run, host) if daily else game
        if isinstance(facts, dict):
            after = capture.observe(markers, state)
            if before is not None and after is not None:
                facts['overwritten'] = sum(before[key] != after[key] for key in before)
            facts['notice'] = 'delivered' if delivered is True else 'failed' if delivered is False else None
            if daily:
                facts.update(measurement)
                facts.update(capture.observe(schedule_sample, settings) or {})
            if host in ('pve-02', 'pve-03'):
                facts['missing'] = ['pve-01']
            capture.finish(settings, state, ticket, {'B09-01' if daily else 'B09-02': facts})


######################################################################################################################################################
# markers 関数
# 通常の退避世代と直近の復元記録が置換されていないか調べる。
######################################################################################################################################################
def markers(state):
    names = ('latest-backup', 'latest-full-backup', 'restore-verified.json')
    return {name: checksum(state / name) if (state / name).is_file() else None for name in names}


######################################################################################################################################################
# schedule_sample 関数
# 日曜を含む両タイマーの実効時刻を確認する。
######################################################################################################################################################
def schedule_sample(settings):
    from maintenance.schedules import JOBS
    remote = Remote(settings)
    times = set()
    for name, _, expected in JOBS:
        if name not in ('backup-daily', 'backup-weekly'):
            continue
        unit = 'linux-' + name + '.timer'
        script = f'set -eu\nsystemctl is-active --quiet {unit}\nsystemctl cat {unit}\n'
        lines = remote.run('ubuntu-101', script, read_only=True, timeout=10).stdout.decode().splitlines()
        if [line.strip() for line in lines if line.strip().startswith('OnCalendar=')] != ['OnCalendar=' + expected]:
            return dict(schedule='mismatch')
        times.add(name)
    if times != {'backup-daily', 'backup-weekly'}:
        raise ValueError('退避の定期実行が不足しています')
    return dict(schedule='04:00 Asia/Tokyo')


######################################################################################################################################################
# daily_sample 関数
# 縮退時の目録と各グループの再開を同じ世代で照合する。
######################################################################################################################################################
def daily_sample(state, run, host):
    work = state / 'operations' / run
    plan = json.loads((work / 'degraded-complete.json').read_text())
    if plan['run'] != run or plan['host'] != host or (state / 'latest-degraded-backup').read_text().strip() != run:
        raise SetupError('縮退退避の世代が違います')
    import hashlib
    names = components(plan)
    records = plan['records']
    keys = [row['key'] for row in plan['volumes']]
    good = {key for key in names if records[key]['ciphertext_bytes'] > 0 and records[key]['plaintext_bytes'] > 0}
    kinds = dict(database='database', pvc=keys[0], etcd='etcd', encryption='encryption-config', settings='settings')
    kinds.update(state='controller-state', sealed='sealed-keys')
    kinds['101'] = 'config-ubuntu-101'
    groups = [group for row in plan['stops'] for group in ('database', 'minecraft') if row['group'] == 'database' and 'minecraft' in row['namespaces']]
    return dict(
        source_hash=hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest(),
        completed=plan['completed_at'], host=host, claims=keys, backup_run=run, read_claims=sorted(good.intersection(plan['complete_volumes'])),
        artifacts=[key for key, name in kinds.items() if name in good], omitted=sorted(names - good),
        encrypted=good == names and bool(plan['authentication']), groups=groups, vms=plan.get('vms', []),
        readback=[key for key in ('database', 'pvc', 'etcd') if kinds[key] in good],
        resumed=bool(plan['stops']) and all(row.get('resumed_at') for row in plan['stops']),
        ordinary_markers=int((work / 'backup-complete.json').exists())
    )


######################################################################################################################################################
# records 関数
# 暗号文と長さ・ハッシュの組を全件照合する。
######################################################################################################################################################
def records(store, run, plan):
    result = {}
    for name in sorted(components(plan)):
        path = store.target(run, name)
        record = json.loads(path.with_suffix('.json').read_text())
        if checksum(path) != record['ciphertext_sha256'] or path.stat().st_size != record['ciphertext_bytes']:
            raise SetupError('退避世代の暗号文が一致しません')
        if not store.read_only and store.written.get((run, name)) != record:
            raise SetupError('退避の作成記録が変わりました')
        result[name] = record
    if result['settings']['plaintext_sha256'] != plan['settings_sha256']:
        raise SetupError('退避世代の設定が一致しません')
    return result


######################################################################################################################################################
# signature 関数
# 公開鍵だけで別の完了目録を作れないように世代全体を認証する。
######################################################################################################################################################
def signature(store, plan):
    return manifest_tag(store.passphrase(), plan)


######################################################################################################################################################
# verify 関数
# 縮退時の配置と所有を再確認し、完了時刻を記録する。
######################################################################################################################################################
def verify(settings, state, store, plan):
    verify_cluster(settings, state)
    if controller_host(settings) != plan['host']:
        raise SetupError('退避中に101の配置が変わりました')
    plan['completed_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()


######################################################################################################################################################
# source_plan 関数
# 完了した退避世代の認証と全ファイルを照合する。
######################################################################################################################################################
def source_plan(store, run, uid):
    regular = store.folder / run
    special = store.folder / ('degraded-' + run)
    if special.is_symlink() or regular.is_symlink() or special.exists() and regular.exists():
        raise SetupError('復元元の世代を一意に確認できません')
    store.degraded = special.is_dir()
    store.read_only = True
    store.verified_records = None
    plan = json.loads(store.read(run, 'catalogue'))
    try:
        authenticate(store.passphrase(), plan, uid, run, store.degraded)
        if plan['records'] != records(store, run, plan):
            raise ValueError()
    except (ValueError, TypeError, KeyError) as error:
        raise SetupError('復元元の所有、世代、目録または構成物を認証できません') from error
    store.verified_records = plan['records']
    store.verified_run = run
    return plan


######################################################################################################################################################
# candidates 関数
# 通常full後は認証した縮退世代だけを日次保持数まで整理する。
######################################################################################################################################################
def candidates(settings, store, protected):
    from copy import copy
    from backup.backup_store import RUN_PATTERN
    import re
    if settings['backup'].get('auto_prune') is not True:
        return []
    store = copy(store)
    store.read_only = True
    keep = max(1, settings['backup']['keep_daily'])
    runs = []
    for path in sorted(store.folder.glob('degraded-*'), reverse=True):
        run = path.name.removeprefix('degraded-')
        if not re.fullmatch(RUN_PATTERN, run) or path.is_symlink() or not (path / 'catalogue.gpg').is_file():
            continue
        store.verified_records = None
        plan = source_plan(store, run, store.folder.name)
        names = {name + ext for name in set(plan['records']) | {'catalogue'} for ext in ('.json', '.gpg')}
        if not store.degraded or {p.name for p in path.iterdir()} != names or any(p.is_symlink() or not p.is_file() for p in path.iterdir()):
            raise SetupError('管理外のファイルを含む縮退世代は削除できません')
        runs.append(path)
    return [p for p in runs[keep:] if p.name.removeprefix('degraded-') not in protected]


######################################################################################################################################################
# snapshot 関数
# 退避前後で自動同期の設定と既存世代を照合する。
######################################################################################################################################################
def snapshot(folder):
    from apps import resource
    rows = resource('applications', namespace='argocd')['items']
    policies = {row['metadata']['uid']: row['spec'].get('syncPolicy', {}).get('automated') for row in rows}
    if not policies or len(policies) != len(rows):
        raise ValueError('同期対象が不明です')
    return policies, {item.name for item in folder.iterdir() if item.is_dir() and not item.is_symlink()}
