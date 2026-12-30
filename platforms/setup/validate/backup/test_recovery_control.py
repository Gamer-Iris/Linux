######################################################################################################################################################
# ファイル   : test_recovery_control.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""別IDと検証用の偽データだけで復旧の段階を通す。"""
from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backup import degraded, offline_recovery as reader, recovery_check as guest

UID = '00000000-0000-4000-8000-000000000001'
RUN = '20270101T000000Z-12345678'


######################################################################################################################################################
# RecoveryTestsクラス
# 実際のディスクとネットワークには接続しない。
######################################################################################################################################################
class RecoveryTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 1件のPVと対応する実体を用意する。
    ##################################################################################################################################################
    def setUp(self):
        self.names = ['csi-vol-' + UID]
        row = ['test', 'data', 'claim', 'pv', 'volume', 'rook-ceph.cephfs.csi.ceph.com', 'test-' + UID, 'rook-ceph-external', 'fs', False]
        self.actual = {'uid': UID, 'canary': 'ok', 'claims': [row[:4]], 'volumes': [row]}
        self.job = {
            'phase': 'isolated', 'manifests': ['current', 'full'], 'plan': {'canary': 'ok'}, 'info': {'uid': UID, 'fs': 'fs', 'run': RUN, 'full': RUN},
            'expected': [['test', 'data', 'claim', 'volume', row[6]]], 'names': self.names,
            'identity': ['test'], 'old_id': 'old', 'new_id': 'new', 'old': 'old', 'copies': {}
        }
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.stack = stack
        stack.enter_context(patch.object(reader, 'sync_directory'))
        stack.enter_context(patch.object(reader, 'check_marks'))
        stack.enter_context(patch.object(reader, 'transition', reader.guarded))
        self.path = Path(stack.enter_context(tempfile.TemporaryDirectory())) / 'progress'
        stack.enter_context(patch.object(reader, 'JOURNAL', self.path))
        stack.enter_context(patch.object(reader, 'BASE', self.path.parent))
        self.command = stack.enter_context(patch.object(reader, 'call', side_effect=AssertionError('unexpected command')))

    ##################################################################################################################################################
    # test_relationメソッド
    # 復号・UID・claimRef・実体・重複・不足の不一致を拒否する。
    ##################################################################################################################################################
    def test_relation(self):
        reader.match(self.job, self.actual, self.names)
        row = self.actual['volumes'][0]
        for change in (
            {'uid': 'other'}, {'canary': 'bad'}, {'claims': []}, {'volumes': [row, row]},
            {'claims': [['test', 'data', 'wrong', 'pv']]}, {'volumes': [row[:4] + ['changed'] + row[5:]]},
            {'volumes': [row[:6] + ['x-' + UID] + row[7:]]}, {'volumes': [row[:8] + ['other', False]]}
        ):
            with self.assertRaises(ValueError):
                reader.match(self.job, dict(self.actual, **change), self.names)
        for bad in ([], self.names + ['extra']):
            with self.assertRaises(ValueError):
                reader.match(self.job, self.actual, bad)
        with patch.object(guest, 'wait'), patch.object(guest, 'run', side_effect=[json.dumps({'metadata': {'uid': UID}}), b'{"items":[]}']):
            with self.assertRaises(ValueError):
                guest.inventory({'uid': UID})

    ##################################################################################################################################################
    # test_guestメソッド
    # 実際の復元引数と検査時に起動するプロセスを固定する。
    ##################################################################################################################################################
    def test_guest(self):
        ip = '192.0.2.1'
        plan = {'ip': ip, 'etcd': 'etcd', 'api': 'api', 'revision': 100}
        commands = [
            {'spec': {'containers': [{'command': ['etcd', '--name=ubuntu-101', '--data-dir=/var/lib/etcd', '--initial-advertise-peer-urls=https://' + ip + ':2380']}]}},
            {'spec': {'containers': [{'command': ['kube-apiserver', '--advertise-address=' + ip, '--encryption-provider-config=/etc/kubernetes/linux-security/encryption.json']}]}}
        ]
        fake = Mock()
        fake.__truediv__ = Mock(return_value=fake)
        fake.iterdir.return_value = []
        fake.exists.return_value = False
        fake.read_bytes.side_effect = [json.dumps(item) for item in commands]
        self.stack.enter_context(patch.object(guest, 'Path', return_value=fake))
        self.stack.enter_context(patch.object(guest, 'ROOT', fake))
        self.stack.enter_context(patch.object(guest, 'wait', return_value=b'{"count":1,"header":{"revision":1000000100}}'))
        run = self.stack.enter_context(patch.object(guest, 'run', side_effect=lambda *args: b'inactive' if args[0] == 'systemctl' else b''))
        guest.isolate(plan)
        args = [c.args for c in run.call_args_list]
        self.assertEqual([a[2] for a in args if a[0] == 'systemd-run'], ['--unit=recover-etcd', '--unit=recover-api'])
        restore = next(a for a in args if 'etcdutl' in a)
        self.assertIn('--bump-revision=1000000000', restore)
        self.assertIn('--mark-compacted', restore)

    ##################################################################################################################################################
    # test_flowメソッド
    # 判定の失敗・承認拒否・割込みと再実行の順序を確認する。
    ##################################################################################################################################################
    def test_flow(self):
        order = []
        live = {'101': 'stopped', '901': 'stopped'}
        self.command.side_effect = lambda cmd, action, vm: live.update({vm: 'running'})
        for method in ('fenced', 'preserve', 'detached', 'restore_boot', 'check_storage'):
            self.stack.enter_context(patch.object(reader, method))
        self.stack.enter_context(patch.object(reader, 'disk_id', return_value='new'))
        self.stack.enter_context(patch.object(reader, 'checked', return_value={'boot': 'order=scsi0', 'net0': 'test', 'scsi0': 'new'}))
        self.stack.enter_context(patch.object(reader, 'status', side_effect=live.get))
        self.stack.enter_context(patch.object(reader, 'shutdown', side_effect=lambda job, vm: live.update({vm: 'stopped'})))
        self.stack.enter_context(patch.object(reader, 'subvolumes', return_value=self.names))
        probe = self.stack.enter_context(patch.object(reader, 'guest', return_value=dict(self.actual, canary='bad')))
        swap = self.stack.enter_context(patch.object(reader, 'swap_disk', side_effect=lambda job: order.append('switch')))
        start = self.stack.enter_context(patch.object(reader, 'restart_workers', side_effect=lambda job: order.append('workers')))
        approve = self.stack.enter_context(patch('builtins.input', return_value='NO'))
        with self.assertRaises(ValueError):
            reader.run_steps(self.job)
        approve.assert_not_called()
        probe.return_value = self.actual
        with self.assertRaises(ValueError):
            reader.run_steps(self.job)
        swap.assert_not_called()
        approve.return_value = 'SWITCH 101'
        probe.side_effect = [self.actual, KeyboardInterrupt()]
        with self.assertRaises(KeyboardInterrupt):
            reader.run_steps(self.job)
        start.assert_not_called()
        resumed = json.loads(self.path.read_bytes())
        self.assertEqual(resumed['phase'], 'activate')
        probe.side_effect = None
        reader.run_steps(resumed)
        self.assertEqual(order, ['switch', 'workers'])
        self.assertEqual(resumed['phase'], 'tested')
        self.assertNotIn('finish', [c.args[1] for c in probe.call_args_list])
        with self.assertRaises(ValueError):
            reader.run_steps(resumed, undo=True)
        with self.assertRaises(ValueError):
            reader.cleanup(resumed, dict(resumed['info'], degraded=False, full='20000101T000000Z-11111111'))

    ##################################################################################################################################################
    # test_rollbackメソッド
    # 未使用化直後の再開と移動後の切戻しで原本が残る。
    ##################################################################################################################################################
    def test_rollback(self):
        self.job['phase'] = 'switch'
        original = {'scsi0': 'old', 'net0': 'test,link_down=1', 'digest': 'ok', 'boot': 'order=scsi0'}
        test = {'scsi0': 'new', 'digest': 'ok'}
        self.stack.enter_context(patch.object(reader, 'status', return_value='stopped'))
        self.stack.enter_context(patch.object(reader, 'checked', side_effect=lambda j, n: original if n == '101' else test))
        self.stack.enter_context(patch.object(reader, 'disk_id', side_effect=lambda j, name: name))
        self.stack.enter_context(patch.object(reader, 'fenced'))

        ##############################################################################################################################################
        # command 関数
        # ディスクを削除する操作は受け付けない。
        ##############################################################################################################################################
        def command(*args):
            if '--delete' in args:
                self.assertEqual(args[-1], 'scsi0')
                original['unused0'] = original.pop('scsi0')
                raise KeyboardInterrupt()
            elif args[1:3] == ('disk', 'move'):
                source, target = (test, original) if args[3] == '901' else (original, test)
                self.assertNotIn('scsi0', target)
                target['scsi0'] = source.pop('scsi0')
            elif '--scsi0' in args:
                original['scsi0'] = original.pop('unused0')
            elif '--net0' in args:
                original['net0'] = args[-1]
            else:
                self.fail('unexpected disk command')

        self.command.side_effect = command
        with self.assertRaises(KeyboardInterrupt):
            reader.swap_disk(self.job)
        self.assertEqual(original['unused0'], 'old')
        reader.swap_disk(self.job)
        self.assertEqual(original['scsi0'], 'new')
        self.job['phase'] = 'activate'
        reader.run_steps(self.job, undo=True)
        self.assertEqual(original['scsi0'], 'old')
        self.assertEqual(test['scsi0'], 'new')
        self.assertEqual(self.job['phase'], 'reverted')

    ##################################################################################################################################################
    # test_retentionメソッド
    # 設定が無効なら消さず、有効でも最新を残す。
    ##################################################################################################################################################
    def test_retention(self):
        store = Mock(folder=self.path.parent, degraded=True)
        for day in ('01', '02', '03'):
            path = store.folder / ('degraded-' + RUN.replace('0101', '01' + day))
            path.mkdir()
            for ext in ('json', 'gpg'):
                (path / ('catalogue.' + ext)).write_bytes(b'fixture')
        with patch.object(degraded, 'source_plan', return_value={'records': {}}):
            self.assertEqual(degraded.candidates({'backup': {'auto_prune': False}}, store, set()), [])
            enabled = {'backup': {'auto_prune': True, 'keep_daily': 1}}
            paths = degraded.candidates(enabled, store, set())
            self.assertEqual([p.name for p in paths], ['degraded-' + RUN.replace('0101', '0102'), 'degraded-' + RUN])
            self.assertEqual(degraded.candidates(enabled, store, {RUN}), paths[:1])

    ##################################################################################################################################################
    # test_cleanupメソッド
    # 新しいfullと所有印を照合し、今回の資源だけを回収する。
    ##################################################################################################################################################
    def test_cleanup(self):
        self.job.update(phase='tested', tested='20270101T010000Z', snapshot='fixture', copies={self.names[0]: 'time'})
        latest = {'uid': UID, 'degraded': False, 'full': '20270102T000000Z-12345678', 'full_catalogue': {'plaintext_sha256': 'digest'}}
        original = {'scsi0': 'new', 'unused0': 'foreign', 'digest': 'ok'}
        self.stack.enter_context(patch.object(reader, 'checked', side_effect=lambda j, n: original if n == '101' else {}))
        self.stack.enter_context(patch.object(reader, 'disk_id', side_effect=lambda j, disk: disk))
        self.stack.enter_context(patch.object(reader, 'status', side_effect=lambda n: 'running' if n == '101' else 'stopped'))
        self.stack.enter_context(patch.object(reader, 'subvolumes', return_value=self.names))
        probe = self.stack.enter_context(patch.object(reader, 'guest', return_value=dict(self.actual, full=latest['full'], manifest='digest')))
        self.stack.enter_context(patch('builtins.input', return_value='CLEAN 901'))
        self.stack.enter_context(patch.object(reader, 'snapshot', side_effect=['time', True, 'time', None, False]))
        with self.assertRaises(ValueError):
            reader.cleanup(self.job, latest)
        self.command.assert_not_called()
        original['unused0'] = 'old'
        self.command.side_effect = [None, b'[{"vmid":901}]', None]
        cfg = self.stack.enter_context(patch.object(reader, 'checked', side_effect=[original, {}, original, {'scsi0': 'new'}, {}]))
        reader.cleanup(self.job, latest)
        self.assertEqual(cfg.call_count, 5)
        self.command.assert_any_call('qm', 'set', '101', '--digest', 'ok', '--delete', 'unused0')
        self.command.assert_called_with('qm', 'destroy', '901')
        probe.assert_called_with('101', 'finish')
        self.assertEqual(self.job['phase'], 'cleaned')

    ##################################################################################################################################################
    # test_finishメソッド
    # 回収後は元が有効なタイマーだけを再開して次回時刻を待つ。
    ##################################################################################################################################################
    def test_finish(self):
        folder = self.path.parent.resolve()
        update, game = reader.TIMERS
        self.assertEqual(reader.timer_states(folder), {update: 'disabled', game: 'disabled'})
        (folder / game).touch()
        link = folder / 'timers.target.wants' / game
        with patch.object(Path, 'is_symlink', lambda p: p == link), patch.object(reader.os, 'readlink', return_value='../' + game):
            states = reader.timer_states(folder)
        self.assertEqual(states, {update: 'disabled', game: 'enabled'})
        (folder / game).rename(folder / (game + '.held'))
        rows = [json.dumps([{'unit': game, 'next': stamp}]) for stamp in (None, 1, 2**64 - 1, 2**62)]
        with patch.object(guest, 'run') as run, patch.object(guest.time, 'sleep') as sleep:
            run.side_effect = [b'', b'enabled', b''] + [item for row in rows for item in (b'active', row)]
            guest.finish(folder, states)
            self.assertTrue((folder / game).is_file())
            self.assertEqual(sleep.call_count, 3)
            expected = [('daemon-reload',), ('is-enabled', game), ('start', game), ('is-active', game)]
            self.assertEqual([c.args[1:] for c in run.call_args_list[:4]], expected)
            self.assertEqual(run.call_args.args[1:], ('list-timers', '--all', '--output=json', game))
            run.reset_mock(side_effect=True)
            guest.finish(folder, {game: 'masked', update: 'disabled'})
            run.assert_called_once_with('systemctl', 'daemon-reload')

    ##################################################################################################################################################
    # test_timer_failureメソッド
    # 無効・停止・次回時刻なしを拒否し、再回収で両方を確認する。
    ##################################################################################################################################################
    def test_timer_failure(self):
        folder = self.path.parent
        update, game = reader.TIMERS
        states = dict.fromkeys(reader.TIMERS, 'enabled')
        with patch.object(guest, 'run') as run:
            run.side_effect = [b'', b'disabled']
            with self.assertRaises(ValueError):
                guest.finish(folder, states)
            start = [b'', b'enabled', b'enabled', b'']
            run.side_effect = start + [b'inactive']
            with self.assertRaises(ValueError):
                guest.finish(folder, states)
            run.side_effect = start
            with patch.object(guest.time, 'monotonic', side_effect=[0, 361]), self.assertRaises(TimeoutError):
                guest.finish(folder, states)
            run.side_effect = start + [item for name in states for item in (b'active', json.dumps([{'unit': name, 'next': 2**62}]))]
            guest.finish(folder, states)
            run.assert_any_call('systemctl', 'start', update, game)
            run.assert_called_with('systemctl', 'list-timers', '--all', '--output=json', game)

    ##################################################################################################################################################
    # test_smbメソッド
    # 媒体なしで資格を非表示入力し、実効オプションと消去を確かめる。
    ##################################################################################################################################################
    def test_smb(self):
        ram = self.path.parent
        self.command.side_effect = None
        info = {'uid': UID, 'share': 'test', 'server': '192.0.2.1'}
        self.stack.enter_context(patch.object(reader.getpass, 'getpass', side_effect=['fixture-user', 'fixture-secret']))
        self.stack.enter_context(patch.object(reader, 'mount_info', return_value={'source': '//192.0.2.1/test', 'fstype': 'cifs'}))
        with reader.source_folder(info, ram, None) as path:
            self.assertEqual(path, ram / 'source/linux-production' / UID)
            self.assertFalse((ram / 'credentials').exists())
        self.assertNotIn('fixture-secret', str(self.command.call_args_list))
        self.assertNotIn('fixture-user', str(self.command.call_args_list))
        self.command.assert_called_with('umount', ram / 'source')

    ##################################################################################################################################################
    # test_preserveメソッド
    # 保存と停止の後でのみNICを切り、snapshotを再作成しない。
    ##################################################################################################################################################
    def test_preserve(self):
        order = []
        self.job['workers'] = {'201': ['nic'], '301': ['nic']}

        ##############################################################################################################################################
        # worker 関数
        # 停止要求を記録し、未停止のままの状態も返す。
        ##############################################################################################################################################
        def worker(number, method, path, *args):
            if method == 'get':
                return {'status': 'stopped' if 'shutdown' + number in order else 'running'}
            if method == 'set':
                self.assertIn('shutdown' + number, order)
                config.return_value[number]['net0'] = args[-1]
            order.append(('shutdown' if method == 'create' else 'disconnect') + number)

        self.stack.enter_context(patch.object(reader, 'worker', side_effect=worker))
        config = self.stack.enter_context(patch.object(reader, 'worker_config'))
        config.return_value = {n: {'digest': 'ok', 'net0': 'nic'} for n in reader.WORKERS}
        config.side_effect = lambda job, number: config.return_value[number]
        self.stack.enter_context(patch.object(reader, 'WORKER', b'fixture'))
        self.stack.enter_context(patch.object(reader, 'agent', side_effect=lambda n, *args: order.append(args[-1] + n)))
        reader.stop_writers(self.job)
        self.assertEqual(order, [step + n for step in ('block', 'close', 'game', 'database', 'shutdown', 'disconnect') for n in reader.WORKERS])
        self.stack.enter_context(patch.object(reader, 'subvolumes', return_value=self.names))
        snap = self.stack.enter_context(patch.object(reader, 'snapshot', side_effect=[False, False, None, 'stamp', True, 'stamp']))
        reader.preserve(self.job)
        reader.preserve(self.job)
        self.assertEqual(sum(c.args[-1] == 'create' for c in snap.call_args_list), 1)
        config.return_value['201'] = {'net0': 'nic'}
        with self.assertRaises(ValueError):
            reader.preserve(self.job)

    ##################################################################################################################################################
    # test_stop_retryメソッド
    # 準備失敗時の番号入力を拒否し、再開時も同じ段階を再試行する。
    ##################################################################################################################################################
    def test_stop_retry(self):
        self.job['workers'] = {'201': ['nic'], '301': ['nic']}
        self.stack.enter_context(patch.object(reader, 'WORKER', b'fixture'))
        self.stack.enter_context(patch.object(reader, 'worker_config', return_value={'net0': 'nic', 'digest': 'ok'}))
        self.stack.enter_context(patch.object(reader, 'fenced'))
        agent = self.stack.enter_context(patch.object(reader, 'agent'))
        worker = self.stack.enter_context(patch.object(reader, 'worker', return_value={'status': 'running'}))
        for phase in ('block', 'close', 'game', 'database'):
            with self.subTest(phase=phase):
                agent.side_effect = RuntimeError('private')
                with patch('builtins.input', return_value='201') as first, self.assertRaises(ValueError):
                    reader.stop_step(self.job, '201', phase)
                self.assertNotIn('強制停止', first.call_args.args[0])
                self.assertTrue(all(c.args[1] == 'get' for c in worker.call_args_list))
                self.assertNotIn(b'private', self.path.read_bytes())
                resumed = json.loads(self.path.read_bytes())
                self.assertEqual(resumed['stop_failed']['phase'], phase)
                self.assertIn('guest agent', resumed['stop_failed']['reason'])
                agent.reset_mock()
                agent.side_effect = [None, KeyboardInterrupt()]
                with patch('builtins.input', return_value='RETRY') as second, self.assertRaises(KeyboardInterrupt):
                    reader.stop_writers(resumed)
                self.assertEqual(first.call_args, second.call_args)
                self.assertEqual(agent.call_args_list[0].args[-2:], ('201', phase))
                self.assertNotIn('stop_failed', json.loads(self.path.read_bytes()))
                self.job = resumed

    ##################################################################################################################################################
    # test_stop_reasonメソッド
    # guest agentの出力を残さず、失敗した処理の種類だけを記録する。
    ##################################################################################################################################################
    def test_stop_reason(self):
        self.stack.enter_context(patch.object(reader, 'WORKER', b'fixture'))
        self.stack.enter_context(patch.object(reader, 'worker_config', return_value={'net0': 'nic'}))
        running = {'status': 'running'}
        for code, reason in ((20, '時間切れ'), (21, 'コマンド失敗'), (22, '不一致')):
            result = {'exited': True, 'exitcode': code, 'err-data': 'private'}
            calls = [running, {'pid': 1}, result, running]
            with patch.object(reader, 'worker', side_effect=calls), patch('builtins.input', side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    reader.stop_step({}, '201', 'database')
            self.assertNotIn(b'private', self.path.read_bytes())
            failure = json.loads(self.path.read_bytes())['stop_failed']
            self.assertIn(reason, failure['reason'])
            self.assertFalse(failure['expired'])

    ##################################################################################################################################################
    # test_shutdownメソッド
    # 通信失敗で強制停止せず、準備を省いてOS停止をやり直す。
    ##################################################################################################################################################
    def test_shutdown(self):
        self.stack.enter_context(patch.object(reader, 'WORKER', b'fixture'))
        self.stack.enter_context(patch.object(reader, 'worker_config', return_value={'net0': 'nic'}))
        agent = self.stack.enter_context(patch.object(reader, 'agent', side_effect=TimeoutError()))
        running = {'status': 'running'}
        worker = self.stack.enter_context(patch.object(reader, 'worker'))
        worker.side_effect = [running, running, reader.subprocess.CalledProcessError(1, 'pvesh'), running]
        with patch('builtins.input', side_effect=['SHUTDOWN', '201']), self.assertRaises(ValueError):
            reader.stop_step(self.job, '201', 'game')
        self.assertFalse(self.job['stop_failed']['expired'])
        self.assertEqual(self.job['stop_failed']['phase'], 'shutdown')
        worker.side_effect = [running, None, {'status': 'stopped'}]
        with patch('builtins.input', return_value='RETRY'):
            reader.stop_step(self.job, '201', 'game')
        self.assertEqual(agent.call_count, 1)
        self.assertNotIn('stop_failed', self.job)
        changes = [c.args[2:] for c in worker.call_args_list if c.args[1] != 'get']
        self.assertEqual(changes, [('status/shutdown', '--timeout', '180', '--forceStop', '0')] * 2)

    ##################################################################################################################################################
    # test_forceメソッド
    # 番号の不一致を拒否し、承認後も停止状態を読み直す。
    ##################################################################################################################################################
    def test_force(self):
        self.job['workers'] = {'201': ['nic'], '301': ['nic']}
        actions = []
        live = {'201', '301'}
        self.stack.enter_context(patch.object(reader.time, 'sleep'))
        self.stack.enter_context(patch.object(reader, 'WORKER', b'fixture'))
        self.stack.enter_context(patch.object(reader, 'agent'))
        self.stack.enter_context(patch.object(reader, 'worker_config', return_value={'net0': 'nic', 'digest': 'ok'}))
        self.stack.enter_context(patch.object(reader, 'fenced'))

        ##############################################################################################################################################
        # request 関数
        # 201だけが正常停止しない場合を再現する。
        ##############################################################################################################################################
        def request(number, method, path, *args):
            actions.append((number, path))
            if method == 'get':
                return {'status': 'running' if number in live else 'stopped'}
            if path == 'status/shutdown' and number == '201':
                return
            if method == 'create':
                live.remove(number)

        self.stack.enter_context(patch.object(reader, 'worker', side_effect=request))
        with patch('builtins.input', return_value='301'), self.assertRaises(ValueError):
            reader.stop_writers(self.job)
        self.assertNotIn(('201', 'status/stop'), actions)
        with patch('builtins.input', return_value='201'):
            reader.stop_writers(self.job)
        index = actions.index(('201', 'status/stop'))
        self.assertEqual(actions[index + 1], ('201', 'status/current'))
        self.assertNotIn(('301', 'status/stop'), actions)
        self.assertEqual(self.job['forced'], {'201': 'shutdown'})

    ##################################################################################################################################################
    # test_saveメソッド
    # ゲームの保存とDBのshutdownを確認し、異常終了は拒否する。
    ##################################################################################################################################################
    def test_save(self):
        from backup import recovery_worker
        with patch.object(recovery_worker, 'run') as run:
            stopped = json.dumps({'status': {'state': 'CONTAINER_EXITED', 'exitCode': 0}})
            run.side_effect = [b'', b'', b'', stopped, b'', stopped]
            recovery_worker.stop('game', 'world')
            recovery_worker.stop('database', 'db')
            self.assertEqual(run.call_args_list[1].args[-2:], ('save-all', 'flush'))
            self.assertEqual(run.call_args_list[2].args[-1], 'stop')
            self.assertIn('mariadb-admin --user=root shutdown', run.call_args_list[4].args[-1])
            run.side_effect = [b'', stopped.replace('"exitCode": 0', '"exitCode": 137')]
            with self.assertRaises(ValueError):
                recovery_worker.stop('database', 'db')
        self.assertIn(b'7844', recovery_worker.RULES)
        self.assertIn(b'add table inet linux_restore_writers', recovery_worker.RULES)
        self.assertNotIn(b'inet linux_recovery', recovery_worker.RULES)
        self.assertIn(b'game_open', recovery_worker.RULES)
        self.assertNotIn(b'policy drop', recovery_worker.RULES)

    ##################################################################################################################################################
    # test_bootメソッド
    # 混在した自動起動設定を復元し、照合の失敗と再試行を確認する。
    ##################################################################################################################################################
    def test_boot(self):
        self.job.update(phase='boot', onboot={'101': 1, '201': 0, '301': 1}, cloud_disabled=False)
        cfg = {n: {'digest': 'ok', 'net0': 'nic', 'scsi0': 'new', 'onboot': 0} for n in self.job['onboot']}
        self.stack.enter_context(patch.object(reader, 'status', side_effect=lambda n: 'stopped' if n == '901' else 'running'))
        self.stack.enter_context(patch.object(reader, 'checked', side_effect=lambda j, n: cfg[n]))
        self.stack.enter_context(patch.object(reader, 'worker_config', side_effect=lambda j, n: cfg[n]))
        self.stack.enter_context(patch.object(reader, 'guest', return_value={'disabled': False}))
        self.stack.enter_context(patch.object(reader, 'disk_id', return_value='new'))
        self.command.side_effect = None
        with self.assertRaises(ValueError):
            reader.restore_boot(self.job)

        ##############################################################################################################################################
        # apply 関数
        # 読み戻し用の設定だけを変更する。
        ##############################################################################################################################################
        def apply(n, method, *args):
            if method == 'get':
                return {'status': 'running'}
            cfg[n]['onboot'] = int(args[-1])

        self.command.side_effect = lambda cmd, method, n, *args: apply(n, method, *args)
        self.stack.enter_context(patch.object(reader, 'worker', side_effect=apply))
        reader.restore_boot(self.job)
        self.assertEqual({k: v['onboot'] for k, v in cfg.items()}, self.job['onboot'])
        self.job['phase'] = 'rollback'
        with self.assertRaises(ValueError):
            reader.restore_boot(self.job)
        path = self.path.parent / 'cloud-init.disabled'
        path.write_bytes(b'')
        self.assertFalse(guest.restore_cloud(path, False))
        path.write_bytes(b'original')
        self.assertTrue(guest.restore_cloud(path, True))
        self.assertEqual(path.read_bytes(), b'original')

    ##################################################################################################################################################
    # test_settingsメソッド
    # 認証と無関係な変更を許し、途中や退避内容の改変を拒否する。
    ##################################################################################################################################################
    def test_settings(self):
        self.path.write_bytes(b'after apply-settings')
        plan = {'settings_sha256': reader.digest(self.path), 'credential_hash': 'before', 'credential_time': '2027-01-01'}
        self.assertEqual(reader.credential_time(plan, self.path), '2027-01-01')
        with self.assertRaises(ValueError):
            reader.credential_time(dict(plan, credential_pending=True), self.path)
        self.path.write_bytes(b'other')
        with self.assertRaises(ValueError):
            reader.credential_time(plan, self.path)

    ##################################################################################################################################################
    # test_extrasメソッド
    # 対応のない領域は承認後も保存し、対応先の欠損は拒否する。
    ##################################################################################################################################################
    def test_extras(self):
        extra = 'csi-vol-00000000-0000-4000-8000-000000000002'
        self.names.append(extra)
        with patch('builtins.input', return_value='NO'), self.assertRaises(ValueError):
            reader.match(self.job, self.actual, self.names)
        with patch('builtins.input', return_value='KEEP EXTRA'):
            reader.match(self.job, self.actual, self.names)
        self.assertEqual(self.job['extras'], [extra])
        self.job['names'] = [extra]
        with self.assertRaises(ValueError):
            reader.match(self.job, self.actual, [extra])

    ##################################################################################################################################################
    # test_cephメソッド
    # 警告中も別ホストの2複製が必要で、容量・PG・読書きを省けない。
    ##################################################################################################################################################
    def test_ceph(self):
        health = {'status': 'HEALTH_WARN', 'checks': {'PG_DEGRADED': {}}}
        pool = {'pool_name': 'test', 'pool': 4, 'type': 1, 'size': 3, 'min_size': 2, 'pg_num': 1}
        hosts = [{'type': 'host', 'name': 'pve-0' + str(i + 1), 'children': [i]} for i in (0, 1, 2)]
        hosts.extend(dict(type='osd', id=i, status='up') for i in (0, 1))
        row = {'pgid': '4.0', 'state': 'active+undersized+degraded', 'acting': [0, 1]}
        row['stat_sum'] = dict(num_objects_unfound=0, num_objects_missing_on_primary=0, num_objects_degraded=1, num_objects=2)
        primary = {'last_complete': '3', 'last_update': '3', 'last_backfill': 'MAX'}
        peer = dict(primary, peer='1')
        answers = {
            ('health', 'detail'): health,
            ('osd', 'dump'): {'pools': [pool], 'flags': '', 'osds': [{'osd': i, 'up': 1, 'state': ['exists', 'up']} for i in (0, 1)]},
            ('osd', 'tree'): {'nodes': hosts},
            ('df',): {'pools': [{'name': 'test', 'stats': {'max_avail': 100}}]},
            ('pg', 'dump', 'pgs'): {'pg_stats': [row]},
            ('pg', '4.0', 'query'): dict(row, info=primary, peer_info=[peer])
        }
        query = lambda *args: answers[args]
        probe = Mock()
        reader.pool_check({'test': 100}, query, probe, reviewed={'PG_DEGRADED'})
        for obj, change in (
            (hosts[1], {'name': 'pve-01'}), (peer, {'last_complete': '2'}), (row, {'state': 'inactive'}),
            (pool, {'pg_num': 2}), (health, {'checks': {'OSD_FULL': {}}})
        ):
            with patch.dict(obj, change), self.assertRaises(ValueError):
                reader.pool_check({'test': 100}, query, probe, reviewed={'PG_DEGRADED'})
        with self.assertRaises(ValueError):
            reader.pool_check({'test': 101}, query, probe, reviewed={'PG_DEGRADED'})
        probe.assert_called_once_with('test')
        with patch.dict(answers, {('pg', 'dump', 'pgs'): [row]}):
            reader.pool_check({'test': 100}, query, probe, reviewed={'PG_DEGRADED'})
        self.assertEqual(probe.call_count, 2)
        self.command.side_effect = [None, b'wrong', None]
        with self.assertRaises(ValueError):
            reader.pool_probe('test')
        self.assertEqual(self.command.call_args.args[-2:], ('rm', 'check'))
