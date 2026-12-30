######################################################################################################################################################
# ファイル   : test_confirmation_security.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""通信失敗を認証拒否と取り違えないことを確かめる。"""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.configuration import confirmation_security as security


######################################################################################################################################################
# SecurityTestsクラス
# SSHの応答だけを模擬し、実機には接続しない。
######################################################################################################################################################
class SecurityTests(unittest.TestCase):
    ##################################################################################################################################################
    # outcomesメソッド
    # 正常鍵、二つの禁止方式、rootの応答を作る。
    ##################################################################################################################################################
    def outcomes(self, offered=b'publickey', root=b'Permission denied (publickey).', positive=0):
        return [SimpleNamespace(returncode=positive, stderr=b'')] + [SimpleNamespace(returncode=255, stderr=b'Authentications that can continue: ' + offered + b'\n')] * 2 + [SimpleNamespace(returncode=255, stderr=root)]

    ##################################################################################################################################################
    # test_only_explicit_refusal_is_passメソッド
    # 経路障害、許可された禁止方式、root成功相当を拒否する。
    ##################################################################################################################################################
    def test_only_explicit_refusal_is_pass(self):
        remote = SimpleNamespace(hosts={'pve-01': {'ip': 'example.invalid'}}, base=lambda name: ['ssh', '-o', 'PreferredAuthentications=publickey', 'test@example.invalid'])
        cases = [(self.outcomes(), True), (self.outcomes(offered=b'publickey,password'), False), (self.outcomes(root=b'Connection timed out'), False), (self.outcomes(positive=255), False)]
        with patch.object(security, 'Remote', return_value=remote):
            for responses, expected in cases:
                with self.subTest(expected=expected), patch.object(security.subprocess, 'run', side_effect=responses):
                    self.assertEqual(security.ssh_refusal({}), {'S01-01': expected})


if __name__ == '__main__':
    unittest.main()
