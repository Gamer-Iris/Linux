######################################################################################################################################################
# ファイル   : test_home_dns.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import copy
import importlib.util
import re
import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
import yaml
from validate.maintenance.test_optional_services import TemporaryWorkspace
from validate.network.test_public_security import allows

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'platforms/setup'))
from bootstrap import render_environment as render
from network import homepage_network
DNS = 'platforms/kubernetes/apps/coredns/coredns-configmap.yml'


######################################################################################################################################################
# HomeDNSTestsクラス
# 閉じた初期状態と、照合した14経路の生成を確認する。
######################################################################################################################################################
class HomeDNSTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_authoritative_zones_cannot_forwardメソッド
    # 登録機器の名前は内部で解決し、未登録の名前を外部へ流さない。
    ##################################################################################################################################################
    def test_authoritative_zones_cannot_forward(self):
        core = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/coredns/coredns-configmap.yml')).read_text(encoding='utf-8'))['data']['Corefile']
        zone = core.split('.:53')[0]
        for name in ('server.com:53', 'server1.com:53', 'server2.com:53'):
            self.assertIn(name, zone)
        self.assertIn('hosts /dev/null', zone)
        for forbidden in ('forward', 'fallthrough', '*', 'pve-02.server.com', 'windows-501.server.com'):
            self.assertNotIn(forbidden, zone)

    ##################################################################################################################################################
    # test_bootstrap_render_preserves_dns_and_restricted_tunnelメソッド
    # 無効化と再有効化でも、同じDNS・経路とreplicas 0を生成する。
    ##################################################################################################################################################
    def test_bootstrap_render_preserves_dns_and_restricted_tunnel(self):
        settings = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/settings/settings_secret_template.yml')).read_text(encoding='utf-8'))
        settings['nodes']['control_plane'][0]['ip'] = '192.168.11.101'
        for index, node in enumerate(settings['nodes']['proxmox'], 1):
            node['ip'] = '192.0.2.' + str(index)
        settings['safety']['protected_hosts'] = [{'name':'TrueNAS-401', 'ip':'192.0.2.40', 'probe_port':445}]
        with TemporaryWorkspace() as directory:
            target = Path(directory)
            for name in ('platforms/kubernetes', 'platforms/settings'):
                shutil.copytree(ROOT / name, target / name)
            (target / 'platforms/setup/maintenance').mkdir(parents=True)
            shutil.copy((Path(__file__).resolve().parents[4] / 'platforms/setup/maintenance/optional-baseline.json'), target / 'platforms/setup/maintenance/optional-baseline.json')
            with patch.object(render, 'ROOT', target), patch.object(render, 'load_settings', return_value=settings), patch.object(sys, 'argv', ['render', 'fixture']), patch('builtins.print'):
                render.main()
                first = (target / DNS).read_bytes()
                policy = yaml.safe_load((target / 'platforms/kubernetes/apps/cloudflare/public-egress.yml').read_text(encoding='utf-8'))
                render.main()
                self.assertEqual(first, (target / DNS).read_bytes())
                settings['features'] = {'cloudflare':False, 'discord':True, 'smb':True}
                render.main()
                self.assertIsNone(yaml.safe_load((target / 'platforms/kubernetes/apps/cloudflare/public-egress.yml').read_text(encoding='utf-8')))
                settings['features']['cloudflare'] = True
                render.main()
                self.assertEqual(first, (target / DNS).read_bytes())
                self.assertEqual(policy, yaml.safe_load((target / 'platforms/kubernetes/apps/cloudflare/public-egress.yml').read_text(encoding='utf-8')))
            deployment = next(yaml.safe_load_all((target / 'platforms/kubernetes/apps/cloudflare/cloudflare-deployment.yml').read_text(encoding='utf-8')))
            self.assertEqual(0, deployment['spec']['replicas'])
            applications = list(yaml.safe_load_all((target / 'platforms/kubernetes/argo-cd-apps-deployment3.yml').read_text(encoding='utf-8')))
            homepage = next(doc for doc in applications if doc['metadata']['name'] == 'homepage')
            self.assertIn('ServerSideApply=true', homepage['spec']['syncPolicy'].get('syncOptions', []))
            repo = yaml.safe_load((target / 'platforms/kubernetes/apps/argo-cd/argo-cd-custom.yml').read_text(encoding='utf-8'))['repoServer']
            self.assertEqual('3Gi', repo['resources']['requests']['memory'])
            self.assertEqual('4Gi', repo['resources']['limits']['memory'])
            self.assertIn('--parallelismlimit=1', repo['extraArgs'])
            self.assertIn('192.0.2.1 pve-01.server.com', first.decode())
            self.assertTrue(allows([policy], 'egress', 'cloudflare', 'cloudflare', '', '', '192.0.2.1', 8006))
            for port in (22, 445, 3306, 25565, 25575):
                self.assertFalse(allows([policy], 'egress', 'cloudflare', 'cloudflare', '', '', '192.0.2.1', port))

    ##################################################################################################################################################
    # test_changed_lan_updates_only_public_dns_addressesメソッド
    # 公開先のIPだけを置き換え、DNS構造と権威応答を保つ。
    ##################################################################################################################################################
    def test_changed_lan_updates_only_public_dns_addresses(self):
        settings = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/settings/settings_secret_template.yml')).read_text(encoding='utf-8'))
        keys = ('homepage', 'navidrome', 'minecraft_server1', 'minecraft_server2')
        for index, key in enumerate(keys, 1):
            settings['network']['service_ips'][key] = '192.0.2.' + str(index)
        target = render.desired(settings)
        before = ((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/coredns/coredns-configmap.yml')).read_text(encoding='utf-8')
        after = render.render(before, DNS, target)
        self.assertEqual(after, render.render(after, DNS, target))
        for key in keys:
            self.assertIn(target[key], after)
        original = yaml.safe_load(before)['data']['Corefile']
        changed = yaml.safe_load(after)['data']['Corefile']
        for key in keys:
            original = original.replace(str(yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/settings/settings_secret_template.yml')).read_text(encoding='utf-8'))['network']['service_ips'][key]), 'ADDRESS')
            changed = changed.replace(target[key], 'ADDRESS')
        self.assertEqual(original, changed)

    ##################################################################################################################################################
    # test_initial_egress_limits_physical_hostsメソッド
    # 登録機器とport以外の管理LAN通信を初期資材でも拒否する。
    ##################################################################################################################################################
    def test_initial_egress_limits_physical_hosts(self):
        policy = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/cloudflare/public-egress.yml')).read_text(encoding='utf-8'))
        rules = policy['spec']['egress']
        self.assertEqual(17, len(rules))
        for host, address in homepage_network.registered(ROOT).items():
            port = 80 if host.startswith('truenas') else 8006
            self.assertTrue(allows([policy], 'egress', 'cloudflare', 'cloudflare', '', '', address, port))
            for forbidden in (22, 445, 3306, 25565, 25575):
                self.assertFalse(allows([policy], 'egress', 'cloudflare', 'cloudflare', '', '', address, forbidden))
        self.assertEqual({53}, {row['port'] for row in rules[0]['ports']})
        self.assertEqual({7844}, {row['port'] for row in rules[1]['ports']})
        for address in ('192.168.11.1', '192.168.11.4', '192.0.2.1'):
            for port in (22, 80, 443, 445, 8006, 3306, 25565, 25575):
                self.assertFalse(allows([policy], 'egress', 'cloudflare', 'cloudflare', '', '', address, port))


if __name__ == '__main__':
    unittest.main()
