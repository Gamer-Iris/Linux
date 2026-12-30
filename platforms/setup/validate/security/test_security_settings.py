######################################################################################################################################################
# ファイル   : test_security_settings.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""任意の安全設定が空でも既存の構築設定を受け付けることを検査する。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from security import security_settings as security


######################################################################################################################################################
# SecuritySettingsTestsクラス
# 任意性を保ちながら、許可範囲と日付の入力間違いを止める。
######################################################################################################################################################
class SecuritySettingsTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_missing_and_blank_fields_are_allowedメソッド
    # 未指定、空の項目、期限不明を構築の妨げにしない。
    ##################################################################################################################################################
    def test_missing_and_blank_fields_are_allowed(self):
        for config in (None, {}, {'management_cidrs': [], 'credential_expiry': {}}, {'management_cidrs': None, 'credential_expiry': None}, {'credential_expiry': {'github_setup': ''}}):
            self.assertEqual([], security.errors({'security': config}))
        self.assertEqual({'management_cidrs', 'credential_expiry'}, security.FIELDS)

    ##################################################################################################################################################
    # test_valid_addresses_and_datesメソッド
    # 管理端末のIPv4/IPv6と正しい期限を受け付ける。
    ##################################################################################################################################################
    def test_valid_addresses_and_dates(self):
        self.assertEqual([], security.errors({'security': {'management_cidrs': ['192.0.2.10/32', '2001:db8::1/128'], 'credential_expiry': {'github_setup': '2027-06-01'}}}))

    ##################################################################################################################################################
    # test_unbounded_access_and_invalid_dates_are_rejectedメソッド
    # 全世界、パス、誤った日付、未知の項目を拒否する。
    ##################################################################################################################################################
    def test_unbounded_access_and_invalid_dates_are_rejected(self):
        for config in ({'management_cidrs': False}, {'credential_expiry': False}, {'management_cidrs': ['0.0.0.0/0']}, {'management_cidrs': ['::/0']}, {'management_cidrs': ['../x']}, {'management_cidrs': '192.0.2.10'}, {'credential_expiry': {'github_setup': '2027-02-29'}}, {'credential_expiry': {'unknown': '2027-01-01'}}, {'unknown': True}):
            self.assertTrue(security.errors({'security': config}))


if __name__ == '__main__':
    unittest.main()
