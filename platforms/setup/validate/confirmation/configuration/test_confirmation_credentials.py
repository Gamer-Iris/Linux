######################################################################################################################################################
# ファイル   : test_confirmation_credentials.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""新旧の認証値を取り違えず、通信失敗を拒否成功にしない。"""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.configuration import confirmation_credentials as credentials


######################################################################################################################################################
# CredentialProbeTestsクラス
# 合成した値だけで成否の組合せを検証する。
######################################################################################################################################################
class CredentialProbeTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_same_value_never_passesメソッド
    # 変更していない値は認証成功でも不合格にする。
    ##################################################################################################################################################
    def test_same_value_never_passes(self):
        check = Mock(return_value=True)
        self.assertFalse(credentials.pair(check, 'fixture', 'fixture'))
        check.assert_not_called()

    ##################################################################################################################################################
    # test_new_success_and_explicit_old_denial_requiredメソッド
    # 新認証の失敗と、旧認証の通信失敗は合格にしない。
    ##################################################################################################################################################
    def test_new_success_and_explicit_old_denial_required(self):
        for values, expected in [([True, False], True), ([True, None], False), ([True, True], False), ([False], False)]:
            check = Mock(side_effect=values)
            self.assertEqual(credentials.pair(check, 'fixture-before', 'fixture-after'), expected)
            self.assertEqual(check.call_args_list[0].args, ('fixture-after',))


if __name__ == '__main__':
    unittest.main()
