######################################################################################################################################################
# ファイル   : test_confirmation_retired.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""削除の承認を代行せず、残存と解除失敗を検出する。"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.recovery import confirmation_retired as trial


######################################################################################################################################################
# RetiredTestsクラス
# 完了記録だけでは合格せず、読み取り失敗でも共有を解除する。
######################################################################################################################################################
class RetiredTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_record_and_actual_absence_and_unmountメソッド
    # 残存、未承認、mount失敗、解除失敗をそれぞれ拒否する。
    ##################################################################################################################################################
    def test_record_and_actual_absence_and_unmount(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            current, source = '11111111-1111-4111-8111-111111111111', '22222222-2222-4222-8222-222222222222'
            (state / 'cluster-uid').write_text(current)
            folder = state / 'linux-production' / current
            folder.mkdir(parents=True)
            settings = {'backup': {'smb_server': 'test-server', 'smb_share': 'test-share'}}
            saved = {'source_uid': source, 'current_uid': current, 'share_sha256': hashlib.sha256(json.dumps(['test-server', 'test-share'], separators=(',', ':')).encode()).hexdigest(), 'approved': True, 'completed': True, 'creation_id': source, 'files': {'.': {'kind': 'directory'}}}
            with patch.object(trial, 'private_json', return_value=saved), patch.object(trial, 'mount_store', return_value=folder) as mount, patch.object(trial, 'unmount_store') as unmount:
                self.assertTrue(trial.verify(settings, state, source))
                (folder.parent / source).mkdir()
                self.assertFalse(trial.verify(settings, state, source))
                (folder.parent / source).rmdir()
                mount.side_effect = RuntimeError('test-mount')
                with self.assertRaises(RuntimeError):
                    trial.verify(settings, state, source)
                self.assertEqual(unmount.call_count, 3)
                mount.side_effect = None
                unmount.side_effect = RuntimeError('test-unmount')
                with self.assertRaises(RuntimeError):
                    trial.verify(settings, state, source)
                saved['approved'] = False
                mount.reset_mock()
                with self.assertRaises(trial.SetupError):
                    trial.verify(settings, state, source)
                mount.assert_not_called()

    ##################################################################################################################################################
    # test_orphan_residue_and_retention_recordメソッド
    # 所有記録から漏れた試験用Podも不合格にし、消せない記録を明示する。
    ##################################################################################################################################################
    def test_orphan_residue_and_retention_record(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            with patch.object(trial, 'clean') as clean, patch.object(trial, 'verify', return_value=True), patch.object(trial, 'kubectl', return_value=SimpleNamespace(stdout=b'{"items":[]}')) as kube:
                self.assertTrue(trial.residue({}, state, 'test'))
                self.assertTrue((state / 'confirmation-retention.json').exists())
                kube.return_value.stdout = b'{"items":[{"metadata":{"name":"test-confirmation-orphan"}}]}'
                self.assertFalse(trial.residue({}, state, 'test'))
                clean.side_effect = RuntimeError('test-cleanup')
                with self.assertRaises(RuntimeError):
                    trial.residue({}, state, 'test')


if __name__ == '__main__':
    unittest.main()
