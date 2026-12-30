######################################################################################################################################################
# ファイル   : test_monitoring_boundaries.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""監視の公開入口で、許可の合算による送信元の拡大を拒否する。"""
from pathlib import Path
import json
import copy
import sys
import unittest
import yaml
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from validate.network.test_public_security import allows

ROOT = Path(__file__).resolve().parents[4]


######################################################################################################################################################
# MonitoringBoundaryTestsクラス
# 監視の接続元制限と、実際に配る経路を照合する。
######################################################################################################################################################
class MonitoringBoundaryTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_ceph_missingメソッド
    # Cephの各判定に必要な系列の欠測と、値が0の場合を区別する。
    ##################################################################################################################################################
    def test_ceph_missing(self):
        path = ROOT / 'platforms/kubernetes/apps/monitoring/rules/ceph-alerts.yml'
        groups = yaml.safe_load(path.read_bytes())['spec']['groups']
        rules = {rule['alert']: rule for group in groups for rule in group['rules']}
        rule = rules['CephMetricsMissing']
        self.assertEqual(rule['labels']['severity'], 'warning')
        metrics = ('ceph_health_status', 'ceph_osd_up', 'ceph_pg_active', 'ceph_pg_total')
        self.assertEqual(rule['expr'].split(' or '), ['absent_over_time(' + name + '[5m])' for name in metrics])
        self.assertEqual(rules['CephOSDDown']['expr'], 'ceph_osd_up == 0')

    ##################################################################################################################################################
    # test_cluster_votesメソッド
    # 票、MON、PG、MDSと保存先の不足を別々に拒否する。
    ##################################################################################################################################################
    def test_cluster_votes(self):
        from confirmation.recovery import confirmation_machine as machine
        from unittest.mock import Mock
        storage = dict(rbd_pool='block', cephfs_name='fs', cephfs_data_pool='fs_data')
        nodes = ['pve-01', 'pve-02', 'pve-03']
        for fault in ('', 'vote', 'mon', 'pg', 'mds', 'pool', 'missing'):
            cluster = [dict(type='node', name=name, online=1) for name in nodes] + [dict(type='cluster', quorate=1)]
            health = dict(health=dict(status='HEALTH_OK'), monmap=dict(num_mons=3), quorum_names=nodes[:2] if fault == 'mon' else nodes)
            pools = [dict(pool=i, pool_name=name, size=3, min_size=1 if fault == 'pool' else 2, pg_num=1) for i, name in enumerate(('block', 'fs_data', 'fs_metadata'))]
            pgs = [dict(pgid=str(i) + '.0', state='stale' if fault == 'pg' else 'active+clean') for i in range(3)]
            fs = dict(mdsmap=dict(info=dict(one=dict(name=nodes[0], state='down' if fault == 'mds' else 'up:active'))))
            votes = 'Expected votes: 3\nTotal votes: ' + ('2' if fault == 'vote' else '3')
            replies = [cluster, health, pools, votes, pgs, fs, [dict(name='fs')]]
            with patch.object(machine, 'Remote') as remote:
                remote.return_value.run.side_effect = [OSError()] * 6 + [Mock(stdout=(v if isinstance(v, str) else json.dumps(v)).encode()) for v in replies[:3 if fault == 'missing' else 7]]
                self.assertIs(machine.physical(dict(storage=storage))['H01-02'], None if fault == 'missing' else not fault)

    ##################################################################################################################################################
    # test_web_namesメソッド
    # 異常と復帰を同じ公開名で知らせ、接続先を出さない。
    ##################################################################################################################################################
    def test_web_names(self):
        import os
        from network import external_monitor as web, weekly_monitor as monitor, publication
        self.assertEqual(list(publication.HTTP_CHECKS), ['homepage', 'bluemap1', 'bluemap2', 'navidrome'])
        urls = ['https://example.invalid/' + str(n) for n in range(4)]
        with patch.dict(os.environ, MONITOR_DELIVERY='', LINUX_PUBLIC_URLS=json.dumps(urls)), patch.object(web, 'STATE') as state, patch.object(web, 'expectations', return_value=True), patch.object(web, 'probe') as probe, patch.object(web.time, 'sleep'), patch.object(monitor, 'last_sent') as last, patch.object(monitor, 'deliver') as send, patch.object(web, 'notify'):
            state.read_text.return_value = '{}'
            for i, name in enumerate(('Homepage', 'BlueMap 1', 'BlueMap 2', 'Navidrome'), 1):
                saved = {}
                last.side_effect = lambda key: saved.get(key, 0)
                for kind in ('warning', 'recovery'):
                    probe.side_effect = lambda url: kind == 'recovery' or url != urls[i - 1]
                    send.reset_mock()
                    self.assertEqual(web.main(), int(kind == 'warning'))
                    send.assert_called_once()
                    now, message, changes = send.call_args.args
                    self.assertEqual(changes, {'web' + str(i): kind})
                    saved[f'web{i}-{kind}'] = now
                    self.assertIn(f'項目 {i}（{name}）', message)
                    self.assertNotIn('example.invalid', message)
                    self.assertNotIn('https:', message)
            os.environ['LINUX_PUBLIC_URLS'] = json.dumps(dict(zip(('homepage', 'bluemap1', 'bluemap2'), urls)))
            for i, name in enumerate(('Homepage', 'BlueMap 1', 'BlueMap 2'), 1):
                saved.clear()
                for kind in ('warning', 'continued', 'recovery'):
                    probe.side_effect = lambda url: kind == 'recovery' or url != urls[i-1]
                    send.reset_mock()
                    self.assertEqual(web.main(), int(kind != 'recovery'))
                    if kind == 'continued':
                        send.assert_not_called()
                        continue
                    now, message, changes = send.call_args.args
                    saved[f'web{i}-{kind}'] = now
                    self.assertEqual(changes, {'web' + str(i): kind})
                    self.assertIn(f'項目 {i}（{name}）', message)
                    self.assertNotIn('example.invalid', message)
            self.assertNotIn(urls[3], [call.args[0] for call in probe.call_args_list[-3:]])

    ##################################################################################################################################################
    # test_all_loadbalancers_keep_the_source_addressメソッド
    # 全Serviceとchart設定を照合し、Localを戻した定義を拒否する。
    ##################################################################################################################################################
    def test_all_loadbalancers_keep_the_source_address(self):
        from validate.validate_k8s_policy import loadbalancer_errors
        documents = []
        for path in (ROOT / 'platforms/kubernetes/apps').rglob('*.yml'):
            if not any(part in path.relative_to(ROOT / 'platforms/kubernetes/apps').parts for part in ('site', 'settings', 'monitor', 'secrets')):
                documents.extend(yaml.safe_load_all(path.read_text(encoding='utf-8')))
        self.assertEqual(0, loadbalancer_errors(documents))
        self.assertEqual(1, loadbalancer_errors({'kind': 'Service', 'spec': {'type': 'LoadBalancer'}}))
        self.assertEqual(1, loadbalancer_errors({'server': {'service': {'type': 'LoadBalancer', 'externalTrafficPolicy': 'Cluster'}}}))

    ##################################################################################################################################################
    # test_live_service_checks_cover_all_nodes_and_fail_closedメソッド
    # 配備済みServiceを全ノードから照合し、欠落・迂回・一台の失敗を拒否する。
    ##################################################################################################################################################
    def test_live_service_checks_cover_all_nodes_and_fail_closed(self):
        from types import SimpleNamespace
        from confirmation.run import confirmation_readonly as checks
        from security.ssh_keys import SetupError
        pairs = [('homepage', 'homepage'), ('navidrome', 'navidrome'), ('monitoring', 'grafana'), ('argocd', 'argocd'), ('monitoring', 'alertmanager'), ('monitoring', 'prometheus'), ('mariadb-phpmyadmin', 'phpmyadmin'), ('minecraft', 'minecraft_server1'), ('minecraft', 'minecraft_server2')]
        addresses = {name: '192.0.2.' + str(index + 1) for index, (_, name) in enumerate(pairs)}
        values = [{'metadata': {'namespace': ns, 'name': name}, 'spec': {'type': 'LoadBalancer', 'externalTrafficPolicy': 'Local', 'loadBalancerIP': addresses[name]}} for ns, name in pairs]
        deployment = {'spec': {'template': {'spec': {'containers': [{'volumeMounts': [{'mountPath': '/music', 'readOnly': True}]}]}}}}
        for failure in (None, 'policy', 'node', 'missing'):
            current = copy.deepcopy(values)
            if failure == 'policy':
                current[0]['spec']['externalTrafficPolicy'] = 'Cluster'
            if failure == 'missing':
                current.pop()

            ##########################################################################################################################################
            # browser 関数
            # 一台だけ応答しない状況を模擬し、全窓口の確認を要求する。
            ##########################################################################################################################################
            def browser(source, payload, **kwargs):
                self.assertEqual(18, len(payload['targets']))
                return {'checks': {'K04-01': True, 'K04-02': not (failure == 'node' and kwargs['node'] == 'ubuntu-201')}}
            with patch.object(checks, 'kubectl', return_value=SimpleNamespace(stdout=json.dumps({'items': current}))), patch('apps.resource', return_value=deployment), patch.object(checks, 'content_digest'), patch('core.browser_runtime.run_browser', side_effect=browser) as worker:
                if failure == 'missing':
                    with self.assertRaises(SetupError):
                        checks.services({'network': {'service_ips': addresses}})
                    worker.assert_not_called()
                else:
                    result = checks.services({'network': {'service_ips': addresses}})
                    self.assertEqual(failure is None, result['K04-02'])
                    self.assertEqual(['ubuntu-101', 'ubuntu-201', 'ubuntu-301'], [call.kwargs['node'] for call in worker.call_args_list])

    ##################################################################################################################################################
    # test_browser_rejects_an_unmanaged_nodeメソッド
    # 確認用Podを管理対象外へ配置しない。
    ##################################################################################################################################################
    def test_browser_rejects_an_unmanaged_node(self):
        from core import browser_runtime
        from security.ssh_keys import SetupError
        with patch.object(browser_runtime, 'kubectl') as command, self.assertRaises(SetupError):
            browser_runtime.run_browser('', {}, node='foreign')
        command.assert_not_called()

    ##################################################################################################################################################
    # test_permission_probe_requires_every_host_and_boolean_successメソッド
    # 別UIDの確認を一部だけ、または文字列の成功値で合格にしない。
    ##################################################################################################################################################
    def test_permission_probe_requires_every_host_and_boolean_success(self):
        from confirmation.configuration import confirmation_security
        from types import SimpleNamespace
        for result in (True, False, 'true'):
            with patch.object(confirmation_security, 'Remote') as remote:
                remote.return_value.hosts = {str(i): {} for i in range(9)}
                remote.return_value.run.side_effect = [SimpleNamespace(stdout=b'{"ok": true}')] * 8 + [SimpleNamespace(stdout=json.dumps({'ok': result}).encode())]
                self.assertEqual(result is True, confirmation_security.isolated_permissions({}))
                self.assertEqual(9, remote.return_value.run.call_count)
                script = remote.return_value.run.call_args.args[1]
                self.assertIn('os.setuid', script)
                self.assertIn('PermissionError', script)
                self.assertIn('TemporaryDirectory', script)
                self.assertIn('destination.symlink_to(target)', script)
                self.assertIn('exchanged.call_count == 1', script)
                import shlex
                script = shlex.split(script)[-1]
                self.assertIn("target.read_text() == 'fixture'", script)
                self.assertIn('target.stat().st_mode', script)
                compile(script, 'permission-probe', 'exec')

    ##################################################################################################################################################
    # test_optional_reset_preserves_the_same_security_definitionsメソッド
    # 再生成用の原本にも監視の配布経路とPod制限を保つ。
    ##################################################################################################################################################
    def test_optional_reset_preserves_the_same_security_definitions(self):
        baseline = json.loads((ROOT / 'platforms/setup/maintenance/optional-baseline.json').read_text(encoding='utf-8'))
        paths = ['platforms/kubernetes/argo-cd-apps-deployment3.yml']
        paths += ['platforms/kubernetes/apps/namespaces/' + name + '-namespace.yml' for name in ('cloudflare', 'navidrome')]
        for relative in paths:
            with self.subTest(file=relative):
                self.assertEqual((ROOT / relative).read_text(encoding='utf-8'), baseline[relative])
        path = 'platforms/kubernetes/apps/monitoring/values.yml'
        self.assertEqual((ROOT / path).read_text(encoding='utf-8'), baseline[path])
        rules = yaml.safe_load(baseline[path])['alertmanager']['config']['inhibit_rules']
        pvc = {
            'source_matchers': ['alertname = "PVCUsageCritical"', 'severity = "critical"', 'namespace != ""', 'persistentvolumeclaim != ""'],
            'target_matchers': ['alertname = "PVCUsageWarning"', 'severity = "warning"'],
            'equal': ['namespace', 'persistentvolumeclaim']
        }
        self.assertIn(pvc, rules)

    ##################################################################################################################################################
    # test_generator_uses_settings_for_management_and_admissionメソッド
    # 管理端末とPodの範囲の変更を生成結果へ反映する。
    ##################################################################################################################################################
    def test_generator_uses_settings_for_management_and_admission(self):
        from network import public_network
        settings = yaml.safe_load((ROOT / 'platforms/settings/settings_secret_template.yml').read_text(encoding='utf-8'))
        settings['kubernetes']['pod_network_cidr'] = '10.200.0.0/16'
        settings['security']['management_cidrs'] = ['198.51.100.20/32']
        with patch('network.homepage_network.destinations', return_value=[]):
            documents = public_network.policies(settings, ROOT)
        selected = {doc['metadata']['name']: doc for doc in documents if doc['metadata']['namespace'] == 'monitoring'}
        self.assertEqual(len(selected), 6)
        self.assertEqual(selected['allow-control-plane-admission']['spec']['ingress'][0]['from'], [{'ipBlock': {'cidr': '10.200.0.0/16'}}])
        self.assertEqual(selected['allow-grafana-external']['spec']['ingress'][0]['from'][0], {'ipBlock': {'cidr': '198.51.100.20/32'}})

    ##################################################################################################################################################
    # test_admission_limits_pod_sources_to_webhook_portメソッド
    # Admissionの許可をPod範囲の10250番に限定する。
    ##################################################################################################################################################
    def test_admission_limits_pod_sources_to_webhook_port(self):
        path = ROOT / 'platforms/kubernetes/apps/monitoring/monitoring-netpol.yml'
        policy = next(doc for doc in yaml.safe_load_all(path.read_text(encoding='utf-8')) if doc['metadata']['name'] == 'allow-control-plane-admission')
        self.assertEqual(policy['spec']['podSelector']['matchLabels'], {'app': 'kube-prometheus-stack-operator', 'release': 'monitoring'})
        self.assertEqual(policy['spec']['ingress'], [{'from': [{'ipBlock': {'cidr': '10.244.0.0/16'}}], 'ports': [{'protocol': 'TCP', 'port': 10250}]}])
        values = yaml.safe_load((ROOT / 'platforms/kubernetes/apps/monitoring/values.yml').read_text(encoding='utf-8'))
        self.assertIs(True, values['prometheusOperator'].get('disablePprof'))

    ##################################################################################################################################################
    # test_monitoring_policy_is_in_the_application_sourcesメソッド
    # 監視policyを配り、Helm用valuesを誤配備しない。
    ##################################################################################################################################################
    def test_monitoring_policy_is_in_the_application_sources(self):
        path = ROOT / 'platforms/kubernetes/argo-cd-apps-deployment3.yml'
        app = next(doc for doc in yaml.safe_load_all(path.read_text(encoding='utf-8')) if doc['metadata']['name'] == 'monitoring')
        source = next(source for source in app['spec']['sources'] if source.get('ref') == 'values')
        self.assertEqual(source.get('path'), './platforms/kubernetes/apps/monitoring')
        self.assertEqual(source.get('directory'), {'include': 'monitoring-netpol.yml'})
        chart = next(source for source in app['spec']['sources'] if source.get('chart'))
        self.assertEqual(chart['helm']['valueFiles'], ['$values/platforms/kubernetes/apps/monitoring/values.yml'])

    ##################################################################################################################################################
    # test_management_sources_and_untrusted_namespacesメソッド
    # 正規の確認を許可し、別namespaceのPodを拒否する。
    ##################################################################################################################################################
    def test_management_sources_and_untrusted_namespaces(self):
        path = ROOT / 'platforms/kubernetes/apps/monitoring/monitoring-netpol.yml'
        policies = list(yaml.safe_load_all(path.read_text(encoding='utf-8')))
        # 評価器へ実際のHelmラベルを渡すため、対象selectorだけapp形式へ置き換える。
        for policy in policies:
            labels = policy['spec']['podSelector'].get('matchLabels', {})
            if 'app.kubernetes.io/name' in labels:
                labels['app'] = labels.pop('app.kubernetes.io/name')
        for app, port in [('grafana', 3000), ('prometheus', 9090), ('alertmanager', 9093)]:
            with self.subTest(app=app):
                self.assertFalse(allows(policies, 'ingress', 'monitoring', app, 'default', 'untrusted', '10.244.99.5', port))
                self.assertFalse(allows(policies, 'ingress', 'monitoring', app, 'foreign', 'cloudflare', '10.244.99.5', port))
                self.assertTrue(allows(policies, 'ingress', 'monitoring', app, 'cloudflare', 'cloudflare', '10.244.99.5', port))
                self.assertTrue(allows(policies, 'ingress', 'monitoring', app, 'homepage', 'homepage-information', '10.244.99.5', port))
                self.assertTrue(allows(policies, 'ingress', 'monitoring', app, 'default', 'linux-confirmation-browser', '10.244.99.5', port))
                self.assertTrue(allows(policies, 'ingress', 'monitoring', app, 'monitoring', 'prometheus', '10.244.99.5', port))
                self.assertTrue(allows(policies, 'ingress', 'monitoring', app, 'external', 'none', '100.64.0.5', port))


if __name__ == '__main__':
    unittest.main()
