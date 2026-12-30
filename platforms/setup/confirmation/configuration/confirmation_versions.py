######################################################################################################################################################
# ファイル   : confirmation_versions.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""今回開始した更新の実記録を、現在の設定と稼働状態へ結び付ける。"""
import hashlib
import json
import re
import time
import uuid

from core.automation_runtime import private_write
from security.ssh_keys import SetupError
from confirmation.recovery.confirmation_operations import private_json




LIVE = ('O05-02', 'O07-02', 'O07-03', 'O08-03')
ORDER = ['verify-before', 'cleanup-before', 'tools', 'dependencies', 'nodes', 'platform', 'rook-material', 'plugins', 'datapack', 'resume', 'verify-after', 'cleanup-after']


######################################################################################################################################################
# upgrade_marker 関数
# 自動試験と個別試験の開始記録を分け、別の試験記録を上書きしない。
######################################################################################################################################################
def upgrade_marker(state, filename):
    if filename not in ('confirmation-upgrade.json', 'confirmation-upgrade-auto.json'):
        raise SetupError('更新記録の名前が違います')
    return state / filename


######################################################################################################################################################
# cleanup 関数
# 正しい試験識別子を持つ開始記録だけを消し、更新本体の記録は残す。
######################################################################################################################################################
def cleanup(state, filename='confirmation-upgrade.json'):
    path = upgrade_marker(state, filename)
    if not path.exists() and not path.is_symlink():
        return
    value = private_json(path)
    if value.get('schema') != 1 or not re.fullmatch('test-[a-f0-9]{32}', value.get('test_run', '')):
        raise SetupError('更新試験の記録の所属を確認できません')
    path.unlink()
    if path.exists():
        raise SetupError('更新試験の記録が残っています')


######################################################################################################################################################
# begin 関数
# 更新前に既存の世代を記録し、過去の成功を今回の結果へ流用させない。
######################################################################################################################################################
def begin(state, commit, filename='confirmation-upgrade.json'):
    path = upgrade_marker(state, filename)
    if path.exists() or path.is_symlink() or not re.fullmatch('[a-f0-9]{40}', commit):
        raise SetupError('更新試験の開始記録を作れません')
    value = {'schema': 1, 'test_run': 'test-' + uuid.uuid4().hex, 'commit': commit, 'started': time.time(), 'existing': sorted(p.name for p in (state / 'upgrades').glob('*'))}
    private_write(path, json.dumps(value))
    return value['test_run']


######################################################################################################################################################
# validate 関数
# 世代・commit・設定・順序・復元清掃を確認し、同じ記録の不足を見逃さない。
######################################################################################################################################################
def validate(start, plan, summary, fingerprint, cluster):
    from backup.backup_store import RUN_PATTERN
    run = plan.get('run', '')
    if not re.fullmatch(RUN_PATTERN, run) or run in start['existing']:
        raise SetupError('今回の更新世代ではありません')
    if not re.fullmatch('test-[a-f0-9]{32}', start.get('test_run', '')) or start.get('schema') != 1:
        raise SetupError('更新試験の開始記録が不正です')
    if plan.get('commit') != start['commit'] or summary.get('commit') != start['commit'] or plan.get('cluster_uid') != cluster:
        raise SetupError('更新の資材またはクラスタが違います')
    if summary.get('run') != run or summary.get('complete') is not True or plan.get('phase') != 'complete':
        raise SetupError('更新が完了していません')
    if plan.get('complete') != ORDER or plan.get('after_settings') != fingerprint or summary.get('settings_sha256') != fingerprint:
        raise SetupError('更新の順序または設定が一致しません')
    if not re.fullmatch('[a-f0-9]{40}', plan.get('previous_commit', '')) or plan['previous_commit'] == plan['commit']:
        raise SetupError('更新前の資材を確認できません')
    for field in ('backup', 'after_backup'):
        if not re.fullmatch(RUN_PATTERN, plan.get(field, '')):
            raise SetupError('更新前後の退避世代が不足しています')
    if summary.get('backup') != plan['backup'] or plan['backup'] == plan['after_backup']:
        raise SetupError('更新前後の退避の対応が違います')


######################################################################################################################################################
# observe 関数
# 完了記録だけでなく、現在の稼働版と更新後の復元検査を読み直す。
######################################################################################################################################################
def observe(state, filename='confirmation-upgrade.json'):
    import apps
    from versions import version_health
    from versions import version_compatibility
    from confirmation.recovery.confirmation_operations import restore_record
    from versions.upgrade_runtime import NODES
    start = private_json(upgrade_marker(state, filename))
    summary = private_json(state / 'upgrade-complete.json')
    from backup.backup_store import RUN_PATTERN
    if not re.fullmatch(RUN_PATTERN, summary.get('run', '')):
        raise SetupError('更新世代の形式が不正です')
    path = state / 'upgrades' / summary['run'] / 'complete.json'
    if path.stat().st_mtime < start['started'] or (state / 'upgrade-pending.json').exists():
        raise SetupError('更新が開始前の記録または未完了です')
    plan = private_json(path)
    fingerprint = hashlib.sha256(apps.SETTINGS.read_bytes()).hexdigest()
    validate(start, plan, summary, fingerprint, (state / 'cluster-uid').read_text().strip())
    version_compatibility.verify(plan['before_lock'], plan['target_lock'])
    if version_health.actual(plan['target_lock'], plan['commit']):
        raise SetupError('現在の稼働版が更新結果と違います')
    changed = plan['before_lock']['kubernetes']['version'] != plan['target_lock']['kubernetes']['version'] or plan['before_lock']['runtime_binaries'] != plan['target_lock']['runtime_binaries']
    if changed and (list(plan.get('nodes', {})) != list(NODES) or not all(row.get('complete') is True for row in plan['nodes'].values())):
        raise SetupError('全ノードの更新が完了していません')
    if plan['before_lock']['kubernetes']['version'] != plan['target_lock']['kubernetes']['version'] and not all(row.get('kubeadm') is True for row in plan['nodes'].values()):
        raise SetupError('Kubernetesの段階ごとの更新記録が不足しています')
    actual = apps.resource('applications', namespace='argocd')['items']
    expected = {app['metadata']['name'] for app in actual}
    if not expected or set(plan.get('applications', [])) != expected:
        raise SetupError('アプリの更新対象が不足しています')
    for filename in ('apps-ready', 'operations-ready'):
        if private_json(state / filename).get('settings_sha256') != fingerprint:
            raise SetupError('更新後の設定記録が一致しません')
    if hashlib.sha256((state / 'current-settings.yml').read_bytes()).hexdigest() != fingerprint:
        raise SetupError('現在の設定の写しが違います')
    if private_json(state / 'operations-ready').get('run') != plan['after_backup'] or private_json(state / 'restore-verified.json').get('run') != plan['after_backup']:
        raise SetupError('更新後の退避と復元検査の世代が違います')
    if not restore_record(state, fingerprint):
        raise SetupError('更新後の復元検査が不足しています')
    import yaml
    rollback = yaml.safe_load((path.parent / 'versions_rollback.yml').read_bytes())
    if rollback.get('previous_commit') != plan['previous_commit'] or rollback.get('versions') != plan['before_lock']['versions'] or rollback.get('kubernetes') != plan['before_lock']['kubernetes']:
        raise SetupError('更新前の版の控えが違います')
    results = {number: {'status': 'OK', 'reason': '今回の更新世代・稼働版・設定・復元清掃を照合', 'evidence': start['test_run']} for number in LIVE}
    if plan['before_lock']['kubernetes']['version'] == plan['target_lock']['kubernetes']['version']:
        results['O07-03'].update(status='対象なし', reason='今回の更新ではKubernetesの版が変わっていません')
    return results


######################################################################################################################################################
# rollback 関数
# 更新前の世代からの復元記録と、現在の旧版の稼働を結び付ける。
######################################################################################################################################################
def rollback(state):
    import apps
    from versions import version_health
    from backup.backup_store import RUN_PATTERN
    from confirmation.recovery.confirmation_operations import completed_operations
    start = private_json(upgrade_marker(state, 'confirmation-upgrade.json'))
    pending = state / 'upgrade-pending.json'
    if pending.exists() or pending.is_symlink():
        plan = private_json(pending)
        source = pending
    else:
        summary = private_json(state / 'upgrade-complete.json')
        if not re.fullmatch(RUN_PATTERN, summary.get('run', '')):
            raise SetupError('更新世代の形式が不正です')
        source = state / 'upgrades' / summary['run'] / 'complete.json'
        plan = private_json(source)
    if start.get('schema') != 1 or not re.fullmatch('test-[a-f0-9]{32}', start.get('test_run', '')):
        raise SetupError('更新試験の開始記録が不正です')
    if not re.fullmatch(RUN_PATTERN, plan.get('run', '')) or plan['run'] in start['existing'] or source.stat().st_mtime < start['started']:
        raise SetupError('今回の更新世代ではありません')
    if plan.get('commit') != start['commit'] or plan.get('cluster_uid') != (state / 'cluster-uid').read_text().strip():
        raise SetupError('更新対象の資材またはクラスタが違います')
    if not re.fullmatch(RUN_PATTERN, plan.get('backup', '')) or not re.fullmatch('[a-f0-9]{40}', plan.get('previous_commit', '')):
        raise SetupError('更新前の復元元が不正です')
    fingerprint = hashlib.sha256(apps.SETTINGS.read_bytes()).hexdigest()
    import yaml
    prior = yaml.safe_load((state / 'upgrades' / plan['run'] / 'versions_rollback.yml').read_bytes())
    if prior['previous_commit'] != plan['previous_commit'] or plan['previous_commit'] == plan['commit'] or 'verify-before' not in plan['complete']:
        raise SetupError('更新前の資材と退避の確認記録が違います')
    records = sorted((state / 'operations').glob('*/restore-complete.json'), key=lambda item: item.parent.name, reverse=True)
    if not records:
        return {'O08-02': {'status': '未確認', 'reason': '復元完了の記録がありません'}}
    restored = private_json(records[0])
    if records[0].stat().st_mtime < start['started'] or restored['source_run'] != plan['backup']:
        raise SetupError('今回の更新前の退避から復元されていません')
    checks = completed_operations(state, fingerprint, yaml.safe_load(apps.SETTINGS.read_bytes()), restoration=records[0])
    if checks.get('B05-01', {}).get('status') != 'OK':
        raise SetupError('本番の復元が完了していません')
    if version_health.actual(plan['before_lock'], plan['previous_commit']):
        raise SetupError('更新前の版で稼働していません')
    from game.minecraft.minecraft_initial import verify_runtime
    verify_runtime()
    return {'O08-02': {'status': 'OK', 'reason': '更新前の退避・復元記録・旧版の実稼働を照合', 'evidence': start['test_run']}}


######################################################################################################################################################
# retired 関数
# 道具の更新を行う旧workflowが残っていないことを調べる。
######################################################################################################################################################
def retired():
    import apps
    for name in ('local-tools-auto-update.yml', 'pre-commit-autoupdate.yml'):
        if (apps.ROOT / '.github/workflows' / name).exists():
            raise SetupError('旧道具更新workflowが残っています')
    return {'O10-01': {'status': 'OK', 'reason': '旧道具更新workflowがないことを照合'}}


######################################################################################################################################################
# periodic 関数
# 手動の雛形を一度だけ起動し、完了と後片付けを確認する。
######################################################################################################################################################
def periodic(state, *, manual=False):
    import copy
    import apps
    from confirmation.recovery.confirmation_cleanup import remember; from confirmation.recovery.confirmation_cleanup import cleanup
    journal = state / 'confirmation-resources.json'
    source = 'minecraft-rcon-bluemap-reload'
    if manual:
        from confirmation.recovery.confirmation_cleanup import read
        if read(journal):
            raise SetupError('確認試験の後片付けが未完了です')
    cron = apps.resource('cronjob', source, 'minecraft')
    if cron['spec'].get('suspend') is not True or cron['metadata']['name'] != source:
        raise SetupError('手動用の雛形が停止設定ではありません')
    owner = uuid.uuid4().hex
    name = 'test-confirmation-' + owner[:16]
    job = {'apiVersion': 'batch/v1', 'kind': 'Job', 'metadata': {'name': name, 'namespace': 'minecraft', 'annotations': {'confirmation-owner': owner}}, 'spec': copy.deepcopy(cron['spec']['jobTemplate']['spec'])}
    job['spec']['activeDeadlineSeconds'] = 180 if manual else 300
    job['spec']['backoffLimit'] = 0
    remember(journal, 'job', name, 'minecraft', owner)
    try:
        apps.kubectl('create', '-f', '-', data=json.dumps(job).encode())
        try:
            apps.kubectl('-n', 'minecraft', 'wait', '--for=condition=Complete', 'job/' + name, '--timeout=180s' if manual else '--timeout=330s')
        finally:
            if manual:
                print(apps.kubectl('-n', 'minecraft', 'logs', 'job/' + name).stdout.decode(), end='')
        done = apps.resource('job', name, 'minecraft')
        if done['metadata'].get('annotations', {}).get('confirmation-owner') != owner or done.get('status', {}).get('succeeded') != 1:
            raise SetupError('定期処理の今回の完了を確認できません')
    finally:
        cleanup(journal)
    if apps.resource('cronjob', source, 'minecraft')['spec'].get('suspend') is not True:
        raise SetupError('再読込みの雛形が停止設定ではありません')
    return {'O10-02': {'status': 'OK', 'reason': '停止設定のBlueMapを一度だけ実行し、完了と回収を確認'}}


######################################################################################################################################################
# refused 関数
# 更新前の実稼働を読み、標準入力を拒否に固定した本体処理の前後を比べる。
######################################################################################################################################################
def refused(settings, state):
    import io
    import sys
    import apps
    from versions import upgrade
    from versions import version_health
    from unittest.mock import patch
    pending = state / 'upgrade-pending.json'
    if pending.exists() or pending.is_symlink():
        raise SetupError('更新途中では拒否試験を実行できません')
    previous = upgrade.deployed_revision()
    target = upgrade.argocd_apply.approved_revision()
    if previous == target:
        return {'O07-01': {'status': '対象なし', 'reason': '承認commitと配備commitに差がないため拒否試験の対象がありません'}}
    lock = upgrade.release_at(previous)
    if version_health.actual(lock, previous):
        raise SetupError('拒否前の稼働版が旧版と一致しません')

    ##################################################################################################################################################
    # snapshot 関数
    # 秘密の内容は残さず、設定の検証値と処理世代の一覧を比較する。
    ##################################################################################################################################################
    def snapshot():
        markers = {
            name: hashlib.sha256((state / name).read_bytes()).hexdigest() if (state / name).is_file() else None
            for name in ('upgrade-complete.json', 'upgrade-pending.json', 'current-settings.yml', 'apps-ready', 'operations-ready')
        }
        markers['settings'] = hashlib.sha256(apps.SETTINGS.read_bytes()).hexdigest()
        markers['generations'] = sorted(str(path.relative_to(state)) for folder in ('upgrades', 'operations') for path in (state / folder).glob('*'))
        return markers
    before = snapshot()
    rejected = False
    with patch.object(sys, 'stdin', io.StringIO('')):
        try:
            upgrade.run(settings, state)
        except SetupError as error:
            if str(error) != '更新を開始していません':
                raise
            rejected = True
    if not rejected or snapshot() != before or upgrade.deployed_revision() != previous or version_health.actual(lock, previous):
        raise SetupError('更新拒否の前後で記録または稼働版が変わりました')
    return {'O07-01': {'status': 'OK', 'reason': '承認済み変更に対する実処理の拒否と旧版の維持を照合', 'evidence': 'test-' + uuid.uuid4().hex}}
