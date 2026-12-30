######################################################################################################################################################
# ファイル   : test_monthly_restore.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""月次復元の承認範囲、世代、失敗後の再開を検査する。"""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backup import monthly_restore as monthly
from security.ssh_keys import SetupError


######################################################################################################################################################
# MonthlyRestoreTestsクラス
# 本番や別の検査世代を月次の承認へ混ぜないことを確認する。
######################################################################################################################################################
class MonthlyRestoreTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 現在のクラスタと初回の検証世代だけを一時領域へ用意する。
    ##################################################################################################################################################
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.state = Path(self.directory.name)
        self.uid = '12345678-1234-1234-1234-123456789abc'
        (self.state / 'cluster-uid').write_text(self.uid)
        (self.state / 'restore-verified.json').write_text(json.dumps({'run': 'initial'}))

    ##################################################################################################################################################
    # test_confirmation_is_bound_to_cluster_and_cleanup_scopeメソッド
    # 対話のない初回と、別クラスタ・別VMIDへ改変した承認を拒否する。
    ##################################################################################################################################################
    def test_confirmation_is_bound_to_cluster_and_cleanup_scope(self):
        with self.assertRaises(SetupError):
            monthly.consent(self.state)
        with patch('backup.backup_cleanup.confirm', side_effect=SetupError('no')):
            with self.assertRaises(SetupError):
                monthly.consent(self.state, ask=True)
        self.assertFalse((self.state / 'monthly-restore-consent.json').exists())
        with patch('backup.backup_cleanup.confirm') as confirm:
            value = monthly.consent(self.state, ask=True)
            monthly.consent(self.state, ask=True)
            confirm.assert_called_once()
        for key, wrong in [('cluster_uid', 'foreign'), ('vmids', [101, 201, 301]), ('backup_generations', True)]:
            broken = dict(value, **{key: wrong})
            (self.state / 'monthly-restore-consent.json').write_text(json.dumps(broken))
            with self.assertRaises(SetupError):
                monthly.consent(self.state)

    ##################################################################################################################################################
    # test_cleanup_requires_exact_pending_generationメソッド
    # 承認があっても処理中記録のない世代を自動削除しない。
    ##################################################################################################################################################
    def test_cleanup_requires_exact_pending_generation(self):
        with patch('backup.backup_cleanup.confirm'):
            monthly.consent(self.state, ask=True)
        for value in ({}, {'run': 'other', 'cluster_uid': self.uid}, {'run': 'fixture', 'cluster_uid': 'foreign'}):
            (self.state / 'monthly-restore-pending.json').write_text(json.dumps(value))
            with self.assertRaises(SetupError):
                monthly.cleanup_authorized(self.state, 'fixture')
        (self.state / 'monthly-restore-pending.json').write_text(json.dumps({'run': 'fixture', 'cluster_uid': self.uid}))
        monthly.cleanup_authorized(self.state, 'fixture')
        with patch('backup.backup_cleanup.kubectl') as kubectl:
            from backup.backup_cleanup import restore_check
            with self.assertRaises(SetupError):
                restore_check({}, self.state, '20270103T010000Z', automatic=True)
            kubectl.assert_not_called()

    ##################################################################################################################################################
    # test_new_generation_and_failed_check_never_mark_successメソッド
    # 毎回新しいfullを取り、検証失敗でも後片付けを試して完了日を更新しない。
    ##################################################################################################################################################
    def test_new_generation_and_failed_check_never_mark_success(self):
        with patch('backup.backup_cleanup.confirm'):
            monthly.consent(self.state, ask=True)
        with patch('backup.backup_operations.run_backup', return_value='new') as backup, patch('backup.backup_operations.verify_restore') as verify, patch('backup.backup_operations.isolated_namespace'), patch('backup.backup_cleanup.restore_check') as cleanup:
            monthly.run({}, self.state)
            backup.assert_called_once_with({}, self.state, full=True)
            verify.assert_called_once_with({}, self.state, 'new')
            self.assertEqual([call.args[2] for call in cleanup.call_args_list], ['initial', 'new'])
            completed = (self.state / 'monthly-restore-complete.json').read_bytes()
            verify.side_effect = SetupError('invalid restore')
            with self.assertRaises(SetupError):
                monthly.run({}, self.state)
            self.assertEqual((self.state / 'monthly-restore-complete.json').read_bytes(), completed)
            self.assertFalse((self.state / 'monthly-restore-pending.json').exists())

    ##################################################################################################################################################
    # test_interrupted_cleanup_retries_without_another_backupメソッド
    # 検証後の削除失敗は記録を残し、再実行で削除を完了してから終了する。
    ##################################################################################################################################################
    def test_interrupted_cleanup_retries_without_another_backup(self):
        with patch('backup.backup_cleanup.confirm'):
            monthly.consent(self.state, ask=True)
        pending = self.state / 'monthly-restore-pending.json'
        pending.write_text(json.dumps({'run': 'new', 'cluster_uid': self.uid, 'verified': True}))
        with patch('backup.backup_operations.run_backup') as backup, patch('backup.backup_cleanup.restore_check', side_effect=[SetupError('failure'), None]) as cleanup:
            with self.assertRaises(SetupError):
                monthly.run({}, self.state)
            self.assertTrue(pending.exists())
            monthly.run({}, self.state)
            self.assertFalse(pending.exists())
            backup.assert_not_called()
            self.assertEqual(cleanup.call_count, 2)

    ##################################################################################################################################################
    # test_namespace_failure_records_phase_and_preserves_original_failureメソッド
    # namespaceを作れない場合も後片付けを試し、最初の失敗を隠さない。
    ##################################################################################################################################################
    def test_namespace_failure_records_phase_and_preserves_original_failure(self):
        with patch('backup.backup_cleanup.confirm'):
            monthly.consent(self.state, ask=True)
        (self.state / 'monthly-restore-complete.json').write_text('{}')
        with patch('backup.backup_operations.run_backup', return_value='new'), patch('backup.backup_operations.isolated_namespace', side_effect=SetupError('namespace failure')), patch('backup.backup_cleanup.restore_check', side_effect=SetupError('cleanup failure')):
            with self.assertRaisesRegex(SetupError, 'namespace failure'):
                monthly.run({}, self.state)
        self.assertEqual(json.loads((self.state / 'monthly-restore-pending.json').read_text())['phase'], 'namespace')

    ##################################################################################################################################################
    # test_missing_namespace_only_recovers_before_any_restoreメソッド
    # namespace作成前で検査VMもない場合だけ、削除なしで中断記録を片付ける。
    ##################################################################################################################################################
    def test_missing_namespace_only_recovers_before_any_restore(self):
        from backup.backup_cleanup import restore_check
        generation = '20270103T010000Z-12345678'
        with patch('backup.backup_cleanup.confirm'):
            monthly.consent(self.state, ask=True)
        pending = self.state / 'monthly-restore-pending.json'
        value = {'run': generation, 'cluster_uid': self.uid, 'verified': False, 'phase': 'namespace'}
        pending.write_text(json.dumps(value))
        with patch('backup.backup_cleanup.kubectl', return_value=Mock(stdout='')) as kubectl, patch('backup.backup_cleanup.Remote') as remote:
            remote.return_value.run.return_value.stdout = b'[]'
            restore_check({}, self.state, generation, automatic=True)
            self.assertEqual(kubectl.call_count, 1)
            self.assertTrue(all(call.kwargs.get('read_only') for call in remote.return_value.run.call_args_list))
            remote.return_value.run.return_value.stdout = b'[{"vmid": 901}]'
            with self.assertRaises(SetupError):
                restore_check({}, self.state, generation, automatic=True)
            value['phase'] = 'restore'
            pending.write_text(json.dumps(value))
            with self.assertRaises(SetupError):
                restore_check({}, self.state, generation, automatic=True)


if __name__ == '__main__':
    unittest.main()
