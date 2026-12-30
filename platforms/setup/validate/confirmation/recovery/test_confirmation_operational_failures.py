######################################################################################################################################################
# ファイル   : test_confirmation_operational_failures.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""運用の障害を一時領域と模擬応答だけで再現する。"""
import contextlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from backup import backup_store
from validate.backup import test_backup_recovery_boundaries as fixtures
from confirmation.run import confirmation_readonly


######################################################################################################################################################
# OperationalFailureTestsクラス
# 容量不足を正常扱いしない境界を確かめる。
######################################################################################################################################################
class OperationalFailureTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_music_password_updates_client_secret_without_nas_operationメソッド
    # 音楽共有の接続側だけを変更し、保存先の認証操作を呼ばない。
    ##################################################################################################################################################
    def test_music_password_updates_client_secret_without_nas_operation(self):
        import copy
        import yaml
        from security import credentials
        from security.application_secrets import desired
        from validate.security.test_credentials import fixture
        before = fixture()
        before.setdefault('features', {})['smb'] = True
        before['smb'] = {'username': 'test', 'password': 'test-before-password'}
        after = copy.deepcopy(before)
        after['smb']['password'] = 'test-after-password'
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            state = Path(directory)
            (state / 'current-settings.yml').write_text(yaml.safe_dump(before), encoding='utf-8')
            source = state / 'settings.yml'
            source.write_text(yaml.safe_dump(after), encoding='utf-8')
            stack.enter_context(patch.object(credentials.apps, 'SETTINGS', source))
            stack.enter_context(patch.object(credentials, 'configure_diagnostics'))
            stack.enter_context(patch.object(credentials, 'run_backup', return_value='20261228T000000Z-12345678'))
            quiet = Mock(saved={'workloads': []})
            stack.enter_context(patch.object(credentials, 'Quiesce', return_value=quiet))
            remote = Mock(hosts={'ubuntu-101': {'password': before['password']}})
            stack.enter_context(patch.object(credentials, 'Remote', return_value=remote))
            stack.enter_context(patch.object(credentials.apps, 'kubectl'))
            stack.enter_context(patch.object(credentials.apps, 'resource', return_value={'items': []}))
            apply = stack.enter_context(patch.object(credentials, 'apply_secrets'))
            stack.enter_context(patch.object(credentials, 'distribute'))
            for name in ('navidrome', 'grafana', 'argocd', 'database'):
                stack.enter_context(patch.object(credentials.credential_apps, name))
            for name in ('verify_volumes', 'maintenance_pod', 'configure_plugins'):
                stack.enter_context(patch.object(credentials.minecraft, name))
            credentials.rotate(after, state)
            self.assertEqual(credentials.changes(before, after), ['smb.password'])
            apply.assert_called_once_with(after)
            secrets = {(namespace, name): value for namespace, name, value in desired(after)}
            self.assertEqual(secrets[('navidrome', 'navidrome-smb-secret')]['password'], after['smb']['password'])
            remote.run.assert_not_called()
            self.assertFalse((state / 'credentials-pending.json').exists())

    ##################################################################################################################################################
    # test_busy_repository_switch_never_reaches_git_or_remoteメソッド
    # 運用中の資材切替は排他で止まり、取得や配布を始めない。
    ##################################################################################################################################################
    def test_busy_repository_switch_never_reaches_git_or_remote(self):
        from maintenance import sync_repository
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(sync_repository.Path, 'home', return_value=Path(directory)))
            stack.enter_context(patch.object(sync_repository, 'load_settings', return_value={}))
            stack.enter_context(patch.object(sync_repository.socket, 'gethostname', return_value='ubuntu-101'))
            stack.enter_context(patch.object(sync_repository, 'require_controller'))
            stack.enter_context(patch.object(sync_repository, 'configure_diagnostics'))
            stack.enter_context(patch.object(sys, 'argv', ['sync_repository.py', '--yes']))
            stack.enter_context(patch.dict(sys.modules, {'fcntl': SimpleNamespace(LOCK_EX=1, LOCK_NB=2, flock=Mock(side_effect=BlockingIOError()))}))
            sync = stack.enter_context(patch.object(sync_repository, 'synchronize'))
            with self.assertRaises(BlockingIOError):
                sync_repository.main()
            sync.assert_not_called()

    ##################################################################################################################################################
    # test_password_rotation_resumes_after_fifth_host_failureメソッド
    # 途中まで変更した認証を記録し、成功済みの変更を繰り返さず再開する。
    ##################################################################################################################################################
    def test_password_rotation_resumes_after_fifth_host_failure(self):
        import yaml
        from security import credentials
        from game.minecraft import minecraft_initial
        from validate.security.test_credentials import fixture
        before, after = fixture(), fixture()
        for data in (before, after):
            data['applications'].pop('navidrome', None)
            data.pop('smb', None)
        after['password'] = 'test-replacement-password'
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            state = Path(directory)
            original = yaml.safe_dump(before)
            (state / 'current-settings.yml').write_text(original, encoding='utf-8')
            source = state / 'settings.yml'
            source.write_text(yaml.safe_dump(after), encoding='utf-8')
            stack.enter_context(patch.object(credentials.apps, 'SETTINGS', source))
            stack.enter_context(patch.object(credentials, 'configure_diagnostics'))
            backup = stack.enter_context(patch.object(credentials, 'run_backup', return_value='20261228T000000Z-12345678'))
            stack.enter_context(patch.object(credentials, 'Quiesce', return_value=Mock(saved={'workloads': []})))
            hosts = ['pve-0' + str(i) for i in range(1, 7)] + ['ubuntu-101', 'ubuntu-201', 'ubuntu-301']
            stack.enter_context(patch.object(credentials, 'Remote', return_value=SimpleNamespace(hosts=dict.fromkeys(hosts))))
            stack.enter_context(patch.object(credentials.apps, 'resource', return_value={'items': []}))
            stack.enter_context(patch.object(credentials.apps, 'kubectl'))
            stack.enter_context(patch.object(credentials, 'apply_secrets'))
            distribute = stack.enter_context(patch.object(credentials, 'distribute'))
            for name in ('navidrome', 'grafana', 'argocd', 'database'):
                stack.enter_context(patch.object(credentials.credential_apps, name))
            for name in ('verify_volumes', 'maintenance_pod', 'configure_plugins'):
                stack.enter_context(patch.object(minecraft_initial, name))
            change = stack.enter_context(patch.object(credentials, 'os_password', side_effect=[None] * 4 + [RuntimeError('test-interruption')]))
            with self.assertRaises(RuntimeError):
                credentials.rotate(after, state)
            saved = json.loads((state / 'credentials-pending.json').read_text())
            self.assertEqual(len([name for name in saved['complete'] if name.startswith('password-')]), 4)
            self.assertEqual((state / 'current-settings.yml').read_text(), original)
            change.reset_mock(side_effect=True)
            credentials.rotate(after, state)
            credentials.credential_apps.navidrome.assert_not_called()
            credentials.credential_apps.grafana.assert_called_once()
            complete = json.loads((state / 'credentials-complete.json').read_text())
            self.assertNotIn('navidrome', complete['complete'])
            from confirmation.recovery import confirmation_operations as evidence
            stack.enter_context(patch.object(evidence, 'SETTINGS', source))
            stack.enter_context(patch.object(evidence, 'private_json', side_effect=lambda path: json.loads(path.read_text())))
            stack.enter_context(patch.object(evidence, 'controller_origin', return_value=True))
            stack.enter_context(patch.object(evidence, 'rotation', return_value=True))
            self.assertEqual('OK', evidence.probe(state)['O12-02']['status'])
            self.assertEqual('NG', evidence.completed_operations(state, complete['settings_sha256'])['O12-02']['status'])
            self.assertEqual(change.call_count, 5)
            backup.assert_called_once()
            distribute.assert_called_once()
            self.assertFalse((state / 'credentials-pending.json').exists())
            self.assertEqual(yaml.safe_load((state / 'current-settings.yml').read_text()), after)

    ##################################################################################################################################################
    # test_minecraft_stop_failure_attempts_own_restartメソッド
    # 停止が途中で失敗しても今回の停止を再開し、元からの停止には触れない。
    ##################################################################################################################################################
    def test_minecraft_stop_failure_attempts_own_restart(self):
        from confirmation.game import confirmation_game_operations as game
        from core import automation_runtime
        for previous in (False, True):
            with tempfile.TemporaryDirectory() as directory:
                state = Path(directory)
                pending = state / 'minecraft-control.json'
                if previous:
                    pending.write_text('{}')
                calls = []

                ######################################################################################################################################
                # command 関数
                # 停止の記録後だけ失敗を起こす。
                ######################################################################################################################################
                def command(argv, **kwargs):
                    calls.append(argv[-1])
                    if argv[-1] == 'minecraft-stop':
                        pending.write_text('{}')
                        raise RuntimeError('test')
                    pending.unlink()
                with patch.object(game, 'resource', return_value={'spec': {'replicas': 1}}), patch.object(automation_runtime, 'command', side_effect=command), patch.object(game, 'probe', return_value={'M08-02': True}):
                    with self.assertRaises((RuntimeError, game.SetupError)):
                        game.exercise(state, ['M08-01'])
                self.assertEqual(calls, [] if previous else ['minecraft-stop', 'minecraft-start'])
                self.assertEqual(pending.exists(), previous)

    ##################################################################################################################################################
    # test_operation_records_reject_missing_steps_and_different_settingsメソッド
    # 部分完了、待機中、別設定の記録を合格にしない。
    ##################################################################################################################################################
    def test_operation_records_reject_missing_steps_and_different_settings(self):
        import hashlib
        from core.automation_runtime import private_write
        from confirmation.recovery import confirmation_operations as evidence
        from maintenance.update_operations import ORDER
        with tempfile.TemporaryDirectory() as directory, patch.object(evidence, 'private_json', side_effect=lambda path: json.loads(path.read_text())):
            state = Path(directory)
            fingerprint = hashlib.sha256(b'test-settings').hexdigest()
            good = {'run': '20261228T000000Z-12345678', 'sha256': fingerprint, 'complete': ['backup', 'distribute', 'notice']}
            private_write(state / 'current-settings.yml', 'test-settings')
            private_write(state / 'operations-ready', json.dumps({'settings_sha256': fingerprint}))
            for value, expected in [(good, 'OK'), (dict(good, complete=['backup']), 'NG'), (dict(good, sha256='different'), 'NG')]:
                private_write(state / 'settings-complete.json', json.dumps(value))
                self.assertEqual(evidence.completed_operations(state, fingerprint)['O01-01']['status'], expected)
            update = {'run': good['run'], 'settings_sha256': fingerprint, 'complete': list(ORDER), 'hosts': {name: {'packages': True, 'reboot': False} for name in ORDER}}
            private_write(state / 'update-complete.json', json.dumps(update))
            self.assertEqual(evidence.completed_operations(state, fingerprint)['O03-01']['status'], 'OK')
            update['complete'].pop()
            private_write(state / 'update-complete.json', json.dumps(update))
            self.assertEqual(evidence.completed_operations(state, fingerprint)['O03-01']['status'], 'NG')

    ##################################################################################################################################################
    # test_music_disabled_restore_evidenceメソッド
    # 音楽共有を使わない復元では監視とデータベースの認証を省略しない。
    ##################################################################################################################################################
    def test_music_disabled_restore_evidence(self):
        from confirmation.recovery import confirmation_operations as evidence
        from confirmation.configuration import confirmation_credentials as auth
        from validate.security.test_credentials import fixture
        settings = fixture()
        settings['applications'].pop('navidrome', None)
        run = '20261228T000000Z-12345678'
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            state = Path(directory)
            work = state / 'operations' / run
            work.mkdir(parents=True)
            (work / 'restore-complete.json').touch()
            stack.enter_context(patch('confirmation.run.confirmation_collect.game_closed', return_value=True))
            stack.enter_context(patch.object(evidence, 'web_closure', return_value=dict.fromkeys(('permit', 'git', 'argo', 'tunnel'), True)))
            app = stack.enter_context(patch.object(auth, 'application', return_value=True))
            stack.enter_context(patch.object(auth, 'database', return_value=True))
            checks = evidence.resumption(state, settings, settings)
            self.assertEqual(['grafana'], [call.args[0] for call in app.call_args_list])
            plan = dict(
                run=run, settings_sha256='fixture', targets=[dict(key='data')], complete=['data'], configured=True,
                database_ready=True, verified_apps=['grafana', 'homepage', 'minecraft'], resumption=checks
            )
            import hashlib
            (state / 'cluster-uid').write_text('same')
            plan['targets'][0].update(namespace='homepage', name='settings')
            source = dict(run=run, cluster_uid='same', full=True, backup_complete=True, volumes=plan['targets'])
            plan.update(source_run=run, source_hash=hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest())
            stack.enter_context(patch.object(evidence, 'private_json', side_effect=lambda path: source if path.name == 'backup-complete.json' else plan))
            from confirmation.run import confirmation_automatic as auto
            for field, wrong in [('source_uid', 'old'), ('source_hash', 'wrong'), ('source_run', 'other')]:
                with patch.dict(plan, {field: wrong}):
                    self.assertNotIn('B05-02', evidence.completed_operations(state, 'fixture', settings))
                    self.assertEqual({}, auto.post(settings, state, 'restore-apps', 0, {}))
            for change in (dict(full=False), dict(cluster_uid='old')):
                with patch.dict(source, change):
                    self.assertEqual({}, auto.post(settings, state, 'restore-apps', 0, {}))
            with patch('apps.SETTINGS') as setting:
                setting.read_bytes.return_value = b'fixture'
                with patch.dict(plan, settings_sha256=hashlib.sha256(b'fixture').hexdigest()):
                    self.assertEqual('OK', auto.post(settings, state, 'restore-apps', 0, {'source_run': run})['B05-02'])
                    self.assertEqual({}, auto.post(settings, state, 'restore-apps', 0, {'source_run': 'other'}))
            self.assertEqual('OK', evidence.completed_operations(state, 'fixture', settings)['B05-02']['status'])
            self.assertEqual('NG', evidence.completed_operations(state, 'fixture')['B05-02']['status'])
            checks['database'] = False
            self.assertEqual('NG', evidence.completed_operations(state, 'fixture', settings)['B05-02']['status'])

    ##################################################################################################################################################
    # test_low_space_notifies_before_any_archiveメソッド
    # 容量不足から通知までを通し、退避データを残さない。
    ##################################################################################################################################################
    def test_low_space_notifies_before_any_archive(self):
        from maintenance import health_operations
        import operations
        for blocked in (False, True):
            with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
                mount, settings, _, _, _ = fixtures.StoreTests().mount_fixture(directory, stack)
                free = 0 if blocked else int(settings['backup']['minimum_free_gib'] * 1.5 * 1024 ** 3)
                stack.enter_context(patch.object(backup_store.shutil, 'disk_usage', return_value=SimpleNamespace(free=free)))
                notice = stack.enter_context(patch.object(health_operations, 'notify'))
                stack.enter_context(patch.object(operations, 'load_settings', return_value=settings))
                stack.enter_context(patch.object(operations, 'run_operation', side_effect=lambda args, configured: backup_store.mount_store(configured, 'test-cluster')))
                stack.enter_context(patch.object(sys, 'argv', ['operations.py', 'backup']))
                stack.enter_context(patch.dict(sys.modules, {'fcntl': SimpleNamespace()}))
                if blocked:
                    with self.assertRaises(backup_store.SetupError):
                        operations.main()
                else:
                    operations.main()
                notice.assert_called_once_with(settings, 'backup', 'FAILED' if blocked else 'LOW_SPACE')
                self.assertFalse(list(mount.rglob('*.gpg')))

    ##################################################################################################################################################
    # test_recovered_notice_requires_successful_recoveryメソッド
    # 復帰成功の後だけ通知し、復帰失敗の通知は合格にしない。
    ##################################################################################################################################################
    def test_recovered_notice_requires_successful_recovery(self):
        import operations
        from maintenance import health_operations
        for failed in (False, True):
            with tempfile.TemporaryDirectory() as directory:
                state = Path(directory)
                (state / 'backup-pending.json').write_text('{}')
                with patch.object(operations, 'recover_backup', side_effect=RuntimeError() if failed else None), patch.object(health_operations, 'notify') as notice:
                    args = SimpleNamespace(action='recover-backup')
                    if failed:
                        with self.assertRaises(RuntimeError):
                            operations.execute_locked(args, {}, state)
                        notice.assert_not_called()
                    else:
                        operations.execute_locked(args, {}, state)
                        notice.assert_called_once_with({}, 'backup', 'RECOVERED')

    ##################################################################################################################################################
    # test_waiting_update_notifies_and_keeps_pending_hostsメソッド
    # 待機した対象を記録してから待機の通知を送る。
    ##################################################################################################################################################
    def test_waiting_update_notifies_and_keeps_pending_hosts(self):
        from maintenance import health_operations
        from maintenance import update_operations
        from validate.maintenance.test_update_operations import UpdateTests; from validate.maintenance.test_update_operations import valid_settings
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            state, _, _, _ = UpdateTests().harness(directory, stack, reboot=('pve-04',))
            notice = stack.enter_context(patch.object(health_operations, 'notify'))
            update_operations.update(valid_settings(), state, scheduled=True)
            notice.assert_called_with(valid_settings(), 'update', 'WAITING')
            self.assertIn('pve-04', json.loads((state / 'update-reboots-waiting.json').read_text())['hosts'])

    ##################################################################################################################################################
    # test_disabled_operation_notice_makes_no_connectionメソッド
    # 運用通知を無効にした場合は接続も送信もしない。
    ##################################################################################################################################################
    def test_disabled_operation_notice_makes_no_connection(self):
        from maintenance import health_operations
        with patch.object(health_operations, 'Remote') as remote:
            health_operations.notify({'appnotice': {'enabled': False}}, 'test-confirmation', 'END')
        remote.assert_not_called()

    ##################################################################################################################################################
    # test_changed_bedrock_address_finishes_and_removes_temporary_dataメソッド
    # 接続先の変化を反映し、稼働確認後に控えを削除する。
    ##################################################################################################################################################
    def test_changed_bedrock_address_finishes_and_removes_temporary_data(self):
        from game.minecraft import bedrock_address
        from game.minecraft import minecraft_initial
        from validate.game.minecraft.test_bedrock_address import BedrockAddressTests
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            state = Path(directory)
            (state / 'minecraft').mkdir()
            (state / 'minecraft/complete').touch()
            work = state / 'bedrock-refresh'
            work.mkdir()
            (work / 'scheduling.json').write_text('{}')
            stack.enter_context(patch.object(bedrock_address, 'addresses', return_value=['test-address']))
            configure = stack.enter_context(patch.object(bedrock_address, 'configure'))
            for name in ('verify_volumes', 'maintenance_pod', 'stop', 'start', 'verify_runtime', 'restore_scheduling', 'kubectl'):
                stack.enter_context(patch.object(minecraft_initial, name))
            stack.enter_context(patch.object(minecraft_initial, 'acquire', return_value={}))
            stack.enter_context(patch.object(minecraft_initial, 'read_file', return_value=b'test-config'))
            settings = BedrockAddressTests().settings()
            bedrock_address.refresh(settings, state)
            configure.assert_called_once_with(settings, ['test-address'])
            self.assertFalse((work / 'pending.json').exists())
            self.assertFalse((work / 'before-geyser.yml').exists())
            self.assertFalse((work / 'scheduling.json').exists())

    ##################################################################################################################################################
    # test_busy_bedrock_timer_defers_without_mutating_gameメソッド
    # 保守中は次回へ延期し、ゲームを停止しない。
    ##################################################################################################################################################
    def test_busy_bedrock_timer_defers_without_mutating_game(self):
        from game.minecraft import bedrock_address
        from core import operation_lock
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            home = Path(directory)
            state = home / '.local/state/linux-setup'
            state.mkdir(parents=True)
            stack.enter_context(patch.object(bedrock_address.Path, 'home', return_value=home))
            for name in ('require_controller', 'configure_diagnostics'):
                stack.enter_context(patch.object(bedrock_address, name))
            stack.enter_context(patch.object(bedrock_address, 'load_settings', return_value={}))
            stack.enter_context(patch.dict(sys.modules, {'fcntl': SimpleNamespace()}))
            stack.enter_context(patch.object(operation_lock, 'acquire', side_effect=backup_store.SetupError('busy')))
            refresh = stack.enter_context(patch.object(bedrock_address, 'refresh'))
            with patch('builtins.print') as output:
                bedrock_address.main()
            refresh.assert_not_called()
            self.assertIn('次の回', output.call_args.args[0])

    ##################################################################################################################################################
    # test_capacity_stops_before_archiveメソッド
    # 共有の空き容量が下限未満なら保存世代を作らない。
    ##################################################################################################################################################
    def test_capacity_stops_before_archive(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            mount, settings, _, _, _ = fixtures.StoreTests().mount_fixture(directory, stack)
            stack.enter_context(patch.object(backup_store.shutil, 'disk_usage', return_value=SimpleNamespace(free=0)))
            with self.assertRaises(backup_store.SetupError):
                backup_store.mount_store(settings, 'test-cluster')
            self.assertFalse(list(mount.rglob('*.gpg')))

    ##################################################################################################################################################
    # test_actual_capacity_marginメソッド
    # 10%の境界と配置待ちを確かめる。
    ##################################################################################################################################################
    def test_actual_capacity_margin(self):
        nodes = [{'metadata': {'name': 'node'}, 'status': {'allocatable': {'cpu': '1', 'memory': '100Mi'}}}]
        pod = {'spec': {'nodeName': 'node', 'containers': [{'resources': {'requests': {'cpu': '900m', 'memory': '90Mi'}}}]}, 'status': {'phase': 'Running'}}
        self.assertTrue(confirmation_readonly.capacity(nodes, [pod]))
        pod['spec']['containers'][0]['resources']['requests']['cpu'] = '901m'
        self.assertFalse(confirmation_readonly.capacity(nodes, [pod]))
        pod['spec']['nodeName'] = ''
        self.assertFalse(confirmation_readonly.capacity(nodes, [pod]))


if __name__ == '__main__':
    unittest.main()
