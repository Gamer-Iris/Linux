######################################################################################################################################################
# ファイル   : test_password_policy.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

# [環境設定エリア]
######################################################################################################################################################
import copy
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from security.password_policy import policy_errors
from security.ssh_keys import load_hosts; from security.ssh_keys import PLACEHOLDER
from validate.crosscutting.test_validate_settings import valid_settings


######################################################################################################################################################
# PasswordPolicyTestsクラス
# 値を漏らさず共有を拒否し、同じnodeの初回root認証だけを例外にする。
######################################################################################################################################################
class PasswordPolicyTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_distinct_and_duplicateメソッド
    # 専用値の空欄と用途間の共有を、項目名だけで報告する。
    ##################################################################################################################################################
    def test_distinct_and_duplicate(self):
        settings = valid_settings()
        self.assertEqual([], policy_errors(settings))
        for field in ('', None, PLACEHOLDER):
            bad = copy.deepcopy(settings)
            bad['databases']['database1']['password'] = field
            self.assertTrue(policy_errors(bad))
        bad = copy.deepcopy(settings)
        bad['databases']['database2']['password'] = bad['databases']['database1']['password']
        errors = policy_errors(bad)
        self.assertTrue(errors)
        self.assertNotIn(bad['databases']['database1']['password'], str(errors))
        self.assertIn('databases.database2.password', str(errors))

    ##################################################################################################################################################
    # test_node_exceptionsメソッド
    # 共通値と管理VM、同じnodeのrootだけを共有可能とする。
    ##################################################################################################################################################
    def test_node_exceptions(self):
        settings = valid_settings()
        node = settings['nodes']['control_plane'][0]
        node.update(password=settings['password'], root_password=settings['password'])
        self.assertEqual([], policy_errors(settings))
        settings['nodes']['workers'] = [dict(node)]
        self.assertTrue(policy_errors(settings))

    ##################################################################################################################################################
    # test_root_fallback_and_key_onlyメソッド
    # rootの省略・空欄・雛形・別値と鍵専用hostの分離を確かめる。
    ##################################################################################################################################################
    def test_root_fallback_and_key_only(self):
        for name in ('pve-01', 'pve-02', 'pve-03', 'pve-04', 'pve-05', 'pve-06'):
            for root in (None, '', PLACEHOLDER, 'synthetic-different-root'):
                for own in (None, 'synthetic-node'):
                    node = dict(name=name, username=name, ip='192.0.2.1')
                    if root is not None: node['root_password'] = root
                    if own is not None: node['password'] = own
                    settings = dict(password='synthetic-common', safety={'protected_hosts': []}, nodes={'proxmox': [node]})
                    result = load_hosts(settings, ['proxmox'])[0]
                    expected = root if root and PLACEHOLDER not in root else (own or settings['password'])
                    if name == 'pve-06' and root != 'synthetic-different-root': expected = ''
                    self.assertEqual(expected, result['root_password'])

if __name__ == '__main__':
    unittest.main()
