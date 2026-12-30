######################################################################################################################################################
# ファイル   : confirmation_suite.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

from pathlib import Path
import sys
import argparse
from contextlib import ExitStack
import uuid
import hashlib
import json
import time

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

import yaml
from confirmation.run.confirmation_weekly_proof import MUSIC_ITEMS
from core.automation_runtime import private_write
from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[4]
CATALOG = (ROOT / 'docs/confirmation-test.yml')
SCREEN_RECORDS = frozenset(('W01-12', 'W01-15', 'W01-16', 'W01-17'))
GROUPS = ('cluster', 'screen', 'game', 'external', 'security', 'operations')


######################################################################################################################################################
# catalog 関数
# 項目番号の重複・必須欄・分類・実行入口の不備を拒否する。
######################################################################################################################################################
def catalog():
    document = yaml.safe_load(CATALOG.read_text(encoding='utf-8'))
    items = document.get('items') if isinstance(document, dict) else None
    if not isinstance(items, list) or not items:
        raise SetupError('確認試験の項目一覧が一致しません')
    phases = ('作り直し前', '作り直し後', '画面とゲーム')
    from confirmation.run.confirmation_automatic import WEEKLY; from confirmation.run.confirmation_automatic import POST
    from confirmation.run.confirmation_scenarios import SCENARIOS
    entries = {'自動（毎週）': set(WEEKLY), '自動（変更の直後）': {key for group in POST.values() for key in group}, '自動（PR）': set(SCENARIOS)}
    required = ('id', 'group', 'phase', 'command', 'category', 'requirement', 'description', 'execution_class', 'classification_reason', 'production_effect', 'limitation', 'coverage')
    seen = set()
    for item in items:
        if not isinstance(item, dict) or any(not isinstance(item.get(key), str) or (key != 'limitation' and not item[key].strip()) for key in required):
            raise SetupError('確認試験の必須欄が不正です')
        if item['id'] in seen or item['group'] not in GROUPS or item['phase'] not in phases:
            raise SetupError('確認試験の番号・分類・実施時期が不正です')
        seen.add(item['id'])
        kind = item['execution_class']
        if kind not in (*entries, 'コマンド（理由）') or not item['command'].startswith('./setup.sh '):
            raise SetupError('確認試験の分類または入口が不正です')
        if kind in entries and item['id'] not in entries[kind]:
            raise SetupError('確認試験に対応する自動処理がありません')
    for kind, numbers in entries.items():
        if numbers != {item['id'] for item in items if item['execution_class'] == kind}:
            raise SetupError('確認試験と自動処理の項目が一致しません')
    return items


######################################################################################################################################################
# identity 関数
# 現在の資材と項目一覧へ結果を結び付ける。
######################################################################################################################################################
def identity():
    from network.publication import rehearsal_identity
    from confirmation.recovery.confirmation_archive import source_identity
    digest = hashlib.sha256()
    root = Path(__file__).resolve().parents[3]
    for path in sorted(root.rglob('*')):
        if path.is_file() and path.name != 'settings_secret.yml' and path.suffix in ('.py', '.sh', '.yml', '.yaml', '.json', '.java', '.sql', '.xml', '.j2', '.cfg', '.txt', '.cjs', '.mjs', '.js', '.css', '.html'):
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(path.read_bytes())
    return dict(rehearsal_identity(), catalog=hashlib.sha256(CATALOG.read_bytes()).hexdigest(), tools=digest.hexdigest(), code=source_identity())


######################################################################################################################################################
# inactive_screens 関数
# 音楽共有の設定と項目書から、対象外の確認試験と理由を返す。
######################################################################################################################################################
def inactive_screens(settings, items):
    if (settings or {}).get('features', {}).get('smb') is not False:
        return {}
    return {
        item['id']: dict(status='対象なし', reason='音楽共有を使用しない設定です', phase=item['phase'])
        for item in items if item['id'] in MUSIC_ITEMS
    }


######################################################################################################################################################
# permit 関数
# NG、欠落、未知の番号、未確認番号の指定漏れを拒否する。
######################################################################################################################################################
def permit(record, expected_identity, allowed, *, timed=False, settings=None):
    definitions = catalog()
    phases = {item['id']: item['phase'] for item in definitions}
    expected = set(phases)
    skipped = inactive_screens(settings, definitions)
    items = record.get('items', {})
    if record.get('schema') != 1 or record.get('identity') != expected_identity or set(items) != expected:
        raise SetupError('現在の全項目の結果が必要です')
    unknown = set()
    for key, item in items.items():
        if key in SCREEN_RECORDS:
            if item.get('status') == '未実施' and timed:
                unknown.add(key)
                continue
            if item.get('action') != 'human-screen':
                raise SetupError('画面の確認記録がありません: ' + key)
        if key in skipped:
            if item != skipped[key]:
                raise SetupError('音楽共有の設定と確認試験の対象が違います: ' + key)
            continue
        if item.get('status') not in ('OK', 'NG', '未確認'):
            raise SetupError('結果の形式が違います')
        if item['status'] == 'NG':
            raise SetupError('NGが残っています: ' + key)
        if item['status'] == 'OK' and item.get('phase') != phases[key]:
            raise SetupError('実施時期が違います: ' + key)
        if item['status'] == '未確認':
            if not item.get('reason'):
                raise SetupError('未確認の理由がありません')
            unknown.add(key)
    if len(allowed) != len(set(allowed)) or set(allowed) != unknown:
        raise SetupError('承認された未確認番号を過不足なく指定してください')
    if record.get('cleanup') is not True:
        raise SetupError('後片付けの確認が完了していません')
    return True


######################################################################################################################################################
# kubernetes 関数
# 稼働状態を読み取り、確認できた責務だけを項目へ返す。
######################################################################################################################################################
def kubernetes(settings=None):
    from apps import kubectl

    ##################################################################################################################################################
    # read 関数
    # 名前と状態の照合に必要な一覧だけを取得する。
    ##################################################################################################################################################
    def read(kind):
        return json.loads(kubectl('get', kind, '-A', '-o', 'json').stdout)['items']
    nodes = read('nodes')
    apps = read('applications.argoproj.io')
    pvcs = read('pvc')
    deployments = read('deployments')
    pods = read('pods')
    wanted = {'ubuntu-101', 'ubuntu-201', 'ubuntu-301'}
    node_ok = {n['metadata']['name'] for n in nodes} == wanted and all(
        any(c.get('type') == 'Ready' and c.get('status') == 'True' for c in n.get('status', {}).get('conditions', []))
        for n in nodes
    )
    # 実manifestとの期待一覧照合がないPod/PVCを全件合格にはしない。
    result = {'K01-01': node_ok}
    from confirmation.run.confirmation_readonly import capacity; from confirmation.run.confirmation_readonly import single_node_constraints
    result['K05-01'] = capacity(nodes, pods)
    result['K05-02'] = single_node_constraints(nodes, deployments, pods)
    for key, field, value in [('K03-01', 'sync', 'Synced'), ('K03-02', 'health', 'Healthy')]:
        from maintenance.optional_services import services
        required = set(services(settings or {}, ('homepage', 'navidrome', 'minecraft', 'monitoring', 'mariadb-phpmyadmin')))
        healthy = required <= {a['metadata']['name'] for a in apps} and all(
            a.get('status', {}).get(field, {}).get('status') == value for a in apps
        )
        if field == 'sync':
            from core.automation_runtime import command
            from apps import ROOT
            revision = command(['git', 'rev-parse', 'HEAD'], cwd=ROOT).stdout.decode().strip()
            healthy = healthy and all(a.get('status', {}).get('sync', {}).get('revision') == (a.get('spec', {}).get('source', {}).get('targetRevision') if a.get('spec', {}).get('source', {}).get('chart') else revision) for a in apps)
        result[key] = healthy
    # 明白な異常だけはNGとし、予定一覧がない場合の成功を作らない。
    if not pvcs or any(p.get('status', {}).get('phase') != 'Bound' for p in pvcs):
        result['K02-01'] = False
    if not deployments or not pods or any(
        p.get('status', {}).get('phase') != 'Succeeded' and (
            p.get('status', {}).get('phase') != 'Running' or
            not p.get('status', {}).get('containerStatuses') or
            not all(c.get('ready') is True for c in p['status']['containerStatuses'])
        ) for p in pods
    ):
        result['K01-02'] = False
    return result


######################################################################################################################################################
# run_group 関数
# 取得できない証拠を未確認にし、例外の内容は結果へ残さない。
######################################################################################################################################################
def run_group(group, phase, settings=None, numbers=None):
    selected = [item for item in catalog() if item['id'] not in SCREEN_RECORDS and item['group'] == group and item['phase'] == phase and (not numbers or item['id'] in numbers)]
    skipped = inactive_screens(settings, selected)
    selected = [item for item in selected if item['id'] not in skipped]
    result = {
        item['id']: {'status': '未確認', 'reason': item['limitation'], 'phase': phase}
        for item in selected
    }
    if not result:
        return skipped
    observed = {}
    if group == 'cluster' and settings is not None and any(key.startswith('H01-') for key in result):
        from confirmation.recovery.confirmation_machine import physical
        observed.update(physical(settings))
    if group == 'game' and settings is not None and any(key in result for key in ('M01-01', 'M01-02')):
        from confirmation.recovery.confirmation_machine import minecraft
        observed.update(minecraft())
    if group == 'game' and settings is not None and phase == '作り直し前':
        from confirmation.game.confirmation_game_operations import exercise as game_operations; from confirmation.game.confirmation_game_operations import resources; from confirmation.game.confirmation_game_operations import refresh
        observed.update(resources(Path.home() / '.local/state/linux-setup', result))
        if 'M09-02' in result:
            try:
                from confirmation.recovery.confirmation_operations import exclusive
                with exclusive(Path.home() / '.local/state/linux-setup'):
                    observed['M09-02'] = refresh(settings, Path.home() / '.local/state/linux-setup', phase)
            except Exception:
                observed['M09-02'] = False
        try:
            observed.update(game_operations(Path.home() / '.local/state/linux-setup', result))
        except Exception:
            observed.update({key: False for key in ('M08-01', 'M08-02') if key in result})
    if settings is not None:
        from confirmation.run.confirmation_evidence import observations as collect_evidence
        observed.update(collect_evidence(settings, Path.home() / '.local/state/linux-setup', result))
    isolated_items = {'M11-01', 'M11-02'} | {prefix + str(index).zfill(2) for prefix, count in [('M02-', 3), ('M03-', 3), ('M04-', 4), ('M05-', 3), ('M07-', 4)] for index in range(1, count + 1)}
    if group == 'game' and settings is not None and phase == '作り直し前' and isolated_items.intersection(result):
        from confirmation.game.confirmation_isolated import run
        try:
            from confirmation.recovery.confirmation_operations import exclusive
            state = Path.home() / '.local/state/linux-setup'
            with exclusive(state):
                observed.update(run(phase, state, settings, evidence=observed))
        except Exception:
            observed.update({key: False for key in isolated_items.intersection(result)})
    if group == 'game' and settings is not None and phase == '画面とゲーム':
        from confirmation.game.confirmation_game import production
        try:
            observed.update(production(settings))
        except Exception:
            observed.update({'M02-04': False, 'M03-04': False})
    if group == 'screen' and settings is not None and 'W01-09' in result:
        from confirmation.configuration.confirmation_homepage import deployed
        try:
            observed.update(deployed())
        except Exception:
            observed['W01-09'] = False
    if group == 'screen' and settings is not None and 'W01-13' in result:
        from confirmation.configuration.confirmation_homepage import direct_denied
        try:
            observed.update(direct_denied(settings))
        except Exception:
            observed['W01-13'] = None
    if group == 'screen' and settings is not None and 'W01-18' in result:
        from confirmation.configuration.confirmation_homepage_isolated import run as isolated_homepage
        try:
            observed.update(isolated_homepage(Path.home() / '.local/state/linux-setup'))
        except Exception:
            observed['W01-18'] = False
    if group == 'screen' and settings is not None:
        from confirmation.external.confirmation_screen import probe
        try:
            observed.update(probe(settings, phase))
        except Exception:
            observed.update({item['id']: False for item in selected if item['phase'] == phase and item['id'] not in ('W01-09', 'W01-13', 'W01-18')})
    if group == 'security' and settings is not None:
        from confirmation.configuration.confirmation_security import probe
        try:
            observed.update(probe(settings))
        except Exception:
            observed = {key: False for key in result if key.startswith('S01') or key in ('S04-03', 'S04-04')}
        if any(number.startswith('S07-') for number in result):
            from security import review_checks
            observed.update(review_checks.probe(settings, first='S07-02' in result))
    if group == 'cluster':
        if settings is not None and 'H04' in result:
            from confirmation.run.confirmation_automatic import routes
            observed.update(routes(settings))
        try:
            observed.update(kubernetes(settings))
            if settings is not None:
                from confirmation.run.confirmation_readonly import inventory; from confirmation.run.confirmation_readonly import services
                observed.update(inventory(settings))
                observed.update(services(settings))
        except Exception:
            for item in result.values():
                item['reason'] = '状態を取得できませんでした'
                if settings is not None:
                    item['status'] = 'NG'
    if group == 'operations' and settings is not None:
        if 'B08-03' in result:
            from confirmation.recovery.confirmation_cleanup import clean
            state = Path.home() / '.local/state/linux-setup'
            from confirmation.game.trial_control import absent
            observed['B08-03'] = clean(state) and absent(settings, state)
        if phase == '作り直し前' and {'O04-01', 'O04-02'}.intersection(result):
            from confirmation.run.confirmation_repository import exercise as repository
            try:
                observed.update(repository(settings, Path.home() / '.local/state/linux-setup', phase))
            except Exception:
                observed.update({'O04-01': None, 'O04-02': None})
        from confirmation.recovery.confirmation_operations import host_archives; from confirmation.recovery.confirmation_operations import restored_resources_absent; from confirmation.recovery.confirmation_operations import exclusive
        for key, function in [('B04-06', host_archives), ('B08-01', restored_resources_absent)]:
            if key in result:
                try:
                    with exclusive(Path.home() / '.local/state/linux-setup'):
                        observed[key] = function(settings, Path.home() / '.local/state/linux-setup')
                except Exception:
                    observed[key] = False
        from maintenance.health_operations import check
        from confirmation.external.notification_probe import probe
        operations = [('N01-01', lambda: check(settings, Path.home() / '.local/state/linux-setup'))] if 'N01-01' in result else []
        if 'N02' in result and settings.get('features', {}).get('discord', True):
            operations.append(('N02', lambda: probe(settings)))
        for key, operation in operations:
            try:
                returned = operation()
                observed[key] = key != 'N02' or returned.get('status') == 'ok'
            except Exception:
                observed[key] = False
        from confirmation.recovery.confirmation_operations import notifications; from confirmation.recovery.confirmation_operations import timers
        if phase == '作り直し前' and {'N03-01', 'N03-02'}.intersection(result):
            observed.update(notifications(settings))
        if 'N04-01' in result:
            try:
                observed['N04-01'] = timers(settings, Path.home() / '.local/state/linux-setup')
            except Exception:
                observed['N04-01'] = False
    if settings is not None and group in ('security', 'operations'):
        from confirmation.configuration.confirmation_boundaries import observations
        observed.update(observations(settings, result))
    for key, value in observed.items():
        if key in result:
            result[key] = {'status': '未確認' if value is None else 'OK' if value else 'NG', 'reason': '応答だけでは判定できません' if value is None else '', 'phase': phase}
    if settings is not None:
        from confirmation.run.confirmation_scenarios import run
        from confirmation.run.confirmation_scenarios import WINDOWS
        from security.review_checks import windows_result
        checks = run(result)
        if WINDOWS.intersection(checks):
            windows = windows_result(settings)
            for key in WINDOWS.intersection(checks):
                if windows is not True and checks[key]['status'] == 'OK':
                    checks[key] = dict(status='未確認' if windows is None else 'NG', reason='Windowsの対象版を確認できません')
        for key, value in checks.items():
            if result[key]['status'] != 'NG':
                result[key] = dict(value, phase=phase)
        if group == 'operations':
            from confirmation.configuration.confirmation_versions import rollback; from confirmation.configuration.confirmation_versions import retired; from confirmation.configuration.confirmation_versions import periodic; from confirmation.configuration.confirmation_versions import refused
            from confirmation.recovery.confirmation_operations import exclusive
            for number, operation in [('O07-01', lambda: refused(settings, Path.home() / '.local/state/linux-setup')), ('O08-02', lambda: rollback(Path.home() / '.local/state/linux-setup')), ('O10-01', retired), ('O10-02', lambda: periodic(Path.home() / '.local/state/linux-setup'))]:
                if number in result:
                    try:
                        with exclusive(Path.home() / '.local/state/linux-setup'):
                            result[number] = dict(operation()[number], phase=phase)
                    except Exception:
                        result[number] = {'status': 'NG', 'reason': '実記録・稼働状態・後片付けの確認に失敗', 'phase': phase}
        if group == 'operations' and {'O06-03', 'O09'}.intersection(result):
            from confirmation.configuration.confirmation_version_notice import observe as notices
            try:
                values = notices(settings, Path.home() / '.local/state/linux-setup')
            except Exception:
                values = {key: {'status': 'NG', 'reason': '版通知の実受信照合に失敗'} for key in ('O06-03', 'O09')}
            for key in {'O06-03', 'O09'}.intersection(result):
                result[key] = dict(values[key], phase=phase)
        if group == 'operations':
            from confirmation.recovery.confirmation_operations import probe
            for key, value in probe(Path.home() / '.local/state/linux-setup').items():
                if key in result and result[key]['status'] != 'NG':
                    result[key] = dict(value, phase=phase)
    return {**result, **skipped}


######################################################################################################################################################
# merge_observations 関数
# 同じ資材・設定・クラスタで採取した自動結果だけを実施時期ごとに取り込む。
######################################################################################################################################################
def merge_observations(state, record, items):
    from confirmation.run import confirmation_automatic as automatic
    for item in items:
        key = item['id']
        if key in SCREEN_RECORDS and record['items'][key].get('status') != 'NG':
            record['items'][key] = dict(status='未実施', reason='未実施', phase=item['phase'])
    if not (state / 'confirmation-automatic.json').exists():
        return
    saved = automatic.read(state / 'confirmation-automatic.json')
    if saved.get('catalog') != record['identity'].get('catalog'):
        return
    source = automatic.environment(state)
    if not source.get('uid') or source['settings'] != record['identity'].get('settings_sha256'):
        return
    commit = automatic.revision()
    for item in items:
        key = item['id']
        old = record['items'][key]
        if old.get('status') == '対象なし':
            continue
        row = saved.get('items', {}).get(key, {})
        if key in SCREEN_RECORDS and row.get('action') != 'human-screen':
            continue
        if row.get('commit') != commit:
            continue
        if old.get('status') == 'NG' and not (
            key in SCREEN_RECORDS and old.get('action') == 'human-screen' and row.get('status') == 'OK'
            and isinstance(row.get('at'), (int, float)) and 0 < old.get('at', 0) < row['at']
        ):
            continue
        if old.get('reason') == '実行が完了していません' or (item['phase'] == '作り直し前' and record.get('archived_source')):
            continue
        if row.get('environment') != source and row.get('action') != 'PR':
            continue
        if row.get('action') == 'PR' and item['execution_class'] != '自動（PR）':
            continue
        if row.get('status') not in ('OK', 'NG', '未確認') or not isinstance(row.get('at'), (int, float)):
            continue
        if key in MUSIC_ITEMS and row['at'] <= saved.get('music_disabled_at', 0):
            continue
        if not 0 < row['at'] <= time.time():
            continue
        if item['execution_class'] == '自動（毎週）' and time.time() - row['at'] > 8 * 86400:
            continue
        if key in SCREEN_RECORDS:
            record['items'][key] = dict(status=row['status'], at=row['at'], action='human-screen', reason='画面の確認記録', phase=item['phase'])
        else:
            record['items'][key] = {'status': row['status'], 'reason': row.get('reason') or '自動試験の記録', 'phase': item['phase']}


######################################################################################################################################################
# main 関数
# 計画、まとまり別の実行、承認済み未確認番号の照合を行う。
######################################################################################################################################################
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--group', choices=GROUPS)
    parser.add_argument('--screen-result', nargs=2, metavar=('番号', 'OK/NG'))
    parser.add_argument('--phase', choices=('作り直し前', '作り直し後', '画面とゲーム'))
    parser.add_argument('--item', action='append', default=[])
    parser.add_argument('--proposal-observation', choices=('before', 'after'))
    parser.add_argument('--upgrade-observation', choices=('before', 'after'))
    parser.add_argument('--plan', action='store_true')
    parser.add_argument('--finalize', action='store_true')
    parser.add_argument('--allow-unconfirmed', action='append', default=[])
    parser.add_argument('--output', type=Path)
    parser.add_argument('--snapshot', choices=('before', 'after'))
    parser.add_argument('--configuration-snapshot', choices=('before', 'after'))
    parser.add_argument('--comparison', choices=('configuration', 'protected', 'repository'))
    parser.add_argument('--comparison-mode', choices=('before', 'after'))
    parser.add_argument('--comparison-run')
    parser.add_argument('--comparison-store', type=Path)
    parser.add_argument('--temporary-settings', type=Path)
    parser.add_argument('--old-key', type=Path)
    parser.add_argument('--prior-settings', type=Path)
    parser.add_argument('--cleanup', action='store_true')
    parser.add_argument('--archive-before', action='store_true')
    parser.add_argument('--restore-before', action='store_true')
    parser.add_argument('--external-access', type=Path)
    parser.add_argument('--approved-external', action='store_true')
    parser.add_argument('--source-cluster')
    parser.add_argument('--source-run')
    parser.add_argument('--retired-cluster')
    parser.add_argument('--pc-receipt', type=Path)
    parser.add_argument('--pc-kind', choices=('keys', 'precheck', 'teardown'))
    parser.add_argument('--pc-run')
    parser.add_argument('--pc-old-keys', type=Path)
    args = parser.parse_args()
    if args.screen_result:
        key, verdict = args.screen_result
        if key not in SCREEN_RECORDS or verdict not in ('OK', 'NG') or len(sys.argv) != 4:
            parser.error('画面確認は対象の番号とOKまたはNGだけを指定してください')
    if args.proposal_observation:
        if args.group != 'operations' or args.phase != '作り直し前' or not args.item or set(args.item) - {'O06-01', 'O06-02'} or any((args.comparison, args.pc_receipt, args.finalize, args.cleanup, args.upgrade_observation)):
            parser.error('Proposal observation requires its own operation items')
    if args.upgrade_observation:
        from confirmation.configuration.confirmation_versions import LIVE
        if args.group != 'operations' or args.phase != '作り直し前' or not args.item or set(args.item) - set(LIVE) or any((args.comparison, args.pc_receipt, args.finalize, args.cleanup, args.prior_settings)):
            parser.error('Upgrade observation requires its own operation items before rebuilding')
    if args.pc_receipt or args.pc_kind or args.pc_run or args.pc_old_keys:
        groups = {'keys': ('cluster', '作り直し後'), 'precheck': ('operations', '作り直し前'), 'teardown': ('operations', '作り直し後')}
        ids = {'keys': {'H03-10'}, 'precheck': {'R01-01'}, 'teardown': {'R02-01', 'R02-02'}}
        if not args.pc_receipt or not args.pc_run or args.pc_kind not in groups or (args.group, args.phase) != groups[args.pc_kind] or not args.item or set(args.item) - ids[args.pc_kind]:
            parser.error('PCの記録、所属、対象項目と実施時期を揃えてください')
        if args.pc_kind == 'teardown' and not args.pc_old_keys:
            parser.error('解体前の鍵の専用フォルダが必要です')
        if any((args.comparison, args.snapshot, args.old_key, args.prior_settings, args.cleanup, args.finalize, args.archive_before, args.restore_before)):
            parser.error('PCの記録照合は他の操作と分けてください')
    if args.configuration_snapshot:
        parser.error('--comparison configurationと実行識別子を指定してください')
    if args.comparison or args.comparison_mode or args.comparison_run or args.temporary_settings:
        expected = {'configuration': ('operations', '作り直し前'), 'protected': ('cluster', '作り直し後'), 'repository': ('operations', '作り直し前')}
        if not args.comparison or not args.comparison_mode or not args.comparison_run or (args.group, args.phase) != expected[args.comparison]:
            parser.error('比較の対象、前後、識別子と実施時期を揃えてください')
        if any((args.finalize, args.cleanup, args.archive_before, args.restore_before, args.snapshot, args.old_key, args.prior_settings, args.external_access)):
            parser.error('前後比較は他の操作と分けてください')
        allowed = {'configuration': {'O13-' + str(index).zfill(2) for index in range(1, 9)}, 'protected': {'H02-01'}, 'repository': {'R05-01'}}
        if set(args.item) - allowed[args.comparison]:
            parser.error('比較対象の項目番号が違います')
    if args.retired_cluster and (args.group != 'operations' or args.phase not in ('作り直し後', '画面とゲーム') or not args.item or set(args.item) - {'B08-02'}):
        parser.error('旧退避の残存確認は作り直した後のB08-02だけです')
    if args.source_cluster or args.source_run:
        if not args.source_cluster or not args.source_run or args.item != ['R04-01'] or args.group != 'operations' or args.phase != '作り直し後':
            parser.error('旧クラスタの隔離復元は作り直した後のR04-01だけです')
    if args.old_key and (len(args.item) != 1 or args.item[0] not in {'H03-' + str(index).zfill(2) for index in range(1, 10)}):
        parser.error('旧鍵はH03の機器を一台ずつ指定してください')
    items = catalog()
    if set(args.item) - {i['id'] for i in items}:
        parser.error('未知の項目番号')
    if args.plan:
        for item in items:
            if (not args.group or item['group'] == args.group) and (not args.item or item['id'] in args.item):
                print(item['id'] + ': ' + item['command'] + ' / ' + item['limitation'])
        return 0
    if args.item:
        selected = [item for item in items if item['id'] in args.item]
        if any(item['group'] != args.group or item['phase'] != args.phase for item in selected):
            parser.error('項目のまとまりと実施時期が違います')
    if sum((args.finalize, args.cleanup, args.archive_before, args.restore_before)) > 1:
        parser.error('完了、後片付け、記録の引継ぎは一つずつ指定します')
    if not args.screen_result and (not args.output or (not args.finalize and not args.cleanup and not args.archive_before and not args.restore_before and (not args.group or not args.phase))):
        parser.error('--outputと、--group/--phaseまたは--finalizeが必要です')
    from core.automation_runtime import load_settings; from core.automation_runtime import require_controller
    from apps import SETTINGS
    settings = load_settings(SETTINGS)
    if args.comparison and args.comparison_mode == 'before':
        from confirmation.recovery.confirmation_comparison import directory; from confirmation.recovery.confirmation_comparison import exercise
        from core.automation_runtime import command
        from apps import ROOT
        if not args.comparison_store:
            parser.error('構築や同期で失われない所有者限定の比較記録先が必要です')
        if args.output.exists() or args.output.is_symlink():
            raise SetupError('出力先は新しいファイルを指定してください')
        store = directory(args.comparison_store)
        commit = command(['git', 'rev-parse', 'HEAD'], cwd=ROOT).stdout.decode().strip()
        result = exercise(settings, store, args.comparison_run, args.comparison, 'before', commit)
        private_write(args.output, json.dumps(result, ensure_ascii=False))
        return 1 if result['status'] == 'NG' else 0
    require_controller(settings)
    state = Path.home() / '.local/state/linux-setup'
    import fcntl
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = state / 'confirmation-running.lock'
    if lock_path.is_symlink():
        raise SetupError('試験のロック保存先が不正です')
    with lock_path.open('a') as lock, ExitStack() as cleanup_approval:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        import signal
        signal.signal(signal.SIGTERM, interrupted)
        result_path = state / 'confirmation-items.json'
        ready = state / 'confirmation-ready.json'
        if args.screen_result:
            from confirmation.run.confirmation_results import save_latest
            from confirmation.run.confirmation_automatic import environment
            from core.operation_lock import acquire
            running = state / 'running.lock'
            if running.is_symlink():
                raise SetupError('運用のロック保存先が不正です')
            with running.open('a') as operation:
                acquire(operation, timeout=0)
                if not environment(state).get('uid'):
                    raise SetupError('画面確認の対象環境を確認できません')
                ready.unlink(missing_ok=True)
                save_latest(settings, state, {key: verdict}, 'human-screen')
                private_write(state / 'confirmation-publication.json', json.dumps({'at': time.time()}))
                print(key + ' ' + verdict)
                return 0
        if args.output.exists() or args.output.is_symlink():
            raise SetupError('出力先は新しいファイルを指定してください')
        approval = None
        if args.group == 'external' and args.approved_external and args.external_access and ready.is_file() and not ready.is_symlink():
            approval = uuid.uuid4().hex
            temporary = state / ('confirmation-external-' + approval + '.json')
            ready.replace(temporary)
            cleanup_approval.callback(temporary.unlink, missing_ok=True)
        else:
            ready.unlink(missing_ok=True)
        current = identity()
        record = {
            'schema': 1, 'identity': current, 'cleanup': True,
            'items': {i['id']: {'status': '未実施' if i['id'] in SCREEN_RECORDS else '未確認', 'reason': '未実施', 'phase': i['phase']} for i in items}
        }
        if result_path.exists():
            from confirmation.recovery.confirmation_operations import private_json
            previous = private_json(result_path)
            if previous.get('identity') == current:
                record = previous
        skipped = inactive_screens(settings, items)
        if any(record['items'][key].get('status') == 'NG' for key in skipped):
            raise SetupError('対象外の項目にNGが残っています')
        record['items'].update(skipped)
        if args.archive_before or args.finalize:
            merge_observations(state, record, items)
        if args.archive_before:
            from confirmation.recovery.confirmation_archive import archive; from confirmation.recovery.confirmation_archive import transfer
            from confirmation.recovery.confirmation_cleanup import clean
            record['cleanup'] = clean(state)
            transfer(settings, 'save', archive(record, current, items, settings))
        elif args.restore_before:
            from confirmation.recovery.confirmation_archive import restore; from confirmation.recovery.confirmation_archive import transfer
            saved = transfer(settings, 'read')
            recovered = restore(saved, current, items, settings)
            if any(record['items'][number]['status'] != '未確認' and record['items'][number] != recovered[number] for number in recovered):
                raise SetupError('実施済みの結果を古い記録で置き換えられません')
            record['items'].update(recovered)
            record['archived_source'] = saved['source']
            record['items']['O12-04'] = {'status': 'OK', 'reason': '保護した機器の実行記録と処理・固定版・項目一覧を照合', 'phase': '作り直し後'}
            pending_archive = state / 'confirmation-archive-cleanup.json'
            private_write(pending_archive, json.dumps(saved, ensure_ascii=False))
            record['cleanup'] = False
            private_write(result_path, json.dumps(record, ensure_ascii=False))
            transfer(settings, 'remove', saved)
            pending_archive.unlink()
            record['cleanup'] = True
            private_write(result_path, json.dumps(record, ensure_ascii=False))
            from confirmation.run.confirmation_results import save_latest
            save_latest(settings, state, {'O12-04': record['items']['O12-04']}, 'command')
        elif args.cleanup:
            from confirmation.recovery.confirmation_cleanup import clean
            from confirmation.recovery.confirmation_restore import cleanup as cleanup_restore
            from confirmation.recovery.confirmation_operations import exclusive
            from confirmation.recovery.confirmation_compare import cleanup as cleanup_comparison
            from confirmation.run.confirmation_collect import cleanup_smb
            from confirmation.recovery.confirmation_comparison import directory
            from confirmation.recovery.confirmation_operations import private_json
            comparison_store = directory(args.comparison_store) if args.comparison_store else state
            pending_comparison = state / 'confirmation-compare-pending.json'
            if pending_comparison.exists() and private_json(pending_comparison).get('store') != str(comparison_store):
                raise SetupError('比較で使った記録先を指定してください')
            cleanup_smb(settings, comparison_store)
            cleanup_comparison(comparison_store)
            from confirmation.run.confirmation_receipts import cleanup as cleanup_receipt
            cleanup_receipt(state)
            pending_comparison.unlink(missing_ok=True)
            with exclusive(state):
                cleanup_restore(settings, state)
            from confirmation.configuration.confirmation_versions import cleanup as cleanup_versions
            cleanup_versions(state)
            from confirmation.configuration.confirmation_proposals import cleanup as cleanup_proposals
            cleanup_proposals(state)
            from confirmation.configuration.confirmation_version_notice import cleanup as cleanup_notices
            cleanup_notices(state)
            pending_archive = state / 'confirmation-archive-cleanup.json'
            if pending_archive.exists():
                from confirmation.recovery.confirmation_archive import transfer
                from confirmation.recovery.confirmation_operations import private_json
                transfer(settings, 'remove', private_json(pending_archive))
                pending_archive.unlink()
            if args.external_access:
                from confirmation.external.confirmation_external_repository import cleanup as cleanup_external; from confirmation.external.confirmation_external_repository import source_names
                access = load_settings(args.external_access)
                journal = state / 'confirmation-external-cleanup.json'
                if journal.exists():
                    access['source_names'] = source_names(settings)
                    cleanup_external(access, state)
            with exclusive(state):
                from confirmation.game.trial_control import recover
                recover(settings, state)
            record['cleanup'] = clean(state)
            private_write(result_path, json.dumps(record, ensure_ascii=False))
        elif args.finalize:
            from confirmation.recovery.confirmation_cleanup import clean
            record['cleanup'] = clean(state)
            for key, item in record['items'].items():
                if item['status'] == '未確認':
                    print(key + ': ' + item['reason'])
            permit(record, current, args.allow_unconfirmed, timed=True, settings=settings)
            record['approved_unknown'] = args.allow_unconfirmed
            private_write(ready, json.dumps(record, ensure_ascii=False))
        else:
            if args.allow_unconfirmed:
                parser.error('未確認番号の承認は--finalizeだけで指定します')
            selected = [item for item in items if item['group'] == args.group and item['phase'] == args.phase and (not args.item or item['id'] in args.item)]
            merge_observations(state, record, [i for i in selected if i['id'] in SCREEN_RECORDS])
            selected = [i for i in selected if i['id'] not in SCREEN_RECORDS]
            for item in selected:
                if item['id'] not in skipped:
                    record['items'][item['id']] = {'status': 'NG', 'reason': '実行が完了していません', 'phase': args.phase}
            record['cleanup'] = False
            private_write(result_path, json.dumps(record, ensure_ascii=False))
            collected = {} if args.comparison or args.pc_receipt or args.upgrade_observation or args.proposal_observation else run_group(args.group, args.phase, settings, args.item)
            if args.pc_receipt:
                from confirmation.run.confirmation_receipts import exercise as compare_receipt
                protected = record['items']['H02-01']['status'] == 'OK' and record['items']['H02-01']['phase'] == '作り直し後'
                if args.pc_kind == 'teardown' and not protected:
                    from confirmation.run.confirmation_receipts import protected_after
                    protected = protected_after(state, args.pc_receipt, args.pc_run)
                observed = compare_receipt(settings, state, args.pc_receipt, args.pc_kind, args.pc_run, args.pc_old_keys, protected)
                collected.update({key: dict(value, phase=args.phase) for key, value in observed.items()})
            if args.comparison:
                from confirmation.recovery.confirmation_comparison import directory; from confirmation.recovery.confirmation_comparison import exercise
                from confirmation.recovery.confirmation_operations import private_json
                from core.automation_runtime import command
                from apps import ROOT
                store = directory(args.comparison_store) if args.comparison_store else state
                temporary = None
                if args.temporary_settings:
                    if args.temporary_settings.is_symlink() or args.temporary_settings.stat().st_mode & 0o077:
                        raise SetupError('一時設定は所有者限定の通常ファイルが必要です')
                    temporary = load_settings(args.temporary_settings)
                pending_comparison = state / 'confirmation-compare-pending.json'
                if pending_comparison.exists() and private_json(pending_comparison).get('store') != str(store):
                    raise SetupError('別の比較記録の後片付けが残っています')
                private_write(pending_comparison, json.dumps({'store': str(store)}))
                commit = command(['git', 'rev-parse', 'HEAD'], cwd=ROOT).stdout.decode().strip()
                compared = exercise(settings, store, args.comparison_run, args.comparison, 'after', commit, temporary, args.temporary_settings, history_state=state)
                collected.update({key: dict(value, phase=args.phase) for key, value in compared.items()})
            if args.retired_cluster:
                from confirmation.recovery.confirmation_retired import verify
                from confirmation.recovery.confirmation_operations import exclusive
                for number, operation in [('B08-02', verify)]:
                    if number not in args.item:
                        continue
                    try:
                        with exclusive(state):
                            valid = operation(settings, state, args.retired_cluster)
                    except Exception:
                        valid = False
                    collected[number] = {'status': 'OK' if valid else 'NG', 'reason': '' if valid else '削除記録または残存の照合に失敗', 'phase': args.phase}
            if args.proposal_observation:
                from confirmation.configuration.confirmation_proposals import begin as begin_proposal; from confirmation.configuration.confirmation_proposals import observe as observe_proposal
                if args.proposal_observation == 'before':
                    begin_proposal(settings, state)
                    collected.update({key: {'status': '未確認', 'reason': '提案前の記録を保存。実workflowの照合が必要', 'phase': args.phase} for key in args.item})
                else:
                    try:
                        values = observe_proposal(settings, state)
                    except Exception:
                        values = {key: {'status': 'NG', 'reason': '今回のworkflow・PR・artifactの照合が不成立'} for key in args.item}
                    collected.update({key: dict(values[key], phase=args.phase) for key in args.item})
            if args.upgrade_observation:
                from confirmation.configuration.confirmation_versions import begin; from confirmation.configuration.confirmation_versions import observe
                from bootstrap.argocd_apply import approved_revision
                if args.upgrade_observation == 'before':
                    begin(state, approved_revision())
                    collected.update({key: {'status': '未確認', 'reason': '更新前の記録を保存。更新後の照合が必要', 'phase': args.phase} for key in args.item})
                else:
                    try:
                        values = observe(state)
                    except Exception:
                        values = {key: {'status': 'NG', 'reason': '今回の更新記録と稼働状態の照合が不成立'} for key in args.item}
                    collected.update({key: dict(values[key], phase=args.phase) for key in args.item})
            if args.source_cluster:
                from confirmation.recovery.confirmation_restore import exercise as restore_source
                from confirmation.recovery.confirmation_operations import exclusive
                try:
                    with exclusive(state):
                        pending = state / 'game-trial-cleanup.json'
                        if pending.exists() or pending.is_symlink():
                            raise SetupError('試験機904の回収後に復元してください')
                        restored = restore_source(settings, state, args.source_cluster, args.source_run)
                except Exception:
                    restored = False
                collected['R04-01'] = {'status': 'OK' if restored else 'NG', 'reason': '' if restored else '隔離復元または後片付けが完了しませんでした', 'phase': args.phase}
            if args.configuration_snapshot:
                if args.phase != '作り直し前' or args.group != 'operations':
                    raise SetupError('設定の前後比較は作り直す前の運用試験だけです')
                from confirmation.configuration.confirmation_configuration import capture
                observed = capture(settings, state, args.configuration_snapshot, current['tools'])
                collected.update({key: {'status': '未確認' if value else 'NG', 'reason': '管理対象の一部だけを比較。認証成否と設定全体の比較は不足', 'phase': args.phase} for key, value in observed.items()})
            if args.prior_settings:
                if args.phase != '作り直し前' or args.group != 'operations':
                    raise SetupError('新旧の認証の比較は作り直す前の運用試験だけです')
                from confirmation.configuration.confirmation_credentials import probe
                from confirmation.recovery.confirmation_operations import private_json
                before = load_settings(args.prior_settings)
                completed = private_json(state / 'credentials-complete.json')
                if completed.get('before_sha256') != hashlib.sha256(args.prior_settings.read_bytes()).hexdigest() or completed.get('settings_sha256') != current['settings_sha256']:
                    raise SetupError('変更前の設定が認証変更の記録と違います')
                collected.update({key: {'status': '未確認' if value is None else 'OK' if value else 'NG', 'reason': 'パスワード不要または認証応答を確認できません' if value is None else '', 'phase': args.phase} for key, value in probe(before, settings).items()})
            if args.group == 'external' and args.external_access:
                if args.phase != '画面とゲーム':
                    raise SetupError('外部試験は作り直した後だけです')
                from confirmation.external.confirmation_external import exercise; from confirmation.external.confirmation_external import validate_plan; from confirmation.external.confirmation_external import internal_controls; from confirmation.external.confirmation_external import require_timed_entry; from confirmation.external.confirmation_external import validate_access
                access = load_settings(args.external_access)
                from confirmation.external.confirmation_external_repository import source_names; from confirmation.external.confirmation_external_repository import preflight
                access['source_names'] = source_names(settings)
                validate_access(access)
                validate_plan(access['plan'], settings)
                from confirmation.recovery.confirmation_operations import private_json
                owner = private_json(state / 'cloudflare-access-owner.json')
                import re
                if not re.fullmatch(r'[a-z0-9-]+\.cloudflareaccess\.com', owner.get('team_domain', '')):
                    raise SetupError('本人確認先の所有記録がありません')
                access['plan']['access_team'] = owner['team_domain']
                require_timed_entry()
                preflight(access, state)
                from confirmation.external.confirmation_screen import configuration
                targets = configuration(settings, args.phase)['targets']
                from confirmation.external.confirmation_external_worker import card_digest
                from core.automation_runtime import NoRedirect
                import urllib.request
                with urllib.request.build_opener(NoRedirect()).open(targets['homepage']['url'] + '/information/config', timeout=10) as response:
                    access['plan']['cards'] = card_digest(response.read(1024 * 1024))
                access['plan']['maps'] = {f'W07-0{i+1}': targets['map' + str(i)]['maps'] for i in (1, 2)}
                controls = internal_controls(settings, state)
                if not approval:
                    raise SetupError('外部試験の前に未確認の番号を承認し、--finalizeで確認結果を保存してください')
                external = exercise(access, access['plan'], state, args.approved_external, approval=approval, settings=settings, controls=controls)
                controls['S03-01'] = all(controls.values()) and len(controls) == 11
                for key, value in controls.items():
                    if value is not True and external.get(key) != 'NG':
                        external[key] = '未確認'
                reasons = {'W07-04': '実ブラウザのログイン欄の描画を取得できません', 'W09-01': '初回と再開時の実効期限または閉鎖記録が不足しています', 'W09-02': '外部応答・配備・Tunnel接続一覧の照合が未完了です', 'S03-03': '登録IPv6の台帳一致・陽性対照・明示拒否を確認できません' if access['plan'].get('ipv6') else '公開IPv6の不在・経路・遮断規則を確認できません', 'W08-03': '否定試験または閉鎖が未確定のため再開を確認できません'}
                collected.update({key: {'status': status, 'reason': reasons.get(key, '外部の応答だけでは判定できません') if status == '未確認' else '', 'phase': args.phase} for key, status in external.items() if key not in skipped})
            if args.snapshot or args.old_key:
                from confirmation.run.confirmation_readonly import capture; from confirmation.run.confirmation_readonly import old_key_rejected
                observed = {}
                if args.snapshot:
                    observed.update(capture(settings, state, current, args.snapshot))
                if args.old_key:
                    observed.update(old_key_rejected(settings, args.old_key, args.item[0]))
                from confirmation.run.confirmation_automatic import missing_reason
                collected.update({key: {'status': '未確認' if value is None else 'OK' if value else 'NG', 'reason': missing_reason(key) if value is None else '', 'phase': args.phase} for key, value in observed.items()})
            record['items'].update(collected)
            from confirmation.run.confirmation_results import save_latest
            automatic = [item for item in selected if item['id'] in ('W01-11', 'M11-05', 'W01-14') and collected.get(item['id'], {}).get('status') == '未確認']
            if automatic:
                merge_observations(state, record, automatic)
                for item in automatic:
                    collected.pop(item['id'], None)
            if collected:
                save_latest(settings, state, collected, 'command')
            from confirmation.recovery.confirmation_cleanup import clean
            try:
                record['cleanup'] = clean(state)
            except Exception:
                record['cleanup'] = False
            record['recorded_at'] = int(time.time())
            private_write(result_path, json.dumps(record, ensure_ascii=False))
        private_write(args.output, json.dumps(record, ensure_ascii=False, indent=2))
        return 0 if args.finalize or args.cleanup or args.archive_before or args.restore_before or all(i['status'] in ('OK', '対象なし') for i in record['items'].values()) else 1


######################################################################################################################################################
# interrupted 関数
# 終了要求を例外に変え、一時資材のfinally処理を通す。
######################################################################################################################################################
def interrupted(signum, frame):
    raise SetupError('確認試験の終了が要求されました')


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception:
        print('確認試験を完了できませんでした。秘密を含む詳細は表示しません。', file=sys.stderr)
        raise SystemExit(1)
