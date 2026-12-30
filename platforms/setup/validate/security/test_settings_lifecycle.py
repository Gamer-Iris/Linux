######################################################################################################################################################
# ファイル   : test_settings_lifecycle.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from security import settings_lifecycle as lifecycle
from core import transient_settings
from tools.settings_transfer import reconcile
from core.transient_settings import FIELDS
from security.ssh_keys import SetupError


######################################################################################################################################################
# LifecycleTestsクラス
# 回収時期、項目限定、現在の運用設定の保持と失敗時停止を検査する。
######################################################################################################################################################
class LifecycleTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_reconcileメソッド
    # 空の構築用認証だけを補い、現在のパスワードを古い控えで戻さない。
    ##################################################################################################################################################
    def test_reconcile(self):
        now = b'password: current\ntailscale:\n  auth_key: ""\n'
        old = b'password: old\ntailscale:\n  auth_key: fixture\n'
        result = yaml.safe_load(reconcile(now, old))
        self.assertEqual(result, {'password': 'current', 'tailscale': {'auth_key': 'fixture'}})
        self.assertEqual(reconcile(old, now), old)

    ##################################################################################################################################################
    # test_finish_and_restoreメソッド
    # 本公開成功と対話確認の後だけ回収し、固定項目だけを復帰する。
    ##################################################################################################################################################
    def test_finish_and_restore(self):
        values = {name: 'fixture-' + str(i) for i, name in enumerate(sorted(FIELDS))}
        doc = {'password': 'unchanged'}
        for name, value in values.items():
            group, key = name.split('.')
            doc.setdefault(group, {})[key] = value
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            path = state / 'settings.yml'
            raw = yaml.safe_dump(doc).encode()
            path.write_bytes(raw)
            (state / 'current-settings.yml').write_bytes(raw)
            with self.assertRaises(SetupError):
                lifecycle.finish(path, state)
            (state / 'published').write_text('ok')
            (state / 'production-published.json').write_text(json.dumps({'settings_sha256': hashlib.sha256(raw).hexdigest()}))
            (state / 'publication-test.json').write_text('{}')
            with self.assertRaises(SetupError):
                lifecycle.finish(path, state)
            (state / 'publication-test.json').unlink()
            with patch('core.transient_settings.check_private'), patch.object(sys.stdin, 'isatty', return_value=True), patch('builtins.input', return_value='NO'):
                with self.assertRaises(SetupError):
                    lifecycle.finish(path, state)
            self.assertEqual(path.read_bytes(), raw)
            with patch('core.transient_settings.check_private'), patch.object(sys.stdin, 'isatty', return_value=True), patch('builtins.input', return_value='FINISH'):
                lifecycle.finish(path, state)
                self.assertEqual(yaml.safe_load(path.read_bytes())['tailscale']['auth_key'], '')
                lifecycle.restore(path, state, values)
            self.assertEqual(yaml.safe_load(path.read_bytes()), doc)
            writer = transient_settings.private_write
            with patch('core.transient_settings.check_private'), patch.object(sys.stdin, 'isatty', return_value=True), patch('builtins.input', return_value='FINISH'):
                with patch('core.transient_settings.private_write', side_effect=lambda target, data: (_ for _ in ()).throw(OSError('fixture interruption')) if target.name == 'current-settings.yml' else writer(target, data)):
                    with self.assertRaises(OSError):
                        lifecycle.finish(path, state)
                self.assertTrue((state / 'transient-settings-pending.json').exists())
                self.assertFalse((state / 'settings-finished.json').exists())
                lifecycle.finish(path, state)
                self.assertFalse((state / 'transient-settings-pending.json').exists())
                self.assertEqual(yaml.safe_load(path.read_bytes())['password'], 'unchanged')
                lifecycle.finish(path, state)
                lifecycle.restore(path, state, values)
            self.assertEqual(yaml.safe_load(path.read_bytes()), doc)
            with self.assertRaises(SetupError):
                lifecycle.restore(path, state, dict(values, password='bad'))
            with self.assertRaises(SetupError):
                lifecycle.restore(path, state, dict(values, **{'tailscale.auth_key': 'different'}))


if __name__ == '__main__':
    unittest.main()
