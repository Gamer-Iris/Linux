######################################################################################################################################################
# ファイル   : test_confirmation_archives.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""復号検査と残存確認の失敗を成功と区別する。"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.recovery import confirmation_operations as operations
from core.automation_runtime import private_write


######################################################################################################################################################
# ArchiveTestsクラス
# 記録と実際の消去・読み出し結果を別々に検査する。
######################################################################################################################################################
class ArchiveTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_decryption_failure_still_unmounts_and_never_passesメソッド
    # 九台の読み切りと途中の復号失敗後の解除を確かめる。
    ##################################################################################################################################################
    def test_decryption_failure_still_unmounts_and_never_passes(self):
        for failed in (False, True):
            with tempfile.TemporaryDirectory() as directory:
                state = Path(directory)
                settings = state / 'settings.yml'
                settings.write_bytes(b'test')
                fingerprint = hashlib.sha256(b'test').hexdigest()
                run = '20261228T000000Z-12345678'
                (state / 'cluster-uid').write_text('test-cluster')
                (state / 'latest-full-backup').write_text(run)
                work = state / 'operations' / run
                work.mkdir(parents=True)
                private_write(work / 'backup-complete.json', json.dumps({'backup_complete': True, 'full': True, 'settings_sha256': fingerprint, 'cluster_uid': 'test-cluster'}))
                store = Mock()
                if failed:
                    store.restore.side_effect = [None, RuntimeError('test-failure')]
                source = json.loads((work / 'backup-complete.json').read_text())
                with patch('backup.degraded.source_plan', return_value=source), patch.object(operations, 'private_json', side_effect=lambda path: json.loads(path.read_text())), patch.object(operations, 'SETTINGS', settings), patch('core.operations_runtime.Remote', return_value=Mock(hosts={str(i): {} for i in range(9)})), patch('backup.backup_store.mount_store', return_value=state), patch('backup.backup_store.Store', return_value=store), patch('backup.backup_store.unmount_store') as unmount:
                    if failed:
                        with self.assertRaises(RuntimeError):
                            operations.host_archives({}, state)
                    else:
                        self.assertTrue(operations.host_archives({}, state))
                        self.assertEqual(store.restore.call_count, 9)
                    unmount.assert_called_once_with({})

    ##################################################################################################################################################
    # test_cleanup_requires_actual_absence_of_namespace_pv_and_vmメソッド
    # 完了印があっても一つ残れば不合格にする。
    ##################################################################################################################################################
    def test_cleanup_requires_actual_absence_of_namespace_pv_and_vm(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            run = '20261228T000000Z-12345678'
            work = state / 'operations' / run
            work.mkdir(parents=True)
            (state / 'cluster-uid').write_text('test-cluster')
            (work / 'cleanup-complete').write_text('complete')
            private_write(work / 'cleanup.json', json.dumps({'run': run, 'cluster_uid': 'test-cluster', 'volumes': [['test-pv', 'test-uid']]}))
            remote = Mock()
            remote.run.return_value.stdout = b'[]'
            with patch.object(operations, 'private_json', side_effect=lambda path: json.loads(path.read_text())), patch('core.operations_runtime.Remote', return_value=remote), patch('apps.kubectl', return_value=SimpleNamespace(stdout=b'')) as kubectl:
                self.assertTrue(operations.restored_resources_absent({}, state))
                kubectl.return_value.stdout = b'test-residual'
                self.assertFalse(operations.restored_resources_absent({}, state))
                kubectl.return_value.stdout = b''
                from backup.backup_virtual_machines import TARGETS
                remote.run.return_value.stdout = json.dumps([{'vmid': TARGETS[0][2]}]).encode()
                self.assertFalse(operations.restored_resources_absent({}, state))


if __name__ == '__main__':
    unittest.main()
