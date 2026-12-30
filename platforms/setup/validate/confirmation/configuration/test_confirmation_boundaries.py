######################################################################################################################################################
# ファイル   : test_confirmation_boundaries.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""権限・監視・再配置の肯定対照と失敗時の判定を確認する。"""
import copy
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.configuration import confirmation_boundaries as probe
from confirmation.run import confirmation_readonly as readonly
from confirmation.external import confirmation_screen as screen
from security.github_rules import policies


######################################################################################################################################################
# BoundaryTestsクラス
# 成功の一部だけが残る場合を合格にしない。
######################################################################################################################################################
class BoundaryTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_execution_and_guidanceメソッド
    # 全入口の項目と、追加権限を求めない構築条件を照合する。
    ##################################################################################################################################################
    def test_execution_and_guidance(self):
        from confirmation.run import confirmation_automatic as auto
        root = Path(__file__).resolve().parents[5]
        setup = (root / 'docs/setup.md').read_text(encoding='utf8')
        for word in ['物理6台', '初回SSH', '信頼できるLAN', 'service token']:
            self.assertIn(word, setup)
        self.assertRegex(setup, r'9フォルダ.*(?:自分|本人)だけ.*読み書き')
        self.assertRegex(setup, r'共有範囲.*(?:自分|本人)だけ')
        self.assertRegex(setup, r'service token.*sub.*空.*(?:使えない|不可|禁止)')
        with patch.object(probe, 'cluster', return_value=True), patch.object(probe, 'repository', return_value=True), patch.object(probe, 'stopped_monitor', return_value=True), patch('maintenance.control_watch_setup.healthy', return_value=True):
            from tempfile import TemporaryDirectory
            with TemporaryDirectory() as tmp, patch('confirmation.recovery.confirmation_cleanup.cleanup'), patch('confirmation.recovery.confirmation_cleanup.clean', return_value=True):
                result = auto.observe({}, Path(tmp), selection=set(auto.BOUNDARIES))
            self.assertEqual(['OK']*4, [result[key] for key in auto.BOUNDARIES])

    ##################################################################################################################################################
    # test_service_accountメソッド
    # 追加の権限、実行主体と接続権限を拒否する。
    ##################################################################################################################################################
    def test_service_account(self):
        entries = dict(roles={'items': []}, rolebindings={'items': []}, serviceaccounts={'items': [{'metadata': {'name': 'default'}}]})

        ##############################################################################################################################################
        # review 関数
        # 拒否と評価不能を区別する。
        ##############################################################################################################################################
        def review(*args, data):
            spec = json.loads(data)['spec']
            self.assertEqual('SubjectAccessReview', json.loads(data)['kind'])
            self.assertIn('system:serviceaccounts:minecraft', spec['groups'])
            a = spec['resourceAttributes']
            return SimpleNamespace(stdout=json.dumps({'status': {'allowed': a['subresource'] == 'exec' and mode == 'excess'}}))
        with patch.object(probe, 'resource', side_effect=lambda kind, *args, **kw: entries[kind]), patch.object(probe, 'kubectl', side_effect=review) as query:
            for mode in ('normal', 'excess', 'roles', 'rolebindings', 'serviceaccounts'):
                with patch.dict(entries, {mode: {'items': [] if mode == 'serviceaccounts' else [{}]}}):
                    self.assertEqual(mode == 'normal', probe.maintenance_permissions())
                if mode == 'normal':
                    self.assertEqual(28, query.call_count)

    ##################################################################################################################################################
    # test_admissionメソッド
    # API障害・不正な式の受理・別の拒否理由は不合格。
    ##################################################################################################################################################
    def test_admission(self):
        ##############################################################################################################################################
        # create 関数
        # 保存を伴わない2件だけを受け取る。
        ##############################################################################################################################################
        def create(*args, data, **kwargs):
            self.assertIn('--dry-run=server', args)
            expression = json.loads(data)['spec']['groups'][0]['rules'][0]['expr']
            if expression == 'vector(0)':
                return SimpleNamespace(stdout=data)
            self.assertEqual('vector(', expression)
            return SimpleNamespace(returncode=code, stderr=error)
        with patch.object(probe, 'kubectl', side_effect=create) as request:
            for code, error, expected in [(1, b'admission webhook "prometheusrulevalidate.monitoring.coreos.com" denied the request', True), (1, b'timeout', False), (0, b'', False)]:
                self.assertEqual(expected, probe.admission())
            self.assertEqual(6, request.call_count)

    ##################################################################################################################################################
    # test_ipv6メソッド
    # 稼働中の6本のchainのうち一つでも拒否が欠ければ失敗する。
    ##################################################################################################################################################
    def test_ipv6(self):
        ##############################################################################################################################################
        # rules 関数
        # 対象とchainに応じた応答を返す。
        ##############################################################################################################################################
        def rules(name, script, read_only):
            self.assertTrue(read_only)
            chain = script.split()[-1]
            tcp = 'meta nfproto ipv6 meta l4proto tcp reject with tcp reset'
            rest = 'meta nfproto ipv6 reject with icmpx type admin-prohibited'
            if missing and name == 'ubuntu-301' and chain == 'forward':
                rest = 'accept'
            return SimpleNamespace(stdout=f'table inet linux_node_guard {{\nchain {chain} {{\ntype filter hook {chain} priority -10;\n{tcp}\n{rest}\n}}\n}}\n'.encode())
        with patch('core.operations_runtime.Remote') as remote, patch('security.node_guard.verify_remote') as verify:
            remote.return_value.run.side_effect = rules
            for missing in (False, True):
                self.assertEqual(not missing, probe.ipv6({}))
            self.assertEqual(2, verify.call_count)
            self.assertEqual(12, remote.return_value.run.call_count)

    ##################################################################################################################################################
    # test_moveメソッド
    # 再起動だけ、元のnode、途中の再移動、片方の経路の失敗を区別する。
    ##################################################################################################################################################
    def test_move(self):
        before = {'uid': 'one', 'node': 'ubuntu-201'}
        after = {'uid': 'two', 'node': 'ubuntu-301'}
        same_node = dict(before, uid='two')
        same_uid = dict(after, uid='one')
        for current, last, reachable, expected in [
            (before, before, True, False), (same_node, same_node, True, False), (same_uid, same_uid, True, False),
            (after, before, True, False), (after, after, False, False), (after, after, True, True)
        ]:
            with patch.object(readonly, 'receiver', side_effect=[current, last]), patch.object(readonly, 'services', return_value={'K04-01': True, 'K04-02': reachable}):
                self.assertEqual(expected, readonly.moved({}, before))
        endpoint = {'conditions': {'ready': True}, 'targetRef': {'uid': 'two', 'kind': 'Pod'}, 'nodeName': 'ubuntu-301'}
        with patch.object(readonly, 'kubectl', return_value=SimpleNamespace(stdout=json.dumps({'items': [{'endpoints': [endpoint]}]}))) as call:
            self.assertEqual(after, readonly.receiver())
            self.assertIn('kubernetes.io/service-name=navidrome-service', call.call_args.args)

    ##################################################################################################################################################
    # test_cliメソッド
    # ログインの失敗・後続の不足・成功時の設定回収を確認する。
    ##################################################################################################################################################
    def test_cli(self):
        names = ['homepage', 'minecraft', 'navidrome', 'monitoring', 'mariadb-phpmyadmin']
        for login, rows in [(False, names), (True, names[:-1]), (True, names)]:
            result = {'W06-02': True}
            applications = dict.fromkeys(names, ['Synced', 'abc'])
            data = json.dumps([dict(metadata=dict(name=name), status=dict(sync=dict(status='Synced', revision='abc'))) for name in rows])
            with patch('lib.configure_argocd_password.terminal', return_value=login) as terminal, patch('core.automation_runtime.command', return_value=SimpleNamespace(stdout=data)) as command:
                with patch.object(screen, 'kubectl', return_value=SimpleNamespace(stdout=json.dumps(dict(items=json.loads(data))))):
                    screen.confirm_cli({'argocd': {'admin_password': 'fixture'}}, result, applications)
                args = terminal.call_args.args[0]
                self.assertNotIn('fixture', args)
                self.assertIn('--port-forward', args)
                self.assertFalse(Path(args[-1]).parent.exists())
                self.assertEqual(login, command.called)
                if login:
                    self.assertEqual(args[args.index('--port-forward'):], command.call_args.args[0][5:])
                self.assertEqual(login and rows == names, result['W06-02'])
        active = [name for name in names if name != 'navidrome']
        rows = [dict(metadata=dict(name=name), status=dict(sync=dict(status='Synced', revision='rev'))) for name in active]
        settings = dict(features=dict(smb=False), argocd=dict(admin_password='fixture'))
        for change in (None, 'version', 'sync', 'screen', 'missing', 'live'):
            ui = dict.fromkeys(active, ['Synced', 'rev'])
            if change in ('version', 'sync'):
                ui['homepage'] = ['Synced', 'other'] if change == 'version' else ['Unknown', 'rev']
            result = {'W06-02': change != 'screen'}
            with patch('lib.configure_argocd_password.terminal', return_value=True), patch('core.automation_runtime.command', return_value=SimpleNamespace(stdout=json.dumps(rows))):
                live = rows[:-1] if change == 'live' else rows
                with patch.object(screen, 'kubectl', return_value=SimpleNamespace(stdout=json.dumps(dict(items=live)))):
                    screen.confirm_cli(settings, result, None if change == 'missing' else ui)
                self.assertEqual(change is None, result['W06-02'])

    ##################################################################################################################################################
    # test_screen_dataメソッド
    # 空欄、範囲外、本文付き拒否と登録カードの入替えを検出する。
    ##################################################################################################################################################
    def test_screen_data(self):
        from confirmation.external import confirmation_screen_worker as worker, confirmation_external_worker as external
        from unittest.mock import Mock
        frame = dict(schema=dict(fields=[dict(type='time'), dict(type='number')]))
        for stamp, value, valid in [(1, 0, True), (3, 1, False), (0, 1, False), (1, None, False)]:
            frame['data'] = dict(values=[[stamp], [value]])
            self.assertEqual(valid, worker.points(dict(A=dict(frames=[frame])), 1, 2))
        self.assertFalse(worker.points({'A': {'error': 'failed'}}, 1, 2))
        page = Mock(url='https://example.invalid/d/one/cluster')
        field = page.get_by_text.return_value
        field.count.side_effect = lambda: 1
        page.get_by_text.side_effect = lambda title, **kw: Mock(count=lambda: 0) if title == 'No data' else field
        panel = Mock(status=200, url='https://example.invalid/api/ds/query')
        panel.request.headers = {'x-panel-id': '1'}
        page.on.side_effect = lambda event, callback: callback(panel)
        target = dict(url='https://example.invalid', dashboard=dict(uid='one', panels={'1': 'CPU'}))
        with patch.object(worker.time, 'time', return_value=3600):
            for stamp, valid in [(1, True), (3600001, False)]:
                frame['data'] = dict(values=[[stamp], [1]])
                panel.json.return_value = dict(results=dict(A=dict(frames=[frame])))
                self.assertIs(worker.dashboard(page, target), valid)
            panel.request.headers = {'x-panel-id': '2'}
            self.assertIsNone(worker.dashboard(page, target))
            field.count.side_effect = lambda: 0
            self.assertFalse(worker.dashboard(page, target))
        response = Mock(status=404)
        for body, valid in [(b'', True), (b'{"settings":true}', False)]:
            response.body.return_value = body
            self.assertEqual(valid, worker.empty_error(response))
        cards = [dict(visible=True, id=str(i), url='') for i in range(29)]
        digest = external.card_digest(json.dumps(dict(links=cards)))
        cards[0]['url'] = 'https://example.invalid'
        changed = json.dumps(dict(links=cards))
        self.assertNotEqual(digest, external.card_digest(changed))
        with patch.object(external.urllib.request, 'build_opener') as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            for expected, status in [(digest, 'closed'), (external.card_digest(changed), 'open')]:
                response.read.side_effect = [json.dumps([dict(id='bluemap1'), dict(id='bluemap2')]), changed]
                plan = dict(music=False, cards=expected)
                self.assertEqual(status, external.content(plan, 'W07-01', 'https://example.invalid/'))
        page = Mock()
        page.goto.return_value.status = 200
        page.locator.return_value.count.return_value = 0
        target = dict(url='https://example.invalid', database='mine')
        for message, valid in [('#1044 Access denied mysql', True), ('timeout', None)]:
            page.locator.return_value.all_text_contents.return_value = [message]
            self.assertIs(worker.read_database(page, target, True), valid)
        page.locator.return_value.count.return_value = 1
        self.assertFalse(worker.read_database(page, target, True))
        page.locator.return_value.all_text_contents.return_value = []
        page.locator.return_value.get_by_text.return_value.is_visible.return_value = True
        self.assertTrue(worker.read_database(page, target))

    ##################################################################################################################################################
    # test_repositoryメソッド
    # 保護・runner・用途別の読取りを一つずつ欠かしてみる。
    ##################################################################################################################################################
    def test_repository(self):
        config = {'owner': 'fixture', 'repo': 'Linux', 'token': 'setup', 'renovate_token': 'proposal', 'deploy_key_token': 'deploy'}
        env = '/environments/production'
        from bootstrap.github_environment import POLICY
        owner = dict(type='User', id=42)
        replies = {
            '': dict(owner=owner, private=False, default_branch='main', full_name='fixture/Linux'),
            '/rulesets?includes_parents=true&per_page=100': [dict(item, id=i) for i, item in enumerate(policies(owner), 1)],
            **{'/rulesets/' + str(i): item for i, item in enumerate(policies(owner), 1)},
            '/keys?per_page=100': [{'read_only': False}],
            '/environments?per_page=100': dict(total_count=1, environments=[dict(name='production')]),
            '/actions/secrets?per_page=1': dict(total_count=0),
            env: {'name': 'production', 'deployment_branch_policy': POLICY},
            env + '/deployment-branch-policies?per_page=100': {'total_count': 1, 'branch_policies': [{'type': 'branch', 'name': 'main'}]},
            '/actions/runners?per_page=100': {'total_count': 0, 'runners': []},
            '/actions/workflows/public-health.yml': {'state': 'active'}
        }

        ##############################################################################################################################################
        # get 関数
        # GETだけの模擬窓口で一つの用途の権限不足を返す。
        ##############################################################################################################################################
        def get(path, token):
            if token == mode:
                raise PermissionError()
            if path == '/user':
                return {'id': 1}
            if token == 'proposal' and path.endswith(('/actions/runners?per_page=1', '/actions/secrets?per_page=1')):
                if mode == 'excess':
                    return {'total_count': 1}
                headers = {'X-RateLimit-Remaining': '0' if mode == 'limited' else '10'}
                raise probe.urllib.error.HTTPError(path, 403, 'fixture', headers, None)
            self.assertTrue(path.startswith('/repos/fixture/Linux'))
            return current.get(path.removeprefix('/repos/fixture/Linux'), {'total_count': 1})
        with patch.object(probe, 'github_api', side_effect=get):
            for mode in ('normal', 'policy', 'extra-key', 'offline', 'online', 'count', 'branch', 'tag', 'secret', 'other', 'merge', 'missing', 'env', 'setup', 'proposal', 'private', 'deploy', 'excess', 'limited'):
                current = copy.deepcopy(replies)
                if mode == 'private':
                    current['']['private'] = True
                if mode == 'policy':
                    current['/rulesets/2']['rules'].pop()
                if mode == 'extra-key':
                    current['/keys?per_page=100'].append({'read_only': False})
                if mode in ('offline', 'online', 'count'):
                    current['/actions/runners?per_page=100'] = dict(total_count=1, runners=[] if mode == 'count' else [dict(status=mode)])
                if mode in ('branch', 'tag'):
                    policy = current[env + '/deployment-branch-policies?per_page=100']['branch_policies'][0]
                    policy.update(name='*' if mode == 'branch' else 'main', type=mode)
                if mode == 'secret':
                    current['/actions/secrets?per_page=1']['total_count'] = 1
                if mode == 'other':
                    current['/environments?per_page=100']['total_count'] = 2
                if mode == 'missing':
                    current['/rulesets?includes_parents=true&per_page=100'].pop()
                if mode == 'merge':
                    current['/rulesets/4']['rules'].clear()
                if mode == 'env':
                    current[env]['deployment_branch_policy'] = {}
                self.assertEqual({'O14-01': mode == 'normal'}, probe.observations({'github': config}, ['O14-01']), mode)

    ##################################################################################################################################################
    # test_monitorメソッド
    # 停止の試験が通常通知を抑止せず、通知失敗を合格にしない。
    ##################################################################################################################################################
    def test_monitor(self):
        with patch('maintenance.health_operations.security_notify') as send:
            self.assertTrue(probe.stopped_monitor({}))
            self.assertIn('試験', send.call_args.args[-1])
            send.side_effect = OSError()
            self.assertEqual({'N04-03': False}, probe.observations({}, ['N04-03']))
            self.assertIsNone(probe.stopped_monitor({'features': {'discord': False}}))
            self.assertEqual(2, send.call_count)
