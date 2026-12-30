######################################################################################################################################################
# ファイル   : test_public_security.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import copy
import ipaddress
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from network import public_network
from network import public_security

ROOT = Path(__file__).resolve().parents[4]


######################################################################################################################################################
# placement_resources 関数
# 配備済みの設定から、配置と転送先を照合する模擬API応答を作る。
######################################################################################################################################################
def placement_resources(documents):
    nodes = [
        {'metadata': {'name': name, 'labels': {'kubernetes.io/hostname': name}}}
        for name in ('ubuntu-101', 'ubuntu-201', 'ubuntu-301')
    ]
    nodes[0]['metadata']['labels']['node-role.kubernetes.io/control-plane'] = ''
    nodes[0]['spec'] = {'taints': [{'key': 'node-role.kubernetes.io/control-plane', 'effect': 'NoSchedule'}]}
    names = ('minecraft-server1', 'minecraft-server2', 'minecraft-proxy')
    pods = [
        {
            'metadata': {'uid': name, 'namespace': 'minecraft', 'labels': {'app': name}},
            'spec': {'nodeName': node}, 'status': {'conditions': [{'type': 'Ready', 'status': 'True'}]},
        }
        for name, node in zip(names, ('ubuntu-301', 'ubuntu-201', 'ubuntu-301'))
    ]
    service = {
        'metadata': {'labels': {'kubernetes.io/service-name': 'minecraft-proxy'}},
        'endpoints': [{'conditions': {'ready': True}, 'nodeName': 'ubuntu-301', 'targetRef': {'uid': 'minecraft-proxy'}}],
    }
    return {
        ('nodes', None, None): {'items': nodes},
        ('deployments', 'minecraft', None): {'items': [documents['deployment', 'minecraft', name] for name in names]},
        ('pods', 'minecraft', None): {'items': pods},
        ('endpointslices', 'minecraft', None): {'items': [service]},
    }


######################################################################################################################################################
# selected 関数
# 試験対象policyのmatchLabelsを解釈する。
######################################################################################################################################################
def selected(selector, labels):
    if set(selector) - {'matchLabels'}:
        raise AssertionError('試験器が対応しないselector')
    return all(labels.get(key) == value for key, value in selector.get('matchLabels', {}).items())


######################################################################################################################################################
# allows 関数
# 複数policyの許可が合算されるKubernetesの判定を、生成処理とは別に評価する。
######################################################################################################################################################
def allows(documents, direction, namespace, app, other_namespace, other_app, address, port, protocol='TCP'):
    applicable = [
        item['spec'] for item in documents if item['metadata']['namespace'] == namespace
        and direction.capitalize() in item['spec']['policyTypes']
        and selected(item['spec']['podSelector'], app if isinstance(app, dict) else {'app': app})
    ]
    if not applicable:
        return True
    for policy in applicable:
        for rule in policy.get(direction, []):
            if rule.get('ports') and not any(p['port'] == port and p.get('protocol', 'TCP') == protocol for p in rule['ports']):
                continue
            peers = rule.get('from' if direction == 'ingress' else 'to')
            if peers is None:
                return True
            for peer in peers:
                if 'ipBlock' in peer:
                    ip = ipaddress.ip_address(address)
                    if ip in ipaddress.ip_network(peer['ipBlock']['cidr']) and not any(ip in ipaddress.ip_network(net) for net in peer['ipBlock'].get('except', [])):
                        return True
                elif (
                    selected(peer.get('namespaceSelector', {'matchLabels': {'kubernetes.io/metadata.name': namespace}}), {'kubernetes.io/metadata.name': other_namespace})
                    and selected(peer.get('podSelector', {}), other_app if isinstance(other_app, dict) else {'app': other_app})
                ):
                    return True
    return False


######################################################################################################################################################
# PublicSecurityTestsクラス
# 必要な通信と侵害後に拒否する通信を、同じpolicy群で照合する。
######################################################################################################################################################
class PublicSecurityTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_homepage_configuration_is_readonlyメソッド
    # 設定と画像を読み取り専用で渡し、利用者データのPVCを持たないことを確かめる。
    ##################################################################################################################################################
    def test_homepage_configuration_is_readonly(self):
        deployment = next(yaml.safe_load_all(((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/homepage/homepage-deployment.yml')).read_text(encoding='utf-8')))
        spec = deployment['spec']['template']['spec']
        self.assertFalse(any('persistentVolumeClaim' in item for item in spec['volumes']))
        for container in spec['containers']:
            self.assertTrue(container['securityContext']['readOnlyRootFilesystem'])
            for mount in container.get('volumeMounts', []):
                if mount['name'] in ('configuration', 'assets', 'information-code'):
                    self.assertTrue(mount['readOnly'])

    ##################################################################################################################################################
    # setUpメソッド
    # 秘密のない雛形と例示用のcontroller IPだけで生成する。
    ##################################################################################################################################################
    def setUp(self):
        self.settings = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/settings/settings_secret_template.yml')).read_text(encoding='utf-8'))
        self.settings['nodes']['control_plane'][0]['ip'] = '192.168.11.101'
        for index, node in enumerate(self.settings['nodes']['proxmox'], 1):
            node['ip'] = '192.0.2.' + str(index)
        self.settings['safety']['protected_hosts'] = [{'name': 'TrueNAS-401', 'ip': '192.0.2.40', 'probe_port': 445}]
        self.policies = public_network.policies(self.settings)

    ##################################################################################################################################################
    # test_public_app_egress_is_limitedメソッド
    # HTTPSとDBだけを通し、LAN・API・Tailscale・metadata・他アプリへの接続を拒否する。
    ##################################################################################################################################################
    def test_public_app_egress_is_limited(self):
        for namespace, app in [('homepage', 'homepage-information'), ('navidrome', 'navidrome'), ('minecraft', 'minecraft-server1'), ('minecraft', 'minecraft-proxy')]:
            with self.subTest(app=app):
                self.assertTrue(allows(self.policies, 'egress', namespace, app, '', '', '8.8.8.8', 443))
                self.assertFalse(allows(self.policies, 'egress', namespace, app, '', '', '8.8.8.8', 22))
                for ip in ('192.168.11.1', '100.100.100.100', '169.254.169.254', '10.96.0.1', '10.244.1.5', 'fd7a:115c:a1e0::1', 'fe80::1', '::ffff:192.168.11.1'):
                    self.assertFalse(allows(self.policies, 'egress', namespace, app, '', '', ip, 443))
        self.assertFalse(allows(self.policies, 'egress', 'homepage', 'homepage', 'mariadb-phpmyadmin', 'mariadb', '10.244.2.5', 3306))
        self.assertFalse(allows(self.policies, 'egress', 'homepage', 'homepage', '', '', '8.8.8.8', 443))
        for app in ('homepage', 'homepage-information'):
            self.assertFalse(allows(self.policies, 'egress', 'homepage', app, '', '', '192.168.11.1', 80))
        self.assertTrue(allows(self.policies, 'egress', 'homepage', 'homepage', 'homepage', 'homepage-information', '10.244.2.5', 9000))
        self.assertFalse(allows(self.policies, 'egress', 'navidrome', 'navidrome', 'mariadb-phpmyadmin', 'mariadb', '10.244.2.5', 3306))

    ##################################################################################################################################################
    # test_ingress_keeps_cloudflare_separateメソッド
    # LANは管理用portだけを使い、Cloudflare専用portを偽装できない。
    ##################################################################################################################################################
    def test_ingress_keeps_cloudflare_separate(self):
        for namespace in ('homepage', 'navidrome'):
            self.assertTrue(allows(self.policies, 'ingress', namespace, namespace, 'cloudflare', 'cloudflare', '10.244.1.4', 8082))
            self.assertFalse(allows(self.policies, 'ingress', namespace, namespace, '', '', '192.168.11.9', 8082))
            self.assertTrue(allows(self.policies, 'ingress', namespace, namespace, '', '', '192.168.11.9', 8081))
            self.assertFalse(allows(self.policies, 'ingress', namespace, namespace, 'default', 'attacker', '10.244.1.4', 8082))
        self.assertFalse(allows(self.policies, 'ingress', 'mariadb-phpmyadmin', 'mariadb', '', '', '192.168.11.9', 3306))
        self.assertFalse(allows(self.policies, 'ingress', 'mariadb-phpmyadmin', 'mariadb', 'homepage', 'homepage', '10.244.1.4', 3306))

    ##################################################################################################################################################
    # test_games_accept_proxy_but_never_external_rconメソッド
    # ゲームの入口をproxyに限定し、RCONを保守Pod以外から拒否する。
    ##################################################################################################################################################
    def test_games_accept_proxy_but_never_external_rcon(self):
        self.assertTrue(allows(self.policies, 'ingress', 'minecraft', 'minecraft-proxy', '', '', '8.8.8.8', 25565))
        for name in ('minecraft-server1', 'minecraft-server2'):
            self.assertTrue(allows(self.policies, 'ingress', 'minecraft', name, 'minecraft', 'minecraft-proxy', '10.244.1.3', 25565))
            for port in (25565, 25575, 8103):
                self.assertFalse(allows(self.policies, 'ingress', 'minecraft', name, '', '', '192.168.11.9', port))

    ##################################################################################################################################################
    # test_removed_or_added_policy_is_detectedメソッド
    # 既定拒否の削除と全許可の追加を故意に入れ、期待する境界を失うことを検出する。
    ##################################################################################################################################################
    def test_removed_or_added_policy_is_detected(self):
        expected = public_security.policy_specs(self.policies)
        broken = [item for item in self.policies if item['metadata']['name'] != 'default-deny']
        self.assertNotEqual(expected, public_security.policy_specs(broken))
        broad = copy.deepcopy(self.policies[0])
        broad['metadata']['name'] = 'unexpected-allow'
        broad['spec']['egress'] = [{}]
        broken = self.policies + [broad]
        self.assertTrue(allows(broken, 'egress', 'homepage', 'homepage-information', '', '', '192.168.11.1', 443))
        self.assertNotEqual(expected, public_security.policy_specs(broken))
        broken = copy.deepcopy(self.policies)
        for item in broken:
            for rule in item['spec'].get('egress', []):
                for peer in rule.get('to', []):
                    peer.get('ipBlock', {}).pop('except', None)
        self.assertTrue(allows(broken, 'egress', 'homepage', 'homepage-information', '', '', '192.168.11.1', 443))

    ##################################################################################################################################################
    # test_all_workload_guardsメソッド
    # 全ての配備定義で保護を一つずつ外し、検出を確かめる。
    ##################################################################################################################################################
    def test_all_workload_guards(self):
        from validate import validate_k8s_policy as policy
        found = set()
        for path in policy.ROOT.rglob('*.y*ml'):
            if not policy.is_manifest_path(path, policy.ROOT) or path.name == 'values.yaml':
                continue
            for item in policy.iter_yaml_documents(path):
                if not isinstance(item, dict) or item.get('kind') not in ('Deployment', 'CronJob'):
                    continue
                name = item['metadata']['name']
                found.add(name)
                spec = public_security.template(item)
                with self.subTest(name=name):
                    self.assertEqual([], policy.workload_errors(item))
                    if name in public_security.RELOAD:
                        pod = item['spec']['jobTemplate']['spec']['template']
                        with patch.dict(pod['metadata'], labels={}):
                            self.assertIn('maintenance-network', policy.workload_errors(item))
                    for key in ('automountServiceAccountToken', 'securityContext'):
                        value = spec.pop(key)
                        self.assertTrue(policy.workload_errors(item))
                        spec[key] = value
                    for container in spec['containers'] + spec.get('initContainers', []):
                        context = container['securityContext']
                        for key in ('allowPrivilegeEscalation', 'capabilities'):
                            value = context.pop(key)
                            self.assertTrue(policy.workload_errors(item))
                            context[key] = value
                        with patch.dict(context['capabilities'], add=['SYS_ADMIN']):
                            self.assertIn('container-privilege', policy.workload_errors(item))
                    if name == public_security.ADMIN:
                        container = spec['containers'][0]
                        for key in ('MYSQL_ROOT_PASSWORD', 'DB_USER'):
                            with patch.dict(container, env=container['env'] + [dict(name=key)]):
                                self.assertIn('database-credentials', policy.workload_errors(item))
                        with patch.dict(container, resources={}):
                            self.assertIn('resource-limit', policy.workload_errors(item))
                    if name == public_security.DATABASE:
                        with patch.dict(item['spec'], strategy={}):
                            self.assertIn('volume-update', policy.workload_errors(item))
        self.assertTrue(public_security.PUBLIC | public_security.RELOAD | {public_security.DATABASE, public_security.ADMIN} <= found)

    ##################################################################################################################################################
    # test_pod_restrictions_and_mutationsメソッド
    # 全公開コンテナを検査し、認証の自動配布・権限追加・上限撤去を拒否する。
    ##################################################################################################################################################
    def test_pod_restrictions_and_mutations(self):
        for path in (ROOT / 'platforms/kubernetes/apps').rglob('*.yml'):
            for item in yaml.safe_load_all(path.read_text(encoding='utf-8')):
                if not isinstance(item, dict) or item.get('kind') != 'Deployment' or item['metadata']['name'] not in public_security.PUBLIC:
                    continue
                spec = item['spec']['template']['spec']
                self.assertEqual(public_security.pod_errors(spec), [], item['metadata']['name'])
                for key in ('automountServiceAccountToken', 'securityContext'):
                    broken = copy.deepcopy(spec)
                    broken.pop(key)
                    self.assertTrue(public_security.pod_errors(broken))
                for container in ('securityContext', 'resources'):
                    broken = copy.deepcopy(spec)
                    broken['containers'][0].pop(container)
                    self.assertTrue(public_security.pod_errors(broken))

    ##################################################################################################################################################
    # test_web_config_matches_source_and_has_no_header_bypassメソッド
    # 入口ごとのヘッダー上書きと、信頼する転送元を確かめる。
    ##################################################################################################################################################
    def test_web_config_matches_source_and_has_no_header_bypass(self):
        base = ROOT / 'platforms/kubernetes/apps'
        nginx = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/navidrome/public-entry.yml')).read_text(encoding='utf-8'))['data']['nginx.conf']
        management, cloudflare = nginx.split('listen 8082;')
        self.assertIn('proxy_set_header X-Linux-Client-IP $remote_addr;', management)
        self.assertNotIn('$http_cf_connecting_ip', management)
        self.assertIn('proxy_set_header X-Linux-Client-IP $http_cf_connecting_ip;', cloudflare)
        from maintenance.homepage_settings import nginx as homepage_nginx
        config = homepage_nginx('example.invalid', '192.0.2.1', '10.244.0.0/16')
        self.assertEqual(config.count('real_ip_header CF-Connecting-IP;'), 1)
        self.assertIn('set_real_ip_from 10.244.0.0/16;', config)
        self.assertNotIn('$http_cf_connecting_ip', config)

    ##################################################################################################################################################
    # test_navidrome_auth_limits_and_registrationメソッド
    # 固定版の認証制限と共有停止を、実際に配備するenvで確認する。
    ##################################################################################################################################################
    def test_navidrome_auth_limits_and_registration(self):
        document = next(item for item in yaml.safe_load_all(((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/navidrome/navidrome-deployment.yml')).read_text(encoding='utf-8')) if item['kind'] == 'Deployment')
        values = {item['name']: item.get('value') for item in document['spec']['template']['spec']['containers'][0]['env']}
        expected = {'ND_AUTHREQUESTLIMIT': '5', 'ND_AUTHWINDOWLENGTH': '10m', 'ND_ENABLESHARING': 'false', 'ND_AUTOCREATEUSERS': 'false', 'ND_EXTAUTH_USERHEADER': '', 'ND_CLIENTIPHEADER': 'X-Linux-Client-IP', 'ND_EXTAUTH_TRUSTEDSOURCES': '127.0.0.1/32,::1/128'}
        self.assertEqual({name: values[name] for name in expected}, expected)

    ##################################################################################################################################################
    # test_proxy_configuration_keeps_online_auth_and_throttleメソッド
    # proxyへ適用した設定とserverの入場制限を確認する。
    ##################################################################################################################################################
    def test_proxy_configuration_keeps_online_auth_and_throttle(self):
        from game.minecraft import minecraft_initial as mc
        data = {'minecraft-proxy/config.yml': {'listeners': [{}]}}

        ##############################################################################################################################################
        # update 関数
        # 実際の設定関数だけを呼び、ファイルの入出力を一時辞書へ置き換える。
        ##############################################################################################################################################
        def update(path, configure):
            configure(data.setdefault(path, {}))

        with patch.object(mc, 'verify_worlds'), patch.object(mc, 'update_yaml', side_effect=update), patch.object(mc, 'read_file', return_value=b''), patch.object(mc, 'write_file'):
            mc.forwarding()
        proxy = data['minecraft-proxy/config.yml']
        self.assertIs(proxy['online_mode'], True)
        self.assertIs(proxy['ip_forward'], True)
        self.assertEqual((proxy['connection_throttle'], proxy['connection_throttle_limit']), (4000, 3))
        for name in mc.NAMES[1:]:
            self.assertIs(data[name + '/config/paper-global.yml']['proxies']['bungee-cord']['online-mode'], True)
        manifests = yaml.safe_load_all(((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/minecraft/minecraft-deployment.yml')).read_text(encoding='utf-8'))
        for document in manifests:
            if document['kind'] == 'Deployment':
                values = {item['name']: item.get('value') for item in document['spec']['template']['spec']['containers'][0]['env']}
                self.assertEqual(values['ENABLE_WHITELIST'], 'TRUE')

    ##################################################################################################################################################
    # test_bluemap_does_not_emit_player_informationメソッド
    # ライブ情報と保存周期を止め、公開入口が既存の参加者情報を拒否することを確認する。
    ##################################################################################################################################################
    def test_bluemap_does_not_emit_player_information(self):
        from game.minecraft import minecraft_initial as mc
        from game.minecraft import minecraft_privacy as privacy
        files = {}
        for name in mc.NAMES[1:]:
            prefix = name + '/plugins/BlueMap/'
            for file, body in {'core.conf': 'accept-download: false\n', 'webserver.conf': 'enabled: false\nport: 8100\nsse-enabled: true\n', 'plugin.conf': 'live-player-markers: true\nskin-download: true\n# write-players-interval: 3\n# write-markers-interval: 3\n', 'maps/world.conf': 'storage: file\n', 'storages/sql.conf': '{}'}.items():
                files[prefix + file] = body.encode()
        with patch.object(mc, 'read_file', side_effect=lambda path, **kwargs: files[path]), patch.object(mc, 'write_file', side_effect=lambda path, content, old: files.update({path: content})), patch.object(mc, 'generated_maps', return_value=['world.conf']), patch('game.minecraft.minecraft_configuration.spawn_map'), patch('game.minecraft.minecraft_configuration.extra_plugins'):
            mc.configure_plugins(self.settings, 'bluemap')
            for name in mc.NAMES[1:]:
                plugin = files[name + '/plugins/BlueMap/plugin.conf'].decode()
                for setting in ('live-player-markers: false', 'skin-download: false', 'write-players-interval: 0', 'write-markers-interval: 0'):
                    self.assertIn(setting, plugin)
                webserver = files[name + '/plugins/BlueMap/webserver.conf'].decode()
                self.assertIn('port: 8103', webserver)
                self.assertIn('sse-enabled: false', webserver)
            files[mc.NAMES[1] + '/plugins/BlueMap/plugin.conf'] = b'write-players-interval: 1\nwrite-players-interval: 2\n'
            with self.assertRaises(mc.SetupError):
                privacy.disable_stored_players(mc.NAMES[1])
        nginx = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/minecraft/bluemap-public.yml')).read_text(encoding='utf-8'))['data']['nginx.conf']
        self.assertIn('return 200 \'{"players":[]}\';', nginx)
        self.assertIn('location ~* /(live/|assets/playerheads/) { return 403; }', nginx)

    ##################################################################################################################################################
    # test_live_guard_rejects_mutated_resourcesメソッド
    # 実際の公開ゲートへ変更済みAPI応答を渡し、余分な許可や保護設定の撤去を拒否する。
    ##################################################################################################################################################
    def test_live_guard_rejects_mutated_resources(self):
        documents = {}
        for path in (ROOT / 'platforms/kubernetes/apps').rglob('*.yml'):
            for item in yaml.safe_load_all(path.read_text(encoding='utf-8')):
                if isinstance(item, dict) and 'kind' in item:
                    meta = item.get('metadata', {})
                    documents[(item['kind'].lower(), meta.get('namespace'), meta.get('name'))] = item
        documents.update(placement_resources(documents))

        ##############################################################################################################################################
        # lookup 関数
        # NetworkPolicyの一覧と公開資源の個別取得を、実物のmanifestから返す。
        ##############################################################################################################################################
        def lookup(kind, name=None, namespace=None):
            if kind == 'networkpolicy':
                return {'items': [value for value in self.policies if value['metadata']['namespace'] == namespace]}
            return documents[(kind, namespace, name)]

        with patch.object(public_security, 'resource', side_effect=lookup):
            public_security.verify(self.settings)
            for name in ('minecraft-proxy', 'cloudflare'):
                spec = documents['deployment', 'minecraft' if name == 'minecraft-proxy' else name, name]['spec']['template']['spec']
                with patch.dict(spec, tolerations=[{'operator': 'Exists'}]), self.assertRaises(public_security.SetupError):
                    public_security.verify(self.settings)
            for key, item in documents.items():
                if key[0] == 'cronjob':
                    with patch.dict(item['spec'], suspend=False), self.assertRaises(public_security.SetupError):
                        public_security.verify(self.settings)
                if key[0] == 'cronjob' or key[2] in (public_security.DATABASE, public_security.ADMIN):
                    with patch.dict(public_security.template(item), automountServiceAccountToken=None):
                        with self.assertRaises(public_security.SetupError):
                            public_security.verify(self.settings)
            namespace_key = ('namespace', None, 'homepage')
            saved_namespace = copy.deepcopy(documents[namespace_key])
            documents[namespace_key]['metadata']['labels']['pod-security.kubernetes.io/enforce'] = 'privileged'
            with self.assertRaises(public_security.SetupError):
                public_security.verify(self.settings)
            documents[namespace_key] = saved_namespace
            original = copy.deepcopy(self.policies)
            self.policies[0]['spec']['egress'] = [{}]
            with self.assertRaises(public_security.SetupError):
                public_security.verify(self.settings)
            self.policies = original
            key = ('deployment', 'homepage', 'homepage')
            original = copy.deepcopy(documents[key])
            spec = documents[key]['spec']['template']['spec']
            spec['containers'][0]['volumeMounts'] = []
            with self.assertRaises(public_security.SetupError):
                public_security.verify(self.settings)
            documents[key] = original
            key = ('configmap', 'navidrome', 'public-entry')
            documents[key]['data']['nginx.conf'] = 'broken'
            with self.assertRaises(public_security.SetupError):
                public_security.verify(self.settings)


if __name__ == '__main__':
    unittest.main()
