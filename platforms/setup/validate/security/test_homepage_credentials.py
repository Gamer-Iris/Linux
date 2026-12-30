######################################################################################################################################################
# ファイル   : test_homepage_credentials.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""専用パスワードの再実行と変更、およびNodeとの形式互換を確認する。"""
from pathlib import Path
import json
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from security.homepage_credentials import values


######################################################################################################################################################
# HomepageCredentialTestsクラス
# 平文を生成資材に含めず、必要な場合だけ鍵を変更する。
######################################################################################################################################################
class HomepageCredentialTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_reapply_and_rotationメソッド
    # 同じ入力は維持し、変更はsaltとsession鍵を更新する。
    ##################################################################################################################################################
    def test_reapply_and_rotation(self):
        first = values('synthetic-homepage-password')
        self.assertEqual(first, values('synthetic-homepage-password', first))
        changed = values('different-homepage-password', first)
        self.assertNotEqual(first['password-hash'], changed['password-hash'])
        self.assertNotEqual(first['session-key'], changed['session-key'])
        self.assertEqual({'password-hash', 'session-key'}, set(first))
        self.assertNotIn('synthetic-homepage-password', json.dumps(first))
        with self.assertRaises(ValueError):
            values('short')

    ##################################################################################################################################################
    # test_node_verifies_python_hashメソッド
    # 同じ形式のハッシュをNode標準scryptで照合する。
    ##################################################################################################################################################
    @unittest.skipUnless(shutil.which('node'), 'NodeがこのPCにありません')
    def test_node_verifies_python_hash(self):
        app = (Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/homepage/site/server/settings-auth.cjs')
        script = "const fs=require('fs');const input=JSON.parse(fs.readFileSync(0,'utf8'));const auth=require(process.argv[1]);if(!auth.passwordMatches(input.password,input.hash)||auth.passwordMatches('wrong',input.hash))process.exit(1);"
        password = 'synthetic-interoperability-password'
        result = subprocess.run([shutil.which('node'), '-e', script, str(app)], input=json.dumps({'password': password, 'hash': values(password)['password-hash']}).encode(), capture_output=True)
        self.assertEqual(0, result.returncode)


if __name__ == '__main__':
    unittest.main()
