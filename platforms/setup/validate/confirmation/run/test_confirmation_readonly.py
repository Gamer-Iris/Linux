######################################################################################################################################################
# ファイル   : test_confirmation_readonly.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""構成の過不足と比較の取り違えを合成データで検出する。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.run import confirmation_readonly as probe


######################################################################################################################################################
# ReadonlyTestsクラス
# 正常な対象が一つあっても不足や余分を合格にしない。
######################################################################################################################################################
class ReadonlyTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_single_node_constraints_reject_changed_placementメソッド
    # 一台除外のモデルを、配置と制御機の実際の宣言へ結び付ける。
    ##################################################################################################################################################
    def test_single_node_constraints_reject_changed_placement(self):
        import copy
        from core import worker_placement as rules
        from network import public_security
        from unittest.mock import patch
        import yaml
        nodes = [
            {'metadata': {'name': name, 'labels': {rules.HOST: name}}}
            for name in ('ubuntu-101', *rules.WORKERS)
        ]
        nodes[0]['metadata']['labels'][rules.CONTROL] = ''
        nodes[0]['spec'] = {'taints': [{'key': rules.CONTROL, 'effect': 'NoSchedule'}]}
        path = probe.ROOT / 'platforms/kubernetes/apps/minecraft/minecraft-deployment.yml'
        papers = [doc for doc in yaml.safe_load_all(path.read_text(encoding='utf-8')) if doc and doc['kind'] == 'Deployment']
        pods = [
            {
                'metadata': {'namespace': 'minecraft', 'labels': {'app': name}, 'uid': name},
                'status': {'conditions': [{'type': 'Ready', 'status': 'True'}]},
                'spec': {'nodeName': node}
            }
            for name, node in zip((*rules.PAPERS, 'minecraft-proxy'), (*rules.WORKERS, rules.WORKERS[0]))
        ]
        for order in (rules.WORKERS, rules.WORKERS[::-1]):
            for index, worker in enumerate(order):
                pods[index]['spec']['nodeName'] = worker
            self.assertTrue(probe.single_node_constraints(nodes, papers, pods))
            for worker in rules.WORKERS:
                pods[2]['spec']['nodeName'] = worker
                endpoint = {'nodeName': worker, 'conditions': {'ready': True}, 'targetRef': {'uid': 'minecraft-proxy'}}
                entry = {'metadata': {'labels': {'kubernetes.io/service-name': 'minecraft-proxy'}}, 'endpoints': [endpoint]}
                data = {'nodes': nodes, 'pods': pods, 'deployments': papers, 'endpointslices': [entry]}
                with patch.object(public_security, 'resource', side_effect=lambda kind, **kw: {'items': data[kind]}):
                    public_security.verify_placement()
                    for key, wrong in [('nodeName', 'ubuntu-101'), ('targetRef', {'uid': 'other'}), ('conditions', {'ready': False})]:
                        with patch.dict(endpoint, {key: wrong}), self.assertRaises(probe.SetupError):
                            public_security.verify_placement()
        for node in (pods[1]['spec']['nodeName'], 'ubuntu-101', None):
            with patch.dict(pods[0]['spec'], nodeName=node):
                self.assertFalse(probe.single_node_constraints(nodes, papers, pods))
        for field, value in [('affinity', {}), ('nodeSelector', {rules.HOST: 'ubuntu-201'}), ('tolerations', [{'operator': 'Exists'}])]:
            bad = copy.deepcopy(papers)
            bad[0]['spec']['template']['spec'][field] = value
            self.assertFalse(probe.single_node_constraints(nodes, bad, pods))
        bad = copy.deepcopy(nodes)
        bad[1]['metadata']['labels'][rules.CONTROL] = ''
        self.assertFalse(probe.single_node_constraints(bad, papers, pods))
        self.assertFalse(probe.single_node_constraints(nodes[:-1], papers, pods))
        self.assertFalse(probe.single_node_constraints(nodes, papers, pods[1:]))
        nodes[0]['spec']['taints'] = []
        self.assertFalse(probe.single_node_constraints(nodes, papers, pods))

    ##################################################################################################################################################
    # test_vm_missing_extra_moved_and_wrong_capacityメソッド
    # 予定した3台の欠落、別ホスト、余分なVM、容量不足を拒否する。
    ##################################################################################################################################################
    def test_vm_missing_extra_moved_and_wrong_capacity(self):
        import copy
        from confirmation.recovery.confirmation_machine import virtual_machines
        planned = [{'vmid': number, 'node': 'pve-0' + str(index), 'name': 'ubuntu-' + str(number), 'cores': 2, 'memory': 8192, 'disk': '48G'} for index, number in enumerate((101, 201, 301), 1)]
        actual = [dict(value, type='qemu', status='running', maxcpu=2, maxmem=8192 * 1024 ** 2, maxdisk=48 * 1024 ** 3) for value in planned]
        self.assertTrue(virtual_machines(planned, actual))
        self.assertFalse(virtual_machines(planned, actual[:-1]))
        self.assertFalse(virtual_machines(planned, actual + [actual[0]]))
        for field, value in [('node', 'pve-02'), ('maxmem', 1), ('maxcpu', 1), ('maxdisk', 1), ('status', 'stopped')]:
            bad = copy.deepcopy(actual)
            bad[0][field] = value
            self.assertFalse(virtual_machines(planned, bad))

    ##################################################################################################################################################
    # test_operators_expand_declared_count_not_observed_countメソッド
    # 監視とCSIの宣言から子の名前と数を展開する。
    ##################################################################################################################################################
    def test_operators_expand_declared_count_not_observed_count(self):
        values = [
            {'kind': 'Prometheus', 'metadata': {'name': 'test', 'namespace': 'monitoring'}, 'spec': {'replicas': 2, 'shards': 2}},
            {'kind': 'Driver', 'metadata': {'name': 'test.rbd.csi.ceph.com', 'namespace': 'rook-ceph'}, 'spec': {}},
            {'kind': 'OperatorConfig', 'metadata': {'name': 'test', 'namespace': 'rook-ceph'}, 'spec': {'driverSpecDefaults': {'controllerPlugin': {'replicas': 3}}}}
        ]
        actual = probe.expand_controllers({probe.key(value): value for value in values})
        self.assertEqual(actual[('Deployment', 'rook-ceph', 'test.rbd.csi.ceph.com-ctrlplugin')]['spec']['replicas'], 3)
        self.assertIn(('DaemonSet', 'rook-ceph', 'test.rbd.csi.ceph.com-nodeplugin'), actual)
        self.assertIn(('StatefulSet', 'monitoring', 'prometheus-test-shard-1'), actual)

    ##################################################################################################################################################
    # test_tailnet_expiry_and_unwanted_routesメソッド
    # 登録切れと意図しない経路広告を拒否し、無期限の書式を扱う。
    ##################################################################################################################################################
    def test_tailnet_expiry_and_unwanted_routes(self):
        self.assertTrue(probe.tailnet_state({'BackendState': 'Running', 'Self': {'KeyExpiry': '0001-01-01T00:00:00Z'}}, {}))
        for own in ({'Expired': True}, {'KeyExpiry': '2000-01-01T00:00:00Z'}, {'KeyExpiry': 'bad'}):
            self.assertFalse(probe.tailnet_state({'BackendState': 'Running', 'Self': own}, {}))
        self.assertFalse(probe.tailnet_state({'BackendState': 'Running', 'Self': {}}, {'AdvertiseRoutes': ['test']}))

    ##################################################################################################################################################
    # test_missing_extra_and_unreadyメソッド
    # 宣言との差分と起動途中のPodを拒否する。
    ##################################################################################################################################################
    def test_missing_extra_and_unready(self):
        deployment = {'kind': 'Deployment', 'metadata': {'namespace': 'test', 'name': 'app', 'uid': 'test-controller'}, 'spec': {'replicas': 1}, 'status': {'readyReplicas': 1}}
        pvc = {'kind': 'PersistentVolumeClaim', 'metadata': {'namespace': 'test', 'name': 'data'}, 'status': {'phase': 'Bound'}}
        pod = {'metadata': {'namespace': 'test', 'ownerReferences': [{'kind': 'Deployment', 'uid': 'test-controller'}]}, 'status': {'phase': 'Running', 'conditions': [{'type': 'Ready', 'status': 'True'}]}}
        planned = {probe.key(item): item for item in (deployment, pvc)}
        self.assertTrue(all(probe.workload_comparison(planned, [deployment], [pod], [pvc]).values()))
        self.assertFalse(probe.workload_comparison(planned, [], [pod], [pvc])['K01-02'])
        extra = dict(deployment, metadata={'namespace': 'test', 'name': 'extra'})
        self.assertFalse(probe.workload_comparison(planned, [deployment, extra], [pod], [pvc])['K01-02'])
        pod['status']['conditions'] = []
        self.assertFalse(probe.workload_comparison(planned, [deployment], [pod], [pvc])['K01-02'])
        self.assertFalse(probe.workload_comparison(planned, [deployment], [pod], [])['K02-01'])

    ##################################################################################################################################################
    # test_reboot_and_contentメソッド
    # 起動識別子だけの変化や、共有の内容変化を見逃さない。
    ##################################################################################################################################################
    def test_reboot_and_content(self):
        before = {'published': 'a' * 32, 'boots': {'ubuntu-101': 'before'}, 'music': 'same', 'cephfs': 'same', 'routes': {}}
        after = {'published': 'a' * 32, 'boots': {'ubuntu-101': 'after'}, 'music': 'same', 'cephfs': 'changed', 'routes': {str(i): True for i in range(6)}}
        self.assertFalse(probe.compare(before, after, ['ubuntu-101'])['K04-03'])
        from validate.confirmation.run.test_confirmation_records import evidence, sample
        before['cephfs'], after['cephfs'] = sample(), sample('changed')
        hosts = {'ubuntu-101': {**evidence(before['published']), 'delivered': True, 'before_boots': before['boots'], 'healthy_boots': after['boots']}}
        result = probe.compare(before, after, ['ubuntu-101'], hosts)
        self.assertTrue(result['H05-01'])
        for opened in ('a' * 32, 'closed'):
            before['published'] = opened
            hosts['ubuntu-101'].update(evidence(opened))
            for current in ('a' * 32, 'b' * 32, 'closed', None):
                after['published'] = current
                self.assertEqual(probe.compare(before, after, ['ubuntu-101'], hosts)['H05-01'], current == opened)
        self.assertFalse(result['H05-02'])
        self.assertTrue(result['K04-03'])
        self.assertFalse(result['K02-02'])
        self.assertFalse(probe.compare(before, after, [])['H05-01'])


if __name__ == '__main__':
    unittest.main()
