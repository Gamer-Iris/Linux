#!/usr/bin/env python3
######################################################################################################################################################
# ファイル   : test_validate_settings.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""validate_settings.py の設定意味検証に対する回帰テスト。"""

import copy
import base64
import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from validate import validate_settings
import inventory
from core.version_lock import read_lock


######################################################################################################################################################
# valid_settings 関数
# ネットワーク検証を含む全必須条件を満たす最小設定を返す。
######################################################################################################################################################
def valid_settings() -> dict:
    data = {
        "username": "ansible",
        "password": "synthetic-controller-only",
        "argocd": {"admin_password": "synthetic-argo-only"},
        "key": "/tmp/id_ed25519",
        "nodes": {
            "control_plane": [{"ip": "192.168.11.10", "username": "ansible"}],
            "workers": [],
            "proxmox": [],
        },
        "safety": {"protected_hosts": []},
        "network": {
            "lan_cidr": "192.168.11.0/24",
            "gateway": "192.168.11.1",
            "dns_servers": ["192.168.11.1"],
            "metallb_pool": "192.168.11.71-192.168.11.99",
            "service_ips": {"argocd": "192.168.11.71"},
            "mariadb_cluster_ip": "10.96.0.20",
        },
        "kubernetes": {
            "pod_network_cidr": "10.244.0.0/16",
            "service_network_cidr": "10.96.0.0/12",
            "version_minor": "1.35",
        },
        "versions": {
            "yq": "v1.2.3",
            "kubeseal": "v1.2.3",
            "helm": "v1.2.3",
            "calico": "v1.2.3",
            "rook_chart": "v1.2.3",
            "sealed_secrets_chart": "1.2.3",
            "smb_csi_chart": "1.2.3",
            "monitoring_chart": "1.2.3",
            "metallb_chart": "1.2.3",
            "argocd_chart": "1.2.3",
            "resolved_at": "2026-08-29T00:00:00Z",
            "compatibility_reviewed": True,
            "compatibility_reviewed_at": "2026-08-29T00:00:00Z",
        },
        "storage": {"cephfs_name": "cephfs", "cephfs_data_pool": "cephfs_data", "rbd_pool": "rbd"},
        "appnotice": {"enabled": False},
        "smb": {"share": "music"},
        "databases": {
            "root_password": "synthetic-database-root",
            "address": "mariadb-phpmyadmin-mariadb-service.mariadb-phpmyadmin.svc.cluster.local",
            **{
                f"database{index}": {"databasename": f"database{index}", "username": f"user{index}", "password": f"synthetic-database-{index}"}
                for index in range(1, 4)
            },
        },
        "github": {"owner": "example-owner", "repo": "example-repo"},
    }
    lock = read_lock()
    data['kubernetes'].update(lock['kubernetes'])
    data['versions'].update(lock['versions'])
    data['app_secrets'] = {'monitoring': {'grafana_admin_password': 'synthetic-grafana-only-long'}, 'minecraft': {f'rcon_password_server{i}': f'synthetic-rcon-only-{i}' for i in (1, 2)}}
    data['applications'] = {
        'homepage': {'settings_password': 'synthetic-homepage-only-long'},
        'navidrome': {'admin_user': 'fixture', 'admin_password': 'synthetic-navidrome-only-long'},
        'minecraft': {'operators': ['Fixture'], 'whitelist': ['Fixture']},
    }
    data['cloudflare'] = {
        'account_id': 'a'*32, 'zone_id': 'b'*32, 'tunnel_id': '12345678-1234-4234-8234-123456789012',
        'api_token': 'synthetic-api-token-only',
        'access_emails': ['fixture@example.invalid'],
        'hostnames': dict(homepage='www.example.invalid', bluemap1='map1.example.invalid', bluemap2='map2.example.invalid', navidrome='music.example.invalid')
    }
    data['network']['service_ips']['homepage'] = '192.168.11.76'
    data['app_secrets']['cloudflare'] = {'token': base64.b64encode(json.dumps({'a': 'a'*32, 't': data['cloudflare']['tunnel_id'], 's': 'synthetic'}).encode()).decode()}
    data['backup'] = {
        'smb_server': '192.168.11.61', 'smb_share': 'Backup', 'smb_username': 'fixture', 'smb_password': 'synthetic-only', 'key_passphrase': 'synthetic-backup-passphrase',
        'minimum_free_gib': 100, 'keep_daily': 7, 'keep_weekly': 4
    }
    return data


######################################################################################################################################################
# ValidateSettingsDnsTestクラス
# 保護host・alias・node認証・DNSの配置条件を確認する。
######################################################################################################################################################
class ValidateSettingsDnsTest(unittest.TestCase):
    ##################################################################################################################################################
    # test_field_namesメソッド
    # 設定エラーに固定の項目名を示し、値や未知の名前を伏せることを確認する。
    ##################################################################################################################################################
    def test_field_names(self):
        marker = 'private-fixture'
        for name, value, label in (
            ('homepage', marker, 'network.service_ips.homepage'),
            ('homepage', '192.168.11.71', 'network.service_ips.homepage'),
            ('homepage', '192.168.12.13', 'network.service_ips.homepage'),
            (marker, '192.168.11.72', '未知の項目'),
        ):
            with self.subTest(label=label):
                data = valid_settings()
                data['network']['service_ips'][name] = value
                result, text = self.run_validation(data)
                self.assertEqual(1, result)
                self.assertIn(label, text)
                self.assertNotIn(marker, text)
                self.assertNotIn(value, text)
        for name, label in [('pve-04', 'pve-04'), (marker, '未知の項目')]:
            data = valid_settings()
            data['nodes']['proxmox'] = [{'name':name, 'username':name, 'ip':'192.168.11.10', 'password':'other'}]
            result, text = self.run_validation(data)
            self.assertEqual(1, result)
            self.assertIn(label, text)
            self.assertNotIn('192.168.11.10', text)
            self.assertNotIn(marker, text)
        for name in ('gateway', 'metallb_pool', 'lan_cidr', 'mariadb_cluster_ip', 'dns_servers'):
            data = valid_settings()
            data['network'][name] = [marker] if name == 'dns_servers' else marker
            result, text = self.run_validation(data)
            self.assertEqual(1, result)
            self.assertIn('network.' + name, text)
            self.assertNotIn(marker, text)

    ##################################################################################################################################################
    # test_reuse_namesメソッド
    # 使い回しの警告に既知の名前だけを示し、値を伏せることを確認する。
    ##################################################################################################################################################
    def test_reuse_names(self):
        from security.password_policy import policy_errors
        data = valid_settings()
        value = data['applications']['homepage']['settings_password']
        data['smb'] = {'password':value}
        data['nodes']['proxmox'] = [{'name':'pve-04', 'root_password':value, 'password':'other'}]
        data['arbitrary-name'] = value
        text = '\n'.join(policy_errors(data))
        for name in ('smb.password', 'pve-04', 'root_password', '未知の項目'):
            self.assertIn(name, text)
        self.assertNotIn('arbitrary-name', text)
        self.assertNotIn(value, text)

    ##################################################################################################################################################
    # test_protected_hosts_are_required_valid_and_separateメソッド
    # 保護対象の欠落・不正IP・操作nodeとの重複を設定検査で拒否する。
    ##################################################################################################################################################
    def test_protected_hosts_are_required_valid_and_separate(self):
        data = valid_settings()
        data['safety'] = {'protected_hosts': [{'name': 'keep', 'ip': '192.168.11.60'}]}
        result, errors = self.run_validation(data)
        self.assertEqual(0, result, errors)
        for safety in (None, {}, {'protected_hosts': [{'ip': 'invalid'}]}, {'protected_hosts': [{'ip': '192.168.11.10'}]}):
            with self.subTest(safety=safety):
                data['safety'] = safety
                result, errors = self.run_validation(data)
                self.assertEqual(1, result)
                self.assertIn('safety.protected_hosts', errors)

    ##################################################################################################################################################
    # inventory_forメソッド
    # 試験設定をyqの代替へ接続し、実inventoryを生成する。
    ##################################################################################################################################################
    def inventory_for(self, data):
        ##############################################################################################################################################
        # lookup 関数
        # 試験設定から指定されたyqパスの値を返す。
        ##############################################################################################################################################
        def lookup(expression, _path):
            value = data
            for key in expression.strip('.').split('.'):
                value = value.get(key, '')
            return value
        with patch.object(inventory, 'yq_eval', side_effect=lookup), patch.object(inventory, 'yq_eval_json', side_effect=lookup):
            return inventory.build_inventory('synthetic')

    ##################################################################################################################################################
    # test_alias_collision_rejected_by_validation_and_inventoryメソッド
    # グループをまたぐinventory名の重複を意味検査と生成器の両方で拒否する。
    ##################################################################################################################################################
    def test_alias_collision_rejected_by_validation_and_inventory(self):
        for group, alias in (('control_plane', 'control-plane-01'), ('workers', 'worker-01'), ('proxmox', 'proxmox-01')):
            data = valid_settings()
            if group != 'control_plane':
                data['nodes'][group] = [{'ip': '192.168.11.20'}]
            target = 'workers' if group == 'control_plane' else 'control_plane'
            if target == 'control_plane':
                data['nodes'][target][0]['name'] = alias
            else:
                data['nodes'][target] = [{'ip': '192.168.11.30', 'name': alias}]
            with self.subTest(group=group):
                self.assertNotEqual(0, self.run_validation(data)[0])
                with self.assertRaisesRegex(ValueError, 'inventory alias'):
                    self.inventory_for(data)

    ##################################################################################################################################################
    # test_valid_inventory_keeps_distinct_hosts_and_node_credentialsメソッド
    # nodeの識別を保ち、明示した場合だけ共通・個別sudo認証をinventoryへ渡す。
    ##################################################################################################################################################
    def test_valid_inventory_keeps_distinct_hosts_and_node_credentials(self):
        data = valid_settings()
        data['password'] = 'common'
        data['nodes']['workers'] = [{'ip': '192.168.11.20', 'username': 'worker', 'password': 'individual'}]
        self.assertEqual(0, self.run_validation(data)[0])
        with patch.dict('os.environ', {'LINUX_SETUP_EXPOSE_BECOME_PASSWORD': '1'}):
            hosts = self.inventory_for(data)['_meta']['hostvars']
        self.assertEqual('192.168.11.10', hosts['control-plane-01']['ansible_host'])
        self.assertEqual('common', hosts['control-plane-01']['ansible_become_password'])
        self.assertEqual('individual', hosts['worker-01']['ansible_become_password'])

    ##################################################################################################################################################
    # run_validationメソッド
    # 設定JSONとCLI指定を検査器へ渡し、終了値とエラー文を返す。
    ##################################################################################################################################################
    def run_validation(self, data: dict, args=()) -> tuple[int, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(sys, "argv", ["validate_settings.py", *args]),
            patch.object(sys, "stdin", io.StringIO(json.dumps(data))),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            result = validate_settings.main()
        return result, stderr.getvalue()

    ##################################################################################################################################################
    # test_pod_rangeメソッド
    # 3台にNode用の範囲を割り当てられない設定を拒否する。
    ##################################################################################################################################################
    def test_pod_range(self):
        data = valid_settings()
        data['kubernetes']['pod_network_cidr'] = '10.244.0.0/23'
        code, message = self.run_validation(data)
        self.assertNotEqual(code, 0)
        self.assertIn('pod_network_cidr', message)

    ##################################################################################################################################################
    # test_dns_in_lan_without_node_or_service_overlap_is_validメソッド
    # LAN内でnode・Serviceと重複しないDNSを受け入れる。
    ##################################################################################################################################################
    def test_dns_in_lan_without_node_or_service_overlap_is_valid(self) -> None:
        result, errors = self.run_validation(valid_settings())
        self.assertEqual(0, result, errors)

    ##################################################################################################################################################
    # test_dns_outside_lan_is_rejectedメソッド
    # LANの範囲外にあるDNSを拒否することを確かめる。
    ##################################################################################################################################################
    def test_dns_outside_lan_is_rejected(self) -> None:
        data = copy.deepcopy(valid_settings())
        data["network"]["dns_servers"] = ["192.168.12.1"]
        result, errors = self.run_validation(data)
        self.assertEqual(1, result)
        self.assertIn("network.lan_cidrの範囲外", errors)

    ##################################################################################################################################################
    # test_dns_overlapping_node_ip_is_rejectedメソッド
    # nodeと同じIPのDNSを拒否することを確かめる。
    ##################################################################################################################################################
    def test_dns_overlapping_node_ip_is_rejected(self) -> None:
        data = copy.deepcopy(valid_settings())
        data["network"]["dns_servers"] = ["192.168.11.10"]
        result, errors = self.run_validation(data)
        self.assertEqual(1, result)
        self.assertIn("node IPまたはService IPと重複", errors)

    ##################################################################################################################################################
    # test_dns_overlapping_service_ip_is_rejectedメソッド
    # Serviceと同じIPのDNSを拒否することを確かめる。
    ##################################################################################################################################################
    def test_dns_overlapping_service_ip_is_rejected(self) -> None:
        data = copy.deepcopy(valid_settings())
        data["network"]["dns_servers"] = ["192.168.11.71"]
        result, errors = self.run_validation(data)
        self.assertEqual(1, result)
        self.assertIn("node IPまたはService IPと重複", errors)


if __name__ == "__main__":
    unittest.main()
