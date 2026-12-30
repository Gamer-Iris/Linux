######################################################################################################################################################
# ファイル   : test_homepage_network.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""管理経路と一般Podの通信を、生成した許可の和集合で確認する。"""
from pathlib import Path
from contextlib import redirect_stdout
import io
import ipaddress
import shutil
import tempfile
import unittest
from unittest.mock import patch
import sys
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from network import homepage_network
from network import public_network
from validate.network.test_public_security import allows

ROOT = Path(__file__).resolve().parents[4]


######################################################################################################################################################
# HomepageNetworkTestsクラス
# 既存の4経路を保持し、新しい許可を用途とportに限定する。
######################################################################################################################################################
class HomepageNetworkTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_protected_changeメソッド
    # 保護先を変更し、物理機またはVMの失敗では旧規則を復帰させる。
    ##################################################################################################################################################
    def test_protected_change(self):
        import copy
        import json
        from contextlib import ExitStack
        from unittest.mock import Mock
        from maintenance import configuration_changes as changes
        from security import node_guard_control as guard
        from security.ssh_keys import SetupError
        from validate.crosscutting.test_validate_settings import valid_settings
        interruptions = ('save', 'mixed', 'timed-out', 'partial', 'unknown-vm', 'unknown-ufw', 'reopened', 'later')
        for failure in ('', 'physical', 'vm', 'verify', 'commit', 'rollback', 'published', 'dns', 'live-dns', 'policy', 'progress', *interruptions):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
                before = valid_settings()
                before['safety']['protected_hosts'] = copy.deepcopy(self.settings['safety']['protected_hosts'])
                after = copy.deepcopy(before)
                after['safety']['protected_hosts'][0]['ip'] = '192.0.2.99'
                state = Path(temp)
                (state / 'current-settings.yml').write_text(yaml.safe_dump(before))
                (state / 'apps-ready').touch()
                (state / 'minecraft').mkdir()
                source = state / 'source'
                source.write_text(yaml.safe_dump(after))
                if failure == 'published':
                    (state / 'published').touch()
                stack.enter_context(patch.object(changes.apps, 'SETTINGS', source))
                for name in ('confirm', 'configure_diagnostics', 'run_backup', 'distribute'):
                    stack.enter_context(patch.object(changes, name))
                for name in ('maintenance.health_operations.notify', 'apps.publication_closed', 'network.public_security.verify', 'network.calico_pools.live'):
                    stack.enter_context(patch(name))
                stack.enter_context(patch('apps.validate_app_settings', return_value=[]))
                dns = yaml.safe_load((ROOT / homepage_network.DNS_PATH).read_bytes())
                if failure == 'live-dns':
                    dns['data']['Corefile'] = 'old'
                if failure == 'policy':
                    stack.enter_context(patch('network.public_security.verify', side_effect=SetupError('policy')))
                stack.enter_context(patch('apps.resource', return_value=dns))
                stack.enter_context(patch.object(homepage_network, 'physical', return_value={'target': 'new'}))
                stack.enter_context(patch.object(homepage_network, 'registered', return_value={'target': 'old' if failure == 'dns' else 'new'}))
                for name in ('management_sources', 'web_sources', 'legacy_web_sources'):
                    stack.enter_context(patch.object(guard, name, return_value=''))
                stack.enter_context(patch.object(guard, 'install_script', side_effect=lambda data, *a: 'apply-new' if data == after else 'apply-old'))
                stack.enter_context(patch.object(guard, 'node_command', side_effect=lambda data, name, mode, *a: mode + ('-new' if data == after else '-old')))
                stack.enter_context(patch.object(guard, 'verify_service'))
                check = stack.enter_context(patch.object(guard, 'game_access'))
                if failure in ('verify', 'rollback'):
                    check.side_effect = [None, SetupError('verify')]
                physical = ['pve-04', 'pve-05', 'pve-06']
                remote = stack.enter_context(patch.object(changes, 'Remote')).return_value
                remote.hosts = {name: {'name': name} for name in physical}
                events = []
                phases = dict.fromkeys(physical, 'old')
                versions = dict.fromkeys(guard.NODES, 'old')
                resuming = False
                pending = state / 'settings-pending.json'
                write = changes.private_write

                ######################################################################################################################################
                # save 関数
                # 確定前、確定後、次の段階での中断を区別する。
                ######################################################################################################################################
                def save(path, data):
                    if path == pending and not resuming:
                        plan = json.loads(data)
                        if failure == 'progress' and 'protected-ufw' in plan:
                            raise SetupError('progress')
                        if failure in interruptions and 'protected-rules' in plan['complete']:
                            if failure == 'later':
                                write(path, data)
                            raise OSError('save')
                    write(path, data)

                stack.enter_context(patch.object(changes, 'private_write', side_effect=save))

                ######################################################################################################################################
                # run 関数
                # 新旧の反映と確定の順番を記録し、指定した段階だけ失敗させる。
                ######################################################################################################################################
                def run(name, script, **kwargs):
                    if 'ufw status verbose' in script:
                        current = phases[name]
                        value = 'new' if current in ('confirmed', 'staged') else current
                        kind = 'confirmed' if current == 'foreign' else current
                        return Mock(stdout=(kind + '\n' + value).encode())
                    if script.startswith('closed-') and script != 'closed-' + versions[name]:
                        raise SetupError('rules')
                    if 'runtime.py commit' in script:
                        versions[name] = 'new' if events[-1][0] == 'vm' else 'old'
                        if not resuming and failure in ('mixed', 'timed-out'):
                            raise SystemExit('power loss')
                    for word, phase in (('ufw default deny incoming', 'physical'), ('apply-new', 'vm'), ('apply-old', 'old'), ('mv /var/lib/linux-setup/ufw-before', 'commit'), ('restore-ufw.sh', 'restore')):
                        if word in script:
                            events.append((phase, name))
                            if failure == 'rollback' and phase == 'old' and name == 'ubuntu-301':
                                raise SetupError('old')
                            if phase == failure and name in ('pve-05', 'ubuntu-201'):
                                raise SetupError(phase)
                            if phase == 'physical':
                                phases[name] = 'staged'
                            if phase == 'vm':
                                self.assertEqual(set(json.loads(pending.read_text())['protected-ufw']), set(physical))
                            if phase == 'commit':
                                phases[name] = 'confirmed'
                                if not resuming and failure == 'partial':
                                    raise SystemExit('power loss')
                            break
                    return Mock(stdout=b'')

                remote.run.side_effect = run
                if failure in interruptions:
                    with self.assertRaises(SystemExit if failure in ('partial', 'mixed', 'timed-out') else OSError):
                        changes.apply(after, state)
                    resuming = True
                    self.assertEqual('protected-rules' in json.loads(pending.read_text())['complete'], failure == 'later')
                    check.reset_mock()
                    check.side_effect = lambda data, mode: None if mode == 'closed' and data == after and set(versions.values()) == {'new'} else self.fail('全機の新旧が違う')
                    if failure == 'unknown-vm':
                        versions['ubuntu-201'] = 'other'
                    if failure == 'unknown-ufw':
                        phases['pve-05'] = 'foreign'
                    if failure == 'reopened':
                        (state / 'published').touch()
                    if failure == 'timed-out':
                        phases['pve-05'] = 'old'
                    events.clear()
                    if failure in ('unknown-vm', 'unknown-ufw', 'reopened'):
                        with self.assertRaises(SetupError):
                            changes.apply(after, state)
                        self.assertFalse(events)
                        changes.distribute.assert_not_called()
                        self.assertTrue(pending.exists())
                        continue
                    remaining = [('physical', n) for n in physical if phases[n] == 'old']
                    remaining += [('vm', n) for n in guard.NODES if versions[n] == 'old']
                    remaining += [('commit', n) for n in physical if phases[n] != 'confirmed']
                    changes.apply(after, state)
                    self.assertCountEqual(events, remaining)
                    self.assertFalse(pending.exists())
                    changes.distribute.assert_called_once()
                    changes.run_backup.assert_called_once()
                    check.assert_called_with(after, 'closed')
                    self.assertTrue(all(call.args[2] == 'closed' for call in guard.node_command.call_args_list))
                elif failure:
                    with self.assertRaises(SetupError) as raised:
                        changes.apply(after, state)
                    changes.distribute.assert_not_called()
                    self.assertEqual(yaml.safe_load((state / 'current-settings.yml').read_bytes()), before)
                    if failure in ('published', 'dns', 'live-dns', 'policy'):
                        self.assertFalse(events)
                        changes.run_backup.assert_not_called()
                    else:
                        for start, undo in (('physical', 'restore'), ('vm', 'old')):
                            names = [n for phase, n in events if phase == start]
                            self.assertEqual(names[::-1], [n for phase, n in events if phase == undo])
                        self.assertIn(('restore', 'pve-04'), events)
                        if failure == 'progress':
                            self.assertNotIn('vm', [phase for phase, _ in events])
                        if failure == 'rollback':
                            self.assertIn('ubuntu-301', str(raised.exception))
                        for name in ('pve-04', 'pve-05'):
                            last = [call.args[1] for call in remote.run.call_args_list if call.args[0] == name][-1]
                            self.assertIn('socket.create_connection', last)
                            self.assertNotIn('192.0.2.99', last)
                else:
                    changes.apply(after, state)
                    self.assertEqual(events, [('physical', n) for n in physical] + [('vm', n) for n in guard.NODES] + [('commit', n) for n in physical])
                    check.assert_called_with(after, 'closed')
                    changes.distribute.assert_called_once()

    ##################################################################################################################################################
    # test_registered_routes_have_dns_and_egressメソッド
    # 生成せず登録資材だけを読み、全経路の名前解決と通信許可を検査する。
    ##################################################################################################################################################
    def test_registered_routes_have_dns_and_egress(self):
        import re
        from urllib.parse import urlsplit
        apps = ROOT / 'platforms/kubernetes/apps'
        dns = ((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/coredns/coredns-configmap.yml')).read_text(encoding='utf-8')
        policies = []
        for file in apps.rglob('*.yml'):
            if file.parent.name == 'secrets':
                continue
            for item in yaml.safe_load_all(file.read_text(encoding='utf-8')):
                if isinstance(item, dict) and item.get('kind') == 'NetworkPolicy':
                    policies.append(item)
        config = homepage_network.load(ROOT)
        self.assertEqual(14, len(config['routes']))
        for key, route in config['routes'].items():
            host = urlsplit(route['origin']).hostname
            matches = re.findall(r'(?m)^\s+([0-9.]+)\s+' + re.escape(host) + r'\s*$', dns)
            if host.endswith('.svc.cluster.local'):
                self.assertIn('kubernetes cluster.local', dns)
                matches = ['10.244.0.10']
            self.assertEqual(1, len(matches), key)
            if key in homepage_network.PODS:
                namespace, labels, port = homepage_network.PODS[key]
                app = labels
            else:
                namespace, app, port = '', '', urlsplit(route['origin']).port or 80
            for source, source_app in [('cloudflare', 'cloudflare'), ('homepage', 'homepage-information')]:
                self.assertTrue(allows(policies, 'egress', source, source_app, namespace, app, matches[0], port), key)

    ##################################################################################################################################################
    # setUpメソッド
    # 秘密のない雛形の機器IPを文書用の範囲へ置き換える。
    ##################################################################################################################################################
    def setUp(self):
        self.settings = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/settings/settings_secret_template.yml')).read_text(encoding='utf-8'))
        for index, node in enumerate(self.settings['nodes']['proxmox'], 1):
            node['ip'] = '192.0.2.' + str(index)
        self.settings['safety']['protected_hosts'] = [{'name': 'TrueNAS-401', 'ip': '192.0.2.40', 'probe_port': 445}]

    ##################################################################################################################################################
    # test_only_fixed_physical_hosts_and_portsメソッド
    # helper以外のPodに機器の許可を渡さない。
    ##################################################################################################################################################
    def test_only_fixed_physical_hosts_and_ports(self):
        policies = public_network.policies(self.settings)
        self.assertTrue(allows(policies, 'egress', 'homepage', 'homepage-information', '', '', '192.0.2.1', 8006))
        for app in ('homepage', 'untrusted'):
            self.assertFalse(allows(policies, 'egress', 'homepage', app, '', '', '192.0.2.1', 8006))
        for port in (22, 445, 3306):
            self.assertFalse(allows(policies, 'egress', 'homepage', 'homepage-information', '', '', '192.0.2.1', port))
        self.assertFalse(allows(policies, 'egress', 'homepage', 'homepage-information', '', '', '192.0.2.2', 8006))
        self.assertTrue(allows(policies, 'ingress', 'homepage', 'homepage-information', 'cloudflare', 'cloudflare', '10.244.0.4', 9002))
        self.assertFalse(allows(policies, 'ingress', 'homepage', 'homepage-information', '', '', '192.168.11.9', 9002))

    ##################################################################################################################################################
    # test_mapped_address_renderingメソッド
    # Pythonの版によりIPv4射影アドレスの表示が変わっても配布内容をそろえる。
    ##################################################################################################################################################
    def test_mapped_address_rendering(self):
        original = ipaddress.IPv6Address.__str__
        for spelling in ('::ffff:0.0.0.0', '::ffff:0:0'):
            with self.subTest(spelling=spelling), patch.object(ipaddress.IPv6Address, '__str__', lambda ip: spelling if ip.ipv4_mapped is not None else original(ip)):
                excluded = public_network.internet(self.settings)[1]['ipBlock']['except']
                self.assertIn('::ffff:0:0/96', excluded)
                self.assertEqual('::ffff:0:0', public_network.address_text(ipaddress.ip_address('::ffff:0:0')))

    ##################################################################################################################################################
    # test_registered_generation_matches_bootstrapメソッド
    # 登録されたIPのinventoryで再生成してもGitの配布物が変わらない。
    ##################################################################################################################################################
    def test_registered_generation_matches_bootstrap(self):
        import copy
        settings = copy.deepcopy(self.settings)
        devices = homepage_network.registered(ROOT)
        for node in settings['nodes']['proxmox']:
            if node['name'] + '.server.com' in devices:
                node['ip'] = devices[node['name'] + '.server.com']
        settings['safety']['protected_hosts'][0]['ip'] = devices['truenas-401.server.com']
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('platforms/settings', 'platforms/kubernetes/apps'):
                shutil.copytree(ROOT / name, root / name)
            before = {str(p.relative_to(root)): p.read_bytes() for p in (root / 'platforms/kubernetes/apps').rglob('*.yml')}
            homepage_network.write(root, settings)
            public_network.write(root, settings)
            after = {str(p.relative_to(root)): p.read_bytes() for p in (root / 'platforms/kubernetes/apps').rglob('*.yml')}
            self.assertEqual(before, after)
            with patch.object(homepage_network, 'physical', side_effect=AssertionError('inventory must not be read')):
                homepage_network.write(root, None)
                public_network.write(root, settings, initial=True)
            self.assertEqual(before, {str(p.relative_to(root)): p.read_bytes() for p in (root / 'platforms/kubernetes/apps').rglob('*.yml')})
            settings['safety']['protected_hosts'][0]['ip'] = '192.0.2.99'
            output = io.StringIO()
            with redirect_stdout(output):
                homepage_network.write(root, settings)
            self.assertEqual('管理機器のIP変更: truenas-401.server.com ' + devices['truenas-401.server.com'] + ' -> 192.0.2.99\n', output.getvalue())
            public_network.write(root, settings)
            self.assertEqual('192.0.2.99', homepage_network.registered(root)['truenas-401.server.com'])
            policy = yaml.safe_load((root / 'platforms/kubernetes/apps/cloudflare/public-egress.yml').read_text(encoding='utf-8'))
            self.assert_dns_matches_egress(root, policy)
            output = io.StringIO()
            with redirect_stdout(output):
                homepage_network.write(root, None)
                homepage_network.write(root, settings)
            self.assertEqual('', output.getvalue())

    ##################################################################################################################################################
    # assert_dns_matches_egressメソッド
    # 管理機器への許可がDNSと同じIP・portだけを含むか照合する。
    ##################################################################################################################################################
    def assert_dns_matches_egress(self, root, policy):
        expected = set()
        for host, address in homepage_network.registered(root).items():
            address = ipaddress.ip_address(address)
            expected.add((str(address) + ('/32' if address.version == 4 else '/128'), 80 if host.startswith('truenas-') else 8006))
        actual = {(peer['ipBlock']['cidr'], port['port']) for rule in policy['spec']['egress'] for peer in rule.get('to', []) if 'ipBlock' in peer for port in rule.get('ports', []) if port.get('port') in (80, 8006)}
        self.assertEqual(expected, actual)

    ##################################################################################################################################################
    # test_dns_and_egress_mismatch_is_detectedメソッド
    # IPの取り違えと余分な機器の許可を、実際の配布物の照合で検出する。
    ##################################################################################################################################################
    def test_dns_and_egress_mismatch_is_detected(self):
        import copy
        policy = yaml.safe_load((ROOT / 'platforms/kubernetes/apps/cloudflare/public-egress.yml').read_text(encoding='utf-8'))
        self.assert_dns_matches_egress(ROOT, policy)
        for mode in ('replace', 'extra'):
            with self.subTest(mode=mode):
                changed = copy.deepcopy(policy)
                rule = next(rule for rule in changed['spec']['egress'] if rule.get('ports') == [{'port': 8006, 'protocol': 'TCP'}])
                if mode == 'extra':
                    rule = copy.deepcopy(rule)
                    changed['spec']['egress'].append(rule)
                rule['to'][0]['ipBlock']['cidr'] = '192.0.2.250/32'
                with self.assertRaises(AssertionError):
                    self.assert_dns_matches_egress(ROOT, changed)

    ##################################################################################################################################################
    # test_registered_dns_rejects_invalid_inventoryメソッド
    # 欠落・重複・不正IP・余分な機器・zoneの重複で停止する。
    ##################################################################################################################################################
    def test_registered_dns_rejects_invalid_inventory(self):
        import re
        source = (ROOT / homepage_network.DNS_PATH).read_text(encoding='utf-8')
        line = next(line for line in source.splitlines(keepends=True) if ' pve-01.server.com' in line)
        other = next(line for line in source.splitlines(keepends=True) if ' pve-04.server.com' in line)
        cases = {
            'missing': source.replace(line, ''),
            'duplicate-name': source.replace(line, line + line),
            'duplicate-ip': source.replace(other, other.replace(other.split()[0], line.split()[0])),
            'invalid-ip': source.replace(line, line.replace(line.split()[0], 'invalid')),
            'extra': source.replace(line, line + line.replace('pve-01', 'pve-02')),
            'duplicate-zone': source + source[source.index('    server.com:53'):source.index('    .:53')],
            'missing-zone': source.replace('server.com:53 server1.com:53 server2.com:53', 'other.invalid:53'),
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / homepage_network.DNS_PATH
            path.parent.mkdir(parents=True)
            for label, text in cases.items():
                with self.subTest(case=label):
                    path.write_text(text, encoding='utf-8')
                    with self.assertRaises(ValueError):
                        homepage_network.registered(root)
            path.write_text(source.replace(line, re.sub(r'[0-9.]+(?= pve-01)', '2001:db8::1', line)), encoding='utf-8')
            self.assertEqual('2001:db8::1', homepage_network.registered(root)['pve-01.server.com'])

    ##################################################################################################################################################
    # test_missing_or_duplicate_physical_identity_stopsメソッド
    # 別の機器への許可を推測で生成しない。
    ##################################################################################################################################################
    def test_missing_or_duplicate_physical_identity_stops(self):
        import copy
        for mode in ('missing', 'duplicate-name', 'duplicate-ip', 'invalid-ip'):
            settings = copy.deepcopy(self.settings)
            if mode == 'missing':
                settings['safety']['protected_hosts'] = []
            elif mode == 'duplicate-name':
                settings['nodes']['proxmox'].append(copy.deepcopy(settings['nodes']['proxmox'][0]))
            elif mode == 'duplicate-ip':
                settings['safety']['protected_hosts'][0]['ip'] = settings['nodes']['proxmox'][0]['ip']
            else:
                settings['safety']['protected_hosts'][0]['ip'] = 'invalid'
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                homepage_network.destinations(settings, ROOT)

    ##################################################################################################################################################
    # test_generation_is_idempotent_and_preserves_edge_and_zero_replicasメソッド
    # DNS・14経路・readinessを繰り返し生成しても範囲が増えない。
    ##################################################################################################################################################
    def test_generation_is_idempotent_and_preserves_edge_and_zero_replicas(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('platforms/settings', 'platforms/kubernetes/apps/homepage/site', 'platforms/kubernetes/apps/homepage/settings', 'platforms/kubernetes/apps/cloudflare', 'platforms/kubernetes/apps/coredns'):
                shutil.copytree(ROOT / name, root / name)
            route = root / 'platforms/kubernetes/apps/cloudflare/public-egress.yml'
            old = yaml.safe_load(route.read_text(encoding='utf-8'))['spec']['egress'][:2]
            with redirect_stdout(io.StringIO()):
                homepage_network.write(root, self.settings)
            first = {str(file.relative_to(root)): file.read_bytes() for file in (root / 'platforms/kubernetes/apps').rglob('*.yml')}
            homepage_network.write(root, self.settings)
            second = {str(file.relative_to(root)): file.read_bytes() for file in (root / 'platforms/kubernetes/apps').rglob('*.yml')}
            self.assertEqual(first, second)
            spec = yaml.safe_load(route.read_text(encoding='utf-8'))['spec']
            self.assertEqual(old, spec['egress'][:2])
            self.assertEqual(17, len(spec['egress']))
            policy = yaml.safe_load(route.read_text(encoding='utf-8'))
            self.assertTrue(allows([policy], 'egress', 'cloudflare', 'cloudflare', '', '', '104.16.1.1', 443))
            self.assertFalse(allows([policy], 'egress', 'cloudflare', 'cloudflare', '', '', '192.168.11.9', 443))
            deployment = next(yaml.safe_load_all((route.parent / 'cloudflare-deployment.yml').read_text(encoding='utf-8')))
            self.assertEqual(0, deployment['spec']['replicas'])
            check = deployment['spec']['template']['spec']['initContainers'][0]['command'][-1]
            self.assertIn('pve-01.server.com', check)
            self.assertNotIn('then exit 1', check)
            self.assertTrue(allows([yaml.safe_load(route.read_text(encoding='utf-8'))], 'ingress', 'cloudflare', 'cloudflare', 'homepage', 'homepage-information', '10.244.0.3', 2000))
            self.assertFalse(allows([yaml.safe_load(route.read_text(encoding='utf-8'))], 'ingress', 'cloudflare', 'cloudflare', 'default', 'untrusted', '10.244.0.3', 2000))


if __name__ == '__main__':
    unittest.main()
