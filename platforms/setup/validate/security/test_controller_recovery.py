######################################################################################################################################################
# ファイル   : test_controller_recovery.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""PVE、Ceph、ゲストを模擬して復旧の境界を調べる。"""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from maintenance import recovery_guest as guest
from security import controller_recovery as recovery
from security import incident_isolation as incident


######################################################################################################################################################
# RecoveryTestsクラス
# 隔離中は実サーバーへ接続せず停止世代と移設記録を検査する。
######################################################################################################################################################
class RecoveryTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 操作先を試験専用の空フォルダと模擬APIに限定する。
    ##################################################################################################################################################
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name)
        self.enterContext(patch.multiple(recovery, SHARED=root, NODES=root, MAINT=root / 'maintenance', MOVE=root / 'move', BOOT_ID=root / 'boot', BLOCKED=root / 'notice'))
        self.enterContext(patch.multiple(incident, STATE=root, SHARED=root))
        self.enterContext(patch.object(recovery.os, 'sync', create=True))
        self.enterContext(patch.object(recovery.subprocess, 'run', side_effect=AssertionError('external call')))
        self.api = self.enterContext(patch.object(incident, 'api', return_value=[]))
        self.enterContext(patch.object(incident, 'network_step', side_effect=self.network_step))
        self.guest = self.enterContext(patch.object(incident, 'guest'))
        self.prompt = self.enterContext(patch('builtins.input'))
        self.data = {'owner': 'fixture', 'fsid': 'test', 'machine': 'host', 'vms': {'101': {'net0': 'abc', 'smbios1': 'uuid=' + 'a' * 36}}}
        self.conf = dict(self.data['vms']['101'], onboot=1, digest='initial')
        self.state = dict(owner='fixture', action='move', fsid='test', node='pve-02', stage='away', machine='host', generation='a' * 32, approved='FENCED')
        self.sample = dict(peak=6 * recovery.GIB, extra=0, free=28 * recovery.GIB, total=58 * recovery.GIB, cores=12, busy=6, extra_cpu=2, worker=24 * recovery.GIB, extra_ram=8 * recovery.GIB)
        recovery.BOOT_ID.write_text('boot')

    ##################################################################################################################################################
    # network_stepメソッド
    # 排他内の操作を模擬したAPIへ渡す。
    ##################################################################################################################################################
    def network_step(self, action, path='', *args, held=(), maintenance=False):
        if action == 'clear':
            for entry in held:
                entry.unlink()
            return
        return incident.api(action, path, *args)

    ##################################################################################################################################################
    # test_startメソッド
    # 成功・応答不明とも先に記録し、同じ承認での再送を拒む。
    ##################################################################################################################################################
    def test_start(self):
        with patch.object(recovery, 'members', return_value=set(recovery.HOSTS)), patch.object(recovery, 'stopped', return_value=self.conf), patch.object(recovery, 'task') as task, patch.object(recovery, 'verify'):
            self.prompt.return_value = 'NO'
            with self.assertRaisesRegex(ValueError, 'approval'):
                recovery.once(self.data, self.conf)
            task.assert_not_called()
            self.prompt.return_value = 'START'
            task.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                recovery.once(self.data, self.conf)
            with self.assertRaisesRegex(ValueError, 'approval'):
                recovery.once(self.data, self.conf)
            task.assert_called_once()
            self.api.return_value = [dict(upid='second', type='qmstart', status='OK', id=101)]
            task.side_effect = None
            recovery.once(self.data, self.conf)
            self.assertEqual(task.call_count, 2)
            self.assertTrue(list(self.root.glob('*-started.json')))
            recovery.MAINT.touch()
            with self.assertRaises(ValueError):
                recovery.permitted()

    ##################################################################################################################################################
    # test_retryメソッド
    # 起動エラーと応答欠落は照合と新しい承認の後だけ再送する。
    ##################################################################################################################################################
    def test_retry(self):
        node = 'pve-01'
        upid = 'UPID:pve-01:1:2:3:qmstart:101:root@pam:'
        row = dict(status='stopped', exitstatus='ERROR')
        self.enterContext(patch.object(recovery, 'members', return_value=set(recovery.HOSTS)))
        self.enterContext(patch.object(recovery, 'stopped', return_value=self.conf))
        self.enterContext(patch.object(recovery, 'status', return_value='stopped'))
        archive = self.enterContext(patch.object(recovery, 'history', return_value=[]))
        self.prompt.return_value = 'START'
        self.api.side_effect = [upid, row]
        with self.assertRaisesRegex(ValueError, 'PVE task'):
            recovery.start(self.data)
        path = next(self.root.glob('start-*'))
        receipt = json.loads(path.read_text())
        self.assertEqual(receipt['upid'], upid)
        archive.return_value = [dict(upid=upid, type='qmstart', status='ERROR', id=101, starttime=receipt['requested'] // 1000000000)]
        self.prompt.reset_mock()
        self.prompt.return_value = 'RETRY'
        self.api.side_effect = None
        self.api.return_value = dict(status='running')
        with self.assertRaisesRegex(ValueError, 'in progress'):
            recovery.start(self.data)
        self.prompt.assert_not_called()
        self.api.return_value = dict(row, exitstatus='OK')
        with self.assertRaisesRegex(ValueError, 'conflict'):
            recovery.start(self.data)
        self.api.side_effect = [row, row, TimeoutError]
        with self.assertRaises(TimeoutError):
            recovery.start(self.data)
        self.assertEqual(json.loads(path.read_text())['approved'], 'RETRY')
        self.assertIsNone(json.loads(path.read_text())['upid'])
        self.api.side_effect = [upid.replace(':1:', ':4:'), dict(row, exitstatus='OK')]
        recovery.start(self.data)
        self.assertEqual(json.loads(path.read_text())['stage'], 'started')
        self.assertEqual(len(list(self.root.glob('*-consumed.json'))), 3)
        self.assertEqual(len([c for c in self.api.call_args_list if c.args[0] == 'create']), 3)
        with self.assertRaisesRegex(ValueError, 'start history missing'):
            self.api.side_effect = [dict(row, exitstatus='OK')]
            recovery.start(self.data)
        self.guest.assert_called_once_with(node, 101, 'verify')

    ##################################################################################################################################################
    # test_startedメソッド
    # 起動済みの再開では実行中の要求や他機の利用を拒否し、確認だけを続ける。
    ##################################################################################################################################################
    def test_started(self):
        self.prompt.return_value = 'START'
        self.enterContext(patch.object(recovery, 'members', return_value=set(recovery.HOSTS)))
        self.enterContext(patch.object(recovery, 'stopped', return_value=self.conf))
        self.enterContext(patch.object(recovery, 'storage'))
        self.enterContext(patch.object(recovery, 'location', return_value='pve-01'))
        self.enterContext(patch.object(recovery, 'config', return_value=self.conf))
        self.enterContext(patch.object(incident, 'inspect_one', return_value=dict(node='pve-01', digest='initial')))
        task = self.enterContext(patch.object(recovery, 'task', side_effect=TimeoutError))
        with self.assertRaises(TimeoutError):
            recovery.once(self.data, self.conf)
        receipt = json.loads(next(self.root.glob('start-*')).read_text())
        self.api.return_value = ['active']
        with self.assertRaisesRegex(ValueError, 'active tasks'):
            recovery.start(self.data)
        active = [[], dict(status='running')] * 2
        watchers = self.enterContext(patch.object(recovery, 'watchers', side_effect=ValueError('RBD owner')))
        self.api.side_effect = active
        with self.assertRaisesRegex(ValueError, 'RBD owner'):
            recovery.start(self.data)
        watchers.side_effect = None
        last = dict(upid='recovered', type='qmstart', id=101, status='OK', starttime=receipt['time'] // 1000000000)
        self.api.side_effect = active + [[last]]
        recovery.start(self.data)
        watchers.assert_called_with(self.data, 'pve-01')
        self.guest.assert_called_once_with('pve-01', 101, 'verify')
        task.assert_called_once()
        self.prompt.assert_called_once()

    ##################################################################################################################################################
    # test_moveメソッド
    # 不足・同点と移動直後の中断を模擬し、原本の複製と再発行を防ぐ。
    ##################################################################################################################################################
    def test_move(self):
        self.assertEqual(recovery.choose({'pve-03': self.sample, 'pve-02': self.sample}), 'pve-02')
        for bad in (dict(self.sample, busy=11), dict(self.sample, free=2), dict(self.sample, total=36 * recovery.GIB)):
            with self.assertRaisesRegex(ValueError, 'capacity'):
                recovery.choose({'pve-03': bad})
        src = self.root / 'pve-01/qemu-server/101.conf'
        dest = self.root / 'pve-02/qemu-server/101.conf'
        for path in (src, dest):
            path.parent.mkdir(parents=True)
        src.write_bytes(('#linux-setup-fixture\nname: ubuntu-101\nonboot: 1\nnet0: abc\nide2: cd\nscsi0: disk\nsmbios1: uuid=' + 'a' * 36 + '\n').encode())
        self.prompt.return_value = 'FENCED'
        with patch.object(recovery, 'members'), patch.object(recovery, 'workers') as workers, patch.object(recovery, 'peer') as peer, patch.object(recovery, 'stopped', side_effect=TimeoutError), patch.object(recovery, 'task') as task:
            peer.side_effect = lambda host, action: self.sample if action == 'measure' else ['pve-01', self.data]
            with self.assertRaises(TimeoutError):
                recovery.relocate(self.data)
            self.assertFalse(src.exists())
            self.assertIn('onboot: 0', dest.read_text())
            workers.assert_called_once_with(self.data, 'hold')
            self.assertEqual(json.loads(recovery.MOVE.read_text())['stage'], 'moved')
            src.touch()
            with self.assertRaisesRegex(ValueError, 'definition'):
                recovery.relocate(self.data)
            src.unlink()
            with self.assertRaises(TimeoutError):
                recovery.relocate(self.data)
            self.assertEqual(self.prompt.call_count, 1)
            with self.assertRaises(ValueError):
                recovery.return_home(self.data)
            task.assert_not_called()

    ##################################################################################################################################################
    # test_quorumメソッド
    # 復電した旧機の定義残存・票不足・隔離を排除する。
    ##################################################################################################################################################
    def test_quorum(self):
        self.api.return_value = [dict(type='cluster', quorate=1)] + [dict(type='node', name=n, online=n != 'pve-01') for n in recovery.HOSTS]
        with patch.object(recovery, 'run', return_value='Expected votes: 3\nTotal votes: 2\nQuorum: 2'):
            self.assertEqual(recovery.members(True), {'pve-02', 'pve-03'})
            with self.assertRaisesRegex(ValueError, 'online'):
                recovery.members(False)
            self.api.return_value[0]['quorate'] = 0
            with self.assertRaisesRegex(ValueError, 'quorum'):
                recovery.members(True)
        with patch.object(recovery, 'members'), patch.object(recovery, 'LOCAL', 'pve-01'), patch.object(recovery, 'run', return_value='active'):
            for node in ('pve-02', 'pve-01'):
                path = self.root / node / 'qemu-server/101.conf'
                path.parent.mkdir(parents=True)
                path.touch()
                if node == 'pve-02':
                    self.assertEqual(recovery.helper(self.data, 'home-check'), [node, self.data])
                else:
                    with self.assertRaises(ValueError):
                        recovery.helper(self.data, 'home-check')
        incident.mark()
        with self.assertRaises(ValueError):
            recovery.permitted()

    ##################################################################################################################################################
    # test_returnメソッド
    # 元の機器への停止移行と検査後の通常起動・全退避を順に確かめる。
    ##################################################################################################################################################
    def test_return(self):
        recovery.record(self.state, 'away')
        away = dict(self.conf, onboot=0, smbios1=self.conf['smbios1'] + ',product=LinuxRecovery')
        closed = dict(self.conf, onboot=0, net0='abc,link_down=1')
        with patch.object(recovery, 'members'), patch.object(recovery, 'storage'), patch.object(recovery, 'peer', side_effect=[True, ['pve-02', self.data]]), patch.object(incident, 'inspect_one', return_value={'node': 'pve-01'}), patch.object(recovery, 'workers'), patch.object(recovery, 'config', side_effect=[closed, self.conf]), patch.object(recovery, 'task') as task, patch.object(recovery, 'verify'), patch.object(recovery, 'stopped') as stopped:
            self.enterContext(patch.object(recovery, 'location', side_effect=['pve-02', 'pve-01', 'pve-01']))
            self.enterContext(patch.object(recovery, 'status', return_value='running'))
            self.enterContext(patch.object(recovery, 'running', return_value=away))
            stopped.side_effect = [away, closed, closed]
            recovery.return_home(self.data)
            self.assertEqual([c.args[:2] for c in task.call_args_list], [('pve-02', 'status/shutdown'), ('pve-02', 'migrate'), ('pve-01', 'status/start')])
            self.assertEqual(self.api.call_args.args[-2:], ('--onboot', '1'))
            self.guest.assert_called_with('pve-01', 101, 'backup')
            self.assertFalse(recovery.MOVE.exists())

    ##################################################################################################################################################
    # test_reconnectメソッド
    # 誤操作の復帰は管理側から順に戻し、別世代の隔離があれば打ち切る。
    ##################################################################################################################################################
    def test_reconnect(self):
        incident.mark()
        with self.assertRaisesRegex(ValueError, 'isolation'):
            recovery.permitted()
        self.prompt.return_value = 'RECONNECT'
        control = Mock(MOVE=recovery.MOVE, MAINT=recovery.MAINT)
        control.plan.return_value = {'vms': {str(vm): {'net0': 'abc'} for vm, _ in incident.TARGETS}}
        rows = [dict(node=node, digest='original', net0='abc,link_down=1', onboot=False) for _, node in incident.TARGETS]
        with patch.object(incident, 'inspect_one', side_effect=rows + rows + [dict(r, net0='abc') for r in rows]):
            incident.reconnect('fixture', control)
        self.assertEqual([c.args[1].split('/')[-2] for c in self.api.call_args_list[:3]], ['101', '201', '301'])
        self.assertFalse(incident.blocked())
        control.clear_blocks.assert_called_once()
        incident.mark()
        self.api.reset_mock()
        control.peer.side_effect = lambda *args: (self.root / 'linux-incident-new').touch()
        with patch.object(incident, 'inspect_one', side_effect=rows + rows):
            with self.assertRaisesRegex(ValueError, 'new isolation'):
                incident.reconnect('fixture', control)
        self.api.assert_not_called()
        self.assertTrue(incident.blocked())

    ##################################################################################################################################################
    # test_before_guestsメソッド
    # 同期を待ってから隔離未達の機器で自動起動を止める。
    ##################################################################################################################################################
    def test_before_guests(self):
        src = self.root / 'pve-01/qemu-server/101.conf'
        src.parent.mkdir(parents=True)
        src.touch()
        self.api.side_effect = [[dict(type='cluster', quorate=i)] for i in (0, 1, 1)]
        with patch.object(recovery, 'LOCAL', 'pve-01'), patch.object(recovery.time, 'sleep') as sleep, patch.object(incident, 'disconnect') as cut:
            recovery.before_guests(self.data)
            sleep.assert_called_once()
            cut.assert_not_called()
            incident.mark()
            original = dict(node='pve-01', onboot=True, net0='abc')
            closed = dict(original, onboot=False, net0='abc,link_down=1')
            with patch.object(incident, 'inspect_one', side_effect=[original, closed]):
                recovery.before_guests(self.data)
            cut.assert_called_once_with(original)

    ##################################################################################################################################################
    # test_release_onceメソッド
    # 旧機不在で停止した101は新たな隔離がなくても重ねて起動しない。
    ##################################################################################################################################################
    def test_release_once(self):
        held = {incident.mark()}
        self.api.return_value = {'status': 'stopped'}
        closed = dict(self.conf, onboot=False, net0='abc,link_down=1')
        with patch.object(recovery, 'stopped', return_value=closed), patch.object(recovery, 'config', return_value=closed), patch.object(recovery, 'task') as task:
            self.assertTrue(recovery.reconnect_start(self.data, 'pve-01', held))
            with self.assertRaises(FileExistsError):
                recovery.reconnect_start(self.data, 'pve-01', held)
            task.assert_called_once()
            (self.root / 'linux-incident-second').touch()
            with self.assertRaisesRegex(ValueError, 'new isolation'):
                recovery.permitted(held)

    ##################################################################################################################################################
    # test_watchersメソッド
    # 共有ディスクの利用者が一つでも残る間は停止扱いにしない。
    ##################################################################################################################################################
    def test_watchers(self):
        self.data.update(pool='pool', fs='fs')
        self.data['vms']['101'].update(scsi0='pool:vm-101-disk-0', ide2='pool:vm-101-cloudinit')
        answers = ['', 'yes', 'active', '{"watchers":[]}', '{"watchers":[{}]}']
        with patch.object(recovery, 'members'), patch.object(recovery, 'storage'), patch.object(recovery, 'io_check'), patch.object(recovery, 'run', side_effect=answers):
            with self.assertRaisesRegex(ValueError, 'watchers'):
                recovery.probe(self.data, True)

    ##################################################################################################################################################
    # test_moved_bootメソッド
    # 事前照合後に一度だけ定義を移し、管理通信から復帰する。
    ##################################################################################################################################################
    def test_moved_boot(self):
        src = self.root / 'pve-01/qemu-server/101.conf'
        dest = self.root / 'pve-02/qemu-server/101.conf'
        for path in (src, dest):
            path.parent.mkdir(parents=True)
        src.write_bytes(('#linux-setup-fixture\nname: ubuntu-101\nonboot: 1\nnet0: abc\nide2: cd\nscsi0: disk\nsmbios1: uuid=' + 'a' * 36 + '\n').encode())
        self.prompt.return_value = 'FENCED'
        initial = dict(self.conf, onboot=0)
        closed = dict(initial, net0='abc,link_down=1', smbios1=self.conf['smbios1'] + ',product=LinuxRecovery')
        with patch.object(recovery, 'members'), patch.object(recovery, 'workers'), patch.object(recovery, 'peer') as peer, patch.object(recovery, 'stopped', side_effect=[initial, closed]), patch.object(recovery, 'task') as task, patch.object(recovery, 'config', return_value=closed), patch.object(incident, 'inspect_one', return_value={'node': 'pve-02'}):
            peer.side_effect = lambda host, action: self.sample if action == 'measure' else ['pve-01', self.data]
            recovery.relocate(self.data)
            self.assertFalse(src.exists())
            self.assertTrue(dest.is_file())
            self.assertEqual(json.loads(recovery.MOVE.read_text())['stage'], 'away')
            task.assert_called_once_with('pve-02', 'status/start', journal=json.loads(recovery.MOVE.read_text()))
            self.assertEqual([c.args[2] for c in self.guest.call_args_list], ['hold', 'verify', 'activate'])
            writes = [c.args for c in self.api.call_args_list if c.args[0] != 'get']
            self.assertEqual(writes[-1][-2:], ('--net0', 'abc'))
            self.assertEqual(self.api.call_args.args, ('get', '/cluster/resources', '--type', 'vm'))

    ##################################################################################################################################################
    # test_gateメソッド
    # 保留理由の通知、縮退運用、復帰後の自動解除を確かめる。
    ##################################################################################################################################################
    def test_gate(self):
        with patch.object(guest, 'PRODUCT', self.root / 'dmi'), patch.object(guest, 'HOLD', self.root / 'hold'), patch('core.automation_runtime.load_settings', return_value={}), patch('maintenance.health_operations.security_notify') as notify:
            guest.PRODUCT.write_text('LinuxRecovery')
            with self.assertRaises(SystemExit):
                guest.gate('health')
            guest.HOLD.write_text('active')
            self.enterContext(patch.object(guest, 'DEGRADED', self.root / 'degraded.py'))
            guest.DEGRADED.touch()
            for name in guest.CONTINUE:
                guest.gate(name)
            guest.DEGRADED.unlink()
            for name in ('update', 'publish', 'backup', 'teardown'):
                with self.assertRaises(SystemExit):
                    guest.gate(name)
            self.assertEqual(notify.call_count, 5)
            guest.HOLD.unlink()
            guest.PRODUCT.unlink()
            guest.gate('update')

    ##################################################################################################################################################
    # test_two_hostsメソッド
    # 片方の物理機が停止中は残る二票だけで起動照合を行う。
    ##################################################################################################################################################
    def test_two_hosts(self):
        self.api.return_value = [dict(type='cluster', quorate=1)] + [dict(type='node', name=n, online=n != 'pve-02') for n in recovery.HOSTS]
        with patch.object(recovery, 'run', return_value='Expected votes: 3\nTotal votes: 2\nQuorum: 2'):
            self.assertEqual(recovery.members(None), {'pve-01', 'pve-03'})
            self.api.return_value[-1]['online'] = 0
            with self.assertRaisesRegex(ValueError, 'quorum'):
                recovery.members(None)
        self.api.return_value = []
        self.prompt.return_value = 'START'
        with patch.object(recovery, 'members', return_value={'pve-01', 'pve-03'}), patch.object(recovery, 'stopped', return_value=self.conf) as check, patch.object(recovery, 'task'):
            recovery.once(self.data, self.conf)
            check.assert_called_once_with(self.data, 'pve-01', None)
            self.guest.assert_called_once_with('pve-01', 101, 'verify-pve-02')

    ##################################################################################################################################################
    # test_ceph_warningsメソッド
    # Cephの警告、別機器上の二重化、破損と容量異常を区別する。
    ##################################################################################################################################################
    def test_ceph_warnings(self):
        expected = set(recovery.HOSTS[:2])
        data = dict(self.data, pool='pool', fs='fs')
        health = dict(status='HEALTH_WARN', checks={'PG_NOT_SCRUBBED': {}, 'RECENT_CRASH': {}, 'PG_DEGRADED': {}})
        summary = dict(fsid='test', quorum_names=sorted(expected), health=health)
        fs = dict(mdsmap=dict(info={'one': dict(state='up:active', name='pve-01')}))
        tree = [dict(type='host', name=n, children=[j]) for j, n in enumerate(recovery.HOSTS)]
        tree.extend(dict(type='osd', id=j, status='up' if j < 2 else 'down') for j in range(3))
        names = ('pool', 'fs_data', 'fs_metadata')
        pools = [dict(type=1, pool=j, pool_name=n, size=3, min_size=2, pg_num=1) for j, n in enumerate(names)]
        df = dict(pools=[dict(name=n, stats=dict(max_avail=5 * recovery.GIB)) for n in names])
        stats = dict(num_objects_unfound=0, num_objects_missing_on_primary=0, num_objects_degraded=2, num_objects=2)
        pgs = [dict(pgid=str(j) + '.0', state='active+undersized+degraded', acting=[0, 1], stat_sum=stats) for j in range(3)]

        ##############################################################################################################################################
        # check 関数
        # 各コマンドの結果を試験ごとに組み立てる。
        ##############################################################################################################################################
        def check():
            dump = dict(pools=pools, flags='sortbitwise', osds=[dict(osd=j, up=int(j < 2), state=['exists']) for j in range(3)])
            info = dict(last_complete='v1', last_update='v1', last_backfill='MAX')
            detail = dict(acting=[0, 1], state='active+undersized+degraded', info=info, peer_info=[dict(info, peer='1')])
            answers = [json.dumps(row) for row in (summary, fs, dump, health, dict(nodes=tree), df, dict(pg_stats=pgs), detail, detail, detail)]
            with patch.object(recovery, 'run', side_effect=answers), patch.object(recovery, 'io_check') as probe:
                recovery.storage(data, expected)
                self.assertEqual(probe.call_count, 3)

        check()
        with patch.dict(health['checks'], {'UNKNOWN': {}, 'TOO_MANY_PGS': {}, 'DAEMON_OLD_VERSION': {}}):
            with patch('sys.stderr') as output:
                check()
            self.assertIn('UNKNOWN', str(output.write.call_args_list))
            names = recovery.ceph_warnings(health, dict(flags='sortbitwise', osds=[]))
            self.assertEqual(names, set(health['checks']))
            with patch.object(recovery, 'REVIEWED', names):
                self.prompt.return_value = 'NO'
                with self.assertRaisesRegex(ValueError, 'warning approval'):
                    recovery.approve_warnings()
                self.prompt.return_value = 'CEPH'
                recovery.approve_warnings()
            with patch.object(recovery, 'REVIEWED', set()), self.assertRaisesRegex(ValueError, 'changed'):
                check()
        for warning in ('OSD_NEARFULL', 'SLOW_OPS', 'PG_DAMAGED', 'OSDMAP_FLAGS', 'OSD_SCRUB_ERRORS', 'POOL_FULL', 'PG_AVAILABILITY', 'BLUESTORE_SLOW_OP_ALERT'):
            with patch.dict(health['checks'], {warning: {}}), self.assertRaisesRegex(ValueError, 'unsafe'):
                check()
        for change in (dict(acting=[0, 0]), dict(acting=[0, 2]), dict(state='active+inconsistent'), dict(state='peering')):
            with patch.dict(pgs[-1], change), self.assertRaises(ValueError):
                check()
        with patch.dict(pools[-1], pool=0), self.assertRaisesRegex(ValueError, 'duplicate pool'):
            check()
        pgs.pop()
        with self.assertRaisesRegex(ValueError, 'count'):
            check()

    ##################################################################################################################################################
    # test_transfer_resumeメソッド
    # 設定移動前後のどちらで止まっても同じ世代を継続する。
    ##################################################################################################################################################
    def test_transfer_resume(self):
        src = self.root / 'pve-01/qemu-server/101.conf'
        dest = self.root / 'pve-02/qemu-server/101.conf'
        for path in (src, dest):
            path.parent.mkdir(parents=True)
        src.write_bytes(('#linux-setup-fixture\nname: ubuntu-101\nonboot: 0\nnet0: abc\nide2: cd\nscsi0: disk\nsmbios1: uuid=' + 'a' * 36 + '\n').encode())
        recovery.record(self.state, 'moving')
        with patch.object(recovery, 'members'), patch.object(recovery, 'peer') as peer, patch.object(recovery, 'workers'), patch.object(recovery, 'stopped', return_value=dict(self.conf, onboot=0)), patch.object(recovery, 'boot') as boot:
            peer.side_effect = lambda host, action: self.sample if action == 'measure' else ['pve-01', self.data]
            recovery.relocate(self.data)
            self.assertTrue(dest.is_file())
            recovery.record(self.state, 'moving')
            with patch.object(recovery, 'transfer') as transfer:
                recovery.relocate(self.data)
                transfer.assert_not_called()
            self.assertEqual(boot.call_count, 2)
            self.prompt.assert_not_called()

    ##################################################################################################################################################
    # test_start_resumeメソッド
    # 既に起動した時と結果不明の時に要求を重ねない。
    ##################################################################################################################################################
    def test_start_resume(self):
        upid = 'UPID:pve-02:1:2:3:qmstart:101:root@pam:'
        state = dict(self.state, stage='starting', upid=upid)
        closed = dict(self.conf, onboot=0, net0='abc,link_down=1', smbios1=self.conf['smbios1'] + ',product=LinuxRecovery')
        active = dict(closed, net0='abc')
        self.enterContext(patch.object(recovery, 'members'))
        self.enterContext(patch.object(recovery, 'location', return_value='pve-02'))
        self.enterContext(patch.object(recovery, 'finish'))
        self.enterContext(patch.object(recovery, 'config', return_value=active))
        self.enterContext(patch.object(recovery, 'stopped', return_value=closed))
        task = self.enterContext(patch.object(recovery, 'task'))
        self.enterContext(patch.object(recovery, 'peer', return_value=self.sample))
        self.api.return_value = dict(status='stopped', exitstatus='OK')
        with patch.object(recovery, 'status', return_value='running'), patch.object(recovery, 'running', return_value=active):
            recovery.record(state, 'starting')
            recovery.relocate(self.data)
            self.assertEqual(json.loads(recovery.MOVE.read_text())['stage'], 'online')
            task.assert_not_called()
            self.prompt.assert_not_called()
        with patch.object(recovery, 'status', return_value='stopped'):
            recovery.record(state, 'starting')
            with self.assertRaisesRegex(ValueError, 'conflicts'):
                recovery.relocate(self.data)
            task.assert_not_called()
            self.api.return_value = []
            recovery.record(dict(state, upid=None), 'starting')
            self.prompt.return_value = 'NO'
            with self.assertRaisesRegex(ValueError, 'approval'):
                recovery.relocate(self.data)
            task.assert_not_called()
            self.prompt.reset_mock()
            self.prompt.return_value = 'RESUME'
            with patch.object(recovery, 'REVIEWED', {'TOO_MANY_PGS'}):
                recovery.relocate(self.data)
            self.prompt.assert_called_once()
            task.assert_called_once()

    ##################################################################################################################################################
    # test_return_resumeメソッド
    # 停止移行の完了後に中断しても元の移設先へ要求を送らない。
    ##################################################################################################################################################
    def test_return_resume(self):
        recovery.record(self.state, 'returning')
        with patch.object(recovery, 'members'), patch.object(recovery, 'workers'), patch.object(recovery, 'storage'), patch.object(recovery, 'peer', return_value=True), patch.object(recovery, 'location', return_value='pve-01'), patch.object(recovery, 'task') as task, patch.object(recovery, 'boot') as boot:
            recovery.return_home(self.data)
            boot.assert_called_once_with(self.data, self.state, 'pve-01', False)
            task.assert_not_called()
            self.prompt.assert_not_called()

    ##################################################################################################################################################
    # test_away_restartメソッド
    # 縮退中の停止は再承認後に同じ場所で一度だけ起動する。
    ##################################################################################################################################################
    def test_away_restart(self):
        node = 'pve-03'
        recovery.record(dict(self.state, node=node), 'away')
        away = dict(self.conf, onboot=0, smbios1=self.conf['smbios1'] + ',product=LinuxRecovery')
        closed = dict(away, net0='abc,link_down=1')
        self.enterContext(patch.object(recovery, 'members'))
        self.enterContext(patch.object(recovery, 'workers'))
        self.enterContext(patch.object(recovery, 'location', return_value=node))
        self.enterContext(patch.object(recovery, 'config', return_value=closed))
        self.enterContext(patch.object(incident, 'inspect_one', return_value=dict(node=node)))
        self.enterContext(patch.object(recovery, 'clear_blocks'))
        peer = self.enterContext(patch.object(recovery, 'peer', return_value=dict(self.sample, free=1)))
        actual = self.enterContext(patch.object(recovery, 'status', return_value='stopped'))
        stopped = self.enterContext(patch.object(recovery, 'stopped', return_value=away))
        task = self.enterContext(patch.object(recovery, 'task'))
        for mark in (recovery.MAINT, self.root / 'linux-101-stop', self.root / 'linux-incident-test'):
            mark.touch()
            for operation in (recovery.relocate, recovery.return_home):
                with self.assertRaises(ValueError):
                    operation(self.data)
            mark.unlink()
        self.prompt.assert_not_called()
        self.prompt.return_value = 'NO'
        with self.assertRaisesRegex(ValueError, 'approval'):
            recovery.relocate(self.data)
        self.prompt.return_value = 'FENCED'
        with self.assertRaisesRegex(ValueError, 'capacity'):
            recovery.relocate(self.data)
        task.assert_not_called()
        self.assertEqual(json.loads(recovery.MOVE.read_text())['stage'], 'away')
        peer.return_value = self.sample
        stopped.side_effect = [away, away, away, closed]
        recovery.relocate(self.data)
        peer.assert_called_with(node, 'measure')
        self.assertEqual(json.loads(recovery.MOVE.read_text())['stage'], 'away')
        actual.return_value = 'running'
        with patch.object(recovery, 'running', return_value=away):
            recovery.relocate(self.data)
        task.assert_called_once()
        self.assertEqual(task.call_args.args, (node, 'status/start'))
        self.assertEqual(self.guest.call_args.args, (node, 101, 'activate'))

    ##################################################################################################################################################
    # test_away_returnメソッド
    # 修理後は停止した移設先で起動せず、01でだけ起動する。
    ##################################################################################################################################################
    def test_away_return(self):
        recovery.record(self.state, 'away')
        away = dict(self.conf, onboot=0, smbios1=self.conf['smbios1'] + ',product=LinuxRecovery')
        closed = dict(self.conf, onboot=0, net0='abc,link_down=1')
        self.enterContext(patch.object(recovery, 'members'))
        self.enterContext(patch.object(recovery, 'workers'))
        self.enterContext(patch.object(recovery, 'storage'))
        self.enterContext(patch.object(recovery, 'status', return_value='stopped'))
        self.enterContext(patch.object(recovery, 'config', return_value=closed))
        self.enterContext(patch.object(recovery, 'peer', side_effect=[['pve-02', self.data], True, ['pve-02', self.data]]))
        self.enterContext(patch.object(recovery, 'location', side_effect=['pve-02', 'pve-02', 'pve-01', 'pve-01']))
        self.enterContext(patch.object(recovery, 'stopped', side_effect=[away, away, away, closed, closed]))
        self.enterContext(patch.object(recovery, 'finish'))
        self.prompt.return_value = 'RETURN'
        with patch.object(recovery, 'task') as task:
            recovery.return_home(self.data)
        self.assertEqual([c.args[:2] for c in task.call_args_list], [('pve-02', 'migrate'), ('pve-01', 'status/start')])
        self.prompt.assert_called_once()
        self.assertEqual(json.loads(recovery.MOVE.read_text())['stage'], 'home')

    ##################################################################################################################################################
    # test_clear_blockメソッド
    # 保守解除で各機を確認し、起動抑止が原因の失敗だけを解除する。
    ##################################################################################################################################################
    def test_clear_block(self):
        recovery.BLOCKED.touch()
        recovery.MAINT.write_text(json.dumps(dict(owner='fixture')))
        with self.assertRaisesRegex(ValueError, 'maintenance'):
            recovery.clear_block(self.data)
        self.enterContext(patch.object(recovery, 'members'))
        self.enterContext(patch.object(recovery, 'verify'))
        self.enterContext(patch.object(incident, 'inspect_one', return_value=dict(self.conf, node='pve-01')))
        self.enterContext(patch.object(recovery, 'config', return_value=self.conf))
        with patch.object(recovery, 'announce') as announce, patch.object(recovery, 'peer', side_effect=[True, TimeoutError, True]) as peer:
            recovery.maintenance(self.data, False)
            announce.assert_called_once_with(self.data, {}, False)
            self.assertEqual([c.args for c in peer.call_args_list], [(n, 'clear-block') for n in recovery.HOSTS])
        with patch.object(recovery, 'run', side_effect=['failed', 'other status=1']) as run:
            with self.assertRaisesRegex(ValueError, 'unrelated'):
                recovery.clear_block(self.data)
            self.assertTrue(recovery.BLOCKED.exists())
            self.assertEqual(run.call_count, 2)
        reason = '{ path=/bin/bash ; argv[]=python3 before-guests || { touch /run/linux-recovery-blocked; exit 1; }; code=exited ; status=1 }'
        with patch.object(recovery, 'run', side_effect=['failed', reason, 'failed', reason, '', 'inactive', 'inactive']) as run:
            recovery.boot_ready()
            self.assertTrue(recovery.helper(self.data, 'clear-block'))
            self.assertFalse(recovery.BLOCKED.exists())
            recovery.boot_ready()
            self.assertTrue(recovery.clear_block(self.data))
            self.assertEqual([c.args[1] for c in run.call_args_list if c.args[1] != 'show'], ['reset-failed'])
        recovery.BLOCKED.touch()
        with patch.object(recovery, 'run', return_value='active') as run:
            self.assertTrue(recovery.clear_block(self.data))
            self.assertFalse(recovery.BLOCKED.exists())
            run.assert_called_once()
        recovery.BLOCKED.touch()
        incident.mark()
        with self.assertRaisesRegex(ValueError, 'isolation'):
            recovery.clear_block(self.data)
        self.assertTrue(recovery.BLOCKED.exists())

    ##################################################################################################################################################
    # test_allocationメソッド
    # 登録された割当だけを変えてCPUとメモリの不足を判定する。
    ##################################################################################################################################################
    def test_allocation(self):
        for change in (dict(worker=50 * recovery.GIB), dict(extra_ram=30 * recovery.GIB), dict(extra_cpu=5)):
            with self.assertRaisesRegex(ValueError, 'capacity'):
                recovery.choose({'pve-02': dict(self.sample, **change)})
        self.assertEqual(recovery.choose({'pve-03': dict(self.sample, extra_cpu=3, extra_ram=10 * recovery.GIB)}), 'pve-03')

    ##################################################################################################################################################
    # test_deliveryメソッド
    # 同期時の配布範囲と機器交換の拒否、版違いと起動抑止の通知を確かめる。
    ##################################################################################################################################################
    def test_delivery(self):
        from maintenance import recovery_delivery as delivery
        names = [*recovery.HOSTS, 'ubuntu-101', 'ubuntu-201', 'ubuntu-301']
        hosts = {n: dict(ip='192.0.2.' + str(i), user='test') for i, n in enumerate(names, 1)}
        self.data.update(machine='1' * 32, pool='pool', fs='fs')
        for vm in ('201', '301'):
            self.data['vms'][vm] = dict(smbios1='uuid=' + vm[0] * 36)
        calls = []

        ##############################################################################################################################################
        # execute 関数
        # 認証済みの接続先だけを模擬する。
        ##############################################################################################################################################
        def execute(name, script, read):
            calls.append((name, script, read))
            if read and name.startswith('pve-'):
                return name[-1] * 32 + '\nssh-ed25519 AAAA\n' + json.dumps(self.data)
            return ''

        delivery.distribute(self.data, hosts, execute)
        self.assertCountEqual([n for n, _, read in calls if not read], names)
        self.assertTrue(all('sha256sum' not in script for _, script, read in calls if read))
        self.data['machines']['pve-03'] = 'a' * 32
        calls.clear()
        with self.assertRaisesRegex(ValueError, 'replaced'):
            delivery.distribute(self.data, hosts, execute)
        self.assertTrue(all(read for _, _, read in calls))
        remote = Mock()
        remote.run.return_value.stdout = b'mismatch\nblocked\n'
        self.assertEqual(len(delivery.issues(remote, False)), 9)
        self.assertEqual(remote.run.call_count, 6)
        remote.run.return_value.stdout = b''
        self.assertEqual(delivery.issues(remote, True), [])

    ##################################################################################################################################################
    # test_normal_bootメソッド
    # 通常の停電復帰では台帳を開かず、禁止印がある場合だけ照合する。
    ##################################################################################################################################################
    def test_normal_boot(self):
        with patch.dict(sys.modules, fcntl=Mock()), patch.object(recovery, 'plan', side_effect=ValueError('missing')) as plan:
            recovery.execute('fixture', 'before-guests')
            plan.assert_not_called()
            recovery.MAINT.touch()
            with self.assertRaisesRegex(ValueError, 'missing'):
                recovery.execute('fixture', 'before-guests')
