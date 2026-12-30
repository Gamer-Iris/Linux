######################################################################################################################################################
# ファイル   : test_rollout.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Regressions for first-build inputs and publication boundaries; fully offline."""
import json
import re
import unittest
import io
import subprocess
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import jinja2
import yaml

from validate.crosscutting import test_validate_settings as settings_tests
from validate.validate_publication import inspect
from validate import validate_publication

ROOT = Path(__file__).resolve().parents[4]


######################################################################################################################################################
# RolloutTestsクラス
# 初回構築の版・SSH保護・秘密の公開禁止を確認する。
######################################################################################################################################################
class RolloutTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_rook_chart_prefix_and_prereleaseメソッド
    # Rook安定版の形式を確認し、形式が正しくても未採用版は本構築で拒否する。
    ##################################################################################################################################################
    def test_rook_chart_prefix_and_prerelease(self):
        for version, valid in [('1.18.2', True), ('v1.18.2', True), ('1.18.2-rc.1', False), ('latest', False)]:
            data = settings_tests.valid_settings()
            data['versions']['rook_chart'] = version
            code, *_ = settings_tests.ValidateSettingsDnsTest().run_validation(data, ['--allow-unreviewed'])
            self.assertEqual(valid, code == 0, version)
            production, *_ = settings_tests.ValidateSettingsDnsTest().run_validation(data)
            self.assertEqual(1, production, 'Unreviewed versions must not pass the construction gate')

    ##################################################################################################################################################
    # test_kubeadm_api_and_installed_patchメソッド
    # 導入版に合うkubeadm APIと正確なpatch版、予約資源とeviction条件を生成する。
    ##################################################################################################################################################
    def test_kubeadm_api_and_installed_patch(self):
        env = jinja2.Environment(autoescape=jinja2.select_autoescape(default_for_string=False), undefined=jinja2.StrictUndefined)
        env.filters['regex_replace'] = lambda value, pattern, replacement: re.sub(pattern, replacement, value)
        env.tests['version'] = lambda value, minimum, op: tuple(map(int, value.split('.'))) >= tuple(map(int, minimum.split('.')))
        template = env.from_string(((Path(__file__).resolve().parents[4] / 'platforms/setup/roles/control_plane/templates/kubeadm_config.yaml.j2')).read_text(encoding='utf-8'))
        for version, api in [('v1.36.8', 'v1beta4'), ('v1.30.9', 'v1beta3'), ('v1.31.0', 'v1beta4'), ('v1.35.2', 'v1beta4')]:
            rendered = template.render(
                nodes={'control_plane': [{'ip': '192.0.2.101'}]}, _kubeadm_version={'stdout': version}, kubernetes={
                    'cri_socket': 'unix:///run/containerd/containerd.sock',
                    'pod_network_cidr': '10.244.0.0/16', 'service_network_cidr': '10.96.0.0/12'
                }
            )
            documents = list(yaml.safe_load_all(rendered))
            self.assertEqual(['InitConfiguration', 'ClusterConfiguration', 'KubeletConfiguration'], [d['kind'] for d in documents])
            self.assertTrue(all(d['apiVersion'] == 'kubeadm.k8s.io/' + api for d in documents[:2]))
            self.assertEqual([{'key': 'node-role.kubernetes.io/control-plane', 'effect': 'NoSchedule'}], documents[0]['nodeRegistration']['taints'])
            kubelet = documents[2]
            self.assertEqual('kubelet.config.k8s.io/v1beta1', kubelet['apiVersion'])
            for key in ('systemReserved', 'kubeReserved'):
                self.assertEqual({'cpu': '100m', 'memory': '1Gi'}, kubelet[key])
            self.assertEqual({'memory.available': '100Mi', 'nodefs.available': '10%', 'imagefs.available': '15%', 'nodefs.inodesFree': '5%', 'imagefs.inodesFree': '5%'}, kubelet['evictionHard'])
            self.assertEqual(version, documents[1]['kubernetesVersion'])
            self.assertEqual({'advertiseAddress': '192.0.2.101', 'bindPort': 6443}, documents[0]['localAPIEndpoint'])
            self.assertEqual('k8s-api.internal:6443', documents[1]['controlPlaneEndpoint'])
            self.assertEqual(['k8s-api.internal', '192.0.2.101'], documents[1]['apiServer']['certSANs'])

    ##################################################################################################################################################
    # test_endpoint_hostsメソッド
    # 競合は変更前に拒否し、別名やコメントを残して再起動後も同じ宛先にする。
    ##################################################################################################################################################
    def test_endpoint_hosts(self):
        from bootstrap import api_endpoint as api
        ip = '192.0.2.101'
        plays = yaml.safe_load((ROOT / 'platforms/setup/site.yml').read_text(encoding='utf8'))
        self.assertEqual('k8s', plays[0]['hosts'])
        self.assertTrue({'common', 'workers', 'control-plane', 'secrets'} <= set(plays[0]['tags']))
        steps = [t['ansible.builtin.command'] for t in plays[0]['pre_tasks'] if 'ansible.builtin.command' in t]
        self.assertEqual(['check', 'apply'], [t['argv'][2] for t in steps])
        self.assertTrue(all('/bootstrap/api_endpoint.py' in t['stdin'] for t in steps))
        for role, tasks, command in [('control_plane', 'init', 'kubeadm init'), ('workers', 'main', 'kubeadm join コマンド')]:
            body = (ROOT / 'platforms/setup/roles' / role / 'tasks' / (tasks + '.yml')).read_text(encoding='utf-8')
            self.assertLess(body.index('hostvars[item]._api_hosts.rc'), body.index(command))
            self.assertIn("groups['k8s']", body)
            self.assertIn('/bootstrap/api_endpoint.py', body)
        with tempfile.TemporaryDirectory() as temp, patch.object(api.socket, 'getaddrinfo', return_value=[(0, 0, 0, '', (ip, 6443))]):
            root = Path(temp)
            target = root / 'hosts'
            base = '127.0.0.1 localhost # k8s-api.internal\n'
            target.write_text(base)
            cloud = root / 'cloud/templates/hosts.debian.tmpl'
            cloud.parent.mkdir(parents=True)
            cloud.write_text('192.0.2.3 other K8S-API.INTERNAL. # conflict')
            with self.assertRaises(ValueError):
                api.prepare(ip, root, True)
            self.assertEqual(target.read_text(), base)
            cloud.write_text(base)
            self.assertTrue(api.prepare(ip, root, False))
            self.assertEqual(target.read_text(), base)
            self.assertTrue(api.prepare(ip, root, True))
            self.assertFalse(api.prepare(ip, root, True))
            self.assertEqual(target.read_text(), base + ip + ' k8s-api.internal\n')
            self.assertEqual(target.read_text(), cloud.read_text())
            self.assertEqual(api.hosts(ip + ' other K8S-API.INTERNAL k8s-api.internal # keep\n', ip), ip + ' other k8s-api.internal # keep\n')
            with self.assertRaises(ValueError):
                api.resolve('192.0.2.1')

    ##################################################################################################################################################
    # test_api_clientsメソッド
    # VMのクライアントと通常Podの接続先を分け、名前とIPの両方を照合する。
    ##################################################################################################################################################
    def test_api_clients(self):
        from bootstrap import api_endpoint as api
        from unittest.mock import MagicMock
        ip = '192.0.2.101'
        names = [('DNS', api.NAME), ('IP Address', ip)]
        proxy = '{"clusters":[{"cluster":{"server":"' + api.ENDPOINT + '"}}]}'
        clients = [api.ENDPOINT, api.ENDPOINT, '{"data":{"kubeconfig.conf":' + json.dumps(proxy) + '}}', 'true']
        clients.extend(['{"spec":{"template":{"spec":{}}}}'] * 2)
        context = MagicMock()
        peer = context.wrap_socket.return_value.__enter__.return_value.getpeercert
        with patch.object(api, 'resolve'), patch.object(api.socket, 'create_connection'), patch.object(api.ssl, 'create_default_context', return_value=context):
            peer.return_value = {'subjectAltName': names}
            with patch.object(api, 'query', side_effect=clients) as calls:
                api.verify(ip, True)
                self.assertEqual(6, calls.call_count)
            with patch.object(api, 'query', return_value=api.ENDPOINT) as calls:
                api.verify(ip, False)
                self.assertEqual('kubelet.conf', calls.call_args.args[0])
            for index in range(len(clients)):
                changed = clients.copy()
                changed[index] = changed[index].replace(api.NAME, ip) if index < 3 else changed[index].replace('true', 'false').replace('{}', '{"host":"' + api.NAME + '"}')
                with patch.object(api, 'query', side_effect=changed), self.assertRaises(ValueError):
                    api.verify(ip, True)
            for missing in (names[:1], names[1:]):
                peer.return_value = {'subjectAltName': missing}
                with self.assertRaises(ValueError):
                    api.verify(ip, False)

    ##################################################################################################################################################
    # test_publication_multidocument_sealed_does_not_hide_raw_secretメソッド
    # 複数YAML内のSealedSecretに紛れた平文Secretや認証hashも検出する。
    ##################################################################################################################################################
    def test_publication_multidocument_sealed_does_not_hide_raw_secret(self):
        for path in ('settings_next.yml', 'settings.old', 'settings_next.tmp', 'settings.yaml.bak', 'settings_secret_template.yml.tmp'):
            self.assertEqual(['private-file'], inspect(path, None))
        self.assertIn('password-field', inspect('nested.yml', b'items: [{password: fake}]'))
        self.assertIn('personal-email', inspect('notes.txt', b'test@' + b'mail.tld'))
        self.assertIn('plaintext-kubernetes-secret', inspect('list.yml', b'kind: List\nitems: [{inner: [{kind: Secret, data: {a: fake}}]}]'))
        self.assertEqual([], inspect('ok.yml', b'password: replace-me\nmail: test@example.org'))
        fake_hash = ('$2b$12$' + 'x' * 53).encode()
        self.assertIn('password-hash', inspect('values.yml', fake_hash))
        content = b'kind: SealedSecret\n---\nkind: Secret\ndata:\n  password: c3ludGhldGlj\n'
        self.assertIn('plaintext-kubernetes-secret', inspect('apps/example.yml', content))
        content = b'kind: Secret\nstringData:\n  a: replace-me\n  b: synthetic\n'
        self.assertIn('plaintext-kubernetes-secret', inspect('apps/example.yml', content))
        self.assertIn('private-file', inspect('platforms/settings/settings_secret.yml', b'{}'))
        self.assertEqual([], inspect('apps/example.yml', b'kind: SealedSecret\nspec:\n  encryptedData:\n    a: synthetic\n'))

    ##################################################################################################################################################
    # test_hardening_rejects_physical_host_and_rootメソッド
    # SSH制限を物理hostやroot接続へ誤適用しないことを確かめる。
    ##################################################################################################################################################
    def test_hardening_rejects_physical_host_and_root(self):
        tasks = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/setup/roles/common/tasks/ssh_hardening.yml')).read_text(encoding='utf-8'))
        env = jinja2.Environment(autoescape=jinja2.select_autoescape(default_for_string=False), undefined=jinja2.StrictUndefined)
        expressions = tasks[0]['ansible.builtin.assert']['that']

        ##############################################################################################################################################
        # allowed 関数
        # 接続ユーザー・仮想化の役割・inventory名をSSH制限の条件式へ渡す。
        ##############################################################################################################################################
        def allowed(user, role, name):
            values = dict(
                ansible_user=user, ansible_facts={'virtualization_role': role},
                inventory_hostname=name, groups={'proxmox': ['pve-01']}
            )
            return all(env.compile_expression(e)(**values) for e in expressions)
        self.assertTrue(allowed('ops', 'guest', 'worker-01'))
        self.assertFalse(allowed('root', 'guest', 'worker-01'))
        self.assertFalse(allowed('ops', 'host', 'pve-01'))
        self.assertFalse(allowed('ops', 'guest', 'pve-01'))

    ##################################################################################################################################################
    # test_exact_index_is_checked_even_after_worktree_is_cleanedメソッド
    # 一時Gitで作業ファイルだけ秘密を消しても、index内の秘密を検出する。
    ##################################################################################################################################################
    def test_exact_index_is_checked_even_after_worktree_is_cleaned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            subprocess.run(['git', 'init', '-q', tmp], check=True, capture_output=True)
            file = root / 'secret.yml'
            file.write_text('kind: Secret\nstringData:\n  password: synthetic\n', encoding='utf-8')
            subprocess.run(['git', '-C', tmp, 'add', '--', 'secret.yml'], check=True, capture_output=True)
            file.write_text('kind: Secret\nstringData:\n  password: replace-me\n', encoding='utf-8')
            with patch.object(validate_publication, 'ROOT', root), patch('sys.argv', ['scan', '--staged']), redirect_stdout(io.StringIO()):
                self.assertTrue(validate_publication.main())

    ##################################################################################################################################################
    # test_publication_ignore_rulesメソッド
    # 秘密の設定・鍵・接続資材がGitの除外対象になることを一時Gitで確かめる。
    ##################################################################################################################################################
    def test_publication_ignore_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(['git', 'init', '-q', tmp], check=True, capture_output=True)
            (Path(tmp) / '.gitignore').write_bytes(((Path(__file__).resolve().parents[4] / '.gitignore')).read_bytes())
            paths = [
                'platforms/settings/settings_secret.yml', 'settings_input.yml', 'settings_next.yml', 'settings-secret.yaml.old', 'settings.yml.bak', 'settings.old', 'settings_next.tmp', 'settings.previous', 'settings.backup',
                'platforms/setup/rook-ceph-env.sh', 'platforms/setup/rook-reviewed/import.sh',
                'id_git_rsa', 'root-password.txt', 'kubeconfig', '.github/modernize/local.json'
            ]
            result = subprocess.run(
                ['git', '-C', tmp, 'check-ignore', '--no-index', '-z', '--stdin'],
                input=('\0'.join(paths) + '\0').encode(), capture_output=True, check=True
            )
            self.assertEqual(set(paths), set(result.stdout.decode().rstrip('\0').split('\0')))

    ##################################################################################################################################################
    # test_secret_examplesメソッド
    # ひな形の秘密欄を一つずつ変更し、登録を拒むことを確認する。
    ##################################################################################################################################################
    def test_secret_examples(self):
        import re
        name = 'platforms/settings/settings_secret_template.yml'
        data = (ROOT / name).read_bytes()
        self.assertEqual(inspect(name, data), [])
        fields = re.compile(rb'(?m)^([ ]*(?:[a-z0-9_]*(?:password(?:_server[12])?|token)|key|auth_key|key_passphrase|discord_webhook_url|url):)[^\n]*')
        samples = [m for m in fields.finditer(data) if b'https://' not in m[0]]
        self.assertEqual(len(samples), 32)
        for index, field in enumerate(samples):
            with self.subTest(index=index):
                sample = data[:field.start()] + field[1] + b' synthetic-value' + data[field.end():]
                self.assertTrue(inspect(name, sample))
        for path in ('.env.example', 'local.env.sample', 'config.properties.example'):
            for key in ('PASSWORD', 'export APP_API_TOKEN'):
                self.assertTrue(inspect(path, (key + '=synthetic-value').encode()))


if __name__ == '__main__':
    unittest.main()
