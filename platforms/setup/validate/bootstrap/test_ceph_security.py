######################################################################################################################################################
# ファイル   : test_ceph_security.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import json
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import proxmox
from validate.crosscutting.test_shell_behavior import run


######################################################################################################################################################
# CephSecurityTestsクラス
# 古い候補・導入結果と、古い認証方式を拒否する。
######################################################################################################################################################
class CephSecurityTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_build_order_and_stopメソッド
    # 最初のMON直後と全作成後の確認を要求し、途中失敗で後続へ進めない。
    ##################################################################################################################################################
    def test_build_order_and_stop(self):
        hosts = [{'name': 'pve-0' + str(i), 'disk': 'fixture', 'serial': 'fixture'} for i in (1, 2, 3)]
        builder = SimpleNamespace(cluster=hosts, settings={'storage': dict(rbd_pool='rbd', cephfs_name='fs', cephfs_data_pool='fs_data')}, network={'lan_cidr': '192.0.2.0/24'}, owner='fixture', execute=Mock())
        expected = [proxmox.CEPH_INSTALL] * 3 + [proxmox.CEPH_INIT, proxmox.CEPH_MON, proxmox.CEPH_AUTH] + [proxmox.CEPH_DAEMONS] * 3 + [proxmox.CEPH_OSD] * 3 + [proxmox.CEPH_POOLS, proxmox.CEPH_VERIFY]
        for _ in range(2):
            builder.execute.reset_mock()
            proxmox.Builder.build_ceph(builder)
            self.assertEqual([call.args[2] for call in builder.execute.call_args_list], expected)
            self.assertEqual({call.args[0]['name'] for call in builder.execute.call_args_list}, {'pve-01', 'pve-02', 'pve-03'})
        builder.execute.reset_mock()
        builder.execute.side_effect = [None] * 5 + [proxmox.SetupError('fixture')]
        with self.assertRaises(proxmox.SetupError):
            proxmox.Builder.build_ceph(builder)
        self.assertEqual(builder.execute.call_count, 6)

    ##################################################################################################################################################
    # test_missing_manager_on_resumeメソッド
    # MONだけ残る再実行で、認証確認後に不足するMGRだけを補う。
    ##################################################################################################################################################
    def test_missing_manager_on_resume(self):
        script = '''set -euo pipefail
folder=$(mktemp -d)
trap 'rm -rf "$folder"' EXIT
touch "$folder/mon"
NODE=pve-01
timeout() { shift; "$@"; }
ceph() { test -f "$folder/$3" && echo present; }
jq() { read -r value; test "$value" = present; }
pveceph() { test "$1 $2" = 'mgr create'; test -f "$folder/checked"; echo CREATED; touch "$folder/mgr"; }
'''
        result = run(script + proxmox.CEPH_MON + '\ntouch "$folder/checked"\n' + proxmox.CEPH_DAEMONS * 2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count('CREATED'), 1)

    ##################################################################################################################################################
    # test_all_old_entities_and_final_checkメソッド
    # daemonとbootstrapを漏らさず拒否し、値や任意のdetailを表示しない。
    ##################################################################################################################################################
    def test_all_old_entities_and_final_check(self):
        entities = ['mon.', 'client.admin', 'mgr.pve-01', 'osd.0', 'mds.pve-01', 'client.crash'] + ['client.bootstrap-' + name for name in ('osd', 'mgr', 'mds', 'rgw', 'rbd', 'rbd-mirror')]
        for entity in entities:
            code = 'AUTH_INSECURE_CLIENT_KEY_TYPE' if entity.startswith('client.') else 'AUTH_INSECURE_SERVICE_KEY_TYPE'
            checks = {'checks': {code: {'detail': [{'message': 'entity ' + entity + ' using insecure key type: aes'}, {'message': 'fixture-private-value'}]}}}
            prelude = "set -euo pipefail\nceph() { if [ \"$1 $2\" = 'health detail' ]; then printf '%s' '" + json.dumps(checks) + "'; else echo UNEXPECTED >&2; fi; }\n"
            for body in (proxmox.CEPH_AUTH, proxmox.CEPH_VERIFY):
                result = run(prelude + body)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('key=' + entity + ' type=aes', result.stdout)
                self.assertNotIn('fixture-private-value', result.stdout + result.stderr)
                self.assertNotIn('UNEXPECTED', result.stderr)
        self.assertIn(proxmox.CEPH_KEYS, proxmox.CEPH_POOLS)

    ##################################################################################################################################################
    # test_minimum_applies_before_and_after_installメソッド
    # 候補が古ければ導入せず、導入後が古ければ初期化へ進まない。
    ##################################################################################################################################################
    def test_minimum_applies_before_and_after_install(self):
        for candidate, installed, success in [('19.2.6-pve1', '19.2.6-pve1', True), ('19.2.5-pve2', '19.2.6-pve1', False), ('19.2.6-pve1', '19.2.5-pve2', False), ('20.2.4-pve1', '20.2.4-pve1', False)]:
            script = '''set -euo pipefail
folder=$(mktemp -d)
trap 'rm -rf "$folder"' EXIT
apt-get() { :; }
apt-cache() { echo "Candidate: CANDIDATE"; }
dpkg() { [[ "$1" == --compare-versions && "$3" == ge && "$4" == 19.2.6 ]] && [[ "$2" == 19.2.6* || "$2" == 19.2.7* ]]; }
dpkg-query() { echo 'INSTALLED'; }
ceph() { if [ -e "$folder/installed" ]; then echo 'ceph version INSTALLED squid (stable)'; else return 1; fi; }
ceph-osd() { :; }
pveceph() { echo INSTALL >&2; touch "$folder/installed"; }
match() { grep "$@"; }
'''
            script = script.replace('CANDIDATE', candidate).replace('INSTALLED', installed)
            body = proxmox.CEPH_INSTALL.replace('/etc/apt/sources.list.d/ceph.sources', '"$folder/ceph.sources"')
            result = run(script + '\n(\n' + body + '\n)\n')
            self.assertEqual(result.returncode == 0, success, result.stderr)
            if candidate != '19.2.6-pve1':
                self.assertNotIn('INSTALL', result.stderr)

    ##################################################################################################################################################
    # test_old_auth_keys_stop_before_restricting_ciphersメソッド
    # 古い鍵が残る環境を新規構築扱いにせず、締め出す変更を拒否する。
    ##################################################################################################################################################
    def test_old_auth_keys_stop_before_restricting_ciphers(self):
        for problem in ('none', 'legacy', 'not-applied'):
            checks = {'checks': {'AUTH_INSECURE_SERVICE_KEY_TYPE': {}} if problem == 'legacy' else {}}
            dump = {'auth_preferred_cipher': {'name': 'aes256k'}, 'auth_service_cipher': {'name': 'aes256k'}, 'auth_allowed_ciphers': [{'name': 'aes256k' if problem != 'not-applied' else 'aes'}]}
            script = '''set -euo pipefail
ceph() {
    if [ "$1 $2" = 'health detail' ]; then printf '%s' 'CHECKS';
    elif [ "$1 $2" = 'mon dump' ]; then printf '%s' 'DUMP';
    elif [ "$1 $2" = 'mon set' ]; then echo "SET $3 $4" >&2;
    else return 1; fi
}
'''.replace('CHECKS', json.dumps(checks)).replace('DUMP', json.dumps(dump))
            result = run(script + proxmox.CEPH_AUTH)
            self.assertEqual(result.returncode == 0, problem == 'none', result.stderr)
            if problem == 'legacy':
                self.assertNotIn('SET ', result.stderr)


if __name__ == '__main__':
    unittest.main()
