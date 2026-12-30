######################################################################################################################################################
# ファイル   : test_cluster_guards.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Safety regressions for existing clusters and package installation."""
import json
import re
import unittest
from pathlib import Path

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[4]


######################################################################################################################################################
# tasks 関数
# 指定したタスク資材をYAMLとして読み込む。
######################################################################################################################################################
def tasks(relative):
    return yaml.safe_load((ROOT / relative).read_text(encoding="utf-8"))


######################################################################################################################################################
# ClusterGuardTestsクラス
# 既存クラスタの版保護と導入順序を確認する。
######################################################################################################################################################
class ClusterGuardTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # Ansible条件式で必要なfilterとtestを厳格なJinja環境に用意する。
    ##################################################################################################################################################
    def setUp(self):
        self.env = jinja2.Environment(autoescape=jinja2.select_autoescape(default_for_string=False), undefined=jinja2.StrictUndefined)
        self.env.filters.update(from_json=json.loads, regex_escape=re.escape, bool=bool)
        self.env.tests["match"] = lambda value, pattern: re.match(pattern, value) is not None
        self.env.tests["search"] = lambda value, pattern: re.search(pattern, value) is not None

    ##################################################################################################################################################
    # enabledメソッド
    # 単一または複数のwhen・assert条件が全て成立するかを評価する。
    ##################################################################################################################################################
    def enabled(self, conditions, **values):
        if isinstance(conditions, str):
            conditions = [conditions]
        return all(self.env.compile_expression(c)(**values) for c in conditions)

    ##################################################################################################################################################
    # test_existing_cluster_rejects_api_or_kubelet_minor_changeメソッド
    # API・kubelet・希望版のminorが一致しない既存クラスタを拒否することを確かめる。
    ##################################################################################################################################################
    def test_existing_cluster_rejects_api_or_kubelet_minor_change(self):
        items = tasks("platforms/setup/roles/common/tasks/existing_cluster.yml")
        guard = next(t["ansible.builtin.assert"] for t in items if "ansible.builtin.assert" in t)
        for api, kubelet, requested, accepted in (
            ("v1.35.1", "v1.35.2", "1.35", True),
            ("v1.35.1", "v1.35.2", "1.36", False),
            ("v1.36.1", "v1.35.2", "1.36", False),
            ("v1.35.1", "v1.36.2", "1.35", False),
        ):
            with self.subTest(api=api, kubelet=kubelet, requested=requested):
                self.assertEqual(
                    accepted, self.enabled(
                        guard["that"], kubernetes={"version_minor": requested},
                        _common_cluster_version={"stdout": json.dumps({"serverVersion": {"gitVersion": api}})},
                        _common_kubelet_version={"stdout": "Kubernetes " + kubelet}
                    )
                )

    ##################################################################################################################################################
    # test_package_install_only_on_unjoined_nodes_and_guard_runs_firstメソッド
    # 既存クラスタ検査を先に行い、未参加のKubernetes nodeだけへ導入することを確かめる。
    ##################################################################################################################################################
    def test_package_install_only_on_unjoined_nodes_and_guard_runs_first(self):
        items = tasks("platforms/setup/roles/common/tasks/main.yml")
        includes = {t.get("ansible.builtin.include_tasks"): t for t in items if "ansible.builtin.include_tasks" in t}
        self.assertLess(items.index(includes["existing_cluster.yml"]), items.index(includes["os_base.yml"]))
        for node, joined, expected in (("cp", False, True), ("cp", True, False), ("pve", False, False)):
            self.assertEqual(
                expected, self.enabled(
                    includes["k8s_packages.yml"]["when"], inventory_hostname=node,
                    groups={"k8s": ["cp"]}, _common_kubelet_config={"stat": {"exists": joined}}
                )
            )



if __name__ == "__main__":
    unittest.main()
