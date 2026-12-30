######################################################################################################################################################
# ファイル   : test_settings_transfer.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools import settings_transfer as transfer, collect_keys
from security.ssh_keys import SetupError


######################################################################################################################################################
# SettingsTransferTestsクラス
# 接続失敗と実行先の拒否を区別し、外部の詳細が表示されないことを確かめる。
######################################################################################################################################################
class SettingsTransferTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_error_displayメソッド
    # 固定の拒否理由を保ち、その他の例外は種類だけを表示する。
    ##################################################################################################################################################
    def test_error_display(self):
        for error, expected in ((SetupError('固定の拒否理由'), '固定の拒否理由'), (ValueError('fixture-sensitive-value'), 'ValueError'), (OSError('fixture-sensitive-value'), 'OSError')):
            with patch.object(transfer, 'main', side_effect=error), self.assertRaises(SystemExit) as caught:
                transfer.entrypoint()
            self.assertIn(expected, str(caught.exception))
            self.assertNotIn('fixture-sensitive-value', str(caught.exception))

    ##################################################################################################################################################
    # test_transport_errorsメソッド
    # SSHを模擬して終了コードで分類し、鍵回収用の既存動作も維持する。
    ##################################################################################################################################################
    def test_transport_errors(self):
        host = {'user': 'fixture', 'ip': '192.0.2.1'}
        for code in (255, 1, 2):
            result = SimpleNamespace(returncode=code, stdout=b'fixture-sensitive-value', stderr=b'fixture-sensitive-value')
            with patch.object(collect_keys.subprocess, 'run', return_value=result) as run:
                with self.assertRaises(SetupError) as caught:
                    transfer.ssh('ssh', host, Path('fixture-known'), 'fixture-input', [], failure_messages=transfer.FAILURE_MESSAGES)
                self.assertEqual(str(caught.exception), transfer.FAILURE_MESSAGES[0 if code == 255 else 1])
                self.assertNotIn('fixture-sensitive-value', str(caught.exception))
                self.assertEqual(run.call_args.kwargs['input'], b'fixture-input')
                with self.assertRaisesRegex(SetupError, '鍵の転送'):
                    collect_keys.ssh('ssh', host, Path('fixture-known'), '', [])
        with patch.object(collect_keys.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=b'fixture-response')):
            self.assertEqual(transfer.ssh('ssh', host, Path('fixture-known'), '', [], failure_messages=transfer.FAILURE_MESSAGES), b'fixture-response')


if __name__ == '__main__':
    unittest.main()
