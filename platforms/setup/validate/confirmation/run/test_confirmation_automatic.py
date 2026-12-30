######################################################################################################################################################
# ファイル   : test_confirmation_automatic.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""定期・変更後の確認、終了コードの分離、中断後の回収を模擬する。"""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch, Mock
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.run import confirmation_automatic as auto
NOTICE = auto.notice


######################################################################################################################################################
# AutomaticTestsクラス
# 本番へ接続せず、実際の記録処理と起動条件を確認する。
######################################################################################################################################################
class AutomaticTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_timeout_and_cleanup_budgetメソッド
    # 85分後に中断し、回収の8分を複数要求で延ばさず、元の設定を戻す。
    ##################################################################################################################################################
    def test_timeout_and_cleanup_budget(self):
        import apps
        from types import SimpleNamespace
        handlers = {}

        ##############################################################################################################################################
        # install 関数
        # 模擬signalのハンドラーを保持する。
        ##############################################################################################################################################
        def install(number, handler):
            previous = handlers.get(number)
            handlers[number] = handler
            return previous
        with patch.object(apps, 'command') as command, patch.object(auto.signal, 'signal', side_effect=install), patch.object(auto.signal, 'SIGALRM', 14, create=True), patch.object(auto.signal, 'ITIMER_REAL', 0, create=True), patch.object(auto.signal, 'setitimer', return_value=(0, 0), create=True) as timer, patch.object(auto.time, 'monotonic', return_value=100) as clock:
            with auto.bounded():
                timer.assert_called_with(0, 85 * 60)
                with self.assertRaises(auto.Interrupted): handlers[14](14, None)
                timer.assert_called_with(0, 480)
                clock.return_value = 570
                apps.kubectl('get', 'namespace')
                self.assertEqual(10, command.call_args.kwargs['timeout'])
                clock.return_value = 580
                with self.assertRaises(auto.Interrupted): apps.kubectl('delete', 'namespace', 'fixture')
                self.assertEqual(1, command.call_count)
            self.assertIs(apps.command, command)
        import yaml
        root = Path(__file__).resolve().parents[5]
        self.assertIn("timeout = '95min' if label == 'confirmation'", (root / 'platforms/setup/operations.py').read_text(encoding='utf-8'))

    ##################################################################################################################################################
    # test_scheduled_lock_wait_and_weekly_skipメソッド
    # 定期処理は同じ排他を待ち、毎週の試験は他の処理を回収せず見送る。
    ##################################################################################################################################################
    def test_scheduled_lock_wait_and_weekly_skip(self):
        from core import operation_lock
        from types import SimpleNamespace
        fcntl = SimpleNamespace(flock=Mock(), LOCK_EX=2, LOCK_NB=4)
        self.stack.enter_context(patch.dict(sys.modules, {'fcntl': fcntl}))
        from confirmation.recovery import confirmation_cleanup
        for action in ('backup', 'restore-monthly', 'update'):
            with self.subTest(action=action), patch.object(fcntl, 'flock', side_effect=[BlockingIOError(), None]) as lock, patch.object(operation_lock.time, 'monotonic', side_effect=[0, 1]), patch.object(operation_lock.time, 'sleep') as sleep:
                operation_lock.acquire(object(), scheduled=True)
                self.assertEqual(2, lock.call_count)
                sleep.assert_called_once_with(1)
        with patch.object(fcntl, 'flock', side_effect=BlockingIOError()), patch.object(operation_lock.time, 'monotonic', side_effect=[0, 21600]):
            with self.assertRaises(operation_lock.SetupError): operation_lock.acquire(object(), scheduled=True)
        with patch.object(operation_lock, 'acquire', side_effect=operation_lock.SetupError('busy')) as acquire, patch.object(auto, 'record') as record, patch.object(confirmation_cleanup, 'cleanup') as cleanup:
            auto.run({}, self.state)
            self.assertEqual(0, acquire.call_args.kwargs['timeout'])
            record.assert_not_called()
            cleanup.assert_not_called()

    ##################################################################################################################################################
    # test_catalog_rejects_malformed_or_missing_adapterメソッド
    # 項目数に依存せず、重複・必須欄・分類・入口と自動項目の欠落を拒否する。
    ##################################################################################################################################################
    def test_catalog_rejects_malformed_or_missing_adapter(self):
        import copy
        import yaml
        from confirmation.run import confirmation_suite as suite
        original = yaml.safe_load(suite.CATALOG.read_text(encoding='utf8'))
        for mode in ('duplicate', 'required', 'class', 'group', 'entry', 'missing', 'new-command'):
            document = copy.deepcopy(original)
            row = document['items'][0]
            if mode == 'duplicate': document['items'].append(copy.deepcopy(row))
            elif mode == 'required': del row['requirement']
            elif mode == 'class': row['execution_class'] = 'unknown'
            elif mode == 'group': row['group'] = 'unknown'
            elif mode == 'entry': row['command'] = ''
            elif mode == 'missing': document['items'].pop(0)
            else:
                row = copy.deepcopy(next(r for r in document['items'] if r['execution_class'] == 'コマンド（理由）'))
                row['id'] = 'FIXTURE-01'
                document['items'].append(row)
            with self.subTest(mode=mode), patch.object(suite.yaml, 'safe_load', return_value=document):
                if mode == 'new-command': self.assertEqual(len(original['items']) + 1, len(suite.catalog()))
                else:
                    with self.assertRaises(suite.SetupError): suite.catalog()

    ##################################################################################################################################################
    # setUpメソッド
    # 自動試験の状態を一時領域に用意する。
    ##################################################################################################################################################
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.state = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.object(auto, 'read', side_effect=lambda p: json.loads(p.read_text()) if p.exists() else {}))
        self.stack.enter_context(patch.object(auto, 'private_write', side_effect=lambda p, raw: p.write_bytes(raw) if isinstance(raw, bytes) else p.write_text(raw)))
        self.notice = self.stack.enter_context(patch.object(auto, 'notice'))
        self.stack.enter_context(patch.object(auto, 'revision', return_value='a' * 40))
        self.stack.enter_context(patch.object(auto, 'pr_results'))

    ##################################################################################################################################################
    # test_preserves_prior_results_and_datesメソッド
    # 未実施の項目で前回の結果と日付が残ることを確認する。
    ##################################################################################################################################################
    def test_preserves_prior_results_and_dates(self):
        previous = {'catalog': auto.catalog_digest(), 'items': {'O12-01': {'status': 'OK', 'at': 1, 'action': 'apply-settings'}}}
        (self.state / 'confirmation-automatic.json').write_text(json.dumps(previous))
        with patch.object(auto, 'observe', return_value=dict.fromkeys(auto.WEEKLY, 'OK')), patch.object(auto, 'post', return_value={}) as post:
            import time
            from maintenance import weekly
            start = time.time()
            values = auto.record({}, self.state, 'weekly', start)
            self.assertIsNone(auto.history({}, self.state).get('last_weekly'))
            with patch('confirmation.recovery.confirmation_operations.private_json', side_effect=auto.read):
                self.assertTrue(weekly.complete({}, self.state, values, start, auto.revision(), auto.catalog_digest()))
        saved = json.loads((self.state / 'confirmation-automatic.json').read_text())
        self.assertEqual(previous['items']['O12-01'], saved['items']['O12-01'])
        self.assertGreater(saved['last_weekly'], 10)
        self.notice.assert_not_called()
        self.assertEqual('weekly', post.call_args.args[2])

    ##################################################################################################################################################
    # test_failure_and_unknown_increase_notifyメソッド
    # 失敗や未確認の増加で通知することを確認する。
    ##################################################################################################################################################
    def test_failure_and_unknown_increase_notify(self):
        for values in ({'K01-01': 'NG'}, {'K01-01': '未確認'}):
            with patch.object(auto, 'observe', return_value=values), patch.object(auto, 'post', return_value={}):
                auto.record({}, self.state, 'weekly', 10)
        self.assertEqual(2, self.notice.call_count)

    ##################################################################################################################################################
    # test_notice_failure_does_not_erase_resultメソッド
    # 通知に失敗しても試験結果を失わないことを確認する。
    ##################################################################################################################################################
    def test_notice_failure_does_not_erase_result(self):
        self.notice.side_effect = OSError('private')
        with patch.object(auto, 'observe', return_value={'K01-01': 'NG'}), patch.object(auto, 'post', return_value={}):
            result = auto.record({}, self.state, 'weekly', 10)
        self.assertEqual('NG', result['K01-01'])
        self.assertTrue((self.state / 'confirmation-notification-pending.json').exists())
        self.assertEqual('NG', json.loads((self.state / 'confirmation-automatic.json').read_text())['items']['K01-01']['status'])

    ##################################################################################################################################################
    # test_fresh_completion_onlyメソッド
    # 今回の完了記録だけを採用することを確認する。
    ##################################################################################################################################################
    def test_fresh_completion_only(self):
        from confirmation.recovery import confirmation_operations
        path = self.state / 'settings-complete.json'
        path.write_text('{}')
        os.utime(path, (1, 1))
        with patch.object(confirmation_operations, 'probe', return_value={'O12-01': {'status': 'OK'}, 'O01-01': {'status': 'OK'}}) as probe:
            self.assertTrue(all(v == '未確認' for v in auto.post({}, self.state, 'apply-settings', 10, {}).values()))
            probe.assert_not_called()
            os.utime(path, (20, 20))
            self.assertTrue(all(auto.post({}, self.state, 'apply-settings', 10, {})[k] == 'OK' for k in ('O12-01','O01-01')))
            probe.side_effect = OSError()
            self.assertTrue(all(v == 'NG' for v in auto.post({}, self.state, 'apply-settings', 10, {}).values()))
        self.assertEqual({}, auto.post({}, self.state, 'weekly', 10, {}))

    ##################################################################################################################################################
    # test_password_comparison_uses_current_invocationメソッド
    # 今回の実行に属するパスワード比較だけを使うことを確認する。
    ##################################################################################################################################################
    def test_password_comparison_uses_current_invocation(self):
        from confirmation.recovery import confirmation_operations; from confirmation.configuration import confirmation_credentials
        (self.state / 'credentials-complete.json').write_text('{}')
        with patch.object(auto, 'rotation_checks') as record, patch.object(confirmation_operations, 'probe', return_value={'O12-02': True}), patch.object(confirmation_credentials, 'probe', return_value={key: True for key in auto.POST['rotate-passwords']}) as credentials:
            result = auto.post({'new': 1}, self.state, 'rotate-passwords', 0, {'before': {'old': 1}})
            self.assertTrue(all(v == 'OK' for k,v in result.items() if not k.startswith('O13-')))
            credentials.assert_called_once_with({'old': 1}, {'new': 1})
            record.assert_called_once_with({'old': 1}, {'new': 1}, self.state, credentials.return_value)
            record.side_effect = OSError()
            self.assertEqual('未確認', auto.post({'new': 1}, self.state, 'rotate-passwords', 0, {'before': {'old': 1}})['O12-02'])
            self.assertEqual('未確認', auto.post({}, self.state, 'rotate-passwords', 0, {})['O02-01'])

    ##################################################################################################################################################
    # test_change_result_survives_failureメソッド
    # 確認試験の失敗で変更処理の結果が変わらないことを確認する。
    ##################################################################################################################################################
    def test_change_result_survives_failure(self):
        from core import automation_runtime
        marker = self.state / 'settings-complete.json'
        marker.write_bytes(b'original-operation-result')
        with patch.object(automation_runtime, 'load_settings', side_effect=OSError('private')), contextlib.redirect_stdout(io.StringIO()) as out:
            auto.after({}, self.state, 'apply-settings', {'started': 10})
        self.assertEqual(b'original-operation-result', marker.read_bytes())
        self.assertNotIn('private', out.getvalue())
        self.notice.assert_called_once()

    ##################################################################################################################################################
    # test_prepare_failure_is_separateメソッド
    # 前処理の失敗を変更処理から分けて記録することを確認する。
    ##################################################################################################################################################
    def test_prepare_failure_is_separate(self):
        from core import automation_runtime
        with patch.object(automation_runtime, 'load_settings', side_effect=OSError()):
            context = auto.prepare({}, self.state, 'rotate-passwords')
        self.assertTrue(context['prepare_failed'])
        self.assertIn('started', context)

    ##################################################################################################################################################
    # test_busy_does_not_run_or_cleanup_other_operationメソッド
    # 排他中に別の処理を実行したり回収したりしないことを確認する。
    ##################################################################################################################################################
    def test_busy_does_not_run_or_cleanup_other_operation(self):
        from confirmation.recovery import confirmation_cleanup
        from core import operation_lock
        with patch.object(operation_lock, 'acquire', side_effect=RuntimeError()), patch.object(auto, 'record') as record, patch.object(confirmation_cleanup, 'cleanup') as cleanup:
            result = auto.run({}, self.state)
        self.assertTrue(all(v == '未確認' for v in result.values()))
        record.assert_not_called()
        cleanup.assert_not_called()
        self.notice.assert_called_once()

    ##################################################################################################################################################
    # test_pending_maintenance_is_not_touchedメソッド
    # 保守の再開待ちに干渉しないことを確認する。
    ##################################################################################################################################################
    def test_pending_maintenance_is_not_touched(self):
        from confirmation.recovery import confirmation_cleanup
        (self.state / 'update-pending.json').write_text('{}')
        with patch.object(auto, 'record') as record, patch.object(confirmation_cleanup, 'cleanup') as cleanup:
            auto.run({}, self.state, locked=True)
        record.assert_not_called()
        cleanup.assert_not_called()
        self.assertTrue((self.state / 'update-pending.json').exists())

    ##################################################################################################################################################
    # test_failure_always_cleans_own_resourcesメソッド
    # 失敗した実行の資源を回収することを確認する。
    ##################################################################################################################################################
    def test_failure_always_cleans_own_resources(self):
        from confirmation.recovery import confirmation_cleanup
        for error in (OSError('private'), RuntimeError('private'), auto.Interrupted('private')):
            with patch.object(auto, 'record', side_effect=error), patch.object(confirmation_cleanup, 'cleanup') as cleanup, contextlib.redirect_stdout(io.StringIO()) as out:
                result = auto.run({}, self.state, locked=True)
            cleanup.assert_called_once_with(self.state / 'confirmation-resources.json')
            self.assertTrue(all(v == '未確認' for v in result.values()))
            self.assertNotIn('private', out.getvalue())

    ##################################################################################################################################################
    # test_unreadable_history_is_not_overwrittenメソッド
    # 読めない履歴を上書きしないことを確認する。
    ##################################################################################################################################################
    def test_unreadable_history_is_not_overwritten(self):
        (self.state / 'confirmation-automatic.json').write_text('broken')
        from confirmation.recovery import confirmation_cleanup
        with patch.object(confirmation_cleanup, 'cleanup'), patch.object(auto, 'observe', side_effect=OSError()):
            result = auto.run({}, self.state, locked=True)
        self.assertTrue(all(v == '未確認' for v in result.values()))
        self.assertEqual('broken', (self.state / 'confirmation-automatic-corrupt.json').read_text())
        self.assertEqual({}, json.loads((self.state / 'confirmation-automatic.json').read_text())['items'])

    ##################################################################################################################################################
    # test_cleanup_failure_is_not_successメソッド
    # 回収に失敗した試験を合格にしないことを確認する。
    ##################################################################################################################################################
    def test_cleanup_failure_is_not_success(self):
        from confirmation.recovery import confirmation_cleanup
        with patch.object(auto, 'record', return_value={'K01-01': 'OK'}), patch.object(confirmation_cleanup, 'cleanup', side_effect=OSError()):
            result = auto.run({}, self.state, locked=True)
        self.assertTrue(all(v == '未確認' for v in result.values()))

    ##################################################################################################################################################
    # test_schedules_missing_failed_stale_or_unreadableメソッド
    # 予定実行の欠落、失敗、期限超過、読取り失敗を検出する。
    ##################################################################################################################################################
    def test_schedules_missing_failed_stale_or_unreadable(self):
        from versions import version_health
        from confirmation.recovery import confirmation_cleanup
        from datetime import datetime, timezone
        now = time.time()
        (self.state / 'confirmation-automatic.json').write_text(json.dumps({'catalog': auto.catalog_digest(), 'last_weekly': now}))
        for rows, expected in [([{'conclusion': 'success', 'head_branch': 'main', 'created_at': datetime.fromtimestamp(now, timezone.utc).isoformat()}], 0), ([], 1), ([{'conclusion': 'failure', 'created_at': datetime.fromtimestamp(now, timezone.utc).isoformat()}], 1), ([{'conclusion': 'success', 'head_branch': 'main', 'created_at': '2020-01-01T00:00:00Z'}], 1)]:
            self.notice.reset_mock()
            with patch.object(version_health, 'github', side_effect=lambda settings, path: {'id': 1} if not path else {'workflow_runs': rows}) as api, patch.object(confirmation_cleanup, 'cleanup'):
                auto.watch({}, self.state)
            self.assertEqual(bool(expected), bool(self.notice.call_count))
            self.assertEqual(5, api.call_count)
            self.assertEqual(3, sum('/runs?event=schedule' in call.args[1] for call in api.call_args_list))
        with patch.object(version_health, 'github', return_value={'id': 1, 'workflow_runs': []}) as api, patch.object(confirmation_cleanup, 'cleanup'):
            from maintenance import result_recovery
            from maintenance.schedules import BADGE
            with patch.object(result_recovery, 'ci'), patch('maintenance.weekly.unsent', return_value=False):
                auto.watch({}, self.state, result_recovery.recover({}, self.state))
                self.assertEqual(1, sum(call.args[1] == BADGE for call in api.call_args_list))
            with patch('maintenance.weekly.unsent', return_value=True), patch.object(auto, 'dispatch_result') as send:
                auto.watch({}, self.state, [])
                send.assert_called_once()
                self.assertEqual(2, sum(call.args[1] == BADGE for call in api.call_args_list))
        with patch.object(version_health, 'github', side_effect=OSError()), patch.object(confirmation_cleanup, 'cleanup'):
            auto.watch({}, self.state)
        self.assertEqual(5, len(json.loads((self.state / 'confirmation-schedules.json').read_text())['missing']))

    ##################################################################################################################################################
    # test_catalog_every_item_has_one_classメソッド
    # 全項目に実行区分が一つずつあることを確認する。
    ##################################################################################################################################################
    def test_catalog_every_item_has_one_class(self):
        from confirmation.run.confirmation_suite import catalog
        items = catalog()
        classes = {'自動（PR）', '自動（毎週）', '自動（変更の直後）', 'コマンド（理由）'}
        self.assertEqual(len(items), len({i['id'] for i in items}))
        self.assertEqual(classes, {i['execution_class'] for i in items})
        self.assertEqual(set(auto.WEEKLY), {i['id'] for i in items if i['execution_class'] == '自動（毎週）'})
        self.assertEqual({key for keys in auto.POST.values() for key in keys}, {i['id'] for i in items if i['execution_class'] == '自動（変更の直後）'})
        for item in items:
            self.assertTrue(item['classification_reason'])

    ##################################################################################################################################################
    # test_routes_requires_all_sixメソッド
    # 物理機の経路が六台分そろわない場合を検出する。
    ##################################################################################################################################################
    def test_routes_requires_all_six(self):
        from confirmation.run import confirmation_readonly
        for count in (0, 5, 6):
            with patch.object(confirmation_readonly, 'snapshot', return_value={'routes': {str(i): True for i in range(count)}}):
                self.assertEqual(count == 6, auto.routes({})['H04'])

    ##################################################################################################################################################
    # test_maps_never_passes_account_or_mutating_targetメソッド
    # 地図の確認にアカウントや変更先を渡さないことを確認する。
    ##################################################################################################################################################
    def test_maps_never_passes_account_or_mutating_target(self):
        from confirmation.external import confirmation_screen as screen
        with patch.object(screen, 'configuration', return_value={'targets': {'navidrome': {'password': 'private'}, 'map1': {'url': 'fixture'}}, 'phase': '画面とゲーム'}), patch.object(screen, 'run_browser', return_value={'cleanup': True, 'checks': {'M06-01': True, 'W01-01': True}}) as browser:
            self.assertEqual({'M06-01': True}, screen.maps_only({}))
            self.assertEqual({'map1'}, set(browser.call_args.args[1]['targets']))
            self.assertNotIn('private', json.dumps(browser.call_args.args[1]))
            browser.return_value = {'cleanup': False}
            with self.assertRaises(Exception):
                screen.maps_only({})

    ##################################################################################################################################################
    # test_isolated_preflight_capacity_and_failureメソッド
    # 隔離試験の開始前に容量不足と確認失敗を検出する。
    ##################################################################################################################################################
    def test_isolated_preflight_capacity_and_failure(self):
        from confirmation.game import confirmation_isolated as game, trial_control as control, trial_host as host
        unit = host.GIB
        self.assertEqual(host.shortage(58 * unit, 34 * unit, 8, 120 * unit, 24 * unit), {})
        for index, key in enumerate(('物理MiB', '物理MiB', 'CPU数', 'RBD MiB', '媒体MiB')):
            resources = [58 * unit, 34 * unit, 8, 120 * unit, 24 * unit]
            resources[index] = [50 * unit, 32 * unit, 7, 120 * unit - 1, 24 * unit - 1][index]
            self.assertIn(key, host.shortage(*resources))
        with patch.object(game, 'client_lock'), patch.object(control, 'execute', return_value={key: True for key in auto.ISOLATED}) as execute:
            self.assertEqual(set(auto.ISOLATED), set(auto.isolated({}, self.state)))
            execute.assert_called_once()
            execute.side_effect = OSError()
            with self.assertRaises(Exception):
                auto.isolated({}, self.state)

    ##################################################################################################################################################
    # test_signal_handler_restoredメソッド
    # 試験終了時にシグナル処理が元に戻ることを確認する。
    ##################################################################################################################################################
    def test_signal_handler_restored(self):
        import signal
        original = signal.getsignal(signal.SIGTERM)
        with self.assertRaises(auto.Interrupted):
            with auto.bounded():
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        self.assertIs(original, signal.getsignal(signal.SIGTERM))

    ##################################################################################################################################################
    # test_all_weekly_adapters_and_failuresメソッド
    # 毎週の全試験の呼出しと失敗の扱いを確認する。
    ##################################################################################################################################################
    def test_all_weekly_adapters_and_failures(self):
        from confirmation.run import confirmation_suite; from confirmation.run import confirmation_readonly; from confirmation.recovery import confirmation_machine; from confirmation.game import confirmation_game
        from confirmation.configuration import confirmation_security; from confirmation.recovery import confirmation_operations; from confirmation.configuration import confirmation_versions; from confirmation.external import confirmation_screen; from confirmation.recovery import confirmation_cleanup
        from maintenance import health_operations
        from confirmation.configuration import confirmation_homepage; from confirmation.configuration import confirmation_homepage_isolated
        from confirmation.configuration import confirmation_boundaries
        values = {key: True for key in auto.WEEKLY}
        from security import review_checks
        groups = [(review_checks, 'probe'), (confirmation_boundaries, 'observations'), (confirmation_homepage, 'deployed'), (confirmation_homepage, 'direct_denied'), (confirmation_machine, 'physical'), (confirmation_suite, 'kubernetes'), (confirmation_readonly, 'inventory'), (confirmation_readonly, 'services'), (confirmation_machine, 'minecraft'), (confirmation_game, 'production'), (confirmation_security, 'probe'), (confirmation_versions, 'retired'), (confirmation_screen, 'maps_only'), (confirmation_screen, 'login_only'), (confirmation_versions, 'refused'), (auto, 'measured_trial'), (auto, 'infrastructure'), (auto, 'routes'), (auto, 'proposals')]
        for bad in (False, True):
            with contextlib.ExitStack() as stack:
                stack.enter_context(patch.object(confirmation_homepage_isolated, 'run', side_effect=OSError() if bad else None, return_value=values))
                for module, name in groups:
                    stack.enter_context(patch.object(module, name, side_effect=OSError() if bad else None, return_value=values))
                for name in ('timers', 'host_archives', 'restored_resources_absent'):
                    stack.enter_context(patch.object(confirmation_operations, name, side_effect=OSError() if bad else None, return_value=True))
                stack.enter_context(patch.object(health_operations, 'check', side_effect=OSError() if bad else None, return_value=None))
                cleanup = stack.enter_context(patch.object(confirmation_cleanup, 'cleanup'))
                stack.enter_context(patch.object(confirmation_cleanup, 'clean', side_effect=OSError() if bad else None, return_value=True))
                stack.enter_context(patch('confirmation.game.trial_control.absent', return_value=True))
                result = auto.observe({}, self.state)
            self.assertEqual(set(auto.WEEKLY), set(result))
            self.assertEqual(dict.fromkeys(auto.WEEKLY, 'NG' if bad else 'OK'), result)
            cleanup.assert_called_once()

    ##################################################################################################################################################
    # test_weekly_isolation_cleanup_after_create_or_connect_failureメソッド
    # 作成や接続に失敗した隔離資源も回収することを確認する。
    ##################################################################################################################################################
    def test_weekly_isolation_cleanup_after_create_or_connect_failure(self):
        from confirmation.game import trial_control as control
        for failure in ('none', 'create', 'connect'):
            with contextlib.ExitStack() as stack:
                for name in ('Remote', 'transfer', 'check_rows'):
                    stack.enter_context(patch.object(control, name))
                stack.enter_context(patch('confirmation.recovery.confirmation_operations.private_json', side_effect=lambda path: json.loads(path.read_text())))
                stack.enter_context(patch.object(control.shutil, 'disk_usage', return_value=Mock(free=12 << 30)))
                stack.enter_context(patch.object(control, 'guard', return_value=contextlib.nullcontext()))
                stack.enter_context(patch.object(control, 'channel', return_value=contextlib.nullcontext(Mock())))
                host = stack.enter_context(patch.object(control, 'host'))
                host.side_effect = [dict(), OSError(), dict()] if failure == 'create' else lambda remote, record, action, *args: {'started': record['run']}
                build = Mock(return_value=({'identity': []}, {}))
                connect = Mock(side_effect=OSError() if failure == 'connect' else None, return_value={'M02-01': True})
                settings = {'storage': {'rbd_pool': 'pool'}}
                if failure == 'none':
                    self.assertEqual({'M02-01': True}, control.execute(settings, self.state, build, connect))
                else:
                    with self.assertRaises(OSError):
                        control.execute(settings, self.state, build, connect)
                calls = host.call_args_list
                self.assertEqual(calls[-1].args[2], 'cleanup')
                self.assertEqual({call.args[1]['vmid'] for call in calls}, {904})
                self.assertEqual(len({call.args[1]['run'] for call in calls}), 1)
                self.assertFalse((self.state / control.JOURNAL).exists())
                if failure == 'create':
                    connect.assert_not_called()

    ##################################################################################################################################################
    # test_notice_dedup_and_retryメソッド
    # 通知の重複防止と失敗後の再送を確認する。
    ##################################################################################################################################################
    def test_notice_dedup_and_retry(self):
        from maintenance import health_operations
        with patch.object(health_operations, 'security_notify') as notify:
            NOTICE({}, self.state, 'fixed')
            NOTICE({}, self.state, 'fixed')
            notify.assert_called_once()
            notify.side_effect = OSError()
            with self.assertRaises(Exception):
                NOTICE({}, self.state, 'changed')
            saved = json.loads((self.state / 'confirmation-notice.json').read_text())
            self.assertEqual('fixed', saved['kind'])
            notify.side_effect = None
            NOTICE({}, self.state, 'changed')
            self.assertEqual('changed', json.loads((self.state / 'confirmation-notice.json').read_text())['kind'])
            (self.state / 'confirmation-notice.json').write_text('broken')
            NOTICE({}, self.state, 'recovered')
            self.assertEqual('recovered', json.loads((self.state / 'confirmation-notice.json').read_text())['kind'])

    ##################################################################################################################################################
    # test_operation_completion_then_confirmation_and_health_independenceメソッド
    # 運用処理の完了後に確認を行い、稼働監視を独立して扱うことを確認する。
    ##################################################################################################################################################
    def test_operation_completion_then_confirmation_and_health_independence(self):
        import operations; from game.minecraft import minecraft_backup; from maintenance import health_operations; from security import security_health
        from types import SimpleNamespace
        with patch.object(operations, 'recovery_service'), patch.object(minecraft_backup, 'recover'), patch.object(operations, 'recover_backup'), patch.object(operations, 'verify_cluster'), patch.object(health_operations, 'notify') as notify, patch.object(operations, 'dispatch') as dispatch, patch.object(auto, 'prepare', return_value={'started': 1}), patch.object(auto, 'after', return_value={'K01-01': 'NG'}) as after:
            operations.execute_locked(SimpleNamespace(action='apply-settings', resume=False), {}, self.state)
            dispatch.assert_called_once()
            after.assert_called_once()
            self.assertEqual('END', notify.call_args.args[2])
            after.reset_mock()
            dispatch.return_value = False
            operations.execute_locked(SimpleNamespace(action='apply-settings', resume=False), {}, self.state)
            after.assert_not_called()
        with patch.object(auto, 'watch') as watch, patch.object(health_operations, 'check', side_effect=OSError()), patch.object(security_health, 'check'):
            with self.assertRaises(Exception):
                operations.dispatch(SimpleNamespace(action='health', scheduled=False), {}, self.state)
            watch.assert_called_once()

    ##################################################################################################################################################
    # test_schedule_delay_skips_without_probeメソッド
    # 遅れた実行は保守時間へずらさず、通知して次回を待つ。
    ##################################################################################################################################################
    def test_schedule_delay_skips_without_probe(self):
        with patch.object(auto, 'schedule_due', return_value=False), patch.object(auto, 'record') as record:
            result = auto.run({}, self.state)
        record.assert_not_called()
        self.notice.assert_called_once()
        self.assertTrue(all(v == '未確認' for v in result.values()))

    ##################################################################################################################################################
    # test_change_subset_preserves_other_datesメソッド
    # 退避後には稼働と予定だけを選び、前回の隔離結果を書き換えない。
    ##################################################################################################################################################
    def test_change_subset_preserves_other_dates(self):
        with patch.object(auto, 'observe', return_value={'N01-01': 'OK'}) as observe, patch.object(auto, 'post', return_value={}):
            auto.record({}, self.state, 'backup', 10)
        self.assertEqual({'N01-01', 'N04-01'}, observe.call_args.kwargs['selection'])
        self.assertFalse(observe.call_args.kwargs['extended'])

    ##################################################################################################################################################
    # test_upgrade_marker_is_separate_from_individual_trialメソッド
    # 個別試験の開始記録を保ち、自動試験の開始だけを更新する。
    ##################################################################################################################################################
    def test_upgrade_marker_is_separate_from_individual_trial(self):
        from confirmation.configuration import confirmation_versions
        from bootstrap import argocd_apply
        manual = self.state / 'confirmation-upgrade.json'
        manual.write_text('individual-marker')
        with patch.object(confirmation_versions, 'cleanup') as cleanup, patch.object(confirmation_versions, 'begin') as begin, patch.object(argocd_apply, 'approved_revision', return_value='a' * 40):
            context = auto.prepare({}, self.state, 'upgrade')
        self.assertNotIn('prepare_failed', context)
        cleanup.assert_called_once_with(self.state, filename='confirmation-upgrade-auto.json')
        begin.assert_called_once_with(self.state, 'a' * 40, filename='confirmation-upgrade-auto.json')
        self.assertEqual('individual-marker', manual.read_text())
