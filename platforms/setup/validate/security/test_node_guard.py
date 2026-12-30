######################################################################################################################################################
# ファイル   : test_node_guard.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""VMの通信制限の範囲と、失敗時の復旧予約を検査する。"""
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from security import node_guard as guard


######################################################################################################################################################
# config 関数
# 許可する通信と拒否する管理先を分けた試験設定を返す。
######################################################################################################################################################
def config(name='ubuntu-201'):
    return {
        'name': name, 'controller_user': 'operator',
        'cluster': ['192.0.2.1', '192.0.2.2', '192.0.2.3'],
        'nodes': ['192.0.2.101', '192.0.2.201', '192.0.2.202'],
        'protected': ['192.0.2.1', '192.0.2.4', '192.0.2.40'],
        'smb': ['192.0.2.40'], 'dns': ['192.0.2.254'],
        'gateway': '192.0.2.254', 'game': '192.0.2.77',
        'lan': '192.0.2.0/24', 'pod': '10.244.0.0/16', 'service': '10.96.0.0/12',
        'management': ['198.51.100.5/32'],
        'dedicated': '10.244.128.0/28', 'targets': [('192.0.2.1', 8006), ('192.0.2.40', 80)],
    }


######################################################################################################################################################
# NodeGuardTestsクラス
# 宛先とportの制限を外す変更や、復旧不能な適用を拒否する。
######################################################################################################################################################
class NodeGuardTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 機器の近隣表だけを模擬し、ホストで命令を実行しない。
    ##################################################################################################################################################
    def setUp(self):
        mac = patch.object(guard, 'gateway_mac', return_value='02:00:00:00:00:01')
        mac.start()
        self.addCleanup(mac.stop)

    ##################################################################################################################################################
    # test_stale_filesメソッド
    # 一時ファイルが残っても、適用と巻き戻しを繰り返せることを確認する。
    ##################################################################################################################################################
    def test_stale_files(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / 'guard'
            unit = Path(temp) / 'unit'
            dependency = Path(temp) / 'dependency'
            folder.mkdir()
            (folder / 'owner.json').write_text(json.dumps({'host':'ubuntu-201', 'purpose':'linux-node-guard'}))
            rules = folder / 'rules.nft'
            rules.write_text('OLD')
            files = [rules, unit, dependency, folder / 'pending.json', folder / 'active.nft', folder / 'runtime.py']
            leftovers = [path.with_name(path.name + suffix) for path in files for suffix in ('.new', '.new.old')]
            for path in leftovers:
                path.write_bytes(b'preserve')
            account = SimpleNamespace(getpwnam=lambda name: SimpleNamespace(pw_uid=1000))
            with (
                patch.object(guard, 'FOLDER', folder), patch.object(guard, 'UNIT', unit),
                patch.object(guard, 'DEPENDENCIES', (dependency,)), patch.dict(sys.modules, {'pwd': account}),
                patch.object(guard.socket, 'gethostname', return_value='ubuntu-201'),
                patch.object(guard, 'run', return_value=SimpleNamespace(returncode=0, stdout=b'TABLE')),
                patch.object(guard, 'replace_table') as replace,
            ):
                for _ in range(2):
                    guard.apply(config())
                    self.assertEqual(guard.rules(config(), 1000), rules.read_text())
                    self.assertEqual('OLD', json.loads((folder / 'pending.json').read_text())['before'])
                    guard.rollback()
                    replace.assert_called_with('OLD')
                    self.assertEqual('OLD', rules.read_text())
                    self.assertFalse((folder / 'pending.json').exists())
                    for path in leftovers:
                        self.assertEqual(b'preserve', path.read_bytes())
                self.assertEqual(4, replace.call_count)
                marker = folder / 'production.json'
                marker.write_text('same session')
                for action in ('commit', 'rollback'):
                    guard.apply(config())
                    self.assertTrue((folder / 'pending.json').exists())
                    self.assertEqual(marker.read_text(), 'same session')
                    with patch.object(guard.os, 'geteuid', return_value=0, create=True), patch.object(sys, 'argv', ['runtime.py', action]):
                        guard.main()
                    self.assertFalse((folder / 'pending.json').exists())
                    self.assertEqual(marker.read_text(), 'same session')
                    self.assertIn('set game_open', rules.read_text())
                    self.assertNotIn('elements', rules.read_text())

    ##################################################################################################################################################
    # test_verify_checks_active_rulesメソッド
    # 保存時と異なるルールへの変更を検出する。
    ##################################################################################################################################################
    def test_verify_checks_active_rules(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            unit = folder / 'unit'
            unit.write_text(guard.UNIT_TEXT)
            body = guard.rules(config(), 1000)
            (folder / 'rules.nft').write_text(body)
            (folder / 'active.nft').write_bytes(body.encode())
            for changed in (False, True):
                active = body.replace('reject with tcp reset', 'drop') if changed else body
                with patch.object(guard, 'FOLDER', folder), patch.object(guard, 'UNIT', unit), patch.object(guard, 'DEPENDENCIES', ()), patch.object(guard.os, 'geteuid', return_value=0, create=True), patch.object(guard.socket, 'gethostname', return_value='ubuntu-201'), patch.dict(sys.modules, {'pwd': SimpleNamespace(getpwnam=lambda name: SimpleNamespace(pw_uid=1000))}), patch.object(sys, 'argv', ['node_guard.py', 'verify']), patch.object(sys, 'stdin', io.StringIO(json.dumps(config()))), patch.object(guard, 'run', side_effect=lambda args: SimpleNamespace(stdout=(active if '-t' in args else '{"nftables":[]}').encode(), returncode=0)):
                    if changed:
                        with self.assertRaisesRegex(ValueError, 'node guard changed'):
                            guard.main()
                    else:
                        guard.main()

    ##################################################################################################################################################
    # test_rulesメソッド
    # workerとPodには管理SSHを許さず、必要な保存用portだけを残す。
    ##################################################################################################################################################
    def test_rules(self):
        for name in ('ubuntu-101', 'ubuntu-201', 'ubuntu-301'):
            body = guard.rules(config(name), 1000)
            for chain in ('output', 'forward'):
                self.assertIn(f'hook {chain} priority -10', body)
            self.assertEqual(body.count('tcp dport { 3300, 6789, 6800-7568 } return'), 2)
            self.assertEqual(body.count('ip daddr { 192.0.2.40 } tcp dport 445 return'), 2)
            self.assertEqual(body.count('ip daddr { 192.0.2.1, 192.0.2.4, 192.0.2.40 } reject with icmpx type admin-prohibited'), 2)
            self.assertEqual(body.count('meta nfproto ipv6 reject with icmpx type admin-prohibited'), 2)
            self.assertEqual(body.count('meta skuid'), 1 if name == 'ubuntu-101' else 0)
            output, forward = body.split(' chain forward {')
            self.assertNotIn('tcp dport 80 return', output)
            for address, port in config(name)['targets']:
                rule = f'iifname "cali*" ip saddr 10.244.128.0/28 ip daddr {address} tcp dport {port} return'
                self.assertEqual(forward.count(rule), int(name != 'ubuntu-101'))
                forward = forward.replace(rule, '')
                self.assertNotIn(f'tcp dport {port} return', forward)
            self.assertIn('set game_open { type ipv4_addr; flags timeout; }', body)
            self.assertIn('hook prerouting priority -190;', body)
            self.assertIn('hook forward priority -190;', body)
            self.assertIn('hook postrouting priority 110;', body)
            self.assertIn('ip saddr != 192.0.2.254 ether saddr != 02:00:00:00:00:01', body)
            self.assertIn('ct original ip daddr @game_open return', body)
            self.assertEqual(body.count('tcp dport { 25565, 19132 } jump game_in'), 2)
            self.assertEqual(body.count('udp dport 19132 jump game_in'), 2)
            self.assertIn('tcp sport { 25565, 19132 } jump game_out', body)
            self.assertIn('udp sport 19132 jump game_out', body)
            gate = body.split(' chain output')[0]
            self.assertNotIn('established', gate)
            self.assertNotIn('related', gate)
            self.assertNotIn('conntrack', gate)
            original = "ct original ip daddr " + config(name)['game'] + " ct original ip daddr @game_open return"
            self.assertEqual([line.strip() for line in gate.splitlines() if 'ct ' in line], [original])
            self.assertNotIn('ip6', gate)
            self.assertEqual(gate.count('  drop'), 2)
            self.assertIn('198.51.100.5/32', body)
            self.assertIn('tcp dport 22 meta l4proto tcp reject with tcp reset', body)
            self.assertIn('100.64.0.0/10', body)
        for field, value in [('name', 'pve-04'), ('smb', ['not-an-ip']), ('pod', '0.0.0.0; flush ruleset')]:
            bad = config()
            bad[field] = value
            with self.assertRaises(ValueError):
                guard.rules(bad, 1000)

    ##################################################################################################################################################
    # test_transaction_and_recoveryメソッド
    # checkの失敗では適用せず、適用失敗後も元のtableへ復旧できる。
    ##################################################################################################################################################
    def test_transaction_and_recovery(self):
        with patch.object(guard, 'run') as run:
            run.side_effect = [SimpleNamespace(returncode=0), ValueError('bad nft')]
            with self.assertRaises(ValueError):
                guard.replace_table('table inet linux_node_guard {}')
            self.assertEqual(run.call_count, 2)
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / 'guard'
            unit = Path(temp) / 'unit'
            folder.mkdir()
            (folder / 'owner.json').write_text(json.dumps({'host': 'ubuntu-201', 'purpose': 'linux-node-guard'}))
            (folder / 'rules.nft').write_text('OLD')
            calls = []

            ##########################################################################################################################################
            # run 関数
            # OSへの変更を記録し、確定前の順序だけを検査する。
            ##########################################################################################################################################
            def run(args, data=None, accepted=(0,)):
                calls.append(args)
                return SimpleNamespace(returncode=0, stdout=b'OLD')
            with patch.object(guard, 'FOLDER', folder), patch.object(guard, 'UNIT', unit), patch.object(guard, 'DEPENDENCIES', ()), patch.object(guard.socket, 'gethostname', return_value='ubuntu-201'), patch.dict(sys.modules, {'pwd': SimpleNamespace(getpwnam=lambda name: SimpleNamespace(pw_uid=1000))}), patch.object(guard, 'run', side_effect=run), patch.object(guard, 'replace_table', side_effect=ValueError('apply failed')):
                with self.assertRaises(ValueError):
                    guard.apply(config())
                self.assertEqual(json.loads((folder / 'pending.json').read_text())['before'], 'OLD')
                self.assertTrue(any(args[0] == 'systemd-run' for args in calls))
                with patch.object(guard, 'replace_table') as replace:
                    guard.rollback()
                    replace.assert_called_once_with('OLD')
                self.assertFalse((folder / 'pending.json').exists())
                self.assertEqual((folder / 'rules.nft').read_text(), 'OLD')

    ##################################################################################################################################################
    # test_game_set_and_deadlineメソッド
    # 許可の残存、違う宛先、期限切れ、実行後の反映漏れを見逃さない。
    ##################################################################################################################################################
    def test_game_set_and_deadline(self):
        values = config()
        game = values['game']
        document = {'name': 'game_open', 'table': guard.TABLE, 'elem': []}
        with patch.object(guard, 'run') as run:
            for items in ([], [game], [{'elem': {'val': game}}], ['192.0.2.9']):
                document['elem'] = items
                run.return_value.stdout = json.dumps({'nftables': [{'set': document}]}).encode()
                if not items:
                    guard.check_game()
                else:
                    with self.assertRaises(ValueError):
                        guard.check_game()
                if items and items != ['192.0.2.9']:
                    guard.check_game(game)
                else:
                    with self.assertRaises(ValueError):
                        guard.check_game(game)
        with patch.object(guard.time, 'time', return_value=100), patch.object(guard, 'check_game') as check, patch.object(guard, 'run') as run:
            with self.assertRaises(ValueError):
                guard.open_game(dict(values, deadline=100))
            run.assert_not_called()
            with patch.object(Path, 'exists', return_value=True), self.assertRaisesRegex(ValueError, 'game blocked'):
                guard.open_game(dict(values, deadline=161))
            run.assert_not_called()
            guard.open_game(dict(values, deadline=161))
            self.assertEqual(run.call_args_list[0].args[0][-1], 'linux-publication-test.timer')
            self.assertIn('timeout 60s', run.call_args.args[0][-1])
            check.assert_called_with(game)

    ##################################################################################################################################################
    # test_game_remote_closureメソッド
    # 一台の失敗でほかのVMの閉鎖を飛ばさず、全体も成功にしない。
    ##################################################################################################################################################
    def test_game_remote_closure(self):
        from security import node_guard_control as control
        from security.ssh_keys import SetupError
        with patch('core.operations_runtime.Remote') as remote, patch.object(control, 'configuration', return_value=config()), patch.object(control, 'verify_service'):
            run = remote.return_value.run
            run.side_effect = [None, RuntimeError(), None, None]
            with tempfile.TemporaryDirectory() as folder, self.assertRaises(SetupError):
                control.operate({}, Path(folder), 'close')
            self.assertEqual(run.call_args_list[0].args[0], 'pve-01')
            self.assertCountEqual([call.args[0] for call in run.call_args_list[1:]], control.NODES)
            run.reset_mock(side_effect=True)
            with tempfile.TemporaryDirectory() as folder, patch('maintenance.recovery_guest.displaced', return_value=True), patch('builtins.print', side_effect=BrokenPipeError()):
                control.operate({}, Path(folder), 'close')
                self.assertCountEqual([call.args[0] for call in run.call_args_list], control.NODES)
                self.assertTrue((Path(folder) / 'game-stopping').exists())

    ##################################################################################################################################################
    # test_game_serviceメソッド
    # 送信元を保たないServiceや転送先違い、余分なポートを拒否する。
    ##################################################################################################################################################
    def test_game_service(self):
        from security import node_guard_control as control
        from security.ssh_keys import SetupError
        game = config()['game']
        ports = [dict(protocol=proto, port=n, targetPort=n) for proto, n in [('TCP', 25565), ('TCP', 19132), ('UDP', 19132)]]
        spec = dict(type='LoadBalancer', externalTrafficPolicy='Local', loadBalancerIP=game, ports=ports, ipFamilies=['IPv4'], selector={'app': 'minecraft-proxy'})
        settings = {'network': {'service_ips': {'minecraft_proxy': game}}}
        with patch('network.timed_publication.netfilter_compatible'), patch('apps.resource') as resource:
            resource.return_value = {'spec': spec, 'status': {'loadBalancer': {'ingress': [{'ip': game}]}}}
            control.verify_service(settings)
            for change in (dict(externalTrafficPolicy='Cluster'), dict(ports=ports[:-1]), dict(ports=ports+ports), dict(loadBalancerIP='192.0.2.3'), dict(ipFamilies=['IPv6'])):
                resource.return_value['spec'] = dict(spec, **change)
                with self.assertRaises(SetupError):
                    control.verify_service(settings)

    ##################################################################################################################################################
    # test_guard_mutationsメソッド
    # ゲームの遮断規則と許可の照合を削った場合は検査を通さない。
    ##################################################################################################################################################
    def test_guard_mutations(self):
        original = guard.game_rules
        for missing in ('hook prerouting', 'udp dport 19132', 'tcp sport', 'ether saddr', '  drop'):
            with patch.object(guard, 'game_rules', side_effect=lambda *args: [line for line in original(*args) if missing not in line]):
                with self.assertRaises(AssertionError):
                    self.test_rules()

    ##################################################################################################################################################
    # test_wrong_host_before_changesメソッド
    # 対象違いならコマンドもファイル変更も始めない。
    ##################################################################################################################################################
    def test_wrong_host_before_changes(self):
        with patch.dict(sys.modules, {'pwd': SimpleNamespace(getpwnam=lambda name: SimpleNamespace(pw_uid=1000))}), patch.object(guard.socket, 'gethostname', return_value='pve-04'), patch.object(guard, 'run') as run:
            with self.assertRaises(ValueError):
                guard.apply(config())
            run.assert_not_called()
        self.assertIn('Before=containerd.service kubelet.service', guard.UNIT_TEXT)
        self.assertIn('Requires=linux-node-guard.service', guard.DEPENDENCY_TEXT)

    ##################################################################################################################################################
    # test_production_boot_and_markerメソッド
    # 電源断と順次再起動の復帰では、全台の印と実際の転送先の一致を必須にする。
    ##################################################################################################################################################
    def test_production_boot_and_marker(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(guard, 'FOLDER', Path(directory)):
            path = guard.FOLDER / 'production.json'
            info = SimpleNamespace(st_uid=0, st_mode=0o600, st_nlink=1)
            actual = Path.lstat
            with patch.object(Path, 'lstat', lambda p: info if p == path and p.exists() else actual(p)), patch.object(guard, 'check_game') as check, patch.object(guard, 'open_game') as opened:
                for name in ('ubuntu-201', 'ubuntu-301', 'ubuntu-101'):
                    values = dict(config(name), session='a' * 32, deadline=None)
                    guard.production(values, create=True)
                    original = path.read_text()
                    guard.gate(values, 'ready')
                    worker = name != 'ubuntu-101'
                    check.side_effect = [ValueError('empty'), None] if worker else [None]
                    guard.gate(values, 'resume')
                    self.assertEqual(opened.call_count, int(worker))
                    opened.reset_mock()
                    check.side_effect = None
                    guard.gate(values, 'resume')
                    opened.assert_not_called()
                    for change in (dict(session='b'*32), dict(name='other'), dict(game='192.0.2.8'), dict(deadline=123)):
                        with self.assertRaises(ValueError):
                            guard.gate(dict(values, **change), 'resume')
                    for field, replacement in [('st_uid', 1), ('st_mode', 0o644), ('st_nlink', 2)]:
                        with patch.object(info, field, replacement), self.assertRaises(ValueError):
                            guard.gate(values, 'resume')
                    path.write_text(original + ' ')
                    with self.assertRaises(ValueError):
                        guard.gate(values, 'resume')
                    path.unlink()
                    with self.assertRaises(OSError):
                        guard.gate(values, 'resume')
                    opened.assert_not_called()

    ##################################################################################################################################################
    # test_controller_reconciliationメソッド
    # 制御機が不通なら復帰せず、停止時に不在だったworkerは再試行で閉じる。
    ##################################################################################################################################################
    def test_controller_reconciliation(self):
        from security import node_guard_control as control
        from security.ssh_keys import SetupError
        settings = {'network': {'service_ips': {'minecraft_proxy': config()['game']}}}
        with tempfile.TemporaryDirectory() as folder, patch('core.operations_runtime.Remote') as remote, patch.object(control, 'verify_service'), patch.object(control, 'install_timer') as timer, patch.object(control, 'configuration', side_effect=lambda _, name: config(name)):
            state = Path(folder)
            run = remote.return_value.run
            record = control.operate(settings, state, 'open')
            timer.assert_called_once()
            self.assertEqual([c.args[0] for c in run.call_args_list], ['pve-01', *control.NODES])
            run.reset_mock()
            with patch.object(control, 'current_session', return_value=record['session']), patch('apps.verify_cluster') as cluster:
                with self.assertRaises(SetupError):
                    control.operate(settings, state, 'resume')
                (state / 'cluster-uid').write_text('cluster')
                cluster.side_effect = SetupError('wrong cluster')
                with self.assertRaises(SetupError):
                    control.operate(settings, state, 'resume')
                run.assert_not_called()
                cluster.side_effect = None
                proof = state / 'production-published.json'
                proof.write_text(json.dumps(record))
                control.operate(settings, state, 'resume')
                self.assertEqual([c.args[0] for c in run.call_args_list], ['pve-01', *control.NODES] * 2)
                self.assertTrue(all(c.kwargs.get('read_only') for c in run.call_args_list[:5]))
                self.assertTrue(all('OPERATION=resume' in c.args[1] for c in run.call_args_list[5:]))
                for index in range(5):
                    run.reset_mock()
                    run.side_effect = [None]*index + [RuntimeError('offline')]
                    with self.assertRaises((RuntimeError, SetupError)):
                        control.operate(settings, state, 'resume')
                    self.assertFalse(any('OPERATION=resume' in c.args[1] for c in run.call_args_list))
                run.side_effect = None
                proof.write_text(json.dumps(dict(record, guard='b' * 64)))
                with patch.object(control, 'reapply') as apply:
                    control.operate(settings, state, 'resume')
                    apply.assert_called_once_with(settings, remote.return_value, 'b' * 64)
                    self.assertEqual(json.loads(proof.read_text())['guard'], control.runtime_digest())
            (state / 'published').write_text(record['session'])
            run.reset_mock()
            run.side_effect = [None, None, RuntimeError('worker off'), None]
            with self.assertRaises(SetupError):
                control.operate(settings, state, 'close')
            self.assertFalse((state / 'published').exists())
            self.assertTrue((state / 'game-stopping').exists())
            self.assertIn('rm -f', run.call_args_list[0].args[1])
            for call in run.call_args_list[1:]:
                body = call.args[1]
                self.assertLess(body.index('rm -f'), body.index('nft flush'))
                self.assertLess(body.index('test ! -e'), body.index('nft flush'))
            run.side_effect = None
            control.operate(settings, state, 'close')
            self.assertTrue((state / 'game-stopping').exists())
            with self.assertRaises(SetupError):
                control.operate(settings, state, 'resume')
            # unpublish完了後も失効済みの公開は復帰しない。
            (state / 'game-stopping').unlink()
            with self.assertRaises(ValueError):
                control.operate(settings, state, 'resume')
            timer.reset_mock()
            run.reset_mock()
            control.operate(settings, state, 'open', 123)
            timer.assert_not_called()
            self.assertEqual([c.args[0] for c in run.call_args_list], list(control.NODES))

    ##################################################################################################################################################
    # test_production_recordメソッド
    # 制御機の印の消失・改変、時限公開、停止の途中では復帰させない。
    ##################################################################################################################################################
    def test_production_record(self):
        from security import node_guard_control as control
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            settings = {'network': {'service_ips': {'minecraft_proxy': config()['game']}}}
            proof = state / 'production-published.json'
            mark = state / 'published'
            mark.write_text('a' * 32)
            proof.write_text(json.dumps({'session': 'a' * 32, 'game': config()['game']}))
            original = Path.stat
            with patch.object(Path, 'stat', lambda p, **kw: SimpleNamespace(st_mode=0o100600) if p in (proof, mark) else original(p, **kw)):
                self.assertEqual(control.current_session(state, settings), 'a' * 32)
                for name in ('publication-test.json', 'game-stopping'):
                    (state / name).touch()
                    with self.assertRaises(ValueError):
                        control.current_session(state, settings)
                    (state / name).unlink()
                settings['network']['service_ips']['minecraft_proxy'] = '192.0.2.20'
                with self.assertRaises(ValueError):
                    control.current_session(state, settings)
                settings['network']['service_ips']['minecraft_proxy'] = config()['game']
                mark.write_text('c' * 32)
                with self.assertRaises(ValueError):
                    control.current_session(state, settings)

    ##################################################################################################################################################
    # test_boot_without_neighborメソッド
    # 近隣情報を取得できなくても起動時は保存済みの遮断を先に適用する。
    ##################################################################################################################################################
    def test_boot_without_neighbor(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(guard, 'FOLDER', Path(folder)), patch.object(guard, 'rollback'), patch.object(guard, 'replace_table') as apply, patch.object(guard, 'run', return_value=SimpleNamespace(stdout=b'closed')):
            body = guard.rules(config(), 1000)
            (guard.FOLDER / 'rules.nft').write_text(body)
            with patch.object(guard, 'gateway_mac', side_effect=ValueError('offline')), patch.object(guard.os, 'geteuid', return_value=0, create=True), patch.object(guard.socket, 'gethostname', return_value='ubuntu-201'), patch.object(sys, 'argv', ['runtime.py', 'boot']):
                guard.main()
            apply.assert_called_once_with(body)
            self.assertNotIn('elements', body)
            self.assertIn('set game_open', body)
            with self.assertRaises(ValueError):
                guard.rules(dict(config(), expected_mac='02:00:00:00:00:02'), 1000)
            self.assertEqual(body, guard.rules(dict(config(), expected_mac='02:00:00:00:00:01'), 1000))

    ##################################################################################################################################################
    # test_wait_and_noticeメソッド
    # 短い起動待ちでは通知せず、復帰しなければ通知後も再試行する。
    ##################################################################################################################################################
    def test_wait_and_notice(self):
        from security import node_guard_control as control
        from security.ssh_keys import SetupError
        with tempfile.TemporaryDirectory() as folder, patch.object(control, 'game_access') as access, patch.object(control.time, 'sleep') as sleep, patch('maintenance.health_operations.security_notify') as notify:
            state = Path(folder)
            (state / 'published').touch()
            access.side_effect = [SetupError('starting'), None]
            control.wait_production({}, state)
            sleep.assert_called_once()
            access.side_effect = SetupError('not ready')
            with self.assertRaises(SetupError):
                control.wait_production({}, state)
            for current in (10000, 10299, 10300, 10330):
                with patch.object(control.time, 'time', return_value=current), self.assertRaises(SetupError):
                    control.retry({}, state)
                self.assertEqual(notify.call_count, int(current >= 10300))
            access.side_effect = None
            control.retry({}, state)
            self.assertFalse((state / 'game-retry.json').exists())

    ##################################################################################################################################################
    # test_reapply_gatewayメソッド
    # 版更新とMAC更新は台ごとに再適用し、新しい接続で確定する。
    ##################################################################################################################################################
    def test_reapply_gateway(self):
        from security import node_guard_control as control
        from security.ssh_keys import SetupError
        with tempfile.TemporaryDirectory() as folder, patch('core.operations_runtime.Remote') as remote, patch.object(control, 'install_script', return_value='apply') as install, patch.object(control, 'operate') as operate:
            state = Path(folder)
            mac = '02:00:00:00:00:02'
            for bad in ('not-mac', '00:00:00:00:00:00', '01:00:00:00:00:01'):
                with self.assertRaises(SetupError):
                    control.refresh({}, state, bad)
            install.assert_not_called()
            control.refresh({}, state, mac)
            operate.assert_called_once_with({}, state, 'closed')
            self.assertEqual([c.args[1:] for c in install.call_args_list], [(n, mac) for n in control.NODES])
            self.assertEqual([c.args[0] for c in remote.return_value.run.call_args_list], [n for n in control.NODES for _ in range(2)])
            self.assertTrue(all('runtime.py commit' in c.args[1] for c in remote.return_value.run.call_args_list[1::2]))
            (state / 'published').touch()
            settings = {'network': {'service_ips': {'minecraft_proxy': config()['game']}}}
            with patch.object(control, 'current_session', return_value='a' * 32):
                control.refresh(settings, state, mac)
                operate.assert_called_with(settings, state, 'resume')
                remote.return_value.run.side_effect = [None, RuntimeError('mismatch')]
                with self.assertRaises(RuntimeError):
                    control.refresh(settings, state, mac)
                self.assertEqual(operate.call_count, 2)

    ##################################################################################################################################################
    # test_recovery_intervalメソッド
    # 正常時だけ全台の照合を省き、全VMの再起動と失敗を次の周期で検知する。
    ##################################################################################################################################################
    def test_recovery_interval(self):
        from security import node_guard_control as control
        import unittest.mock
        settings = {'network': {'service_ips': {'minecraft_proxy': config()['game']}}}
        nodes = []
        for name in control.NODES:
            status = {'nodeInfo': {'bootID': str(control.uuid.uuid4())}, 'conditions': [{'type': 'Ready', 'status': 'True'}]}
            nodes.append({'metadata': {'name': name}, 'status': status})
        self.enterContext(patch.dict(sys.modules, {'fcntl': unittest.mock.Mock()}))
        operate = self.enterContext(patch.object(control, 'operate'))
        session = self.enterContext(patch.object(control, 'current_session', return_value='a' * 32))
        get = self.enterContext(patch('apps.resource', return_value={'items': nodes}))
        clock = self.enterContext(patch.object(control.time, 'monotonic', return_value=0))
        boot = self.enterContext(patch.object(control, 'controller_boot', return_value=nodes[0]['status']['nodeInfo']['bootID']))
        with tempfile.TemporaryDirectory() as folder, patch.object(Path, 'home', return_value=Path(folder)):
            state = Path(folder) / '.local/state/linux-setup'
            state.mkdir(parents=True)
            (state / 'published').touch()
            for seconds in range(0, 301, 30):
                clock.return_value = seconds
                control.game_access(settings, 'retry')
                self.assertEqual(1 if seconds < 300 else 2, operate.call_count)
            get.assert_called_with('nodes')
            for node in nodes:
                operate.reset_mock()
                node['status']['nodeInfo']['bootID'] = str(control.uuid.uuid4())
                control.game_access(settings, 'retry')
                operate.assert_called_once_with(settings, state, 'resume', None)
            boot.return_value = str(control.uuid.uuid4())
            control.game_access(settings, 'retry')
            self.assertEqual(2, operate.call_count)
            session.return_value = 'b' * 32
            control.game_access(settings, 'retry')
            self.assertEqual(3, operate.call_count)
            clock.return_value = 1
            control.game_access(settings, 'retry')
            self.assertEqual(4, operate.call_count)
            nodes[1]['status']['conditions'][0]['status'] = 'False'
            operate.side_effect = ValueError('offline')
            with self.assertRaises(ValueError):
                control.game_access(settings, 'retry')
            nodes[1]['status']['conditions'][0]['status'] = 'True'
            operate.side_effect = None
            control.game_access(settings, 'retry')
            self.assertEqual(6, operate.call_count)
            operate.side_effect = ValueError('closed')
            with self.assertRaises(ValueError):
                control.game_access(settings, 'live')
            operate.side_effect = None
            control.game_access(settings, 'retry')
            self.assertEqual(8, operate.call_count)
            (state / 'game-retry.json').touch()
            control.game_access(settings, 'retry')
            self.assertEqual(9, operate.call_count)
            (state / 'game-retry.json').unlink()
            (state / 'game-checked.json').write_text('{')
            control.game_access(settings, 'retry')
            self.assertEqual(10, operate.call_count)
            control.game_access(settings, 'retry')
            self.assertEqual(10, operate.call_count)
            (state / 'game-stopping').touch()
            control.game_access(settings, 'retry')
            operate.assert_called_with(settings, state, 'close', mark_stop=False)

    ##################################################################################################################################################
    # test_retry_and_timed_exclusionメソッド
    # 制御機の再起動後も未公開と時限公開を除外し、未完了の停止を優先する。
    ##################################################################################################################################################
    def test_retry_and_timed_exclusion(self):
        from security import node_guard_control as control
        import unittest.mock
        lock = unittest.mock.Mock()
        with tempfile.TemporaryDirectory() as folder, patch.dict(sys.modules, {'fcntl': lock}), patch.object(Path, 'home', return_value=Path(folder)), patch.object(control, 'operate') as operate:
            state = Path(folder) / '.local/state/linux-setup'
            state.mkdir(parents=True)
            control.game_access({}, 'retry')
            (state / 'published').touch()
            (state / 'publication-test.json').touch()
            control.game_access({}, 'retry')
            operate.assert_not_called()
            (state / 'publication-test.json').unlink()
            control.game_access({}, 'retry')
            operate.assert_called_once_with({}, state, 'resume', None)
            lock.LOCK_EX, lock.LOCK_NB = 2, 4
            lock.flock.side_effect = BlockingIOError()
            with self.assertRaises(BlockingIOError):
                control.game_access({}, 'close')
            self.assertEqual(lock.flock.call_args.args[1], 6)
            operate.assert_called_with({}, state, 'close', mark_stop=False)
            self.assertFalse((state / 'game-stopping').exists())
            lock.flock.side_effect = None
            from network.publication import request_stop
            request_stop(state, wait=True)
            self.assertTrue((state / 'game-stopping').exists())
            control.game_access({}, 'retry')
            operate.assert_called_with({}, state, 'close', mark_stop=False)

    ##################################################################################################################################################
    # test_emergency_revocationメソッド
    # 緊急停止は物理機の印を先に消し、応答しないVMがあっても残りを処理する。
    ##################################################################################################################################################
    def test_emergency_revocation(self):
        from security import incident_isolation as incident
        with tempfile.TemporaryDirectory() as directory, patch.object(incident.os, 'sync', create=True):
            target = Path(directory) / 'production'
            for failed in (False, True):
                target.touch()
                observed = []

                ######################################################################################################################################
                # request 関数
                # 物理機の印の失効と各VMの終了結果を模擬する。
                ######################################################################################################################################
                def request(action, path, *args):
                    if target.exists():
                        raise AssertionError('still published')
                    if action == 'create':
                        observed.append(args[-1])
                        return {'pid': len(observed)}
                    return {'exited': 1, 'exitcode': int(failed and len(observed) == 1)}

                with patch.object(incident, 'Path', return_value=target), patch.object(incident, 'api', side_effect=request):
                    self.assertEqual(incident.revoke(), not failed)
                self.assertEqual(observed, ['revoke'] * 3)

    ##################################################################################################################################################
    # test_controller_timerメソッド
    # 自動照合は制御機で繰り返し、起動時の遮断に近隣情報を要求しない。
    ##################################################################################################################################################
    def test_controller_timer(self):
        from security import node_guard_control as control
        import unittest.mock
        fake = unittest.mock.Mock()
        fake.home.return_value = '/home/operator'
        fake.return_value.exists.return_value = False
        fake.return_value.is_symlink.return_value = False
        with patch.object(control, 'Path', fake), patch.object(control, 'ROOT', '/home/operator/Linux'), patch('getpass.getuser', return_value='operator'), patch('core.automation_runtime.privileged') as privileged:
            control.install_timer({})
            service, timer = [call.kwargs['data'].decode() for call in privileged.call_args_list[:2]]
            self.assertIn('User=operator', service)
            self.assertIn('publication.py" recover-game', service)
            self.assertIn('OnBootSec=30s', timer)
            self.assertIn('OnUnitInactiveSec=30s', timer)
            self.assertEqual(privileged.call_args.args[1][1], 'is-active')

    ##################################################################################################################################################
    # test_power_loss_and_rolling_restartメソッド
    # 3台の一斉起動と順次再起動で、遮断から同じ本公開にだけ戻ることを確かめる。
    ##################################################################################################################################################
    def test_power_loss_and_rolling_restart(self):
        import threading
        mock_lock = threading.Lock()
        from security import node_guard_control as control
        from security.ssh_keys import SetupError
        names = control.NODES
        settings = {'network': {'service_ips': {'minecraft_proxy': config()['game']}}}
        with tempfile.TemporaryDirectory() as folder, patch('core.operations_runtime.Remote') as remote, patch.object(control, 'verify_service'), patch('apps.verify_cluster'), patch.object(control, 'install_timer'):
            state = Path(folder)
            (state / 'cluster-uid').write_text('test')
            active = set()
            offline = set()
            marks = {}
            stamp = SimpleNamespace(st_uid=0, st_mode=0o600, st_nlink=1)
            original = Path.lstat
            for name in names:
                (state / name).mkdir()

            ##########################################################################################################################################
            # invoke 関数
            # 通信を行わず、各VMの実際の印と公開許可の処理を呼び出す。
            ##########################################################################################################################################
            def invoke(name, operation, session):
                if name in offline:
                    raise RuntimeError('offline')
                directory = state / name
                marker = directory / 'production.json'

                ######################################################################################################################################
                # check 関数
                # 各台の許可集合を模擬する。
                ######################################################################################################################################
                def check(address=None):
                    if (name in active) != bool(address):
                        raise ValueError('game gate mismatch')

                if operation == 'close':
                    marker.unlink(missing_ok=True)
                    active.discard(name)
                with mock_lock, patch.object(guard, 'FOLDER', directory), patch.object(Path, 'lstat', lambda p: stamp if p == marker and p.exists() else original(p)), patch.object(guard, 'check_game', side_effect=check), patch.object(guard, 'open_game', side_effect=lambda _: active.add(name)):
                    guard.gate(dict(config(name), session=session), operation)

            ##########################################################################################################################################
            # authorize 関数
            # 物理機での失効と制御機から各VMへの指示を模擬する。
            ##########################################################################################################################################
            def authorize(connection, action, session, game):
                if action == 'open':
                    marks['session'] = session
                elif action == 'close':
                    marks.clear()
                elif marks.get('session') != session:
                    raise SetupError('revoked')

            remote.return_value.run.side_effect = lambda name, args, **kw: invoke(name, *args)
            with patch.object(control, 'authority', side_effect=authorize), patch.object(control, 'node_command', side_effect=lambda _, name, operation, session, deadline: (operation, session)):
                proof = control.operate(settings, state, 'open')
                (state / 'production-published.json').write_text(json.dumps(proof))
                (state / 'published').write_text(proof['session'])
                with patch.object(control, 'current_session', return_value=proof['session']):
                    for restarting in (names, names[1:2], names[2:], names[:1]):
                        active.difference_update(restarting)
                        offline.update(restarting)
                        with self.assertRaises(SetupError):
                            control.operate(settings, state, 'resume')
                        self.assertFalse(active.intersection(restarting))
                        offline.clear()
                        control.operate(settings, state, 'resume')
                        self.assertEqual(active, set(names[1:]))
                    offline.add(names[2])
                    active.discard(names[2])
                    with self.assertRaises(SetupError):
                        control.operate(settings, state, 'close')
                    offline.clear()
                    self.assertTrue((state / names[2] / 'production.json').exists())
                    self.assertFalse(marks)
                    with self.assertRaises(SetupError):
                        control.operate(settings, state, 'resume')
                    control.operate(settings, state, 'close')
                    self.assertFalse(active)
                    self.assertTrue(all(not (state / n / 'production.json').exists() for n in names))
                    with self.assertRaises(SetupError):
                        control.operate(settings, state, 'resume')
                    self.assertFalse(active)

    ##################################################################################################################################################
    # test_active_gateメソッド
    # 実効規則に接続追跡を使う例外が混じれば拒否する。
    ##################################################################################################################################################
    def test_active_gate(self):
        from confirmation.external.confirmation_external import closed_rules
        table = [{'set': {'name': 'game_open'}}]
        table.extend(dict(rule=dict(chain='game_' + key, expr=[{'drop': None}])) for key in ('before', 'after', 'reply', 'in', 'out'))
        check = dict(match=dict(left=dict(ct=dict(key='daddr', dir='original')), op='==', right='@game_open'))
        table.append(dict(rule=dict(chain='game_in', expr=[check, {'return': None}])))
        self.assertTrue(closed_rules(table))
        self.assertIsNone(closed_rules(table[1:]))
        for key, value in [('state', 'established'), ('state', 'related'), ('status', 'assured'), ('mark', 1)]:
            allow = dict(match=dict(left=dict(ct=dict(key=key)), op='==', right=value))
            self.assertFalse(closed_rules(table + [dict(rule=dict(chain='game_after', expr=[allow, {'accept': None}]))]))
        table[0]['set']['elem'] = ['192.0.2.4']
        self.assertFalse(closed_rules(table))


if __name__ == '__main__':
    unittest.main()
