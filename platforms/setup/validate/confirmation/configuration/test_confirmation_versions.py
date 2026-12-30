######################################################################################################################################################
# ファイル   : test_confirmation_versions.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""更新試験の世代・設定・清掃の拒否条件を合成記録で確認する。"""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.configuration import confirmation_versions as versions
from security.ssh_keys import SetupError


######################################################################################################################################################
# VersionObservationTestsクラス
# 過去の成功や途中記録を今回の合格にしない。
######################################################################################################################################################
class VersionObservationTests(unittest.TestCase):
    ##################################################################################################################################################
    # fixtureメソッド
    # 前後の退避世代が異なる完了記録を作る。
    ##################################################################################################################################################
    def fixture(self):
        start = {'schema': 1, 'test_run': 'test-' + 'a' * 32, 'commit': 'b' * 40, 'existing': [], 'started': 1}
        plan = {'run': '20270103T000000Z-abcdef12', 'commit': 'b' * 40, 'previous_commit': 'a' * 40, 'cluster_uid': 'cluster', 'phase': 'complete', 'complete': list(versions.ORDER), 'after_settings': 'c' * 64, 'backup': '20270103T000001Z-abcdef12', 'after_backup': '20270103T000002Z-abcdef12'}
        summary = {'run': plan['run'], 'commit': plan['commit'], 'complete': True, 'settings_sha256': plan['after_settings'], 'backup': plan['backup']}
        return start, plan, summary

    ##################################################################################################################################################
    # test_current_different_unreadable_and_interruptedメソッド
    # 正常・違い・不足・途中失敗を独立して判定する。
    ##################################################################################################################################################
    def test_current_different_unreadable_and_interrupted(self):
        start, plan, summary = self.fixture()
        versions.validate(start, plan, summary, 'c' * 64, 'cluster')
        for field, value in [('commit', 'd' * 40), ('cluster_uid', 'foreign'), ('after_settings', 'e' * 64), ('phase', 'applications'), ('complete', versions.ORDER[:-1]), ('after_backup', plan['backup'])]:
            with self.subTest(field=field):
                bad = dict(plan, **{field: value})
                with self.assertRaises(SetupError):
                    versions.validate(start, bad, summary, 'c' * 64, 'cluster')
        with self.assertRaises(SetupError):
            versions.validate(dict(start, existing=[plan['run']]), plan, summary, 'c' * 64, 'cluster')
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises((OSError, SetupError)):
                versions.observe(Path(temporary))

    ##################################################################################################################################################
    # test_cleanup_and_foreign_recordメソッド
    # 読めない記録や他の記録を消さず、自分の記録だけを回収する。
    ##################################################################################################################################################
    def test_cleanup_and_foreign_record(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            path = state / 'confirmation-upgrade.json'
            path.write_text('{}')
            with patch.object(versions, 'private_json', return_value={'schema': 1, 'test_run': 'foreign'}):
                with self.assertRaises(SetupError):
                    versions.cleanup(state)
            self.assertTrue(path.exists())
            with patch.object(versions, 'private_json', side_effect=OSError('unreadable')):
                with self.assertRaises(OSError):
                    versions.cleanup(state)
            with patch.object(versions, 'private_json', return_value={'schema': 1, 'test_run': 'test-' + 'a' * 32}):
                versions.cleanup(state)
            self.assertFalse(path.exists())
            versions.cleanup(state)

    ##################################################################################################################################################
    # test_proposal_current_old_changed_unreadable_and_cleanupメソッド
    # 実workflowの照合、過去・相違・読取失敗・清掃を確認する。
    ##################################################################################################################################################
    def test_proposal_current_old_changed_unreadable_and_cleanup(self):
        from confirmation.configuration import confirmation_proposals as proposals
        import base64
        settings = {'github': {'owner': 'fixture', 'repo': 'Linux'}}
        start = {'schema': 1, 'test_run': 'test-' + 'a' * 32, 'started': 1, 'prior': 1, 'commit': 'b' * 40, 'observed': []}
        run = {'id': 2, 'created_at': '2027-01-03T00:00:00Z', 'head_sha': 'b' * 40}
        pull = {'number': 7, 'head': {'sha': 'c' * 40}}
        from versions.version_proposal import fingerprint
        lock = {'fixture': 'candidate'}
        candidate = fingerprint(lock)
        lock['proposal'] = {'fingerprint': candidate}
        content = {'content': base64.b64encode(json.dumps(lock).encode()).decode()}
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            with patch.object(proposals, 'private_json', return_value=start), patch.object(proposals, 'latest', return_value=(run, pull)), patch.object(proposals, 'artifact', return_value={'fingerprint': candidate, 'components': [{'status': 'candidate'}]}), patch.object(proposals, 'github', return_value=content), patch.object(proposals, 'private_write'):
                result = proposals.observe(settings, state)
                self.assertEqual('OK', result['O06-01']['status'])
                self.assertNotEqual('OK', result['O06-02']['status'])
                with patch.object(proposals, 'latest', return_value=(run, None)), patch.object(proposals, 'artifact', return_value={'components': [{'status': 'unchanged'}]}):
                    for filename in ('confirmation-proposal.json', 'confirmation-proposal-auto.json'):
                        empty = proposals.observe(settings, state, filename)
                        self.assertEqual({'対象なし'}, {row['status'] for row in empty.values()})
                with patch.object(proposals, 'artifact', return_value={'fingerprint': candidate, 'components': [{'status': 'candidate'}, {'status': 'group-review-required'}]}):
                    self.assertEqual('未確認', proposals.observe(settings, state)['O06-01']['status'])
                run['id'] = 3
                self.assertEqual('OK', proposals.observe(settings, state)['O06-02']['status'])
                run['head_sha'] = 'e' * 40
                with self.assertRaises(SetupError):
                    proposals.observe(settings, state)
                run['head_sha'] = 'b' * 40
                run['id'] = 1
                with self.assertRaises(SetupError):
                    proposals.observe(settings, state)
            with self.assertRaises((SetupError, OSError)):
                proposals.observe(settings, state)
            (state / 'confirmation-proposal.json').write_text('{}')
            with patch.object(proposals, 'private_json', return_value=start):
                proposals.cleanup(state)
            self.assertFalse((state / 'confirmation-proposal.json').exists())

    ##################################################################################################################################################
    # test_periodic_success_failed_create_wrong_owner_and_cleanupメソッド
    # 二つの実テンプレートの実行と、途中失敗でも清掃する境界を確認する。
    ##################################################################################################################################################
    def test_periodic_success_failed_create_wrong_owner_and_cleanup(self):
        import apps
        from confirmation.recovery import confirmation_cleanup
        from unittest.mock import Mock
        cron = {'metadata': {'name': 'minecraft-rcon-bluemap-reload'}, 'spec': {'suspend': True, 'jobTemplate': {'spec': {'template': {'spec': {'containers': []}}}}}}

        ##############################################################################################################################################
        # resource 関数
        # 実テンプレートと今回のJobの所属を返す。
        ##############################################################################################################################################
        def resource(kind, name, namespace):
            if kind == 'cronjob':
                value = copy.deepcopy(cron)
                value['metadata']['name'] = name
                return value
            return {'metadata': {'annotations': {'confirmation-owner': 'a' * 32}}, 'status': {'succeeded': 1}}
        with tempfile.TemporaryDirectory() as temporary, patch.object(versions.uuid, 'uuid4', return_value=Mock(hex='a' * 32)), patch.object(apps, 'resource', side_effect=resource), patch.object(apps, 'kubectl') as command, patch.object(confirmation_cleanup, 'remember'), patch.object(confirmation_cleanup, 'cleanup') as cleanup:
            self.assertEqual('OK', versions.periodic(Path(temporary))['O10-02']['status'])
            self.assertEqual(1, cleanup.call_count)
            command.return_value.stdout = b''
            versions.periodic(Path(temporary), manual=True)
            self.assertEqual(2, cleanup.call_count)
            self.assertIn('logs', command.call_args.args)
            script = (Path(__file__).resolve().parents[5] / "platforms/setup/tools/minecraft-maintenance.sh").read_text(encoding='utf-8')
            self.assertIn('periodic(Path(sys.argv[1]), manual=True)', script)
            with patch.dict(cron['spec'], suspend=False), self.assertRaises(SetupError):
                versions.periodic(Path(temporary))
            cleanup.reset_mock()
            with patch.object(apps, 'resource', side_effect=lambda kind, name, namespace: resource(kind, name, namespace) if kind == 'cronjob' else {'metadata': {'annotations': {'confirmation-owner': 'foreign'}}, 'status': {'succeeded': 1}}):
                with self.assertRaises(SetupError):
                    versions.periodic(Path(temporary))
            cleanup.assert_called_once()
            cleanup.reset_mock()
            command.side_effect = SetupError('create interrupted')
            with self.assertRaises(SetupError):
                versions.periodic(Path(temporary))
            cleanup.assert_called_once()

    ##################################################################################################################################################
    # test_notification_relay_is_not_a_receiptメソッド
    # 中継の送信成功だけをDiscordの実受信にしない。
    ##################################################################################################################################################
    def test_notification_relay_is_not_a_receipt(self):
        from confirmation.configuration import confirmation_version_notice
        from versions import version_health
        with tempfile.TemporaryDirectory() as temporary, patch.object(version_health, 'check'), patch('confirmation.recovery.confirmation_operations.private_json', side_effect=lambda path: json.loads(path.read_text())):
            result = confirmation_version_notice.observe({'appnotice': {'enabled': True}}, Path(temporary))
            self.assertTrue(all(row['status'] != 'OK' for row in result.values()))
            confirmation_version_notice.cleanup(Path(temporary))

    ##################################################################################################################################################
    # test_portable_ssh_selection_and_permissionsメソッド
    # Windowsの選択とACLの境界を、接続せずに本体関数へ通す。
    ##################################################################################################################################################
    def test_portable_ssh_selection_and_permissions(self):
        import types
        from security import ssh_client
        from teardown import teardown
        from tools import collect_keys
        from unittest.mock import Mock
        self.assertIs(teardown.select_ssh, collect_keys.select_ssh)
        with patch.object(ssh_client, 'os', types.SimpleNamespace(name='nt', environ={})), patch.object(ssh_client.shutil, 'which', return_value='fixture-ssh'), patch.object(ssh_client.Path, 'is_file', return_value=True):
            self.assertEqual('fixture-ssh', ssh_client.select_ssh())
            with patch.object(ssh_client.shutil, 'which', return_value=None):
                self.assertTrue(ssh_client.select_ssh().replace(chr(92), '/').endswith('/Git/usr/bin/ssh.exe'))
            with patch.object(ssh_client.Path, 'is_file', return_value=False):
                with self.assertRaises(SetupError):
                    ssh_client.select_ssh()
            file = Mock()
            file.is_symlink.return_value = False
            file.is_file.return_value = True
            with patch('subprocess.run', return_value=Mock(returncode=0)):
                ssh_client.private_file(file)
            with patch('subprocess.run', return_value=Mock(returncode=1)):
                with self.assertRaises(SetupError):
                    ssh_client.private_file(file)
            with patch('subprocess.run', side_effect=OSError('unreadable')):
                with self.assertRaises((OSError, SetupError)):
                    ssh_client.private_file(file)

    ##################################################################################################################################################
    # test_node_order_ready_failure_and_resumeメソッド
    # 本体のnode順、退避、Readyと版の相違、途中失敗からの再開を確認する。
    ##################################################################################################################################################
    def test_node_order_ready_failure_and_resume(self):
        from versions import upgrade_runtime as runtime
        from contextlib import ExitStack
        from unittest.mock import Mock
        old = {'kubernetes': {'version': '1.35.0'}, 'runtime_binaries': {}, 'versions': {}}
        target = dict(old, kubernetes={'version': '1.36.0'})
        for failure in ('none', 'drain', 'version', 'read', 'command'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
                plan = {'before_lock': old, 'target_lock': target}
                events = []
                remote = Mock()
                remote.run.side_effect = OSError('interrupted') if failure == 'command' else None
                stack.enter_context(patch.object(runtime, 'Remote', return_value=remote))
                stack.enter_context(patch.object(runtime, 'ceph'))
                drain = stack.enter_context(patch.object(runtime, 'drain_node', return_value=failure != 'drain'))
                reader = stack.enter_context(patch.object(runtime.apps, 'resource', return_value={'status': {'nodeInfo': {'kubeletVersion': 'v1.35.0' if failure == 'version' else 'v1.36.0'}}}))
                if failure == 'read':
                    reader.side_effect = OSError('unreadable')
                command = stack.enter_context(patch.object(runtime.apps, 'kubectl', side_effect=lambda *args, **kwargs: events.append(args)))
                save = Mock()
                if failure != 'none':
                    with self.assertRaises((SetupError, OSError)):
                        runtime.update_nodes({}, Path(temporary), plan, save)
                    self.assertEqual(['ubuntu-101'], list(plan['nodes']))
                    self.assertFalse(plan['nodes']['ubuntu-101'].get('complete', False))
                    self.assertFalse(any(event[0] == 'uncordon' for event in events))
                remote.run.side_effect = None
                drain.return_value = True
                reader.side_effect = None
                reader.return_value = {'status': {'nodeInfo': {'kubeletVersion': 'v1.36.0'}}}
                runtime.update_nodes({}, Path(temporary), plan, save)
                self.assertEqual(list(runtime.NODES), list(plan['nodes']))
                self.assertTrue(all(item['complete'] for item in plan['nodes'].values()))
                self.assertEqual(list(runtime.NODES), [event[1] for event in events if event[0] == 'uncordon'])
                self.assertTrue(all(any(event[:3] == ('wait', '--for=condition=Ready', 'node/' + node) for event in events) for node in runtime.NODES))
                before = remote.run.call_count
                runtime.update_nodes({}, Path(temporary), plan, save)
                self.assertEqual(before, remote.run.call_count)
            self.assertFalse(Path(temporary).exists())

    ##################################################################################################################################################
    # test_catalog_sync_changes_all_copies_in_isolationメソッド
    # 隔離した台帳の採用値を変え、全写しの更新・再照合・清掃を確認する。
    ##################################################################################################################################################
    def test_catalog_sync_changes_all_copies_in_isolation(self):
        import shutil
        from versions import version_catalog
        from validate.maintenance.test_optional_services import TemporaryWorkspace
        source = Path(__file__).resolve().parents[5]
        lock = json.loads((source / version_catalog.LOCK).read_text(encoding='utf-8'))
        with TemporaryWorkspace() as temporary:
            target = Path(temporary)
            names = set(lock['catalog']['bindings']) | set(lock['catalog'].get('file_locks', {})) | {row['path'] for row in lock['catalog']['structured']} | set(version_catalog.GENERATED) | {version_catalog.LOCK, 'platforms/kubernetes/apps/minecraft/minecraft-jar-lock.yml'}
            for name in names:
                file = target / name
                file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / name, file)
            listed = [target / name for name in names if name not in version_catalog.GENERATED and Path(name).name not in version_catalog.EXCLUDED_FILES]
            lock['versions']['yq'] = 'v0.0.1'
            (target / version_catalog.LOCK).write_text(json.dumps(lock), encoding='utf-8')
            with patch.object(version_catalog, 'files', return_value=listed):
                with self.assertRaises(SetupError):
                    version_catalog.synchronize(target)
                self.assertGreater(version_catalog.synchronize(target, write=True), 0)
                self.assertEqual(0, version_catalog.synchronize(target))
        self.assertFalse(target.exists())

    ##################################################################################################################################################
    # test_refusal_live_state_and_failure_boundariesメソッド
    # 実拒否の前後、相違、読取不能、意図しない成功と記録の残存を確認する。
    ##################################################################################################################################################
    def test_refusal_live_state_and_failure_boundaries(self):
        import apps
        from versions import upgrade
        from versions import version_health
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            setting = state / 'fixture.yml'
            setting.write_text('synthetic')
            with patch.object(apps, 'SETTINGS', setting), patch.object(upgrade, 'deployed_revision', return_value='a' * 40), patch.object(upgrade.argocd_apply, 'approved_revision', return_value='b' * 40), patch.object(upgrade, 'release_at', return_value={}), patch.object(version_health, 'actual', return_value=[]), patch.object(upgrade, 'run', side_effect=SetupError('更新を開始していません')) as run:
                self.assertEqual('OK', versions.refused({}, state)['O07-01']['status'])
                self.assertEqual([setting], list(state.iterdir()))
                with patch.object(upgrade, 'deployed_revision', side_effect=['a' * 40, 'c' * 40]):
                    with self.assertRaises(SetupError):
                        versions.refused({}, state)
                run.side_effect = OSError('unreadable')
                with self.assertRaises(OSError):
                    versions.refused({}, state)
                run.side_effect = SetupError('interrupted before input')
                with self.assertRaises(SetupError):
                    versions.refused({}, state)
                run.side_effect = None
                with self.assertRaises(SetupError):
                    versions.refused({}, state)
                (state / 'upgrade-pending.json').write_text('{}')
                with self.assertRaises(SetupError):
                    versions.refused({}, state)
                self.assertTrue((state / 'upgrade-pending.json').exists())

    ##################################################################################################################################################
    # test_rollback_pending_source_and_restore_identityメソッド
    # 途中世代の復元を照合し、別世代・旧記録・読取失敗を成功にしない。
    ##################################################################################################################################################
    def test_rollback_pending_source_and_restore_identity(self):
        import apps
        from versions import version_health
        from game.minecraft import minecraft_initial
        from confirmation.recovery import confirmation_operations
        from contextlib import ExitStack
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            setting = state / 'fixture.yml'
            setting.write_text('synthetic')
            (state / 'cluster-uid').write_text('cluster')
            start, plan, summary = self.fixture()
            plan.update(before_lock={}, phase='platform')
            record = state / 'upgrades' / plan['run'] / 'versions_rollback.yml'
            record.parent.mkdir(parents=True)
            record.write_text('previous_commit: ' + plan['previous_commit'])
            restored = state / 'operations' / 'latest' / 'restore-complete.json'
            restored.parent.mkdir(parents=True)
            restored.write_text('{}')
            pending = state / 'upgrade-pending.json'
            pending.write_text('{}')
            values = {'confirmation-upgrade.json': start, 'upgrade-pending.json': plan, 'restore-complete.json': {'source_run': plan['backup']}}
            with ExitStack() as stack:
                stack.enter_context(patch.object(apps, 'SETTINGS', setting))
                reader = stack.enter_context(patch.object(versions, 'private_json', side_effect=lambda path: values[path.name]))
                stack.enter_context(patch.object(confirmation_operations, 'completed_operations', return_value={'B05-01': {'status': 'OK'}}))
                actual = stack.enter_context(patch.object(version_health, 'actual', return_value=[]))
                runtime = stack.enter_context(patch.object(minecraft_initial, 'verify_runtime'))
                self.assertEqual('OK', versions.rollback(state)['O08-02']['status'])
                record.write_text('previous_commit: ' + 'c'*40)
                with self.assertRaises(SetupError):
                    versions.rollback(state)
                record.write_text('previous_commit: ' + plan['previous_commit'])
                restored.unlink()
                self.assertEqual('未確認', versions.rollback(state)['O08-02']['status'])
                restored.write_text('{}')
                actual.return_value = ['wrong-version']
                with self.assertRaises(SetupError):
                    versions.rollback(state)
                actual.return_value = []
                values['restore-complete.json']['source_run'] = 'foreign'
                with self.assertRaises(SetupError):
                    versions.rollback(state)
                values['restore-complete.json']['source_run'] = plan['backup']
                runtime.side_effect = SetupError('interrupted')
                with self.assertRaises(SetupError):
                    versions.rollback(state)
                reader.side_effect = OSError('unreadable')
                with self.assertRaises(OSError):
                    versions.rollback(state)
            self.assertTrue(pending.exists())
            self.assertTrue(restored.exists())

    ##################################################################################################################################################
    # test_public_proposal_and_failed_checksメソッド
    # 公開結果の読取り、候補なし、検査失敗、別の実行と改変を検査する。
    ##################################################################################################################################################
    def test_public_proposal_and_failed_checks(self):
        import hashlib
        from confirmation.configuration import confirmation_proposals as proposals
        from validate.check_release import checks
        run = dict(id=2, run_attempt=1, head_sha='b' * 40, head_branch='main', conclusion='success')
        rows = [{'check': row[0], 'exit': 0, 'skipped': 0} for row in checks()]
        for case in ('normal', 'empty', 'failure', 'skipped', 'missing', 'changed', 'run', 'commit', 'attempt', 'expired', 'duplicate', 'app', 'offline'):
            report = dict(fingerprint='a' * 64, run=2, attempt=1, commit=run['head_sha'], components=[dict(component='fixture', status='unchanged' if case == 'empty' else 'candidate')], checks=copy.deepcopy(rows))
            if case in ('failure', 'skipped'):
                report['checks'][0]['exit' if case == 'failure' else 'skipped'] = 1
            if case == 'missing':
                report['checks'].pop()
            if case in ('run', 'commit', 'attempt'):
                report[case] = 7
            text = json.dumps(report)
            proof = dict(name='proposal-proof-1-9-' + hashlib.sha256(text.encode()).hexdigest(), expired=case == 'expired', workflow_run=run)
            items = [proof, proof] if case == 'duplicate' else [proof]
            data = dict(total_count=len(items), artifacts=items)
            check = dict(id=9, external_id='2/1', head_sha=run['head_sha'], app=dict(slug='other' if case == 'app' else 'github-actions'), name='Version proposal report', status='completed', conclusion='success', output=dict(text=text + ' ' if case == 'changed' else text))
            with self.subTest(case=case), patch.object(proposals, 'github', side_effect=[data, OSError() if case == 'offline' else check]) as get:
                if case in ('normal', 'empty'):
                    self.assertEqual(report, proposals.artifact({}, run, allow_empty=case == 'empty'))
                    self.assertEqual(['/actions/runs/2/artifacts?per_page=100', '/check-runs/9'], [call.args[1] for call in get.call_args_list])
                else:
                    with self.assertRaises(OSError if case == 'offline' else SetupError):
                        proposals.artifact({}, run)

    ##################################################################################################################################################
    # test_notification_three_actual_cases_and_drift_clearメソッド
    # 三つの送信と解消を順に通し、前半の記録だけでは合格にしない。
    ##################################################################################################################################################
    def test_notification_three_actual_cases_and_drift_clear(self):
        import urllib.request
        from versions import version_health
        from confirmation.configuration import confirmation_version_notice as notice
        from confirmation.recovery import confirmation_operations
        current = {'run': 2, 'revision': 'a' * 40, 'conclusion': 'success', 'pulls': [7], 'drift': ['node-version']}
        sent = []

        ##############################################################################################################################################
        # response 関数
        # 今回のPOST本文をIDに対応付け、同じ本文をGETで返す。
        ##############################################################################################################################################
        def response(value, *args, **kwargs):
            location = value.full_url if isinstance(value, urllib.request.Request) else value
            if isinstance(value, urllib.request.Request):
                sent.append(json.loads(value.data)['content'])
            answer = notice.Response(json.dumps({'id': '123', 'content': sent[-1]}).encode())
            answer.url = location
            return answer

        ##############################################################################################################################################
        # health 関数
        # 本体の送信関数を使って実応答の照合対象を作る。
        ##############################################################################################################################################
        def health(settings, state):
            from maintenance.health_operations import security_notify
            status = 'END' if current['conclusion'] == 'success' else 'FAILED'
            security_notify(settings, 'version-proposal', status, 'fixture')
            if current['drift']:
                security_notify(settings, 'version-drift', 'WARNING', 'fixture')
            (state / 'version-health.json').write_text(json.dumps(current))
        settings = {'discord': {'url': 'https://discord.com/api/webhooks/fixture/fixture'}}
        with tempfile.TemporaryDirectory() as temporary, patch.object(urllib.request, 'urlopen', side_effect=response), patch.object(version_health, 'check', side_effect=health), patch.object(confirmation_operations, 'private_json', side_effect=lambda path: json.loads(path.read_text())):
            state = Path(temporary)
            self.assertEqual('未確認', notice.observe(settings, state)['O06-03']['status'])
            current['pulls'] = []
            self.assertEqual('未確認', notice.observe(settings, state)['O06-03']['status'])
            current['conclusion'] = 'failure'
            self.assertEqual('OK', notice.observe(settings, state)['O06-03']['status'])
            current['drift'] = []
            self.assertEqual('OK', notice.observe(settings, state)['O09']['status'])
            notice.cleanup(state)
            self.assertFalse((state / 'confirmation-version-notice.json').exists())

    ##################################################################################################################################################
    # test_notification_direct_message_and_failed_readメソッド
    # 同じ実送信のIDと本文を再取得し、相違や途中の読取失敗を拒否する。
    ##################################################################################################################################################
    def test_notification_direct_message_and_failed_read(self):
        import io
        import urllib.request
        from versions import version_health
        from confirmation.configuration import confirmation_version_notice as notice
        from confirmation.recovery import confirmation_operations
        url = 'https://discord.com/api/webhooks/fixture/fixture'
        settings = {'discord': {'url': url}}
        delivered = []
        mode = ['normal']

        ##############################################################################################################################################
        # request 関数
        # 送信と読み直しの両方に本物と同じ応答形を返す。
        ##############################################################################################################################################
        def request(value, *args, **kwargs):
            location = value.full_url if isinstance(value, urllib.request.Request) else value
            if isinstance(value, urllib.request.Request):
                content = json.loads(value.data)['content']
                delivered.append(content)
                result = {'id': '123', 'content': content}
            else:
                if mode[0] == 'unreadable':
                    raise OSError('unreadable')
                result = {'id': '123', 'content': 'different' if mode[0] == 'different' else delivered[-1]}
            response = notice.Response(json.dumps(result).encode())
            response.url = location
            return response

        ##############################################################################################################################################
        # health 関数
        # 本体と同じ通知関数だけを実行し、HTTP境界を模擬する。
        ##############################################################################################################################################
        def health(configuration, state):
            from maintenance.health_operations import security_notify
            security_notify(configuration, 'version-proposal', 'END', 'fixture')
            security_notify(configuration, 'version-drift', 'WARNING', 'fixture')
        with tempfile.TemporaryDirectory() as temporary, patch.object(urllib.request, 'urlopen', side_effect=request), patch.object(version_health, 'check', side_effect=health), patch.object(confirmation_operations, 'private_json', side_effect=lambda path: json.loads(path.read_text())):
            state = Path(temporary)
            (state / 'version-health.json').write_text(json.dumps({'run': 2, 'conclusion': 'success', 'pulls': [7], 'drift': ['node-version']}))
            result = notice.observe(settings, state)
            self.assertTrue(all(row['status'] == '未確認' for row in result.values()))
            record = json.loads((state / 'confirmation-version-notice.json').read_text())
            self.assertEqual(['available'], record['proposals'])
            self.assertTrue(record['drift_seen'])
            for value in ('different', 'unreadable'):
                mode[0] = value
                with self.assertRaises((SetupError, OSError)):
                    notice.observe(settings, state)
            notice.cleanup(state)
            self.assertEqual(['version-health.json'], [path.name for path in state.iterdir()])
            notice.cleanup(state)


if __name__ == '__main__':
    unittest.main()
