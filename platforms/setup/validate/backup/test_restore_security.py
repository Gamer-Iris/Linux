######################################################################################################################################################
# ファイル   : test_restore_security.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""隔離・目録・作業先の境界を検証用データだけで確認する。"""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backup import backup_store as storage, offline_recovery as reader
from backup import recovery_check as guest, restore_applications as restore
from security.ssh_keys import SetupError

RUN = '20270101T000000Z-12345678'


######################################################################################################################################################
# SecurityTestsクラス
# 外部の管理処理は呼ばず、競合と中断を再現する。
######################################################################################################################################################
class SecurityTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_barrierメソッド
    # 操作の前後と例外時のいずれでも禁止印が優先する。
    ##################################################################################################################################################
    def test_barrier(self):
        for before, interrupted in ((True, False), (False, False), (False, True)):
            action = Mock(side_effect=RuntimeError if interrupted else None)
            checks = [OSError()] if before else [None, ValueError()]
            with patch.object(reader, 'check_marks', side_effect=checks), patch.object(reader, 'disconnect', side_effect=SystemExit) as cut:
                with self.assertRaises(SystemExit):
                    reader.guarded({}, action)
                cut.assert_called_once()
                self.assertEqual(action.call_count, int(not before))
        for marker in ('linux-incident-host', 'linux-101-maintenance', 'linux-101-move'):
            with patch.object(reader.os, 'listdir', return_value=[marker]), self.assertRaises(ValueError):
                reader.check_marks({})
        for marker in ('blocked', 'linux-recovery-blocked'):
            with patch.object(reader.os, 'listdir', return_value=[marker]), self.assertRaises(SystemExit):
                exec(reader.MARK_QUERY)

    ##################################################################################################################################################
    # test_raceメソッド
    # 再接続の直後に禁止印が現れると排他を解く前に再隔離する。
    ##################################################################################################################################################
    def test_race(self):
        order = []
        lock = Mock()
        lock.flock.side_effect = lambda *args: order.append('lock')
        marks = Mock(side_effect=[None, OSError()])

        ##############################################################################################################################################
        # isolate 関数
        # 再隔離後は処理を打ち切る。
        ##############################################################################################################################################
        def isolate(job):
            order.append('isolate')
            raise SystemExit()

        with patch.dict(sys.modules, {'fcntl': lock}), patch.object(reader, 'check_marks', marks):
            with patch.object(reader.os, 'open', return_value=3), patch.object(reader.os, 'O_NOFOLLOW', 0, create=True):
                with patch.object(reader.os, 'close', side_effect=lambda fd: order.append('unlock')), patch.object(reader, 'disconnect', isolate):
                    with self.assertRaises(SystemExit):
                        reader.transition({}, order.append, 'connect')
        self.assertEqual(order, ['lock', 'connect', 'isolate', 'unlock'])

    ##################################################################################################################################################
    # test_final_cutメソッド
    # 復元が接続後に途切れても所有機で再切断し、解除との競合も拒否する。
    ##################################################################################################################################################
    def test_final_cut(self):
        from security import incident_isolation as incident
        from security import controller_recovery as control
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(incident, STATE=root, SHARED=root))
        self.enterContext(patch.multiple(control, LOCAL='pve-01', BASE=root, SHARED=root, MAINT=root / 'maintenance'))
        self.enterContext(patch.object(control, 'location', return_value='pve-01'))
        (root / 'cluster-owner').write_text('fixture')
        initial = incident.mark()
        rows = [dict(vmid=vm, node=node, net0='nic,link_down=1', onboot=False) for vm, node in incident.TARGETS]
        lock = Mock(LOCK_EX=2, LOCK_NB=4)
        events = []
        self.enterContext(patch.dict(sys.modules, fcntl=lock))
        self.enterContext(patch.object(incident.os, 'O_NOFOLLOW', 0, create=True))
        self.enterContext(patch.object(incident.os, 'open', return_value=7))
        self.enterContext(patch.object(incident.os, 'close', side_effect=lambda fd: events.append('unlock')))
        self.enterContext(patch.object(incident, 'inspect', side_effect=lambda owner: events.append('read') or rows))
        self.enterContext(patch.object(incident, 'disconnect', side_effect=lambda row: events.append('cut') or row.update(net0='nic,link_down=1', onboot=False)))
        lock.flock.side_effect = lambda *args: events.append('lock')
        with patch.object(reader, 'guarded', side_effect=lambda job, action: action()), self.assertRaises(SystemExit):
            reader.transition({}, Mock(side_effect=lambda: rows[0].update(net0='nic', onboot=True) or sys.exit(1)))
        self.assertTrue(rows[0]['onboot'])
        incident.network_step('cut')
        self.assertEqual(events, ['lock', 'unlock', 'lock', 'read', 'cut', 'read', 'unlock'])
        with self.assertRaisesRegex(ValueError, 'new isolation'):
            incident.network_step('clear', held=[initial])
        held = list(root.glob('linux-incident-*'))
        node = '/nodes/pve-01/qemu/101/'
        row = dict(node='pve-01', digest='fresh', net0='nic,link_down=1')
        with patch.object(incident, 'inspect_one', return_value=row), patch.object(incident, 'api') as api:
            incident.network_step('create', node + 'status/start', held=held)
            incident.network_step('set', node + 'config', '--net0', 'nic', '--digest', 'fresh', held=held)
            api.assert_called_with('set', node + 'config', '--net0', 'nic', '--digest', 'fresh')
            for args in (('--net0', 'other'), ('--onboot', '2'), ('--net1', 'nic')):
                with self.assertRaises(ValueError):
                    incident.network_step('set', node + 'config', '--digest', 'fresh', *args, held=held)
            self.assertEqual(api.call_count, 2)
        for action in ('set', 'create', 'clear'):
            held = list(root.glob('linux-incident-*'))
            lock.flock.side_effect = lambda *args: incident.mark()
            with patch.object(incident, 'api') as api, self.assertRaisesRegex(ValueError, 'new isolation'):
                incident.network_step(action, held=held)
            api.assert_not_called()

    ##################################################################################################################################################
    # test_unconfirmedメソッド
    # 排他を取れない時と所有機の不達時も最初の切断を済ませる。
    ##################################################################################################################################################
    def test_unconfirmed(self):
        from security import incident_isolation as incident
        from security import controller_recovery as control
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(incident, STATE=root, SHARED=root))
        self.enterContext(patch.multiple(control, BASE=root, LOCAL='pve-01'))
        (root / 'cluster-owner').write_text('fixture')
        location = self.enterContext(patch.object(control, 'location', return_value='pve-01'))
        self.enterContext(patch.object(control, 'ssh', return_value=['ssh']))
        lock = Mock(LOCK_EX=2, LOCK_NB=4)
        lock.flock.side_effect = BlockingIOError
        self.enterContext(patch.dict(sys.modules, fcntl=lock))
        self.enterContext(patch.object(incident.os, 'O_NOFOLLOW', 0, create=True))
        self.enterContext(patch.object(incident.os, 'open', return_value=7))
        self.enterContext(patch.object(incident.os, 'close'))
        self.enterContext(patch.object(incident.time, 'monotonic', side_effect=[0, 5]))
        self.enterContext(patch.object(incident.sys.stdin, 'isatty', return_value=True))
        self.enterContext(patch('builtins.input', return_value='ISOLATE'))
        self.enterContext(patch.object(incident.socket, 'gethostname', return_value='pve-01'))
        self.enterContext(patch.object(incident, 'save'))
        self.enterContext(patch.object(incident, 'guest'))
        self.enterContext(patch.object(incident, 'revoke', return_value=True))
        rows = [dict(vmid=vm, node=node, net0='nic', onboot=True) for vm, node in incident.TARGETS]
        self.enterContext(patch.object(incident, 'inspect', return_value=rows))
        cut = self.enterContext(patch.object(incident, 'disconnect'))
        ok = Mock(returncode=0)
        command = self.enterContext(patch.object(incident.subprocess, 'run', side_effect=[ok, ok, OSError(), ok, ok]))
        for node in ('pve-01', 'pve-02'):
            location.return_value = node
            with self.assertRaisesRegex(ValueError, '未確認'):
                incident.isolate('fixture')
            self.assertEqual([call.args[0] for call in cut.call_args_list], rows)
            cut.reset_mock()
            self.assertTrue(incident.blocked())
        lock.flock.assert_called_once()
        self.assertEqual(command.call_args_list[2].args[0][-1], 'network-step')

    ##################################################################################################################################################
    # test_disconnectメソッド
    # 競合で設定が変わっても最新の識別値で全台の切断を照合する。
    ##################################################################################################################################################
    def test_disconnect(self):
        cfg = {n: dict(net0='nic', digest='1', onboot=1) for n in ('101', '201', '301')}

        ##############################################################################################################################################
        # change 関数
        # 初回だけ設定の競合で拒否する。
        ##############################################################################################################################################
        def change(n, *args):
            if n == '201' and cfg[n]['digest'] == '1':
                cfg[n]['digest'] = '2'
                raise OSError()
            self.assertIn(cfg[n]['digest'], args)
            self.assertIn('nic,link_down=1', args)
            cfg[n].update(net0='nic,link_down=1', onboot=0)

        with patch.object(reader, 'worker_config', side_effect=lambda j, n: cfg[n]), patch.object(reader, 'config', side_effect=cfg.get):
            with patch.object(reader, 'identity', return_value=['nic']), patch.object(reader, 'worker', side_effect=change):
                with patch.object(reader, 'call', side_effect=lambda cmd, op, n, *a: change(n, *a)), self.assertRaises(SystemExit):
                    reader.disconnect({'owner': 'fixture', 'identity': ['nic']})
        self.assertTrue(all(c['net0'].endswith('link_down=1') and not c['onboot'] for c in cfg.values()))

    ##################################################################################################################################################
    # test_manifestメソッド
    # full・日次の別世代への差替え、構成物の欠落、目録改変を拒否する。
    ##################################################################################################################################################
    def test_manifest(self):
        for full in (False, True):
            plan = {
                'run': RUN, 'full': full, 'backup_complete': True, 'cluster_uid': 'fixture',
                'volumes': [{'key': 'pvc-test'}], 'complete_volumes': ['pvc-test'], 'settings_sha256': 'hash'
            }
            if full:
                plan['vms'] = [{'vmid': n} for n in (101, 201, 301)]
            plan['records'] = {key: {'plaintext_sha256': 'hash'} for key in reader.components(plan)}
            self.assertEqual(len(plan['records']), 20 if full else 17)
            plan['authentication'] = reader.manifest_tag(b'fixture', plan)
            reader.authenticate(b'fixture', plan, 'fixture', RUN, False)
            for uid, run in (('other', RUN), ('fixture', '20270102T000000Z-12345678')):
                with self.assertRaises(ValueError):
                    reader.authenticate(b'fixture', plan, uid, run, False)
            del plan['records']['config-pve-06']
            with self.assertRaises(ValueError):
                reader.authenticate(b'fixture', plan, 'fixture', RUN, False)
            plan['authentication'] = reader.manifest_tag(b'fixture', plan)
            with self.assertRaises(ValueError):
                reader.authenticate(b'fixture', plan, 'fixture', RUN, False)

    ##################################################################################################################################################
    # test_fixedメソッド
    # 差替え・空き不足・復号失敗時に本番の入力を開始しない。
    ##################################################################################################################################################
    def test_fixed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = storage.Store({}, root, root, read_only=True)
            (root / RUN).mkdir()
            path = store.target(RUN, 'database')
            path.write_bytes(b'fixture')
            record = {'ciphertext_bytes': 7, 'ciphertext_sha256': hashlib.sha256(b'fixture').hexdigest()}
            path.with_suffix('.json').write_text(json.dumps(record))
            store.verified_records = {'database': record}
            store.verified_run = RUN
            with patch.object(store, 'verify_stream') as verify, patch.object(storage.shutil, 'disk_usage') as disk:
                disk.return_value.free = 0
                with self.assertRaises(SetupError):
                    store.restore(RUN, 'database', ['consumer'])
                verify.assert_not_called()
                disk.return_value.free = 2**32
                verify.side_effect = SetupError('invalid')
                with self.assertRaises(SetupError):
                    store.restore(RUN, 'database', ['consumer'])
                self.assertEqual(verify.call_args.args[2], ['cat'])

                ######################################################################################################################################
                # inspect 関数
                # 保管先を入れ替えても固定した入力だけが渡される。
                ######################################################################################################################################
                def inspect(fixed, expected, args, **options):
                    path.write_bytes(b'changed')
                    self.assertEqual(fixed.read_bytes(), b'fixture')

                verify.side_effect = inspect
                store.restore(RUN, 'database', ['consumer'])
                self.assertEqual(verify.call_args.args[2], ['consumer'])
                with self.assertRaises(SetupError):
                    store.restore(RUN, 'database', ['consumer'])
            self.assertFalse(list(root.glob('restore-*')))

    ##################################################################################################################################################
    # test_workspaceメソッド
    # 連続復元時に元データとsnapshotを次のfullへ持ち越さない。
    ##################################################################################################################################################
    def test_workspace(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            for token in ('12345678', 'abcdef01'):
                path = guest.workspace(base, 'recovery-' + RUN.lower() + '-' + token)
                self.assertFalse(path.exists())
                (path / 'original/member').mkdir(parents=True)
                (path / 'fresh').mkdir()
                (path / 'etcd').write_bytes(b'fixture')
                with patch.object(guest, 'ROOT', base), patch.object(guest, 'run', return_value=b'ubuntu-101') as run:
                    with patch.object(guest.sys, 'argv', ['check', 'backup', path.name, '{}']), patch.object(guest, 'Path') as paths:
                        paths.return_value.iterdir.return_value = [paths.return_value]
                        with self.assertRaises(ValueError):
                            guest.main('backup')
                        run.assert_called_once_with('hostname', '-s')
                guest.reclaim(path)
                guest.reclaim(path)
                self.assertFalse(list(base.iterdir()))
            with self.assertRaises(ValueError):
                guest.workspace(base, '../other')

    ##################################################################################################################################################
    # test_dbメソッド
    # 現用DBにSQLを流さず、切替後の構造・行数・権限を確認する。
    ##################################################################################################################################################
    def test_db(self):
        store = Mock()
        with patch('backup.backup_database.catalogue', return_value={'rows': 2}), patch('backup.backup_database.accounts', return_value=['a']):
            restore.restore_logical_database(store, RUN, {}, {'catalogue': {'rows': 2}, 'accounts': ['a']})
            for count, user in ((3, 'a'), (2, 'b')):
                with self.assertRaises(SetupError):
                    restore.restore_logical_database(store, RUN, {}, {'catalogue': {'rows': count}, 'accounts': [user]})
        store.restore.assert_not_called()

    ##################################################################################################################################################
    # test_volumeメソッド
    # PVC切替の途中で中断し、元の内容を残したまま再開する。
    ##################################################################################################################################################
    def test_volume(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'old-data').write_bytes(b'old')
            source = io.BytesIO()
            with tarfile.open(fileobj=source, mode='w') as archive:
                entry = tarfile.TarInfo('new-data')
                entry.size = 3
                archive.addfile(entry, io.BytesIO(b'new'))

            ##########################################################################################################################################
            # execute 関数
            # 実際の切替処理を検証専用フォルダで動かす。
            ##########################################################################################################################################
            def execute(body, expected=0):
                script = restore.VOLUME.replace('mountpoint -q /volume', 'test -d .').replace('/volume', '.')
                script += body.replace('REQUIRED_BYTES', '1')
                result = subprocess.run(['bash', '-ec', script.replace('STAGE_PATH', '.stage')], cwd=root, input=source.getvalue(), capture_output=True)
                self.assertEqual(result.returncode, expected, result.stderr)

            execute(restore.PREPARE.replace('REQUIRED_BYTES', '9000000000000000000'), 1)
            self.assertEqual((root / 'old-data').read_bytes(), b'old')
            execute(restore.PREPARE)
            self.assertEqual((root / 'old-data').read_bytes(), b'old')
            execute(restore.PROMOTE.replace('touch "$stage/saved"', 'exit 91'), 91)
            self.assertEqual((root / '.stage/old/old-data').read_bytes(), b'old')
            execute(restore.PROMOTE)
            execute(restore.PROMOTE)
            self.assertEqual((root / 'new-data').read_bytes(), b'new')
            self.assertTrue((root / '.stage/old/old-data').is_file())
            execute(restore.DISCARD)
            self.assertEqual(list(root.iterdir()), [root / 'new-data'])

    ##################################################################################################################################################
    # test_resource_authenticationメソッド
    # 隣接記録だけが一致する資源は展開しない。
    ##################################################################################################################################################
    def test_resource_authentication(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = storage.Store({}, root, root, read_only=True)
            (root / RUN).mkdir()
            name = 'resources-minecraft-server1'
            path = store.target(RUN, name)
            path.write_bytes(b'other')
            record = dict(ciphertext_bytes=5, ciphertext_sha256=hashlib.sha256(b'other').hexdigest())
            path.with_suffix('.json').write_text(json.dumps(record))
            with patch.object(store, 'verify_stream') as verify:
                with self.assertRaises(SetupError):
                    store.restore(RUN, name, ['consumer'])
                verify.assert_not_called()


