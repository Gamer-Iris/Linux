######################################################################################################################################################
# ファイル   : test_confirmation_test.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

# [環境設定エリア]
######################################################################################################################################################
# 合成したクラスタ状態と自動確認結果を確認試験の判定器へ渡す。
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from confirmation.run import confirmation_suite as suite


######################################################################################################################################################
# ConfirmationTestsクラス
# 稼働確認で欠落と未Readyを検出する。
######################################################################################################################################################
class ConfirmationTests(unittest.TestCase):
    ##################################################################################################################################################
    # probeメソッド
    # Kubernetes応答だけを模擬し、現行の判定処理を通す。
    ##################################################################################################################################################
    def probe(self, pod, node_ready=True):
        nodes = [{'metadata': {'name': name}, 'status': {'conditions': [{'type': 'Ready', 'status': 'True' if node_ready else 'False'}]}} for name in ('ubuntu-101', 'ubuntu-201', 'ubuntu-301')]
        resources = {'nodes': nodes, 'pods': [pod], 'pvc': [], 'deployments': [{}], 'applications.argoproj.io': []}
        with patch('apps.kubectl', side_effect=lambda *args: SimpleNamespace(stdout=json.dumps({'items': resources[args[1]]}))), patch('core.automation_runtime.command', return_value=SimpleNamespace(stdout=b'fixture')), patch('confirmation.run.confirmation_readonly.capacity', return_value=True), patch('confirmation.run.confirmation_readonly.single_node_constraints', return_value=True):
            return suite.kubernetes()

    ##################################################################################################################################################
    # test_missing_or_unready_containers_failメソッド
    # Runningだけでは合格にせず、全containerのReadyを要求する。
    ##################################################################################################################################################
    def test_missing_or_unready_containers_fail(self):
        for statuses in (None, [], [{'ready': False}], [{'ready': True}, {'ready': False}]):
            with self.subTest(statuses=statuses):
                result = self.probe({'status': {'phase': 'Running', 'containerStatuses': statuses}})
                self.assertIs(result['K01-02'], False)
        for status in ({'phase': 'Succeeded'}, {'phase': 'Running', 'containerStatuses': [{'ready': True}]}):
            self.assertNotIn('K01-02', self.probe({'status': status}))

    ##################################################################################################################################################
    # test_unready_node_failsメソッド
    # 他の資源が動作していても未Readyのnodeを拒否する。
    ##################################################################################################################################################
    def test_unready_node_fails(self):
        self.assertIs(self.probe({'status': {'phase': 'Succeeded'}}, False)['K01-01'], False)


if __name__ == '__main__':
    unittest.main()
