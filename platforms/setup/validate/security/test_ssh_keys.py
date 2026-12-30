######################################################################################################################################################
# ファイル   : test_ssh_keys.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Old keys may be discarded only after the new keys work, and secrets must never be shown."""
import contextlib
import io
from pathlib import Path
import shutil
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from security import ssh_keys  # noqa: E402

BASH = shutil.which('bash') or 'C:/Program Files/Git/bin/bash.exe'
PASSWORD = "p'a $s\"word"


######################################################################################################################################################
# settings 関数
# 保護hostと記号を含む架空の認証値を設定し、node項目を故障注入できるようにする。
######################################################################################################################################################
def settings(**node):
    return {
        'username': 'x', 'password': PASSWORD, 'safety': {'protected_hosts': [{'name': 'keep-501', 'ip': '192.0.2.9'}]},
        'nodes': {'proxmox': [{'ip': '192.0.2.1', 'username': 'pve-01', **node}]}
    }


######################################################################################################################################################
# FakeConnectionクラス
# SSHの代わりに一時ホームフォルダで実スクリプトを実行する。
######################################################################################################################################################
class FakeConnection(ssh_keys.Connection):
    ##################################################################################################################################################
    # __init__メソッド
    # 試験のホーム・呼び出し記録・新鍵の拒否条件を保持する。
    ##################################################################################################################################################
    def __init__(self, state, home):
        super().__init__(state)
        self.home, self.calls, self.refuse_new_key = home, [], False

    ##################################################################################################################################################
    # _localメソッド
    # 固定した一時HOMEと模擬host名でshellを実行し、出力を回収する。
    ##################################################################################################################################################
    def _local(self, script):
        script = script.replace('/var/lib/linux-setup-baseline/before.json', (self.home / 'baseline.json').as_posix())
        script = script.replace('python3 /var/lib/linux-setup-baseline/runtime.py checkpoint', 'true')
        env = {'HOME': self.home.as_posix(), 'TMPDIR': self.home.as_posix(), 'PATH': '/usr/bin:/bin', 'SYSTEMROOT': 'C:/Windows'}
        return subprocess.run([BASH, '-s'], input='export PATH=/usr/bin:/bin:$PATH\nhostname() { echo pve-01; }\n' + script, capture_output=True, text=True, encoding='utf-8', env=env, timeout=30)

    ##################################################################################################################################################
    # authorizedメソッド
    # 一時ホームの接続許可鍵を読み込む。
    ##################################################################################################################################################
    def authorized(self):
        return (self.home / '.ssh/authorized_keys').read_text(encoding='utf-8')

    ##################################################################################################################################################
    # with_keyメソッド
    # 許可された公開鍵だけを受け入れ、root接続と指定した新鍵失敗を再現する。
    ##################################################################################################################################################
    def with_key(self, host, script, key=None, user=None, command='bash -s'):
        used = Path(key or self.setup_key)
        self.calls.append((used.name, script))
        public = Path(f'{used}.pub').read_text(encoding='utf-8').split()[1]
        if user == 'root' or public not in self.authorized() or (key and self.refuse_new_key):
            return subprocess.CompletedProcess([], 255, '', 'Permission denied (publickey).')
        return self._local(script)

    ##################################################################################################################################################
    # with_sudoメソッド
    # rootのSSH領域も一時ホームへ置き換えてscriptを実行する。
    ##################################################################################################################################################
    def with_sudo(self, host, script):
        return self._local(script.replace("ROOT_SSH=/root/.ssh", "ROOT_SSH=" + (self.home / 'root').as_posix()))


######################################################################################################################################################
# SshKeyTestsクラス
# 新鍵の確認前に旧鍵を捨てず、引継ぎを安全に再開できることを確認する。
######################################################################################################################################################
class SshKeyTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 旧鍵・隠しファイル・Proxmox用公開鍵を含む試験用SSH領域を用意する。
    ##################################################################################################################################################
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='.validation-ssh-', dir=Path(__file__).resolve().parents[4])
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.home = root / 'home'
        (self.home / '.ssh/old').mkdir(parents=True)
        (self.home / 'root').mkdir()
        for name in ('id_ed25519', 'id_ed25519.pub', 'known_hosts', 'config', 'old/key', '.hidden'):
            (self.home / '.ssh' / name).write_text('old', encoding='utf-8')
        (self.home / 'root/id_rsa.pub').write_text('ssh-rsa PROXMOXOWN root@pve-01\n', encoding='utf-8')
        (self.home / 'root/authorized_keys').write_text('ssh-rsa PROXMOXOWN root@pve-01\nssh-ed25519 OLDROOT old\n', encoding='utf-8')
        (self.home / 'baseline.json').write_text('{}', encoding='utf-8')
        self.connection = FakeConnection(root / 'state', self.home)
        self.public = self.connection.ensure_setup_key()
        (self.home / '.ssh/authorized_keys').write_text('ssh-ed25519 OLDLOGIN old\n' + self.public, encoding='utf-8')
        self.hosts = ssh_keys.load_hosts(settings(), ['proxmox'])

    ##################################################################################################################################################
    # run_keysメソッド
    # 対話承認を模擬して鍵更新を実行し、終了結果と画面出力を返す。
    ##################################################################################################################################################
    def run_keys(self):
        with contextlib.redirect_stdout(io.StringIO()) as output, mock.patch.object(sys.stdin, 'isatty', return_value=True), mock.patch('builtins.input', return_value='replace'):
            code = ssh_keys.run(self.connection, self.hosts)
        return code, output.getvalue()

    ##################################################################################################################################################
    # test_new_keys_replace_everything_oldメソッド
    # 新鍵で接続後に旧SSH内容を除き、Proxmox固有の鍵と必要な接続鍵だけを残す。
    ##################################################################################################################################################
    def test_new_keys_replace_everything_old(self):
        code, output = self.run_keys()
        folder = self.connection.state / 'login-keys/pve-01'
        login = (folder / 'id_ed25519.pub').read_text(encoding='utf-8').strip()
        self.assertEqual(0, code)
        self.assertEqual([self.public, login], self.connection.authorized().splitlines())
        self.assertEqual(['authorized_keys'], [item.name for item in (self.home / '.ssh').iterdir()])
        self.assertEqual('ssh-rsa PROXMOXOWN root@pve-01\n', (self.home / 'root/authorized_keys').read_text(encoding='utf-8'))
        result = self.connection._local('ssh-keygen -y -f ' + shlex.quote((folder / 'id_ed25519').as_posix()))
        self.assertEqual(0, result.returncode, result.stderr)
        derived = result.stdout
        self.assertEqual(login.split()[1], derived.split()[1])
        self.assertNotIn('PRIVATE', output)
        self.assertNotIn(PASSWORD, output)

    ##################################################################################################################################################
    # test_second_run_keeps_the_new_keysメソッド
    # 再実行でも新しい接続許可鍵を作り直さず保つことを確かめる。
    ##################################################################################################################################################
    def test_second_run_keeps_the_new_keys(self):
        self.run_keys()
        before = self.connection.authorized()
        self.assertEqual(0, self.run_keys()[0])
        self.assertEqual(before, self.connection.authorized())

    ##################################################################################################################################################
    # test_old_keys_stay_when_the_new_key_does_not_workメソッド
    # 新鍵で接続できなければ旧ログイン鍵と旧root許可を残すことを確かめる。
    ##################################################################################################################################################
    def test_old_keys_stay_when_the_new_key_does_not_work(self):
        self.connection.refuse_new_key = True
        with self.assertRaises(ssh_keys.SetupError):
            self.run_keys()
        self.assertIn('OLDLOGIN', self.connection.authorized())
        self.assertTrue((self.home / '.ssh/id_ed25519').exists())
        self.assertIn('OLDROOT', (self.home / 'root/authorized_keys').read_text(encoding='utf-8'))

    ##################################################################################################################################################
    # test_key_only_server_asks_for_one_public_lineメソッド
    # 鍵のみの初回接続では公開鍵一行を案内し、貼付け後に更新を続けられる。
    ##################################################################################################################################################
    def test_key_only_server_asks_for_one_public_line(self):
        self.hosts[0]['root_password'] = ''
        (self.home / '.ssh/authorized_keys').write_text('ssh-ed25519 OLDLOGIN old\n', encoding='utf-8')
        code, output = self.run_keys()
        self.assertEqual(3, code)
        self.assertIn(self.public, output)
        self.assertIn('OLDLOGIN', self.connection.authorized())
        # 案内する1行そのものを実行し、登録できることを確かめる
        self.connection._local(ssh_keys.paste_line(self.public))
        self.assertEqual(0, self.run_keys()[0])

    ##################################################################################################################################################
    # test_hand_over_leaves_only_the_control_plane_and_login_keysメソッド
    # controllerの新鍵で引き継ぎ、初回作業鍵を除いてknown_hostsの固定を保つ。
    ##################################################################################################################################################
    def test_hand_over_leaves_only_the_control_plane_and_login_keys(self):
        self.run_keys()
        self.connection.known_hosts.write_text('192.0.2.1 ssh-ed25519 HOSTKEY\n', encoding='utf-8')
        # 偽のsshで、接続先と固定した接続先の指定だけを記録する。
        fake = "ssh() { printf '%s\\n' \"$*\" >> \"$HOME/ssh.calls\"; }\n"
        local = self.connection._local
        self.connection._local = lambda script: local(fake + script)
        with contextlib.redirect_stdout(io.StringIO()):
            ssh_keys.hand_over(self.connection, self.hosts[0], self.hosts)
        keys = self.connection.authorized()
        new_key = (self.home / '.ssh/id_ed25519.pub').read_text(encoding='utf-8').strip()
        self.assertEqual(2, len(keys.splitlines()))
        self.assertIn(new_key, keys)
        self.assertNotIn(self.public, keys)
        self.assertFalse(self.connection.setup_key.exists())
        self.assertIn('HOSTKEY', (self.home / '.ssh/known_hosts').read_text(encoding='utf-8'))
        calls = (self.home / 'ssh.calls').read_text(encoding='utf-8')
        self.assertIn('StrictHostKeyChecking=yes', calls)
        self.assertIn('pve-01@192.0.2.1 true', calls)
        with self.assertRaises(ssh_keys.SetupError):
            self.run_keys()

    ##################################################################################################################################################
    # test_failed_hand_over_keeps_the_first_keyメソッド
    # 引継ぎ接続が失敗したら初回作業鍵の許可と秘密鍵を残す。
    ##################################################################################################################################################
    def test_failed_hand_over_keeps_the_first_key(self):
        self.run_keys()
        self.connection.known_hosts.write_text('x\n', encoding='utf-8')
        local = self.connection._local
        self.connection._local = lambda script: local('ssh() { return 255; }\n' + script)
        with self.assertRaises(ssh_keys.SetupError):
            ssh_keys.hand_over(self.connection, self.hosts[0], self.hosts)
        self.assertIn(self.public, self.connection.authorized())
        self.assertTrue(self.connection.setup_key.exists())

    ##################################################################################################################################################
    # test_interrupted_hand_over_can_be_run_againメソッド
    # 移行済みhostを飛ばし、未移行のcontrollerだけで引継ぎを再開する。
    ##################################################################################################################################################
    def test_interrupted_hand_over_can_be_run_again(self):
        moved = self.connection.state / 'moved'
        moved.mkdir()
        for name in ('pve-01', 'ubuntu-201'):
            (moved / name).touch()
        data = settings()
        data['nodes'].update(control_plane=[{'ip': '192.0.2.2', 'username': 'ubuntu-101'}], workers=[{'ip': '192.0.2.3', 'username': 'ubuntu-201'}])
        path = self.connection.state / 'settings.yml'
        path.write_text(ssh_keys.yaml.safe_dump(data), encoding='utf-8')
        used = []
        with mock.patch.object(ssh_keys, 'Connection', lambda state: self.connection), \
            mock.patch.object(ssh_keys.Path, 'stat', lambda *a, **k: mock.Mock(st_mode=0o100600)), \
            mock.patch.object(ssh_keys, 'run', lambda connection, hosts: used.extend(host['name'] for host in hosts) or 0), \
            mock.patch.object(ssh_keys, 'hand_over', lambda *a: None), \
            mock.patch.object(ssh_keys.Path, 'exists', lambda item: item.name in ('pve-01', 'ubuntu-201')), \
            mock.patch.object(sys, 'argv', ['ssh_keys.py', str(path), 'vm']):
            self.assertEqual(0, ssh_keys.main())
        self.assertEqual(['ubuntu-101'], used)

    ##################################################################################################################################################
    # test_saved_private_keys_are_removedメソッド
    # PC保存の確認後にログイン秘密鍵だけを削除し、公開鍵を残す。
    ##################################################################################################################################################
    def test_saved_private_keys_are_removed(self):
        self.run_keys()
        (self.connection.state / 'handed-over').touch()
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(sys.stdin, 'isatty', return_value=True), mock.patch('builtins.input', return_value='saved'):
            ssh_keys.remove_saved(self.connection)
        self.assertEqual(['id_ed25519.pub'], [item.name for item in (self.connection.state / 'login-keys/pve-01').iterdir()])

    ##################################################################################################################################################
    # test_unconfirmed_deletion_never_removes_keysメソッド
    # 非対話の削除や引継ぎ未完了時の秘密鍵削除を拒否することを確かめる。
    ##################################################################################################################################################
    def test_unconfirmed_deletion_never_removes_keys(self):
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(sys.stdin, 'isatty', return_value=False):
            with self.assertRaises(ssh_keys.SetupError):
                ssh_keys.run(self.connection, self.hosts)
        self.assertIn('OLDLOGIN', self.connection.authorized())
        self.run_keys()
        with self.assertRaises(ssh_keys.SetupError):
            ssh_keys.remove_saved(self.connection)
        self.assertTrue((self.connection.state / 'login-keys/pve-01/id_ed25519').exists())

    ##################################################################################################################################################
    # test_handover_retry_after_authorization_removed_before_journalメソッド
    # 初回鍵の許可削除後に中断しても、新ログイン鍵で引継ぎを再開できる。
    ##################################################################################################################################################
    def test_handover_retry_after_authorization_removed_before_journal(self):
        self.run_keys()
        self.connection.known_hosts.write_text('192.0.2.1 ssh-ed25519 HOSTKEY\n', encoding='utf-8')
        # 接続用の新しい鍵だけで到達できる、引き継ぎ途中の状態を作る。
        original = self.connection.with_key

        ##############################################################################################################################################
        # fallback 関数
        # 初回作業鍵が許可から消えた場合、新ログイン鍵での接続へ切り替える。
        ##############################################################################################################################################
        def fallback(host, script, **kwargs):
            if not kwargs.get('key') and self.public not in self.connection.authorized():
                kwargs['key'] = self.connection.state / 'login-keys/pve-01/id_ed25519'
            return original(host, script, **kwargs)

        self.connection.with_key = fallback
        keyfile = self.home / '.ssh/authorized_keys'
        keyfile.write_text(keyfile.read_text().replace(self.public, ''), encoding='utf-8')
        local = self.connection._local
        self.connection._local = lambda script: local('ssh() { return 0; }\n' + script)
        with contextlib.redirect_stdout(io.StringIO()):
            ssh_keys.hand_over(self.connection, self.hosts[0], self.hosts)
            ssh_keys.hand_over(self.connection, self.hosts[0], self.hosts)
        self.assertTrue((self.connection.state / 'handed-over').exists())
        self.assertFalse(self.connection.setup_key.exists())

    ##################################################################################################################################################
    # test_protected_and_unfilled_hosts_are_refusedメソッド
    # 保護host・未記入・不正なhost名を対象として受け入れない。
    ##################################################################################################################################################
    def test_protected_and_unfilled_hosts_are_refused(self):
        for node in ({'ip': '192.0.2.9'}, {'name': 'keep-501'}, {'ip': 'ご自分の環境に合わせてください。'}, {'name': '../x'}):
            with self.subTest(node=node), self.assertRaises(ssh_keys.SetupError):
                ssh_keys.load_hosts(settings(**node), ['proxmox'])

    ##################################################################################################################################################
    # test_values_with_symbols_reach_the_script_unchangedメソッド
    # 引用符やshell記号を含む値を展開させず、そのままscriptへ渡す。
    ##################################################################################################################################################
    def test_values_with_symbols_reach_the_script_unchanged(self):
        result = self.connection._local(ssh_keys.with_values('printf %s "$VALUE"', VALUE=PASSWORD))
        self.assertEqual(PASSWORD, result.stdout)

    ##################################################################################################################################################
    # test_shell_certificateメソッド
    # 信頼するLANで取得した証明書と接続先を照合するまで認証を始めない。
    ##################################################################################################################################################
    def test_shell_certificate(self):
        import ssl
        host = {'name': 'pve-04', 'ip': '192.0.2.4', 'root_password': 'synthetic'}
        with mock.patch.object(ssl, 'get_server_certificate', return_value='not a certificate') as read, mock.patch.object(ssh_keys.http.client, 'HTTPSConnection', side_effect=AssertionError('invalid certificate accepted')):
            with self.assertRaises(ssl.SSLError):
                ssh_keys.register_by_web_shell(host, 'fixture')
            read.assert_called_once_with((host['ip'], 8006), timeout=20)
        with mock.patch.object(ssl, 'get_server_certificate', return_value='fixture'), mock.patch.object(ssl.SSLContext, 'load_verify_locations') as trust:
            context = ssh_keys.web_shell_context(host)
            trust.assert_called_once_with(cadata='fixture')
            self.assertEqual(ssl.CERT_REQUIRED, context.verify_mode)
            self.assertTrue(context.check_hostname)
            self.assertTrue(context.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN)

    ##################################################################################################################################################
    # test_web_shell_types_the_command_onceメソッド
    # web shellへ認証し、長いコマンドを一度だけ送信することを確かめる。
    ##################################################################################################################################################
    def test_web_shell_types_the_command_once(self):
        client, server = socket.socketpair()
        self.addCleanup(client.close)
        self.addCleanup(server.close)
        client.settimeout(5)
        server.settimeout(5)
        typed = []

        ##############################################################################################################################################
        # receive 関数
        # ローカルsocketからWebSocket frameを読み、maskを外して本文を返す。
        ##############################################################################################################################################
        def receive():
            size = ssh_keys.receive_exact(server, 2)[1] & 0x7f
            if size == 126:
                size = int.from_bytes(ssh_keys.receive_exact(server, 2), 'big')
            mask = ssh_keys.receive_exact(server, 4)
            return bytes(value ^ mask[i % 4] for i, value in enumerate(ssh_keys.receive_exact(server, size)))

        ##############################################################################################################################################
        # reply 関数
        # 模擬サーバーの短い応答をWebSocket frameとして送る。
        ##############################################################################################################################################
        def reply(data):
            server.sendall(bytes([0x82, len(data)]) + data)

        ##############################################################################################################################################
        # serve 関数
        # 認証応答・prompt・コマンドのechoと結果を返し、受け取った入力を記録する。
        ##############################################################################################################################################
        def serve():
            typed.append(receive())
            reply(b'OK')
            reply(b'root@pve-04:~# ')
            text = b''
            while not text.endswith(b'\n'):
                text += receive().split(b':', 2)[2]
            typed.append(text)
            reply(b'echo RESULT-$((6*7))\r\n')
            reply(b'RESULT-42\r\n')

        thread = threading.Thread(target=serve)
        thread.start()
        ssh_keys.terminal_run(client, 'root@pam:ticket\n', 'echo ' + 'x' * 150)
        thread.join()
        self.assertEqual(b'root@pam:ticket\n', typed[0])
        self.assertTrue(typed[1].startswith(b'echo ' + b'x' * 150 + b' && '))


######################################################################################################################################################
# TerminalMultilineTestsクラス
# 複数行の復旧本文と成否を、管理Shellで取り違えないことの検査。
######################################################################################################################################################
class TerminalMultilineTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_multiline_stdin_and_failure_statusメソッド
    # 秘密を引数に入れず標準入力へ送り、失敗を成功扱いしない。
    ##################################################################################################################################################
    def test_multiline_stdin_and_failure_status(self):
        import base64
        body = 'set -eu\nprintf synthetic-only\nfalse\necho unreachable\n'
        for success in (True, False):
            with mock.patch.object(ssh_keys, 'send_frame') as send, mock.patch.object(ssh_keys, 'receive_frame', side_effect=[b'# ', b'RESULT-42' if success else b'RESULT-48']):
                if success:
                    ssh_keys.terminal_run(None, 'fixture-login\n', body)
                else:
                    with self.assertRaises(ssh_keys.SetupError):
                        ssh_keys.terminal_run(None, 'fixture-login\n', body)
            typed = b''.join(item.args[1].split(b':', 2)[2] for item in send.call_args_list[1:]).decode()
            self.assertNotIn('synthetic-only', typed.splitlines()[0])
            self.assertEqual(base64.b64encode(body.encode()).decode(), ''.join(typed.splitlines()[1:-1]))
            self.assertIn('data=base64.b64decode(sys.stdin.read())', typed.splitlines()[0])
            self.assertIn('hashlib.sha256(data).hexdigest()', typed.splitlines()[0])


if __name__ == '__main__':
    unittest.main()
