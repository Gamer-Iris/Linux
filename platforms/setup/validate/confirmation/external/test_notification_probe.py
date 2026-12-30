######################################################################################################################################################
# ファイル   : test_notification_probe.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.external import notification_probe as probe
from security.ssh_keys import SetupError


######################################################################################################################################################
# metrics 関数
# 架空のAlertmanager計測値を作る。
######################################################################################################################################################
def metrics(attempts=0, failed=0, latency=0, started=1):
    names = {'notifications_total': attempts, 'notifications_failed_total': failed, 'notification_requests_failed_total': failed, 'notification_latency_seconds_count': latency}
    return 'process_start_time_seconds ' + str(started) + '\n' + '\n'.join('alertmanager_' + name + '{integration="discord"} ' + str(value) for name, value in names.items())


######################################################################################################################################################
# NotificationProbeTestsクラス
# 通知の試行だけ、失敗、他の警報を成功と混同しない検査。
######################################################################################################################################################
class NotificationProbeTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_first_attempt_missing_latency_is_zero_only_before_deliveryメソッド
    # まだ送信していない初期状態だけは遅延計測の未生成を許可する。
    ##################################################################################################################################################
    def test_first_attempt_missing_latency_is_zero_only_before_delivery(self):
        before = '\n'.join(line for line in metrics().splitlines() if 'latency' not in line)
        self.assertEqual(0, probe.counters(before)['alertmanager_notification_latency_seconds_count'])
        with self.assertRaises(SetupError):
            probe.counters(before.replace('notifications_total{integration="discord"} 0', 'notifications_total{integration="discord"} 1'))
        with self.assertRaises(SetupError):
            probe.counters('process_start_time_seconds 1\n')

    ##################################################################################################################################################
    # test_foreign_or_suppressed_alert_is_not_successメソッド
    # 別の警報と抑止された試験警報は、不合格にする。
    ##################################################################################################################################################
    def test_foreign_or_suppressed_alert_is_not_success(self):
        alert = {'labels': {'alertname': 'test-own'}, 'receivers': [{'name': 'discord-critical'}], 'status': {'state': 'active'}}
        self.assertTrue(probe.own_alerts([alert], 'test-own'))
        with self.assertRaises(SetupError):
            probe.own_alerts([alert], 'test-another')
        alert['status']['state'] = 'suppressed'
        with self.assertRaises(SetupError):
            probe.own_alerts([alert], 'test-own')

    ##################################################################################################################################################
    # test_success_failure_and_restart_always_resolve_own_alertメソッド
    # 正常送信だけを成功とし、失敗と再起動でも自分の警報を解決する。
    ##################################################################################################################################################
    def test_success_failure_and_restart_always_resolve_own_alert(self):
        for outcome in ('ok', 'failed', 'restart'):
            sent = []
            calls = []

            ##########################################################################################################################################
            # request 関数
            # 外部通信せず、1回の通知と終了処理を記録する。
            ##########################################################################################################################################
            def request(base, path, data=None):
                if data is not None:
                    sent.append(data[0].copy())
                    return None
                if path == '/metrics':
                    calls.append(path)
                    if len(calls) == 1:
                        return metrics()
                    return metrics(attempts=1, failed=int(outcome == 'failed'), latency=1, started=2 if outcome == 'restart' else 1)
                if not sent or len(sent) == 2:
                    return []
                return [{'labels': sent[0]['labels'], 'receivers': [{'name': 'discord-critical'}], 'status': {'state': 'active'}}]
            with self.subTest(outcome=outcome), patch.object(probe, 'request', side_effect=request), patch.object(probe.time, 'sleep'):
                if outcome == 'ok':
                    result = probe.probe({'network': {'service_ips': {'alertmanager': '192.0.2.1'}}})
                    self.assertEqual('ok', result['status'])
                    self.assertEqual('not-observed', result['discord_display'])
                else:
                    with self.assertRaises(SetupError):
                        probe.probe({'network': {'service_ips': {'alertmanager': '192.0.2.1'}}})
            self.assertEqual(2, len(sent))
            self.assertEqual(sent[0]['labels'], sent[1]['labels'])
            self.assertLess(sent[1]['endsAt'], sent[0]['endsAt'])


if __name__ == '__main__':
    unittest.main()
