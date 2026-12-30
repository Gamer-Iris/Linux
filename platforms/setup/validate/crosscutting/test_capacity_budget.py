######################################################################################################################################################
# ファイル   : test_capacity_budget.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import copy
from pathlib import Path
import unittest
import yaml
from validate import validate_capacity as capacity


######################################################################################################################################################
# CapacityBudgetTestsクラス
# 全体容量とnode別配置の両方で余裕を確保できることを確認する。
######################################################################################################################################################
class CapacityBudgetTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_requests_fit_and_missing_request_or_small_workers_is_detectedメソッド
    # 通常構成は収まり、要求値欠落・VM縮小・追加負荷は不合格になることを確かめる。
    ##################################################################################################################################################
    def test_requests_fit_and_missing_request_or_small_workers_is_detected(self):
        settings = yaml.safe_load((capacity.ROOT / 'platforms/settings/settings_secret_template.yml').read_text(encoding='utf-8'))
        rows = capacity.calculate()
        total = capacity.verify(rows, settings)
        self.assertGreater(total['memory_Mi'], 20480)
        self.assertLess(total['memory_Mi'], 49152)
        broken = copy.deepcopy(settings)
        for vm in broken['proxmox']['vms']: vm['memory'] = 8192
        with self.assertRaises(ValueError): capacity.verify(rows, broken)
        extra = {'name': 'fixed-load', 'node': 'ubuntu-201', 'cpu_m': 3500, 'memory_Mi': 1}
        with self.assertRaises(ValueError): capacity.verify(rows + [extra], settings)
        with self.assertRaises(ValueError): capacity.request({'requests': {'memory': '128Mi'}})
        with self.assertRaises(ValueError): capacity.verify(rows + [{'cpu_m': 8000, 'memory_Mi': 1}], settings)

    ##################################################################################################################################################
    # test_each_node_headroom_and_fixed_placementメソッド
    # node別余裕を確認し、配置の偏り・CPU削減・固定負荷で超過を検出する。
    ##################################################################################################################################################
    def test_each_node_headroom_and_fixed_placement(self):
        settings = yaml.safe_load((capacity.ROOT / 'platforms/settings/settings_secret_template.yml').read_text(encoding='utf-8'))
        rows = capacity.calculate()
        nodes = capacity.placement(rows, settings)
        for node in nodes.values():
            self.assertTrue(all(u <= a*.9 for u,a in zip(node['requests'],node['allocatable'])))
        broken = copy.deepcopy(rows)
        for row in broken:
            if row.get('name') == 'minecraft-server2': row['node'] = 'ubuntu-201'
        with self.assertRaises(ValueError): capacity.verify(broken, settings)
        broken = copy.deepcopy(settings)
        for vm in broken['proxmox']['vms']:
            if vm['name'] in ('ubuntu-201', 'ubuntu-301'): vm['cores'] = 4
        with self.assertRaises(ValueError): capacity.verify(rows, broken)
        extra = {'name': 'fixed-load', 'node': 'ubuntu-201', 'cpu_m': 3500, 'memory_Mi': 1}
        with self.assertRaises(ValueError): capacity.verify(rows + [extra], settings)

    ##################################################################################################################################################
    # test_swapped_workers_and_pressureメソッド
    # 同時起動の両順序と小さいPodが先に偏る場合を照合する。
    ##################################################################################################################################################
    def test_swapped_workers_and_pressure(self):
        settings = yaml.safe_load((capacity.ROOT / 'platforms/settings/settings_secret_template.yml').read_text(encoding='utf-8'))
        rows = capacity.calculate()
        for reverse in (False, True):
            nodes = capacity.placement(rows, settings, reverse=reverse)
            for index, name in enumerate(('ubuntu-201', 'ubuntu-301')):
                node = nodes[name]
                self.assertIn('minecraft-server' + str(1 + (index ^ reverse)), node['pods'])
                self.assertGreater(node['concentrated'][1], node['allocatable'][1])
        broken = copy.deepcopy(rows)
        for row in broken:
            if row['name'] == 'minecraft-server1':
                row['priority'] = ''
        with self.assertRaises(ValueError):
            capacity.verify(broken, settings)

    ##################################################################################################################################################
    # test_paper_drain_and_returnメソッド
    # どちらから起動しても同居せず、退避した側だけが復帰を待つ。
    ##################################################################################################################################################
    def test_paper_drain_and_return(self):
        rules = capacity.rules
        path = capacity.ROOT / 'platforms/kubernetes/apps/minecraft/minecraft-deployment.yml'
        peers = {}
        for doc in yaml.safe_load_all(path.read_text(encoding='utf-8')):
            if not doc or doc['kind'] != 'Deployment':
                continue
            name = doc['metadata']['name']
            self.assertEqual('Recreate', doc['spec']['strategy']['type'])
            template = doc['spec']['template']
            self.assertTrue(rules.placement_valid(name, template))
            rule, = template['spec']['affinity']['podAntiAffinity']['requiredDuringSchedulingIgnoredDuringExecution']
            self.assertEqual('kubernetes.io/hostname', rule['topologyKey'])
            peers[name] = rule['labelSelector']['matchLabels']['app']
        for first, second in (rules.PAPERS, rules.PAPERS[::-1]):
            for left, right in (rules.WORKERS, rules.WORKERS[::-1]):
                running = {}
                self.assertNotIn(peers[first], running)
                running[first] = left
                self.assertEqual({right}, set(rules.WORKERS) - {running[peers[second]]})
                running[second] = right
                del running[first]
                self.assertFalse({right} - {running[peers[first]]})
                self.assertEqual({left}, set(rules.WORKERS) - {running[peers[first]]})

    ##################################################################################################################################################
    # test_init_requests_use_maximum_instead_of_summing_sequential_containersメソッド
    # 逐次起動するinitContainerは通常コンテナとの最大値で計上することを確かめる。
    ##################################################################################################################################################
    def test_init_requests_use_maximum_instead_of_summing_sequential_containers(self):
        spec = {
            'containers': [{'resources': {'requests': {'cpu': '50m', 'memory': '64Mi'}}}],
            'initContainers': [{'resources': {'requests': {'cpu': '10m', 'memory': '128Mi'}}}]
        }
        self.assertEqual([50, 128], capacity.pod_requests(spec))


if __name__ == '__main__':
    unittest.main()
