######################################################################################################################################################
# ファイル   : test_degraded.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""実機へ接続せず縮退時の退避と復元の境界を再現する。"""
from contextlib import ExitStack
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backup import backup_operations as ops
from backup import backup_store, degraded, offline_recovery as reader, restore_applications
from confirmation.recovery import confirmation_restore
from security.ssh_keys import SetupError

RUN = '20270102T040000Z-01234567'
UID = '00000000-0000-4000-8000-000000000001'


######################################################################################################################################################
# DegradedTestsクラス
# 退避・復号・復元を模擬し、異常時の書込みを検出する。
######################################################################################################################################################
class DegradedTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_locationメソッド
    # 三つの配置を検出し、重複・停止・別所有を拒否する。
    ##################################################################################################################################################
    def test_location(self):
        from security import controller_recovery as control
        from security import incident_isolation as incident
        with tempfile.TemporaryDirectory() as temp, patch.object(degraded, 'Remote') as remote:
            root = Path(temp)
            self.enterContext(patch.multiple(control, NODES=root, SHARED=root, MOVE=root / 'linux-101-move'))
            self.enterContext(patch.multiple(incident, STATE=root, INVENTORY=root / 'plan'))
            self.enterContext(patch.object(control, 'members'))
            self.enterContext(patch('maintenance.recovery_guest.maintenance', return_value=False))
            away = self.enterContext(patch('maintenance.recovery_guest.displaced'))
            cfg = dict(description='linux-setup-' + UID, name='ubuntu-101', digest='test', net0='virtio=AA:BB:CC:DD:EE:FF,bridge=vmbr0')
            data = dict(owner=UID, vms={'101': cfg})
            incident.INVENTORY.write_text(json.dumps(data))
            for host in control.HOSTS:
                definition = root / host / 'qemu-server' / '101.conf'
                definition.parent.mkdir(parents=True)
                definition.touch()
                away.return_value = host != 'pve-01'
                if away.return_value:
                    control.MOVE.touch()
                row = {'vmid': 101, 'node': host, 'type': 'qemu', 'status': 'running'}
                for rows, config in [([row], cfg), ([row, row], cfg), ([dict(row, status='stopped')], cfg), ([row], dict(cfg, description='other'))]:
                    with patch.object(incident, 'api', side_effect=lambda op, path, *args: rows if path == '/cluster/resources' else config), patch.object(control, 'status', return_value=rows[0]['status']), patch.object(control, 'movement', return_value=dict(stage='away', node=host)):
                        try:
                            result = control.helper(data, 'backup-location')
                        except ValueError:
                            result = 'unknown'
                        remote.return_value.run.return_value = Mock(stdout=json.dumps(result).encode())
                        if rows == [row] and config == cfg:
                            self.assertEqual(degraded.controller_host({}), host)
                        else:
                            with self.assertRaises(SetupError):
                                degraded.controller_host({})
                definition.unlink()

    ##################################################################################################################################################
    # test_timersメソッド
    # 日曜の全退避も専用世代へ回し、通知失敗時もゲームを退避する。
    ##################################################################################################################################################
    def test_timers(self):
        import operations
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            state = Path(directory)
            settings = {'appnotice': {'enabled': True}}
            for name in ('recovery_service', 'recover_backup', 'dispatch'):
                stack.enter_context(patch.object(operations, name))
            stack.enter_context(patch.object(degraded, 'verify_cluster'))
            stack.enter_context(patch.object(degraded, 'controller_host', return_value='pve-03'))
            notice = stack.enter_context(patch('maintenance.health_operations.security_notify', side_effect=OSError()))
            daily = stack.enter_context(patch.object(ops, 'run_backup'))
            game = stack.enter_context(patch('game.minecraft.minecraft_backup.backup'))
            (state / 'update-pending.json').touch()
            for action in ('backup', 'backup-minecraft'):
                operations.execute_locked(SimpleNamespace(action=action, scheduled=True, full=True), settings, state)
            (state / 'update-pending.json').unlink()
            daily.assert_called_once_with({'appnotice': {}}, state, degraded_host='pve-03')
            game.assert_called_once_with({'appnotice': {}}, state)
            self.assertEqual(notice.call_count, 4)
            self.assertTrue((state / 'degraded-notice-backup-END').exists())
            operations.dispatch.assert_not_called()
            operations.execute_locked(SimpleNamespace(action='backup', scheduled=True, full=False), settings, state)
            self.assertEqual(daily.call_count, 2)
            daily.assert_called_with({'appnotice': {}}, state, degraded_host='pve-03')
            degraded.controller_host.side_effect = SetupError('unavailable')
            operations.execute_locked(SimpleNamespace(action='backup-minecraft', scheduled=True), settings, state)
            self.assertEqual(game.call_count, 2)
            degraded.controller_host.side_effect = None
            daily.side_effect = SetupError('capacity')
            with self.assertRaises(SetupError) as missed:
                operations.execute_locked(SimpleNamespace(action='backup', scheduled=True), settings, state)
            self.assertFalse(missed.exception.failure_sent)
            self.assertEqual((state / 'degraded-failures').read_text(), '1')
            (state / 'backup-pending.json').write_text(json.dumps({'host': 'pve-03'}))
            operations.execute_locked(SimpleNamespace(action='recover-backup'), settings, state)
            self.assertEqual((state / 'degraded-failures').read_text(), '2')
            self.assertIn('要緊急対応', notice.call_args_list[-2].args[-1])
            self.assertTrue((state / 'degraded-notice-backup-RECOVERED').exists())
            notice.side_effect = None
            with self.assertRaises(SetupError) as sent:
                operations.execute_locked(SimpleNamespace(action='backup', scheduled=True), settings, state)
            self.assertIs(sent.exception.failure_sent, True)

    ##################################################################################################################################################
    # test_retryメソッド
    # 照合失敗の世代を採用せず、再試行時も通常の印を保つ。
    ##################################################################################################################################################
    def test_retry(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            state = Path(directory)
            (state / 'cluster-uid').write_text(UID)
            for name in ('latest-backup', 'latest-full-backup'):
                (state / name).write_text('previous')
            store = Mock()
            stack.enter_context(patch.object(ops, 'open_store', return_value=store))
            stack.enter_context(patch.object(ops, 'Quiesce'))
            stack.enter_context(patch.object(ops, 'Remote')).return_value.hosts = {'ubuntu-101': {'user': 'admin'}, 'pve-01': {}}
            stack.enter_context(patch.object(degraded, 'Remote', ops.Remote))
            ops.Remote.return_value.source.return_value = (['test'], b'')
            volume = {'key': 'pvc-database', 'name': 'mariadb-phpmyadmin-pvc', 'namespace': 'mariadb-phpmyadmin', 'size': '1Gi'}
            stack.enter_context(patch.object(ops.volumes, 'inventory', return_value=[volume]))
            for name in ('release_readonly', 'export', 'restore_test'):
                stack.enter_context(patch.object(ops.volumes, name))
            for module in (ops.database, ops.etcd):
                stack.enter_context(patch.object(module, 'export', return_value={}))
                stack.enter_context(patch.object(module, 'restore_test'))
            stack.enter_context(patch.object(ops.machines, 'capacity'))
            stack.enter_context(patch.object(ops, 'verify_sealed_key'))
            stack.enter_context(patch.object(ops, 'isolated_namespace'))
            stack.enter_context(patch.object(degraded, 'controller_host', return_value='pve-02'))
            stack.enter_context(patch.object(degraded, 'verify_cluster'))
            stack.enter_context(patch.object(degraded, 'records', return_value={}))
            stack.enter_context(patch.object(degraded, 'signature', return_value='fixture'))
            stack.enter_context(patch('backup.backup_cleanup.prune'))
            stack.enter_context(patch.object(ops.machines, 'export'))
            cleanup = stack.enter_context(patch.object(confirmation_restore, 'cleanup', side_effect=lambda *a, **k: (state / 'degraded-cleanup.json').unlink()))
            key = {'metadata': {'labels': {'sealedsecrets.bitnami.com/sealed-secrets-key': 'active'}}, 'data': {'tls.key': 'Zml4dHVyZQ=='}}
            stack.enter_context(patch.object(ops, 'resource', return_value={'items': [key]}))
            degraded.records.side_effect = [SetupError('interrupted'), {}]
            kwargs = {'degraded_host': 'pve-02', 'settings_content': b'fixture'}
            settings = {'backup': {'auto_prune': True}}
            with self.assertRaises(SetupError):
                ops.run_backup(settings, state, **kwargs)
            self.assertFalse((state / 'latest-degraded-backup').exists())
            notice = stack.enter_context(patch.object(degraded, 'notice'))
            store.install_reader.side_effect = [SetupError('no full'), None]
            run = ops.run_backup(settings, state, **kwargs)
            self.assertEqual((state / 'latest-degraded-backup').read_text().strip(), run)
            cleanup.assert_not_called()
            ops.volumes.restore_test.assert_not_called()
            ops.database.restore_test.assert_not_called()
            ops.etcd.restore_test.assert_not_called()
            result = json.loads((state / 'operations' / run / 'degraded-complete.json').read_text())
            self.assertIn('completed_at', result)
            self.assertNotIn('verified_at', result)
            self.assertEqual((state / 'latest-full-backup').read_text(), 'previous')
            self.assertEqual((state / 'latest-backup').read_text(), 'previous')
            self.assertFalse(list(state.glob('operations/*/backup-complete.json')))
            ops.machines.export.assert_not_called()
            sys.modules['backup.backup_cleanup'].prune.assert_not_called()
            names = [call.args[1] for call in store.export.call_args_list]
            self.assertEqual(names.count('catalogue'), 1)
            self.assertIn('config-ubuntu-101', names)
            self.assertNotIn('config-pve-01', names)
            self.assertEqual(json.loads((state / 'reader-warning.json').read_text())['run'], run)
            self.assertFalse((state / 'backup-pending.json').exists())
            self.assertEqual(notice.call_args.args[2:4], ('recovery-reader', 'WARNING'))
            degraded.records.side_effect = None
            ops.run_backup(settings, state, **kwargs)
            self.assertFalse((state / 'reader-warning.json').exists())
            self.assertEqual(store.install_reader.call_count, 2)

    ##################################################################################################################################################
    # test_manifestメソッド
    # 旧UIDだけに検証済み目録を許し、差替え・欠測・署名違いを拒否する。
    ##################################################################################################################################################
    def test_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = backup_store.Store({'backup': {'key_passphrase': 'synthetic'}}, root, root / UID)
            store.folder.mkdir()
            store.degraded = True
            sha = hashlib.sha256(b'fixture').hexdigest()
            plan = {
                'run': RUN, 'full': False, 'backup_complete': True, 'completed_at': 'now', 'cluster_uid': UID, 'host': 'pve-02',
                'settings_sha256': sha, 'volumes': [{'key': 'pvc-example'}], 'complete_volumes': ['pvc-example']
            }
            for name in ('database', 'database-users', 'etcd', 'encryption-config', 'config-ubuntu-101', 'settings', 'controller-state', 'sealed-keys', 'pvc-example'):
                path = store.target(RUN, name)
                path.write_bytes(b'fixture')
                record = {'ciphertext_sha256': sha, 'ciphertext_bytes': 7, 'plaintext_sha256': sha, 'plaintext_bytes': 7}
                path.with_suffix('.json').write_text(json.dumps(record))
                store.written[RUN, name] = record
            plan['records'] = degraded.records(store, RUN, plan)
            plan['authentication'] = degraded.signature(store, plan)
            store.read_only = True
            with patch.object(store, 'read') as read:
                for invalid in (dict(plan, authentication='bad'), dict(plan, completed_at=''), dict(plan, cluster_uid='other'), dict(plan, full=True)):
                    read.return_value = json.dumps(invalid)
                    with self.assertRaises(SetupError):
                        degraded.source_plan(store, RUN, UID)
                read.return_value = json.dumps(plan)
                self.assertEqual(degraded.source_plan(store, RUN, UID)['run'], RUN)
                path.write_bytes(b'changed')
                with self.assertRaises(SetupError):
                    degraded.source_plan(store, RUN, UID)

    ##################################################################################################################################################
    # test_isolated_importメソッド
    # 新環境で隔離したDB・PVC・etcdの検査を経た時だけ取込を許す。
    ##################################################################################################################################################
    def test_isolated_import(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            state = Path(directory)
            (state / 'cluster-uid').write_text('new')
            stack.enter_context(patch.object(ops.machines, 'capacity'))
            stack.enter_context(patch('core.operations_runtime.Remote'))
            stack.enter_context(patch.object(ops, 'isolated_namespace', return_value='isolated'))
            for module in (ops.database, ops.volumes, ops.etcd):
                stack.enter_context(patch.object(module, 'restore_test'))
            ops.etcd.restore_test.side_effect = [SetupError('inconsistent'), None]
            plan = {'host': 'pve-03', 'cluster_uid': UID, 'database': {}, 'volumes': [{}], 'etcd': {}}
            with self.assertRaises(SetupError):
                restore_applications.verify_source_apps({}, state, Mock(degraded=True), RUN, plan, {})
            self.assertFalse((state / 'rebuild-restore-verified.json').exists())
            restore_applications.verify_source_apps({}, state, Mock(degraded=True), RUN, plan, {})
            self.assertTrue((state / 'rebuild-restore-verified.json').is_file())
            self.assertEqual(ops.database.restore_test.call_count, 2)
            self.assertEqual(ops.volumes.restore_test.call_count, 2)

    ##################################################################################################################################################
    # test_streamメソッド
    # 復号エラーと途中の改変を拒否し、同じ入力の二度の照合を確認する。
    ##################################################################################################################################################
    def test_stream(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / 'fixture'
            path.write_bytes(b'example')
            digest = reader.digest(path)
            record = {'plaintext_bytes': 7, 'ciphertext_bytes': 7, 'plaintext_sha256': digest, 'ciphertext_sha256': digest}
            cmd = [sys.executable, '-c', 'import sys;sys.stdin.buffer.read();sys.stdout.buffer.write(b"example")']
            reader.stream(cmd, b'test', path, record)
            output = io.BytesIO()
            facts = reader.stream(cmd, b'test', path, record, output)
            self.assertEqual((7, digest, 0), (facts['length'], facts['sha256'], facts['exit_code']))
            self.assertEqual(output.getvalue(), b'example')
            with self.assertRaises(ValueError):
                reader.stream([sys.executable, '-c', 'raise SystemExit(1)'], b'test', path, record)
            with self.assertRaises(ValueError):
                reader.stream(cmd, b'test', path, dict(record, plaintext_bytes=8))
            path.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                reader.stream(cmd, b'test', path, record)

    ##################################################################################################################################################
    # test_offlineメソッド
    # 承認拒否と対象変化では展開せず、検査用901のNICだけを外す。
    ##################################################################################################################################################
    def test_offline(self):
        with ExitStack() as stack:
            check = stack.enter_context(patch.object(reader, 'inspect_target', return_value='first'))
            ask = stack.enter_context(patch('builtins.input', return_value='NO'))
            spawn = stack.enter_context(patch.object(reader.subprocess, 'Popen'))
            stream = stack.enter_context(patch.object(reader, 'stream'))
            cfg = stack.enter_context(patch.object(reader, 'config'))
            call = stack.enter_context(patch.object(reader, 'call', return_value=b'status: stopped'))
            info = {'run': RUN, 'uid': UID, 'pool': 'test', 'records': {'vm-101': {}}}
            with self.assertRaises(ValueError):
                reader.stage(info, Path('.'), [], b'')
            ask.return_value = 'STAGE 901'
            check.side_effect = ['first', 'different', 'first', 'first']
            with self.assertRaises(ValueError):
                reader.stage(info, Path('.'), [], b'')
            spawn.assert_not_called()
            spawn.return_value.__enter__.return_value.wait.return_value = 0
            vm = {'description': 'linux-recovery-' + RUN, 'scsi0': 'test:vm-901-disk-0', 'digest': 'trial'}
            cfg.side_effect = [dict(vm, net0='isolated'), vm, {'digest': 'first'}]
            reader.stage(info, Path('.'), [], b'')
            self.assertEqual(spawn.call_args.args[0][:3], ['qm', 'create', '901'])
            self.assertIn('--onboot', spawn.call_args.args[0])
            stream.assert_called_once()
            call.assert_any_call('qm', 'set', '901', '--digest', 'trial', '--delete', 'net0')
            self.assertFalse(any('start' in c.args for c in call.call_args_list))

    ##################################################################################################################################################
    # test_reader_installメソッド
    # 物理機に渡すデータに秘密値や鍵の原文がないことを確認する。
    ##################################################################################################################################################
    def test_reader_install(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = {
                'backup': {'smb_server': '192.0.2.2', 'smb_share': 'test', 'key_passphrase': 'synthetic-only', 'smb_password': 'credential-only'},
                'storage': {'rbd_pool': 'test', 'cephfs_name': 'fs'}
            }
            store = backup_store.Store(settings, root, root / UID)
            store.secret.write_bytes(b'private-key-fixture')
            store.public.write_bytes(b'public-key-fixture')
            for name in ('catalogue', 'vm-101', 'etcd', 'encryption-config', 'config-ubuntu-101', 'sealed-keys', 'settings'):
                store.written[RUN, name] = {'plaintext_bytes': 10}
            remote = Mock()
            with self.assertRaises(SetupError):
                store.install_reader(remote, RUN, [])
            remote.run.side_effect = [OSError(), None, None]
            with self.assertRaises(SetupError):
                store.install_reader(remote, RUN, [{'vmid': 101, 'disk_bytes': 100}])
            remote.run.side_effect = None
            self.assertEqual([item.args[0] for item in remote.run.call_args_list], ['pve-01', 'pve-02', 'pve-03'])
            for item in remote.run.call_args_list:
                script = item.args[1]
                for value in ('synthetic-only', 'credential-only', 'private-key-fixture', 'public-key-fixture'):
                    self.assertNotIn(value, script)
                self.assertIn(reader.digest(store.secret.resolve()), script)
                self.assertIn('sha256sum -c -', script)
            later = RUN.replace('0102', '0103')
            for (_, name), value in list(store.written.items()):
                if name != 'vm-101':
                    store.written[later, name] = value
            store.install_reader(remote, later, [])
            self.assertIn('"full": "' + RUN + '"', remote.run.call_args.args[1])
            self.assertIn('"run": "' + later + '"', remote.run.call_args.args[1])
            store.install_reader(remote, RUN, [{'vmid': 101, 'disk_bytes': 100}])
            self.assertEqual(remote.run.call_count, 9)

    ##################################################################################################################################################
    # test_readonlyメソッド
    # 共有の暗号化が無効なら中断し、途中停止時にも解除する。
    ##################################################################################################################################################
    def test_readonly(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory).resolve()
            media = root / 'media'
            media.mkdir()
            info = {'uid': UID, 'share': 'fixture', 'server': '192.0.2.2'}
            mount = stack.enter_context(patch.object(reader, 'mount_info', return_value={'source': '/dev/fixture'}))
            call = stack.enter_context(patch.object(reader, 'call'))
            with reader.source_folder(info, root, media) as folder:
                self.assertEqual(folder, media / 'linux-production' / UID)
            call.assert_not_called()
            (media / 'credentials').write_bytes(b'username=example\npassword=fixture\n')
            for case in ('bad', 'good'):
                ram = root / case
                ram.mkdir()
                mount.side_effect = [
                    {'source': '/dev/fixture'},
                    ValueError('seal') if case == 'bad' else {'source': '//192.0.2.2/fixture', 'fstype': 'cifs'}
                ]
                with self.assertRaises(ValueError if case == 'bad' else KeyboardInterrupt):
                    with reader.source_folder(info, ram, media):
                        self.assertFalse((ram / 'credentials').exists())
                        raise KeyboardInterrupt()
                options = call.call_args_list[-2].args[4].split(',')
                self.assertTrue(reader.FLAGS.union({'nodfs', 'seal', 'vers=3.1.1'}) <= set(options))
                self.assertTrue(reader.FLAGS.union({'nodfs', 'seal', 'vers=3.1.1'}) <= mount.call_args.args[1])
                call.assert_called_with('umount', ram / 'source')

    ##################################################################################################################################################
    # test_rebuildメソッド
    # 新UIDへの取込中断後は同じ目録だけでDBから再開する。
    ##################################################################################################################################################
    def test_rebuild(self):
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            module = restore_applications
            state = Path(directory)
            (state / 'cluster-uid').write_text('new')
            store = Mock(read=Mock(return_value=b'{}'))
            item = {'namespace': 'fixture', 'name': 'data', 'key': 'pvc-fixture', 'size': '1Gi'}
            target = dict(item, uid='new-claim', pv_uid='new-pv', handle='new-volume', storage_class='fixture')
            plan = {'host': 'pve-03', 'full': False, 'backup_complete': True, 'cluster_uid': UID, 'volumes': [item], 'database': {}}
            stack.enter_context(patch.object(module, 'recovered_store', return_value=store))
            stack.enter_context(patch.object(degraded, 'source_plan', return_value=plan))
            for name in (
                'configure_diagnostics', 'compatible_rebuild', 'verify_source_apps', 'confirm', 'restore_volume', 'switch_volume', 'apply_secrets',
                'minecraft', 'apps', 'credential_apps', 'Quiesce'
            ):
                stack.enter_context(patch.object(module, name))
            module.apps.SETTINGS.read_bytes.return_value = b'fixture'
            stack.enter_context(patch.object(module.volumes, 'inventory', return_value=[target]))
            stack.enter_context(patch.object(module.volumes, 'check_identity'))
            stack.enter_context(patch.object(module, 'run_backup', return_value='before'))
            database = stack.enter_context(patch.object(module, 'restore_logical_database', side_effect=[SetupError('interrupt'), None]))
            module.Quiesce.return_value.resume.side_effect = lambda checks, after_database: (after_database(), checks())
            with self.assertRaises(SetupError):
                module.restore({}, state, RUN, UID)
            self.assertTrue((state / 'restore-pending.json').exists())
            self.assertEqual(module.restore_volume.call_args.args[-1], target)
            plan['host'] = 'pve-02'
            with self.assertRaises(SetupError):
                module.restore({}, state, RUN, UID)
            plan['host'] = 'pve-03'
            module.restore({}, state, RUN, UID)
            module.run_backup.assert_called_once_with({}, state, full=True)
            module.confirm.assert_called_once()
            module.verify_source_apps.assert_called_once()
            module.restore_volume.assert_called_once()
            self.assertEqual([c.args[-1] for c in module.switch_volume.call_args_list], [False, True])
            self.assertEqual(database.call_count, 2)
            database.assert_called_with(store, RUN, {}, plan['database'])
            self.assertFalse((state / 'restore-pending.json').exists())
            self.assertEqual(len(list(state.glob('operations/*/restore-complete.json'))), 1)

    ##################################################################################################################################################
    # test_first_fullメソッド
    # 全退避の認証前には復元を始めず、異なる合言葉や認証のない目録は再利用しない。
    ##################################################################################################################################################
    def test_first_full(self):
        import operations
        settings = {'backup': {'key_passphrase': 'fixture'}}
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (state / 'cluster-uid').write_text(UID)
        args = SimpleNamespace(action='restore-verify', run=None)
        log = Mock()
        log.backup.return_value = RUN
        self.enterContext(patch.object(operations, 'run_backup', log.backup))
        self.enterContext(patch.object(operations, 'verify_restore', log.verify))
        operations.dispatch(args, settings, state)
        self.assertEqual([entry[0] for entry in log.mock_calls], ['backup', 'verify'])
        log.backup.assert_called_once_with(settings, state, full=True)
        log.verify.assert_called_once_with(settings, state, RUN)
        path = state / 'operations' / RUN / 'backup-complete.json'
        path.parent.mkdir(parents=True)
        (state / 'latest-full-backup').write_text(RUN)
        plan = dict(run=RUN, full=True, backup_complete=True, cluster_uid=UID, volumes=[dict(key='pvc-test')], complete_volumes=['pvc-test'], settings_sha256='hash')
        plan['vms'] = [dict(vmid=n) for n in (101, 201, 301)]
        plan['records'] = {key: dict(plaintext_sha256='hash') for key in reader.components(plan)}
        path.write_text(json.dumps(plan))
        self.assertIsNone(ops.current_full(settings, state))
        plan['authentication'] = reader.manifest_tag(b'fixture\n', plan)
        path.write_text(json.dumps(plan))
        self.assertEqual(ops.current_full(settings, state, 'hash'), RUN)
        self.assertIsNone(ops.current_full(settings, state, 'changed'))
        self.assertIsNone(ops.current_full({'backup': {'key_passphrase': 'other'}}, state))
        for marker in ('credential_pending', 'restore_pending'):
            interrupted = dict(plan, **{marker: True})
            interrupted['authentication'] = reader.manifest_tag(b'fixture\n', interrupted)
            path.write_text(json.dumps(interrupted))
            self.assertIsNone(ops.current_full(settings, state))
        path.write_text(json.dumps(plan))
        (state / 'cluster-uid').write_text('rebuilt')
        self.assertIsNone(ops.current_full(settings, state))
        log.reset_mock()
        log.backup.side_effect = OSError()
        with self.assertRaises(OSError):
            operations.dispatch(args, settings, state)
        log.verify.assert_not_called()

    ##################################################################################################################################################
    # test_sync_readerメソッド
    # 同期で復旧ツールを配り直し、読み直した各機の記録の相違を拒否する。
    ##################################################################################################################################################
    def test_sync_reader(self):
        from maintenance import recovery_delivery as delivery
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (state / 'cluster-uid').write_text(UID)
        (state / 'latest-full-backup').write_text(RUN)
        info = dict(version='previous', uid=UID, full=RUN, run=RUN)
        target = state / 'reader-target.json'
        target.write_text(json.dumps(dict(run=RUN, info=info, sha256=hashlib.sha256(json.dumps(info).encode()).hexdigest())))
        current = self.enterContext(patch.object(ops, 'current_full', return_value=RUN))
        remote = Mock()
        version = hashlib.sha256(backup_store.reader_program()).hexdigest()
        proof = hashlib.sha256(json.dumps(dict(info, version=version)).encode()).hexdigest()
        actual = dict(info, program=version, version=version, proof=proof)
        for field in (None, 'uid', 'run', 'full', 'version', 'program', 'proof'):
            remote.reset_mock()
            result = Mock(stdout=json.dumps({'reader': dict(actual, **{field: 'bad'}) if field else actual}))
            remote.run.side_effect = [None, None, None, result, result, result]
            if field:
                with self.assertRaises(ValueError):
                    delivery.sync_reader({}, state, remote)
            else:
                delivery.sync_reader({}, state, remote)
                self.assertEqual([item.args[0] for item in remote.run.call_args_list], list(delivery.recovery.HOSTS) * 2)
                self.assertEqual(json.loads(target.read_text())['info']['version'], version)
        current.side_effect = [None, RUN]
        with patch('apps.verify_cluster'), patch('operations.cleanup_operation') as cleanup, patch.object(ops, 'run_backup', return_value=RUN) as backup:
            remote.run.side_effect = [None, None, None] + [Mock(stdout=json.dumps({'reader': actual}))] * 3
            delivery.sync_reader({}, state, remote)
            backup.assert_called_once_with({}, state, full=True)
            cleanup.assert_called_once_with({})
        current.side_effect = None
        (state / 'cluster-uid').write_text('other')
        remote.reset_mock()
        with self.assertRaises(ValueError):
            delivery.sync_reader({}, state, remote)
        remote.run.assert_not_called()

    ##################################################################################################################################################
    # test_degraded_healthメソッド
    # 通常世代が新しくても縮退退避の欠落と期限超過を知らせる。
    ##################################################################################################################################################
    def test_degraded_health(self):
        from maintenance import health_operations as health
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (state / 'latest-backup').write_text(RUN)
        path = state / 'latest-degraded-backup'
        now = health.calendar.timegm(health.time.strptime(RUN[:16], '%Y%m%dT%H%M%SZ'))
        self.enterContext(patch('maintenance.recovery_guest.displaced', return_value=True))
        self.enterContext(patch('maintenance.recovery_delivery.issues', side_effect=TimeoutError))
        self.enterContext(patch.object(health, 'Remote'))
        for value, age, warning in ((None, 0, '記録なし'), ('bad', 0, '世代不正'), (RUN.replace('0102', '1302'), 0, '世代不正'), (RUN, 129600, ''), (RUN, 129601, '36時間')):
            if value:
                path.write_text(value)
            with patch.object(health.time, 'time', return_value=now + age), patch.object(health, 'security_notify') as send:
                with self.assertRaises(TimeoutError):
                    health.check({}, state)
                if warning:
                    self.assertIn(warning, send.call_args.args[-1])
                else:
                    send.assert_not_called()

    ##################################################################################################################################################
    # test_reader_healthメソッド
    # 版と世代、日次とfullの期限を別々に判定する。
    ##################################################################################################################################################
    def test_reader_health(self):
        from maintenance import health_operations as health
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / 'cluster-uid').write_text(UID)
            (state / 'latest-full-backup').write_text(RUN)
            later = RUN.replace('0102', '0109')
            (state / 'latest-backup').write_text(later)
            (state / 'reader-target.json').write_text(json.dumps({'run': later, 'sha256': 'proof'}))
            version = hashlib.sha256(backup_store.reader_program()).hexdigest()
            actual = {'program': version, 'version': version, 'full': RUN, 'run': later, 'proof': 'proof', 'uid': UID}
            now = health.calendar.timegm(health.time.strptime(later[:16], '%Y%m%dT%H%M%SZ'))
            with patch.object(health.time, 'time', return_value=now):
                self.assertIsNone(health.reader_issue(state, actual))
                for field in actual:
                    self.assertIsNotNone(health.reader_issue(state, dict(actual, **{field: 'wrong'})))
                self.assertIsNotNone(health.reader_issue(state, None))
            with patch.object(health.time, 'time', return_value=now + 25 * 3600):
                self.assertEqual(health.reader_issue(state, actual), '全退避期限外')
            with patch.object(health.time, 'time', return_value=now + 37 * 3600):
                self.assertEqual(health.reader_issue(state, actual), '日次期限外')
