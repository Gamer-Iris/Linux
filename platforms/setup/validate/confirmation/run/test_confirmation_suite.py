######################################################################################################################################################
# ファイル   : test_confirmation_suite.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.run import confirmation_suite as suite
from security.ssh_keys import SetupError


######################################################################################################################################################
# SuiteTestsクラス
# 未確認の承認と結果欠落の境界を合成データで確かめる。
######################################################################################################################################################
class SuiteTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_mock_success_does_not_replace_real_failureメソッド
    # 通知送信の実失敗を、模擬検査の成功で上書きしない。
    ##################################################################################################################################################
    def test_mock_success_does_not_replace_real_failure(self):
        from confirmation.recovery import confirmation_operations; from confirmation.run import confirmation_scenarios
        with patch.object(confirmation_operations, 'notifications', return_value={'N03-01': False}), patch.object(confirmation_operations, 'probe', return_value={}), patch.object(confirmation_scenarios, 'run', return_value={'N03-01': {'status': 'OK', 'reason': 'mock'}}):
            result = suite.run_group('operations', '作り直し前', {}, ['N03-01'])
        self.assertEqual(result['N03-01']['status'], 'NG')

    ##################################################################################################################################################
    # test_each_isolated_item_starts_test_and_failure_is_ngメソッド
    # 単独指定でも隔離試験を実行し、失敗を未確認へ戻さない。
    ##################################################################################################################################################
    def test_each_isolated_item_starts_test_and_failure_is_ng(self):
        from confirmation.game import confirmation_isolated
        numbers = ['M04-04', 'M05-01', 'M05-02', 'M05-03', 'M07-04']
        for number in numbers:
            with patch('confirmation.recovery.confirmation_operations.exclusive') as lock, patch.object(confirmation_isolated, 'run', side_effect=SetupError('fixture')) as run:
                result = suite.run_group('game', '作り直し前', {}, [number])
            lock.assert_called_once()
            run.assert_called_once()
            self.assertEqual(result[number]['status'], 'NG')

    ##################################################################################################################################################
    # fixtureメソッド
    # 全項目が揃う合成結果を作る。
    ##################################################################################################################################################
    def fixture(self):
        return {
            'schema': 1, 'identity': {'test': True}, 'cleanup': True,
            'items': {i['id']: {'status': 'OK', 'action': 'human-screen' if i['id'] in suite.SCREEN_RECORDS else 'command', 'reason': '', 'phase': i['phase']} for i in suite.catalog()}
        }

    ##################################################################################################################################################
    # test_disabled_music_screenメソッド
    # 音楽を使わない画面二件だけを対象なしとし、他の不合格は公開を止める。
    ##################################################################################################################################################
    def test_disabled_music_screen(self):
        from confirmation.external import confirmation_screen, confirmation_screen_worker
        from unittest.mock import MagicMock
        disabled = {'features': {'smb': False}}
        phase = '画面とゲーム'
        keys = ['W03-01', 'W03-02']
        with patch.dict(sys.modules, {'playwright.sync_api': MagicMock()}):
            response = confirmation_screen_worker.run({'targets': {}})
            self.assertFalse(set(keys).intersection(response['checks']))
        with patch.object(confirmation_screen, 'probe', side_effect=RuntimeError) as probe, patch('confirmation.run.confirmation_scenarios.run', return_value={}):
            skipped = suite.run_group('screen', phase, disabled, keys)
            probe.assert_not_called()
            mixed = suite.run_group('screen', phase, disabled, keys + ['W04-01'])
            active = suite.run_group('screen', phase, {}, keys)
        for key in keys:
            self.assertEqual('対象なし', skipped[key]['status'])
            self.assertTrue(skipped[key]['reason'])
            self.assertEqual(skipped[key], mixed[key])
            self.assertEqual('NG', active[key]['status'])
        record = self.fixture()
        exclusions = suite.inactive_screens(disabled, suite.catalog())
        self.assertEqual({'K02-03', 'W03-01', 'W03-02', 'K04-03', 'O02-16', 'W07-04'}, set(exclusions))
        record['items'].update(exclusions)
        from confirmation.recovery import confirmation_archive as archive
        identity = dict(code='fixed', catalog='catalog')
        saved = archive.archive(dict(record, identity=identity), identity, suite.catalog(), disabled)
        self.assertEqual(exclusions['O02-16'], archive.restore(saved, identity, suite.catalog(), disabled)['O02-16'])
        with self.assertRaises(SetupError):
            archive.restore(saved, identity, suite.catalog(), {})
        for timed in (True, False):
            self.assertTrue(suite.permit(record, record['identity'], [], settings=disabled, timed=timed))
            for setting in ({}, {'features': {'smb': True}}, {'features': {'smb': None}}):
                with self.assertRaises(SetupError):
                    suite.permit(record, record['identity'], [], settings=setting, timed=timed)
        external = next(i for i in suite.catalog() if i['id'] == 'W07-04')
        self.assertEqual(exclusions['W07-04'], suite.run_group('external', external['phase'], disabled, ['W07-04'])['W07-04'])
        self.assertTrue(suite.permit(record, record['identity'], [], settings=disabled))
        with self.assertRaises(SetupError):
            suite.permit(record, record['identity'], [])
        record['items'].update(mixed)
        self.assertEqual('NG', mixed['W04-01']['status'])
        with self.assertRaises(SetupError):
            suite.permit(record, record['identity'], [], settings=disabled)
        record['items']['W04-01'] = skipped['W03-01']
        with self.assertRaises(SetupError):
            suite.permit(record, record['identity'], [], settings=disabled)

    ##################################################################################################################################################
    # test_receipt_pairメソッド
    # 開始と終了の受信番号の重複、欠測、通知失敗を区別する。
    ##################################################################################################################################################
    def test_receipt_pair(self):
        from confirmation.recovery.confirmation_operations import notifications
        settings = dict(appnotice=dict(enabled=True))
        start = dict(program='linux-test-confirmation', status='START', id='1')
        end = dict(start, status='END', id='2')
        for reply, expected in [(end, True), (start, False), (dict(end, id='1'), False), (None, None), (OSError(), False)]:
            with patch('maintenance.health_operations.notify', side_effect=[start, reply]) as send:
                self.assertIs(notifications(settings)['N03-02'], expected)
                self.assertEqual(2, send.call_count)
                self.assertEqual(send.call_args_list[0].args[3], send.call_args_list[1].args[3])
                self.assertTrue(all(c.kwargs['receipt'] for c in send.call_args_list))
        self.assertEqual({}, notifications({}))

    ##################################################################################################################################################
    # test_gateメソッド
    # NG、手入力文字列、欠落、古い資材、清掃未完了を拒否する。
    ##################################################################################################################################################
    def test_gate(self):
        good = self.fixture()
        limits = []
        self.assertTrue(suite.permit(good, good['identity'], limits))
        key = next(iter(good['items']))
        for status in ('NG', 'PASS', True, '', None):
            bad = copy.deepcopy(good)
            bad['items'][key]['status'] = status
            with self.assertRaises(SetupError):
                suite.permit(bad, good['identity'], limits)
        for field, value in [('schema', 0), ('identity', {}), ('items', {}), ('cleanup', False)]:
            bad = dict(good, **{field: value})
            with self.assertRaises(SetupError):
                suite.permit(bad, good['identity'], limits)
        bad = copy.deepcopy(good)
        bad['items'][key]['phase'] = 'other'
        with self.assertRaises(SetupError):
            suite.permit(bad, good['identity'], limits)

    ##################################################################################################################################################
    # test_unknown_exact_setメソッド
    # 未確認番号の過不足と重複を拒否する。
    ##################################################################################################################################################
    def test_unknown_exact_set(self):
        record = self.fixture()
        keys = list(record['items'])[:2]
        for key in keys:
            record['items'][key] = {'status': '未確認', 'reason': '未対応'}
        self.assertTrue(suite.permit(record, record['identity'], keys))
        for allowed in ([], keys[:1], keys + ['unknown'], keys + keys):
            with self.assertRaises(SetupError):
                suite.permit(record, record['identity'], allowed)
        record['items'][keys[0]]['status'] = 'NG'
        with self.assertRaises(SetupError):
            suite.permit(record, record['identity'], keys)

    ##################################################################################################################################################
    # test_unavailable_tools_never_passメソッド
    # 対応未確認の道具は項目を合格にしない。
    ##################################################################################################################################################
    def test_unavailable_tools_never_pass(self):
        for group in ('screen', 'game', 'external', 'security', 'operations'):
            self.assertTrue(all(i['status'] == '未確認' for i in suite.run_group(group, '作り直し後').values()))

    ##################################################################################################################################################
    # test_probe_errors_are_redactedメソッド
    # 例外に含まれる合成秘密が結果へ出ないことを確かめる。
    ##################################################################################################################################################
    def test_probe_errors_are_redacted(self):
        with patch.object(suite, 'kubernetes', side_effect=ValueError('synthetic-private-value')):
            result = suite.run_group('cluster', '作り直し後')
        self.assertNotIn('synthetic-private-value', str(result))
        self.assertTrue(all(i['status'] == '未確認' for i in result.values()))


if __name__ == '__main__':
    unittest.main()
