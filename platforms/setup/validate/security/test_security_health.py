######################################################################################################################################################
# ファイル   : test_security_health.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""期限と監視の停止条件を模擬し、外部へ接続せず確認する。"""
import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from security import security_health as health
from network import external_monitor as monitor


######################################################################################################################################################
# SecurityHealthTestsクラス
# 停止・期限超過・閉鎖失敗を正常扱いしないことを確認する。
######################################################################################################################################################
class SecurityHealthTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_admin_expiryメソッド
    # 管理元と使用中の証明書の期限と差をAPIなしで判定する。
    ##################################################################################################################################################
    def test_admin_expiry(self):
        import base64
        from types import SimpleNamespace
        now = datetime.datetime(2027, 1, 1, tzinfo=datetime.timezone.utc).timestamp()
        settings = {'nodes': {'control_plane': [{}]}}
        cert = SimpleNamespace(stdout=base64.b64encode(b'certificate'))
        soon = SimpleNamespace(stdout=b'notAfter=Jan  6 00:00:00 2027 GMT')
        valid = SimpleNamespace(stdout=b'notAfter=Apr  1 00:00:00 2027 GMT')
        with tempfile.TemporaryDirectory() as temp, patch('core.automation_runtime.privileged', return_value=cert) as root, patch('core.automation_runtime.command') as run:
            state = Path(temp)
            run.side_effect = [cert, valid, valid]
            self.assertEqual(health.local_issues(settings, state, now), {})
            self.assertNotIn('--kubeconfig', run.call_args_list[0].args[0])
            self.assertIn('/etc/kubernetes/admin.conf', root.call_args.args[1])
            self.assertTrue(root.call_args.args[1][-1].endswith('client-certificate-data}'))
            run.side_effect = [SimpleNamespace(stdout=base64.b64encode(b'old')), soon, valid]
            result = health.local_issues(settings, state, now)
            self.assertEqual(result['credential-kubeconfig'], 'high')
            self.assertIn('kubeconfig-drift', result)
            with patch('maintenance.health_operations.security_notify') as send:
                health.record(settings, state, result, now)
                self.assertIn('kubeconfig', send.call_args.args[-1])
                self.assertIn('手動', send.call_args.args[-1])
            run.side_effect = [cert, soon, soon]
            result = health.local_issues(settings, state, now - 10 * 86400)
            self.assertEqual(result, {'credential-kubeconfig': 'medium', 'credential-admin-conf': 'medium'})
            run.side_effect = [cert, soon, soon]
            self.assertEqual(health.local_issues(settings, state, now + 9 * 86400)['credential-admin-conf'], 'high')
            self.assertTrue(all('config' in call.args[0] or 'openssl' in call.args[0] for call in run.call_args_list))
            root.side_effect = OSError('unavailable')
            run.side_effect = [cert, soon]
            self.assertIn('kubeconfig-unavailable', health.local_issues(settings, state, now))

    ##################################################################################################################################################
    # test_pending_deliveryメソッド
    # 直近の通知が成功していても、別の警告の送信中断は次回に送る。
    ##################################################################################################################################################
    def test_pending_delivery(self):
        with tempfile.TemporaryDirectory() as temp, patch('maintenance.health_operations.security_notify') as notify, patch.object(health.time, 'time', return_value=100002):
            state = Path(temp)
            issues = {'alert': 'high'}
            health.record({}, state, issues, 100000)
            notify.side_effect = KeyboardInterrupt()
            with self.assertRaises(KeyboardInterrupt):
                health.record({}, state, {'next': 'high'}, 100001)
            notify.side_effect = None
            health.record({}, state, {'next': 'high'}, 100002)
            self.assertEqual(notify.call_count, 3)
            disabled = {'features': {'discord': False}}
            previous = json.loads((state / 'security-health.json').read_text())
            with patch.object(health.time, 'time', return_value=100003):
                result = health.record(disabled, state, issues, 100003)
            self.assertEqual(result['delivery'], 'disabled')
            self.assertEqual(result['notified_at'], previous['notified_at'])
            notify.reset_mock()
            notify.side_effect = OSError()
            with self.assertRaises(OSError):
                health.record({}, state, issues, 100004)
            notify.side_effect = None
            with patch.object(health.time, 'time', return_value=100010):
                self.assertEqual(health.record({}, state, issues, 100005)['notified_at'], 100010)
            health.record({}, state, issues, 186409)
            self.assertEqual(notify.call_count, 2)

    ##################################################################################################################################################
    # test_advisory_deadline_does_not_resetメソッド
    # 修正版公開日を起点にし、再登録で期限を後ろへ動かさない。
    ##################################################################################################################################################
    def test_advisory_deadline_does_not_reset(self):
        from security import security_review
        with tempfile.TemporaryDirectory() as temp, patch('maintenance.health_operations.security_notify'):
            state = Path(temp)
            security_review.record(state, 'CVE-2026-12345', 'high', '2026-12-01')
            security_review.record(state, 'CVE-2026-12345', 'high', '2026-12-02')
            finding = json.loads((state / 'security-findings.json').read_text())['cve-2026-12345']
            first = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc).timestamp()
            self.assertEqual(finding['published_at'], first)
            result = health.record({}, state, {'cve-2026-12345': 'high'}, first + 4 * 86400, first_seen={'cve-2026-12345': first})
            self.assertEqual(result['overdue'], ['cve-2026-12345'])
            security_review.record(state, 'CVE-2026-12345', 'high', '2026-12-01', resolved=True)
            self.assertIsNotNone(json.loads((state / 'security-findings.json').read_text())['cve-2026-12345']['resolved_at'])

    ##################################################################################################################################################
    # test_expiry_backups_and_leftoversメソッド
    # 空の任意期限は通し、期限接近・古い退避・保守の残りは検出する。
    ##################################################################################################################################################
    def test_expiry_backups_and_leftovers(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            now = datetime.datetime(2027, 1, 1, tzinfo=datetime.timezone.utc).timestamp()
            self.assertEqual(health.local_issues({}, state, now), {})
            (state / 'operations-ready').touch()
            values = health.local_issues({'security': {'credential_expiry': {'github_setup': '2027-01-05', 'smb_backup': ''}}}, state, now)
            self.assertEqual(values['credential-github-setup'], 'high')
            for key in ('backup-daily', 'backup-weekly', 'backup-minecraft', 'restore-monthly'):
                self.assertIn(key, values)
            for name in ('latest-full-backup', 'latest-minecraft-backup', 'restore-verified.json'):
                path = state / name
                path.touch()
                os.utime(path, (now, now))
            self.assertEqual(health.local_issues({}, state, now), {})
            (state / 'settings-pending.json').touch()
            self.assertIn('unfinished-maintenance', health.local_issues({}, state, now))
            self.assertIn('backup-minecraft', health.local_issues({}, state, now + 9 * 3600))
            monthly = state / 'monthly-restore-complete.json'
            monthly.touch()
            os.utime(monthly, (now - 35 * 86400, now - 35 * 86400))
            self.assertIn('restore-monthly', health.local_issues({}, state, now))

    ##################################################################################################################################################
    # test_local_alert_survives_cluster_failureメソッド
    # クラスタが応答しなくても期限警告を保存し、同時障害を通知する。
    ##################################################################################################################################################
    def test_local_alert_survives_cluster_failure(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(health, 'local_issues', return_value={'backup-daily': 'high'}), patch.object(health, 'cluster_issues', side_effect=RuntimeError('offline')), patch('security.node_guard_control.verify_remote', side_effect=RuntimeError('offline')), patch('maintenance.health_operations.security_notify') as notify:
            result = health.check({}, Path(temp))
            self.assertEqual(set(result['active']), {'backup-daily', 'cluster-state-unavailable', 'node-boundary-changed'})
            notify.assert_called_once()

    ##################################################################################################################################################
    # test_only_tunnel_intentionally_has_no_automatic_syncメソッド
    # 公開専用の手動同期は除き、通常アプリの自動同期停止を検出する。
    ##################################################################################################################################################
    def test_only_tunnel_intentionally_has_no_automatic_sync(self):
        objects = [{'metadata': {'name': 'cloudflare'}, 'spec': {}}]
        with patch.object(health, 'resource', side_effect=lambda kind, **kwargs: {'items': objects if kind == 'applications' else []}):
            self.assertEqual(health.cluster_issues(), {})
            objects.append({'metadata': {'name': 'homepage'}, 'spec': {}})
            self.assertIn('application-sync-paused', health.cluster_issues())
        job = {'metadata': {'name': 'minecraft-rcon-bluemap-reload'}, 'spec': {'suspend': True}}
        with patch.object(health, 'resource', side_effect=lambda kind, **kwargs: {'items': [job] if kind == 'cronjobs' else []}):
            self.assertEqual(health.cluster_issues(), {})
            job['spec']['suspend'] = False
            self.assertIn('manual-job-active', health.cluster_issues())

    ##################################################################################################################################################
    # test_deadline_and_notification_retryメソッド
    # 再実行で修正期限を延ばさず、通知失敗と期限超過を再通知する。
    ##################################################################################################################################################
    def test_deadline_and_notification_retry(self):
        self.enterContext(patch.object(health.time, 'time', side_effect=[100000, 186400]))
        with tempfile.TemporaryDirectory() as temp, patch('maintenance.health_operations.notify') as notify:
            state = Path(temp)
            settings = {'appnotice': {'enabled': True}}
            health.record(settings, state, {'temporary-access': 'critical'}, 100000)
            health.record(settings, state, {'temporary-access': 'critical'}, 100001)
            self.assertEqual(notify.call_count, 1)
            result = health.record(settings, state, {'temporary-access': 'critical'}, 100000 + 86400)
            self.assertEqual(result['overdue'], ['temporary-access'])
            self.assertEqual(result['active']['temporary-access']['first_seen'], 100000)
            notify.side_effect = RuntimeError('offline')
            with self.assertRaises(RuntimeError):
                health.record(settings, state, {'temporary-access': 'critical'}, 100000 + 2 * 86400)
            self.assertEqual(json.loads((state / 'security-health.json').read_text())['delivery'], 'failed')

    ##################################################################################################################################################
    # test_external_monitor_intentメソッド
    # 未公開を抑え、公開中の障害と時限終了後の応答を検出する。
    ##################################################################################################################################################
    def test_external_monitor_intent(self):
        closed = {'mode': 'closed', 'opened_at': None, 'close_at': None}
        opened = dict(closed, mode='open', opened_at='2027-01-01T00:00:00+00:00')
        now = datetime.datetime(2027, 1, 1, 1, tzinfo=datetime.timezone.utc).timestamp()
        urls = ['https://fixture' + str(i) + '.invalid/' for i in range(4)]
        with patch.object(monitor, 'probe', return_value=True) as probe, patch.object(monitor.time, 'sleep'):
            self.assertEqual(monitor.check(closed, [], now), [])
            probe.assert_not_called()
            self.assertEqual(monitor.check(opened, urls, now), [])
            probe.return_value = False
            self.assertEqual(monitor.check(opened, urls, now), [1, 2, 3, 4])
            timed = dict(opened, mode='test', close_at='2027-01-01T00:15:00+00:00')
            self.assertEqual(monitor.check(timed, urls, now), [])
            probe.return_value = True
            self.assertEqual(monitor.check(timed, urls, now), [1, 2, 3, 4])


if __name__ == '__main__':
    unittest.main()
