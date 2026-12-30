######################################################################################################################################################
# ファイル   : test_control_watch.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

# [環境設定エリア]
######################################################################################################################################################
import contextlib
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import requests
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from maintenance import configuration_changes as changes
from maintenance import control_watch as watch
from maintenance import control_watch_setup as setup
from security.ssh_keys import SetupError
from validate.crosscutting.test_validate_settings import valid_settings

# [定数定義エリア]
URL = 'https://discord.com/api/webhooks/' + '123/fixture'
IP = '192.0.2.1'

# [処理内容エリア]


######################################################################################################################################################
# WatchTestsクラス
# 実機と通知先を変更せず、両機の独立した動作を確かめる。
######################################################################################################################################################
class WatchTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_incidentsメソッド
    # 片経路だけの異常と回復を時刻を進めて確認する。
    ##################################################################################################################################################
    def test_incidents(self):
        for standby in (False, True):
            for failed in watch.ROUTES:
                rows = {route: {} for route in watch.ROUTES}
                for step in range(7):
                    for route, row in rows.items():
                        reason = '無応答' if route == failed and step < 4 else ''
                        watch.observe(row, reason, step * 60, standby)
                        self.assertEqual(route == failed and step == 2 + standby, watch.enqueue(row, False))
                    self.assertEqual(2 if step >= 5 else int(step >= 2 + standby), len(rows[failed].get('queue', [])))
                alarm, recovery = rows[failed]['queue']
                self.assertEqual(0, alarm['since'])
                self.assertEqual(alarm['id'], recovery['id'])
                self.assertEqual(300, recovery['recovered'])
                self.assertIn('復帰', watch.message(failed, recovery))
        for count in (1, 2, 3):
            row = {}
            for step in range(count + 2):
                watch.observe(row, '無応答' if step < count else '', step * 60, True)
                self.assertFalse(watch.enqueue(row, False))
            self.assertNotIn('active', row)

    ##################################################################################################################################################
    # test_loopメソッド
    # 監視ループを中断し、再開後の経路別の通知順を確かめる。
    ##################################################################################################################################################
    def test_loop(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            gate = threading.Barrier(2, timeout=3)
            clock = Mock()
            stack.enter_context(patch.object(watch, 'time', clock))
            stack.enter_context(patch.object(watch, 'STATE', Path(folder) / 'status.json'))
            stack.enter_context(patch.object(watch, 'HOME', Path(folder)))
            stack.enter_context(patch.object(sys, 'argv', ['watch', IP]))
            stack.enter_context(patch.object(socket, 'gethostname', return_value='ubuntu-301'))
            clock.sleep.side_effect = KeyboardInterrupt
            result = Mock(stdout=b'123')
            run = stack.enter_context(patch.object(subprocess, 'run', side_effect=[OSError(), result, result]))
            for index, now in enumerate((100, 160, 220, 279, 280, 340, 400)):
                reason = '無応答' if now <= 280 else ''
                clock.monotonic.return_value = clock.time.return_value = now
                with patch.object(watch, 'probe', side_effect=lambda route, ip: (gate.wait(), reason if route == 'ping' else '')[1]) as probe:
                    with self.assertRaises(KeyboardInterrupt):
                        watch.watch()
                    self.assertEqual(0 if now == 279 else 2, probe.call_count)
                self.assertEqual(max(0, index - 3), run.call_count)
            data = json.loads(watch.STATE.read_bytes())
            self.assertEqual(data['ping']['alarm']['id'], data['ping']['recovery']['id'])
            self.assertNotIn('alarm', data['readyz'])

    ##################################################################################################################################################
    # test_corrupt_statusメソッド
    # 壊れた世代だけを退避し、再起動後も正常な記録を引き継ぐ。
    ##################################################################################################################################################
    def test_corrupt_status(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            path = Path(folder) / 'status.json'
            broken = path.with_suffix('.broken')
            stack.enter_context(patch.object(watch, 'STATE', path))
            stack.enter_context(patch.object(watch, 'HOME', Path(folder)))
            stack.enter_context(patch.object(sys, 'argv', ['watch', IP]))
            stack.enter_context(patch.object(socket, 'gethostname', return_value='ubuntu-201'))
            stack.enter_context(patch.object(watch, 'probe', return_value=''))
            stack.enter_context(patch.object(watch.time, 'sleep', side_effect=KeyboardInterrupt))
            journal = stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            self.assertEqual({'ping': {}, 'readyz': {}}, watch.load())
            self.assertFalse(broken.exists())
            row = dict(checked=123, reason='', good=1, bad=0)
            for raw in [
                b'private-broken', b'\xff', b'null', b'[]', b'{}', json.dumps({'ping': row}).encode(),
                json.dumps(dict(ping=row, readyz={})).encode(),
                json.dumps(dict(ping=row, readyz=dict(row, checked='bad'))).encode(),
                json.dumps(dict(ping=row, readyz=dict(row, active={'id': 'broken'}))).encode(),
                json.dumps(dict(ping=row, readyz=dict(row, queue=[{}]))).encode(),
                json.dumps(dict(ping=row, readyz=dict(row, retry=[]))).encode()
            ]:
                path.write_bytes(raw)
                with self.assertRaises(KeyboardInterrupt):
                    watch.watch()
                self.assertEqual(raw, broken.read_bytes())
                self.assertEqual({path, broken}, set(path.parent.iterdir()))
                data = json.loads(path.read_bytes())
                self.assertIn('reset', data)
                self.assertEqual(1, data['readyz']['good'])
                self.assertEqual(data, watch.load())
            self.assertIn('破損', journal.getvalue())
            self.assertNotIn('private-broken', journal.getvalue())

    ##################################################################################################################################################
    # test_health_warningメソッド
    # 連絡不能と記録の再作成を区別し、通知失敗後も両機を確認する。
    ##################################################################################################################################################
    def test_health_warning(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            state = Path(folder)
            remote = stack.enter_context(patch.object(setup, 'Remote')).return_value
            notify = stack.enter_context(patch('maintenance.health_operations.security_notify'))
            output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(patch.object(setup.time, 'time', return_value=1000))
            settings = dict(appnotice={'enabled': True}, discord={'url': URL})
            data = {route: dict(checked=990, reason='', good=1, bad=0) for route in watch.ROUTES}
            fresh = Mock(stdout=json.dumps(data).encode())
            reset = Mock(stdout=json.dumps(dict(data, reset=900)).encode())
            remote.run.side_effect = [SetupError('private-address'), reset, fresh, reset, fresh, reset]
            notify.side_effect = [OSError('private-url'), OSError('private-url'), None]
            self.assertFalse(setup.healthy(settings, state=state))
            self.assertEqual(2, remote.run.call_count)
            self.assertTrue(setup.healthy(settings, state=state))
            self.assertTrue(setup.healthy(settings, state=state))
            self.assertEqual(3, notify.call_count)
            self.assertIn('ubuntu-201', notify.call_args_list[0].args[-1])
            self.assertIn('接続', notify.call_args_list[0].args[-1])
            self.assertIn('ubuntu-301', notify.call_args.args[-1])
            self.assertIn('破損', notify.call_args.args[-1])
            self.assertNotIn('private-', output.getvalue())
            self.assertNotIn(URL, output.getvalue())
            self.assertFalse(notify.call_args.args[0]['appnotice'])
            notify.side_effect = None
            for raw, detail in [(b'service', 'サービス停止'), (b'permission', '権限'), (b'missing', '読めません'), (b'{}', '破損')]:
                remote.run.side_effect = [Mock(stdout=raw), fresh]
                self.assertFalse(setup.healthy(settings, state=state))
                self.assertIn(detail, notify.call_args.args[-1])
            notify.reset_mock()
            data['ping']['checked'] = 100
            remote.run.side_effect = [fresh, Mock(stdout=json.dumps(data).encode())]
            self.assertFalse(setup.healthy(settings, state=state))
            self.assertIn('ubuntu-301', notify.call_args.args[-1])
            self.assertIn('ping', notify.call_args.args[-1])

    ##################################################################################################################################################
    # test_health_continuesメソッド
    # 計画停止直後や片機の障害、送信失敗でも残りの点検を呼び出す。
    ##################################################################################################################################################
    def test_health_continues(self):
        import operations
        from types import SimpleNamespace
        args = SimpleNamespace(action='health', scheduled=True, resume=False)
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            state = Path(folder)
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            for target in ('operations.recovery_service', 'game.minecraft.minecraft_backup.recover', 'operations.recover_backup', 'maintenance.health_operations.notify'):
                stack.enter_context(patch(target))
            cluster = stack.enter_context(patch.object(operations, 'verify_cluster'))
            checks = [
                stack.enter_context(patch(target)) for target in (
                    'confirmation.run.confirmation_automatic.watch', 'maintenance.health_operations.check',
                    'security.security_health.check', 'versions.version_health.check', 'maintenance.periodic_maintenance.run'
                )
            ]
            remote = stack.enter_context(patch.object(setup, 'Remote')).return_value
            notify = stack.enter_context(patch('maintenance.health_operations.security_notify', side_effect=OSError()))
            data = {route: {} for route in watch.ROUTES}
            for route in watch.ROUTES:
                for second in (120, 60, 0):
                    watch.observe(data[route], '無応答', int(watch.time.time()) - second, False)
            recent = Mock(stdout=json.dumps(data).encode())
            remote.run.side_effect = [recent, recent, OSError(), Mock(stdout=b'service'), recent, Mock(stdout=b'service')]
            operations.execute_locked(args, {}, state)
            notify.assert_not_called()
            operations.execute_locked(args, {}, state)
            self.assertEqual(2, notify.call_count)
            for check in checks:
                self.assertEqual(2, check.call_count)
            cluster.side_effect = SetupError('not ready')
            with self.assertRaisesRegex(SetupError, 'not ready'):
                operations.execute_locked(args, {}, state)
            self.assertEqual(3, notify.call_count)
            self.assertEqual(list(setup.WORKERS) * 3, [call.args[0] for call in remote.run.call_args_list])

    ##################################################################################################################################################
    # test_probesメソッド
    # 失敗の内訳と証明書検証、時間制限、転送の禁止を確認する。
    ##################################################################################################################################################
    def test_probes(self):
        for code, body, reason in [
            (0, b'200', ''), (0, b'401', '認証拒否'), (0, b'403', '認証拒否'),
            (0, b'302', '準備未完了'), (0, b'503', '準備未完了'), (60, b'200', 'TLS異常'),
            (6, b'', '名前解決失敗'), (28, b'', '無応答')
        ]:
            with patch.object(subprocess, 'run', return_value=Mock(returncode=code, stdout=body)) as run:
                self.assertEqual(reason, watch.probe('readyz', IP))
                args = run.call_args.args[0]
                self.assertEqual(5, run.call_args.kwargs['timeout'])
                self.assertIn('--cacert', args)
                self.assertIn('--capath', args)
                self.assertEqual('https://' + IP + ':6443/readyz', args[-1])
                self.assertFalse(set(args).intersection(('-k', '--insecure', '-L', '--location')))
        with patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('ping', 5)) as run:
            self.assertEqual('無応答', watch.probe('ping', IP))
            self.assertEqual('/usr/bin/ping', run.call_args.args[0][0])
            self.assertEqual(5, run.call_args.kwargs['timeout'])

    ##################################################################################################################################################
    # test_plannedメソッド
    # 片方の配布が途切れても、再開時に期限が延びないことを確認する。
    ##################################################################################################################################################
    def test_planned(self):
        remote, record, save = Mock(), {}, Mock()
        with patch.object(setup.time, 'time', return_value=100), contextlib.redirect_stdout(io.StringIO()):
            remote.run.side_effect = [SetupError('offline'), Mock(stdout=b'wrong'), Mock()]
            setup.planned(remote, record, save)
        self.assertEqual(list(setup.WORKERS), [c.args[0] for c in remote.run.call_args_list[:2]])
        self.assertIn('unlink', remote.run.call_args.args[1])
        plan = record['watch'].copy()
        raw = json.dumps(plan, sort_keys=True).encode()
        remote.run.side_effect = None
        remote.run.return_value.stdout = raw
        setup.planned(remote, record, save)
        setup.planned(remote, record, save, finish=True)
        self.assertEqual(plan, record['watch'])
        save.assert_called_once()
        self.assertIn(setup.encode(raw), remote.run.call_args.args[1])
        with tempfile.TemporaryDirectory() as folder, patch.object(watch, 'HOME', Path(folder)):
            path = Path(folder) / 'maintenance'
            self.assertFalse(watch.maintenance(250))
            for value in (b'{', b'{}', b'null', json.dumps(dict(plan, end=99999)).encode(), json.dumps(dict(plan, target='other')).encode()):
                path.write_bytes(value)
                self.assertFalse(watch.maintenance(250))
            path.write_bytes(raw)
            row = {}
            for now in range(100, plan['end'], 60):
                watch.observe(row, '無応答', now, True)
                self.assertFalse(watch.enqueue(row, watch.maintenance(now)))
            self.assertTrue(watch.enqueue(row, watch.maintenance(plan['end'])))
            self.assertEqual(100, row['queue'][0]['since'])

    ##################################################################################################################################################
    # test_deliveryメソッド
    # 送信中の強制終了と受信証拠の不一致を再現する。
    ##################################################################################################################################################
    def test_delivery(self):
        import urllib3.util.connection
        row = {}
        for now in (0, 60, 120):
            watch.observe(row, 'TLS異常', now, False)
        watch.enqueue(row, False)
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            path = Path(folder)
            stack.enter_context(patch.object(watch, 'STATE', path / 'status.json'))
            watch.save(row)
            run = stack.enter_context(patch.object(subprocess, 'run', side_effect=KeyboardInterrupt))
            with self.assertRaises(KeyboardInterrupt):
                watch.deliver('readyz', row, 120)
            row = json.loads(watch.STATE.read_bytes())
            run.side_effect = subprocess.TimeoutExpired('send', 10)
            watch.deliver('readyz', row, 180)
            self.assertEqual(240, row['retry'])
            self.assertEqual('無応答', row['failure'])
            watch.observe(row, '', 240, False)
            watch.observe(row, '', 300, False)
            run.side_effect = [Mock(stdout=b'123'), Mock(stdout=b'124')]
            watch.deliver('readyz', row, 300)
            watch.deliver('readyz', row, 301)
            self.assertEqual(row['alarm']['id'], row['recovery']['id'])
            self.assertEqual('124', row['recovery']['receipt'])
            self.assertFalse(row['queue'])
            self.assertNotIn(URL, str(run.call_args))
            self.assertNotIn(IP, run.call_args.kwargs['input'].decode())
            self.assertIn('管理機の応答がないとき', run.call_args.kwargs['input'].decode())
            stack.enter_context(patch.dict(watch.os.environ, CREDENTIALS_DIRECTORY=folder))
            stack.enter_context(patch.object(urllib3.util.connection, 'HAS_IPV6', True))
            stack.enter_context(patch.object(sys, 'path', [str(Path(__file__).resolve().parents[3] / 'appnotice')] + sys.path))
            session = stack.enter_context(patch.object(requests, 'Session')).return_value.__enter__.return_value
            (path / 'url').write_text(URL)
            stack.enter_context(patch.object(sys, 'stdin', Mock(buffer=Mock())))
            sys.stdin.buffer.read.return_value = b'test'
            response = session.post.return_value
            response.status_code = 200
            response.json.return_value = dict(id='123', content='test')
            self.assertEqual('123', watch.send())
            self.assertEqual({'wait': 'true'}, session.post.call_args.kwargs['params'])
            self.assertFalse(session.post.call_args.kwargs['allow_redirects'])
            self.assertFalse(session.trust_env)
            response.json.return_value['content'] = 'other'
            self.assertEqual('送達未確認', watch.send())
            error = requests.ConnectionError()
            error.__cause__ = socket.gaierror()
            session.post.side_effect = error
            self.assertEqual('名前解決失敗', watch.send())
            for url in (URL + '?redirect=other', URL.replace('discord.com', 'discord.com.example.org'), URL.replace('https:', 'http:')):
                with self.assertRaises(ValueError):
                    watch.destination(url)

    ##################################################################################################################################################
    # test_deploymentメソッド
    # 通知先の変更中断後も退避を繰り返さず両機へ配り直す。
    ##################################################################################################################################################
    def test_deployment(self):
        import apps
        from confirmation.configuration.confirmation_boundaries import observations
        before = dict(valid_settings(), discord={'url': URL})
        after = dict(before, discord={'url': URL + '2'})
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            state = Path(folder)
            (state / 'current-settings.yml').write_text(yaml.safe_dump(before))
            (state / 'apps-ready').touch()
            (state / 'minecraft').mkdir()
            source = state / 'source'
            source.write_text(yaml.safe_dump(after))
            stack.enter_context(patch.object(apps, 'SETTINGS', source))
            for name in ('confirm', 'configure_diagnostics', 'distribute'):
                stack.enter_context(patch.object(changes, name))
            backup = stack.enter_context(patch.object(changes, 'run_backup'))
            stack.enter_context(patch('security.application_secrets.apply'))
            monitor = stack.enter_context(patch('network.external_monitor.rotate'))
            stack.enter_context(patch('maintenance.health_operations.notify'))
            remote = stack.enter_context(patch.object(setup, 'Remote')).return_value
            remote.hosts = {'ubuntu-101': {'ip': IP}}
            remote.run.side_effect = [None, SetupError('interrupted')]
            with self.assertRaisesRegex(SetupError, 'interrupted'):
                changes.apply(after, state)
            self.assertTrue((state / 'settings-pending.json').exists())
            remote.run.side_effect = None
            changes.apply(after, state)
            self.assertFalse((state / 'settings-pending.json').exists())
            backup.assert_called_once()
            monitor.assert_called_once_with(after, state)
            self.assertEqual(list(setup.WORKERS) * 2, [c.args[0] for c in remote.run.call_args_list])
            script = remote.run.call_args.args[1]
            for value in (setup.encode(URL + '2'), 'chmod 600', 'stat -c %u:%a', 'cmp -s', '/etc/machine-id', 'systemctl restart'):
                self.assertIn(value, script)
            for value in (URL, setup.encode(URL) + '\n', before['databases']['root_password'], 'admin.conf'):
                self.assertNotIn(value, script)
            self.assertIn('LoadCredential=url:', setup.SERVICE)
            self.assertIn('DynamicUser=yes', setup.SERVICE)
            self.assertNotIn(URL, setup.SERVICE)
            stack.enter_context(patch.object(setup.time, 'time', return_value=1000))
            data = {key: dict(checked=990, reason='', good=1, bad=0) for key in watch.ROUTES}
            remote.run.return_value.stdout = json.dumps(data).encode()
            self.assertEqual({'N05-05': True}, observations(after, ['N05-05']))
            data['ping']['checked'] = 100
            remote.run.return_value.stdout = json.dumps(data).encode()
            self.assertEqual({'N05-05': False}, observations(after, ['N05-05']))


if __name__ == '__main__':
    unittest.main()
