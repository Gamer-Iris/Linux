######################################################################################################################################################
# ファイル   : test_confirmation_screen.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""一時ブラウザーの失敗時の後片付けと残存の検出を確かめる。"""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from core import browser_runtime
from confirmation.external import confirmation_screen_worker as worker
from confirmation.external import confirmation_screen as screen
from core.automation_runtime import private_write


######################################################################################################################################################
# ScreenTestsクラス
# ネットワークを使わず画面と一時Podの後片付けを確認する。
######################################################################################################################################################
class ScreenTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_browser_create_lost_reply_cleanupメソッド
    # Pod作成の応答が途切れても削除と不存在の照合を行う。
    ##################################################################################################################################################
    def test_browser_create_lost_reply_cleanup(self):
        calls = []

        ##############################################################################################################################################
        # kubectl 関数
        # 最初の要求だけ通信例外を返す。
        ##############################################################################################################################################
        def kubectl(*args, **kwargs):
            calls.append(args)
            if args[0] == 'create':
                raise RuntimeError('synthetic-private')
            return SimpleNamespace(stdout=b'')

        with patch.object(browser_runtime, 'kubectl', side_effect=kubectl):
            with self.assertRaises(RuntimeError):
                browser_runtime.run_browser('', {})
        self.assertIn('delete', calls[1])
        self.assertIn('get', calls[2])

    ##################################################################################################################################################
    # test_browser_residue_rejectedメソッド
    # 削除APIの成功だけでは残存を見逃さない。
    ##################################################################################################################################################
    def test_browser_residue_rejected(self):
        ##############################################################################################################################################
        # kubectl 関数
        # 実行結果は成功でも最後の照会に残存を返す。
        ##############################################################################################################################################
        def kubectl(*args, **kwargs):
            if 'get' in args:
                return SimpleNamespace(stdout=b'pod/test-residue')
            return SimpleNamespace(stdout=json.dumps({'status': 'ok'}).encode())

        with patch.object(browser_runtime, 'kubectl', side_effect=kubectl):
            with self.assertRaises(browser_runtime.SetupError):
                browser_runtime.run_browser('', {})


if __name__ == '__main__':
    unittest.main()
