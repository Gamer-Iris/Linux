######################################################################################################################################################
# ファイル   : test_registration_transport.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""初回登録の転送、失敗時の権限回収、公開停止の独立性を検査する。"""
import base64
import contextlib
import os
from pathlib import Path
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from security import ssh_keys
from network import publication
from maintenance import health_operations

BASH = shutil.which('bash') or 'C:/Program Files/Git/bin/bash.exe'


######################################################################################################################################################
# RegistrationTransportTestsクラス
# 長い本文も完全に届いた場合だけ実行する。
######################################################################################################################################################
class RegistrationTransportTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_registration_command_and_lines_are_boundedメソッド
    # 実資材全体が引数に混ざらず、Windowsと端末の上限を下回る。
    ##################################################################################################################################################
    def test_registration_command_and_lines_are_bounded(self):
        typed = ssh_keys.paste_line('ssh-ed25519 synthetic', {'name': 'pve-06', 'user': 'pve-06'})
        lines = typed.splitlines()
        self.assertLess(len(lines[0].encode('utf-16-le')) // 2 + 1, 32767)
        self.assertLess(max(len(line.encode()) for line in lines), 4096)
        script = base64.b64decode(''.join(lines[1:-1])).decode()
        self.assertIn('host_baseline.py', script)
        self.assertIn('trap ', script)
        self.assertIn('NOPASSWD: /usr/bin/python3 -I /run/linux-setup-registration-data/register', script)
        self.assertNotIn('NOPASSWD: /bin/bash', script)
        self.assertLess(script.index("'verify','-f'"), script.index("Path('nonce').unlink()"))
        self.assertLess(script.index("'replace'],input="), script.index("['chpasswd']"))
        self.assertIn('--on-active=120s', script)
        self.assertIn('ln -s /run/linux-setup-key-registration', script)

    ##################################################################################################################################################
    # test_large_payload_and_corruptionメソッド
    # 長い一行も分割され、切断や改変では本文を実行しない。
    ##################################################################################################################################################
    def test_large_payload_and_corruption(self):
        with tempfile.TemporaryDirectory() as temporary:
            marker = Path(temporary) / 'executed'
            command = '# ' + 'a' * 100000 + '\n' + 'printf done > ' + shlex.quote(marker.as_posix()) + '\n'
            typed = ssh_keys.stdin_script(command)
            self.assertLess(max(map(len, typed.splitlines())), 4096)
            for broken in (False, True):
                text = typed
                if broken:
                    marker.unlink()
                    lines = text.splitlines()
                    lines[1] = ('A' if lines[1][0] != 'A' else 'B') + lines[1][1:]
                    text = '\n'.join(lines) + '\n'
                result = subprocess.run([BASH, '-s'], input=text.encode(), capture_output=True)
                self.assertEqual(result.returncode == 0, not broken)
                self.assertEqual(marker.exists(), not broken)

    ##################################################################################################################################################
    # test_canonical_pty_long_payloadメソッド
    # canonical modeの疑似端末でも長い入力を切らずに届ける。
    ##################################################################################################################################################
    @unittest.skipUnless(os.name == 'posix', 'POSIX疑似端末が必要。Windowsでは未実行')
    def test_canonical_pty_long_payload(self):
        import pty
        import termios
        master, slave = pty.openpty()
        mode = termios.tcgetattr(slave)
        mode[3] |= termios.ICANON
        mode[3] &= ~termios.ECHO
        termios.tcsetattr(slave, termios.TCSANOW, mode)
        with tempfile.TemporaryDirectory() as temporary:
            marker = Path(temporary) / 'done'
            script = '# ' + 'x' * 100000 + '\nprintf done > ' + shlex.quote(str(marker)) + '\n'
            process = subprocess.Popen(['bash', '--noprofile', '--norc'], stdin=slave, stdout=slave, stderr=slave)
            os.close(slave)
            try:
                for line in (ssh_keys.stdin_script(script) + 'exit\n').splitlines(keepends=True):
                    os.write(master, line.encode())
                output = b''
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline and b'RESULT-42' not in output:
                    if select.select([master], [], [], 1)[0]:
                        output += os.read(master, 4096)
                self.assertIn(b'RESULT-42', output)
                self.assertEqual(marker.read_text(), 'done')
            finally:
                process.terminate()
                process.wait(timeout=5)
                os.close(master)

    ##################################################################################################################################################
    # test_prepare_failure_always_cleans_permissionメソッド
    # 署名後の登録処理だけを呼び、管理操作の前に一時許可を解除する。
    ##################################################################################################################################################
    def test_prepare_failure_always_cleans_permission(self):
        host = {'name': 'pve-06', 'user': 'pve-06', 'password': 'synthetic'}
        for failure in (0, 1, 2):
            connection = Mock()
            ok = subprocess.CompletedProcess([], 0, '', '')
            bad = subprocess.CompletedProcess([], 1, '', '')
            connection.with_key.side_effect = [ok, subprocess.CompletedProcess([], 0, 'a' * 32, ''), bad if failure == 1 else ok, ok]
            connection.with_sudo.side_effect = [bad if failure == 2 else ok, ok]
            with patch.object(subprocess, 'run', return_value=Mock(stdout=b'signed')):
                with self.assertRaises(ssh_keys.SetupError) if failure else contextlib.nullcontext():
                    self.assertTrue(ssh_keys.enter(connection, host, 'ssh-ed25519 synthetic'))
            request = connection.with_key.call_args_list[2]
            self.assertEqual(request.kwargs['command'], 'sudo -n /usr/bin/python3 -I /run/linux-setup-registration-data/register')
            self.assertNotIn(host['password'], request.kwargs['command'])
            helper = ssh_keys.REGISTER_ONCE
            self.assertLess(helper.index("Path('/etc/sudoers.d/linux-setup-key-registration').unlink()"), helper.index("['usermod'"))

    ##################################################################################################################################################
    # test_registration_failure_removes_permissionメソッド
    # 登録中のvisudo失敗で、一時許可と実体を実際に削除する。
    ##################################################################################################################################################
    def test_registration_failure_removes_permission(self):
        typed = ssh_keys.paste_line('ssh-ed25519 synthetic', {'name': 'pve-06', 'user': 'pve-06'})
        script = base64.b64decode(''.join(typed.splitlines()[1:-1])).decode()
        script = 'set -eu\nnonce=fixture\n' + script[script.index('rule='):].replace('$(cat nonce)', '$nonce')
        with tempfile.TemporaryDirectory() as temporary:
            rule = Path(temporary) / 'permission'
            runtime = Path(temporary) / 'runtime'
            script = script.replace('/etc/sudoers.d/linux-setup-key-registration', rule.as_posix()).replace('/run/linux-setup-key-registration', runtime.as_posix())
            script = 'systemd-run() { return 0; }; visudo() { return 1; };\n' + script
            result = subprocess.run([BASH, '-s'], input=script.encode(), capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(rule.exists() or rule.is_symlink())
            self.assertFalse(runtime.exists())

    ##################################################################################################################################################
    # test_health_rejects_residual_permissionメソッド
    # healthが一時許可の残存検査を実行し、異常を伝える。
    ##################################################################################################################################################
    def test_health_rejects_residual_permission(self):
        settings = {'network': {'service_ips': {'argocd': 'fixture'}}}
        apps = [{'metadata': {'name': name}, 'status': {'sync': {'status': 'Synced'}, 'health': {'status': 'Healthy'}}} for name in ('homepage', 'navidrome', 'minecraft', 'monitoring', 'mariadb-phpmyadmin', 'cloudflare')]
        remote = Mock(hosts={'pve-06': {}})
        remote.run.side_effect = [Mock(stdout=b'{"active":false,"fingerprint":"fixture"}'), ssh_keys.SetupError('residual')]
        with patch('maintenance.recovery_delivery.issues', return_value=[]), patch('network.cloudflare_access.monitor'), patch.object(health_operations, 'verify_cluster'), patch.object(health_operations, 'command', return_value=Mock(stdout=b'[{"status":"deployed"}]')), patch.object(health_operations, 'resource', side_effect=[{'status': {'loadBalancer': {'ingress': [{'ip': 'fixture'}]}}}, {'items': apps}]), patch.object(health_operations, 'Remote', return_value=remote):
            with self.assertRaisesRegex(ssh_keys.SetupError, 'residual'):
                health_operations.check(settings, Path('.'))
        self.assertIn('test ! -e /etc/sudoers.d/linux-setup-key-registration', remote.run.call_args.args[1])

    ##################################################################################################################################################
    # test_game_and_tunnel_failures_are_independentメソッド
    # 例外の種類によらず両方を試し、失敗の場所を別々に伝える。
    ##################################################################################################################################################
    def test_game_and_tunnel_failures_are_independent(self):
        for game_error in (None, RuntimeError('private-detail')):
            for tunnel_error in (None, OSError('private-detail')):
                with patch.object(publication, 'kubectl'), patch.object(publication, 'game_access', side_effect=game_error), patch.object(publication, 'close_tunnel', side_effect=tunnel_error) as tunnel:
                    if game_error or tunnel_error:
                        with self.assertRaises(ssh_keys.SetupError) as caught:
                            publication.close({}, Path('.'))
                        text = str(caught.exception)
                        self.assertEqual('ゲーム' in text, game_error is not None)
                        self.assertEqual('Tunnel' in text, tunnel_error is not None)
                        self.assertNotIn('private-detail', text)
                    else:
                        publication.close({}, Path('.'))
                    tunnel.assert_called_once()

    ##################################################################################################################################################
    # test_actual_sudo_denial_removes_permissionメソッド
    # 構文が正しくても本人のsudoを拒否されたら許可を回収する。
    ##################################################################################################################################################
    def test_actual_sudo_denial_removes_permission(self):
        typed = ssh_keys.paste_line('ssh-ed25519 synthetic', {'name': 'pve-06', 'user': 'pve-06'})
        script = base64.b64decode(''.join(typed.splitlines()[1:-1])).decode()
        script = 'set -eu\nnonce=fixture\n' + script[script.index('rule='):].replace('$(cat nonce)', '$nonce')
        for cleanup_failure in (False, True):
            with tempfile.TemporaryDirectory() as temporary:
                rule, runtime = Path(temporary) / 'permission', Path(temporary) / 'runtime'
                text = script.replace('/etc/sudoers.d/linux-setup-key-registration', rule.as_posix()).replace('/run/linux-setup-key-registration', runtime.as_posix())
                mocks = 'systemd-run() { return 0; }; visudo() { return 0; }; runuser() { return 1; };\n'
                if cleanup_failure:
                    mocks += 'rm() { if test \"$#\" -gt 2; then return 2; fi; command rm \"$@\"; };\n'
                result = subprocess.run([BASH, '-s'], input=(mocks + text).encode(), capture_output=True)
                self.assertEqual(result.returncode, 1)
                self.assertIn(b'REGISTRATION_SUDO_FAILED', result.stderr)
                self.assertEqual(b'REGISTRATION_CLEANUP_FAILED' in result.stderr, cleanup_failure)
                if not cleanup_failure:
                    self.assertFalse(rule.exists() or rule.is_symlink())
                    self.assertFalse(runtime.exists())
                elif rule.is_symlink():
                    rule.unlink()

    ##################################################################################################################################################
    # test_prepare_and_cleanup_failures_are_both_reportedメソッド
    # 識別子の不一致では管理操作を行わず、再試行の入口を残す。
    ##################################################################################################################################################
    def test_prepare_and_cleanup_failures_are_both_reported(self):
        connection = Mock()
        connection.with_key.return_value = subprocess.CompletedProcess([], 0, '', '')
        connection.with_sudo.return_value = subprocess.CompletedProcess([], 7, '', '')
        with self.assertRaises(ssh_keys.SetupError) as caught:
            ssh_keys.enter(connection, {'name': 'pve-06', 'user': 'pve-06', 'password': 'synthetic'}, 'ssh-ed25519 synthetic')
        self.assertIn('識別子', str(caught.exception))
        connection.with_sudo.assert_not_called()
        connection.with_key.return_value.returncode = 1
        self.assertFalse(ssh_keys.enter(connection, {'name': 'pve-06'}, 'ssh-ed25519 synthetic'))
        self.assertIn('REGISTRATION_CLEANUP_FAILED', ssh_keys.REGISTER_ONCE)
        bad = subprocess.CompletedProcess([], 7, '', '')
        connection.with_key.side_effect = [subprocess.CompletedProcess([], 0, 'a' * 32, ''), bad, bad]
        with patch.object(subprocess, 'run', return_value=Mock(stdout=b'signed')), self.assertRaises(ssh_keys.SetupError) as caught:
            ssh_keys.finish_registration(connection, {'password': 'synthetic'}, '')
        self.assertIn('終了コード 7', str(caught.exception))
        self.assertIn('解除も未確認', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
