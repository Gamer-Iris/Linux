######################################################################################################################################################
# ファイル   : test_transient_settings.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""短期認証の回収で、他の設定の差や古い証跡を通さないことを検査する。"""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import yaml
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core import transient_settings as transient
from core import settings_scope
from validate.bootstrap.test_proxmox import settings as host_settings


######################################################################################################################################################
# TransientSettingsTestsクラス
# 回収の対象・証跡・失敗後の再実行を固定する。
######################################################################################################################################################
class TransientSettingsTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_values_comments_and_unrelated_changesメソッド
    # 認証のscalarだけを消し、改行と他の設定の変更は見逃さない。
    ##################################################################################################################################################
    def test_values_comments_and_unrelated_changes(self):
        source = b'# keep\r\ntailscale:\r\n  auth_key: "fixture" # keep\r\n  username: operator\r\ndatabases:\r\n  root_password: database-fixture\r\ngithub:\r\n  token: |\r\n    fixture-token\r\n'
        cleaned = transient.remove(source, transient.FIELDS)
        self.assertIn(b'auth_key: "" # keep\r\n', cleaned)
        self.assertEqual(yaml.safe_load(cleaned)['databases']['root_password'], 'database-fixture')
        self.assertTrue(transient.equivalent(source, cleaned))
        self.assertFalse(transient.equivalent(source, cleaned.replace(b'database-fixture', b'changed')))
        with self.assertRaises(transient.SetupError):
            transient.remove(source, {'databases.root_password'})
        for bad in (b'tailscale:\n  auth_key: [secret]\n', b'tailscale:\n  auth_key: one\n  auth_key: two\n', b'other: &key secret\ntailscale:\n  auth_key: *key\n'):
            with self.assertRaises(transient.SetupError):
                transient.remove(bad, transient.FIELDS)

    ##################################################################################################################################################
    # test_proof_and_resumeメソッド
    # 元のhashに対応する証跡だけを移し、途中失敗から同じ内容へ再開する。
    ##################################################################################################################################################
    def test_proof_and_resume(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            if os.name == 'nt':
                permission = patch.object(transient, 'check_private', side_effect=lambda path: self.assertEqual(path.parent, state))
                permission.start()
                self.addCleanup(permission.stop)
            source = state / 'settings.yml'
            original = b'tailscale:\n  auth_key: fixture\nnormal: unchanged\n'
            source.write_bytes(original)
            source.chmod(0o600)
            old = hashlib.sha256(original).hexdigest()
            (state / 'apps-ready').write_text(json.dumps({'settings_sha256': old}))
            (state / 'restore-verified.json').write_text(json.dumps({'settings_sha256': 'stale'}))
            actual = transient.private_write

            ##########################################################################################################################################
            # write 関数
            # 原本の回収後に証跡の保存だけを失敗させる。
            ##########################################################################################################################################
            def write(path, data):
                if path.name == 'apps-ready':
                    raise OSError('interrupted')
                actual(path, data)
            with patch.object(transient, 'private_write', side_effect=write):
                with self.assertRaises(OSError):
                    transient.consume(source, state)
            self.assertNotIn(b'fixture', source.read_bytes())
            self.assertTrue((state / 'transient-settings-pending.json').exists())
            transient.consume(source, state)
            self.assertEqual(json.loads((state / 'apps-ready').read_text())['settings_sha256'], hashlib.sha256(source.read_bytes()).hexdigest())
            self.assertEqual(json.loads((state / 'restore-verified.json').read_text())['settings_sha256'], 'stale')
            self.assertFalse((state / 'transient-settings-pending.json').exists())

    ##################################################################################################################################################
    # test_host_scopesメソッド
    # 他の台には通知に必要な値以外を渡さない。
    ##################################################################################################################################################
    def test_host_scopes(self):
        settings = host_settings()
        settings['discord'] = {'url': 'fixture-notice'}
        settings['appnotice'] = {'enabled': False}
        for name in [f'pve-0{i}' for i in range(1, 7)] + ['ubuntu-201', 'ubuntu-301']:
            self.assertEqual(settings_scope.for_host(settings, name), {})
        self.assertIs(settings_scope.for_host(settings, 'ubuntu-101'), settings)
        with self.assertRaises(settings_scope.SetupError):
            settings_scope.for_host(settings, 'foreign')


if __name__ == '__main__':
    unittest.main()
