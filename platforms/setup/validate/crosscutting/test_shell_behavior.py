######################################################################################################################################################
# ファイル   : test_shell_behavior.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Exercise notification routing and SMB safety with local command doubles."""
import pathlib
import shutil
import subprocess
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[4]
BASH = shutil.which('bash') or 'C:/Program Files/Git/bin/bash.exe'


######################################################################################################################################################
# run 関数
# 資材を作業フォルダとしてshellを時間制限付きで実行し、出力を回収する。
######################################################################################################################################################
def run(script):
    return subprocess.run([BASH], input=script, text=True, encoding='utf-8', capture_output=True, timeout=10, cwd=ROOT)


######################################################################################################################################################
# ShellBehaviorTestsクラス
# 対象の同一性を確認してから開始・停止・削除することを確認する。
######################################################################################################################################################
class ShellBehaviorTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_minecraft_identity_failure_controls_stop_and_startメソッド
    # PVC照合の失敗時にはMinecraft開始・停止や自動同期の変更へ進まないことを確かめる。
    ##################################################################################################################################################
    def test_minecraft_identity_failure_controls_stop_and_start(self):
        import sys
        import tempfile
        from unittest.mock import Mock, patch
        sys.path.insert(0, str(ROOT / 'platforms/setup'))
        from game.minecraft import minecraft_control as control
        from security.ssh_keys import SetupError
        for start in (False, True):
            with tempfile.TemporaryDirectory() as temp, patch.object(control.minecraft, 'verify_volumes', side_effect=SetupError('synthetic')), patch.object(control.minecraft, 'stop') as stop, patch.object(control, 'Quiesce') as quiet:
                with self.assertRaises(SetupError):
                    control.control({}, pathlib.Path(temp), start=start)
                quiet.assert_not_called()
                stop.assert_not_called()

    ##################################################################################################################################################
    # test_notifications_route_same_user_to_configured_known_hostメソッド
    # 通知先はユーザー名だけで選ばず、設定IPに対応する既知hostへ送ることを確かめる。
    ##################################################################################################################################################
    def test_notifications_route_same_user_to_configured_known_host(self):
        import sys
        from unittest.mock import Mock, patch
        sys.path.insert(0, str(ROOT / 'platforms/setup'))
        from maintenance import health_operations as health
        for enabled in (True, False):
            settings = {'appnotice': {'enabled': enabled, 'ip': '192.0.2.20', 'username': 'same'}}
            remote = Mock(hosts={'pve-06': {'ip': '192.0.2.20', 'user': 'same'}})
            remote.base.return_value = ['ssh', 'same@192.0.2.20']
            with patch.object(health, 'Remote', return_value=remote), patch.object(health, 'command') as command:
                health.notify(settings, 'health', 'START')
            self.assertEqual(int(enabled), command.call_count)
            if enabled:
                self.assertIn('same@192.0.2.20', command.call_args.args[0])
                self.assertIn(b'hostname -s', command.call_args.kwargs['data'])

    ##################################################################################################################################################
    # test_smb_in_use_stops_before_deleteメソッド
    # 使用中のSMBを削除せず、未使用時だけPVC・PVの削除待ちを行うことを確かめる。
    ##################################################################################################################################################
    def test_smb_in_use_stops_before_delete(self):
        tasks = yaml.safe_load((ROOT / 'platforms/setup/roles/control_plane/tasks/apps_extras.yml').read_text(encoding='utf-8'))
        shell = next(t['ansible.builtin.command']['stdin'] for t in tasks if t['name'].startswith('Navidrome SMB'))
        # kubectlとPythonを模擬し、状態遷移の保護処理だけを実行する。
        guard = shell[shell.index('existing_source='):shell.index('\nexport SMB_IP')]
        for consumers, replicas in ((0, 0), (1, 0), (0, 1)):
            script = '''
set -euo pipefail
SMB_SOURCE=//new/music
kubectl() {
    case "$*" in
        'get pv '* ) printf '//old/music';;
        *'get pods '* ) printf '{}';;
        *'get deployment '* ) printf '%s' "$REPLICAS";;
        *'delete '* ) printf 'DELETE %s\\n' "$*";;
        * ) return 99;;
    esac
}
'''+f'REPLICAS={replicas}\n'+f'python3() {{ while IFS= read -r line; do :; done; printf "{consumers}"; }}\n'+guard
            result = run(script)
            self.assertEqual(consumers != 0 or replicas != 0, result.returncode != 0, result.stderr)
            self.assertEqual(consumers == 0 and replicas == 0, 'DELETE' in result.stdout)
            if consumers == 0 and replicas == 0:
                self.assertEqual(2, result.stdout.count('--timeout=120s'))


if __name__ == '__main__':
    unittest.main()
