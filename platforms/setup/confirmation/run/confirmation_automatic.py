######################################################################################################################################################
# ファイル   : confirmation_automatic.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""変更後と毎週の確認を共有し、前回の変更試験の日付を保持する。"""
import contextlib
import io
import json
import re
import time
from pathlib import Path
import signal
import uuid

from core.automation_runtime import private_write
from security.ssh_keys import SetupError



WEEKLY = ('H01-01', 'H01-02', 'H01-03', 'K01-01', 'K01-02', 'K02-01', 'K02-03', 'K03-01', 'K03-02', 'K04-01', 'K04-02', 'K05-01', 'K05-02', 'M01-01', 'M01-02', 'M02-04', 'M03-04', 'M05-04', 'M05-05', 'N04-01')
MAPS = tuple('M06-' + str(i).zfill(2) for i in range(1, 13))
ISOLATED = tuple(p + str(i).zfill(2) for p, n in [('M02-', 3), ('M03-', 3), ('M04-', 4), ('M05-', 3), ('M07-', 4)] for i in range(1, n + 1))
SECURITY = tuple('S01-' + str(i).zfill(2) for i in range(1, 10)) + ('S04-03', 'S04-04')
REVIEWS = ('S07-01', 'S07-02', 'S07-03')
WEEKLY += REVIEWS
WEEKLY += MAPS + ISOLATED + SECURITY + ('H04', 'B04-06', 'B08-01', 'N01-01', 'O10-01', 'O07-01', 'B08-03', 'O06-01', 'O06-02')
LOGINS = ('W01-01', 'W01-02', 'W01-03', 'W03-01', 'W04-01', 'W04-02', 'W04-03', 'W05-01', 'W05-02', 'W06-01', 'W06-02', 'W06-03')
LOGINS += ('W01-10',)
BOUNDARIES = ('S04-05', 'O14-01', 'N04-03', 'N05-05')
INFRASTRUCTURE = ('K06-03', 'K07-03')
TRIAL = ('M11-01', 'M11-02', 'M11-05')
WEEKLY += BOUNDARIES + INFRASTRUCTURE + TRIAL
WEEKLY += LOGINS + ('W01-09', 'W01-13', 'W01-18')
RESTORE = tuple(['B01-01', 'B01-02'] + ['B02-' + str(i).zfill(2) for i in range(1, 4)] + ['B03-' + str(i).zfill(2) for i in range(1, 4)] + ['B04-' + str(i).zfill(2) for i in range(1, 6)])
RESTORE += ('W01-14',)
POST = {
    'rebuild': ('O12-04', 'R02-01', 'R02-02'),
    'apply-settings': ('O01-01', 'O12-01'),
    'rotate-passwords': ('O12-02',) + tuple('O02-' + str(i).zfill(2) for i in range(1, 21) if i not in (14, 15)),
    'operations': RESTORE,
    'restore-verify': RESTORE,
    'restore-apps': ('B05-01', 'B05-02', 'O12-03'),
    'update': ('O03-01',),
    'upgrade': ('O05-02', 'O07-02', 'O07-03', 'O08-03'),
    'reboot-vms': ('H05-01', 'H05-02', 'H05-03', 'K02-02', 'K04-03'),
    'minecraft-stop': ('M08-01', 'W01-11'),
    'minecraft-start': ('M08-02', 'O10-02', 'W01-11'),
    'resource-baseline': ('M09-01',),
    'refresh-resource': ('M09-02',),
    'cleanup-resource': ('M09-03',),
    'cleanup-retired-backups': ('B08-02',),
    'sync-repository': ('R05-01',),
    'proxmox': ('H02-01',) + tuple('H03-' + str(i).zfill(2) for i in range(1, 10)),
    'collect-keys': ('H03-10',)
}
CONFIGURATION = tuple('O13-' + str(i).zfill(2) for i in range(1, 9))
POST['rotate-passwords'] += CONFIGURATION
POST['apply-settings'] += CONFIGURATION
CHANGES = set(POST) | {'backup', 'backup-minecraft', 'refresh-resource', 'minecraft-start', 'reboot-vms', 'update-containerd', 'sync-repository', 'restore-monthly', 'resource-baseline', 'cleanup-restore', 'cleanup-initial', 'cleanup-resource', 'cleanup-retired-backups', 'prune-backups'}
SCHEDULES = {'confirmation-production.yml': 9 * 86400, 'version-proposal.yml': 9 * 86400, 'public-health.yml': 6 * 3600}


######################################################################################################################################################
# Interruptedクラス
# 時間切れと終了要求を通常の例外処理で止めず、最外層で回収する。
######################################################################################################################################################
class Interrupted(BaseException):
    pass


######################################################################################################################################################
# read 関数
# 所有者限定の記録を読み、不正な記録は空として扱わない。
######################################################################################################################################################
def read(path):
    from confirmation.recovery.confirmation_operations import private_json
    return private_json(path) if path.exists() else {}


######################################################################################################################################################
# status 関数
# 未実施や未知の値を合格へ変換しない。
######################################################################################################################################################
def status(value):
    if isinstance(value, dict):
        value = value.get('status')
    if value is True or value == 'OK':
        return 'OK'
    if value is False or value == 'NG':
        return 'NG'
    if value == '対象なし':
        return value
    return '未確認'


######################################################################################################################################################
# observe 関数
# 本番の読取りと、所有者記録付きの隔離処理を順番に実行する。
######################################################################################################################################################
def observe(settings, state, extended=True, selection=None):
    from confirmation.run import confirmation_suite; from confirmation.run import confirmation_readonly; from confirmation.recovery import confirmation_machine; from confirmation.game import confirmation_game
    from confirmation.configuration import confirmation_security; from confirmation.recovery import confirmation_operations; from confirmation.configuration import confirmation_versions; from confirmation.external import confirmation_screen
    from confirmation.recovery.confirmation_cleanup import cleanup; from confirmation.recovery.confirmation_cleanup import clean
    from maintenance.health_operations import check
    from security import review_checks
    from confirmation.configuration.confirmation_homepage import deployed; from confirmation.configuration.confirmation_homepage import direct_denied
    started = time.monotonic()
    values = {}
    groups = [
        (('W01-09',), deployed),
        (('W01-13',), lambda: direct_denied(settings)),
        (('H01-01', 'H01-02', 'H01-03'), lambda: confirmation_machine.physical(settings)),
        (('K01-01', 'K03-01', 'K03-02', 'K05-01', 'K05-02'), lambda: confirmation_suite.kubernetes(settings)),
        (('K01-02', 'K02-01'), lambda: confirmation_readonly.inventory(settings)),
        (('K04-01', 'K04-02', 'K02-03'), lambda: confirmation_readonly.services(settings)),
        (('M01-01', 'M01-02'), confirmation_machine.minecraft),
        (('M02-04', 'M03-04', 'M05-04', 'M05-05'), lambda: confirmation_game.production(settings)),
        (('N04-01',), lambda: {'N04-01': confirmation_operations.timers(settings, state)}),
        (('H04',), lambda: routes(settings)),
        (SECURITY, lambda: confirmation_security.probe(settings)),
        (REVIEWS, lambda: review_checks.probe(settings)),
        (('N01-01',), lambda: {'N01-01': check(settings, state) is None}),
        (('O10-01',), confirmation_versions.retired),
        (MAPS, lambda: confirmation_screen.maps_only(settings)),
        (LOGINS, lambda: confirmation_screen.login_only(settings))
    ]
    if extended:
        from confirmation.configuration.confirmation_homepage_isolated import run as homepage_isolated
        from confirmation.configuration.confirmation_boundaries import observations
        groups += [
            (BOUNDARIES, lambda: observations(settings, BOUNDARIES if selection is None else selection)),
            (('W01-18',), lambda: homepage_isolated(state)),
            (('B04-06',), lambda: {'B04-06': confirmation_operations.host_archives(settings, state)}),
            (('B08-01',), lambda: {'B08-01': confirmation_operations.restored_resources_absent(settings, state)}),
            (('O07-01',), lambda: confirmation_versions.refused(settings, state)),
            (('O06-01', 'O06-02'), lambda: proposals(settings, state)),
            (INFRASTRUCTURE, lambda: infrastructure(settings, state)),
            (ISOLATED + TRIAL, lambda: measured_trial(settings, state, started))
        ]
    cleanup(state / 'confirmation-resources.json')
    from confirmation.run.confirmation_weekly_proof import MUSIC
    music = settings.get('features', {}).get('smb') is not False
    for numbers, action in groups:
        if selection is not None:
            numbers = tuple(key for key in numbers if key in selection)
            if not numbers:
                continue
        if not music:
            values.update({key: '対象なし' for key in MUSIC.intersection(numbers)})
            numbers = tuple(key for key in numbers if key not in MUSIC)
            if not numbers:
                continue
        try:
            observed = action()
            values.update({key: status(observed.get(key)) for key in numbers})
        except Exception:
            values.update({key: 'NG' for key in numbers})
    try:
        from confirmation.game.trial_control import absent
        if extended:
            values['B08-03'] = status(clean(state) and absent(settings, state))
        if extended and 'M11-05' in values and (values['B08-03'] != 'OK' or time.monotonic() - started >= 85 * 60):
            values['M11-05'] = 'NG'
    except Exception:
        if extended:
            values['B08-03'] = 'NG'
            values['M11-05'] = 'NG'
    return values


######################################################################################################################################################
# routes 関数
# 六台全ての登録と実接続がそろうまで合格にしない。
######################################################################################################################################################
def routes(settings):
    from confirmation.run.confirmation_readonly import snapshot
    routes = snapshot(settings, samples=False)['routes']
    return {'H04': len(routes) == 6 and all(routes.values())}


######################################################################################################################################################
# proposals 関数
# 実際の提案実行に結び付け、提案を再起動せずにPRと証跡を読む。
######################################################################################################################################################
def proposals(settings, state):
    from datetime import datetime
    from confirmation.configuration.confirmation_proposals import latest; from confirmation.configuration.confirmation_proposals import observe
    run, _ = latest(settings, allow_empty=True)
    created = datetime.fromisoformat(run['created_at'].replace('Z', '+00:00')).timestamp()
    if time.time() - created > 9 * 86400:
        raise SetupError('提案の実行が古い状態です')
    path = state / 'confirmation-proposal-auto.json'
    previous = read(path)
    saved = {'schema': 1, 'test_run': 'test-' + uuid.uuid4().hex, 'commit': run['head_sha'], 'started': created - 1, 'prior': None, 'observed': previous.get('observed', [])}
    private_write(path, json.dumps(saved))
    return observe(settings, state, filename=path.name)


######################################################################################################################################################
# isolated 関数
# 週次と手動に共通の試験機で実行する。
######################################################################################################################################################
def isolated(settings, state):
    from confirmation.game.confirmation_isolated import run
    return run('weekly', state, settings)


######################################################################################################################################################
# prepare 関数
# 変更前の情報だけを保持し、準備失敗で変更処理を失敗にしない。
######################################################################################################################################################
def prepare(settings, state, action):
    context = {'started': time.time(), 'run': uuid.uuid4().hex}
    if action == 'minecraft-stop':
        try:
            from confirmation.configuration.confirmation_homepage import status_view
            context['homepage_up'] = status_view(settings, state, 'up', context['started'] - 300)
        except Exception:
            context['homepage_up'] = False
    try:
        if action == 'reboot-vms':
            from confirmation.run.confirmation_readonly import snapshot
            path = state / 'confirmation-reboot-auto.json'
            if (state / 'reboot-vms-pending.json').exists():
                context.update(read(path))
                if 'snapshot' not in context:
                    raise SetupError('再起動前の比較記録がありません')
            else:
                context['snapshot'] = snapshot(settings)
                private_write(path, json.dumps(context))
        if action == 'sync-repository':
            from confirmation.run.confirmation_collect import repository
            context['repository'] = {key: read_value() for key, read_value in repository(settings).items()}
        if action in ('rotate-passwords', 'apply-settings'):
            from core.automation_runtime import load_settings
            context['before'] = load_settings(state / 'current-settings.yml')
            try:
                from confirmation.configuration.confirmation_settings_cycle import prepare as cycle_prepare
                cycle_prepare(context['before'], state, revision())
            except Exception:
                context['cycle_failed'] = True
        if action == 'upgrade':
            from confirmation.configuration.confirmation_versions import begin; from confirmation.configuration.confirmation_versions import cleanup
            from bootstrap.argocd_apply import approved_revision
            cleanup(state, filename='confirmation-upgrade-auto.json')
            begin(state, approved_revision(), filename='confirmation-upgrade-auto.json')
    except Exception:
        context['prepare_failed'] = True
    return context


######################################################################################################################################################
# after 関数
# 変更の記録と終了コードを保ち、試験失敗は専用記録へ分離する。
######################################################################################################################################################
def after(settings, state, action, context):
    try:
        from core.automation_runtime import load_settings
        from apps import SETTINGS
        current = load_settings(SETTINGS)
        values = run(current, state, action=action, started=context['started'], locked=True, context=context)
        try:
            dispatch_result(current, state)
        except Exception:
            private_write(state / 'confirmation-notification-pending.json', '{}')
            notice(current, state, '確認試験の結果登録を開始できませんでした')
        return values
    except Exception:
        try:
            private_write(state / 'confirmation-automatic-detail.json', json.dumps({'at': time.time(), 'action': action, 'outcome': 'incomplete'}))
            notice(settings, state, '変更後の確認試験を開始できませんでした')
        except Exception:
            pass
        return {key: '未確認' for key in POST.get(action, ())}


######################################################################################################################################################
# fresh 関数
# 現在の排他区間に書かれた完了記録だけを受け付ける。
######################################################################################################################################################
def fresh(state, action, started):
    files = {
        'apply-settings': [state / 'settings-complete.json'],
        'rotate-passwords': [state / 'credentials-complete.json'],
        'update': [state / 'update-complete.json'],
        'operations': [state / 'restore-verified.json'],
        'restore-verify': [state / 'restore-verified.json'],
        'upgrade': [state / 'upgrade-complete.json'],
        'restore-apps': list((state / 'operations').glob('*/restore-complete.json')),
        'reboot-vms': [state / 'reboot-vms-complete.json'],
        'minecraft-stop': [state / 'minecraft-control.json'],
        'minecraft-start': [state / 'confirmation-minecraft-stop.json'],
        'resource-baseline': [state / 'resource-baseline.json'],
        'refresh-resource': list((state / 'operations').glob('*/resources-complete.json')),
        'cleanup-resource': list((state / 'operations').glob('*/resource-cleanup-complete.json')),
        'cleanup-retired-backups': list(state.glob('retired-backup-*.json'))
    }.get(action, [])
    return any(path.is_file() and not path.is_symlink() and path.stat().st_mtime >= started for path in files)


######################################################################################################################################################
# post 関数
# 今回の完了記録と現在の状態を照合し、古い成功を流用しない。
######################################################################################################################################################
def post(settings, state, action, started, context):
    from confirmation.recovery.confirmation_operations import probe
    keys = POST.get(action, ())
    if not keys:
        return {}
    source = context.get('source_action')
    if action in ('restore-apps', 'restore-verify'):
        from confirmation.recovery.confirmation_operations import full_source, private_json
        try:
            if context.get('source_uid'):
                return {}
            paths = list((state / 'operations').glob('*/restore-complete.json')) if action == 'restore-apps' else [state / 'restore-verified.json']
            current = [path for path in paths if path.is_file() and not path.is_symlink() and path.stat().st_mtime >= started]
            if not current and context.get('source_run'):
                return {}
            if len(current) != 1:
                return dict.fromkeys(keys, '未確認')
            value = private_json(current[0])
            if context.get('source_run') and context['source_run'] != value.get('source_run', value.get('run')):
                return {}
            if not full_source(state, value):
                return {}
        except (SetupError, OSError, ValueError, TypeError, KeyError):
            return {} if action == 'restore-apps' or context.get('source_run') else dict.fromkeys(keys, '未確認')
    if source == 'update-containerd' and context.get('legacy_containerd'):
        return legacy_results(state, started, context, keys)
    if source == 'restore-monthly':
        try:
            marker = state / 'monthly-restore-complete.json'
            run = read(marker)['run']
            if marker.stat().st_mtime < started or not run or context.get('monthly_run', run) != run or read(state / 'restore-verified.json')['run'] != run:
                return dict.fromkeys(keys, '未確認')
        except Exception:
            return dict.fromkeys(keys, '未確認')
    elif action not in ('minecraft-start', 'sync-repository') and not fresh(state, action, started):
        return dict.fromkeys(keys, '未確認')
    if context.get('prepare_failed'):
        return {key: '未確認' for key in keys}
    try:
        if action in ('minecraft-stop', 'minecraft-start'):
            from confirmation.game.confirmation_game_operations import probe as game
            values = game(state, keys)
            try:
                from confirmation.configuration.confirmation_homepage import transition
                values.update(transition(settings, state, action, started, context))
            except Exception:
                values['W01-11'] = None
            if action == 'minecraft-start':
                from confirmation.configuration.confirmation_versions import periodic
                values.update(periodic(state))
        elif action == 'refresh-resource':
            observation = read(state / 'confirmation-resource-auto.json')
            run = observation['run']
            import re
            from backup.backup_store import RUN_PATTERN
            if not re.fullmatch(RUN_PATTERN, run):
                raise SetupError('資源比較の実行識別子が不正です')
            path = state / 'operations' / run / 'resources-complete.json'
            completed = read(path)
            names = {'minecraft-server1', 'minecraft-server2'}
            valid = path.stat().st_mtime >= started and completed.get('refresh') is True and set(completed.get('complete', [])) == names
            valid = valid and not observation.get('failed') and set(observation.get('results', {})) == names and all(observation['results'].values())
            values = {'M09-02': valid}
        elif action in ('resource-baseline', 'cleanup-resource'):
            from confirmation.game.confirmation_game_operations import resources
            values = resources(state, keys)
        elif action == 'cleanup-retired-backups':
            from confirmation.recovery.confirmation_retired import verify
            markers = [p for p in state.glob('retired-backup-*.json') if not p.is_symlink() and p.stat().st_mtime >= started]
            values = {'B08-02': bool(markers) and all(verify(settings, state, read(p)['source_uid']) for p in markers)}
        elif action == 'reboot-vms':
            from confirmation.run.confirmation_readonly import compare; from confirmation.run.confirmation_readonly import snapshot
            completed = read(state / 'reboot-vms-complete.json')
            values = compare(context['snapshot'], snapshot(settings, previous=context['snapshot'].get('cephfs')), completed['complete'], completed.get('hosts'))
        elif action == 'sync-repository':
            from confirmation.run.confirmation_collect import repository
            current = {key: read_value() for key, read_value in repository(settings).items()}
            before = context['repository']
            expected = 'https://github.com/' + settings['github']['owner'] + '/' + settings['github']['repo'] + '.git'
            hosts = {'pve-0' + str(i) for i in range(1, 7)} | {'ubuntu-101', 'ubuntu-201', 'ubuntu-301'}
            valid = set(before) == set(current) == hosts | {'pods'} and before['pods'] == current['pods']
            for host in hosts:
                valid = valid and not current[host]['dirty'] and current[host]['commit'] == revision() and current[host]['origin'] == expected
                valid = valid and {k:v for k,v in before[host].items() if k not in ('commit','origin')} == {k:v for k,v in current[host].items() if k not in ('commit','origin')}
            target = Path.home() / 'Linux/platforms/setup/setup.sh'
            valid = valid and target.is_file() and target.resolve() == target and context.get('destination') == str(target)
            values = {'R05-01': valid and context.get('announced') == current['ubuntu-101']['commit']}
        elif action == 'restore-apps':
            import hashlib
            from apps import SETTINGS
            from confirmation.recovery.confirmation_operations import completed_operations
            values = completed_operations(state, hashlib.sha256(SETTINGS.read_bytes()).hexdigest(), settings, restoration=current[0])
        elif action == 'upgrade':
            from confirmation.configuration.confirmation_versions import observe
            values = observe(state, filename='confirmation-upgrade-auto.json')
        else:
            values = dict(probe(state))
        if action in ('restore-verify', 'operations'):
            try:
                from confirmation.configuration.confirmation_homepage import restored
                values.update(restored(state))
            except Exception:
                values['W01-14'] = False
        if action == 'rotate-passwords' and context.get('before'):
            from confirmation.configuration.confirmation_credentials import probe as credentials
            results = credentials(context['before'], settings)
            values.update(results)
            try:
                rotation_checks(context['before'], settings, state, results)
                values['O12-02'] = probe(state).get('O12-02')
            except Exception:
                values['O12-02'] = None
        if action in ('rotate-passwords', 'apply-settings'):
            try:
                from confirmation.configuration.confirmation_settings_cycle import observe as cycle_observe
                if context.get('cycle_failed') or not context.get('before'):
                    raise SetupError('設定を戻す前の状態がありません')
                values.update(cycle_observe(settings, state, context['before'], revision()))
            except Exception:
                values.update({key: '未確認' for key in CONFIGURATION})
        result = {key: status(values.get(key)) for key in keys}
    except Exception:
        result = {key: 'NG' for key in keys}
    if settings.get('features', {}).get('smb') is False:
        for key in ('O02-16', 'K04-03'):
            if key in result:
                result[key] = '対象なし'
    return result


######################################################################################################################################################
# dispatch_result 関数
# 変更の記録を保持し、専用鍵で結果だけを登録する。
######################################################################################################################################################
def dispatch_result(settings, state):
    from confirmation.run.confirmation_results import publish, latest, git_client
    from confirmation.run.confirmation_suite import catalog
    items = catalog()
    pending = state / 'confirmation-publication.json'
    private_write(pending, json.dumps({'at': time.time()}))
    from maintenance.weekly import retry
    from confirmation.run.confirmation_results import csv_bytes
    sent = retry(settings, state)
    rows = latest(state, items)
    from confirmation.run.confirmation_weekly_proof import project
    project(settings, history(settings, state), rows, items)
    if sent is None or sent != csv_bytes(rows, items):
        publish(rows, items, git_client(settings))
    pending.unlink()


######################################################################################################################################################
# revision 関数
# 今回使う資材の識別子だけを記録する。
######################################################################################################################################################
def revision():
    import os
    import re
    from core.automation_runtime import command
    value = command(['git', 'rev-parse', 'HEAD'], cwd=Path(__file__).resolve().parents[4]).stdout.decode().strip()
    if not re.fullmatch('[a-f0-9]{40}', value):
        raise SetupError('資材の識別子が不正です')
    return value


######################################################################################################################################################
# history 関数
# 壊れた記録を一世代だけ退避し、不明な結果を合格へ戻さない。
######################################################################################################################################################
def history(settings, state):
    path = state / 'confirmation-automatic.json'
    try:
        value = read(path)
        if not isinstance(value, dict) or not isinstance(value.get('items', {}), dict) or any(not isinstance(row, dict) or row.get('status') not in ('OK', 'NG', '未確認') for row in value.get('items', {}).values()):
            raise ValueError()
        import math
        for row in value.get('items', {}).values():
            if 'commit' in row and (not isinstance(row['commit'], str) or not re.fullmatch('[a-f0-9]{40}', row['commit'])):
                raise ValueError()
            if 'at' in row and (type(row['at']) not in (int, float) or not math.isfinite(row['at']) or not 0 <= row['at'] <= 253402300799):
                raise ValueError()
        if value and value.get('catalog') != catalog_digest():
            private_write(state / 'confirmation-automatic-previous.json', json.dumps(value))
            return {'schema': 2, 'items': {}}
        return value
    except Exception:
        if path.is_symlink():
            raise SetupError('記録がリンクです')
        private_write(state / 'confirmation-automatic-corrupt.json', path.read_bytes())
        private_write(path, json.dumps({'schema': 1, 'items': {}}))
        try:
            notice(settings, state, '確認試験の記録が壊れたため未実施へ戻しました')
        except Exception:
            private_write(state / 'confirmation-notification-pending.json', '{}')
        return {'schema': 1, 'items': {}}


######################################################################################################################################################
# notice 関数
# 同じ異常は日次までに抑え、通知失敗では既読にしない。
######################################################################################################################################################
def notice(settings, state, kind, identity=None):
    from maintenance.health_operations import security_notify
    path = state / 'confirmation-notice.json'
    try:
        previous = read(path)
    except Exception:
        previous = {}
    sent = previous.get('sent', {})
    identity = identity or kind
    if time.time() - sent.get(identity, 0) < 86400:
        return
    if not settings.get('features', {}).get('discord', True):
        raise SetupError('通知が無効です')
    security_notify(settings, 'confirmation', 'WARNING', kind)
    pending = state / 'confirmation-notification-pending.json'
    if pending.is_file() and not pending.is_symlink():
        pending.unlink()
    sent[identity] = time.time()
    sent = {key: stamp for key, stamp in sent.items() if time.time() - stamp < 86400}
    private_write(path, json.dumps({'kind': kind, 'time': time.time(), 'sent': sent}))


######################################################################################################################################################
# record 関数
# 今回行った項目だけを更新し、変更していない項目の日付は保持する。
######################################################################################################################################################
def record(settings, state, action, started, context=None):
    path = state / 'confirmation-automatic.json'
    previous = history(settings, state)
    items = dict(previous.get('items', {}))
    selection = {'N01-01', 'N04-01'} if action in {'backup', 'backup-minecraft', 'prune-backups', 'cleanup-initial', 'cleanup-restore', 'cleanup-retired-backups', 'cleanup-resource'} else None
    values = {} if action == 'minecraft-stop' else observe(settings, state, extended=action == 'weekly', selection=selection)
    values.update(post(settings, state, action, started, context or {}))
    now = time.time()
    commit = revision()
    source = environment(state)
    for key, value in values.items():
        if value == '対象なし':
            continue
        items[key] = {'commit': commit, 'environment': source, 'status': value, 'reason': '' if value == 'OK' else missing_reason(key) if value == '未確認' else '今回の状態または完了記録を確認できません', 'at': now, 'action': action, 'run': (context or {}).get('run', str(started))}
    if values.get('W01-14') == 'OK':
        supplement = read(state / 'confirmation-homepage-restore.json')
        items['W01-14']['supplement'] = {key: supplement[key] for key in ('settings_present', 'image_present')}
    result = {'schema': 2, 'catalog': catalog_digest(), 'items': items, 'last_completed': now, 'action': action, 'started': started, 'last_weekly': previous.get('last_weekly'), 'weekly_proof': previous.get('weekly_proof')}
    if settings.get('features', {}).get('smb') is False:
        result['music_disabled_at'] = now
    elif 'music_disabled_at' in previous:
        result['music_disabled_at'] = previous['music_disabled_at']
    private_write(path, json.dumps(result))
    if any(key in values and values[key] != '対象なし' for key in CONFIGURATION) and (state / 'confirmation-settings-cycle/result.json').exists():
        from confirmation.configuration.confirmation_settings_cycle import finish
        finish(state)
    from confirmation.run.confirmation_weekly_proof import MUSIC_ITEMS
    skipped = MUSIC_ITEMS if settings.get('features', {}).get('smb') is False else set()
    old_problems = {key: row['status'] for key, row in previous.get('items', {}).items() if key not in skipped and row['status'] in ('NG', '未確認')}
    problems = {key: row['status'] for key, row in items.items() if key not in skipped and row['status'] in ('NG', '未確認')}
    if problems and ('NG' in values.values() or problems != old_problems):
        try:
            notice(settings, state, '確認試験: ' + ','.join(sorted(problems)[:8]) + ' / ' + str(len(problems)) + '件', identity='items:' + ','.join(sorted(key + ':' + value for key, value in problems.items())))
        except Exception:
            private_write(state / 'confirmation-notification-pending.json', json.dumps({'at': now}))
    return values


######################################################################################################################################################
# bounded 関数
# 終了要求と時間切れでもfinallyを通し、既存のsignal設定を戻す。
######################################################################################################################################################
@contextlib.contextmanager
def bounded():
    previous = {}
    timer = None
    import apps
    original_command = apps.command
    cleanup_deadline = None

    ##################################################################################################################################################
    # limited_command 関数
    # 中断後の回収要求を残り時間で打ち切り、後続の削除も期限を延ばさない。
    ##################################################################################################################################################
    def limited_command(args, **kwargs):
        if cleanup_deadline is not None:
            remaining = cleanup_deadline - time.monotonic()
            if remaining <= 0:
                raise Interrupted('回収期限を過ぎました。所有記録を保持します')
            kwargs['timeout'] = min(kwargs.get('timeout', 3600), remaining)
        return original_command(args, **kwargs)

    ##################################################################################################################################################
    # stop 関数
    # 終了シグナルを中断例外に変えて回収処理へ渡す。
    ##################################################################################################################################################
    def stop(signum, frame):
        nonlocal cleanup_deadline
        if cleanup_deadline is None:
            cleanup_deadline = time.monotonic() + 480
            if hasattr(signal, 'setitimer'):
                signal.setitimer(signal.ITIMER_REAL, 480)
        raise Interrupted('確認試験を中断しました')
    try:
        apps.command = limited_command
        for name in ('SIGTERM', 'SIGINT'):
            number = getattr(signal, name)
            previous[number] = signal.signal(number, stop)
        if hasattr(signal, 'setitimer'):
            previous[signal.SIGALRM] = signal.signal(signal.SIGALRM, stop)
            timer = signal.setitimer(signal.ITIMER_REAL, 85 * 60)
        yield
    finally:
        apps.command = original_command
        if timer is not None:
            signal.setitimer(signal.ITIMER_REAL, *timer)
        for number, handler in previous.items():
            signal.signal(number, handler)


######################################################################################################################################################
# schedule_due 関数
# 遅延したscheduleが昼の点検や利用時間へ入り込むことを防ぐ。
######################################################################################################################################################
def schedule_due(action):
    from maintenance.schedules import due
    import os
    return action != 'weekly' or os.environ.get('LINUX_CONFIRMATION') != 'scheduled' or due(time.time())


######################################################################################################################################################
# run 関数
# 他の処理中は即時見送り、変更処理の終了コードを上書きしない。
######################################################################################################################################################
def run(settings, state, action='weekly', started=None, locked=False, context=None):
    started = time.time() if started is None else started
    capture = io.StringIO()
    outcome = 'incomplete'
    try:
        from maintenance import weekly, schedules
        if not schedule_due(action) and not weekly.eligible(settings, state, time.time()):
            raise SetupError('定期確認の開始時間を過ぎました')
        with contextlib.redirect_stdout(capture), contextlib.redirect_stderr(capture), bounded():
            with contextlib.ExitStack() as stack:
                if not locked:
                    from core.operation_lock import acquire
                    lock = state / 'running.lock'
                    if lock.is_symlink():
                        raise SetupError('排他の記録が不正です')
                    if not lock.exists():
                        private_write(lock, '')
                    stream = stack.enter_context(lock.open('a'))
                    acquire(stream, timeout=0)
                if action == 'weekly' and __import__('os').environ.get('LINUX_CONFIRMATION') == 'scheduled':
                    saved = history(settings, state)
                    stamp = saved.get('last_weekly')
                    if schedules.same_week(stamp, time.time()):
                        outcome = 'already-complete'
                        return {}
                if any(path.name not in ('confirmation-notification-pending.json', 'confirmation-ci-pending.json') for path in state.glob('*-pending.json')) or ((state / 'minecraft-control.json').exists() and action != 'minecraft-stop') or (state / 'minecraft/configuration-pending.json').exists():
                    raise SetupError('保守中')
                if action == 'weekly':
                    commit, digest = revision(), catalog_digest()
                    from maintenance.recurring import observe as recurring
                    recurring(settings, state, 'weekly')
                try:
                    values = record(settings, state, action, started, context)
                finally:
                    from confirmation.recovery.confirmation_cleanup import cleanup
                    cleanup(state / 'confirmation-resources.json')
                if action == 'weekly':
                    weekly.complete(settings, state, values, started, commit, digest)
                outcome = 'complete'
                try:
                    pr_results(settings, state)
                except Exception:
                    from maintenance.result_recovery import changed
                    changed(state)
                return values
    except (Exception, Interrupted):
        outcome = "incomplete"
        try:
            notice(settings, state, '確認試験が実行されないか完了しませんでした')
        except Exception:
            pass
        return {key: '未確認' for key in WEEKLY + POST.get(action, ())}
    finally:
        try:
            private_write(state / 'confirmation-automatic-detail.json', json.dumps({'at': time.time(), 'action': action, 'outcome': outcome, 'detail': capture.getvalue()}))
        except Exception:
            pass


######################################################################################################################################################
# watch 関数
# サーバーのhealthからActionsの予定欠落を独立して検出する。
######################################################################################################################################################
def watch(settings, state, latest_runs=None):
    from versions.version_health import github
    problems = []
    try:
        from confirmation.recovery.confirmation_cleanup import cleanup
        cleanup(state / 'confirmation-resources.json')
    except Exception:
        problems.append('cleanup')
    now = time.time()
    try:
        saved = history(settings, state)
    except Exception:
        saved = {}
    if (state / 'operations-ready').is_file():
        try:
            from core.automation_runtime import command
            for mode in ('is-enabled', 'is-active'):
                command(['systemctl', mode, '--quiet', 'linux-confirmation.timer'], timeout=15)
        except Exception:
            problems.append('confirmation-timer')
    if (state / 'confirmation-ci-pending.json').exists():
        problems.append('CI-result')
    if (state / 'confirmation-notification-pending.json').exists():
        problems.append('notification')
    try:
        prior = read(state / 'confirmation-schedules.json')
    except Exception:
        prior = {}
        problems.append('schedule-record')
    first = prior.get('first_seen', now if not saved.get('last_weekly') else now - 10 * 86400)
    repository_id = prior.get('repository_id')
    try:
        current_id = github(settings, '')['id']
        if not isinstance(current_id, int):
            raise ValueError()
        if repository_id is not None and current_id != repository_id:
            first = now
        repository_id = current_id
    except Exception:
        problems.append('repository')
    if now > first_due('confirmation-production.yml', first) and (not isinstance(saved.get('last_weekly'), (int, float)) or not 0 <= now - saved['last_weekly'] <= SCHEDULES['confirmation-production.yml']):
        problems.append('confirmation-production.yml')
    for name, age in SCHEDULES.items():
        if now <= first_due(name, first):
            continue
        try:
            rows = github(settings, '/actions/workflows/' + name + '/runs?event=schedule&branch=main&per_page=1')['workflow_runs']
            if schedule_missing(rows, now, age):
                problems.append(name)
        except Exception:
            problems.append(name)
    try:
        from maintenance.weekly import unsent
        if (state / 'confirmation-publication.json').exists() or unsent(state, saved, now):
            latest_runs = None
            dispatch_result(settings, state)
    except Exception:
        problems.append('result-publication')
    try:
        from maintenance.schedules import BADGE
        if latest_runs is None:
            latest_runs = github(settings, BADGE)['workflow_runs']
        if latest_runs is False or (latest_runs and latest_runs[0].get('conclusion') in ('failure', 'cancelled', 'timed_out', 'action_required', 'startup_failure', 'stale')):
            problems.append('result-publication')
    except Exception:
        problems.append('result-publication')
    try:
        private_write(state / 'confirmation-schedules.json', json.dumps({'at': now, 'first_seen': first, 'repository_id': repository_id, 'missing': sorted(set(problems))}))
    except Exception:
        problems.append('record')
    schedule_notice(settings, state, problems)


######################################################################################################################################################
# schedule_missing 関数
# 対象branchの成功が許容時間内にあるかを調べる。
######################################################################################################################################################
def schedule_missing(rows, now, age):
    from datetime import datetime
    if not rows or rows[0]['conclusion'] != 'success' or rows[0].get('head_branch') != 'main':
        return True
    elapsed = now - datetime.fromisoformat(rows[0]['created_at'].replace('Z', '+00:00')).timestamp()
    return not 0 <= elapsed <= age


######################################################################################################################################################
# schedule_notice 関数
# 試験通知の記録は本番の重複抑止と分ける。
######################################################################################################################################################
def schedule_notice(settings, state, problems, testing=False):
    if problems:
        prefix = '試験（公開監視の停止） ' if testing else ''
        notice(settings, state, prefix + '定期確認の実行または監視対象のscheduleが不足しています', identity='schedules:' + ','.join(sorted(set(problems))))


######################################################################################################################################################
# first_due 関数
# 最初の予定と六時間の猶予までは、未実行を異常にしない。
######################################################################################################################################################
def first_due(name, started):
    from datetime import datetime, timezone, timedelta
    current = datetime.fromtimestamp(started, timezone.utc)
    if name == 'confirmation-production.yml':
        from maintenance.schedules import deadline, slots
        return deadline(started if started < slots(started)[-1] + 60 else started + 7 * 86400)
    if name == 'public-health.yml':
        return started + 6 * 3600
    if name != 'version-proposal.yml':
        raise ValueError('監視対象が不明です')
    candidate = current.replace(hour=17, minute=20, second=0, microsecond=0)
    while candidate <= current or candidate.weekday() != 4:
        candidate += timedelta(days=1)
    return candidate.timestamp() + 6 * 3600


######################################################################################################################################################
# pr_results 関数
# mainの同じ資材に実行したCIだけを読み、試験時刻を現在へ置き換えない。
######################################################################################################################################################
def pr_results(settings, state):
    from datetime import datetime
    from versions.version_health import github
    from confirmation.run.confirmation_suite import catalog
    from confirmation.run.confirmation_results import save_latest
    import yaml
    commit = revision()
    rows = github(settings, '/actions/workflows/validate.yml/runs?event=push&branch=main&head_sha=' + commit + '&per_page=10')['workflow_runs']
    matching = [row for row in rows if row.get('head_sha') == commit and row.get('head_branch') == 'main' and row.get('event') == 'push' and row.get('status') == 'completed']
    if not matching:
        return
    run = matching[0]
    if not isinstance(run['id'], int):
        raise SetupError('CIの実行識別子が不正です')
    jobs = github(settings, '/actions/runs/' + str(run['id']) + '/jobs?per_page=100')
    workflow = yaml.safe_load(((Path(__file__).resolve().parents[4] / '.github/workflows/validate.yml')).read_text(encoding='utf-8'))
    expected = {job.get('name', key) for key, job in workflow['jobs'].items() if key not in ('codeql', 'codeql-main')}
    matrix = workflow['jobs']['codeql-main']
    for language in matrix['strategy']['matrix']['language']:
        expected.add(matrix['name'].replace('${{ matrix.language }}', language))
    # pushではPR・定期実行用の行列だけが展開前に見送られる。
    inactive = [row for row in jobs['jobs'] if row['conclusion'] == 'skipped' and (row['name'] == 'codeql' or row['name'].startswith('CodeQL review ('))]
    actual = [row for row in jobs['jobs'] if row not in inactive]
    passed = run['conclusion'] == 'success' and jobs['total_count'] == len(jobs['jobs']) and len(inactive) <= 1 and len(actual) == len(expected) and {row['name'] for row in actual} == expected and all(row['conclusion'] == 'success' for row in actual)
    from confirmation.run.confirmation_scenarios import SCENARIOS, WINDOWS
    from security.review_checks import windows_result
    other = windows_result(settings) if passed else None
    items = {}
    for item in catalog():
        key = item['id']
        if item['execution_class'] != '自動（PR）':
            continue
        value = passed and bool(SCENARIOS.get(key))
        if value and key in WINDOWS:
            value = other
        items[key] = dict(status=status(value), reason='Windowsの対象版の確認記録がありません' if value is None else '対象版の模擬検査')
    stamp = datetime.fromisoformat(run['updated_at'].replace('Z', '+00:00')).timestamp()
    if revision() != commit:
        return
    save_latest(settings, state, items, 'PR', at=stamp)
    pending = state / 'confirmation-ci-pending.json'
    from maintenance.result_recovery import current
    if revision() == commit and current(settings, state, commit) and pending.is_file() and not pending.is_symlink() and read(pending).get('commit') == commit:
        private_write(state / 'confirmation-publication.json', json.dumps({'at': time.time()}))
        pending.unlink()


######################################################################################################################################################
# infrastructure 関数
# 通常配置で稼働中のネットワークだけを読み取る。
######################################################################################################################################################
def infrastructure(settings, state):
    from confirmation.run.confirmation_evidence import observations
    return observations(settings, state, INFRASTRUCTURE)


######################################################################################################################################################
# measured_trial 関数
# 通常回収を含む残り時間がある時だけ試験機を作る。
######################################################################################################################################################
def measured_trial(settings, state, started):
    from confirmation.game.confirmation_isolated import run
    if time.monotonic() - started >= 53 * 60:
        return {}
    values = {}
    values.update(run('weekly', state, settings, evidence=values))
    return values


######################################################################################################################################################
# catalog_digest 関数
# 項目の意味が変わった回に以前の合格を引き継がない。
######################################################################################################################################################
def catalog_digest():
    import hashlib
    from confirmation.run.confirmation_suite import CATALOG
    return hashlib.sha256(CATALOG.read_bytes()).hexdigest()


######################################################################################################################################################
# environment 関数
# 手動の集計に使うため設定とクラスタの組を特定する。
######################################################################################################################################################
def environment(state):
    import hashlib
    from apps import SETTINGS
    try:
        return {'settings': hashlib.sha256(SETTINGS.read_bytes()).hexdigest(), 'uid': (state / 'cluster-uid').read_text().strip()}
    except OSError:
        return {}


######################################################################################################################################################
# rotation_checks 関数
# 新旧判定を変更対象と照合し、共有だけは既存の読み取り専用検査を使う。
######################################################################################################################################################
def rotation_checks(before, settings, state, results):
    from core.operations_runtime import Remote
    from confirmation.run import confirmation_records as records
    from confirmation.run.confirmation_collect import service_auth
    from maintenance.optional_services import enabled
    music = enabled(settings)['smb']
    plan = read(state / 'credentials-complete.json')
    old, new = Remote(before), Remote(settings)
    checks = {}
    for index, name in enumerate(sorted(new.hosts), 1):
        if old.hosts[name]['password'] != new.hosts[name]['password']:
            checks[name] = results.get(f'O02-{index:02}')
    paths = {
        10: 'databases.root_password', 16: 'applications.navidrome.admin_password',
        17: 'app_secrets.monitoring.grafana_admin_password', 18: 'argocd.admin_password',
        19: 'app_secrets.minecraft.rcon_password_server1', 20: 'app_secrets.minecraft.rcon_password_server2'
    }
    paths.update({10 + i: 'databases.database' + str(i) + '.password' for i in range(1, 4)})
    if not music:
        del paths[16]
    for index, path in paths.items():
        a, b = before, settings
        for key in path.split('.'):
            a, b = a[key], b[key]
        if a != b:
            checks[path] = results.get(f'O02-{index:02}')
    for source in (('smb', 'backup') if music else ('backup',)):
        field = 'password' if source == 'smb' else 'smb_password'
        if before.get(source, {}).get(field) == settings.get(source, {}).get(field):
            continue
        checks[source] = service_auth(settings, before, state, ['O13-08'], backup=source == 'backup').get('O13-08')
    folder, key = records.storage(state, True)
    records.save(folder, key, 'rotation.json', dict(plan=records.digest(plan), checks=checks))


######################################################################################################################################################
# missing_reason 関数
# 対象不在や観測不足のときに必要な証拠を示す。
######################################################################################################################################################
def missing_reason(number):
    return {
        'K02': '全対象PVCの読取検体・UID・volumeHandleを取得できません',
        'H05': '各機の起動、見張りの履歴または公開復帰時刻が不足しています',
        'O12': '管理機からの接続経路または変更対象の実測が不足しています',
        'B04': '同じ退避世代の鍵・検体または隔離APIの記録がありません',
        'M11': '904の起動・隔離または前後の負荷測定が不足しています',
        'K06': 'プールの実配備と対象Podを確認できません',
        'K07': '3機のTLS、名前解決または同一環境の冷起動記録が不足しています'
    }.get(number[:3], '今回の状態または完了記録を確認できません')


######################################################################################################################################################
# legacy_results 関数
# 旧版の再開では専用の世代と全機の完了を確認し、通常更新の証拠を使わない。
######################################################################################################################################################
def legacy_results(state, started, context, keys):
    import hashlib
    from versions.containerd_upgrade import NODES
    result = dict.fromkeys(keys, '未確認')
    try:
        path = state / 'containerd-complete.json'
        plan = read(path)
        if path.stat().st_mtime < started or not plan['run'] or plan['run'] != context.get('legacy_run'):
            return result
        if plan['complete'] != list(NODES) or plan['after'] != hashlib.sha256((state / 'current-settings.yml').read_bytes()).hexdigest():
            result['O07-02'] = 'NG'
    except Exception:
        pass
    return result
