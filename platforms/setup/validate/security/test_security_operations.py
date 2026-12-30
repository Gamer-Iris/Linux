######################################################################################################################################################
# ファイル   : test_security_operations.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""隔離・ログイン通知・版の収集を、接続しない模擬応答で検査する。"""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from security import incident_isolation as incident
from security import security_inventory as inventory
from security import ssh_login
from security.ssh_keys import SetupError


######################################################################################################################################################
# SecurityOperationTestsクラス
# 別VMへの操作、通知の取りこぼし、未確認の合格扱いを拒否する。
######################################################################################################################################################
class SecurityOperationTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_login_summaryメソッド
    # 台別の失敗をまとめて知らせ、保存に失敗した分を後続機の記録に混ぜない。
    ##################################################################################################################################################
    def test_login_summary(self):
        remote = Mock(hosts={name: dict(user='user', ip='192.0.2.1') for name in ('pve-02', 'pve-03', 'ubuntu-101')})
        row = Mock(stdout=b'{"count":0,"cursor":"new","initialized":true,"checked_at":2}')
        remote.run.side_effect = [OSError('private'), row, row]
        key = Mock(stdout=('256 SHA256:' + 'A' * 43 + ' fixture').encode())
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state = Path(temp) / '.local/state/linux-setup'
            state.mkdir(parents=True)
            stack.enter_context(patch.dict(sys.modules, fcntl=Mock(LOCK_EX=2, LOCK_NB=4)))
            stack.enter_context(patch.object(Path, 'home', return_value=Path(temp)))
            stack.enter_context(patch.object(ssh_login, 'load_settings', return_value={}))
            for name in ('security.ssh_login.require_controller', 'maintenance.recovery_guest.gate', 'maintenance.schedules.observe'):
                stack.enter_context(patch(name))
            stack.enter_context(patch.object(ssh_login, 'Remote', return_value=remote))
            stack.enter_context(patch.object(ssh_login, 'command', return_value=key))
            save = stack.enter_context(patch.object(ssh_login, 'private_write', side_effect=[OSError(), None]))
            notice = stack.enter_context(patch.object(ssh_login, 'notify'))
            with patch('builtins.print', side_effect=BrokenPipeError()), self.assertRaises(ssh_login.LoginFailures):
                ssh_login.main()
            self.assertEqual(list(json.loads(save.call_args.args[1])), ['ubuntu-101'])
            notice.assert_called_once_with({}, 'ssh-login', 'FAILED', 'pve-02 照会、pve-03 保存')

    ##################################################################################################################################################
    # test_login_continuesメソッド
    # 照会や通知に失敗した台の位置を保持し、後続の照合を続ける。
    ##################################################################################################################################################
    def test_login_continues(self):
        names = ('pve-02', 'pve-03', 'ubuntu-101')
        remote = Mock(hosts={name: dict(user='user', ip='192.0.2.1') for name in names})
        row = Mock(stdout=b'{"count":1,"cursor":"new","initialized":true,"checked_at":2}')
        remote.run.side_effect = [OSError('private'), row, row]
        key = Mock(stdout=('256 SHA256:' + 'A' * 43 + ' fixture').encode())
        with tempfile.TemporaryDirectory() as temp, patch.object(ssh_login, 'Remote', return_value=remote), patch.object(ssh_login, 'command', return_value=key), patch.object(ssh_login, 'notify', side_effect=[OSError('private'), None, None]) as notice:
            path = Path(temp) / 'ssh-login-cursors.json'
            path.write_text(json.dumps({name: dict(cursor='old') for name in names}))
            with self.assertRaises(SetupError) as error:
                ssh_login.check({}, Path(temp))
            self.assertEqual([json.loads(path.read_text())[name]['cursor'] for name in names], ['old', 'old', 'new'])
            self.assertIn('pve-02 照会', str(error.exception))
            self.assertIn('pve-03 通知', str(error.exception))
            self.assertNotIn('private', str(error.exception))
            self.assertIn('ubuntu-101', notice.call_args_list[1].args[-1])
            remote.run.side_effect = [row, row, Mock(stdout=b'{"count":0,"cursor":"new","initialized":true,"checked_at":3}')]
            notice.side_effect = None
            ssh_login.check({}, Path(temp))
            self.assertTrue(all(item['cursor'] == 'new' for item in json.loads(path.read_text()).values()))

    ##################################################################################################################################################
    # test_browser_cleanup_on_success_and_failureメソッド
    # ブラウザーの成功・途中失敗の両方で一時Podを削除し、秘密を引数へ含めない。
    ##################################################################################################################################################
    def test_browser_cleanup_on_success_and_failure(self):
        import json
        from types import SimpleNamespace
        from core import browser_runtime
        for fail in (False, True):
            calls = []

            ##########################################################################################################################################
            # kubectl 関数
            # 本文の実行だけを失敗させ、後片付けの呼出しを記録する。
            ##########################################################################################################################################
            def kubectl(*args, **kwargs):
                calls.append((args, kwargs))
                if 'exec' in args and b'"source"' in kwargs.get('data', b'') and fail:
                    raise SetupError('fixture')
                if 'get' in args:
                    return SimpleNamespace(stdout=b'')
                return SimpleNamespace(stdout=json.dumps({'status': 'ok'}).encode())
            with patch.object(browser_runtime, 'kubectl', side_effect=kubectl):
                if fail:
                    with self.assertRaises(SetupError):
                        browser_runtime.run_browser('pass', {'password': 'synthetic-only'})
                else:
                    browser_runtime.run_browser('pass', {'password': 'synthetic-only'})
            self.assertIn('delete', calls[-2][0])
            self.assertIn('get', calls[-1][0])
            self.assertTrue(all('synthetic-only' not in str(args) for args, _ in calls))
            pod = json.loads(calls[0][1]['data'])
            self.assertFalse(pod['spec']['automountServiceAccountToken'])
            self.assertEqual(900, pod['spec']['activeDeadlineSeconds'])

    ##################################################################################################################################################
    # test_incident_ownership_and_isolation_orderメソッド
    # 全台の所属を先に検査し、workerから切断して秘密のない控えを残す。
    ##################################################################################################################################################
    def test_incident_ownership_and_isolation_order(self):
        owner = '0' * 36
        config = {vm: {'name': 'ubuntu-' + str(vm), 'description': 'linux-setup-' + owner, 'net0': 'virtio=AA:BB:CC:DD:EE:FF,bridge=vmbr0', 'digest': 'fixture', 'cipassword': 'not-evidence'} for vm, _ in incident.TARGETS}
        calls = []

        ##############################################################################################################################################
        # api 関数
        # ローカルAPIの所有記録とNICの変更だけを模擬する。
        ##############################################################################################################################################
        def api(action, path, *args):
            if path == '/cluster/resources':
                return [{'vmid': vm, 'node': node, 'type': 'qemu'} for vm, node in incident.TARGETS]
            vm = int(path.split('/')[-2])
            if action == 'set':
                calls.append(vm)
                config[vm]['net0'] = args[1]
            else:
                self.assertEqual(args, ('--current', '1'))
            return config[vm]

        with tempfile.TemporaryDirectory() as temp, patch.object(incident, 'STATE', Path(temp)), patch.object(incident, 'SHARED', Path(temp)), patch.object(incident, 'INVENTORY', Path(temp) / 'plan'), patch.object(incident, 'guest'), patch.object(incident.os, 'sync', create=True), patch.object(incident, 'revoke', return_value=True) as revoke, patch.object(incident, 'api', side_effect=api), patch.object(incident.sys.stdin, 'isatty', return_value=True), patch('builtins.input', return_value='ISOLATE'), patch.object(incident.subprocess, 'run', return_value=Mock(returncode=0, stdout=b'private log')):
            from security import controller_recovery as control
            self.enterContext(patch.multiple(control, BASE=Path(temp), LOCAL='pve-01'))
            self.enterContext(patch.object(control, 'location', return_value='pve-01'))
            self.enterContext(patch.object(incident, 'network_lock'))
            (Path(temp) / 'cluster-owner').write_text(owner)
            incident.INVENTORY.write_text(incident.json.dumps({'vms': config}))
            incident.isolate(owner)
            revoke.assert_called_once()
            self.assertEqual(calls, [201, 301, 101])
            saved = next(Path(temp).glob('*/before.json')).read_text()
            self.assertNotIn('not-evidence', saved)
            self.assertNotIn('cipassword', saved)
            config[301]['description'] = 'foreign'
            calls.clear()
            with self.assertRaises(ValueError):
                incident.isolate(owner)
            self.assertEqual(calls, [])
            config[301]['description'] = 'linux-setup-' + owner
            config[101]['net1'] = 'foreign'
            with self.assertRaises(ValueError):
                incident.isolate(owner)

    ##################################################################################################################################################
    # test_incident_partial_failure_stays_isolated_and_can_retryメソッド
    # 途中のAPI失敗で再接続せず、再実行は全台を再照合する。
    ##################################################################################################################################################
    def test_incident_partial_failure_stays_isolated_and_can_retry(self):
        before = [{'vmid': vm, 'node': node, 'net0': 'virtio=fixture', 'digest': 'fixture'} for vm, node in incident.TARGETS]
        with tempfile.TemporaryDirectory() as temp, patch.object(incident, 'STATE', Path(temp)), patch.object(incident, 'SHARED', Path(temp)), patch.object(incident, 'guest'), patch.object(incident, 'revoke', return_value=False) as revoke, patch.object(incident, 'inspect', return_value=before) as inspect, patch.object(incident.sys.stdin, 'isatty', return_value=True), patch('builtins.input', return_value='ISOLATE'), patch.object(incident.subprocess, 'run', return_value=Mock(returncode=0, stdout=b'private log')), patch.object(incident, 'api', side_effect=[None, ValueError('failure'), None]) as api:
            with patch.object(incident, 'network_step', side_effect=TimeoutError), self.assertRaisesRegex(ValueError, '未確認'):
                incident.isolate('fixture')
            revoke.assert_called_once()
            self.assertEqual(api.call_count, 3)
            self.assertIn('/101/', api.call_args.args[1])
            self.assertEqual(inspect.call_count, 2)
            self.assertTrue(list(Path(temp).glob('*/before.json')))
            self.assertFalse(list(Path(temp).glob('*/isolated.json')))

    ##################################################################################################################################################
    # test_ssh_counts_new_logins_except_exact_automation_keyメソッド
    # 同じ利用者でも別の送信元や鍵は通知し、本文を出力しない。
    ##################################################################################################################################################
    def test_ssh_counts_new_logins_except_exact_automation_key(self):
        config = {'initialized': True, 'since': 1, 'user': 'fixture', 'source': '192.0.2.1', 'fingerprint': 'SHA256:' + 'A' * 43}
        trusted = 'Accepted publickey for fixture from 192.0.2.1 port 12345 ssh2: ED25519 ' + config['fingerprint']
        entries = [trusted] * 16 + [trusted.replace('192.0.2.1', '192.0.2.2'), trusted.replace('A' * 43, 'B' * 43), 'Accepted password for another from 192.0.2.1 port 12345 ssh2']
        body = '\n'.join(json.dumps({'MESSAGE': value, '__CURSOR': str(index)}) for index, value in enumerate(entries))
        code = ssh_login.QUERY.split("python3 - <<'PY'\n", 1)[1].rsplit('\nPY', 1)[0]
        output = io.StringIO()
        with patch.dict('os.environ', {'CHECK': json.dumps(config)}), patch('subprocess.run', return_value=Mock(returncode=0, stdout=body)), contextlib.redirect_stdout(output):
            exec(compile(code, 'ssh-query-fixture', 'exec'), {})
        self.assertEqual(json.loads(output.getvalue())['count'], 3)
        self.assertNotIn('192.0.2.', output.getvalue())

    ##################################################################################################################################################
    # test_failed_login_notification_keeps_cursorメソッド
    # 通知に失敗した場合はcursorを進めず、次回に同じ件を再通知する。
    ##################################################################################################################################################
    def test_failed_login_notification_keeps_cursor(self):
        remote = Mock(hosts={'ubuntu-101': {'user': 'fixture', 'ip': '192.0.2.1'}})
        remote.run.return_value.stdout = b'{"count":1,"cursor":"new","initialized":true,"checked_at":2}'
        with tempfile.TemporaryDirectory() as temp, patch.object(ssh_login, 'Remote', return_value=remote), patch.object(ssh_login, 'command', return_value=Mock(stdout=('256 SHA256:' + 'A' * 43 + ' fixture').encode())), patch.object(ssh_login, 'notify', side_effect=RuntimeError('offline')):
            state = Path(temp)
            path = state / 'ssh-login-cursors.json'
            path.write_text('{"ubuntu-101":{"cursor":"old","checked_at":1,"initialized":true}}')
            with self.assertRaisesRegex(ssh_login.LoginFailures, 'ubuntu-101 通知'):
                ssh_login.check({}, state)
            self.assertEqual(json.loads(path.read_text())['ubuntu-101']['cursor'], 'old')

    ##################################################################################################################################################
    # test_inventory_distinguishes_missing_componentsメソッド
    # 稼働imageを記録し、shellのないimageと不明な版を未確認のまま残す。
    ##################################################################################################################################################
    def test_inventory_distinguishes_missing_components(self):
        pod = {'metadata': {'namespace': 'fixture', 'name': 'fixture'}, 'spec': {'containers': [{'name': 'app', 'image': 'fixture@sha256:' + '0' * 64}]}, 'status': {'containerStatuses': [{'name': 'app', 'imageID': 'sha256:' + '0' * 64}]}}

        ##############################################################################################################################################
        # kubectl 関数
        # 一覧だけを返し、実行版の取得失敗を模擬する。
        ##############################################################################################################################################
        def kubectl(*args, **kwargs):
            if args[:2] == ('get', 'pods'):
                return Mock(stdout=json.dumps({'items': [pod]}).encode())
            raise RuntimeError('unavailable')

        with tempfile.TemporaryDirectory() as temp, patch.object(inventory, 'kubectl', side_effect=kubectl), patch.object(inventory, 'command', return_value=Mock(stdout=b'[]')), patch.object(inventory, 'Remote', return_value=Mock(hosts={})), patch.object(inventory, 'plugins', side_effect=RuntimeError('unknown')):
            result = inventory.collect({}, Path(temp))
            self.assertEqual(result['images'][0]['components'], 'unconfirmed')
            self.assertIn('minecraft-plugins', result['unconfirmed'])
            self.assertNotIn('homepage', result['unconfirmed'])
            self.assertEqual(result['versions'], {})


if __name__ == '__main__':
    unittest.main()
