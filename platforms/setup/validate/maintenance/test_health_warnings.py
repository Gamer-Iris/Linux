######################################################################################################################################################
# ファイル   : test_health_warnings.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""管理記録の警告で日常運用を止めず、解体の拒否は保つ。"""
import contextlib
import json
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from maintenance import health_operations as health
from teardown import host_baseline
from security.ssh_keys import SetupError


######################################################################################################################################################
# warning_health 関数
# 外部機器を模擬し、実際のhealthに管理記録の警告を渡す。
######################################################################################################################################################
@contextlib.contextmanager
def warning_health(directory):
    actual = health.check
    settings = {'network': {'service_ips': {'argocd': 'fixture'}}, 'appnotice': {'enabled': True}}
    apps = [{'metadata': {'name': name}, 'status': {'sync': {'status': 'Synced'}, 'health': {'status': 'Healthy'}}} for name in ('homepage', 'navidrome', 'minecraft', 'monitoring', 'mariadb-phpmyadmin', 'cloudflare')]
    remote = Mock(hosts={'pve-04': {}})

    ##################################################################################################################################################
    # run 関数
    # 記録警告と正常なディスク使用率を返す。
    ##################################################################################################################################################
    def run(name, script, **kwargs):
        return Mock(stdout=b'{"active":true,"fingerprint":"fixture"}' if 'unmanaged.json' in script else b'Use%\n10%\n')
    remote.run.side_effect = run

    ##################################################################################################################################################
    # resource 関数
    # 稼働している管理ServiceとApplicationを返す。
    ##################################################################################################################################################
    def resource(kind, *args, **kwargs):
        return {'status': {'loadBalancer': {'ingress': [{'ip': 'fixture'}]}}} if kind == 'service' else {'items': apps}

    ##################################################################################################################################################
    # check 関数
    # 呼出し元が渡す設定に依存せず実際のhealthを検査する。
    ##################################################################################################################################################
    def check(*args, **kwargs):
        actual(settings, directory)
    with patch('network.cloudflare_access.monitor'), patch.object(health, 'Remote', return_value=remote), patch.object(health, 'verify_cluster'), patch.object(health, 'command', return_value=Mock(stdout=b'[{"status":"deployed"}]')), patch.object(health, 'resource', side_effect=resource), patch.object(health, 'notify') as notice, patch('maintenance.update_operations.ceph'), patch('game.minecraft.minecraft_initial.verify_runtime'):
        yield check, notice


######################################################################################################################################################
# WarningTestsクラス
# 警告の通知間隔、運用継続、解体拒否を確認する。
######################################################################################################################################################
class WarningTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_displaced_warningsメソッド
    # 移設中の代替通知が失敗した場合も、再送の判定に失敗を伝える。
    ##################################################################################################################################################
    def test_displaced_warnings(self):
        with patch('maintenance.recovery_guest.displaced', return_value=True), patch.object(health, 'security_notify', side_effect=OSError()):
            for action in ('security-health', 'ssh-login'):
                with self.assertRaises(OSError):
                    health.notify({'appnotice': {'enabled': True}}, action, 'WARNING')
            health.notify({}, 'backup', 'END')

    ##################################################################################################################################################
    # test_warning_delivery_is_bounded_and_persistentメソッド
    # 再実行・内容変更・24時間経過・通知失敗を区別する。
    ##################################################################################################################################################
    def test_warning_delivery_is_bounded_and_persistent(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(health, 'notify') as notice, patch.object(health.time, 'time', return_value=100000) as clock:
            state = Path(temporary)
            settings = {'appnotice': {'enabled': True}}
            for _ in range(3): health.record_warnings(settings, state, {'pve-04': 'a'})
            self.assertEqual(1, notice.call_count)
            health.record_warnings(settings, state, {'pve-04': 'b'})
            self.assertEqual(2, notice.call_count)
            clock.return_value += 86399
            health.record_warnings(settings, state, {'pve-04': 'b'})
            self.assertEqual(2, notice.call_count)
            clock.return_value += 1
            notice.side_effect = SetupError('synthetic')
            health.record_warnings(settings, state, {'pve-04': 'b'})
            self.assertEqual(3, notice.call_count)
            self.assertEqual('failed', json.loads((state / 'health-warnings.json').read_text())['delivery'])
            self.assertEqual(100000, json.loads((state / 'health-warnings.json').read_text())['notified_at'])
            notice.side_effect = None
            clock.return_value += 60
            health.record_warnings(settings, state, {'pve-04': 'b'})
            self.assertEqual(4, notice.call_count)
            self.assertEqual(clock.return_value, json.loads((state / 'health-warnings.json').read_text())['notified_at'])
            clock.return_value += 86399
            health.record_warnings(settings, state, {'pve-04': 'b'})
            self.assertEqual(4, notice.call_count)
            health.record_warnings(settings, state, {})
            self.assertEqual({}, json.loads((state / 'health-warnings.json').read_text())['warnings'])
            health.record_warnings(settings, state, {'pve-04': 'b'})
            self.assertEqual(5, notice.call_count)
            clock.return_value += 1
            health.record_warnings({}, state, {'pve-04': 'c'})
            saved = json.loads((state / 'health-warnings.json').read_text())
            self.assertEqual(saved['delivery'], 'disabled')
            self.assertEqual(saved['notified_at'], clock.return_value - 1)
            health.record_warnings(settings, state, {'pve-04': 'c'})
            self.assertEqual(6, notice.call_count)

    ##################################################################################################################################################
    # test_reboot_update_and_containerd_finish_with_warningメソッド
    # 既存の最後まで通す試験へ実際の警告ありhealthを組み込む。
    ##################################################################################################################################################
    def test_reboot_update_and_containerd_finish_with_warning(self):
        from validate.maintenance.test_reboot_virtual_machines import RebootTests
        from validate.maintenance.test_update_operations import UpdateTests
        from validate.versions.test_containerd_upgrade import ContainerdUpgradeTests
        for operation in ('reboot', 'update', 'containerd'):
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                state = root / 'health'
                state.mkdir()
                with warning_health(state) as (check, notice):
                    if operation == 'reboot':
                        RebootTests().exercise(root, health_check=check)
                    elif operation == 'update':
                        UpdateTests().test_all_nine_targets_in_order_without_protected_vm_ids(health_check=check)
                    else:
                        ContainerdUpgradeTests().test_failed_node_stops_next_target_and_retry_preserves_backup(health_check=check)
                    self.assertEqual({'pve-04': 'fixture'}, json.loads((state / 'health-warnings.json').read_text())['warnings'])

    ##################################################################################################################################################
    # test_backup_completes_with_warning_and_teardown_refusesメソッド
    # 警告を記録した状態で全退避を完了し、解体の未完了記録は拒否する。
    ##################################################################################################################################################
    def test_backup_completes_with_warning_and_teardown_refuses(self):
        from backup import backup_operations as backup
        with tempfile.TemporaryDirectory() as temporary, contextlib.ExitStack() as stack:
            state = Path(temporary)
            (state / 'cluster-uid').write_text('fixture')
            with warning_health(state) as (check, notice): check()
            store = Mock()
            volume = {'key': 'database', 'name': 'mariadb-phpmyadmin-pvc', 'namespace': 'mariadb-phpmyadmin', 'size': 1}
            for name, value in [('recover_backup', Mock()), ('open_store', Mock(return_value=store)), ('Remote', Mock()), ('Quiesce', Mock()), ('host_configs', Mock()), ('resource', Mock(return_value={'items': [{'metadata': {'labels': {'sealedsecrets.bitnami.com/sealed-secrets-key': 'active'}}, 'data': {'tls.key': 'Zml4dHVyZQ=='}}]}))]:
                stack.enter_context(patch.object(backup, name, value))
            stack.enter_context(patch.object(backup.volumes, 'inventory', return_value=[volume]))
            stack.enter_context(patch.object(backup.volumes, 'export'))
            stack.enter_context(patch.object(backup.volumes, 'release_readonly'))
            stack.enter_context(patch.object(backup.database, 'export', return_value={}))
            stack.enter_context(patch.object(backup.etcd, 'export', return_value={}))
            stack.enter_context(patch.object(backup.machines, 'export', return_value=[]))
            stack.enter_context(patch('backup.degraded.records', return_value={}))
            stack.enter_context(patch('backup.degraded.signature', return_value='fixture'))
            run = backup.run_backup({'backup': {'auto_prune': False}}, state, full=True, settings_content=b'fixture')
            self.assertTrue((state / 'operations' / run / 'backup-complete.json').exists())
            self.assertFalse((state / 'backup-pending.json').exists())
            (state / 'checkpoint-pending.json').write_text('{}')
            with patch.object(host_baseline, 'STATE', state), self.assertRaisesRegex(ValueError, 'checkpoint incomplete'):
                host_baseline.validate_restore({}, {})
            with self.assertRaises(ValueError):
                host_baseline.restoration_plan({'files': {}, 'packages': {}}, {'files': {}, 'packages': {}}, {'foreign': {'kind': 'file'}}, {})

    ##################################################################################################################################################
    # test_warning_notice_contains_hosts_without_valuesメソッド
    # 警告と機器名を既存のDiscord通知経路へ渡す。
    ##################################################################################################################################################
    def test_warning_notice_contains_hosts_without_values(self):
        remote = Mock(hosts={'pve-04': {'ip': '192.0.2.4', 'user': 'fixture'}})
        remote.base.return_value = ['ssh-fixture']
        settings = {'appnotice': {'enabled': True, 'ip': '192.0.2.4', 'username': 'fixture'}}
        with patch('network.cloudflare_access.monitor'), patch.object(health, 'Remote', return_value=remote), patch.object(health, 'command') as command:
            health.notify(settings, 'health', 'WARNING', '管理記録の警告: pve-04')
        body = command.call_args.kwargs['data'].decode()
        self.assertIn('WARNING', body)
        self.assertIn('管理記録の警告: pve-04', body)
        self.assertNotIn('192.0.2.4', body)
