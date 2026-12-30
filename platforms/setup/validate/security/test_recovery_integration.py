######################################################################################################################################################
# ファイル   : test_recovery_integration.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""移設、見張り、定期処理の境界を模擬する。"""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from maintenance import control_watch as watch
from maintenance import deferred, recovery_delivery as delivery, recovery_guest as guest
from security import ceph_safety as ceph
from security import controller_recovery as recovery, controller_state as placement
from security import incident_isolation as incident
from security.ssh_keys import SetupError


######################################################################################################################################################
# IntegrationTestsクラス
# 実機に接続せずに復帰の条件と二重実行の防止を確認する。
######################################################################################################################################################
class IntegrationTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 試験ごとに状態を分け、排他と接続を模擬する。
    ##################################################################################################################################################
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(sys.modules, fcntl=Mock()))
        self.home = self.enterContext(patch.object(deferred, 'home', return_value=True))
        self.execute = Mock(return_value=True)

    ##################################################################################################################################################
    # test_placementメソッド
    # 物理配置と禁止印の食い違いは通常配置として扱わない。
    ##################################################################################################################################################
    def test_placement(self):
        node = 'pve-01'
        row = dict(vmid=101, node=node, type='qemu', status='running')
        for status in ('running', 'stopped'):
            self.assertEqual(placement.classify([dict(row, status=status)], node), status)
        for flag in ('isolated', 'maintenance', 'moving'):
            self.assertEqual(placement.classify([row], node, **{flag: True}), flag)
        for rows in ([], [row, row], [dict(row, node='pve-02')], [dict(row, lock='migrate')], [dict(row, status='unknown')]):
            self.assertEqual(placement.classify(rows, node), 'unknown')
        away = [dict(row, node='pve-02')]
        self.assertEqual(placement.classify(away, 'pve-02'), 'unknown')
        self.assertEqual(placement.classify(away, 'pve-02', moving=True), 'moving')
        self.assertEqual(placement.classify([row], node, maintenance=True, moving=True), 'unknown')
        conf = self.state / node / 'qemu-server/101.conf'
        conf.parent.mkdir(parents=True)
        conf.touch()
        for name, expected in (('', 'running'), ('linux-101-maintenance', 'maintenance'), ('linux-101-move', 'unknown'), ('blocked', 'isolated')):
            if name:
                (self.state / name).touch()
            self.assertEqual(placement.physical([row], self.state, self.state, self.state), expected)

    ##################################################################################################################################################
    # test_flagsメソッド
    # 影響の小さい旗でも全体と個別の対象を示し、追加の旗は再確認する。
    ##################################################################################################################################################
    def test_flags(self):
        for value in ('noout', 'noscrub', 'nodeep-scrub', 'pause', 'full', 'noup', 'noin', 'nodown', 'unknown', ''):
            for scope in ('OSDMAP_FLAGS', 'OSD_FLAGS'):
                global_flag = scope == 'OSDMAP_FLAGS'
                summary = dict(message=value + ' flag(s) set')
                detail = [dict(message='osd.1 has flags ' + value)]
                check = dict(summary=summary) if global_flag else dict(detail=detail)
                health = dict(status='HEALTH_WARN', checks={scope: check})
                dump = dict(flags='sortbitwise' + (',' + value if global_flag else ''), osds=[dict(osd=1, state=['exists', 'up'])])
                with self.subTest(value=value, scope=scope):
                    if value in ('noout', 'noscrub', 'nodeep-scrub'):
                        expected = ('map:' if global_flag else 'osd.1:') + value
                        self.assertIn(expected, ceph.warnings(health, dump))
                        query = Mock(side_effect=[dump, health])
                        with self.assertRaisesRegex(ValueError, 'changed'):
                            ceph.pool_check({'rbd': 1}, query, Mock(), reviewed={scope})
                    else:
                        with self.assertRaises(ValueError):
                            ceph.warnings(health, dump)
        for state in (None, ['exists', 'noup'], ['unreadable']):
            with self.assertRaises(ValueError):
                ceph.warnings(dict(status='HEALTH_OK', checks={}), dict(flags='', osds=[dict(osd=1, state=state)]))

    ##################################################################################################################################################
    # test_copiesメソッド
    # 劣化中のPGでは追い付いていない写しを数えない。
    ##################################################################################################################################################
    def test_copies(self):
        info = dict(last_complete='v1', last_update='v1', last_backfill='MAX')
        stats = dict(num_objects_unfound=0, num_objects_missing_on_primary=0, num_objects_degraded=1, num_objects=2)
        row = dict(pgid='1.0', acting=[1, 2], state='active+degraded', stat_sum=stats)
        for change in ({}, dict(last_complete='v0'), dict(last_backfill='MIN'), dict(incomplete=True)):
            peer = dict(info, peer='2', **change)
            query = Mock(return_value=dict(row, info=info, peer_info=[peer]))
            self.assertEqual(ceph.complete_osds(row, query), {1} if change else {1, 2})

    ##################################################################################################################################################
    # test_announceメソッド
    # 保守の開始と解除を101と両workerへ伝え、途中の失敗も検出する。
    ##################################################################################################################################################
    def test_announce(self):
        data = dict(owner='test', vms={str(vm): dict(net0='nic') for vm, node in incident.TARGETS})
        rows = [dict(node=node, net0='nic') for vm, node in incident.TARGETS]
        plan = dict(start=100, generation='a' * 32)
        for begin in (True, False):
            with patch.object(incident, 'inspect_one', side_effect=rows), patch.object(incident, 'guest') as send:
                recovery.announce(data, plan, begin)
                target = 'maintain-' + 'a' * 32 + '-100' if begin else 'maintenance-end'
                self.assertEqual([call.args for call in send.call_args_list], [(n, v, target) for v, n in incident.TARGETS])
        with patch.object(incident, 'inspect_one', side_effect=rows), patch.object(incident, 'guest', side_effect=[None, OSError(), None]) as send:
            with self.assertRaises(ValueError):
                recovery.announce(data, plan, True)
            self.assertEqual(send.call_count, 3)

    ##################################################################################################################################################
    # test_watchメソッド
    # 読めない印では抑止せず、期限後の通知は送達を確認してから止める。
    ##################################################################################################################################################
    def test_watch(self):
        data = {}
        path = self.enterContext(patch.object(watch, 'Path')).return_value
        path.is_symlink.return_value = False
        path.stat.return_value = Mock(st_uid=0, st_mode=0o644)
        path.read_bytes.side_effect = OSError()
        self.assertFalse(watch.held(data, 100, True))
        path.read_bytes.side_effect = None
        path.read_bytes.return_value = json.dumps(dict(target='ubuntu-101', id='a' * 32, start=100, end=1000))
        path.stat.return_value.st_mode = 0o666
        self.assertFalse(watch.held(data, 100, True))
        path.stat.return_value.st_mode = 0o644
        self.assertFalse(watch.held(data, 99, True))
        self.assertTrue(watch.held(data, 999, True))
        with patch.object(watch, 'save'), patch.object(watch.subprocess, 'run', side_effect=[OSError(), Mock(stdout=b'123')]) as send:
            for now in (1000, 1001, 1060, 1120):
                self.assertFalse(watch.held(data, now, True))
            self.assertEqual(send.call_count, 2)
            self.assertEqual(data['expired'], 'a' * 32)

    ##################################################################################################################################################
    # test_priorityメソッド
    # 計画停止の印が残っても公開停止と隔離の入口は閉じない。
    ##################################################################################################################################################
    def test_priority(self):
        path = self.state / 'maintenance'
        with patch.object(guest, 'MAINT', path), patch.object(guest.os, 'sync', create=True), patch.object(guest.time, 'time', return_value=101):
            guest.mark('maintain-' + 'b' * 32 + '-100')
            self.assertTrue(guest.maintenance())
            self.assertEqual(json.loads(path.read_bytes())['end'], 1000)
            with patch.object(guest, 'displaced', side_effect=AssertionError):
                guest.gate('unpublish')
            guest.mark('maintenance-end')
            self.assertFalse(guest.maintenance())
            with self.assertRaises(ValueError):
                guest.mark('maintain-' + 'b' * 32 + '-102')
        script = Path(guest.__file__).parents[1].joinpath('setup.sh').read_text()
        self.assertLess(script.index('incident-isolate|controller-start|controller-move'), script.index('recovery_guest.py" gate'))

    ##################################################################################################################################################
    # test_queueメソッド
    # 毎週の試験は定刻まで保留し、同じ期限の処理は一度だけ行う。
    ##################################################################################################################################################
    def test_queue(self):
        for action in ('update', 'backup', 'backup', deferred.WEEKLY, 'reboot-vms', 'publish'):
            deferred.defer(self.state, action, ('--scheduled',))
        deferred.return_checks(self.state)
        self.home.return_value = False
        deferred.drain({}, self.state, self.execute)
        self.execute.assert_not_called()
        self.home.return_value = True
        trial = self.state / 'game-trial-cleanup.json'
        trial.touch()
        deferred.drain({}, self.state, self.execute)
        self.assertEqual(self.execute.call_count, 1)
        trial.unlink()
        deferred.drain({}, self.state, self.execute)
        deferred.drain({}, self.state, self.execute)
        self.assertEqual([c.args[0].action for c in self.execute.call_args_list], ['backup', 'restore-verify', 'update'])
        self.assertTrue(self.execute.call_args_list[0].args[0].full)
        with deferred.ledger(self.state) as rows:
            self.assertEqual(list(rows), [deferred.WEEKLY])
            self.assertEqual(rows[deferred.WEEKLY]['reference'], 'confirmation-automatic.json')

    ##################################################################################################################################################
    # test_resumeメソッド
    # 再起動の進捗を使い、予約だけでは完了扱いにしない。
    ##################################################################################################################################################
    def test_resume(self):
        for action, name in deferred.RESUME.items():
            pending = self.state / name
            pending.touch()
            self.assertEqual(deferred.interrupted(self.state), (name,))
            self.execute.return_value = False
            deferred.drain({}, self.state, self.execute)
            self.assertTrue(self.execute.call_args.args[0].resume)
            with deferred.ledger(self.state) as rows:
                self.assertEqual(rows[action]['status'], 'claimed')
                self.assertEqual(rows[action]['reference'], name)
            deferred.defer(self.state, action, ('--resume',))
            with deferred.ledger(self.state) as rows:
                self.assertEqual(rows[action]['status'], 'waiting')
            pending.unlink()
            deferred.completed(self.state, action, deferred.time.time())
        deferred.drain({}, self.state, self.execute)
        self.assertEqual(self.execute.call_count, 2)

    ##################################################################################################################################################
    # test_claimメソッド
    # 期限前と再試行待ちの間は重ねて実行しない。
    ##################################################################################################################################################
    def test_claim(self):
        with patch.object(deferred.time, 'time', return_value=100):
            deferred.defer(self.state, 'restore-monthly', ('--scheduled',))
        with patch.object(deferred.time, 'time', return_value=99):
            deferred.drain({}, self.state, self.execute)
        self.execute.side_effect = OSError()
        with self.assertRaises(OSError):
            deferred.drain({}, self.state, self.execute)
        deferred.drain({}, self.state, self.execute)
        self.execute.assert_called_once()
        with deferred.ledger(self.state) as rows:
            self.assertEqual(rows['restore-monthly']['status'], 'waiting')
        deferred.scheduled({}, self.state, 'restore-monthly')

    ##################################################################################################################################################
    # test_syncメソッド
    # 同期後は復旧、通信制限、見張りの順で版を確かめる。
    ##################################################################################################################################################
    def test_sync(self):
        log = Mock()
        (self.state / 'operations-ready').touch()
        self.enterContext(patch.object(delivery, 'refresh', log.refresh))
        self.enterContext(patch('core.operations_runtime.Remote'))
        self.enterContext(patch('security.node_guard_control.runtime_digest', return_value='current'))
        self.enterContext(patch('security.node_guard_control.reapply', log.reapply))
        self.enterContext(patch('security.node_guard_control.game_access', log.access))
        self.enterContext(patch('maintenance.control_watch_setup.install', log.install))
        self.enterContext(patch.object(delivery, 'sync_reader', log.reader))
        delivery.synchronize({}, self.state, 'old')
        self.assertEqual([c[0] for c in log.mock_calls], ['refresh', 'reapply', 'access', 'install', 'reader'])
        log.access.assert_called_with({}, 'closed')
        (self.state / 'published').touch()
        delivery.synchronize({}, self.state, 'current')
        log.access.assert_called_with({}, 'resume')
        log.reapply.assert_called_once()

    ##################################################################################################################################################
    # test_partial_healthメソッド
    # 移設中も稼働監視を続け、通常時だけの定期処理は保留する。
    ##################################################################################################################################################
    def test_partial_health(self):
        active = self.state / 'hold'
        active.write_text('active')
        with patch.object(guest, 'HOLD', active), patch.object(guest, 'MAINT', self.state / 'maintenance'), patch.object(Path, 'home', return_value=self.state):
            state = self.state / '.local/state/linux-setup'
            state.mkdir(parents=True)
            guest.gate('health', ('--scheduled',))
            guest.gate('backup-minecraft', ('--scheduled',))
            with deferred.ledger(state) as rows:
                self.assertEqual(list(rows), ['health'])
            active.unlink()
            deferred.drain({}, state, self.execute)
            self.execute.assert_called_once()
            self.assertTrue(self.execute.call_args.args[0].scheduled)

    ##################################################################################################################################################
    # test_timerメソッド
    # 起動時の再開と定刻の試験にも配置と二重実行の制限を適用する。
    ##################################################################################################################################################
    def test_timer(self):
        for action in ('update', deferred.WEEKLY):
            deferred.defer(self.state, action, ('--scheduled',))
            self.home.return_value = False
            with self.assertRaises(SetupError):
                deferred.scheduled({}, self.state, action)
            self.home.return_value = True
            deferred.scheduled({}, self.state, action)
        with deferred.ledger(self.state) as rows:
            rows['update']['status'] = 'claimed'
        with self.assertRaises(SetupError):
            deferred.scheduled({}, self.state, 'update')
        (self.state / deferred.RESUME['update']).touch()
        deferred.scheduled({}, self.state, 'update')

    ##################################################################################################################################################
    # test_release_pendingメソッド
    # 保守解除の照合では再開記録を参照し、別の中断があれば止める。
    ##################################################################################################################################################
    def test_release_pending(self):
        state = self.state / '.local/state/linux-setup'
        state.mkdir(parents=True)
        (state / 'cluster-uid').touch()
        name = deferred.RESUME['reboot-vms']
        (state / name).touch()
        self.enterContext(patch.object(Path, 'home', return_value=self.state))
        self.enterContext(patch.object(guest.os, 'geteuid', return_value=1000, create=True))
        self.enterContext(patch.object(guest, 'maintenance', return_value=True))
        self.enterContext(patch.object(guest, 'displaced', return_value=False))
        self.enterContext(patch('core.automation_runtime.load_settings', return_value={}))
        self.enterContext(patch('core.operations_runtime.Remote'))
        self.enterContext(patch('apps.verify_cluster'))
        self.enterContext(patch('apps.kubectl'))
        with patch.object(sys, 'path', list(sys.path)):
            guest.user_action('check')
            with deferred.ledger(state) as rows:
                self.assertEqual(rows['reboot-vms']['reference'], name)
            (state / 'settings-pending.json').touch()
            with self.assertRaises(SetupError):
                guest.user_action('check')

    ##################################################################################################################################################
    # test_probeメソッド
    # 実配置の照合は所有者、定義、ロックと禁止印を確かめる。
    ##################################################################################################################################################
    def test_probe(self):
        conf = self.state / 'pve-01/qemu-server/101.conf'
        conf.parent.mkdir(parents=True)
        conf.touch()
        data = dict(owner='owner', vms={'101': dict(net0='nic')})
        row = dict(node='pve-01', type='qemu', vmid=101, status='running', digest='abc', net0='nic')
        self.enterContext(patch.multiple(recovery, NODES=self.state, SHARED=self.state))
        self.enterContext(patch.object(incident, 'STATE', self.state))
        self.enterContext(patch.object(incident, 'api', return_value=[row]))
        self.enterContext(patch.object(incident, 'inspect_one', return_value=row))
        self.enterContext(patch.object(recovery, 'members'))
        config = self.enterContext(patch.object(recovery, 'config', return_value=row))
        self.assertEqual(recovery.helper(data, 'placement'), 'running')
        for change in (dict(lock='migrate'), dict(digest='changed')):
            config.return_value = dict(row, **change)
            self.assertEqual(recovery.helper(data, 'placement'), 'unknown')
        (self.state / 'blocked').touch()
        self.assertEqual(recovery.helper(data, 'placement'), 'isolated')

    ##################################################################################################################################################
    # test_missing_flagsメソッド
    # 旗の一部しか読めないときは承認の対象にしない。
    ##################################################################################################################################################
    def test_missing_flags(self):
        detail = [dict(message='host pve-01 has flags {noout}')]
        health = dict(status='HEALTH_WARN', checks={'OSD_FLAGS': dict(summary=dict(count=2), detail=detail)})
        with self.assertRaises(ValueError):
            ceph.warnings(health, dict(flags='', osds=[]))

    ##################################################################################################################################################
    # test_resume_before_healthメソッド
    # 更新で残ったnooutは通常点検より先に元の更新で解除する。
    ##################################################################################################################################################
    def test_resume_before_health(self):
        import operations
        state = self.state / '.local/state/linux-setup'
        state.mkdir(parents=True)
        pending = state / 'update-pending.json'
        pending.touch()
        deferred.interrupted(state)
        deferred.return_checks(state)
        self.enterContext(patch.object(Path, 'home', return_value=self.state))
        self.enterContext(patch('core.operation_lock.acquire'))
        self.enterContext(patch.object(guest, 'displaced', return_value=False))
        self.enterContext(patch.object(guest, 'maintenance', return_value=False))
        for name in ('require_controller', 'configure_diagnostics', 'load_settings', 'cleanup_operation'):
            self.enterContext(patch.object(operations, name))
        actions = []

        ##############################################################################################################################################
        # execute 関数
        # 更新以外は既存の進捗がなくなってから動かす。
        ##############################################################################################################################################
        def execute(args, settings, folder):
            actions.append(args.action)
            if args.action == 'update':
                self.assertTrue(args.resume)
                pending.unlink()
            else:
                self.assertFalse(pending.exists())

        with patch.object(operations, 'execute_locked', side_effect=execute):
            operations.run_operation(Mock(action='health', scheduled=False, resume=False), {})
        self.assertEqual(actions, ['update', 'health', 'backup', 'restore-verify'])

    ##################################################################################################################################################
    # timersメソッド
    # 運用の排他と定期入口を通し、サーバーへの操作だけを模擬する。
    ##################################################################################################################################################
    def timers(self):
        import operations
        self.enterContext(patch.object(Path, 'home', return_value=self.state))
        self.enterContext(patch.object(guest, 'displaced', return_value=False))
        self.enterContext(patch.object(guest, 'maintenance', return_value=False))
        for name in ('require_controller', 'configure_diagnostics', 'cleanup_operation', 'verify_cluster', 'recovery_service'):
            self.enterContext(patch.object(operations, name))
        self.enterContext(patch.object(operations, 'load_settings', return_value={}))
        self.enterContext(patch('maintenance.control_watch_setup.healthy'))
        self.enterContext(patch('maintenance.health_operations.notify'))
        self.enterContext(patch('confirmation.run.confirmation_automatic.CHANGES', set()))
        self.enterContext(patch('game.minecraft.minecraft_backup.recover'))
        self.enterContext(patch('backup.degraded.controller_host', return_value='pve-01'))
        self.acquire = self.enterContext(patch('core.operation_lock.acquire'))
        self.dispatch = self.enterContext(patch.object(operations, 'dispatch', return_value=True))
        self.folder = self.state / '.local/state/linux-setup'
        self.folder.mkdir(parents=True)

    ##################################################################################################################################################
    # tickメソッド
    # 定刻の設定で開始する。
    ##################################################################################################################################################
    def tick(self, action):
        import operations
        args = Mock(action=action, full=False, scheduled=True, resume=False)
        operations.run_operation(args, {})

    ##################################################################################################################################################
    # test_power_lossメソッド
    # 電源断で実行中の印が残っても、排他取得前は変更せず取得後に退避を通す。
    ##################################################################################################################################################
    def test_power_loss(self):
        self.timers()
        for action in ('backup', 'backup-minecraft', 'health', 'restore-verify', 'restore-monthly'):
            with self.subTest(action=action):
                with deferred.ledger(self.folder) as rows:
                    rows.clear()
                    rows[action] = dict(status='claimed', due=1, reference=None)
                path = self.folder / deferred.LEDGER
                before = path.read_bytes()
                self.acquire.side_effect = SetupError('busy')
                with self.assertRaisesRegex(SetupError, 'busy'):
                    self.tick('backup')
                self.assertEqual(path.read_bytes(), before)
                self.acquire.side_effect = None
                self.dispatch.reset_mock()
                self.tick('backup')
                self.assertEqual(self.dispatch.call_args.args[0].action, 'backup')
                self.tick('backup-minecraft')
                self.assertEqual(self.dispatch.call_args.args[0].action, 'backup-minecraft')
                self.tick('health')
                with deferred.ledger(self.folder) as rows:
                    self.assertFalse(rows)

    ##################################################################################################################################################
    # test_return_checksメソッド
    # 復帰後は通常の振分けを通して全退避から復元検査まで順に進める。
    ##################################################################################################################################################
    def test_return_checks(self):
        import operations
        dispatch = operations.dispatch
        self.timers()
        self.dispatch.side_effect = dispatch
        self.enterContext(patch.object(operations, 'recover_backup'))
        log = Mock()
        log.backup.return_value = 'new'
        self.enterContext(patch.object(operations, 'current_full', return_value='new'))
        self.enterContext(patch.object(operations, 'run_backup', log.backup))
        self.enterContext(patch.object(operations, 'verify_restore', log.verify))
        deferred.return_checks(self.folder)
        for _ in range(2):
            deferred.drain({}, self.folder, operations.execute_locked)
        self.assertEqual([call[0] for call in log.mock_calls], ['backup', 'verify'])
        log.backup.assert_called_once_with({}, self.folder, full=True)
        log.verify.assert_called_once_with({}, self.folder, 'new')

    ##################################################################################################################################################
    # test_backup_recoveryメソッド
    # 例外と時間切れの後は、次の定期退避の前に中断した退避を片付ける。
    ##################################################################################################################################################
    def test_backup_recovery(self):
        self.timers()
        import operations
        pending = self.folder / 'backup-pending.json'
        for failure in (OSError(), TimeoutError(), SystemExit()):
            with self.subTest(failure=type(failure).__name__):
                deferred.defer(self.folder, 'backup', ('--scheduled',))
                with self.assertRaises(type(failure)):
                    deferred.drain({}, self.folder, Mock(side_effect=failure))
                pending.write_text(json.dumps({'run': 'fixture'}))
                calls = Mock()
                with patch.object(operations, 'recover_backup', calls.recover):
                    calls.recover.side_effect = lambda settings, state: pending.unlink(missing_ok=True)
                    calls.attach_mock(self.dispatch, 'dispatch')
                    self.tick('backup')
                self.assertEqual([call[0] for call in calls.mock_calls], ['recover', 'dispatch'])
                self.assertFalse(pending.exists())
                self.assertEqual(self.dispatch.call_args.args[0].action, 'backup')
                deferred.completed(self.folder, 'backup', deferred.time.time())

    ##################################################################################################################################################
    # test_limitメソッド
    # 通知に失敗しても上限で打ち切り、次の定期退避を止めない。
    ##################################################################################################################################################
    def test_limit(self):
        self.timers()
        clock = self.enterContext(patch.object(deferred.time, 'time', return_value=100))
        notify = self.enterContext(patch('maintenance.health_operations.security_notify', side_effect=TimeoutError()))
        deferred.defer(self.folder, 'backup', ('--scheduled',))
        self.execute.side_effect = TimeoutError()
        for delay in (3600, 10800, 21600, 0):
            with self.assertRaises(TimeoutError):
                deferred.drain({}, self.folder, self.execute)
            if delay:
                clock.return_value += delay - 1
                deferred.drain({}, self.folder, self.execute)
                clock.return_value += 1
        notify.assert_called_once()
        deferred.drain({}, self.folder, self.execute)
        self.assertEqual(self.execute.call_count, 4)
        self.tick('backup')
        self.dispatch.assert_called_once()
        with deferred.ledger(self.folder) as rows:
            self.assertNotIn('backup', rows)

    ##################################################################################################################################################
    # test_claimed_resumeメソッド
    # 更新と再起動は既存の進捗だけで再開し、進捗がなければ再送しない。
    ##################################################################################################################################################
    def test_claimed_resume(self):
        for action, name in deferred.RESUME.items():
            with deferred.ledger(self.state) as rows:
                rows[action] = dict(status='claimed', due=1, reference=name)
            with self.assertRaises(SetupError):
                deferred.drain({}, self.state, self.execute)
            deferred.scheduled({}, self.state, 'backup')
            pending = self.state / name
            pending.touch()
            deferred.drain({}, self.state, self.execute)
            self.assertTrue(self.execute.call_args.args[0].resume)
            self.assertFalse(self.execute.call_args.args[0].scheduled)
            pending.unlink()
            deferred.drain({}, self.state, self.execute)
        self.assertEqual(self.execute.call_count, 2)

    ##################################################################################################################################################
    # test_interrupted_warningメソッド
    # 上限通知が途中で切れても、次の定期退避では古い実行権が残らない。
    ##################################################################################################################################################
    def test_interrupted_warning(self):
        self.timers()
        with deferred.ledger(self.folder) as rows:
            rows['backup'] = dict(due=1, status='claimed', attempts=4, reference=None)
        with patch('maintenance.health_operations.security_notify', side_effect=SystemExit()) as notify:
            with self.assertRaises(SystemExit):
                self.tick('backup')
            self.tick('backup')
            notify.assert_called_once()
        self.dispatch.assert_called_once()

    ##################################################################################################################################################
    # test_monthly_cleanupメソッド
    # 月次検査の途中で停止した場合は、承認済みの後始末だけを先に行う。
    ##################################################################################################################################################
    def test_monthly_cleanup(self):
        self.timers()
        from backup import monthly_restore
        uid = 'a' * 36
        (self.folder / 'cluster-uid').write_text(uid)
        pending = self.folder / 'monthly-restore-pending.json'
        pending.write_text(json.dumps(dict(run='fixture', cluster_uid=uid, verified=False)))
        with deferred.ledger(self.folder) as rows:
            rows['restore-monthly'] = dict(due=1, status='claimed', reference=None)
        with patch('backup.backup_cleanup.restore_check') as cleanup:
            with self.assertRaises(SetupError):
                self.tick('backup')
            cleanup.assert_not_called()
            self.dispatch.assert_not_called()
            consent = dict(monthly_restore.SCOPE, cluster_uid=uid)
            (self.folder / 'monthly-restore-consent.json').write_text(json.dumps(consent))
            self.tick('backup')
            cleanup.assert_called_once_with({}, self.folder, 'fixture', automatic=True)
        self.assertFalse(pending.exists())
        self.dispatch.assert_called_once()
        self.assertFalse((self.folder / 'monthly-restore-complete.json').exists())

    ##################################################################################################################################################
    # test_scheduled_resumeメソッド
    # 定刻の更新が先に来た場合にも、既存の進捗からだけ再開する。
    ##################################################################################################################################################
    def test_scheduled_resume(self):
        self.timers()
        (self.folder / 'update-pending.json').touch()
        deferred.interrupted(self.folder)
        self.tick('update')
        args = self.dispatch.call_args.args[0]
        self.assertTrue(args.resume)
        self.assertFalse(args.scheduled)

    ##################################################################################################################################################
    # test_interrupted_endメソッド
    # 更新後に通知が失敗しても、完了した更新を再送せず次の退避を通す。
    ##################################################################################################################################################
    def test_interrupted_end(self):
        self.timers()
        import operations
        deferred.defer(self.folder, 'update', ('--scheduled',))
        with patch('maintenance.health_operations.notify', side_effect=[None, TimeoutError()]):
            with self.assertRaises(TimeoutError):
                deferred.drain({}, self.folder, operations.execute_locked)
        deferred.drain({}, self.folder, operations.execute_locked)
        self.tick('backup')
        self.assertEqual([c.args[0].action for c in self.dispatch.call_args_list], ['update', 'backup'])

    ##################################################################################################################################################
    # test_cleanup_retryメソッド
    # 後始末が失敗した時は退避を始めず、次の定刻に先頭から確認する。
    ##################################################################################################################################################
    def test_cleanup_retry(self):
        self.timers()
        pending = self.folder / 'backup-pending.json'
        pending.write_text(json.dumps({'run': 'fixture'}))
        with deferred.ledger(self.folder) as rows:
            rows['backup'] = dict(due=1, status='claimed', reference=None)
        with patch('operations.recover_backup', side_effect=OSError()):
            with self.assertRaises(OSError):
                self.tick('backup')
        self.dispatch.assert_not_called()
        with patch('operations.recover_backup', side_effect=lambda settings, state: pending.unlink()):
            self.tick('backup')
        self.dispatch.assert_called_once()
