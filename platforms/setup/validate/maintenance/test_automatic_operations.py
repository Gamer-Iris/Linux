######################################################################################################################################################
# ファイル   : test_automatic_operations.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""本番に接続せず時刻、排他、通知、操作後の判定を確認する。"""
import contextlib
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from confirmation.run import confirmation_automatic as auto, confirmation_results as results
from core import operation_lock
from maintenance import change_checks, control_watch, control_watch_setup, schedules, update_operations, weekly
from network import external_monitor, weekly_monitor
import operations
from security import github_rules as rules


######################################################################################################################################################
# AutomaticTestsクラス
# 定期処理と変更後試験を外部に接続せず確かめる。
######################################################################################################################################################
class AutomaticTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 使用する日時は全て日本時間に固定する。
    ##################################################################################################################################################
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.now = datetime(2027, 4, 1, 8, 35, tzinfo=schedules.JST).timestamp()
        (self.state / 'operations-ready').touch()

    ##################################################################################################################################################
    # test_slotsメソッド
    # 退避前までの余裕と再試行の境界を確かめる。
    ##################################################################################################################################################
    def test_slots(self):
        starts = schedules.slots(self.now)
        self.assertEqual((self.now, self.now + 95 * 60, self.now + 225 * 60), starts)
        for start, end in zip(starts, (*starts[1:], self.now + 325 * 60)):
            self.assertLessEqual(start + 60 * schedules.LIMIT, end)
            self.assertFalse(schedules.due(start - 1))
            self.assertTrue(schedules.due(start))
            self.assertTrue(schedules.due(start + 59))
            self.assertFalse(schedules.due(start + 60))
        self.assertEqual(self.now + 320 * 60, schedules.deadline(self.now))
        self.assertFalse(schedules.same_week(self.now - 7 * 86400, self.now))
        self.assertTrue(schedules.same_week(self.now - 3 * 86400, self.now))
        self.assertFalse(schedules.same_week(self.now + 1, self.now))

    ##################################################################################################################################################
    # test_contentionメソッド
    # 更新や月次復元と起動遅れが重なる場合の待機限界を試す。
    ##################################################################################################################################################
    def test_contention(self):
        lock = Mock(LOCK_EX=1, LOCK_NB=2)
        with patch.dict(sys.modules, fcntl=lock), patch.object(operation_lock.time, 'sleep') as wait, patch.object(operation_lock.time, 'monotonic') as clock:
            for seconds in (95 * 60, 21599):
                clock.side_effect = [0, seconds]
                lock.flock.side_effect = [BlockingIOError(), None]
                operation_lock.acquire(object(), scheduled=True)
            self.assertEqual(2, wait.call_count)
            clock.side_effect = [0, 21600]
            lock.flock.side_effect = BlockingIOError()
            with self.assertRaises(operation_lock.SetupError):
                operation_lock.acquire(object(), scheduled=True)
            for delayed in (0, 60, 3600):
                clock.side_effect = [0, 0]
                lock.flock.side_effect = [BlockingIOError(), None, None]
                with patch.object(weekly.time, 'time', return_value=self.now + delayed), patch.object(auto, 'run') as run:
                    self.assertEqual(0, weekly.scheduled({}, self.state))
                    run.assert_not_called()
            self.assertEqual(2, wait.call_count)

    ##################################################################################################################################################
    # test_weeklyメソッド
    # 同じ週に成功した場合と窓外起動では再度の試験を禁止する。
    ##################################################################################################################################################
    def test_weekly(self):
        with patch.object(operation_lock, 'acquire') as acquire, patch.object(weekly.time, 'time', return_value=self.now) as clock, patch.object(auto, 'run', return_value={'x': 'OK'}) as run, patch.object(auto, 'history') as history, patch.object(auto, 'dispatch_result') as publish, patch.object(weekly, 'retry') as retry:
            history.side_effect = [{}, {'last_weekly': self.now}, {'last_weekly': self.now}, {'last_weekly': self.now}, {'last_weekly': self.now}]
            self.assertEqual(0, weekly.scheduled({}, self.state))
            clock.return_value = self.now + 95 * 60
            self.assertEqual(0, weekly.scheduled({}, self.state))
            clock.return_value += 61
            self.assertEqual(0, weekly.scheduled({}, self.state))
            self.assertEqual(0, acquire.call_args.kwargs['timeout'])
            run.assert_called_once_with({}, self.state, locked=True)
            publish.assert_called_once_with({}, self.state)
            retry.assert_called_once_with({}, self.state)

    ##################################################################################################################################################
    # test_externalメソッド
    # 通常更新、古い成功、将来の成功を除外し木曜の締切で切り替える。
    ##################################################################################################################################################
    def test_external(self):
        end = schedules.deadline(self.now)
        old = int(self.now - 7 * 86400)
        for now, stamp, ok in [(end - 1, old, True), (end, old, False), (end, int(self.now), True), (end, int(end + 1), False)]:
            from confirmation.run import confirmation_weekly_proof as proof
            declaration = dict(at=stamp, commit='a'*40, catalog='b'*64, csv='c'*64)
            entry = dict(sha='d'*40, commit=dict(author=proof.AUTHOR, committer=proof.AUTHOR, message=proof.message(declaration)))
            with patch.object(weekly_monitor, 'query', side_effect=[['ref'], ['ordinary', json.dumps(entry)], ['a'*40]]), patch.object(weekly_monitor, 'content'), patch.object(proof, 'verify', return_value=True):
                self.assertEqual(ok, weekly_monitor.succeeded(now))
            with patch.object(weekly_monitor, 'query', side_effect=[['ref'], ['Weekly-Success: ' + str(stamp)]]):
                self.assertFalse(weekly_monitor.succeeded(now))
        with patch.object(weekly_monitor, 'query', return_value=[]):
            self.assertFalse(weekly_monitor.succeeded(end))
        self.assertEqual('warning', weekly_monitor.event(False, end, end - 86400, 0))
        self.assertIsNone(weekly_monitor.event(False, end, end - 86399, 0))
        self.assertEqual('recovery', weekly_monitor.event(True, end, end - 1, 0))
        self.assertIsNone(weekly_monitor.event(True, end, end - 1, end))

    ##################################################################################################################################################
    # test_publicationメソッド
    # 再送しても成功日時を変更せず結果以外のファイルを増やさない。
    ##################################################################################################################################################
    def test_publication(self):
        client = Mock(side_effect=[None, {'sha': 'blob'}, {'sha': 'tree'}, {'sha': 'commit'}, {}])
        from confirmation.run import confirmation_weekly_proof as proof
        frozen = dict(at=int(self.now), commit='a'*40, catalog='b'*64, csv=proof.digest(b'csv'), content='csv')
        saved = dict(weekly_proof=frozen, catalog=frozen['catalog'])
        with patch.object(results, 'git_client', return_value=client), patch.object(results, 'latest', side_effect=AssertionError()), patch.object(auto, 'read', return_value=saved):
            self.assertEqual(b'csv', weekly.publish({}, self.state, self.now))
        calls = client.call_args_list
        self.assertEqual('confirmation-test-result.csv', calls[2].args[2]['tree'][0]['path'])
        self.assertEqual(proof.message(frozen), calls[3].args[2]['message'])
        self.assertEqual('refs/heads/test-result', calls[4].args[2]['ref'])

    ##################################################################################################################################################
    # test_heartbeatメソッド
    # 両経路で通知失敗時の再試行と復帰一回を守る。
    ##################################################################################################################################################
    def test_heartbeat(self):
        for peer in ('health', 'ssh-logins'):
            with patch.object(schedules.time, 'time', return_value=self.now) as clock, patch('maintenance.health_operations.security_notify') as notify:
                schedules.completed(self.state, peer)
                clock.return_value += 7 * 3600
                schedules.observe({}, self.state, peer)
                notify.assert_not_called()
                clock.return_value += 1
                notify.side_effect = [OSError(), None, None, None]
                for _ in range(3):
                    schedules.observe({}, self.state, peer)
                self.assertEqual(2, notify.call_count)
                clock.return_value += 86400
                schedules.observe({}, self.state, peer)
                schedules.completed(self.state, peer)
                schedules.observe({}, self.state, peer)
                schedules.observe({}, self.state, peer)
                self.assertEqual(['WARNING', 'WARNING', 'WARNING', 'END'], [c.args[2] for c in notify.call_args_list])

    ##################################################################################################################################################
    # test_watchメソッド
    # 監視機も同じ障害で送達翌日まで通知を抑える。
    ##################################################################################################################################################
    def test_watch(self):
        row = {'active': {'id': 'a', 'queued': True, 'ready': True}, 'reason': 'down', 'checked': 86499, 'alarm': {'id': 'a', 'delivered': 100}}
        self.assertFalse(control_watch.enqueue(row, False))
        row['checked'] += 1
        self.assertTrue(control_watch.enqueue(row, False))
        self.assertFalse(control_watch.enqueue(row, False))

    ##################################################################################################################################################
    # test_inspectメソッド
    # 全ての定期処理と見張りが個別の判定を持つことを確かめる。
    ##################################################################################################################################################
    def test_inspect(self):
        (self.state / 'production-published.json').touch()
        rows = ['OnCalendar=' + value for _, _, value in schedules.JOBS]
        rows += ['OnBootSec=5min\nOnUnitActiveSec=5min', 'OnBootSec=5min\nOnUnitInactiveSec=5min', 'OnBootSec=30s\nOnUnitInactiveSec=30s']
        with patch.object(control_watch_setup, 'Remote') as remote:
            call = remote.return_value.run
            call.side_effect = [Mock(stdout=('2027\n' + row).encode()) for row in rows] + [None, OSError()]
            observed = schedules.inspect_units({}, self.state)
            self.assertEqual(12, len(observed))
            self.assertFalse(observed.pop('ubuntu-301'))
            self.assertTrue(all(observed.values()))
            self.assertTrue(all(c.kwargs['read_only'] for c in call.call_args_list))
            call.side_effect = [Mock(stdout=b'infinity\n')] * 12
            self.assertFalse(schedules.inspect_units({}, self.state)['confirmation'])

    ##################################################################################################################################################
    # test_interruptメソッド
    # 失敗と割込みで対象項目の古い合格が消え、操作を繰り返さない。
    ##################################################################################################################################################
    def test_interrupt(self):
        path = self.state / 'confirmation-automatic.json'
        path.write_text(json.dumps({'items': {'O03-01': {'status': 'OK'}}}))
        with contextlib.ExitStack() as stack:
            for name in ('operations.recovery_service', 'operations.recover_backup', 'operations.verify_cluster', 'game.minecraft.minecraft_backup.recover', 'maintenance.health_operations.notify', 'maintenance.health_operations.security_notify'):
                stack.enter_context(patch(name))
            stack.enter_context(patch.object(auto, 'revision', return_value='a' * 40))
            after = stack.enter_context(patch.object(auto, 'after'))
            dispatch = stack.enter_context(patch.object(operations, 'dispatch', side_effect=[KeyboardInterrupt(), OSError(), True]))
            args = Mock(action='update', resume=False)
            for error in (KeyboardInterrupt, OSError):
                with self.assertRaises(error):
                    operations.execute_locked(args, {}, self.state)
                row = json.loads(path.read_text(encoding='utf-8'))['items']['O03-01']
                self.assertEqual('未確認', row['status'])
                self.assertIn('確認が必要', row['reason'])
                after.assert_not_called()
            after.side_effect = OSError()
            operations.execute_locked(args, {}, self.state)
            self.assertEqual(3, dispatch.call_count)
            after.assert_called_once()

    ##################################################################################################################################################
    # test_aliasesメソッド
    # 既存の確認関数に操作名と比較情報を渡す。
    ##################################################################################################################################################
    def test_aliases(self):
        (self.state / 'update-reboots-waiting.json').write_text('{"hosts":{"pve-04":{}}}')
        with patch.object(auto, 'prepare', side_effect=lambda *args: {'started': 1}), patch.object(auto, 'after') as after, patch.object(results, 'save_latest'), patch.object(change_checks, 'report'):
            for source, action in change_checks.ALIASES.items():
                context = change_checks.begin({}, self.state, source)
                change_checks.finish({}, self.state, context)
                after.assert_called_with({}, self.state, action, dict(started=1, source_action=source))
            (self.state / 'update-reboots-waiting.json').unlink()
            self.assertIsNone(change_checks.begin({}, self.state, 'update-reboots'))

    ##################################################################################################################################################
    # test_waitingメソッド
    # 保留分の復帰は元の更新世代だけに記録する。
    ##################################################################################################################################################
    def test_waiting(self):
        summary = self.state / 'update-complete.json'
        with patch.object(update_operations, 'Remote'), patch.object(update_operations, 'approve_reboot'), patch.object(update_operations, 'protected'), patch.object(update_operations, 'boot_id', return_value='new'), patch.object(update_operations, 'wait_boot'), patch('backup.backup_store.unmount_store'):
            for run in ('current', 'old'):
                summary.write_text(json.dumps(dict(run='current', hosts={'pve-04': dict(packages=True, reboot=True)}, complete=[name for name in update_operations.ORDER if name != 'pve-04'])))
                (self.state / 'update-reboots-waiting.json').write_text(json.dumps({'hosts': {'pve-04': dict(boot_id='old', run=run)}}))
                update_operations.waiting_reboots({}, self.state)
                updated = json.loads(summary.read_text())
                self.assertEqual(run == 'current', updated['complete'] == list(update_operations.ORDER))
                self.assertEqual(run == 'current', bool(updated['hosts']['pve-04'].get('recovered')))

    ##################################################################################################################################################
    # test_syncメソッド
    # 同期完了時の子プロセスに排他と比較記録を引き継ぐ。
    ##################################################################################################################################################
    def test_sync(self):
        context = {'source_action': 'sync-repository', 'repository': {'host': 'before'}}
        with (self.state / 'running.lock').open('a') as lock, patch.object(subprocess, 'run') as run, patch.object(change_checks, 'report') as report:
            change_checks.refreshed({}, self.state, context, lock, 'a' * 40)
            self.assertIn('maintenance.change_checks', run.call_args.args[0])
            self.assertEqual((lock.fileno(),), run.call_args.kwargs['pass_fds'])
            self.assertEqual(context, json.loads(run.call_args.kwargs['input']))
            run.side_effect = subprocess.TimeoutExpired('test', 1)
            change_checks.refreshed({}, self.state, context, lock, 'a' * 40)
            report.assert_called_once_with({}, self.state, 'sync-repository', False)

    ##################################################################################################################################################
    # test_keysメソッド
    # 鍵の登録応答を保存し、異なる鍵や人の登録は削除しない。
    ##################################################################################################################################################
    def test_keys(self):
        config = dict(owner='fixture', repo='Linux', token='test')
        public = 'ssh-ed25519 Zml4dHVyZQ=='
        state = {}
        api = Mock()

        ##############################################################################################################################################
        # respond 関数
        # 鍵と所有記録を模擬し、削除の対象を記録する。
        ##############################################################################################################################################
        def respond(path, token, method='GET', data=None):
            if path.endswith('/Linux'):
                return {'id': 91}
            if '/actions/variables' in path:
                if method == 'GET':
                    if 'record' not in state:
                        import urllib.error
                        raise urllib.error.HTTPError(None, 404, '', None, None)
                    return state['record']
                state['record'] = data
            elif method == 'POST':
                state['key'] = dict(data, id=31)
                return state['key']
            elif method == 'DELETE':
                state['deleted'] = path
            else:
                return state['key']

        api.side_effect = respond
        with patch.object(rules, 'deployment', return_value='site'):
            with self.assertRaises(ValueError):
                rules.register({'github': config}, public, [{'id': 1}], api)
            rules.register({'github': config}, public, [], api)
            saved = rules.receipt(config, api)
            original = state['key']
            for change in (dict(id=55), dict(title='human'), dict(key='ssh-ed25519 YWJj'), dict(read_only=True)):
                state['key'] = dict(original, **change)
                with self.assertRaises(ValueError):
                    rules.retire(config, api, 'site', saved)
            state['key'] = original
            for record in (None, dict(saved, site='other'), dict(saved, repository=92)):
                with self.assertRaises(ValueError):
                    rules.retire(config, api, 'site', record)
            self.assertNotIn('deleted', state)
            rules.register({'github': config}, 'ssh-ed25519 YWJj', [original], api)
            self.assertEqual('/repos/fixture/Linux/keys/31', state['deleted'])
            self.assertNotEqual(saved['fingerprint'], rules.receipt(config, api)['fingerprint'])

    ##################################################################################################################################################
    # test_teardownメソッド
    # 解体の再開時は新しい鍵を削除せず、再作成時の照合に委ねる。
    ##################################################################################################################################################
    def test_teardown(self):
        from teardown import teardown
        saved = {'baselines': {}, 'completed': 0}
        with patch.object(rules, 'receipt', return_value={'id': 7}), patch.object(rules, 'deployment', return_value='site'), patch.object(rules, 'retire', side_effect=[OSError(), None]) as remove:
            for _ in range(2):
                teardown.retire_writer({'github': {}}, saved, self.state / 'receipt')
            self.assertEqual(2, remove.call_count)
            self.assertEqual(remove.call_args_list[0], remove.call_args_list[1])
            self.assertTrue(saved['writer_checked'])
            self.assertEqual(7, saved['writer']['id'])

    ##################################################################################################################################################
    # test_deliveryメソッド
    # 登録権限のない間は未完了を保持し、送達応答と宛先を照合する。
    ##################################################################################################################################################
    def test_delivery(self):
        url = 'https://discord.com/api/webhooks/1/example'
        settings = {'github': {'owner': 'fixture'}, 'discord': {'url': url}}
        path = self.state / 'monitor-rotation.json'
        external_monitor.rotate(settings, self.state)
        self.assertTrue(path.is_file())
        self.assertNotIn(url, path.read_text())
        settings['github']['token'] = 'fixture'

        ##############################################################################################################################################
        # reply 関数
        # 登録要求と対応した本番環境の実行だけを返す。
        ##############################################################################################################################################
        def reply(endpoint, token, **kwargs):
            if endpoint.endswith('/dispatches'):
                return
            request = json.loads(path.read_text())['request']
            return {'workflow_runs': [dict(display_title='Monitor delivery ' + request, status='completed', conclusion='success')]}

        with patch.object(external_monitor, 'notify') as send:
            external_monitor.verify_delivery(settings, path, reply)
            request = json.loads(path.read_text())['request']
            with self.assertRaises(ValueError):
                external_monitor.delivery(request, url + '1')
            send.assert_not_called()
            external_monitor.delivery(request, url)
            self.assertTrue(send.call_args.kwargs['receipt'])
        with patch.object(external_monitor.urllib.request, 'build_opener') as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"id":"123"}'
            external_monitor.delivery(request, url)
            self.assertTrue(opener.return_value.open.call_args.args[0].full_url.endswith('?wait=true'))
            response.read.return_value = b'{}'
            with self.assertRaises(ValueError):
                external_monitor.delivery(request, url)

    ##################################################################################################################################################
    # test_artifactsメソッド
    # 外部通知は同じ手順が送達した時刻だけを使う。
    ##################################################################################################################################################
    def test_artifacts(self):
        row = '["2027-04-01T05:00:00Z",12]'
        for source in ['other.yml', '.github/workflows/public-health.yml']:
            with patch.object(weekly_monitor, 'query', side_effect=[[row], [source]]):
                self.assertEqual(source.endswith('public-health.yml'), weekly_monitor.last_sent('warning') > 0)

    ##################################################################################################################################################
    # test_upgrade_resumeメソッド
    # 更新の再開で初回の比較対象を失わず、別世代の記録を流用しない。
    ##################################################################################################################################################
    def test_upgrade_resume(self):
        from core.automation_runtime import private_write
        private_write(self.state / 'upgrade-pending.json', json.dumps(dict(commit='a', run='one')))
        marker = self.state / 'confirmation-upgrade-auto.json'
        with patch.object(auto, 'prepare') as prepare, patch.object(results, 'save_latest'), patch('confirmation.recovery.confirmation_operations.private_json', side_effect=lambda path: json.loads(path.read_text())):
            for commit in ('a', 'b'):
                private_write(marker, json.dumps(dict(commit=commit, existing=[], started=12, test_run='first')))
                context = change_checks.begin({}, self.state, 'update-containerd')
                self.assertEqual(commit == 'a', context.get('started') == 12)
                self.assertEqual(commit == 'b', bool(context.get('prepare_failed')))
            prepare.assert_not_called()

    ##################################################################################################################################################
    # test_monitor_receiptsメソッド
    # 送達に失敗した場合は通知済みの印を残さず、期限前に新規警告しない。
    ##################################################################################################################################################
    def test_monitor_receipts(self):
        import os
        output = self.state / 'output'
        with patch.dict(os.environ, RUNNER_TEMP=str(self.state), GITHUB_OUTPUT=str(output), LINUX_MONITOR_DISCORD='fixture'), patch.object(weekly_monitor.time, 'time', return_value=self.now) as clock, patch.object(weekly_monitor, 'last_sent', return_value=0), patch.object(weekly_monitor, 'succeeded', return_value=False) as check, patch.object(weekly_monitor, 'notify', side_effect=[OSError(), None]):
            weekly_monitor.main()
            check.assert_not_called()
            clock.return_value = schedules.deadline(self.now)
            with self.assertRaises(OSError):
                weekly_monitor.main()
            self.assertFalse(output.exists())
            weekly_monitor.main()
            self.assertEqual('kind=warning', output.read_text().strip())

    ##################################################################################################################################################
    # test_rotationメソッド
    # URL変更時の書込みを通知用Secretに限定し、送達完了まで印を残す。
    ##################################################################################################################################################
    def test_rotation(self):
        import base64
        url = 'https://discord.com/api/webhooks/1/fixture'
        settings = {'github': dict(owner='fixture', token='test'), 'discord': dict(url=url)}
        path = self.state / 'monitor-rotation.json'
        encrypted = base64.b64encode(bytes(len(url.encode()) + 48))
        with patch('core.automation_runtime.command', return_value=Mock(stdout=encrypted)), patch('core.automation_runtime.github_api', return_value=dict(key='fixture', key_id='key')) as api, patch.object(external_monitor, 'verify_delivery', side_effect=[OSError(), None]):
            with self.assertRaises(OSError):
                external_monitor.rotate(settings, self.state)
            self.assertTrue(path.exists())
            external_monitor.install(settings, self.state)
            self.assertFalse(path.exists())
            puts = [c for c in api.call_args_list if c.kwargs.get('method') == 'PUT']
            self.assertEqual(2, len(puts))
            for call in puts:
                self.assertTrue(call.args[0].endswith('/environments/production/secrets/LINUX_MONITOR_DISCORD'))
                self.assertNotIn(url, str(call))

    ##################################################################################################################################################
    # test_pendingメソッド
    # 退避と更新の中断記録を見送り、正常な見送り後に排他を待たない。
    ##################################################################################################################################################
    def test_pending(self):
        import os
        with patch.dict(sys.modules, fcntl=Mock(LOCK_EX=1)), patch.object(operation_lock, 'acquire') as acquire, patch.object(weekly.time, 'time', return_value=self.now), patch.object(auto, 'run') as run:
            for label in ('minecraft-backup', 'monthly-restore', 'update'):
                pending = self.state / (label + '-pending.json')
                pending.touch()
                self.assertEqual(0, weekly.scheduled({}, self.state))
                pending.unlink()
            run.assert_not_called()
            acquire.reset_mock()
            with patch.dict(os.environ, LINUX_WEEKLY_TIMER='1', SERVICE_RESULT='success'), patch.object(operations, 'require_controller'), patch.object(operations, 'configure_diagnostics'), patch.object(Path, 'home', return_value=self.state):
                operations.run_operation(Mock(action='recover-backup', resume=True), {})
            acquire.assert_not_called()

    ##################################################################################################################################################
    # test_verified_snapshotメソッド
    # 実際の項目書で週次分を確定し、送信時の改変と別版、不正な発行元を拒む。
    ##################################################################################################################################################
    def test_verified_snapshot(self):
        from confirmation.run import confirmation_suite as suite, confirmation_weekly_proof as proof
        body = suite.CATALOG.read_bytes()
        target = 'a' * 40
        values = dict.fromkeys(auto.WEEKLY, 'OK')
        self.assertEqual(97, len(values))
        digest = proof.digest(body)
        saved = dict(started=self.now - 10, last_completed=self.now, action='weekly', catalog=digest, items={key: dict(status='OK', at=self.now, action='weekly', commit=target) for key in values})
        rows = [dict(id=i['id'], at='', commit='', result='未実施') for i in suite.catalog()]
        with patch.object(auto, 'revision', return_value=target), patch.object(auto, 'history', return_value=saved), patch.object(weekly.time, 'time', return_value=self.now), patch.object(results, 'latest', return_value=rows):
            self.assertFalse(weekly.complete({}, self.state, dict(values, H04='NG'), saved['started'], target, digest))
            self.assertTrue(weekly.complete({}, self.state, values, saved['started'], target, digest))
            disabled = {'features': {'smb': False}}
            optional = dict(values)
            optional.update(dict.fromkeys(proof.MUSIC, '対象なし'))
            self.assertFalse(weekly.complete({}, self.state, optional, saved['started'], target, digest))
            self.assertFalse(weekly.complete(disabled, self.state, values, saved['started'], target, digest))
            self.assertTrue(weekly.complete(disabled, self.state, optional, saved['started'], target, digest))
            off = saved['weekly_proof']
            self.assertTrue(proof.verify(proof.parse(proof.message(off)), off['content'].encode(), body))
            self.assertFalse(proof.verify(dict(off, music=True), off['content'].encode(), body))
            self.assertEqual('OK', saved['items']['W03-01']['status'])
            projected = [dict(row, result='未実施', at='', commit='') for row in rows]
            proof.project(disabled, saved, projected, suite.catalog())
            self.assertEqual(proof.MUSIC_ITEMS, {row['id'] for row in projected if row['result'] == '対象なし'})
            old = dict(saved, music_disabled_at=self.now)
            proof.project({}, old, projected, suite.catalog())
            self.assertTrue(all(row['result'] == '未実施' for row in projected if row['id'] in proof.MUSIC_ITEMS))
            with self.assertRaises(results.SetupError):
                weekly.complete(disabled, self.state, optional, saved['started'], '0'*40, digest)
            with patch.object(auto, 'read', return_value=saved), patch.object(results, 'git_client'), patch.object(results, 'publish') as resend:
                with self.assertRaises(results.SetupError):
                    weekly.retry({}, self.state)
                weekly.retry(disabled, self.state)
                weekly.retry(disabled, self.state)
                resend.assert_called_once()
                self.assertEqual(off, resend.call_args.kwargs['weekly'])
            rows[:] = [dict(id=i['id'], at='', commit='', result='未実施') for i in suite.catalog()]
            self.assertTrue(weekly.complete({}, self.state, values, saved['started'], target, digest))
            frozen = saved['weekly_proof']
            raw = frozen['content'].encode()
            from security.deploy_transport import result_record
            source = Mock(return_value=body)
            result_record(proof.message(frozen), raw, source)
            source.assert_called_once_with('show', target + ':docs/confirmation-test.yml')
            for field, wrong in (('catalog', 'b'*64), ('csv', 'f'*64), ('commit', 'c'*40), ('at', frozen['at']-120)):
                with self.assertRaises(results.SetupError):
                    result_record(proof.message(dict(frozen, **{field: wrong})), raw, source)
            marker = self.state / 'weekly-published.json'
            for data in ('{', json.dumps(dict(at=frozen['at'])), json.dumps(dict(frozen, commit='x'))):
                marker.write_text(data)
                self.assertTrue(weekly.unsent(self.state, saved, self.now))
            with patch.object(auto, 'read', return_value=saved), patch.object(results, 'git_client'), patch.object(results, 'publish', side_effect=[OSError(), raw]) as send:
                with self.assertRaises(OSError):
                    weekly.retry({}, self.state)
                rows.clear()
                self.assertEqual(raw, weekly.retry({}, self.state))
                weekly.retry({}, self.state)
                self.assertEqual([frozen, frozen], [c.kwargs['weekly'] for c in send.call_args_list])
        for case in ('ok', 'author', 'committer', 'branch', 'catalog', 'csv', 'status', 'version', 'time', 'missing'):
            actual = raw
            stamp = dict(frozen)
            commit = dict(author=proof.AUTHOR, committer=proof.AUTHOR)
            if case in ('author', 'committer'):
                commit[case] = dict(proof.AUTHOR, email='other')
            if case == 'time':
                stamp['at'] -= 120
            if case == 'status':
                actual = raw.replace(b',OK,', b',NG,', 1)
            if case == 'version':
                actual = raw.replace(target.encode(), b'b' * 40, 1)
            if case == 'missing':
                actual = raw.rsplit(b'\n', 2)[0]
            stamp['csv'] = proof.digest(actual)
            if case == 'csv':
                actual += b' '
            commit['message'] = proof.message(stamp)
            row = dict(sha='c' * 40, commit=commit)
            replies = [['ref'], [json.dumps(row)], ['d' * 40 if case == 'branch' else target]]
            with self.subTest(case=case), patch.object(weekly_monitor, 'query', side_effect=replies), patch.object(weekly_monitor, 'content', side_effect=[body + b' ' if case == 'catalog' else body, actual]) as read:
                self.assertEqual(case == 'ok', weekly_monitor.succeeded(schedules.deadline(self.now)))
                if case == 'ok':
                    self.assertEqual([target, row['sha']], [call.args[1] for call in read.call_args_list])

    ##################################################################################################################################################
    # test_live_expirationメソッド
    # 成功済みのバッジを再検査し、任意項目も期限切れなら受け入れない。
    ##################################################################################################################################################
    def test_live_expiration(self):
        from confirmation.run import confirmation_suite as suite
        from datetime import timezone
        items = suite.catalog()
        for shift in (0, 1, -8 * 1440, -8 * 1440 - 1):
            rows = [dict(id=key, result='OK', at=datetime.fromtimestamp(self.now + (shift * 60 if key == 'O06-01' else 0), timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), commit='a'*40) for key in set(auto.WEEKLY) | {'S07-01', 'S07-02', 'S07-03'}]
            with patch.object(weekly_monitor, 'content', return_value=results.csv_bytes(rows, items)):
                self.assertEqual(-8 * 1440 <= shift <= 0, weekly_monitor.live_badge(self.now))


if __name__ == '__main__':
    unittest.main()
