######################################################################################################################################################
# ファイル   : test_rook_secret_transfer.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
import importlib.util
import json
from pathlib import Path
import unittest


######################################################################################################################################################
# load 関数
# Rookの補助モジュールを資材内のパスから読み込む。
######################################################################################################################################################
def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[2] / 'lib' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


######################################################################################################################################################
# RookSecretTransferTestsクラス
# Cephの認証値を引数へ出さず、権限を広げずに転送することを確認する。
######################################################################################################################################################
class RookSecretTransferTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_literal_is_stdin_onlyメソッド
    # Secretの値がコマンド引数から消え、標準入力の文書へ移ることを確かめる。
    ##################################################################################################################################################
    def test_literal_is_stdin_only(self):
        value = 'dummy value=with spaces'
        command, payload = load('private_kubectl').prepare(['-n', 'test', 'create', 'secret', 'generic', '--type=kubernetes.io/rook', 'example', '--from-literal=userKey=' + value])
        self.assertNotIn(value, ' '.join(command))
        self.assertEqual(json.loads(payload)['stringData']['userKey'], value)
        self.assertEqual(command, ['-n', 'test', 'create', '-f', '-'])

    ##################################################################################################################################################
    # test_patch_is_stdin_onlyメソッド
    # patchの本文を引数へ残さず標準入力へ渡すことを確かめる。
    ##################################################################################################################################################
    def test_patch_is_stdin_only(self):
        payload = json.dumps({'stringData': {'userKey': 'dummy'}})
        command, data = load('private_kubectl').prepare(['-n', 'test', 'patch', 'secret', 'example', '-p', payload])
        self.assertNotIn(payload, command)
        self.assertEqual(data.decode(), payload)

    ##################################################################################################################################################
    # test_alias_keeps_restricted_identity_and_drops_server_metadataメソッド
    # 別名Secretで認証値を保持し、サーバー管理情報を除き、namespace変更を拒否する。
    ##################################################################################################################################################
    def test_alias_keeps_restricted_identity_and_drops_server_metadata(self):
        source = {'kind': 'Secret', 'metadata': {'name': 'restricted', 'namespace': 'test', 'uid': 'dummy'}, 'data': {'userKey': 'ZHVtbXk=', 'userID': 'cmVzdHJpY3RlZA=='}}
        result = load('normalize_rook_secrets').alias(source, 'standard', 'test')
        self.assertEqual(result['data'], source['data'])
        self.assertEqual(result['metadata'], {'name': 'standard', 'namespace': 'test'})
        with self.assertRaises(ValueError):
            load('normalize_rook_secrets').alias(source, 'standard', 'different')


if __name__ == '__main__':
    unittest.main()
