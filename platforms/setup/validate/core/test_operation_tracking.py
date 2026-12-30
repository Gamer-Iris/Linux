######################################################################################################################################################
# ファイル   : test_operation_tracking.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""管理記録と運用結果の分離、および呼出し区分を検査する。"""
import ast
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from teardown import host_baseline as baseline

EXPECTED = [('backup_cleanup.py', 'restore_check', 'run', False, 'script'), ('backup_cleanup.py', 'restore_check', 'run', True, 'inspect'), ('backup_cleanup.py', 'restore_check', 'run', True, "'pvesh get /cluster/resources --type vm --output-format json'"), ('backup_cleanup.py', 'prune', 'run', False, 'with_values(\'folder=/var/lib/etcd/linux-backups\\n[ "$(realpath -m "$folder")" = "$folder" ]\\n[ ! -L "$folder/$RUN.db" ]\\nrm -f -- "$folder/$RUN.db"\\n\', RUN=run)'), ('backup_etcd.py', 'export', 'run', False, "'install -d -m 700 /var/lib/etcd/linux-backups\\n'"), ('backup_etcd.py', 'export', 'source', True, "f'[ ! -L {path} ]\\ncat -- {path}\\n'"), ('backup_etcd.py', 'export', 'run', True, "'crictl inspecti ' + image + '\\n'"), ('backup_etcd.py', 'export', 'run', True, "f'if [ -f {path} ]; then echo present; else echo absent; fi\\n'"), ('backup_operations.py', 'host_configs', 'source', True, 'script'), ('backup_store.py', 'deliver_reader', 'run', False, 'script'), ('backup_virtual_machines.py', 'export', 'source', False, 'script'), ('backup_virtual_machines.py', 'export', 'run', True, "f'pvesh get /nodes/{node}/qemu/{vmid}/status/current --output-format json\\n'"), ('backup_virtual_machines.py', 'restore_test', 'consumer', False, 'run'), ('backup_virtual_machines.py', 'restore_test', 'run', False, 'disconnect'), ('backup_virtual_machines.py', 'restore_test', 'run', False, 'verify'), ('backup_virtual_machines.py', 'restore_test', 'run', False, 'shutdown'), ('backup_virtual_machines.py', 'restore_test', 'run', False, 'inspect'), ('backup_virtual_machines.py', 'capacity', 'run', True, "'ceph df --format json\\n'"), ('configuration_changes.py', 'firewall', 'run', False, "prefix + with_values(script, LAN=settings['network']['lan_cidr'], ROLE='other' if name == 'pve-06' else 'physical', MANAGEMENT=management_sources(settings), WEB_SOURCES=web_sources(settings, name), WEB_LEGACY=legacy_web_sources(before, name), EXTRA_ALLOWED=serialize(allowed), EXTRA_CLOSED=serialize(closed), OLD_ALLOWED=serialize(old_allowed), OLD_CLOSED=serialize(old_closed))"), ('configuration_changes.py', 'firewall', 'run', True, 'prefix + with_values(proxmox.PROTECTED_REACHABLE, PROTECTED=json.dumps(probes))'), ('configuration_changes.py', 'firewall', 'run', True, "'test ! -e /var/lib/linux-setup/ufw-before\\n'"), ('configuration_changes.py', 'firewall', 'run', True, 'prefix + with_values(proxmox.PROTECTED_REACHABLE, PROTECTED=json.dumps(probes))'), ('configuration_changes.py', 'firewall', 'run', False, 'prefix + proxmox.FIREWALL_KEEP'), ('configuration_changes.py', 'firewall', 'run', True, "'ss -H -lntup\\n'"), ('configuration_changes.py', 'ufw_state', 'run', True, 'with_values(script, ARCHIVE=archive)'), ('configuration_changes.py', 'protected_rules', 'run', True, "guard.node_command(settings, name, 'closed', None, None)"), ('configuration_changes.py', 'protected_rules', 'run', False, '\'match() { grep "$@"; }\\n\' + keep'), ('configuration_changes.py', 'protected_rules', 'run', True, "guard.node_command(before, name, 'closed', None, None)"), ('configuration_changes.py', 'protected_rules', 'run', False, 'with_values(rollback_vm, DIGEST=digest)'), ('configuration_changes.py', 'protected_rules', 'run', True, "guard.node_command(before, name, 'closed', None, None)"), ('configuration_changes.py', 'protected_rules', 'run', False, 'with_values(rollback_physical, ARCHIVE=archive)'), ('configuration_changes.py', 'protected_rules', 'run', True, "with_values(proxmox.PROTECTED_REACHABLE, PROTECTED=json.dumps(before['safety']['protected_hosts']))"), ('confirmation_capture.py', 'boot_policy', 'run', True, "'pvesh get /nodes/pve-01/qemu/101/config --output-format json\\n'"), ('confirmation_capture.py', 'boot_policy', 'run', True, 'script'), ('confirmation_capture.py', 'home_sample', 'run', True, "'systemctl list-timers --all --no-legend --plain linux-*.timer\\n'"), ('confirmation_capture.py', 'home_sample', 'run', True, 'script'), ('confirmation_capture.py', 'collect', 'run', True, 'script'), ('confirmation_capture.py', 'neighbours', 'run', True, 'script'), ('confirmation_capture.py', 'isolation', 'run', True, 'script'), ('confirmation_capture.py', 'isolation', 'run', True, 'command'), ('confirmation_capture.py', 'starts', 'run', True, "'cat /var/lib/linux-control-watch/status.json\\n'"), ('confirmation_capture.py', 'starts', 'run', True, 'script'), ('confirmation_infrastructure.py', 'host_samples', 'run', True, 'script'), ('confirmation_infrastructure.py', 'endpoint_sample', 'run', True, 'script'), ('confirmation_infrastructure.py', 'endpoint_sample', 'run', True, 'script'), ('containerd_upgrade.py', 'upgrade', 'run', False, "install_script(node, plan['old'], target)"), ('control_watch_setup.py', 'install', 'run', False, 'script'), ('control_watch_setup.py', 'planned', 'run', False, 'OWNED + script'), ('control_watch_setup.py', 'planned', 'run', False, 'OWNED + clear'), ('control_watch_setup.py', 'healthy', 'run', True, 'script'), ('deferred.py', 'home', 'run', True, "'python3 -B /var/lib/linux-setup/incident_isolation.py placement\\n'"), ('degraded.py', 'controller_host', 'run', True, 'script'), ('degraded.py', 'controller_host', 'run', True, 'script'), ('degraded.py', 'schedule_sample', 'run', True, 'script'), ('encryption_backup.py', 'export', 'run', True, 'source'), ('encryption_backup.py', 'export', 'run', True, "'crictl inspecti ' + image + '\\n'"), ('github_rules.py', 'deployment', 'run', True, "'cat /etc/machine-id\\n'"), ('health_operations.py', 'check', 'run', True, "'test ! -e /etc/sudoers.d/linux-setup-key-registration && test ! -L /etc/sudoers.d/linux-setup-key-registration && test ! -e /run/linux-setup-key-registration\\n'"), ('health_operations.py', 'check', 'run', True, "'LC_ALL=C df --output=pcent -x tmpfs -x devtmpfs\\n'"), ('health_operations.py', 'check', 'run', False, "'python3 -B /var/lib/linux-setup/incident_isolation.py sample\\n'"), ('health_operations.py', 'check', 'run', True, 'WARNING_QUERY'), ('health_operations.py', 'check', 'run', True, "'systemctl is-active kubelet\\n'"), ('node_guard.py', 'verify_remote', 'run', True, 'script'), ('node_guard_control.py', 'authority', 'run', False, 'script'), ('node_guard_control.py', 'authority', 'run', False, 'script'), ('node_guard_control.py', 'authority', 'run', True, 'script'), ('node_guard_control.py', 'operate', 'run', True, 'script'), ('node_guard_control.py', 'operate', 'run', False, 'script'), ('node_guard_control.py', 'reapply', 'run', False, 'script + install_script(settings, name, mac)'), ('node_guard_control.py', 'reapply', 'run', False, "'python3 /etc/linux-node-guard/runtime.py commit\\n'"), ('operations.py', 'prune_host_copies', 'run', False, "'python3 /var/lib/linux-setup-baseline/runtime.py prune-copies\\n'"), ('public_security.py', 'translations', 'run', True, 'script'), ('public_security.py', 'forwarding', 'run', True, 'script'), ('public_security.py', 'receivers', 'run', True, "'LC_ALL=C ufw status\\n'"), ('public_security.py', 'responses', 'run', True, 'script'), ('public_security.py', 'responses', 'run', True, 'command'), ('reboot_virtual_machines.py', 'reboot', 'run', False, "'systemctl is-active --quiet linux-confirmation-reboot.timer || systemd-run --unit=linux-confirmation-reboot --on-active=30s /usr/bin/systemctl reboot\\n'"), ('reboot_virtual_machines.py', 'inspection', 'run', True, "'pvesh get /nodes/pve-01/qemu/101/config --output-format json\\n'"), ('reboot_virtual_machines.py', 'inspection', 'run', True, "watch.OWNED + watch.ACTIVE + 'cat ' + str(watch.watch.STATE)"), ('reboot_virtual_machines.py', 'inspection', 'run', True, 'script'), ('recovery_delivery.py', 'refresh', 'run', False, "'python3 -B /var/lib/linux-setup/incident_isolation.py sample\\n'"), ('recovery_delivery.py', 'refresh', 'run', False, 'script'), ('recovery_delivery.py', 'sync_reader', 'run', True, 'WARNING_QUERY'), ('recovery_delivery.py', 'issues', 'run', True, 'script'), ('recovery_delivery.py', 'execute', 'run', False, 'script'), ('recovery_guest.py', 'user_action', 'run', True, "'true\\n'"), ('security_inventory.py', 'collect', 'run', True, "'containerd --version\\nrunc --version\\nuname -r\\n'"), ('security_inventory.py', 'collect', 'run', True, 'script'), ('ssh_login.py', 'check', 'run', True, 'with_values(QUERY, CHECK=json.dumps(config))'), ('sync_repository.py', 'prune_copies', 'run', False, 'script'), ('timed_publication.py', 'arm', 'run', False, 'prepare_script(settings, dict(record, worker=worker))'), ('timed_publication.py', 'finish', 'run', True, 'script'), ('timed_publication.py', 'finish', 'run', False, 'script'), ('trial_control.py', 'host', 'run', False, 'script'), ('trial_watch.py', 'machine', 'run', True, 'PVE'), ('update_operations.py', 'protected', 'run', True, 'script'), ('update_operations.py', 'ceph', 'run', True, "'ceph health --format json\\n'"), ('update_operations.py', 'boot_id', 'run', True, "'cat /proc/sys/kernel/random/boot_id\\n'"), ('update_operations.py', 'vm_host_guard', 'run', True, 'script'), ('update_operations.py', 'update', 'run', True, "'/usr/local/sbin/linux-cifs-support check\\n'"), ('update_operations.py', 'update', 'run', False, "'systemd-run --unit=linux-update-reboot --on-active=30s /usr/bin/systemctl reboot\\n'"), ('update_operations.py', 'update', 'run', False, "'ceph osd unset noout\\n'"), ('update_operations.py', 'update', 'run', False, "package_script(plan['run'])"), ('update_operations.py', 'update', 'run', False, "'ceph osd set noout\\n'"), ('update_operations.py', 'waiting_reboots', 'run', False, "'systemd-run --unit=linux-update-reboot --on-active=30s /usr/bin/systemctl reboot\\n'")]


EXPECTED += [
    ('upgrade_runtime.py', 'update_nodes', 'run', False, "kubernetes_script(node, new['kubernetes']['version'], 'kubeadm')"),
    ('upgrade_runtime.py', 'update_nodes', 'run', False, "install_script(node, old['versions']['containerd'], new['versions']['containerd'])"),
    ('upgrade_runtime.py', 'update_nodes', 'run', False, "kubernetes_script(node, new['kubernetes']['version'], 'kubelet')"),
]


######################################################################################################################################################
# TrackingTestsクラス
# 読むだけの操作と変更操作の分類を固定する。
######################################################################################################################################################
class TrackingTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_remote_call_classificationメソッド
    # 各呼出しの本文と区分が、レビューした一覧と一致する。
    ##################################################################################################################################################
    def test_remote_call_classification(self):
        rows = []
        for path in sorted((p for p in Path(__file__).resolve().parents[2].rglob('*.py') if p.name in ('*.py', 'api_endpoint.py', 'application_secrets.py', 'apps.py', 'argocd_apply.py', 'automation_runtime.py', 'backup_cleanup.py', 'backup_database.py', 'backup_etcd.py', 'backup_operations.py', 'backup_retired.py', 'backup_store.py', 'backup_virtual_machines.py', 'backup_volumes.py', 'bedrock_address.py', 'browser_runtime.py', 'calico_pools.py', 'ceph_safety.py', 'cloudflare_access.py', 'cloudflare_initial.py', 'configuration_changes.py', 'confirmation_capture.py', 'confirmation_infrastructure.py', 'containerd_install.py', 'containerd_upgrade.py', 'control_plane_security.py', 'control_watch_setup.py', 'controller_recovery.py', 'controller_state.py', 'credential_apps.py', 'credentials.py', 'deferred.py', 'degraded.py', 'encryption_backup.py', 'external_monitor.py', 'github_environment.py', 'github_rules.py', 'health_operations.py', 'homepage_configuration.py', 'homepage_credentials.py', 'homepage_network.py', 'homepage_public.py', 'homepage_resources.py', 'homepage_settings.py', 'host_baseline.py', 'incident_isolation.py', 'inventory.py', 'inventory_names.py', 'minecraft_artifacts.py', 'minecraft_backup.py', 'minecraft_configuration.py', 'minecraft_control.py', 'minecraft_initial.py', 'minecraft_privacy.py', 'minecraft_release.py', 'minecraft_resources.py', 'monthly_restore.py', 'node_guard.py', 'node_guard_control.py', 'notification_probe.py', 'operation_lock.py', 'operation_receipts.py', 'operations.py', 'operations_runtime.py', 'optional_services.py', 'orchestrate.py', 'password_policy.py', 'periodic_maintenance.py', 'physical_inventory.py', 'private_output.py', 'proxmox.py', 'proxmox_checks.py', 'public_network.py', 'public_security.py', 'publication.py', 'publication_guard.py', 'reboot_virtual_machines.py', 'recovery_delivery.py', 'recovery_guest.py', 'render_environment.py', 'proposal_setup.py', 'resource_datapack.py', 'restore_applications.py', 'security_health.py', 'security_inventory.py', 'security_review.py', 'security_settings.py', 'settings_lifecycle.py', 'settings_scope.py', 'ssh_client.py', 'ssh_keys.py', 'ssh_login.py', 'sync_repository.py', 'teardown.py', 'teardown_remote.py', 'teardown_rules.py', 'timed_publication.py', 'transient_settings.py', 'trial_control.py', 'trial_watch.py', 'update_operations.py', 'upgrade.py', 'upgrade_runtime.py', 'verify_collections.py', 'version_catalog.py', 'version_compatibility.py', 'version_health.py', 'version_lock.py', 'version_proposal.py', 'version_sources.py') and 'validate' not in p.parts), key=lambda p: p.name):
            for fn in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for node in ast.walk(fn):
                        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == 'remote' and node.func.attr in ('run', 'source', 'consumer'):
                            read_only = any(k.arg == 'read_only' and isinstance(k.value, ast.Constant) and k.value.value is True for k in node.keywords)
                            rows.append((path.name, fn.name, node.func.attr, read_only, ast.unparse(node.args[1]) if len(node.args) > 1 else ''))
        self.assertEqual(EXPECTED, rows)

    ##################################################################################################################################################
    # test_unmanaged_names_never_become_ownedメソッド
    # 管理外の名前を保持し、既知の物と混同しない。
    ##################################################################################################################################################
    def test_unmanaged_names_never_become_owned(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(baseline, 'STATE', Path(temporary)):
            before = {'files': {'original': {}}, 'packages': {'base': '1'}}
            after = {'files': {'managed': {}}, 'packages': {'added': '1'}}
            result = baseline.unmanaged(before, after, {'original': {}, 'managed': {}, 'foreign': {}}, {'base': '2', 'added': '1', 'foreign-package': '1'})
            self.assertEqual({'files': ['foreign'], 'packages': ['foreign-package']}, result)
            self.assertEqual(result, baseline.unmanaged(before, after, {}, {}))
            self.assertNotIn('foreign', after['files'])

    ##################################################################################################################################################
    # test_reboot_checkpoint_precedes_reservationメソッド
    # 記録の失敗で再起動予約へ進まない順序を検査する。
    ##################################################################################################################################################
    def test_reboot_checkpoint_precedes_reservation(self):
        from core.operations_runtime import Remote
        from unittest.mock import Mock
        remote = Remote.__new__(Remote)
        remote.source = Mock(return_value=(['fixture'], b''))
        with patch('core.operations_runtime.command', return_value=Mock(stderr=b'')):
            remote.run('pve-01', 'systemd-run --on-active=30s systemctl reboot\n')
        script = remote.source.call_args.args[1]
        self.assertLess(script.index('systemctl stop'), script.index('prepare-reboot'))
        self.assertLess(script.index('prepare-reboot'), script.index('systemd-run'))
        self.assertTrue(remote.source.call_args.kwargs['read_only'])

    ##################################################################################################################################################
    # test_previous_copies_only_and_unknown_file_refusedメソッド
    # 同一機器の旧世代だけを消し、現世代と記録外の物を保護する。
    ##################################################################################################################################################
    def test_previous_copies_only_and_unknown_file_refused(self):
        import uuid
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, copies = root / 'state', root / 'copies'
            state.mkdir()
            copies.mkdir()
            current, old = str(uuid.uuid4()), str(uuid.uuid4())
            before = {'generation': current, 'machine_id': 'fixture'}
            baseline.save(state / 'before.json', before)
            (copies / current).mkdir()
            folder = copies / old
            folder.mkdir()
            baseline.save(folder / 'current.json', {'generation': old, 'machine_id': 'fixture', 'files': {}})
            machine = root / 'machine-id'
            machine.write_text('fixture')
            real_path = Path

            ##########################################################################################################################################
            # path 関数
            # 機器IDの参照だけを検査用のファイルへ切り替える。
            ##########################################################################################################################################
            def path(value):
                return machine if str(value) == '/etc/machine-id' else real_path(value)
            with patch.object(baseline, 'STATE', state), patch.object(baseline, 'RESTORE_COPIES', copies), patch.object(baseline, 'Path', path):
                (folder / 'foreign').write_text('keep')
                with self.assertRaises(ValueError):
                    baseline.prune_restore_copies()
                self.assertTrue((folder / 'foreign').exists())
                (folder / 'foreign').unlink()
                baseline.prune_restore_copies()
                self.assertFalse(folder.exists())
                self.assertTrue((copies / current).exists())

    ##################################################################################################################################################
    # test_read_only_source_never_tracksメソッド
    # 読むだけの要求は、物理機でも直接bashへ渡す。
    ##################################################################################################################################################
    def test_read_only_source_never_tracks(self):
        from core.operations_runtime import Remote
        from unittest.mock import Mock
        remote = Remote.__new__(Remote)
        remote.root = Mock(return_value=('sudo -n', b''))
        remote.base = Mock(return_value=['ssh-fixture'])
        argv, payload = remote.source('pve-04', 'df -h\n', read_only=True)
        self.assertEqual('sudo -n bash -s', argv[-1])
        self.assertIn(b'hostname -s', payload)
        self.assertNotIn('runtime.py', argv[-1])

    ##################################################################################################################################################
    # test_cli_preserves_operation_exit_and_labelメソッド
    # 内側の終了コードと処理名を呼出し元へ伝える。
    ##################################################################################################################################################
    def test_cli_preserves_operation_exit_and_label(self):
        from types import SimpleNamespace
        import io
        import contextlib
        args = SimpleNamespace(action='track', operation='update-packages')
        error = io.StringIO()
        with patch.object(baseline.argparse.ArgumentParser, 'parse_args', return_value=args), patch.object(baseline.os, 'geteuid', return_value=0, create=True), patch.object(baseline, 'tracked_operation', return_value=23), patch.object(baseline.sys, 'stdin', io.StringIO('fixture')), contextlib.redirect_stderr(error):
            with self.assertRaises(SystemExit) as caught:
                baseline.main()
        self.assertEqual(23, caught.exception.code)
        self.assertIn('update-packages', error.getvalue())
        self.assertIn('exit=23', error.getvalue())
