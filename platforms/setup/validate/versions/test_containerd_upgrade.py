######################################################################################################################################################
# ファイル   : test_containerd_upgrade.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from versions import containerd_upgrade as module
from maintenance import health_operations
from core.automation_runtime import require_no_maintenance
from security.ssh_keys import SetupError
from validate.crosscutting.test_validate_settings import valid_settings


######################################################################################################################################################
# ContainerdUpgradeTestsクラス
# containerdの更新範囲と、失敗時に次のnodeへ進まないことを確認する。
######################################################################################################################################################
class ContainerdUpgradeTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_script_refuses_wrong_host_before_installerメソッド
    # 対象外hostではPythonの導入処理へ進まないことを確かめる。
    ##################################################################################################################################################
    def test_script_refuses_wrong_host_before_installer(self):
        from validate.crosscutting.test_shell_behavior import run
        body = module.install_script('ubuntu-201', '2.4.3', module.read_lock()['versions']['containerd'])
        result = run('set -euo pipefail\nhostname() { echo pve-04; }\npython3() { echo INSTALL >&2; }\n' + body)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('INSTALL', result.stderr)

    ##################################################################################################################################################
    # test_minor_downgrade_and_unrelated_version_changes_stopメソッド
    # minor変更・降版・他の版の同時変更と、対象外hostへの適用を拒否することを確かめる。
    ##################################################################################################################################################
    def test_minor_downgrade_and_unrelated_version_changes_stop(self):
        settings = valid_settings()
        lock = module.read_lock()
        settings['kubernetes'].update(lock['kubernetes'])
        settings['versions'].update(lock['versions'])
        for target in ('2.3.9-1~ubuntu.24.04~noble', '2.4.2-1~ubuntu.24.04~noble', '2.5.0-1~ubuntu.24.04~noble'):
            changed = copy.deepcopy(lock)
            changed['versions']['containerd'] = target
            with self.assertRaises(SetupError): module.target_version(settings, changed)
        changed = copy.deepcopy(lock)
        changed['versions']['helm'] = 'v9.0.0'
        with self.assertRaises(SetupError): module.target_version(settings, changed)
        with self.assertRaises(SetupError): module.install_script('pve-04', 'old', 'new')

    ##################################################################################################################################################
    # test_failed_node_stops_next_target_and_retry_preserves_backupメソッド
    # 失敗nodeで停止し、再試行で同じバックアップを使い、完了後の設定と記録を更新する。
    ##################################################################################################################################################
    def test_failed_node_stops_next_target_and_retry_preserves_backup(self, health_check=None):
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            state = Path(tmp)
            source = state / 'settings.yml'
            settings = valid_settings()
            lock = module.read_lock()
            settings['kubernetes'].update(lock['kubernetes'])
            settings['versions'].update(lock['versions'])
            settings['versions']['containerd'] = '2.4.3-1~ubuntu.24.04~noble'
            source.write_text(yaml.safe_dump(settings), encoding='utf-8')
            (state / 'current-settings.yml').write_bytes(source.read_bytes())
            (state / 'apps-ready').write_bytes(b'')
            (state / 'operations-ready').write_text(json.dumps({'settings_sha256': hashlib.sha256(source.read_bytes()).hexdigest()}), encoding='utf-8')
            lock['versions']['containerd'] = '2.4.4'
            remote = Mock()
            remote.run.side_effect = SetupError('synthetic package failure')
            backup = Mock(return_value='synthetic-backup')
            for name, value in [('SETTINGS', source), ('read_lock', Mock(return_value=lock)), ('Remote', Mock(return_value=remote)), ('run_backup', backup), ('ceph', Mock()), ('update_lock', Mock()), ('drain_node', Mock(return_value=True)), ('kubectl', Mock())]:
                stack.enter_context(patch.object(module, name, value))
            stack.enter_context(patch.object(health_operations, 'check', side_effect=health_check))
            stack.enter_context(patch.object(module.sys.stdin, 'isatty', return_value=True))
            stack.enter_context(patch('builtins.input', return_value='UPDATE'))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            with self.assertRaises(SetupError): module.upgrade(settings, state)
            self.assertEqual(['ubuntu-201'], [c.args[0] for c in remote.run.call_args_list])
            self.assertFalse(any(c.args[0] == 'uncordon' for c in module.kubectl.call_args_list))
            self.assertTrue((state / 'containerd-pending.json').exists())
            with self.assertRaises(SetupError): require_no_maintenance(state)
            remote.run.side_effect = None
            module.upgrade(settings, state)
            self.assertEqual(1, backup.call_count)
            self.assertEqual(list(module.NODES), [c.args[0] for c in remote.run.call_args_list[1:]])
            self.assertFalse((state / 'containerd-pending.json').exists())
            self.assertFalse((state / 'operations-ready').exists())
            self.assertEqual(source.read_bytes(), (state / 'current-settings.yml').read_bytes())
            self.assertEqual(lock['versions']['containerd'], yaml.safe_load(source.read_bytes())['versions']['containerd'])


if __name__ == '__main__':
    unittest.main()
