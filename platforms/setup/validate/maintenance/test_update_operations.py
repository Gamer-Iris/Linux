######################################################################################################################################################
# ファイル   : test_update_operations.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import contextlib
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from maintenance import update_operations as updates
from maintenance import health_operations as health
from security.ssh_keys import SetupError
from validate.crosscutting.test_validate_settings import valid_settings


######################################################################################################################################################
# UpdateTestsクラス
# 更新対象・順序・再開記録と、確認が必要な再起動を保護することを確認する。
######################################################################################################################################################
class UpdateTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_held_bootメソッド
    # パッケージ変更がなくても起動IDが同じなら保留し、承認中に再起動済みなら予約しない。
    ##################################################################################################################################################
    def test_held_boot(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            reboot = ['pve-04']
            state, calls, _, _ = self.harness(temp, stack, reboot=reboot)
            updates.update(valid_settings(), state, scheduled=True)
            reboot.clear()
            updates.update(valid_settings(), state)
            path = state / 'update-reboots-waiting.json'
            self.assertIn('pve-04', json.loads(path.read_text())['hosts'])
            with patch.object(updates, 'boot_id', side_effect=['a' * 36, 'b' * 36, 'b' * 36]), patch.object(updates, 'approve_reboot') as approve:
                updates.waiting_reboots(valid_settings(), state)
                approve.assert_called_once_with('pve-04')
            self.assertFalse(path.exists())
            self.assertFalse(any('systemctl reboot' in script for _, script in calls))

    ##################################################################################################################################################
    # test_expiry_changeメソッド
    # 登録済みの期限だけを更新し、不正な日付や別設定を拒否する。
    ##################################################################################################################################################
    def test_expiry_change(self):
        import copy
        import yaml
        from maintenance.configuration_changes import changes
        from operations import verify_configuration
        before = valid_settings()
        before.setdefault('security', {})['credential_expiry'] = {'github_setup': '2027-01-03'}
        with tempfile.TemporaryDirectory() as temp, patch('apps.validate_app_settings', return_value=[]):
            state = Path(temp)
            (state / 'apps-ready').touch()
            (state / 'current-settings.yml').write_text(yaml.safe_dump(before))
            after = copy.deepcopy(before)
            after['security']['credential_expiry']['github_setup'] = '2027-10-01'
            self.assertEqual(changes(before, after), ['security.credential_expiry.github_setup'])
            from maintenance import configuration_changes as config
            from security import security_health
            source = state / 'source'
            source.write_text(yaml.safe_dump(after))
            (state / 'minecraft').mkdir()
            with contextlib.ExitStack() as stack:
                stack.enter_context(patch.object(config.apps, 'SETTINGS', source))
                for name in ('confirm', 'configure_diagnostics', 'run_backup', 'distribute'):
                    stack.enter_context(patch.object(config, name))
                stack.enter_context(patch('maintenance.health_operations.notify'))
                stack.enter_context(patch('maintenance.health_operations.security_notify'))
                stack.enter_context(patch.object(security_health, 'admin_issues', return_value={}))
                now = 1798761600
                active = security_health.local_issues(before, state, now)
                self.assertIn('credential-github-setup', security_health.record(before, state, active, now)['active'])
                config.apply(after, state)
                stored = yaml.safe_load((state / 'current-settings.yml').read_bytes())
                self.assertEqual(stored, after)
                active = security_health.local_issues(stored, state, now)
                self.assertNotIn('credential-github-setup', security_health.record(stored, state, active, now)['active'])
            (state / 'current-settings.yml').write_text(yaml.safe_dump(before))
            after['github']['token'] = 'replacement'
            verify_configuration(after, state, expiry=True)
            with self.assertRaises(SetupError):
                verify_configuration(after, state)
            for key, value in (('github_setup', '2027-02-29'), ('unknown', '2027-10-01')):
                after = copy.deepcopy(before)
                after['security']['credential_expiry'][key] = value
                with self.assertRaises(SetupError):
                    changes(before, after)
                with self.assertRaises(SetupError):
                    verify_configuration(after, state, expiry=True)
            original = copy.deepcopy(before)
            original['nodes']['proxmox'] = [dict(name='pve-01', ip='192.0.2.1')]
            changed = copy.deepcopy(original)
            changed['nodes']['proxmox'][0]['ip'] = '192.0.2.2'
            with self.assertRaises(SetupError):
                changes(original, changed)

    ##################################################################################################################################################
    # test_settle_waitメソッド
    # 通常更新で解消した再起動とPodの保留を二重に実行しない。
    ##################################################################################################################################################
    def test_settle_wait(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state, calls, remote, _ = self.harness(temp, stack, reboot=('pve-04',))
            path = state / 'update-reboots-waiting.json'
            deferred = state / 'update-deferred.json'
            with patch.object(updates, 'drain_node', side_effect=lambda node, *a, **k: node != 'ubuntu-201'):
                updates.update(valid_settings(), state, scheduled=True)
            self.assertTrue(deferred.exists())
            self.assertEqual(json.loads(path.read_text())['hosts']['pve-04']['boot_id'], 'a' * 36)
            with patch.object(updates.sys.stdin, 'isatty', return_value=True), patch.object(updates, 'approve_reboot') as approve:
                updates.update(valid_settings(), state)
                self.assertFalse(path.exists())
                self.assertFalse(deferred.exists())
                updates.waiting_reboots(valid_settings(), state)
                approve.assert_called_once_with('pve-04')
            self.assertEqual(sum('systemctl reboot' in script for _, script in calls), 1)

    ##################################################################################################################################################
    # test_changed_bootメソッド
    # 保留後に再起動した対象を照合し、再度の再起動を送らない。
    ##################################################################################################################################################
    def test_changed_boot(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state, calls, remote, _ = self.harness(temp, stack, reboot=('pve-05',))
            updates.update(valid_settings(), state, scheduled=True)
            with patch.object(updates, 'boot_id', return_value='b' * 36), patch.object(updates, 'approve_reboot') as approve, patch.object(updates, 'wait_boot'):
                updates.waiting_reboots(valid_settings(), state)
                approve.assert_not_called()
            self.assertFalse(any('systemctl reboot' in script for _, script in calls))
            self.assertFalse((state / 'update-reboots-waiting.json').exists())

    ##################################################################################################################################################
    # harnessメソッド
    # 運用準備済みの状態と、更新・再起動・クラスタ操作の代替を用意する。
    ##################################################################################################################################################
    def harness(self, directory, stack, reboot=(), health_check=None):
        from validate.core.fixture_io import fixture_write
        stack.enter_context(patch.object(updates, 'private_write', fixture_write))
        state = Path(directory)
        source = state / 'settings.yml'
        source.write_bytes(b'synthetic-settings')
        (state / 'operations-ready').write_text(json.dumps({'settings_sha256': hashlib.sha256(source.read_bytes()).hexdigest()}))
        calls = []
        ids = {name: 'a' * 36 for name in updates.ORDER}

        ##############################################################################################################################################
        # run 関数
        # host別の更新要求を記録し、再起動したhostだけboot IDを変える。
        ##############################################################################################################################################
        def run(name, script, **kwargs):
            calls.append((name, script))
            if 'packages.json' in script:
                return types.SimpleNamespace(stdout=json.dumps({'reboot': name in reboot}).encode())
            if 'cat /proc/sys/kernel/random/boot_id' in script:
                return types.SimpleNamespace(stdout=ids[name].encode())
            if 'systemd-run --unit=linux-update-reboot' in script:
                ids[name] = 'b' * 36
            return types.SimpleNamespace(stdout=b'')
        remote = Mock(run=Mock(side_effect=run))
        for key, value in [
            ('SETTINGS', source), ('Remote', Mock(return_value=remote)), ('resume_service', Mock()),
            ('protected', Mock()), ('ceph', Mock()), ('vm_host_guard', Mock()), ('update_lock', Mock()),
            ('run_backup', Mock(return_value='fixture-backup')), ('verify_cluster', Mock())
        ]:
            stack.enter_context(patch.object(updates, key, value))
        stack.enter_context(patch('backup.backup_store.unmount_store'))
        commands = stack.enter_context(patch.object(updates, 'kubectl', return_value=types.SimpleNamespace(stdout=b'{"items":[]}')))
        stack.enter_context(patch.object(health, 'check', side_effect=health_check))
        stack.enter_context(patch.object(health, 'notify'))
        stack.enter_context(patch.object(updates.sys.stdin, 'isatty', return_value=False))
        return state, calls, remote, commands

    ##################################################################################################################################################
    # test_all_nine_targets_in_order_without_protected_vm_idsメソッド
    # 許可hostを順番に一度ずつ更新し、Kubernetes VMだけをdrainする。
    ##################################################################################################################################################
    def test_all_nine_targets_in_order_without_protected_vm_ids(self, health_check=None):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state, calls, _, commands = self.harness(temp, stack, health_check=health_check)
            self.assertTrue(updates.update(valid_settings(), state, scheduled=True))
            changed = [name for name, script in calls if 'packages.json' in script]
            self.assertEqual(list(updates.ORDER), changed)
            self.assertEqual(9, len(set(changed)))
            self.assertFalse((state / 'update-pending.json').exists())
            drain = [call.args[1] for call in commands.call_args_list if call.args[0] == 'drain']
            self.assertTrue(set(drain) <= {'ubuntu-101', 'ubuntu-201', 'ubuntu-301'})
            self.assertFalse(any('--force' in call.args for call in commands.call_args_list))
            self.assertTrue(all('--delete-emptydir-data' in call.args for call in commands.call_args_list if call.args[0] == 'drain'))

    ##################################################################################################################################################
    # test_scheduled_protected_reboots_are_held_while_other_nodes_finishメソッド
    # 確認が必要な物理hostの再起動を保留し、他hostの更新は完了できる。
    ##################################################################################################################################################
    def test_scheduled_protected_reboots_are_held_while_other_nodes_finish(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state, calls, _, _ = self.harness(temp, stack, reboot=('pve-04', 'pve-05'))
            self.assertTrue(updates.update(valid_settings(), state, scheduled=True))
            self.assertFalse(any(name in ('pve-04', 'pve-05') and 'systemctl reboot' in script for name, script in calls))
            self.assertFalse((state / 'update-pending.json').exists())
            self.assertTrue((state / 'update-reboots-waiting.json').exists())
            plan = json.loads((state / 'update-complete.json').read_text())
            self.assertEqual(set(updates.ORDER) - {'pve-04', 'pve-05'}, set(plan['complete']))

    ##################################################################################################################################################
    # test_controller_reboot_resumes_without_repeating_packagesメソッド
    # controllerとその物理hostの再起動から復帰し、パッケージ更新を重ねない。
    ##################################################################################################################################################
    def test_controller_reboot_resumes_without_repeating_packages(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state, calls, _, _ = self.harness(temp, stack, reboot=('ubuntu-101', 'pve-01'))
            self.assertFalse(updates.update(valid_settings(), state, scheduled=True))
            self.assertFalse(updates.update(valid_settings(), state, resume=True))
            self.assertTrue(updates.update(valid_settings(), state, resume=True))
            changed = [name for name, script in calls if 'packages.json' in script]
            self.assertEqual(list(updates.ORDER), changed)
            self.assertEqual(2, sum('systemctl reboot' in script for _, script in calls))
            self.assertEqual(1, sum('ceph osd unset noout' in script for _, script in calls))

    ##################################################################################################################################################
    # test_package_failure_prevents_next_node_and_uncordonメソッド
    # 最初の更新失敗で次のnodeとuncordonへ進まず、再開記録を残す。
    ##################################################################################################################################################
    def test_package_failure_prevents_next_node_and_uncordon(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state, _, remote, commands = self.harness(temp, stack)
            remote.run.side_effect = SetupError('synthetic-package-failure')
            with self.assertRaises(SetupError):
                updates.update(valid_settings(), state)
            self.assertEqual(1, remote.run.call_count)
            self.assertEqual('ubuntu-201', remote.run.call_args.args[0])
            self.assertFalse(any(call.args[0] == 'uncordon' for call in commands.call_args_list))
            self.assertTrue((state / 'update-pending.json').exists())

    ##################################################################################################################################################
    # test_unchanged_boot_id_times_out_without_successメソッド
    # boot IDが変わらない場合は再起動成功として扱わない。
    ##################################################################################################################################################
    def test_unchanged_boot_id_times_out_without_success(self):
        with patch.object(updates, 'boot_id', return_value='same'), patch.object(updates.time, 'sleep'), self.assertRaises(SetupError):
            updates.wait_boot(Mock(), 'ubuntu-201', 'same')

    ##################################################################################################################################################
    # test_update_lock_rejects_foreign_work_without_replacing_itメソッド
    # 別操作のロックを取得・削除で壊さず、自分の一致するロックだけを扱う。
    ##################################################################################################################################################
    def test_update_lock_rejects_foreign_work_without_replacing_it(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            (state / 'cluster-uid').write_text('synthetic-cluster')
            expected = {'cluster_uid': 'synthetic-cluster', 'purpose': 'update', 'run': 'fixture-run'}
            for release in (False, True):
                with patch.object(updates, 'kubectl', return_value=types.SimpleNamespace(stdout=b'{"data":{"purpose":"foreign"}}')) as command, self.assertRaises(SetupError):
                    updates.update_lock(state, 'fixture-run', release=release)
                self.assertEqual(1, command.call_count)
            with patch.object(updates, 'kubectl', return_value=types.SimpleNamespace(stdout=json.dumps({'data': expected}).encode())) as command:
                updates.update_lock(state, 'fixture-run')
                self.assertEqual(1, command.call_count)
                updates.update_lock(state, 'fixture-run', release=True)
                self.assertIn('delete', command.call_args.args)

    ##################################################################################################################################################
    # test_emptydir_requires_approval_and_changed_uid_stopsメソッド
    # 所有者不明Podの一時データ削除は対話承認を要求し、UID変更時はdrainしない。
    ##################################################################################################################################################
    def test_emptydir_requires_approval_and_changed_uid_stops(self):
        ##############################################################################################################################################
        # response 関数
        # 指定UIDとemptyDirを持つ、所有者不明Podの一覧を返す。
        ##############################################################################################################################################
        def response(uid):
            return types.SimpleNamespace(
                stdout=json.dumps(
                    {
                        'items': [
                            {
                                'metadata': {'namespace': 'fixture', 'name': 'pod', 'uid': uid},
                                'spec': {'volumes': [{'emptyDir': {}}]}
                            }
                        ]
                    }
                ).encode()
            )
        with patch.object(updates, 'kubectl', return_value=response('one')) as command:
            self.assertFalse(updates.drain_node('ubuntu-201', {}, Mock(), scheduled=True))
            self.assertFalse(any(call.args[0] in ('drain', 'cordon') for call in command.call_args_list))
        item, save = {}, Mock()
        with patch.object(updates, 'kubectl', return_value=response('one')) as command, patch.object(updates.sys.stdin, 'isatty', return_value=True), patch('builtins.input', return_value='DELETE TEMPORARY POD DATA ubuntu-201'):
            self.assertTrue(updates.drain_node('ubuntu-201', item, save, scheduled=False))
            self.assertIn('--delete-emptydir-data', command.call_args.args)
            self.assertIn('--force', command.call_args.args)
            save.assert_called_once()
        responses = [response('one'), response('one'), response('different')]
        with patch.object(updates, 'kubectl', side_effect=responses) as command, self.assertRaises(SetupError):
            updates.drain_node('ubuntu-201', item, Mock(), scheduled=True)
        self.assertFalse(any(call.args[0] == 'drain' for call in command.call_args_list))

    ##################################################################################################################################################
    # test_pending_maintenance_blocks_publication_and_appsメソッド
    # 未完了の退避・更新・認証・資源・復元・Minecraft保守が公開と初期設定を止める。
    ##################################################################################################################################################
    def test_pending_maintenance_blocks_publication_and_apps(self):
        from core.automation_runtime import require_no_maintenance
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            require_no_maintenance(state)
            for filename in ('backup-pending.json', 'update-pending.json', 'credentials-pending.json', 'resources-pending.json', 'restore-pending.json', 'minecraft-control.json'):
                pending = state / filename
                pending.touch()
                with self.assertRaises(SetupError):
                    require_no_maintenance(state)
                pending.unlink()

    ##################################################################################################################################################
    # test_operations_accepts_only_external_github_token_changesメソッド
    # 外部GitHub tokenの交換は許し、未反映OSパスワード変更は運用開始時に拒否する。
    ##################################################################################################################################################
    def test_operations_accepts_only_external_github_token_changes(self):
        import copy
        import yaml
        from operations import verify_configuration
        before = valid_settings()
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            (state / 'current-settings.yml').write_text(yaml.safe_dump(before), encoding='utf-8')
            (state / 'apps-ready').touch()
            for key in ('token', 'deploy_key_token', 'renovate_token'):
                after = copy.deepcopy(before)
                after['github'][key] = 'synthetic-replacement-token'
                verify_configuration(after, state)
            after = copy.deepcopy(before)
            after['password'] = 'synthetic-unapplied-password'
            with self.assertRaises(SetupError):
                verify_configuration(after, state)

    ##################################################################################################################################################
    # test_operations_rechecks_missing_or_outdated_restore_evidenceメソッド
    # 復元証跡がないか設定が変わっていれば、運用初期化で退避と復元検査をやり直す。
    ##################################################################################################################################################
    def test_operations_rechecks_missing_or_outdated_restore_evidence(self):
        import operations
        from versions import proposal_setup
        from bootstrap import github_environment
        from game.minecraft import minecraft_resources
        from bootstrap.automation_gate import update
        for evidence, enabled in ((item, flag) for item in (None, 'outdated', 'current') for flag in (True, False)):
            with self.subTest(evidence=evidence), tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
                state = Path(temp)
                source = state / 'fixture-settings.yml'
                source.write_bytes(b'synthetic-settings')
                digest = hashlib.sha256(source.read_bytes()).hexdigest()
                (state / 'operations-ready').write_text(json.dumps({'settings_sha256': digest}))
                if evidence:
                    (state / 'restore-verified.json').write_text(json.dumps({'run': 'fixture-run', 'settings_sha256': digest if evidence == 'current' else 'older'}))
                stack.enter_context(patch.object(operations, 'SETTINGS', source))
                stack.enter_context(patch.object(operations, 'verify_configuration'))
                stack.enter_context(patch.object(operations, 'current_full', return_value='fixture-run' if evidence == 'current' else None))
                consent = stack.enter_context(patch('backup.monthly_restore.consent'))
                stack.enter_context(patch.object(operations, 'timers'))
                backup = stack.enter_context(patch.object(operations, 'run_backup', return_value='fixture-run'))
                verify = stack.enter_context(patch.object(operations, 'verify_restore'))
                stack.enter_context(patch.object(proposal_setup, 'install'))
                stack.enter_context(patch('network.external_monitor.install'))
                protection = stack.enter_context(patch('security.github_rules.verify_operations'))
                settings = valid_settings()
                settings['github']['enabled'] = enabled
                api = stack.enter_context(patch('core.automation_runtime.github_api'))
                readiness = stack.enter_context(patch('bootstrap.automation_gate.update', side_effect=update if not enabled else None))
                environment = stack.enter_context(patch.object(github_environment, 'ensure'))
                stack.enter_context(patch.object(github_environment, 'controller_home', return_value=state))
                deploy = stack.enter_context(patch('orchestrate.deploy_key'))
                stack.enter_context(patch.object(minecraft_resources, 'run'))
                with patch.object(operations, 'prune_host_copies') as prune:
                    settings['github']['token'] = ''
                    with self.assertRaisesRegex(operations.SetupError, r'github\.token.*構築用PAT.*setup\.sh operations'):
                        operations.initialize(settings, state)
                    consent.assert_not_called()
                    protection.assert_not_called()
                    settings['github']['token'] = 'synthetic-setup-token'
                    operations.initialize(settings, state)
                prune.assert_called_once()
                readiness.assert_called_once_with(settings, 'production')
                api.assert_not_called()
                environment.assert_called_once()
                self.assertEqual(int(enabled), deploy.call_count)
                protection.assert_called_once_with(settings)
                consent.assert_called_once_with(state, ask=True)
                self.assertEqual(0 if evidence == 'current' else 1, verify.call_count)
                self.assertEqual(0 if evidence == 'current' else 1, backup.call_count)

    ##################################################################################################################################################
    # test_protected_reboot_requires_exact_interactive_confirmationメソッド
    # 保護hostの再起動は対話で対象名を含む完全一致の確認を要求する。
    ##################################################################################################################################################
    def test_protected_reboot_requires_exact_interactive_confirmation(self):
        for tty, answer, ok in [(False, 'REBOOT pve-04', False), (True, 'yes', False), (True, 'REBOOT pve-05', False), (True, 'REBOOT pve-04', True)]:
            with patch.object(updates.sys.stdin, 'isatty', return_value=tty), patch('builtins.input', return_value=answer):
                if ok:
                    updates.approve_reboot('pve-04')
                else:
                    with self.assertRaises(SetupError):
                        updates.approve_reboot('pve-04')

    ##################################################################################################################################################
    # test_missing_restore_evidence_prevents_backup_and_connectionメソッド
    # 運用準備の記録がなければ更新前バックアップも接続も始めない。
    ##################################################################################################################################################
    def test_missing_restore_evidence_prevents_backup_and_connection(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(updates, 'SETTINGS') as source, patch.object(updates, 'Remote') as remote, patch.object(updates, 'run_backup') as backup:
            source.read_bytes.return_value = b'fixture'
            with self.assertRaises(SetupError):
                updates.update(valid_settings(), Path(temp))
            remote.assert_not_called()
            backup.assert_not_called()


######################################################################################################################################################
# HealthTestsクラス
# 健康確認の異常と通知先の範囲を確認する。
######################################################################################################################################################
class HealthTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_disk_threshold_empty_and_invalid_responsesメソッド
    # disk使用率の閾値超過・空・不正値を正常扱いしないことを確かめる。
    ##################################################################################################################################################
    def test_disk_threshold_empty_and_invalid_responses(self):
        self.assertEqual(79, health.disk_usage(b'Use%\n 79%\n 1%\n'))
        for value in (b'', b'Use%\n', b'Use%\n80%\n', b'Use%\n101%\n', b'Use%\nunknown\n', b'Use%\n-1%\n'):
            with self.subTest(value=value), self.assertRaises(SetupError):
                health.disk_usage(value)

    ##################################################################################################################################################
    # test_health_all_failures_stop_without_treating_them_as_successメソッド
    # node・Helm・Service・アプリ・disk・kubelet・Ceph・Minecraftの各故障を検出する。
    ##################################################################################################################################################
    def test_health_all_failures_stop_without_treating_them_as_success(self):
        for failure in ('', 'nodes', 'helm', 'service', 'apps', 'disk', 'kubelet', 'ceph', 'minecraft'):
            with self.subTest(failure=failure), contextlib.ExitStack() as stack:
                health_state = Path(stack.enter_context(tempfile.TemporaryDirectory()))
                settings = valid_settings()
                cluster = stack.enter_context(patch.object(health, 'verify_cluster'))
                if failure == 'nodes':
                    cluster.side_effect = SetupError('synthetic')
                stack.enter_context(patch.object(health, 'command', return_value=types.SimpleNamespace(stdout=json.dumps([{'status': 'failed' if failure == 'helm' else 'deployed'}]).encode())))

                ######################################################################################################################################
                # resource 関数
                # Serviceの到達先とArgo CD状態を返し、指定した対象だけを異常にする。
                ######################################################################################################################################
                def resource(kind, *args, **kwargs):
                    if kind == 'service':
                        return {'status': {'loadBalancer': {'ingress': [] if failure == 'service' else [{'ip': settings['network']['service_ips']['argocd']}]}}}
                    return {
                        'items': [
                            {'metadata': {'name': name}, 'status': {'sync': {'status': 'OutOfSync' if failure == 'apps' else 'Synced'}, 'health': {'status': 'Healthy'}}}
                            for name in ('homepage', 'navidrome', 'minecraft', 'monitoring', 'mariadb-phpmyadmin', 'cloudflare')
                        ]
                    }
                stack.enter_context(patch('network.cloudflare_access.monitor'))
                stack.enter_context(patch.object(health, 'resource', side_effect=resource))
                remote = Mock(hosts={'ubuntu-101': {}, 'pve-04': {}})
                remote.run.side_effect = lambda name, script, read_only=False, timeout=None: types.SimpleNamespace(stdout=b'' if 'sha256sum -c' in script else b'{"active":false,"fingerprint":"fixture"}' if 'unmanaged.json' in script else (b'Use%\n90%\n' if failure == 'disk' else b'Use%\n10%\n') if 'df ' in script else (b'inactive' if failure == 'kubelet' else b'active'))
                stack.enter_context(patch.object(health, 'Remote', return_value=remote))
                stack.enter_context(patch.object(updates, 'ceph', side_effect=SetupError('synthetic') if failure == 'ceph' else None))
                from game.minecraft import minecraft_initial
                stack.enter_context(patch.object(minecraft_initial, 'verify_runtime', side_effect=SetupError('synthetic') if failure == 'minecraft' else None))
                if failure:
                    with self.assertRaises(SetupError):
                        health.check(settings, health_state)
                else:
                    health.check(settings, health_state)

    ##################################################################################################################################################
    # test_notice_refuses_targets_outside_nine_known_hostsメソッド
    # 通知IPが許可host一覧にない場合は送信コマンドを実行しない。
    ##################################################################################################################################################
    def test_notice_refuses_targets_outside_nine_known_hosts(self):
        value = valid_settings()
        value['appnotice'] = {'enabled': True, 'ip': '192.0.2.99', 'username': 'fixture'}
        with patch.object(health, 'Remote', return_value=Mock(hosts={'ubuntu-101': {'ip': '192.0.2.1', 'user': 'fixture'}})), patch.object(health, 'command') as command, self.assertRaises(SetupError):
            health.notify(value, 'backup', 'FAILED')
        command.assert_not_called()


if __name__ == '__main__':
    unittest.main()
