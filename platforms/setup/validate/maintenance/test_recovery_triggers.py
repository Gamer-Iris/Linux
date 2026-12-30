######################################################################################################################################################
# ファイル   : test_recovery_triggers.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""登録の各中断点と自動実行の許可範囲を本番へ接続せずに確かめる。"""
import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from maintenance import deferred, recurring, result_recovery as recovery, schedules, weekly
from confirmation.run import confirmation_automatic as auto, confirmation_results as results
from network import weekly_monitor
from security import github_rules as rules
from teardown import teardown
import orchestrate


######################################################################################################################################################
# RegistrationTestsクラス
# 応答が失われても登録された鍵と記録を次の呼出しに引き継ぐ。
######################################################################################################################################################
class RegistrationTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 登録対象を一つの仮想リポジトリに限定する。
    ##################################################################################################################################################
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        (self.home / '.ssh').mkdir()
        (self.home / '.ssh/linux-deploy-ed25519').touch()
        self.settings = {'github': dict(owner='example', repo='Linux', token='fixture')}
        self.public = 'ssh-ed25519 YWJj'
        self.record = None
        self.key = None
        self.stop = None
        self.deletes = []
        self.posts = 0
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch('security.deploy_transport.location'))
        stack.enter_context(patch('security.deploy_transport.owned'))
        stack.enter_context(patch.object(orchestrate, 'github_api', side_effect=self.api))
        stack.enter_context(patch.object(orchestrate, 'command', side_effect=lambda *a, **k: SimpleNamespace(stdout=self.public.encode())))
        stack.enter_context(patch.object(rules, 'deployment', return_value='site'))
        stack.enter_context(patch.object(rules, 'ensure'))
        stack.enter_context(patch('core.automation_runtime.github_api', side_effect=self.api))

    ##################################################################################################################################################
    # interruptメソッド
    # 一度だけ指定した段階で通信が途切れる。
    ##################################################################################################################################################
    def interrupt(self, phase):
        if self.stop == phase:
            self.stop = None
            raise OSError(phase)

    ##################################################################################################################################################
    # apiメソッド
    # 登録済みの対象だけを返し、書込みの順序を検査する。
    ##################################################################################################################################################
    def api(self, path, token='', method='GET', data=None):
        if path == '/meta':
            return {'ssh_keys': ['ssh-ed25519 YWJj']}
        if path.endswith('/Linux'):
            return {'id': 10}
        if '/actions/variables' in path:
            if method == 'GET':
                if self.record is None:
                    raise urllib.error.HTTPError(None, 404, '', None, None)
                return {'value': json.dumps(self.record)}
            plan = json.loads(data['value'])
            if 'id' in plan:
                self.interrupt('receipt')
            self.record = plan
            self.interrupt('registered' if 'id' in plan else 'intent')
            return
        if '/keys?' in path:
            return [self.key] if self.key else []
        if path.endswith('/keys') and method == 'POST':
            self.assertIsNone(self.key)
            self.assertEqual('registering', self.record['status'])
            self.assertEqual(data['title'], self.record['title'])
            self.assertEqual(rules.fingerprint(data['key']), self.record['fingerprint'])
            self.interrupt('before-post')
            self.posts += 1
            self.key = dict(data, id=self.posts)
            self.interrupt('response')
            return self.key
        if self.key is None:
            raise urllib.error.HTTPError(None, 404, '', None, None)
        self.assertTrue(path.endswith('/keys/' + str(self.key['id'])))
        if method == 'DELETE':
            self.interrupt('before-delete')
            self.deletes.append(self.key['id'])
            self.key = None
            self.interrupt('deleted')
            return
        return self.key

    ##################################################################################################################################################
    # test_resumeメソッド
    # 同じ登録入口の再実行だけで旧鍵解除後と応答消失から復帰する。
    ##################################################################################################################################################
    def test_resume(self):
        for phase in ('intent', 'before-post', 'response', 'receipt', 'registered', 'before-delete', 'deleted'):
            with self.subTest(phase=phase):
                self.key = self.record = None
                self.posts = 0
                self.deletes.clear()
                self.public = 'ssh-ed25519 YWJj'
                orchestrate.deploy_key(self.settings, self.home)
                self.public = 'ssh-ed25519 ZGVm'
                self.stop = phase
                with self.assertRaises(OSError):
                    orchestrate.deploy_key(self.settings, self.home)
                orchestrate.deploy_key(self.settings, self.home)
                self.assertEqual(2, self.posts)
                self.assertEqual([1], self.deletes)
                self.assertEqual(self.record['id'], self.key['id'])
                self.assertNotIn('status', self.record)

    ##################################################################################################################################################
    # test_foreignメソッド
    # 登録中でも所有者、指紋、題名、権限の違う鍵は採用も解除もしない。
    ##################################################################################################################################################
    def test_foreign(self):
        self.stop = 'receipt'
        with self.assertRaises(OSError):
            orchestrate.deploy_key(self.settings, self.home)
        original = self.key
        plan = self.record
        for key, record in (({'title': 'human'}, {}), ({'key': 'ssh-ed25519 ZGVm'}, {}), ({'read_only': True}, {}), ({'read_only': True, 'key': 'ssh-ed25519 ZGVm'}, {}), ({}, {'site': 'other'}), ({}, {'repository': 9})):
            self.key = dict(original, **key)
            self.record = dict(plan, **record)
            with self.assertRaises((ValueError, orchestrate.SetupError)):
                orchestrate.deploy_key(self.settings, self.home)
            self.assertEqual([], self.deletes)
            self.assertEqual(1, self.posts)
            self.assertNotIn('id', self.record)

    ##################################################################################################################################################
    # test_teardown_resumeメソッド
    # 解体の再開で解除済みの鍵や登録途中の鍵を識別する。
    ##################################################################################################################################################
    def test_teardown_resume(self):
        for pending in (False, True):
            for phase in ('before-delete', 'deleted'):
                self.record = self.key = None
                if pending:
                    self.stop = 'response'
                    with self.assertRaises(OSError):
                        orchestrate.deploy_key(self.settings, self.home)
                else:
                    orchestrate.deploy_key(self.settings, self.home)
                self.stop = phase
                path = self.home / 'teardown.json'
                saved = dict(baselines={}, completed=0)
                teardown.retire_writer(self.settings, saved, path)
                resumed = json.loads(path.read_text())
                resumed['completed'] = 1
                teardown.retire_writer(self.settings, resumed, path)
                self.assertTrue(resumed['writer_checked'])
                self.assertIsNone(self.key)
                self.assertEqual(self.posts, len(self.deletes))
                self.public = 'ssh-ed25519 ZGVm' if self.public.endswith('YWJj') else 'ssh-ed25519 YWJj'
                orchestrate.deploy_key(self.settings, self.home)
                self.assertEqual(self.record['id'], self.key['id'])
                self.assertEqual(self.public, self.key['key'])
                rules.retire(self.settings['github'], self.api, 'site', self.record)


######################################################################################################################################################
# TriggerTestsクラス
# 復帰判定と定期点検を同じ台帳と排他の下で確かめる。
######################################################################################################################################################
class TriggerTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 監視対象の状態を各試験で独立させる。
    ##################################################################################################################################################
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        (self.state / 'operations-ready').touch()
        self.now = datetime(2027, 4, 1, 8, 35, tzinfo=schedules.JST).timestamp()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(sys.modules, fcntl=Mock(LOCK_EX=1)))
        self.clock = stack.enter_context(patch.object(weekly.time, 'time', return_value=self.now))
        self.home = stack.enter_context(patch.object(deferred, 'home', return_value=True))
        stack.enter_context(patch('core.operation_lock.acquire'))
        self.start = stack.enter_context(patch('core.automation_runtime.privileged'))
        self.history = stack.enter_context(patch.object(auto, 'history', return_value={}))

    ##################################################################################################################################################
    # test_resumeメソッド
    # 本体の台帳を使い、保守の解除と復帰検査の完了を待ってから再予約する。
    ##################################################################################################################################################
    def test_resume(self):
        marker = self.state / 'confirmation-maintenance.json'
        marker.write_text(json.dumps({'maintenance_until': int(self.now + 600)}))
        weekly.scheduled({}, self.state)
        with deferred.ledger(self.state) as rows:
            item = rows[deferred.WEEKLY]
            self.assertEqual('保守中', item['reason'])
            self.assertEqual('confirmation-automatic.json', item['reference'])
        self.clock.return_value = self.now + 33900
        weekly.reschedule({}, self.state)
        marker.unlink()
        self.home.return_value = False
        weekly.reschedule({}, self.state)
        self.home.return_value = True
        deferred.return_checks(self.state)
        weekly.reschedule({}, self.state)
        self.start.assert_not_called()
        for key in ('backup', 'restore-verify'):
            deferred.completed(self.state, key, self.clock.return_value)
        weekly.reschedule({}, self.state)
        self.start.assert_called_once_with({}, ['systemctl', 'start', '--no-block', 'linux-confirmation.service'], timeout=30)
        with patch.object(auto, 'run', return_value={'x': 'NG'}), patch.object(auto, 'dispatch_result'):
            self.assertEqual(1, weekly.scheduled({}, self.state))
        with deferred.ledger(self.state) as rows:
            self.assertIn(deferred.WEEKLY, rows)
        self.history.side_effect = [{}, {'last_weekly': self.clock.return_value}]
        with patch.object(auto, 'run', return_value={'x': 'OK'}), patch.object(auto, 'dispatch_result'):
            self.assertEqual(0, weekly.scheduled({}, self.state))
        with deferred.ledger(self.state) as rows:
            self.assertEqual({}, rows)

    ##################################################################################################################################################
    # test_guardメソッド
    # 復旧地点の不明、時間外、保留作業、同週成功で試験を再実行しない。
    ##################################################################################################################################################
    def test_guard(self):
        weekly.hold(self.state, '排他取得不可')
        for minute in (0, 205, 350, 360, 585):
            self.clock.return_value = self.now + minute * 60
            weekly.reschedule({}, self.state)
        self.clock.return_value = self.now + 33900
        self.home.side_effect = OSError()
        weekly.reschedule({}, self.state)
        self.home.side_effect = None
        trial = self.state / 'game-trial-cleanup.json'
        trial.touch()
        weekly.reschedule({}, self.state)
        trial.unlink()
        self.history.return_value = {'last_weekly': self.now}
        weekly.reschedule({}, self.state)
        self.start.assert_not_called()
        with deferred.ledger(self.state) as rows:
            self.assertNotIn(deferred.WEEKLY, rows)

    ##################################################################################################################################################
    # test_only_repeatableメソッド
    # 反復対象以外の構築復旧と危険操作を定期処理の呼出先から除外する。
    ##################################################################################################################################################
    def test_only_repeatable(self):
        import confirmation.run
        repeat = set('H07-01 K07-01 N05-01 N05-02 N05-06 S08-01 S08-02 S08-04 S08-05 B09-01 B09-02'.split())
        once = set('H08-01 K06-01 K07-02 S08-06 R08-01 R08-03'.split())
        forbidden = set('N05-04 H07-03 H08-03 H08-04 H08-05 R07-01 R08-04 R09-01 R09-02 R09-03 M11-04 R04-03 R04-04'.split())
        self.assertEqual(repeat, set().union(*recurring.EVENTS.values()))
        (self.state / 'production-published.json').touch()
        proof = {'anchor': {'started': self.now}, 'observed': self.now}
        evidence = Mock()
        records = Mock()
        records.storage.return_value = ('folder', 'secret')
        records.load.return_value = proof
        records.read.return_value = True
        evidence.observations.side_effect = lambda settings, state, ids: {ids[0]: True}
        with patch.object(confirmation.run, 'confirmation_evidence', evidence, create=True), patch.object(confirmation.run, 'confirmation_records', records, create=True), patch.object(results, 'save_latest') as save:
            for source in ('weekly', 'health'):
                self.assertEqual(set(recurring.EVENTS[source]), set(recurring.observe({}, self.state, source)))
            for source in forbidden | once:
                self.assertEqual({}, recurring.observe({}, self.state, source))
            seen = {call.args[2] for call in records.read.call_args_list}
            seen.update(call.args[2][0] for call in evidence.observations.call_args_list)
            self.assertEqual(repeat, seen)
            self.assertFalse(seen.intersection(forbidden | once))
            for event in ('degraded-daily', 'degraded-minecraft', 'publish', 'policy', 'watch', 'home', 'hosts'):
                self.assertEqual(set(recurring.EVENTS[event]), set(recurring.observe({}, self.state, event, started=self.now)))
            self.assertTrue(save.called)
            records.begin.assert_not_called()
            records.finish.assert_not_called()

    ##################################################################################################################################################
    # test_generationメソッド
    # 別世代の証跡と操作開始前の証跡で成功を更新しない。
    ##################################################################################################################################################
    def test_generation(self):
        records = Mock()
        records.storage.return_value = ('folder', 'secret')
        records.load.return_value = dict(anchor=dict(started=10, generation='one'), observed=12)
        for started, anchor in ((11, None), (10, {'started': 10, 'generation': 'two'})):
            self.assertEqual((None, None), recurring.recorded(records, {}, self.state, 'B09-01', started, anchor))
        records.read.assert_not_called()
        records.read.return_value = True
        self.assertEqual((True, 12), recurring.recorded(records, {}, self.state, 'B09-01', 10, None))

    ##################################################################################################################################################
    # test_ciメソッド
    # CI未完了、通信失敗、対象版変更を経て取得した場合だけ再送する。
    ##################################################################################################################################################
    def test_ci(self):
        pending = self.state / recovery.CI
        outbox = self.state / recovery.OUTBOX
        with patch.object(auto, 'revision', return_value='a' * 40) as revision, patch.object(auto, 'pr_results') as fetch, patch.object(auto, 'notice') as warn, patch('confirmation.run.confirmation_suite.catalog', return_value=[dict(id='A', execution_class='自動（PR）')]):
            recovery.ci({}, self.state)
            self.assertTrue(pending.exists())
            self.assertFalse(outbox.exists())
            self.clock.return_value += 21600
            fetch.side_effect = OSError()
            recovery.ci({}, self.state)
            warn.assert_called_once()
            self.assertEqual(self.now, json.loads(pending.read_text())['since'])
            revision.return_value = 'b' * 40
            fetch.side_effect = lambda *args: pending.unlink()
            self.history.return_value = {'items': {'A': dict(commit='a' * 40, action='PR')}}
            recovery.ci({}, self.state)
            self.assertTrue(pending.exists())
            self.assertFalse(outbox.exists())
            self.history.return_value['items']['A']['commit'] = 'b' * 40
            recovery.ci({}, self.state)
            self.assertFalse(pending.exists())
            self.assertTrue(outbox.exists())
            fetch.reset_mock()
            recovery.ci({}, self.state)
            fetch.assert_not_called()

    ##################################################################################################################################################
    # test_badgeメソッド
    # badge失敗時は同じ公開予約を再利用し成功後は次の障害を受け付ける。
    ##################################################################################################################################################
    def test_badge(self):
        outbox = self.state / recovery.OUTBOX
        (self.state / 'confirmation-automatic.json').write_text('{}')
        run = dict(id=33, status='completed', head_branch='main', conclusion='failure')
        with patch('versions.version_health.github', return_value={'workflow_runs': [run]}):
            recovery.badge({}, self.state)
            self.assertTrue(outbox.is_file())
            outbox.unlink()
            recovery.badge({}, self.state)
            self.assertFalse(outbox.exists())
            self.clock.return_value += 86400
            recovery.badge({}, self.state)
            self.assertTrue(outbox.is_file())
            outbox.unlink()
            run['conclusion'] = 'success'
            recovery.badge({}, self.state)
            run['conclusion'] = 'cancelled'
            recovery.badge({}, self.state)
            self.assertTrue(outbox.is_file())

    ##################################################################################################################################################
    # test_web_noticeメソッド
    # 同時故障、別の項目の復帰、日をまたぐ再報と通知失敗を確かめる。
    ##################################################################################################################################################
    def test_web_notice(self):
        import yaml
        flow = Path(__file__).resolve().parents[4] / '.github/workflows/public-health.yml'
        steps = yaml.safe_load(flow.read_text(encoding='utf-8'))['jobs']['check']['steps']
        for key in ('web1', 'web2', 'web3', 'web4'):
            upload, = [step for step in steps if 'steps.web.outputs.' + key in step.get('if', '')]
            self.assertIn('always()', upload['if'])
            self.assertEqual('weekly-' + key + '-${{ steps.web.outputs.' + key + ' }}', upload['with']['name'])
        from network import external_monitor as web
        output = self.state / 'web'
        record = self.state / 'monitor'
        record.write_text(web.intent_text('open'))
        env = dict(MONITOR_DELIVERY='', LINUX_PUBLIC_URLS='[]', GITHUB_OUTPUT=str(output), RUNNER_TEMP=str(self.state), LINUX_MONITOR_DISCORD='fixture')
        saved = {}
        with patch.dict(os.environ, env), patch.object(web, 'STATE', record), patch.object(web, 'expectations', return_value=True), patch.object(web, 'check', return_value=[1, 3]) as check, patch.object(weekly_monitor, 'last_sent', side_effect=lambda key: saved.get(key, 0)), patch.object(weekly_monitor, 'notify') as send, patch.object(web, 'notify'):
            send.side_effect = OSError()
            self.assertEqual(1, web.main())
            self.assertFalse(output.exists())
            send.side_effect = None
            self.assertEqual(1, web.main())
            saved.update({'web1-warning': self.now, 'web3-warning': self.now})
            self.assertEqual(1, web.main())
            self.assertEqual(2, send.call_count)
            check.return_value = [3]
            self.clock.return_value += 86400
            self.assertEqual(1, web.main())
            saved.update({'web1-recovery': self.now + 86400, 'web3-warning': self.now + 86400})
            check.return_value = []
            self.assertEqual(0, web.main())
            self.assertEqual(output.read_text().splitlines(), ['web1=warning', 'web3=warning', 'web1=recovery', 'web3=warning', 'web3=recovery'])

    ##################################################################################################################################################
    # test_badge_noticeメソッド
    # Discordの失敗は次回再送し、警告と復帰の送達記録を分離する。
    ##################################################################################################################################################
    def test_badge_notice(self):
        output = self.state / 'out'
        with patch.object(weekly_monitor, 'live_badge', return_value=True), patch.dict(os.environ, MONITOR_KIND='badge', AUTOMATION_STATE='{"production":true}', GITHUB_OUTPUT=str(output), RUNNER_TEMP=str(self.state), LINUX_MONITOR_DISCORD='fixture'), patch.object(weekly_monitor, 'last_sent', return_value=0) as sent, patch.object(weekly_monitor, 'query', return_value=['failure']) as query, patch.object(weekly_monitor, 'notify', side_effect=[OSError(), None, None]) as notify:
            with self.assertRaises(OSError):
                weekly_monitor.main()
            self.assertFalse(output.exists())
            weekly_monitor.main()
            sent.side_effect = [self.now, 0, self.now, 0, self.now, self.now + 1]
            weekly_monitor.main()
            query.return_value = ['success']
            weekly_monitor.main()
            weekly_monitor.main()
            self.assertEqual(['kind=badge-warning', 'kind=badge-recovery'], output.read_text().splitlines())
            self.assertEqual(3, notify.call_count)
            self.assertFalse(query.call_args.kwargs['paginate'])
            self.assertTrue(query.call_args.args[0].startswith('actions/workflows/confirmation-production.yml/'))

    ##################################################################################################################################################
    # test_running_ciメソッド
    # CIの実行が未完了のまま戻った場合に実際の取込関数で次回を予約する。
    ##################################################################################################################################################
    def test_running_ci(self):
        pending = self.state / recovery.CI
        sha = 'c' * 40
        run = dict(head_sha=sha, head_branch='main', event='push', status='in_progress')
        with patch.object(auto, 'revision', return_value=sha), patch('versions.version_health.github', return_value={'workflow_runs': [run]}) as github, patch.object(results, 'save_latest') as save:
            recovery.changed(self.state)
            recovery.ci({}, self.state)
            self.assertEqual(sha, json.loads(pending.read_text())['commit'])
            self.assertIn('head_sha=' + sha, github.call_args.args[1])
            save.assert_not_called()
            self.assertFalse((self.state / recovery.OUTBOX).exists())

    ##################################################################################################################################################
    # test_isolated_againメソッド
    # 再予約後に再隔離された場合は試験を実行せず、台帳を残す。
    ##################################################################################################################################################
    def test_isolated_again(self):
        weekly.hold(self.state, '保守中')
        self.clock.return_value = self.now + 33900
        weekly.reschedule({}, self.state)
        self.start.assert_called_once()
        self.home.return_value = False
        with patch.object(auto, 'run') as run:
            weekly.scheduled({}, self.state)
            run.assert_not_called()
        with deferred.ledger(self.state) as rows:
            self.assertEqual('waiting', rows[deferred.WEEKLY]['status'])

    ##################################################################################################################################################
    # test_retry_publicationメソッド
    # CIの取得障害と無関係に既存の公開待ちを監視から再送する。
    ##################################################################################################################################################
    def test_retry_publication(self):
        path = self.state / recovery.OUTBOX
        (self.state / 'confirmation-automatic.json').write_text('{}')
        row = dict(id=11, head_branch='main', status='completed', conclusion='failure')
        reply = dict(id=7, workflow_runs=[row])
        with patch('versions.version_health.github', return_value=reply), patch.object(auto, 'revision', side_effect=OSError()), patch.object(auto, 'schedule_notice'), patch('confirmation.recovery.confirmation_cleanup.cleanup'), patch('core.automation_runtime.command'), patch.object(results, 'git_client', return_value=Mock()), patch.object(results, 'latest'), patch.object(results, 'publish', side_effect=[OSError(), None]) as publish:
            recovery.recover({}, self.state)
            self.assertTrue(path.is_file())
            auto.watch({}, self.state)
            self.assertTrue(path.is_file())
            auto.watch({}, self.state)
            self.assertFalse(path.exists())
            self.assertEqual(2, publish.call_count)

    ##################################################################################################################################################
    # test_operation_anchorsメソッド
    # 同一の作業と世代を指定し、実測がない項目を以前の結果で補わない。
    ##################################################################################################################################################
    def test_operation_anchors(self):
        from confirmation.run import confirmation_records as records
        from maintenance import recurring
        for event in ('home', 'onboot', 'hosts', 'policy', 'placement', 'degraded-daily', 'degraded-minecraft', 'watch'):
            with patch.object(records, 'begin', side_effect=lambda s, p, key, run, gen: dict(item=key, run=run, generation=gen, started=self.now)), patch.object(records, 'finish') as finish, patch.object(recurring.time, 'time', return_value=self.now), patch.object(recurring, 'observe') as observe:
                context = recurring.begin({}, self.state, event, 'run', 'generation')
                keys = set(recurring.EVENTS[event]) - set(recurring.WATCH)
                facts = {key: {'observed': 1} for key in keys}
                recurring.finish({}, self.state, context, facts)
                self.assertEqual(len(keys), finish.call_count)
                observe.assert_called_once_with({}, self.state, event, started=self.now, anchors=context['anchors'])
                if keys:
                    with self.assertRaises(ValueError):
                        recurring.finish({}, self.state, dict(context, generation='old'), facts)
                    recurring.finish({}, self.state, context, {})
                    self.assertEqual({}, observe.call_args.kwargs['anchors'])


if __name__ == '__main__':
    unittest.main()
