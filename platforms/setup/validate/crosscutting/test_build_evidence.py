######################################################################################################################################################
# ファイル   : test_build_evidence.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Exercise the actual evidence validator with synthetic cluster snapshots."""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[4]
SCRIPT = (ROOT / 'platforms/setup/tools/capture-build-evidence.sh').read_text(encoding='utf-8')
VALIDATOR = SCRIPT.split("<<'PY'\n", 1)[1].split('\nPY\n', 1)[0]


######################################################################################################################################################
# BuildEvidenceTestsクラス
# 構築証跡のPod・PVC判定が異常を見逃さないことを確認する。
######################################################################################################################################################
class BuildEvidenceTests(unittest.TestCase):
    ##################################################################################################################################################
    # validateメソッド
    # 一時ファイルのクラスタ状態を検査器へ渡し、終了コードと出力を返す。
    ##################################################################################################################################################
    def validate(self, claims, pod=None):
        with tempfile.TemporaryDirectory() as directory:
            snapshots = {
                'nodes': {'items': [{'status': {'conditions': [{'type': 'Ready', 'status': 'True'}]}}]},
                'pods': {'items': [pod if pod is not None else {'status': {'phase': 'Running', 'conditions': [{'type': 'Ready', 'status': 'True'}], 'containerStatuses': [{'ready': True}]}}]},
                'applications': [{'status': {'sync': {'status': 'Synced'}, 'health': {'status': 'Healthy'}}}],
                'pvcs': {'items': claims},
            }
            for name, data in snapshots.items():
                pathlib.Path(directory, name + '.json').write_text(json.dumps(data), encoding='utf-8')
            return subprocess.run(
                [sys.executable, '-X', 'utf8', '-c', VALIDATOR, directory],
                capture_output=True, text=True, encoding='utf-8', timeout=10
            )

    ##################################################################################################################################################
    # test_bound_claims_passメソッド
    # BoundのPVCと正常なクラスタ状態を合格にすることを確かめる。
    ##################################################################################################################################################
    def test_bound_claims_pass(self):
        self.assertEqual(0, self.validate([{'status': {'phase': 'Bound'}}]).returncode)

    ##################################################################################################################################################
    # test_pod_ready_condition_is_requiredメソッド
    # コンテナがReadyでもPodのReady条件が不足すれば拒否することを確かめる。
    ##################################################################################################################################################
    def test_pod_ready_condition_is_required(self):
        for condition in ('False', 'Unknown', None):
            pod = {
                'status': {
                    'phase': 'Running', 'containerStatuses': [{'ready': True}],
                    'conditions': [] if condition is None else [{'type': 'Ready', 'status': condition}]
                }
            }
            with self.subTest(condition=condition):
                self.assertNotEqual(0, self.validate([{'status': {'phase': 'Bound'}}], pod).returncode)

    ##################################################################################################################################################
    # test_deleting_pod_fails_even_if_ready_or_completedメソッド
    # 削除中のPodは稼働中・完了済みのどちらでも不合格にすることを確かめる。
    ##################################################################################################################################################
    def test_deleting_pod_fails_even_if_ready_or_completed(self):
        for phase in ('Running', 'Succeeded'):
            pod = {
                'metadata': {'deletionTimestamp': '2026-09-12T00:00:00Z'},
                'status': {'phase': phase, 'conditions': [{'type': 'Ready', 'status': 'True'}], 'containerStatuses': [{'ready': True}]}
            }
            self.assertNotEqual(0, self.validate([{'status': {'phase': 'Bound'}}], pod).returncode)

    ##################################################################################################################################################
    # test_completed_pod_passes_without_ready_conditionメソッド
    # 完了済みPodにReady条件を要求しないことを確かめる。
    ##################################################################################################################################################
    def test_completed_pod_passes_without_ready_condition(self):
        self.assertEqual(0, self.validate([{'status': {'phase': 'Bound'}}], {'status': {'phase': 'Succeeded'}}).returncode)

    ##################################################################################################################################################
    # test_unusable_claim_among_bound_claims_failsメソッド
    # 正常PVCに混じった未割当・消失・状態欠落を検出し、対象名を示すことを確かめる。
    ##################################################################################################################################################
    def test_unusable_claim_among_bound_claims_fails(self):
        for phase in ('Pending', 'Lost', None):
            with self.subTest(phase=phase):
                result = self.validate(
                    [
                        {'status': {'phase': 'Bound'}},
                        {'metadata': {'namespace': 'minecraft', 'name': 'test-pvc'}, 'status': {'phase': phase}},
                    ]
                )
                self.assertNotEqual(0, result.returncode)
                self.assertIn('minecraft/test-pvc', result.stderr)

    ##################################################################################################################################################
    # test_deleting_bound_claim_failsメソッド
    # Boundでも削除中のPVCを不合格にすることを確かめる。
    ##################################################################################################################################################
    def test_deleting_bound_claim_fails(self):
        self.assertNotEqual(
            0, self.validate(
                [
                    {
                        'metadata': {'deletionTimestamp': '2026-09-05T00:00:00Z'},
                        'status': {'phase': 'Bound'},
                    }
                ]
            ).returncode
        )

    ##################################################################################################################################################
    # test_empty_claim_list_failsメソッド
    # PVCが一件も採取されていない証跡を合格にしないことを確かめる。
    ##################################################################################################################################################
    def test_empty_claim_list_fails(self):
        self.assertNotEqual(0, self.validate([]).returncode)


if __name__ == '__main__':
    unittest.main()
