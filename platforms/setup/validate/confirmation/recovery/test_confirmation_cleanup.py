######################################################################################################################################################
# ファイル   : test_confirmation_cleanup.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""所有者違いと削除後の残存を見逃さない。"""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.recovery import confirmation_cleanup as cleanup


######################################################################################################################################################
# CleanupTestsクラス
# 実ファイルの記録と模擬APIで中断後の再実行を確かめる。
######################################################################################################################################################
class CleanupTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_foreign_resource_never_deletedメソッド
    # 同じ名前の別の物を削除しない。
    ##################################################################################################################################################
    def test_foreign_resource_never_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'journal.json'
            cleanup.remember(path, 'pod', 'linux-browser-' + 'a' * 16, 'default', 'b' * 32)
            with patch.object(cleanup, 'read', return_value=json.loads(path.read_text())), patch.object(cleanup, 'kubectl', return_value=SimpleNamespace(stdout=b'{"metadata":{"annotations":{}}}')) as execute:
                with self.assertRaises(cleanup.SetupError):
                    cleanup.cleanup(path)
            self.assertEqual(execute.call_count, 1)

    ##################################################################################################################################################
    # test_absence_and_repeatメソッド
    # 作成されなかった対象は記録だけを消し、再実行できる。
    ##################################################################################################################################################
    def test_absence_and_repeat(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'journal.json'
            cleanup.remember(path, 'pod', 'linux-browser-' + 'a' * 16, 'default', 'b' * 32)
            with patch.object(cleanup, 'kubectl', return_value=SimpleNamespace(stdout=b'')):
                # Windowsのmode解釈は実機のPOSIXとは異なるためreadの権限だけを模擬する。
                with patch.object(cleanup, 'read', side_effect=lambda value: json.loads(value.read_text())):
                    self.assertTrue(cleanup.cleanup(path))
                    self.assertTrue(cleanup.cleanup(path))
            self.assertEqual(json.loads(path.read_text()), [])


if __name__ == '__main__':
    unittest.main()
