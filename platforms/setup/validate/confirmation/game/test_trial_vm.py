######################################################################################################################################################
# ファイル   : test_trial_vm.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""試験機の通信、所有、入力と不完全な結果の拒否を模擬する。"""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

from confirmation.game import confirmation_isolated as game
from confirmation.game import trial_control as control, trial_guest as guest, trial_host as host, trial_media as media, trial_watch as watch
from confirmation.run.confirmation_automatic import ISOLATED
from security.ssh_keys import SetupError


######################################################################################################################################################
# TrialTestsクラス
# 失敗しても試験機以外を操作しないことを確認する。
######################################################################################################################################################
class TrialTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 物理機の定義と共有記録を一時フォルダに置く。
    ##################################################################################################################################################
    def setUp(self):
        from security import controller_state
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / 'pve-01/qemu-server/101.conf'
        path.parent.mkdir(parents=True)
        path.touch()
        physical = controller_state.physical
        self.enterContext(patch.object(controller_state, 'physical', side_effect=lambda rows: physical(rows, root, root, root)))

    ##################################################################################################################################################
    # test_channelメソッド
    # 前回起動の応答、順序違い、長過ぎる応答を拒否する。
    ##################################################################################################################################################
    def test_channel(self):
        identity = [904, 'b' * 32, 'a' * 64]
        session = identity + [str(uuid.uuid4())]
        hello = json.dumps([session, 0, True]).encode() + b'\n'
        for index in range(4):
            old = session.copy()
            old[index] = 'other'
            process = Mock(stdout=io.BytesIO(json.dumps([old, 0, True]).encode() + b'\n'))
            with self.assertRaises((ValueError, SetupError)):
                control.Channel(process, identity)
        nonce = uuid.uuid4()
        for row in ([session, 2, nonce.hex, True], [session, 1, 'old', True], [session, 1, nonce.hex, 1], {'ok': True}, 'x' * 32769):
            process = Mock(stdout=io.BytesIO(hello + json.dumps(row).encode() + b'\n'))
            with patch.object(control.uuid, 'uuid4', return_value=nonce), self.assertRaises(SetupError):
                control.Channel(process, identity).call('verify')
        process = Mock(stdout=io.BytesIO(hello + json.dumps([session, 1, nonce.hex, True]).encode() + b'\n'))
        with patch.object(control.uuid, 'uuid4', return_value=nonce):
            self.assertTrue(control.Channel(process, identity).call('verify'))

    ##################################################################################################################################################
    # test_false_successメソッド
    # 生の成功通知や欠落を17項目の観測に代用しない。
    ##################################################################################################################################################
    def test_false_success(self):
        with self.assertRaises(SetupError):
            game.observe(Mock(call=Mock(return_value={'ok': True})))
        with tempfile.TemporaryDirectory() as folder, patch.object(control, 'execute') as execute:
            for phase in ('weekly', '作り直し前'):
                for result in ({}, dict.fromkeys(ISOLATED[:-1], True), dict.fromkeys(ISOLATED, 1)):
                    execute.return_value = result
                    with self.assertRaises(SetupError):
                        game.run(phase, Path(folder), {})
                execute.return_value = dict.fromkeys(ISOLATED, True)
                self.assertEqual(game.run(phase, Path(folder), {}), execute.return_value)

    ##################################################################################################################################################
    # test_moved_and_leftoverメソッド
    # 退避用VMや101の移動中は作成へ進まない。
    ##################################################################################################################################################
    def test_moved_and_leftover(self):
        with patch.object(host, 'inventory', return_value=[{'vmid': 101, 'type': 'qemu', 'node': 'pve-02'}]), patch.object(host, 'command') as invoke:
            self.assertIn('pve-01', host.preflight('pool')['error'])
            invoke.assert_not_called()
        with patch.object(control, 'recover', return_value=True), patch.object(control, 'Remote') as remote:
            with self.assertRaises(SetupError):
                control.execute({}, Path('.'), None, None)
            remote.assert_not_called()
        with self.assertRaises(SetupError):
            control.check_rows({'proxmox': {'vms': []}}, {'rows': [{'node': 'pve-01', 'vmid': 901}]})

    ##################################################################################################################################################
    # test_replacedメソッド
    # 停止後に所有者が変われば削除しない。
    ##################################################################################################################################################
    def test_replaced(self):
        with patch.object(host, 'inventory', return_value=[{'vmid': 101, 'type': 'qemu', 'node': 'pve-01', 'status': 'running'}]), patch.object(host, 'BASE') as folder, patch.object(host, 'inspect_vm', side_effect=[{}, ValueError('changed')]), patch.object(host, 'command') as invoke:
            folder.exists.return_value = True
            folder.with_name.return_value.exists.return_value = False
            with self.assertRaises(ValueError):
                host.cleanup('a' * 32, 'pool')
            self.assertEqual([call.args for call in invoke.call_args_list], [('qm', 'status', '904'), ('qm', 'stop', '904')])

    ##################################################################################################################################################
    # test_retryメソッド
    # 削除の応答が失われたら次の起動で同じ所有印を使って照合する。
    ##################################################################################################################################################
    def test_retry(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            path = Path(tmp) / control.JOURNAL
            record = {'pool': 'pool', 'run': 'f' * 32, 'vmid': 904}
            path.write_text(json.dumps(record))
            stack.enter_context(patch('confirmation.recovery.confirmation_operations.private_json', return_value=record))
            stack.enter_context(patch.object(control, 'Remote'))
            stack.enter_context(patch.object(control, 'check_rows'))
            query = stack.enter_context(patch.object(control, 'host', side_effect=[TimeoutError(), {}]))
            settings = {'storage': {'rbd_pool': 'pool'}}
            with self.assertRaises(TimeoutError):
                control.recover(settings, Path(tmp))
            self.assertTrue(path.exists())
            self.assertTrue(control.recover(settings, Path(tmp)))
            self.assertFalse(path.exists())
            for call in query.call_args_list:
                self.assertEqual(call.args[1:], (record, 'cleanup'))

    ##################################################################################################################################################
    # test_proxy_allowlistメソッド
    # 本番の設定に任意の値を追加しても入力媒体へ渡らない。
    ##################################################################################################################################################
    def test_proxy_allowlist(self):
        data = {
            'config.yml': b'ip_forward: true\nlisteners: [{motd: hidden}]\nservers: {server1: {}, server2: {}}\n',
            'plugins/Geyser-BungeeCord/config.yml': b'config-version: 1\nbedrock: {transport: nethernet}\nsecret: hidden\n',
            'plugins/LuckPerms/config.yml': b'server: proxy\nstorage-method: mariadb\ndata: {password: hidden}\n'
        }
        with patch.object(game, 'configuration', side_effect=lambda role, path: data[path]):
            files = game.configure('proxy', guest.ADDRESSES, '', [])
            self.assertNotIn(b'hidden', b''.join(files.values()))

    ##################################################################################################################################################
    # test_digestメソッド
    # 承認した部品と媒体内の版を照合する。
    ##################################################################################################################################################
    def test_digest(self):
        cloud, runtime, _ = media.fixed()
        self.assertEqual(len(cloud['sha256']), 64)
        self.assertIn(runtime['version'], runtime['containerd']['url'])
        self.assertIn(runtime['runc_version'], runtime['runc']['url'])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / 'fixture'
            path.write_bytes(b'abc')
            digest = guest.fingerprint(root, {})
            path.write_bytes(b'bcd')
            self.assertNotEqual(guest.fingerprint(root, {}), digest)
            self.assertNotEqual(guest.fingerprint(root, {'version': 'other'}), digest)

    ##################################################################################################################################################
    # test_guardメソッド
    # 監視値の超過、外部経路の残存を見逃さない。
    ##################################################################################################################################################
    def test_guard(self):
        settings = {'network': {'service_ips': {'minecraft_proxy': '192.0.2.1'}}}
        with patch.object(watch.subprocess, 'run', return_value=Mock(stdout=b'ok')), patch.object(watch, 'java_status', return_value=True):
            remote = Mock()
            stats = {'apply_latency_ms': control.LIMIT['osd_ms'] + 1, 'commit_latency_ms': 0}
            remote.run.return_value.stdout = '["pve-01",100,50,0,1]\n{"status":"HEALTH_OK"}\n' + json.dumps({'osd_perf_infos': [{'perf_stats': stats}]})
            values = watch.machine(remote, watch.HOST)
            values.update(watch.request(settings, 'api_ms'))
            values.update(watch.request(settings, 'game_ms'))
            values.update({name + '.oom': 0 for name in watch.VM})
            monitor = watch.Monitor({})
            self.assertIsNone(monitor.update(values))
            self.assertIsNone(monitor.update(values))
            self.assertIn('osd_ms', monitor.update(values))
            with patch.object(watch, 'java_status', return_value=False), self.assertRaises(ValueError):
                watch.request(settings, 'game_ms')
        with patch.object(guest.os, 'listdir', return_value=['lo', 'eth0']), self.assertRaises(ValueError):
            guest.verify()
        with patch('socket.socket') as peer:
            peer.return_value.__enter__.return_value.connect_ex.return_value = 0
            with self.assertRaises(ValueError):
                exec(guest.BLOCKED, {})

    ##################################################################################################################################################
    # test_bootメソッド
    # 904だけをNICなしで起動し、OS不一致では作成しない。
    ##################################################################################################################################################
    def test_boot(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            root = Path(tmp)
            stack.enter_context(patch.object(host, 'ISO', root))
            stack.enter_context(patch.object(host, 'BASE', root))
            stack.enter_context(patch.object(host, 'volumes', return_value=[]))
            stack.enter_context(patch.object(host, 'inventory', return_value=[{'vmid': 101, 'type': 'qemu', 'node': 'pve-01', 'status': 'running'}]))
            config = {'scsi0': 'test', 'ide2': 'media', 'memory': '26624', 'cores': 8, 'onboot': 0}
            inspect = stack.enter_context(patch.object(host, 'inspect_vm', return_value=None))
            run = 'a' * 32
            cloud = media.fixed()[0]
            (root / cloud['file']).touch()
            invoke = stack.enter_context(patch.object(host, 'command', return_value=b'bad'))
            with self.assertRaises(ValueError):
                host.boot(run, 'pool', cloud, 'source', control.LIMIT['seconds'])
            self.assertNotIn('qm', [call.args[0] for call in invoke.call_args_list])
            invoke.return_value = cloud['sha256'].encode()
            inspect.side_effect = [None, config, dict(config, onboot=1)]
            with self.assertRaisesRegex(ValueError, 'onboot'):
                host.boot(run, 'pool', cloud, 'source', control.LIMIT['seconds'])
            inspect.side_effect = [None, config, config]
            with patch.object(host, 'arm', side_effect=OSError()), self.assertRaises(OSError):
                host.boot(run, 'pool', cloud, 'source', control.LIMIT['seconds'])
            self.assertNotIn(('qm', 'start', '904'), [call.args for call in invoke.call_args_list])
            invoke.reset_mock()
            inspect.side_effect = [None, config, config]
            self.assertEqual(host.boot(run, 'pool', cloud, 'source', control.LIMIT['seconds']), {'started': run})
            calls = [call.args for call in invoke.call_args_list]
            self.assertEqual([args[0] for args in calls[-3:]], ['systemd-run', 'systemctl', 'qm'])
            self.assertIn('--on-active=1620s', calls[-3])
            self.assertIn('game-trial-stop-' + run + '.timer', calls[-2])
            self.assertIn("main('expire',", calls[-3][-1].read_text())
            create, resize, start = [call.args for call in invoke.call_args_list if call.args[0] == 'qm']
            self.assertEqual(create[:3], ('qm', 'create', '904'))
            self.assertNotIn('--net0', create)
            for option, expected in (('--onboot', '0'), ('--cores', '8'), ('--memory', '26624')):
                self.assertEqual(create[create.index(option) + 1], expected)
            self.assertEqual(resize, ('qm', 'resize', '904', 'scsi0', '96G'))
            self.assertEqual(start, ('qm', 'start', '904'))

    ##################################################################################################################################################
    # test_residueメソッド
    # 回収待ちでも公開を妨げず、解体と再試験は拒否する。
    ##################################################################################################################################################
    def test_residue(self):
        from core.automation_runtime import require_no_maintenance
        from confirmation.recovery.confirmation_cleanup import clean
        from teardown import teardown_remote
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / control.JOURNAL).touch()
            require_no_maintenance(state)
            from backup import backup_operations
            with patch.object(backup_operations, 'open_store') as store, self.assertRaisesRegex(SetupError, '904'):
                backup_operations.verify_restore({}, state)
            store.assert_not_called()
            with self.assertRaises(SetupError):
                clean(state)
            (state / control.JOURNAL).unlink()
            for name in ('backup-pending.json', 'update-pending.json', 'restore-pending.json', 'publication-test.json'):
                (state / name).touch()
                with self.assertRaises(SetupError), patch.object(control, 'Remote') as remote:
                    control.execute({}, state, None, None)
                remote.assert_not_called()
                (state / name).unlink()
        with patch.object(teardown_remote.Path, 'exists', return_value=True), self.assertRaises(ValueError):
            teardown_remote.operate({'action': 'inspect', 'name': 'pve-01'})

    ##################################################################################################################################################
    # test_shortageメソッド
    # 物理側に空きがなければ所有印を作らず不足量だけを保存する。
    ##################################################################################################################################################
    def test_shortage(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(control, 'Remote'), patch.object(control, 'host', return_value={'lack': {'RBD MiB': 1}}) as query:
            state = Path(tmp)
            with self.assertRaises(SetupError):
                game.run('weekly', state, {'storage': {'rbd_pool': 'pool'}})
            self.assertIn('"RBD MiB": 1', json.loads((state / 'game-trial-result.json').read_text(encoding='utf-8'))['reason'])
            self.assertEqual([call.args[2] for call in query.call_args_list], ['check'])
            self.assertFalse((state / control.JOURNAL).exists())

    ##################################################################################################################################################
    # test_ociメソッド
    # 公式の親から選んだ層だけを保存し、版のすり替えを拒否する。
    ##################################################################################################################################################
    def test_oci(self):
        import hashlib
        import tarfile
        blobs = {}

        ##############################################################################################################################################
        # entry 関数
        # 試験用データを検証値で対応付ける。
        ##############################################################################################################################################
        def entry(data):
            raw = json.dumps(data).encode()
            key = 'sha256:' + hashlib.sha256(raw).hexdigest()
            blobs[key] = raw
            return {'digest': key, 'size': len(raw)}
        layer = entry('layer')
        document = entry({'schemaVersion': 2, 'config': entry('config'), 'layers': [layer], 'mediaType': 'application/vnd.oci.image.manifest.v1+json'})
        root = entry({'schemaVersion': 2, 'manifests': [dict(document, platform={'os': 'linux', 'architecture': 'amd64'})]})
        refs = {'proxy': 'docker.io/itzg/bungeecord@' + root['digest']}
        with tempfile.TemporaryDirectory() as tmp, patch.object(media, 'source', side_effect=lambda repo, kind, key: io.BytesIO(blobs[key])):
            folder = Path(tmp)
            mounted = media.images(folder, refs)
            with tarfile.open(folder / 'images.tar') as archive:
                item, = json.load(archive.extractfile('index.json'))['manifests']
                self.assertEqual(item['digest'], document['digest'])
                self.assertEqual(item['annotations']['io.containerd.image.name'], mounted['proxy'])
            for key in (root['digest'], document['digest'], layer['digest']):
                with patch.dict(blobs, {key: b'false'}), self.assertRaises(SetupError):
                    media.images(folder, refs)

    ##################################################################################################################################################
    # test_operation_gateメソッド
    # 回収不能と通知失敗が重なっても退避、稼働確認、復旧を先に実行する。
    ##################################################################################################################################################
    def test_operation_gate(self):
        import operations
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            state = Path(tmp) / '.local/state/linux-setup'
            state.mkdir(parents=True)
            path = state / control.JOURNAL
            path.touch()
            stack.enter_context(patch.object(Path, 'home', return_value=Path(tmp)))
            stack.enter_context(patch('core.operation_lock.acquire'))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            for name in ('require_controller', 'configure_diagnostics', 'cleanup_operation', 'load_settings'):
                stack.enter_context(patch.object(operations, name))
            execute = stack.enter_context(patch.object(operations, 'execute_locked'))
            notify = stack.enter_context(patch('maintenance.health_operations.security_notify', side_effect=OSError()))
            recover = stack.enter_context(patch.object(control, 'recover', side_effect=TimeoutError()))
            for action in ('backup-minecraft', 'backup', 'health', 'recover-backup', 'minecraft-start', 'minecraft-stop'):
                args = Mock(action=action, scheduled=True, resume=False)
                operations.run_operation(args, {})
                self.assertIs(execute.call_args.args[0], args)
                self.assertTrue(path.exists())
                self.assertEqual(notify.call_args.args[2], 'WARNING')
            self.assertEqual(recover.call_count, 2)
            execute.reset_mock()
            for action in ('update', 'upgrade', 'update-containerd', 'update-reboots', 'refresh-resource', 'restore-monthly', 'restore-verify', 'restore-apps'):
                with self.assertRaises(SetupError):
                    operations.run_operation(Mock(action=action), {})
            execute.assert_not_called()
            path.unlink()
            operations.run_operation(Mock(action='update'), {})
            execute.assert_called_once()

    ##################################################################################################################################################
    # test_defer_and_configurationメソッド
    # 移動中は機器に手を付けず、回収完了の返答後だけ構成不一致と分ける。
    ##################################################################################################################################################
    def test_defer_and_configuration(self):
        run = 'b' * 32
        with patch.object(host, 'command') as command, patch.object(host, 'inventory') as inventory:
            for node, status in (('pve-02', 'running'), ('pve-01', 'stopped')):
                inventory.return_value = [{'vmid': 101, 'type': 'qemu', 'node': node, 'status': status}]
                self.assertTrue(host.cleanup(run, 'pool')['deferred'])
            command.assert_not_called()
        with tempfile.TemporaryDirectory() as tmp, patch.object(control, 'Remote') as remote:
            path = Path(tmp) / control.JOURNAL
            settings = {'storage': {'rbd_pool': 'pool'}, 'proxmox': {'vms': []}}
            record = {'vmid': 904, 'pool': 'pool', 'run': run}
            path.touch()
            with patch('confirmation.recovery.confirmation_operations.private_json', return_value=record):
                for result in ({'deferred': True}, {}, {'removed': 'other', 'rows': []}):
                    remote.return_value.run.return_value.stdout = json.dumps(result)
                    with self.assertRaises(SetupError):
                        control.recover(settings, Path(tmp))
                    self.assertTrue(path.exists())
                remote.return_value.run.return_value.stdout = json.dumps({'removed': run, 'rows': []})
                with self.assertRaisesRegex(SetupError, 'H01-03'):
                    control.recover(settings, Path(tmp))
                self.assertFalse(path.exists())
                self.assertFalse(control.recover(settings, Path(tmp)))

    ##################################################################################################################################################
    # test_expireメソッド
    # 期限到達時は同一所有者の稼働中の904だけを止める。
    ##################################################################################################################################################
    def test_expire(self):
        run = 'c' * 32
        tag = 'game-trial-' + run
        rows = [{'vmid': 904, 'type': 'qemu', 'node': 'pve-01'}]
        with tempfile.TemporaryDirectory() as tmp, patch.object(host, 'BASE', Path(tmp)), patch.object(host, 'inventory', return_value=rows), patch.object(host, 'command') as command:
            (host.BASE / 'owner').write_text(run + ':pool')
            host.expire('d' * 32, 'pool')
            command.assert_not_called()
            command.return_value = json.dumps({'name': tag, 'description': 'replaced'})
            host.expire(run, 'pool')
            self.assertEqual(command.call_count, 1)
            for status in (b'status: running', b'status: stopped'):
                command.reset_mock()
                command.side_effect = [json.dumps({'name': tag, 'description': tag, 'onboot': 0}), status, b'']
                host.expire(run, 'pool')
                actions = [call.args for call in command.call_args_list if call.args[0] == 'qm']
                expected = [('qm', 'status', '904')]
                if status.endswith(b'running'):
                    expected.append(('qm', 'stop', '904'))
                self.assertEqual(actions, expected)
            self.assertTrue((host.BASE / 'owner').is_file())

    ##################################################################################################################################################
    # test_timer_cleanupメソッド
    # 通常時は期限停止を解除し、再起動で消失していても回収する。
    ##################################################################################################################################################
    def test_timer_cleanup(self):
        run = 'a' * 32
        unit = 'game-trial-stop-' + run
        rows = [{'vmid': 101, 'type': 'qemu', 'node': 'pve-01', 'status': 'running'}]
        for reboot in (False, True):
            with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
                root = Path(tmp)
                stack.enter_context(patch.object(host, 'BASE', root / 'game-trial'))
                stack.enter_context(patch.object(host, 'ISO', root))
                stack.enter_context(patch.object(host, 'inventory', return_value=rows))
                stack.enter_context(patch.object(host, 'volumes', return_value=[]))
                command = stack.enter_context(patch.object(host, 'command', return_value=b'' if reboot else b'loaded'))
                host.BASE.mkdir()
                (host.BASE / 'owner').write_text(run + ':pool')
                iso = root / ('game-' + run + '.iso')
                iso.touch()
                self.assertEqual(host.cleanup(run, 'pool')['removed'], run)
                self.assertFalse(iso.exists() or host.BASE.exists())
                stops = [call.args[-1] for call in command.call_args_list if call.args[:2] == ('systemctl', 'stop')]
                self.assertEqual(stops, [] if reboot else [unit + '.timer', unit + '.service'])

    ##################################################################################################################################################
    # test_streaksメソッド
    # 同一指標での連続超過と欠測を別に数え、正常値で解除する。
    ##################################################################################################################################################
    def test_streaks(self):
        normal = {name + '.oom': 3 for name in (*watch.VM, watch.HOST)}
        normal.update({name: watch.LIMIT[name] for name in ('game_ms', 'api_ms', 'osd_ms')})
        for key in ('game_ms', 'api_ms', 'osd_ms'):
            peaks = {}
            monitor = watch.Monitor(peaks)
            high = {**normal, key: normal[key] + 1}
            for values in (high, high, normal, high, high):
                self.assertIsNone(monitor.update(values))
            self.assertIn(key, monitor.update(high))
            self.assertEqual(peaks[key], high[key])
        monitor = watch.Monitor({})
        for data in ({}, normal, {}):
            self.assertIsNone(monitor.update(data))
        self.assertEqual(monitor.update({}), '監視不能')
        for name in (*watch.VM, watch.HOST):
            monitor = watch.Monitor({})
            self.assertIsNone(monitor.update(normal))
            self.assertIn(name, monitor.update({name + '.oom': 4}))
        with patch.object(watch, 'sample', return_value={}) as sample, patch.object(watch.time, 'sleep'):
            with self.assertRaisesRegex(SetupError, '監視不能'), watch.guard({}, Mock(), {}):
                self.fail()
            self.assertEqual(sample.call_count, 2)

    ##################################################################################################################################################
    # test_immediate_stopメソッド
    # 空きがちょうど1割なら許し、1割未満、Ceph異常、試験機のOOMは直ちに止める。
    ##################################################################################################################################################
    def test_immediate_stop(self):
        remote = Mock()
        for free, status, fatal in ((10, 'HEALTH_OK', False), (9, 'HEALTH_OK', True), (50, 'HEALTH_WARN', True), (50, 'HEALTH_ERR', True)):
            remote.run.return_value.stdout = json.dumps(['pve-01', 100, free, 8, 0]) + '\n' + json.dumps({'status': status}) + '\n'
            values = watch.machine(remote, watch.HOST)
            self.assertEqual(bool(watch.Monitor({}).update(values)), fatal)
        serial = io.BytesIO()
        with patch.object(Path, 'read_text', side_effect=['oom_kill 0', 'oom_kill 1']):
            guest.check_oom(serial)
            with self.assertRaises(ValueError):
                guest.check_oom(serial)
        serial.seek(0)
        with self.assertRaisesRegex(SetupError, '904でOOM'):
            control.Channel(Mock(stdout=serial), [])

    ##################################################################################################################################################
    # test_sampleメソッド
    # 測定の失敗を他の機器の正常値で埋めず、次の周期で再試行する。
    ##################################################################################################################################################
    def test_sample(self):
        normal = {name + '.oom': 0 for name in (*watch.VM, watch.HOST)}
        normal.update(api_ms=20, game_ms=30, osd_ms=40)
        with patch.object(watch, 'machine', side_effect=lambda remote, name: {name + '.oom': 0, **({'osd_ms': 40} if name == watch.HOST else {})}):
            with patch.object(watch, 'request', side_effect=TimeoutError()):
                partial = watch.sample({}, Mock(), {})
                self.assertNotIn('api_ms', partial)
                self.assertEqual(partial['osd_ms'], 40)
            with patch.object(watch, 'request', side_effect=lambda settings, key: {key: normal[key]}):
                self.assertEqual(watch.sample({}, Mock(), {}), normal)

    ##################################################################################################################################################
    # test_maximaメソッド
    # 成否の両方で3台とゲームの最大値を確認し、17件の判定には混ぜない。
    ##################################################################################################################################################
    def test_maxima(self):
        ##############################################################################################################################################
        # measure 関数
        # 最初の標本だけ高い負荷を与える。
        ##############################################################################################################################################
        def measure(settings, state, stage, connect, peaks):
            monitor = watch.Monitor(peaks)
            for wait in (15, 5):
                values = {'api_ms': 10, 'osd_ms': 1, 'game_ms': wait, 'pve-01.oom': 0}
                for name in watch.VM:
                    remote = Mock()
                    remote.base.return_value = ['ssh']
                    with patch.object(watch.subprocess, 'run', return_value=Mock(stdout=json.dumps([name, 100, 50, 2, wait]))):
                        values.update(watch.machine(remote, name))
                self.assertIsNone(monitor.update(values))
            if settings['fail']:
                raise SetupError('隔離試験の中断 監視不能')
            return dict.fromkeys(ISOLATED, True)
        with tempfile.TemporaryDirectory() as tmp, patch.object(control, 'execute', side_effect=measure):
            for fail in (False, True):
                with self.assertRaises(SetupError) if fail else contextlib.nullcontext():
                    self.assertEqual(set(game.run('weekly', Path(tmp), {'fail': fail})), set(ISOLATED))
                result = json.loads((Path(tmp) / 'game-trial-result.json').read_text(encoding='utf-8'))
                self.assertEqual(result['maxima']['game_ms'], 15)
                for name in watch.VM:
                    self.assertEqual(result['maxima'][name + '.cpu_wait_pct'], 15)
                    self.assertEqual(result['maxima'][name + '.memory_pct'], 50)


if __name__ == '__main__':
    unittest.main()
