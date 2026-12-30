######################################################################################################################################################
# ファイル   : test_publication.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import base64
import contextlib
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import apps
from network import cloudflare_initial as cf
from network import publication
from security.ssh_keys import SetupError
from validate.crosscutting.test_validate_settings import valid_settings


######################################################################################################################################################
# PublicationHistoryTestsクラス
# ローカルのGitオブジェクトで取得先と配布先の版を分けて確認する。
######################################################################################################################################################
class PublicationHistoryTests(unittest.TestCase):
    ##################################################################################################################################################
    # interruptメソッド
    # 生成処理から親へ戻らずに終了し、例外処理が動かない中断を再現する。
    ##################################################################################################################################################
    @staticmethod
    def interrupt(root, mode):
        import os
        import orchestrate
        from bootstrap import render_environment as renderer
        from network import external_monitor
        path = publication.MANIFEST.relative_to(publication.ROOT)
        external_monitor.STATE = root / external_monitor.STATE.relative_to(publication.ROOT)
        publication.MANIFEST = root / path
        renderer.ROOT = orchestrate.ROOT = root
        with patch.object(Path, 'home', return_value=root.parent), orchestrate.generated_changes():
            if mode == 'publish':
                publication.set_replicas(1)
                external_monitor.write_intent('open')
            else:
                os.environ['LINUX_SETUP_ORCHESTRATED'] = '1'
                sys.argv = ['render', 'fixture']
                with contextlib.ExitStack() as stack:
                    for name in ('maintenance.homepage_settings.desired', 'maintenance.homepage_resources.write', 'network.public_network.write', 'network.homepage_network.write', 'maintenance.optional_services.apply'):
                        stack.enter_context(patch(name))
                    stack.enter_context(patch.object(renderer, 'load_settings', return_value={}))
                    stack.enter_context(patch.object(renderer, 'FILES', [path.as_posix()]))
                    stack.enter_context(patch.object(renderer, 'desired'))
                    stack.enter_context(patch.object(renderer, 'render', return_value='  replicas: 0\n'))
                    if renderer.main() != 0:
                        raise AssertionError('生成できません')
            os._exit(71)

    ##################################################################################################################################################
    # rebootメソッド
    # 登録後のallで再起動を予約し、同じ入口から承認済みの構築を続ける。
    ##################################################################################################################################################
    def reboot(self, root, git, path):
        import orchestrate
        home = root.parent
        state = home / '.local/state/linux-setup'
        original = orchestrate.command
        steps = []

        ##############################################################################################################################################
        # command 関数
        # 再起動を要求する構築段階だけを模擬する。
        ##############################################################################################################################################
        def command(args, **options):
            if args[0] != 'bash':
                return original(args, **options)
            if Path(args[1]).parts[-2:] == ('bootstrap', 'bootstrap.sh'):
                publication.set_replicas(0)
            if 'timeout' in options and steps.count('registered') == 1:
                (state / 'reboot-requested').touch()
                raise SetupError('reboot')

        ##############################################################################################################################################
        # register 関数
        # 試験用の参照だけを更新する。
        ##############################################################################################################################################
        def register(*args):
            git('update-index', '--', path.as_posix())
            git('update-ref', 'HEAD', git('commit-tree', git('write-tree'), '-p', 'HEAD', '-m', 'rendered'))
            steps.append('registered')

        with patch.object(orchestrate, 'command', side_effect=command), patch.object(orchestrate, 'publish_generated', side_effect=register), patch.object(orchestrate, 'install_resume'), patch.object(orchestrate, 'rook_material'), patch.object(orchestrate, 'privileged') as privileged:
            for code in (75, 0):
                with orchestrate.generated_changes():
                    self.assertEqual(code, orchestrate.run({}, home, state))
                self.assertEqual('', git('status', '--porcelain'))
                self.assertEqual(code == 75, (state / 'reboot-requested').exists())
            self.assertEqual('systemd-run', privileged.call_args_list[0].args[1][0])
            self.assertEqual(2, len(steps))

    ##################################################################################################################################################
    # synchronizeメソッド
    # 通信を模擬し、管理VMを最後に変更のない状態で切り替える。
    ##################################################################################################################################################
    def synchronize(self, root, git, remote):
        from maintenance import sync_repository
        names = ['ubuntu-101', 'ubuntu-201', 'ubuntu-301'] + [f'pve-0{i}' for i in range(1, 7)]
        hosts = [dict(name=name, user='fixture') for name in names]
        revision = (remote + '\trefs/heads/main\n').encode()
        with contextlib.ExitStack() as stack:
            from confirmation.run import confirmation_automatic
            stack.enter_context(patch.object(sync_repository, 'command', return_value=types.SimpleNamespace(stdout=revision)))
            stack.enter_context(patch.object(sync_repository, 'load_hosts', return_value=hosts))
            session = stack.enter_context(patch.object(sync_repository, 'Connection')).return_value
            session.with_key.return_value.returncode = session.with_sudo.return_value.returncode = 0
            stack.enter_context(patch.dict(sys.modules, fcntl=types.SimpleNamespace(LOCK_EX=1, LOCK_NB=2, flock=lambda *args: None)))
            stack.enter_context(patch.object(sys, 'argv', ['sync-repository', '--yes']))
            stack.enter_context(patch.object(sync_repository.socket, 'gethostname', return_value='ubuntu-101'))
            stack.enter_context(patch.object(sync_repository, 'load_settings', return_value={'github': {'owner': 'fixture', 'repo': 'Linux'}}))
            stack.enter_context(patch.object(sync_repository, 'require_controller'))
            stack.enter_context(patch.object(sync_repository, 'configure_diagnostics'))
            from maintenance import change_checks
            stack.enter_context(patch('confirmation.run.confirmation_results.save_latest'))
            stack.enter_context(patch('maintenance.health_operations.security_notify'))
            prepare = stack.enter_context(patch.object(confirmation_automatic, 'prepare', side_effect=lambda *args: dict(status=git('status', '--porcelain'))))
            after = stack.enter_context(patch.object(change_checks, 'refreshed'))
            sync_repository.main()
            self.assertIn('maintenance.recovery_delivery', sync_repository.command.call_args.args[0])
            self.assertEqual(sync_repository.command.call_args.kwargs['timeout'], 21600)
            prepare.assert_called_once()
            after.assert_called_once()
            self.assertEqual('', after.call_args.args[2]['status'])
            self.assertEqual(remote, after.call_args.args[-1])
            self.assertEqual('ubuntu-101', session.with_key.call_args.args[0]['name'])
            self.assertEqual('', git('status', '--porcelain'))
            git('switch', '--detach', '-q', remote)

    ##################################################################################################################################################
    # exerciseメソッド
    # 外部との通信と登録だけを置き換え、作業中の版が変わらないことを確かめる。
    ##################################################################################################################################################
    def exercise(self, mode):
        import os
        import subprocess
        import orchestrate
        from game.minecraft import minecraft_initial
        from network import external_monitor, timed_publication
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            root = Path(temp) / 'repo'
            root.mkdir()
            stack.enter_context(patch.object(Path, 'home', return_value=root.parent))
            path = publication.MANIFEST.relative_to(publication.ROOT)
            intent = external_monitor.STATE.relative_to(publication.ROOT)
            stack.enter_context(patch.dict(os.environ, GIT_AUTHOR_NAME='fixture', GIT_COMMITTER_NAME='fixture', GIT_AUTHOR_EMAIL='test@example.invalid', GIT_COMMITTER_EMAIL='test@example.invalid', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull))

            ##########################################################################################################################################
            # git 関数
            # 試験専用の履歴と参照を作る。
            ##########################################################################################################################################
            def git(*args):
                return subprocess.check_output(['git', *args], cwd=root).decode().strip()

            git('init', '-q', '-b', 'main')
            git('config', 'core.autocrlf', 'false')
            for file, text in [(path, '  replicas: 1\n'), (intent, '{"mode":"open"}\n')]:
                (root / file).parent.mkdir(parents=True, exist_ok=True)
                (root / file).write_bytes(text.encode())
            if mode == 'publish':
                (root / path).write_bytes(b'  replicas: 0\n')
                (root / intent).write_bytes(b'{"mode":"closed"}\n')
            baseline = 'platforms/setup/maintenance/optional-baseline.json'
            (root / baseline).parent.mkdir(parents=True)
            (root / baseline).write_bytes(b'{}')
            git('update-index', '--add', baseline)
            git('update-index', '--add', '--', path.as_posix(), intent.as_posix())
            deployed = git('commit-tree', git('write-tree'), '-m', 'deployed')
            (root / 'incoming').write_bytes(b'not deployed')
            git('update-index', '--add', 'incoming')
            remote = git('commit-tree', git('write-tree'), '-p', deployed, '-m', 'reviewed')
            head = deployed
            if mode == 'fork':
                (root / 'private').write_bytes(b'local')
                git('update-index', '--add', 'private')
                head = git('commit-tree', git('write-tree'), '-p', deployed, '-m', 'local')
            git('update-ref', 'refs/heads/main', head)
            git('read-tree', '--reset', '-u', head)
            git('update-ref', 'refs/remotes/origin/main', remote)
            events = []
            original = publication.command

            ##########################################################################################################################################
            # command 関数
            # 取得と通常の早送り登録をローカルの参照で模擬する。
            ##########################################################################################################################################
            def command(args, **kwargs):
                nonlocal remote
                if 'fetch' in args:
                    events.append('fetch')
                    (root / '.git/FETCH_HEAD').write_bytes((remote + '\n').encode())
                    if mode == 'offline':
                        raise SetupError('offline')
                    return types.SimpleNamespace(stdout=b'')
                if 'push' in args and 'stash' not in args:
                    self.assertEqual('fixture', args[-2])
                    self.assertTrue(args[-1].endswith(':refs/heads/main'))
                    revision = args[-1].split(':')[0]
                    git('merge-base', '--is-ancestor', remote, revision)
                    remote = git('rev-parse', revision)
                    git('update-ref', 'refs/remotes/origin/main', remote)
                    return types.SimpleNamespace(stdout=b'')
                if args[0] == 'python3':
                    return types.SimpleNamespace(stdout=b'')
                return original(args, **kwargs)

            for module in (publication, orchestrate):
                stack.enter_context(patch.object(module, 'ROOT', root))
                stack.enter_context(patch.object(module, 'command', side_effect=command))
            stack.enter_context(patch.object(publication, 'MANIFEST', root / path))
            stack.enter_context(patch.object(external_monitor, 'STATE', root / intent))
            stack.enter_context(patch.object(orchestrate, 'deploy_key'))
            stack.enter_context(patch('security.deploy_transport.transport', return_value=('ssh', 'fixture')))
            stack.enter_context(patch.object(publication, 'game_access', side_effect=lambda *a: events.append('game') or {'session': 'a' * 32}))
            stack.enter_context(patch.object(publication, 'kubectl', side_effect=lambda *a: events.append('tunnel')))

            ##########################################################################################################################################
            # live 関数
            # 同期で指定した停止版と停止後の台数を返す。
            ##########################################################################################################################################
            def live(kind, name, namespace):
                if kind == 'deployment':
                    return dict(spec=dict(replicas=0), status={})
                revision = sync.call_args.kwargs['revision'] if sync.called else deployed
                return dict(metadata=dict(uid='test'), spec=dict(source=dict(targetRevision=revision)), status=dict(sync=dict(status='Synced', revision=revision)))

            stack.enter_context(patch.object(publication, 'resource', side_effect=live))
            stack.enter_context(patch.object(minecraft_initial, 'patch_resource'))
            stack.enter_context(patch.object(publication, 'tunnel_empty', return_value=True))
            sync = stack.enter_context(patch.object(publication, 'sync_revision'))
            finish = stack.enter_context(patch.object(timed_publication, 'finish'))
            settings = dict(github=dict(owner='fixture'))
            if mode == 'reboot':
                return self.reboot(root, git, path)
            if mode in ('build', 'publish', 'edited', 'unrelated', 'staged', 'sync'):
                child = 'import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from validate.network.test_publication import PublicationHistoryTests; PublicationHistoryTests.interrupt(Path(sys.argv[2]), sys.argv[3])'
                result = subprocess.run([sys.executable, '-B', '-c', child, str(Path(__file__).resolve().parents[2]), str(root), mode], cwd=root)
                self.assertEqual(71, result.returncode)
                self.assertIn(path.as_posix(), git('status', '--porcelain'))
                if mode == 'publish':
                    self.assertIn(intent.as_posix(), git('status', '--porcelain'))
                elif mode == 'sync':
                    self.synchronize(root, git, remote)
                    return
                elif mode in ('edited', 'unrelated'):
                    edited = root / (path if mode == 'edited' else 'notes')
                    edited.write_bytes(b'manual')
                    with self.assertRaises(SetupError), orchestrate.generated_changes():
                        self.fail('手作業の変更を取り込みました')
                    self.assertEqual(b'manual', edited.read_bytes())
                    self.assertIn(path.as_posix(), git('status', '--porcelain'))
                    return
                else:
                    if mode == 'staged':
                        git('update-index', '--', path.as_posix())
                    with orchestrate.generated_changes():
                        self.assertEqual('', git('status', '--porcelain'))
                    self.assertEqual('0', git('show', 'stash@{0}:' + path.as_posix()).split()[-1])
                    return
            if mode == 'sealed':
                sealed = root / 'platforms/kubernetes/apps/secrets/fixture.yml'
                sealed.parent.mkdir(parents=True)
                with self.assertRaises(SetupError):
                    with orchestrate.generated_changes():
                        publication.set_replicas(0)
                        sealed.write_bytes(b'fixture')
                        raise SetupError('interrupted')
                self.assertEqual(b'fixture', sealed.read_bytes())
                return
            if mode == 'open':
                with patch.object(apps, 'publication_closed') as check, patch.object(publication, 'preflight', side_effect=SetupError('too late')):
                    with self.assertRaisesRegex(SetupError, 'sync-repository'):
                        publication.publish(settings, root)
                    check.assert_not_called()
                return
            if mode == 'offline':
                with self.assertRaises(SetupError):
                    publication.close(settings, root.parent)
                finish.assert_not_called()
            else:
                publication.close(settings, root.parent)
                finish.assert_called_once()
                pinned = sync.call_args.kwargs['revision']
                git('merge-base', '--is-ancestor', pinned, remote)
                self.assertEqual('0', git('show', pinned + ':' + path.as_posix()).split()[-1])
                self.assertEqual('0', git('show', remote + ':' + path.as_posix()).split()[-1])
                self.assertEqual('closed', json.loads(git('show', remote + ':' + intent.as_posix()))['mode'])
                self.assertNotIn('incoming', git('ls-tree', '--name-only', pinned))
                self.assertIn('incoming', git('ls-tree', '--name-only', remote))
                self.assertNotIn('private', git('ls-tree', '--name-only', remote))
            self.assertEqual(['tunnel', 'game', 'tunnel', 'fetch'], events[:4])
            self.assertEqual('', git('status', '--porcelain'))
            self.assertEqual(head, git('rev-parse', 'HEAD'))
            if mode == 'offline':
                return
            # 同期後の作業ツリーで、生成失敗からの復帰と再公開を確かめる。
            if mode == 'publish':
                self.synchronize(root, git, remote)
            else:
                git('switch', '--detach', '-q', remote)
            orchestrate.require_current()
            with self.assertRaisesRegex(SetupError, 'interrupted'):
                with orchestrate.generated_changes():
                    publication.set_replicas(1)
                    raise SetupError('interrupted')
            self.assertEqual('', git('status', '--porcelain'))
            self.assertEqual('0', (root / path).read_text().split()[-1])
            for gate in ('preflight', 'require_rehearsal', 'require_confirmation', 'wait_public_http'):
                stack.enter_context(patch.object(publication, gate))
            stack.enter_context(patch.object(apps, 'publication_closed'))
            stack.enter_context(patch('network.cloudflare_access.before_open'))
            stack.enter_context(patch('network.cloudflare_access.monitor'))
            stack.enter_context(patch.object(publication.sys.stdin, 'isatty', return_value=True))
            stack.enter_context(patch('builtins.input', return_value='OPEN'))
            stack.enter_context(patch.object(orchestrate, 'publish_generated'))
            stack.enter_context(patch.object(publication, 'SETTINGS', root / 'incoming'))
            with patch.object(publication.calico_pools, 'live') as assigned:
                publication.publish(settings, root.parent)
                assigned.assert_called_once_with(settings, opened=True)
            self.assertEqual('1', (root / path).read_text().split()[-1])
            self.assertEqual('open', json.loads((root / intent).read_bytes())['mode'])

    ##################################################################################################################################################
    # test_build_interruptionメソッド
    # 生成後の強制終了と手作業の変更を区別する。
    ##################################################################################################################################################
    def test_build_interruption(self):
        for mode in ('build', 'staged', 'edited', 'unrelated', 'sealed', 'sync'):
            with self.subTest(mode=mode):
                self.exercise(mode)

    ##################################################################################################################################################
    # test_reboot_resumeメソッド
    # 再起動要求の終了コードと再開時の差分を確かめる。
    ##################################################################################################################################################
    def test_reboot_resume(self):
        self.exercise('reboot')

    ##################################################################################################################################################
    # test_interrupted_publicationメソッド
    # 公開中断後に閉鎖、同期、再公開まで進める。
    ##################################################################################################################################################
    def test_interrupted_publication(self):
        self.exercise('publish')

    ##################################################################################################################################################
    # test_driftメソッド
    # mainの先行と分岐、取得失敗、公開前のずれを再現する。
    ##################################################################################################################################################
    def test_drift(self):
        for mode in ('ahead', 'fork', 'offline', 'open'):
            with self.subTest(mode=mode):
                self.exercise(mode)


######################################################################################################################################################
# CloudflareTestsクラス
# Tunnelの所有権と14のDNSレコードを、外部へ接続せずに検証するテスト。
######################################################################################################################################################
class CloudflareTests(unittest.TestCase):
    ##################################################################################################################################################
    # exerciseメソッド
    # Cloudflareの状態と書込み失敗を模擬し、初回設定と再実行の書込み履歴を返す。
    ##################################################################################################################################################
    def exercise(self, *, foreign=None, fail=None, existing=False):
        from network.homepage_public import settings as public_settings
        settings = public_settings(valid_settings())
        settings['cloudflare']['hostnames'] = {key:key.replace(chr(95), chr(45)) + '.example.invalid' for key in settings['cloudflare']['hostnames']}
        owner = {'aud':'c' * 64, 'team_domain':'fixture.cloudflareaccess.com', 'protected':list(settings['cloudflare']['hostnames'].values())}
        settings['cloudflare']['verified_access'] = owner
        item = settings['cloudflare']
        current = cf.desired(settings) if existing else {}
        records = {name: [{'type': 'CNAME', 'name': name, 'content': item['tunnel_id'] + '.cfargotunnel.com', 'proxied': True}] for name in item['hostnames'].values()} if existing else {}
        writes = []

        ##############################################################################################################################################
        # api 関数
        # APIの読出し結果と書込み先を模擬し、他者の資材や途中失敗を注入する。
        ##############################################################################################################################################
        def api(_settings, path, method='GET', data=None):
            nonlocal current
            if method != 'GET':
                writes.append((path, method, data))
                if fail == method:
                    raise SetupError('synthetic failure')
                if method == 'PUT':
                    current = data['config']
                else:
                    records[data['name']] = [data]
                return {}
            if path.endswith('/connections'):
                return [{}] if foreign == 'connection' else []
            if path.endswith('/configurations'):
                return {'config': {'ingress': [{'hostname': '*.example.invalid', 'service': 'http://private'}]}} if foreign == 'route' else {'config': current}
            if 'dns_records?' in path:
                from urllib.parse import parse_qs, urlsplit
                name = parse_qs(urlsplit(path).query)['name'][0]
                return [{'type': 'A'}] if foreign == 'dns' else records.get(name, [])
            if path.startswith('/zones?'):
                from urllib.parse import parse_qs, urlsplit
                return [{'id': item['zone_id'], 'account': {'id': item['account_id']}, 'status': 'active', 'name': 'example.invalid'}] if parse_qs(urlsplit(path).query)['name']==['example.invalid'] else []
            if path.startswith('/zones/'):
                return {'account': {'id': 'wrong' if foreign == 'account' else item['account_id']}, 'status': 'active', 'name': 'example.invalid'}
            return {'id': item['tunnel_id'], 'config_src': 'cloudflare'}
        secret = {'data': {'CLOUDFLARE_TOKEN': base64.b64encode(settings['app_secrets']['cloudflare']['token'].encode()).decode()}}
        with patch.object(cf, 'public_settings', side_effect=copy.deepcopy), patch.object(cf.cloudflare_access, 'prepare', return_value=owner), patch.object(cf.cloudflare_access, 'verify'), patch.object(cf.cloudflare_access, 'finish'), patch.object(cf, 'api', side_effect=api), patch.object(apps, 'publication_closed'), patch.object(apps, 'resource', return_value=secret):
            if foreign or fail:
                with self.assertRaises(SetupError):
                    cf.prepare(settings)
            else:
                cf.prepare(settings)
                first = len(writes)
                cf.prepare(settings)
                self.assertEqual(first, len(writes))
        return writes

    ##################################################################################################################################################
    # test_initial_four_records_are_verified_and_rerun_does_not_writeメソッド
    # 初回だけTunnelと14件のDNSを書き、同じ状態の再実行は書き込まないことを確かめる。
    ##################################################################################################################################################
    def test_initial_four_records_are_verified_and_rerun_does_not_write(self):
        writes = self.exercise()
        self.assertEqual(['PUT'] + ['POST']*14, [write[1] for write in writes])
        self.assertEqual([], self.exercise(existing=True))

    ##################################################################################################################################################
    # test_foreign_routes_dns_account_or_connectors_block_all_writesメソッド
    # 他の経路・DNS・アカウント・接続が見つかったら、1件も変更しないことを確かめる。
    ##################################################################################################################################################
    def test_foreign_routes_dns_account_or_connectors_block_all_writes(self):
        for reason in ('route', 'dns', 'account', 'connection'):
            with self.subTest(reason=reason):
                self.assertEqual([], self.exercise(foreign=reason))

    ##################################################################################################################################################
    # test_api_failure_stops_remaining_dns_changesメソッド
    # TunnelまたはDNSの書込み失敗後に、残りのDNSを変更しないことを確かめる。
    ##################################################################################################################################################
    def test_api_failure_stops_remaining_dns_changes(self):
        self.assertEqual(['PUT'], [write[1] for write in self.exercise(fail='PUT')])
        self.assertEqual(['PUT', 'POST'], [write[1] for write in self.exercise(fail='POST')])

    ##################################################################################################################################################
    # test_mismatched_connector_token_and_extra_public_route_are_rejectedメソッド
    # 別Tunnelのトークンと、許可していない公開先の追加を設定検査で拒否する。
    ##################################################################################################################################################
    def test_mismatched_connector_token_and_extra_public_route_are_rejected(self):
        settings = valid_settings()
        self.assertEqual([], cf.validate(settings))
        settings['cloudflare']['tunnel_id'] = '22345678-1234-4234-8234-123456789012'
        self.assertIn('app_secrets.cloudflare.token（指定Tunnelのconnector token）', cf.validate(settings))
        settings['cloudflare']['hostnames']['grafana'] = 'admin.example.invalid'
        self.assertTrue(cf.validate(settings))

    ##################################################################################################################################################
    # test_normalization_never_discards_enabled_routes_or_origin_settingsメソッド
    # 有効な追加経路やorigin設定を正規化で消さず、差異として検出できることを確かめる。
    ##################################################################################################################################################
    def test_normalization_never_discards_enabled_routes_or_origin_settings(self):
        self.assertEqual({}, cf.canonical({'originRequest': {}, 'warp-routing': {'enabled': False}}))
        for value in ({'warp-routing': {'enabled': True}}, {'originRequest': {'noTLSVerify': True}}):
            self.assertEqual(value, cf.canonical(value))


######################################################################################################################################################
# PublicationTestsクラス
# 証跡・練習・対話確認・公開境界と、失敗時の閉鎖をモックで検証するテスト。
######################################################################################################################################################
class PublicationTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # Web公開の単体検査では、ゲーム通信を模擬し、監視記録を一時保存先へ向ける。
    ##################################################################################################################################################
    def setUp(self):
        from network import external_monitor
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        patch.object(external_monitor, 'STATE', Path(temporary.name) / 'monitor.json').start()
        self.game = patch.object(publication, 'game_access', return_value={'session': 'a' * 32}).start()
        patch('orchestrate.require_current').start()
        patch('orchestrate.generated_changes').start()
        patch('orchestrate.write_generated', side_effect=lambda outputs: [path.write_bytes(data) for path, data in outputs.items()]).start()
        patch('network.cloudflare_access.before_open').start()
        patch('network.cloudflare_access.monitor').start()
        self.addCleanup(patch.stopall)

    ##################################################################################################################################################
    # test_http_path_and_user_agent_are_service_specificメソッド
    # サービスごとの確認URLを使い、転送の302応答を成功へ変換しないことを確かめる。
    ##################################################################################################################################################
    def test_http_path_and_user_agent_are_service_specific(self):
        response = unittest.mock.MagicMock()
        response.__enter__.return_value.status = 200
        opener = unittest.mock.Mock()
        opener.open.return_value = response
        with patch.object(publication.urllib.request, 'build_opener', return_value=opener):
            for name, (path, status) in publication.HTTP_CHECKS.items():
                self.assertEqual(status, publication.http_status('https://example.invalid', name))
                request = opener.open.call_args.args[0]
                self.assertEqual('https://example.invalid' + path, request.full_url)
                self.assertEqual('Linux-production-readiness/1.0', request.get_header('User-agent'))
        self.assertEqual('/app/', publication.HTTP_CHECKS['navidrome'][0])
        opener.open.side_effect = publication.urllib.error.HTTPError('https://example.invalid', 302, '', {}, None)
        with patch.object(publication.urllib.request, 'build_opener', return_value=opener):
            self.assertEqual(302, publication.http_status('https://example.invalid', 'navidrome'))

    ##################################################################################################################################################
    # test_music_disabledメソッド
    # 音楽を外した公開と監視でも、ほかの宛先の欠落を拒否することを確かめる。
    ##################################################################################################################################################
    def test_music_disabled(self):
        from network import cloudflare_initial, external_monitor, homepage_public
        settings = homepage_public.settings(valid_settings())
        settings['features'] = {'smb': False}
        item = settings['cloudflare']
        item['verified_access'] = {'team_domain': 'team.invalid', 'aud': 'test'}
        routes = cloudflare_initial.desired(settings)['ingress']
        self.assertEqual(14, len(routes))
        self.assertNotIn(item['hostnames']['navidrome'], [row.get('hostname') for row in routes])
        with patch.object(publication, 'http_status', return_value=200) as check:
            publication.wait_public_http(settings, timeout=8)
            self.assertEqual({'homepage', 'bluemap1', 'bluemap2'}, {call.args[1] for call in check.call_args_list})
        from confirmation.external import confirmation_external as external
        targets = [('test', 'fixture', port) for port in (8082, 8100, 8100, 443, 9093, 80, 9090, 80, 25565, 25575, 25575)]
        settings['network']['mariadb_cluster_ip'] = '192.0.2.4'
        with patch.object(publication, 'boundary_services', return_value=targets), patch('core.operations_runtime.Remote') as remote, patch.object(external, 'web_listener', return_value=True) as web, patch.object(external, 'listening', return_value=True) as tcp:
            remote.return_value.hosts = {}
            external.internal_controls(settings, None)
            self.assertEqual([443, 9093, 80, 9090, 80, 9002], [call.args[2] for call in web.call_args_list])
            self.assertEqual([25575, 25575, 3306], [call.args[2] for call in tcp.call_args_list])
        urls = {name: 'https://' + name + '.invalid/' for name in ('homepage', 'bluemap1', 'bluemap2')}
        with patch.object(external_monitor, 'expectations', return_value=True), patch.object(external_monitor, 'probe', return_value=True) as probe:
            self.assertEqual([], external_monitor.check({}, urls))
            self.assertEqual(3, probe.call_count)
            for bad in (list(urls.values()), dict(urls, bluemap1=urls['homepage']), {'homepage': urls['homepage']}):
                with self.assertRaises(ValueError):
                    external_monitor.check({}, bad)

    ##################################################################################################################################################
    # test_public_check_retries_then_expires_without_printing_addressメソッド
    # HTTP失敗の再試行と時間切れを検証し、公開先の値が出力されないことを確かめる。
    ##################################################################################################################################################
    def test_public_check_retries_then_expires_without_printing_address(self):
        import io
        for statuses, good in (([503]*4 + [200]*4, True), ([503]*8, False)):
            output = io.StringIO()
            with patch.object(publication, 'http_status', side_effect=statuses) as check, patch.object(publication.time, 'monotonic', side_effect=[0, 1, 1, 9]), patch.object(publication.time, 'sleep'), contextlib.redirect_stdout(output):
                if good:
                    publication.wait_public_http(valid_settings(), timeout=8)
                else:
                    with self.assertRaises(SetupError):
                        publication.wait_public_http(valid_settings(), timeout=8)
                self.assertEqual(8, check.call_count)
            self.assertIn('503', output.getvalue())
            self.assertNotIn('example.invalid', output.getvalue())

    ##################################################################################################################################################
    # test_sync_waits_for_exact_commit_and_rejects_failureメソッド
    # 別commitのSyncedを成功とせず、指定commitの成功または失敗を待つことを確かめる。
    ##################################################################################################################################################
    def test_sync_waits_for_exact_commit_and_rejects_failure(self):
        from game.minecraft import minecraft_initial
        revision = 'a'*40
        for final, good in (
            ({'sync': {'status': 'Synced', 'revision': revision}, 'operationState': {'phase': 'Succeeded'}}, True),
            ({'operationState': {'phase': 'Failed', 'syncResult': {'revision': revision}}}, False)
        ):
            statuses = [{}, {'status': {'sync': {'status': 'Synced', 'revision': 'b'*40}}}, {'status': final}]
            with patch.object(publication, 'command', return_value=types.SimpleNamespace(stdout=revision.encode())), patch.object(publication, 'resource', side_effect=statuses), patch.object(minecraft_initial, 'patch_resource') as patcher, patch.object(publication.time, 'sleep') as sleep:
                if good:
                    self.assertEqual(revision, publication.sync_revision())
                else:
                    with self.assertRaises(SetupError):
                        publication.sync_revision()
                self.assertEqual(1, sleep.call_count)
                self.assertEqual(revision, patcher.call_args.args[-1]['operation']['sync']['revision'])

    ##################################################################################################################################################
    # test_close_retry_restores_first_automated_settingsメソッド
    # 閉鎖の途中でGit反映に失敗しても、再実行で最初の自動同期設定に戻すことを確かめる。
    ##################################################################################################################################################
    def test_close_retry_restores_first_automated_settings(self):
        from game.minecraft import minecraft_initial
        import orchestrate
        original = {'prune': True, 'selfHeal': True}
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            home = Path(temp)
            stack.enter_context(patch.object(publication, 'resource', side_effect=[{'metadata': {'uid': 'fixture'}, 'spec': {'syncPolicy': {'automated': original}}}, {'metadata': {'uid': 'fixture'}, 'spec': {}}, dict(metadata=dict(uid='fixture'), spec=dict(source=dict(targetRevision='a' * 40)), status=dict(sync=dict(status='Synced', revision='a' * 40))), dict(spec=dict(replicas=0), status={})]))
            stack.enter_context(patch.object(publication, 'kubectl'))
            stack.enter_context(patch.object(publication, 'set_replicas'))
            stack.enter_context(patch.object(publication, 'tunnel_empty', return_value=True))
            stack.enter_context(patch.object(publication, 'sync_revision'))
            stack.enter_context(patch.object(publication, 'register_stop', side_effect=[SetupError('fixture'), 'a' * 40]))
            patcher = stack.enter_context(patch.object(minecraft_initial, 'patch_resource'))
            with self.assertRaises(SetupError):
                publication.close({}, home)
            publication.close({}, home)
            self.assertEqual(original, patcher.call_args.args[-1]['spec']['syncPolicy']['automated'])
            self.assertFalse((home / '.local/state/linux-setup/cloudflare-close.json').exists())

    ##################################################################################################################################################
    # test_rehearsal_only_writes_private_previewメソッド
    # 練習では検査と非公開の差分保存だけを行い、元のreplicasとGitを変えないことを確かめる。
    ##################################################################################################################################################
    def test_rehearsal_only_writes_private_preview(self):
        import orchestrate
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            path = Path(temp) / 'fixture.yml'
            path.write_text('spec:\n  replicas: 0\n')
            stack.enter_context(patch.object(publication, 'ROOT', Path(temp)))
            stack.enter_context(patch.object(publication, 'MANIFEST', path))
            stack.enter_context(patch.object(publication, 'SETTINGS', path))
            check = stack.enter_context(patch.object(publication, 'preflight'))
            closed = stack.enter_context(patch.object(apps, 'publication_closed'))
            publish = stack.enter_context(patch.object(orchestrate, 'publish_generated'))
            stack.enter_context(contextlib.redirect_stdout(__import__('io').StringIO()))
            publication.rehearse({}, Path(temp))
            check.assert_called_once_with({}, Path(temp))
            self.assertEqual(2, closed.call_count)
            publish.assert_not_called()
            self.assertEqual('spec:\n  replicas: 0\n', path.read_text())
            self.assertIn('+  replicas: 1', (Path(temp) / 'publish-preview.patch').read_text())

    ##################################################################################################################################################
    # test_current_settings_apps_and_restore_evidence_are_requiredメソッド
    # 初期設定・復元の各記録の欠落と設定の変更を個別に検出する。
    ##################################################################################################################################################
    def test_current_settings_apps_and_restore_evidence_are_required(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            setting = state / 'fixture.yml'
            setting.write_bytes(b'fixture')
            with patch.object(publication, 'SETTINGS', setting):
                with self.assertRaises(SetupError): publication.evidence({}, state)
                value = {'settings_sha256': hashlib.sha256(b'fixture').hexdigest()}
                for name in ('apps-ready', 'restore-verified.json'):
                    (state / name).write_text(json.dumps(value))
                publication.evidence({}, state)
                for name in ('apps-ready', 'restore-verified.json'):
                    record = state / name
                    saved = record.read_bytes()
                    record.unlink()
                    with self.assertRaises(SetupError): publication.evidence({}, state)
                    record.write_text(json.dumps({'settings_sha256': 'stale'}), encoding='utf-8')
                    with self.assertRaises(SetupError): publication.evidence({}, state)
                    record.write_bytes(saved)
                setting.write_bytes(b'changed')
                with self.assertRaises(SetupError):
                    publication.evidence({}, state)

    ##################################################################################################################################################
    # test_rehearsal_identity_changes_and_failure_invalidates_recordメソッド
    # 設定またはmanifestが変わると練習を無効とし、再練習の失敗でも古い記録を残さないことを確かめる。
    ##################################################################################################################################################
    def test_rehearsal_identity_changes_and_failure_invalidates_record(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state = Path(temp)
            settings = state / 'settings.yml'
            manifest = state / 'manifest.yml'
            settings.write_bytes(b'fixture')
            manifest.write_bytes(b'spec:\n  replicas: 0\n')
            stack.enter_context(patch.object(publication, 'SETTINGS', settings))
            stack.enter_context(patch.object(publication, 'MANIFEST', manifest))
            with self.assertRaises(SetupError): publication.require_rehearsal(state)
            record = state / 'publish-rehearsed.json'
            record.write_text(json.dumps(publication.rehearsal_identity()), encoding='utf-8')
            publication.require_rehearsal(state)
            for path in (settings, manifest):
                original = path.read_bytes()
                path.write_bytes(original + b'changed')
                with self.assertRaises(SetupError): publication.require_rehearsal(state)
                path.write_bytes(original)
            stack.enter_context(patch.object(apps, 'publication_closed', side_effect=SetupError('fixture')))
            with self.assertRaises(SetupError): publication.rehearse({}, state)
            self.assertFalse(record.exists())

    ##################################################################################################################################################
    # test_every_preflight_gate_and_dialogue_blocks_publicationメソッド
    # 各公開条件の失敗・非対話実行・確認拒否を注入し、replicas変更とGit反映を防ぐ。
    ##################################################################################################################################################
    def test_every_preflight_gate_and_dialogue_blocks_publication(self):
        from game.minecraft import minecraft_initial
        import orchestrate
        gates = ('verify_node_boundary', 'verify_security', 'evidence', 'verify_cluster', 'homepage', 'navidrome', 'grafana', 'prepare', 'boundary', 'internal_http')
        for failure in (*gates, 'runtime', 'closed', 'rehearsal', 'confirmation', 'noninteractive', 'declined'):
            with self.subTest(failure=failure), contextlib.ExitStack() as stack:
                for gate in gates:
                    stack.enter_context(patch.object(publication, gate, side_effect=SetupError('fixture') if failure==gate else None))
                stack.enter_context(patch.object(minecraft_initial, 'verify_runtime', side_effect=SetupError('fixture') if failure=='runtime' else None))
                stack.enter_context(patch.object(apps, 'publication_closed', side_effect=SetupError('fixture') if failure=='closed' else None))
                stack.enter_context(patch.object(publication, 'require_rehearsal', side_effect=SetupError('fixture') if failure=='rehearsal' else None))
                stack.enter_context(patch.object(publication, 'require_confirmation', side_effect=SetupError('fixture') if failure=='confirmation' else None))
                stack.enter_context(patch.object(publication.sys.stdin, 'isatty', return_value=failure!='noninteractive'))
                stack.enter_context(patch('builtins.input', return_value='NO' if failure=='declined' else 'OPEN'))
                scale = stack.enter_context(patch.object(publication, 'set_replicas'))
                push = stack.enter_context(patch.object(orchestrate, 'publish_generated'))
                with self.assertRaises(SetupError): publication.publish({}, Path('.'))
                scale.assert_not_called()
                push.assert_not_called()

    ##################################################################################################################################################
    # test_success_requires_dialogue_and_keeps_initial_manifest_closedメソッド
    # 資材の初期replicasが0であり、確認入力後だけ1への変更と完了記録を行うことを確かめる。
    ##################################################################################################################################################
    def test_success_requires_dialogue_and_keeps_initial_manifest_closed(self):
        import orchestrate
        import yaml
        deployment = yaml.safe_load(publication.MANIFEST.read_text(encoding='utf-8'))
        self.assertEqual(0, deployment['spec']['replicas'])
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(publication.calico_pools, 'live'))
            for name in ('preflight', 'require_rehearsal', 'require_confirmation', 'sync_revision', 'kubectl', 'wait_public_http'):
                stack.enter_context(patch.object(publication, name))
            stack.enter_context(patch.object(apps, 'publication_closed'))
            stack.enter_context(patch.object(orchestrate, 'publish_generated'))
            stack.enter_context(patch.object(publication.sys.stdin, 'isatty', return_value=True))
            confirm = stack.enter_context(patch('builtins.input', return_value='OPEN'))
            scale = stack.enter_context(patch.object(publication, 'set_replicas'))
            settings_file = Path(temp) / 'synthetic-settings.yml'
            settings_file.write_bytes(b'fixture: true\n')
            stack.enter_context(patch.object(publication, 'SETTINGS', settings_file))
            publication.publish({}, Path(temp))
            confirm.assert_called_once()
            scale.assert_called_once_with(1)
            self.assertTrue((Path(temp) / 'published').is_file())
            self.assertEqual(
                json.loads((Path(temp) / 'production-published.json').read_text())['settings_sha256'],
                publication.hashlib.sha256(settings_file.read_bytes()).hexdigest(),
            )
            from confirmation.external import confirmation_external as external
            stack.enter_context(patch.object(publication, 'load_settings', return_value={}))
            stack.enter_context(patch.object(external, 'validate_access'))
            stack.enter_context(patch('confirmation.external.confirmation_external_repository.preflight'))
            stack.enter_context(patch('game.minecraft.bedrock_address.addresses', return_value=['lan', '192.0.2.5:19132']))
            hosted = stack.enter_context(patch.object(external, 'hosted_run'))
            close = stack.enter_context(patch.object(publication, 'close'))
            for response in ('NG', '未確認', 'OK'):
                hosted.return_value = {'W08-03': response}
                if response == 'OK':
                    publication.publish({}, Path(temp), external_access=Path('fixture'))
                    self.game.assert_called_with({}, 'opened')
                else:
                    with self.assertRaisesRegex(SetupError, '転送3件'):
                        publication.publish({}, Path(temp), external_access=Path('fixture'))
                plan = hosted.call_args.args[1]
                self.assertEqual(plan['game'], '192.0.2.5')
                self.assertFalse(plan['full'])
            self.assertEqual(close.call_count, 2)
            self.assertTrue((Path(temp) / 'published').is_file())
            self.assertEqual(
                json.loads((Path(temp) / 'production-published.json').read_text())['settings_sha256'],
                publication.hashlib.sha256(settings_file.read_bytes()).hexdigest(),
            )

    ##################################################################################################################################################
    # test_stopped_management_service_does_not_count_as_network_denialメソッド
    # 停止中の管理サービスを遮断成功と誤認せず、検査Podを操作する前に拒否することを確かめる。
    ##################################################################################################################################################
    def test_stopped_management_service_does_not_count_as_network_denial(self):
        settings = valid_settings()
        settings['network']['service_ips'].update({key: '192.0.2.1' for key in ('homepage', 'minecraft_server1', 'minecraft_server2', 'navidrome', 'grafana', 'prometheus', 'alertmanager', 'phpmyadmin', 'minecraft_proxy')})
        deployment = {'spec': {'template': {'spec': {'initContainers': [{'image': 'alpine/k8s@sha256:' + 'a'*64}]}}}}
        with patch.object(publication, 'boundary_services', return_value=[('homepage', 'homepage-service', 8082)]), patch.object(publication, 'forward', return_value=contextlib.nullcontext('http://127.0.0.1:18080')), patch.object(publication, 'resource', return_value=deployment), patch.object(publication.socket, 'create_connection', side_effect=OSError()), patch.object(publication, 'kubectl') as commands, self.assertRaises(SetupError):
            publication.boundary(settings)
        commands.assert_not_called()

    ##################################################################################################################################################
    # test_failure_after_start_closes_connectorメソッド
    # 公開を開いた後の失敗で、Tunnelの閉鎖処理を必ず呼ぶことを確かめる。
    ##################################################################################################################################################
    def test_failure_after_start_closes_connector(self):
        from game.minecraft import minecraft_initial
        import orchestrate
        with contextlib.ExitStack() as stack:
            for name in ('preflight', 'sync_revision', 'set_replicas'):
                stack.enter_context(patch.object(publication, name))
            stack.enter_context(patch.object(minecraft_initial, 'verify_runtime'))
            stack.enter_context(patch.object(orchestrate, 'publish_generated'))
            stack.enter_context(patch.object(publication, 'kubectl', side_effect=SetupError('fixture failure')))
            stack.enter_context(patch.object(apps, 'publication_closed'))
            stack.enter_context(patch.object(publication, 'require_rehearsal'))
            stack.enter_context(patch.object(publication, 'require_confirmation'))
            stack.enter_context(patch.object(publication.sys.stdin, 'isatty', return_value=True))
            stack.enter_context(patch('builtins.input', return_value='OPEN'))
            close = stack.enter_context(patch.object(publication, 'close'))
            with self.assertRaises(SetupError):
                publication.publish(valid_settings(), Path('.'))
            close.assert_called_once()

    ##################################################################################################################################################
    # test_game_failure_still_closes_webメソッド
    # ゲームの外部通信を閉じられなくても、Webを閉じた上で失敗として返す。
    ##################################################################################################################################################
    def test_game_failure_still_closes_web(self):
        import orchestrate
        from game.minecraft import minecraft_initial
        with tempfile.TemporaryDirectory() as temporary, contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(publication, 'game_access', side_effect=SetupError('fixture')))
            stack.enter_context(patch.object(publication, 'resource', side_effect=[{'metadata': {'uid': 'fixture'}, 'spec': {'syncPolicy': {'automated': {}}}}, dict(metadata=dict(uid='fixture'), spec=dict(source=dict(targetRevision='revision')), status=dict(sync=dict(status='Synced', revision='revision'))), dict(spec=dict(replicas=0), status={})]))
            stack.enter_context(patch.object(minecraft_initial, 'patch_resource'))
            scale = stack.enter_context(patch.object(publication, 'kubectl'))
            manifest = stack.enter_context(patch.object(publication, 'set_replicas'))
            push = stack.enter_context(patch.object(publication, 'register_stop', return_value='revision'))
            stack.enter_context(patch.object(publication, 'tunnel_empty', return_value=True))
            stack.enter_context(patch.object(publication, 'sync_revision'))
            saved = stack.enter_context(patch('confirmation.run.confirmation_capture.finish'))
            with self.assertRaises(SetupError):
                publication.close({}, Path(temporary))
            facts = saved.call_args.args[-1]
            self.assertEqual(1, facts['ordinary_closures'])
            self.assertLessEqual(facts['requested'], facts['game_end'])
            self.assertLessEqual(facts['game_end'], facts['tunnel_end'])
            self.assertEqual(scale.call_count, 2)
            for call in scale.call_args_list:
                self.assertEqual(call.args, ('-n', 'cloudflare', 'scale', 'deployment/cloudflare', '--replicas=0'))
            manifest.assert_not_called()
            push.assert_called_once()

    ##################################################################################################################################################
    # test_game_open_failure_invokes_both_closuresメソッド
    # Webが開いた後でゲームの公開に失敗したら、共通の停止入口を呼ぶ。
    ##################################################################################################################################################
    def test_game_open_failure_invokes_both_closures(self):
        import orchestrate
        with tempfile.TemporaryDirectory() as temporary, contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(publication.calico_pools, 'live'))
            for name in ('preflight', 'require_rehearsal', 'require_confirmation', 'set_replicas', 'sync_revision', 'kubectl', 'wait_public_http'):
                stack.enter_context(patch.object(publication, name))
            stack.enter_context(patch.object(apps, 'publication_closed'))
            stack.enter_context(patch.object(orchestrate, 'publish_generated'))
            stack.enter_context(patch.object(publication.sys.stdin, 'isatty', return_value=True))
            stack.enter_context(patch('builtins.input', return_value='OPEN'))
            game_access = stack.enter_context(patch.object(publication, 'game_access', side_effect=SetupError('fixture')))
            close = stack.enter_context(patch.object(publication, 'close'))
            with self.assertRaises(SetupError):
                publication.publish({}, Path(temporary))
            game_access.assert_called_once_with({}, 'open')
            close.assert_called_once()
            self.assertFalse((Path(temporary) / 'published').exists())
            close.side_effect = TimeoutError()
            with patch.object(publication, 'notify_failure') as emergency, patch('builtins.print', side_effect=[None, BrokenPipeError()]):
                with self.assertRaises(SetupError):
                    publication.publish({}, Path(temporary))
                emergency.assert_called_once()

    ##################################################################################################################################################
    # test_automatic_confirmation_cannot_be_replaced_by_manual_passメソッド
    # 手入力のPASS、項目不足、未確認、設定変更がある場合は公開しない。
    ##################################################################################################################################################
    def test_automatic_confirmation_cannot_be_replaced_by_manual_pass(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(publication, 'rehearsal_identity', return_value={'fixture': 'current'}):
            state = Path(temporary)
            record = state / 'confirmation-ready.json'
            with self.assertRaises(SetupError):
                publication.require_confirmation(state, {'features': {'cloudflare': False, 'discord': False}})
            from confirmation.run.confirmation_suite import SCREEN_RECORDS, catalog, identity
            valid = {
                'schema': 1, 'identity': identity(), 'cleanup': True,
                'items': {item['id']: {'status': 'OK', 'action': 'human-screen' if item['id'] in SCREEN_RECORDS else 'command', 'reason': '', 'phase': item['phase']} for item in catalog()},
                'approved_unknown': []
            }
            publication.private_write(record, json.dumps(valid))
            original_stat = Path.stat

            ##########################################################################################################################################
            # owner_stat 関数
            # Windowsでも、この検査だけはサーバーの所有者限定モードを模擬する。
            ##########################################################################################################################################
            def owner_stat(path, *args, **kwargs):
                import os
                info = original_stat(path, *args, **kwargs)
                if path == record or path.name == 'confirmation-external-' + 'a' * 32 + '.json':
                    fields = list(info)
                    fields[0] &= ~0o077
                    return os.stat_result(fields)
                return info
            permission = patch.object(Path, 'stat', new=owner_stat)
            permission.start()
            self.addCleanup(permission.stop)
            from confirmation.run.confirmation_suite import permit
            pending = dict(valid, items=dict(valid['items']))
            pending['items'].update({key: dict(status='未実施') for key in SCREEN_RECORDS})
            self.assertTrue(permit(pending, valid['identity'], list(SCREEN_RECORDS), timed=True))
            with self.assertRaises(SetupError):
                permit(pending, valid['identity'], list(SCREEN_RECORDS))
            with self.assertRaises(SetupError):
                permit(pending, valid['identity'], [], timed=True)
            publication.require_confirmation(state, {'features': {'cloudflare': False, 'discord': False}})
            import os
            temporary_record = state / ('confirmation-external-' + 'a' * 32 + '.json')
            with patch.dict(os.environ, {'LINUX_EXTERNAL_APPROVAL': 'a' * 32}):
                record.replace(temporary_record)
                for _ in range(2):
                    publication.require_confirmation(state, {}, timed=True)
                with self.assertRaises(SetupError):
                    publication.require_confirmation(state, {})
                temporary_record.replace(record)
                with self.assertRaises(SetupError):
                    publication.require_confirmation(state, {}, timed=True)
            for missing in ('W07-01', 'N02'):
                omitted = dict(valid, items={key: value for key, value in valid['items'].items() if key != missing})
                publication.private_write(record, json.dumps(omitted))
                with self.subTest(missing=missing), self.assertRaises(SetupError):
                    publication.require_confirmation(state, {})
            key = next(iter(valid['items']))
            changes = (
                {'items': dict(valid['items'], **{key: {'status': 'PASS', 'reason': ''}})},
                {'items': {}},
                {'items': dict(valid['items'], **{key: {'status': '未確認', 'reason': '未実施'}})},
                {'identity': {'fixture': 'old'}}
            )
            for change in changes:
                publication.private_write(record, json.dumps(dict(valid, **change)))
                with self.subTest(change=change), self.assertRaises(SetupError):
                    publication.require_confirmation(state, {'features': {'cloudflare': False, 'discord': False}})

    ##################################################################################################################################################
    # test_tunnel_waitメソッド
    # 停止登録と並行し、同期失敗とPod・接続の残りを独立して検出する。
    ##################################################################################################################################################
    def test_tunnel_wait(self):
        import threading
        from game.minecraft import minecraft_initial
        for mode in ('ok', 'pod', 'connection', 'timeout', 'sync', 'both'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
                home = Path(temp)
                registered = threading.Event()
                syncing = threading.Event()
                stack.enter_context(patch.object(publication, 'resource', side_effect=[{'metadata': {'uid': 'id'}, 'spec': {}}, dict(metadata=dict(uid='id'), spec=dict(source=dict(targetRevision='revision')), status=dict(sync=dict(status='Synced', revision='revision'))), dict(spec=dict(replicas=0), status={})]))
                stack.enter_context(patch.object(publication, 'kubectl'))
                stack.enter_context(patch.object(minecraft_initial, 'patch_resource'))
                stack.enter_context(patch.object(publication, 'register_stop', side_effect=lambda *args: registered.set() or 'revision'))

                ######################################################################################################################################
                # synchronize 関数
                # 模擬時計が同期の開始前に期限を越えないようにする。
                ######################################################################################################################################
                def synchronize(**options):
                    syncing.set()
                    if mode in ('sync', 'both'):
                        raise SetupError('private')

                sync = stack.enter_context(patch.object(publication, 'sync_revision', side_effect=synchronize))
                pods = [{'metadata': {'deletionTimestamp': 'pending'}}] if mode == 'pod' else []
                stack.enter_context(patch.object(publication, 'command', return_value=types.SimpleNamespace(stdout=json.dumps(dict(items=pods)))))
                stack.enter_context(patch.object(cf, 'validate', return_value=[]))
                connections = stack.enter_context(patch.object(cf, 'api'))
                connections.side_effect = lambda *a, **kw: [{}] if not registered.wait(1) or mode in ('connection', 'both') else []
                if mode == 'timeout':
                    connections.side_effect = TimeoutError()
                clock = stack.enter_context(patch.object(publication, 'time'))
                clock.monotonic.return_value = 0
                clock.sleep.side_effect = lambda duration: syncing.wait(2) and setattr(clock.monotonic, 'return_value', clock.monotonic() + duration)
                notice = stack.enter_context(patch('builtins.print'))
                token = base64.b64encode(b'{"a":"account","t":"id"}')
                settings = dict(app_secrets=dict(cloudflare=dict(token=token)))
                if mode == 'ok':
                    publication.close_tunnel(settings, home, 8)
                else:
                    with self.assertRaises(publication.TunnelStopError) as stopped:
                        publication.close_tunnel(settings, home, 8)
                    notice.assert_not_called()
                    self.assertTrue((home / '.local/state/linux-setup/cloudflare-close.json').exists())
                    self.assertEqual('同期' in str(stopped.exception), mode in ('sync', 'both'))
                    self.assertEqual('消滅' in str(stopped.exception), mode != 'sync')
                    self.assertNotIn('private', str(stopped.exception))
                sync.assert_called_once()
                self.assertLessEqual(clock.monotonic(), 8)

    ##################################################################################################################################################
    # test_timed_stopメソッド
    # 時限の停止失敗でもゲームを先に閉じ、緊急停止と通知へ進む。
    ##################################################################################################################################################
    def test_timed_stop(self):
        from game.minecraft import minecraft_initial
        from unittest.mock import Mock
        events = []
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        state = home / '.local/state/linux-setup'
        state.mkdir(parents=True)
        (state / 'publication-test.json').write_text('{"run":"timed"}')
        (state / 'cluster-uid').write_text('id')
        token = base64.b64encode(b'{"a":"account","t":"id"}')
        self.enterContext(patch.object(cf, 'validate', return_value=[]))
        self.enterContext(patch.object(cf, 'api', return_value=dict(id='id', config_src='cloudflare')))
        self.enterContext(patch.object(Path, 'home', return_value=home))
        self.enterContext(patch.dict(sys.modules, fcntl=Mock(LOCK_EX=2, LOCK_NB=4)))
        self.enterContext(patch.object(sys, 'argv', ['publication.py', 'unpublish']))
        self.enterContext(patch.object(publication, 'load_settings', return_value=dict(app_secrets=dict(cloudflare=dict(token=token)))))
        for name in ('require_controller', 'configure_diagnostics', 'verify_cluster'):
            self.enterContext(patch.object(publication, name))
        self.enterContext(patch.object(minecraft_initial, 'patch_resource'))
        self.enterContext(patch.object(publication, 'resource', return_value={'metadata': {'uid': 'id'}, 'spec': {}}))
        self.enterContext(patch.object(publication, 'game_access', side_effect=lambda *args: events.append('game')))
        self.enterContext(patch.object(publication, 'kubectl', side_effect=lambda *args: events.append('scale')))
        self.enterContext(patch.object(publication, 'register_stop', return_value='revision'))
        self.enterContext(patch.object(publication, 'sync_revision'))
        self.enterContext(patch('core.operations_runtime.Remote'))
        self.enterContext(patch('builtins.print'))
        notify = self.enterContext(patch('maintenance.health_operations.security_notify'))
        wait = self.enterContext(patch.object(publication, 'wait_tunnel', side_effect=lambda settings, limit, done: events.append('check')))
        with self.assertRaisesRegex(SetupError, 'unpublish'):
            publication.main()
        self.assertEqual(['scale', 'game', 'scale', 'check', 'scale', 'game', 'scale', 'check'], events)
        self.assertEqual(wait.call_count, 2)
        notify.assert_called_once()
        self.assertTrue((state / 'publication-test.json').exists())
        self.assertTrue((state / 'cloudflare-close.json').exists())
        self.assertIn('時限公開', notify.call_args.args[-1])
        (state / 'publication-test.json').unlink()
        with self.assertRaisesRegex(SetupError, 'unpublish'):
            publication.main()
        self.assertIn('通常公開', notify.call_args.args[-1])
        self.assertNotIn('外部試験', notify.call_args.args[-1])

    ##################################################################################################################################################
    # test_stop_deadlinesメソッド
    # 接続一覧への遅い反映と同期の上限を別々に確かめる。
    ##################################################################################################################################################
    def test_stop_deadlines(self):
        from game.minecraft import minecraft_initial
        for ordinary, elapsed, success in [(True, 150, True), (False, 91, False), (False, 80, True), (True, 601, False), (True, 636, False)]:
            with self.subTest(ordinary=ordinary, elapsed=elapsed), tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
                clock = stack.enter_context(patch.object(publication, 'time'))
                clock.monotonic.return_value = 0
                clock.sleep.side_effect = lambda seconds: setattr(clock.monotonic, 'return_value', clock.monotonic() + seconds)
                stack.enter_context(patch.object(publication, 'resource', side_effect=[{'metadata': {'uid': 'id'}, 'spec': {}}, dict(metadata=dict(uid='id'), spec=dict(source=dict(targetRevision='revision')), status=dict(sync=dict(status='Synced', revision='revision'))), dict(spec=dict(replicas=0), status={})]))
                stack.enter_context(patch.object(publication, 'kubectl'))
                stack.enter_context(patch.object(minecraft_initial, 'patch_resource'))
                stack.enter_context(patch.object(publication, 'register_stop', return_value='revision'))
                probe = stack.enter_context(patch.object(publication, 'tunnel_empty', side_effect=lambda settings: clock.monotonic() >= 35))
                worker = stack.enter_context(patch('threading.Thread'))
                worker.return_value.start.side_effect = lambda: publication.wait_tunnel(*worker.call_args.kwargs['args'])
                sync = stack.enter_context(patch.object(publication, 'sync_revision', side_effect=lambda **kw: setattr(clock.monotonic, 'return_value', elapsed)))
                with contextlib.nullcontext() if success else self.assertRaises(SetupError):
                    publication.close_tunnel({}, Path(temp), 600 if ordinary else 90)
                self.assertEqual(36 + int(success), probe.call_count)
                self.assertEqual(565 if ordinary else 55, sync.call_args.kwargs['timeout'])

    ##################################################################################################################################################
    # test_reconnectedメソッド
    # 自動同期を戻した後の再接続や停止版の違いを検出する。
    ##################################################################################################################################################
    def test_reconnected(self):
        for field in ('connection', 'uid', 'revision', 'spec', 'status'):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
                home = Path(folder)
                app = dict(metadata=dict(uid='id'), spec=dict(source=dict(targetRevision='revision')), status=dict(sync=dict(status='Synced', revision='revision')))
                after = copy.deepcopy(app)
                deployment = dict(spec=dict(replicas=0), status=dict(replicas=0))
                if field in deployment:
                    deployment[field]['replicas'] = 1
                if field == 'uid':
                    after['metadata']['uid'] = 'other'
                if field == 'revision':
                    after['status']['sync']['revision'] = 'other'
                stack.enter_context(patch.object(publication, 'resource', side_effect=[app, after, deployment]))
                stack.enter_context(patch.object(publication, 'kubectl'))
                stack.enter_context(patch('game.minecraft.minecraft_initial.patch_resource'))
                stack.enter_context(patch.object(publication, 'register_stop', return_value='revision'))
                stack.enter_context(patch.object(publication, 'sync_revision'))
                probe = stack.enter_context(patch.object(publication, 'tunnel_empty', side_effect=[True, field != 'connection']))
                finish = stack.enter_context(patch('network.timed_publication.finish'))
                with self.assertRaises(SetupError):
                    publication.close({}, home)
                finish.assert_not_called()
                self.assertTrue((home / '.local/state/linux-setup/cloudflare-close.json').exists())
                if field == 'connection':
                    self.assertEqual(probe.call_count, 2)

    ##################################################################################################################################################
    # stop_clockメソッド
    # 通常・時限の停止と緊急遮断で同じ時計を使い、再試行の待ち時間だけ進める。
    ##################################################################################################################################################
    def stop_clock(self, stack):
        from confirmation.external import confirmation_external
        clock = stack.enter_context(patch.object(publication, 'time'))
        stack.enter_context(patch.object(confirmation_external, 'time', clock))
        clock.monotonic.return_value = 0
        clock.time = clock.monotonic
        clock.sleep.side_effect = lambda seconds: setattr(clock.monotonic, 'return_value', clock.monotonic() + seconds)

    ##################################################################################################################################################
    # test_stop_preflightメソッド
    # 記録失敗や準備不足でも所有を確認した対象だけを遮断する。
    ##################################################################################################################################################
    def test_stop_preflight(self):
        from unittest.mock import Mock
        for mode in ('write', 'verify', 'other', 'registration', 'busy', 'offline', 'api'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
                self.stop_clock(stack)
                home = Path(folder)
                state = home / '.local/state/linux-setup'
                state.mkdir(parents=True)
                (state / 'cluster-uid').write_text('id')
                stack.enter_context(patch.object(Path, 'home', return_value=home))
                stack.enter_context(patch.dict(sys.modules, fcntl=Mock(LOCK_EX=2, LOCK_NB=4)))
                stack.enter_context(patch.object(sys, 'argv', ['publication.py', 'unpublish']))
                token = base64.b64encode(b'{"a":"account","t":"id"}')
                stack.enter_context(patch.object(publication, 'load_settings', return_value=dict(app_secrets=dict(cloudflare=dict(token=token)))))
                for name in ('require_controller', 'configure_diagnostics'):
                    stack.enter_context(patch.object(publication, name))
                if mode == 'busy':
                    sys.modules['fcntl'].flock.side_effect = [None, BlockingIOError(), None]
                if mode == 'write':
                    stack.enter_context(patch.object(publication, 'private_write', side_effect=OSError()))
                stack.enter_context(patch.object(publication, 'verify_cluster', side_effect=SetupError('node')))
                stack.enter_context(patch.object(publication, 'resource', return_value=dict(metadata=dict(uid='other' if mode == 'other' else 'id'), spec={})))
                stack.enter_context(patch.object(cf, 'validate', return_value=[]))
                stack.enter_context(patch.object(cf, 'api', return_value=dict(id='other' if mode == 'registration' else 'id', config_src='cloudflare')))
                stack.enter_context(patch('core.operations_runtime.Remote'))
                stack.enter_context(patch('game.minecraft.minecraft_initial.patch_resource'))
                scale = stack.enter_context(patch.object(publication, 'kubectl'))
                notice = stack.enter_context(patch('maintenance.health_operations.security_notify'))
                stack.enter_context(patch.object(publication, 'tunnel_empty', return_value=True))
                if mode == 'offline':
                    publication.resource.side_effect = TimeoutError()
                if mode == 'api':
                    cf.api.side_effect = TimeoutError()
                self.game.reset_mock()
                with self.assertRaises((OSError, SetupError)):
                    publication.main()
                self.game.assert_called_with(unittest.mock.ANY, 'close')
                self.assertEqual(scale.called, mode not in ('other', 'offline'))
                if mode in ('offline', 'api', 'registration', 'other'):
                    self.assertIn('incident-isolate', notice.call_args.args[-1])
                notice.assert_called_once()
                self.assertTrue((state / 'confirmation-emergency.json').is_file())

    ##################################################################################################################################################
    # test_stop_budgetメソッド
    # Gitと接続照会の上限を残り時間に合わせ、期限後は通信しない。
    ##################################################################################################################################################
    def test_stop_budget(self):
        from core import automation_runtime as runtime
        with tempfile.TemporaryDirectory() as folder, runtime.time_limit(lambda: clock[0]):
            clock = [7]
            with patch.object(runtime.subprocess, 'run', return_value=types.SimpleNamespace(returncode=0)) as run:
                runtime.command(['git', 'fetch'])
                self.assertEqual(run.call_args.kwargs['timeout'], 7)
                clock[0] = 2
                runtime.command(['kubectl', 'get', 'nodes'], timeout=4)
                self.assertEqual(run.call_args.kwargs['timeout'], 2)
                clock[0] = 0
                with self.assertRaises(SetupError):
                    runtime.command(['git', 'push'])
                self.assertEqual(run.call_count, 2)
            with patch.object(publication, 'command') as git, self.assertRaises(SetupError):
                publication.register_stop({}, Path(folder), 'a' * 40)
            git.assert_not_called()
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            clock = stack.enter_context(patch.object(publication, 'time'))
            clock.monotonic.return_value = 0
            app = dict(metadata=dict(uid='id'), spec={})
            stack.enter_context(patch.object(publication, 'resource', return_value=app))
            stack.enter_context(patch.object(publication, 'kubectl'))
            stack.enter_context(patch('game.minecraft.minecraft_initial.patch_resource'))
            stack.enter_context(patch.object(publication, 'tunnel_empty', return_value=True))
            sync = stack.enter_context(patch.object(publication, 'sync_revision'))
            git = stack.enter_context(patch.object(publication, 'command'))
            git.side_effect = lambda *a, **kw: setattr(clock.monotonic, 'return_value', 800) or types.SimpleNamespace(stdout=b'')
            with self.assertRaises(SetupError):
                publication.close_tunnel({}, Path(folder), 90)
            self.assertEqual(git.call_count, 1)
            self.assertEqual(git.call_args.kwargs['timeout'], 90)
            sync.assert_not_called()
            from maintenance.health_operations import security_notify
            with runtime.time_limit(lambda: 3), patch('urllib.request.urlopen') as send:
                send.return_value.__enter__.return_value.status = 204
                security_notify({'discord': {'url': 'https://discord.com/api/webhooks/' + 'example'}}, 'confirmation', 'FAILED')
                self.assertEqual(send.call_args.kwargs['timeout'], 3)

    ##################################################################################################################################################
    # test_stop_combinationsメソッド
    # 通常と時限の停止で各障害を組み合わせ、両方の遮断と再試行を確かめる。
    ##################################################################################################################################################
    def test_stop_combinations(self):
        import itertools
        from unittest.mock import Mock
        for timed, locked, cluster, api, notify in itertools.product((False, True), repeat=5):
            with self.subTest(timed=timed, locked=locked, cluster=cluster, api=api, notify=notify), tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
                self.stop_clock(stack)
                home = Path(folder)
                state = home / '.local/state/linux-setup'
                state.mkdir(parents=True)
                (state / 'cluster-uid').write_text('uid')
                (state / 'published').write_text('a' * 32)
                timer = state / 'publication-test.json'
                if timed:
                    timer.write_text('{"run":"fixture"}')
                stack.enter_context(patch.object(Path, 'home', return_value=home))
                lock = Mock(LOCK_EX=2, LOCK_NB=4)
                stack.enter_context(patch.dict(sys.modules, fcntl=lock))
                stack.enter_context(patch.object(sys, 'argv', ['publication.py', 'unpublish']))
                token = base64.b64encode(b'{"a":"owner","t":"id"}')
                stack.enter_context(patch.object(publication, 'load_settings', return_value=dict(app_secrets=dict(cloudflare=dict(token=token)))))
                for name in ('require_controller', 'configure_diagnostics', 'sync_revision', 'save_closure'):
                    stack.enter_context(patch.object(publication, name))
                for name in ('core.operations_runtime.Remote', 'game.minecraft.minecraft_initial.patch_resource', 'orchestrate.recover_generated', 'confirmation.run.confirmation_automatic.after'):
                    stack.enter_context(patch(name))
                verify = stack.enter_context(patch.object(publication, 'verify_cluster'))
                stack.enter_context(patch.object(publication, 'register_stop', return_value='revision'))
                app = dict(metadata=dict(uid='uid'), spec=dict(source=dict(targetRevision='revision')), status=dict(sync=dict(status='Synced', revision='revision')))
                live = stack.enter_context(patch.object(publication, 'resource'))
                scale = stack.enter_context(patch.object(publication, 'kubectl'))
                stack.enter_context(patch.object(cf, 'validate', return_value=[]))
                registration = stack.enter_context(patch.object(cf, 'api', return_value=dict(id='id', config_src='cloudflare')))
                finish = stack.enter_context(patch('network.timed_publication.finish', side_effect=lambda *args: timer.unlink(missing_ok=True)))
                sent = stack.enter_context(patch('maintenance.health_operations.security_notify'))
                stack.enter_context(patch('builtins.print'))
                for retry in (False, True):
                    self.game.reset_mock()
                    scale.reset_mock()
                    lock.flock.side_effect = [None, BlockingIOError(), None] if locked and not retry else None
                    verify.side_effect = None if cluster or retry else TimeoutError()
                    live.side_effect = (lambda kind, *args: dict(spec=dict(replicas=0), status={}) if kind == 'deployment' else app) if cluster or retry else TimeoutError()
                    registration.side_effect = None if api or retry else TimeoutError()
                    sent.side_effect = None if notify or retry else OSError()
                    with patch.object(publication, 'wait_tunnel', side_effect=lambda settings, end, done: done.set() if api or retry else None), patch.object(publication, 'tunnel_empty', return_value=api or retry):
                        if retry or not locked and cluster and api:
                            publication.main()
                            finish.assert_called_once()
                            self.assertFalse(timer.exists())
                            self.assertTrue(scale.called)
                            break
                        with self.assertRaises(SetupError):
                            publication.main()
                    self.assertTrue(self.game.called)
                    self.assertFalse((state / 'published').exists())
                    self.assertTrue((state / 'game-stopping').exists())
                    self.assertEqual(scale.called, cluster)
                    self.assertEqual(timer.exists(), timed)
                    finish.assert_not_called()
                    sent.assert_called_once()
                    record = json.loads((state / 'confirmation-emergency.json').read_bytes())
                    self.assertEqual(record['pending'], not notify)
                    self.assertEqual('tunnel' in record['failures'], not cluster or not api)

    ##################################################################################################################################################
    # test_early_stopメソッド
    # ゲーム側の通信が遅くても先にTunnelを止め、停止確認の時間を残す。
    ##################################################################################################################################################
    def test_early_stop(self):
        for fail_first in (False, True):
            for latency in (7, 10):
                with self.subTest(first=fail_first, latency=latency), tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
                    events = []
                    limits = []
                    clock = stack.enter_context(patch.object(publication, 'time'))
                    clock.monotonic.return_value = 0
                    stack.enter_context(patch.object(publication, 'save_closure'))

                    ##################################################################################################################################
                    # communicate 関数
                    # 残り時間で通信の待ち時間を打ち切る。
                    ##################################################################################################################################
                    def communicate(label, seconds):
                        events.append((label, clock.monotonic()))
                        limit = publication.remaining(3600)
                        clock.monotonic.return_value += min(limit, seconds)
                        if label == 'scale':
                            limits.append(limit)
                        if seconds >= limit or label == 'scale' and fail_first:
                            raise TimeoutError()

                    ##################################################################################################################################
                    # game 関数
                    # ゲームの閉鎖に必要な通信を繰り返す。
                    ##################################################################################################################################
                    def game(*args):
                        for _ in range(14):
                            try:
                                communicate('game', latency)
                            except TimeoutError:
                                continue
                        raise SetupError('failed')

                    ##################################################################################################################################
                    # scale 関数
                    # 初回だけ失敗させ、並行する再指示はゲームの待ち時間に収める。
                    ##################################################################################################################################
                    def scale(*args):
                        if not limits:
                            communicate('scale', 7)
                        else:
                            limits.append(publication.remaining(3600))

                    self.game.side_effect = game
                    owner = stack.enter_context(patch.object(publication, 'tunnel_owner'))
                    stack.enter_context(patch.object(publication, 'kubectl', side_effect=scale))
                    stack.enter_context(patch.object(publication, 'close_tunnel', side_effect=lambda *args, **kwargs: communicate('check', 7)))
                    with self.assertRaises(SetupError):
                        publication.close({}, Path(folder))
                    self.assertEqual(limits[:1], [10])
                    self.assertEqual(len(limits), 1 + int(fail_first))
                    self.assertEqual(owner.call_count, int(fail_first))
                    if fail_first:
                        self.assertGreaterEqual(limits[1], 30)
                    self.assertEqual(events[0], ('scale', 0))
                    self.assertEqual(events[1][0], 'game')
                    self.assertEqual(events[-1][0], 'check')
                    self.assertLessEqual(events[-1][1], 60)

    ##################################################################################################################################################
    # test_parallel_stopメソッド
    # 初回10秒で切れた停止をゲームと並行して再指示し、照合前の操作を拒否する。
    ##################################################################################################################################################
    def test_parallel_stop(self):
        import threading
        self.enterContext(patch.dict(sys.modules, fcntl=unittest.mock.Mock(LOCK_EX=2, LOCK_NB=4)))
        from confirmation.external import confirmation_external as external
        for mode in ('manual', 'timed', 'emergency', 'other', 'timeout'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
                home = Path(folder)
                state = home / '.local/state/linux-setup'
                state.mkdir(parents=True)
                (state / 'cluster-uid').write_text('id')
                stack.enter_context(patch.object(Path, 'home', return_value=home))
                clock = stack.enter_context(patch.object(publication, 'time'))
                stack.enter_context(patch.object(external, 'time', clock))
                clock.monotonic.return_value = 0
                clock.time.side_effect = clock.monotonic
                events, attempts, applied = [], [], []
                game, retry = threading.Event(), threading.Event()
                app = dict(metadata=dict(uid='id'), spec=dict(source=dict(targetRevision='rev')), status=dict(sync=dict(status='Synced', revision='rev')))

                ######################################################################################################################################
                # spend 関数
                # 各通信を残り時間で打ち切る。
                ######################################################################################################################################
                def spend(label, seconds):
                    events.append(label)
                    limit = publication.remaining(3600)
                    clock.monotonic.return_value += min(seconds, limit)
                    if limit < seconds:
                        raise TimeoutError()

                ######################################################################################################################################
                # resource 関数
                # 誤ったクラスタでは再指示しない。
                ######################################################################################################################################
                def resource(kind, *args):
                    spend(kind, 9)
                    if kind == 'namespace' and mode == 'other':
                        return dict(metadata=dict(uid='other'))
                    return dict(spec=dict(replicas=0), status={}) if kind == 'deployment' else app

                ######################################################################################################################################
                # scale 関数
                # 反映に14秒必要で、時間切れなら台数は変わらない。
                ######################################################################################################################################
                def scale(*args):
                    attempts.append((args[-1], publication.remaining(3600)))
                    if len(attempts) == 2 and not game.wait(2):
                        raise TimeoutError()
                    try:
                        spend('scale', 100 if mode == 'timeout' else 14)
                        applied.append(clock.monotonic())
                    finally:
                        if len(attempts) == 2:
                            retry.set()

                ######################################################################################################################################
                # block 関数
                # 並行するゲーム側は各5.25秒の8段階を経た時刻まで進める。
                ######################################################################################################################################
                def block(*args):
                    game.set()
                    if mode != 'other':
                        retry.wait(2)
                    end = 570 if mode == 'manual' and applied else 60
                    clock.monotonic.return_value = max(clock.monotonic(), min(end, 19 + 8 * 5.25))

                self.game.side_effect = block
                stack.enter_context(patch.object(publication, 'resource', side_effect=resource))
                stack.enter_context(patch.object(publication, 'kubectl', side_effect=scale))
                stack.enter_context(patch('game.minecraft.minecraft_initial.patch_resource', side_effect=lambda *args: spend('patch', 9)))
                stack.enter_context(patch.object(publication, 'save_closure'))
                stack.enter_context(patch.object(publication, 'wait_tunnel', side_effect=lambda settings, end, done: done.set()))
                stack.enter_context(patch.object(publication, 'tunnel_empty', return_value=True))
                stack.enter_context(patch.object(publication, 'register_stop', return_value='rev'))
                sync = stack.enter_context(patch.object(publication, 'sync_revision'))
                stack.enter_context(patch('orchestrate.recover_generated'))
                stack.enter_context(patch('maintenance.health_operations.security_notify'))
                if mode == 'emergency':
                    external.emergency({}, state, subject='Access異常時')
                else:
                    spend('verify', 9)
                    with contextlib.nullcontext() if mode == 'manual' else self.assertRaises(SetupError):
                        publication.close({}, home, ordinary=mode == 'manual', deadline=90)
                self.assertTrue(game.is_set())
                self.assertEqual(attempts[0], ('--replicas=0', 10))
                self.assertEqual(events[2], 'namespace')
                if mode == 'emergency':
                    self.assertEqual(attempts[-1], ('--replicas=0', 3))
                if mode in ('other', 'timeout'):
                    self.assertFalse(applied)
                    self.assertNotIn('application', events)
                    self.assertEqual(len(attempts), 1 if mode == 'other' else 2)
                else:
                    self.assertEqual(attempts[1], ('--replicas=0', 62))
                    self.assertEqual(applied[0], 42)
                    if mode == 'manual':
                        self.assertEqual(sync.call_args.kwargs['timeout'], 600 - 61 - 9 - 9 - 14)

    ##################################################################################################################################################
    # test_stop_cycleメソッド
    # 通信の遅延と停止失敗から、再試行、再公開、保守後の復帰までを確かめる。
    ##################################################################################################################################################
    def test_stop_cycle(self):
        import threading
        from unittest.mock import Mock
        from core import operations_runtime as runtime
        from security import node_guard_control as control
        from confirmation.external import confirmation_external as external
        from network import timed_publication as timed
        for automatic in (False, True):
            for delay, offline in ((3, ()), (7, ()), (3, control.NODES[:1]), (3, ('pve-01', *control.NODES))):
                with self.subTest(automatic=automatic, delay=delay, offline=offline), tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
                    home = Path(folder)
                    state = home / '.local/state/linux-setup'
                    state.mkdir(parents=True)
                    (state / 'cluster-uid').write_text('id')
                    timer = state / 'publication-test.json'
                    closing = state / 'cloudflare-close.json'
                    if automatic:
                        timer.write_text(json.dumps(dict(cluster_uid='id', run='a' * 32)))
                    game = '192.0.2.1'
                    token = base64.b64encode(b'{"a":"account","t":"id"}')
                    settings = dict(network=dict(service_ips=dict(minecraft_proxy=game)), app_secrets=dict(cloudflare=dict(token=token)))
                    stack.enter_context(patch.object(Path, 'home', return_value=home))
                    stack.enter_context(patch.dict(sys.modules, fcntl=Mock(LOCK_EX=2, LOCK_NB=4)))
                    stack.enter_context(patch.dict('os.environ', LINUX_TIMED_STOP=str(int(automatic))))
                    stack.enter_context(patch.object(sys, 'argv', ['publication.py', 'unpublish']))
                    clock = Mock()
                    clock.time.side_effect = clock.monotonic.side_effect = lambda: elapsed[0]
                    elapsed = [0]
                    seen, limits = [], []
                    group = threading.Barrier(3, timeout=4)
                    for mod in (publication, external):
                        stack.enter_context(patch.object(mod, 'time', clock))

                    ##################################################################################################################################
                    # other 関数
                    # ゲーム以外の処理の所要時間を進める。
                    ##################################################################################################################################
                    def other(*args, **kwargs):
                        elapsed[0] += 0.1

                    for name in ('require_controller', 'configure_diagnostics', 'save_closure', 'verify_cluster', 'kubectl', 'sync_revision'):
                        stack.enter_context(patch.object(publication, name, side_effect=other))
                    for name in ('maintenance.health_operations.security_notify', 'game.minecraft.minecraft_initial.patch_resource', 'orchestrate.recover_generated', 'confirmation.run.confirmation_automatic.after', 'network.timed_publication.privileged'):
                        stack.enter_context(patch(name))
                    stack.enter_context(patch.object(publication, 'load_settings', return_value=settings))
                    stack.enter_context(patch.object(publication, 'register_stop', return_value='revision'))
                    stack.enter_context(patch.object(publication, 'wait_tunnel', side_effect=lambda settings, limit, done: done.set()))
                    check = stack.enter_context(patch.object(publication, 'tunnel_empty', return_value=True))
                    app = dict(metadata=dict(uid='id'), spec=dict(source=dict(targetRevision='revision')), status=dict(sync=dict(status='Synced', revision='revision')))
                    stack.enter_context(patch.object(publication, 'resource', side_effect=lambda kind, *args: dict(spec=dict(replicas=0), status={}) if kind == 'deployment' else app))
                    stack.enter_context(patch.object(cf, 'validate', return_value=[]))
                    stack.enter_context(patch.object(cf, 'api', return_value=dict(id='id', config_src='cloudflare')))
                    stack.enter_context(patch.object(control, 'configuration', return_value={}))
                    stack.enter_context(patch('maintenance.recovery_guest.displaced', return_value=False))
                    stack.enter_context(patch.object(timed, 'Remote')).return_value.run.return_value.stdout = b'0'
                    pods = [dict(metadata=dict(name=node), spec=dict(nodeName=node)) for node in control.NODES]

                    ##################################################################################################################################
                    # spend 関数
                    # 同時に通信した台は最も遅い応答まで時計を進める。
                    ##################################################################################################################################
                    def spend(node, last=True):
                        limit = publication.remaining(3600)
                        seen.append(node)
                        limits.append(limit)
                        if node in control.NODES and threading.current_thread() is not threading.main_thread():
                            index = group.wait()
                            if not index:
                                elapsed[0] += 10 if offline and last else delay
                            group.wait()
                        else:
                            elapsed[0] += delay
                        if (last and node in offline) or limit < delay:
                            raise SetupError('timeout')

                    ##################################################################################################################################
                    # ssh 関数
                    # 管理権限の確認と本処理の通信を模擬する。
                    ##################################################################################################################################
                    def ssh(name, script, **kw):
                        if 'guard.py boot' not in script:
                            spend(name, False)
                            spend(name)

                    ##################################################################################################################################
                    # query 関数
                    # クラスタの識別子とゲームのServiceを返す。
                    ##################################################################################################################################
                    def query(kind, *args):
                        if kind == 'namespace':
                            return dict(metadata=dict(uid='id'))
                        spend(kind)
                        if kind == 'service':
                            ports = [dict(protocol=p, port=n, targetPort=n) for p, n in [('TCP', 19132), ('TCP', 25565), ('UDP', 19132)]]
                            spec = dict(type='LoadBalancer', externalTrafficPolicy='Local', loadBalancerIP=game, ipFamilies=['IPv4'], selector=dict(app='minecraft-proxy'), ports=ports)
                            return dict(spec=spec, status=dict(loadBalancer=dict(ingress=[dict(ip=game)])))
                        return dict(items=[])

                    ##################################################################################################################################
                    # kube 関数
                    # Calicoの一覧取得と各台の確認を模擬する。
                    ##################################################################################################################################
                    def kube(*args):
                        spend(args[3] if 'exec' in args else 'pods')
                        return Mock(stdout=json.dumps(dict(items=pods)))

                    stack.enter_context(patch.object(apps, 'resource', side_effect=query))
                    stack.enter_context(patch.object(apps, 'kubectl', side_effect=kube))
                    stack.enter_context(patch.object(runtime, 'Remote')).return_value.run.side_effect = ssh
                    stack.enter_context(patch('builtins.print'))
                    with patch.object(publication, 'game_access', control.game_access):
                        if offline:
                            with self.assertRaises(SetupError):
                                publication.main()
                            self.assertTrue(set(control.NODES).issubset(seen))
                            self.assertTrue(closing.exists())
                            self.assertEqual(timer.exists(), automatic)
                            offline = ()
                        else:
                            publication.main()
                            self.assertEqual(len(seen), 14)
                            self.assertEqual(publication.sync_revision.call_args.kwargs['timeout'] <= 90, automatic)
                            if automatic:
                                timer.write_text(json.dumps(dict(cluster_uid='id', run='b' * 32)))
                        self.assertLessEqual(max(limits), 10)
                        check.return_value = False
                        with self.assertRaises(SetupError):
                            publication.main()
                        self.assertTrue(closing.exists())
                        self.assertLessEqual(max(limits), 10)
                        self.assertNotIn('game', json.loads((state / 'confirmation-emergency.json').read_bytes())['failures'])
                        control.game_access(settings, 'retry')
                        self.assertTrue((state / 'game-stopping').exists())
                        for options in ({}, {'minutes': 5}, {'external_access': Path('fixture')}):
                            with patch('apps.publication_closed', side_effect=AssertionError('started')), self.assertRaisesRegex(SetupError, 'unpublish'):
                                publication.publish(settings, state, **options)
                        check.return_value = True
                        publication.main()
                        self.assertGreater(publication.sync_revision.call_args.kwargs['timeout'], 500)
                    for path in (timer, closing, state / 'game-stopping'):
                        self.assertFalse(path.exists())
                    for name in ('preflight', 'require_rehearsal', 'require_confirmation', 'set_replicas', 'wait_public_http'):
                        stack.enter_context(patch.object(publication, name))
                    for name in ('apps.publication_closed', 'orchestrate.publish_generated', 'network.calico_pools.live', 'confirmation.run.confirmation_capture.start'):
                        stack.enter_context(patch(name, return_value=None))
                    stack.enter_context(patch('builtins.input', return_value='OPEN'))
                    stack.enter_context(patch.object(sys.stdin, 'isatty', return_value=True))
                    stack.enter_context(patch.object(publication, 'SETTINGS', state / 'cluster-uid'))
                    self.game.return_value = dict(session='a' * 32, game=game)
                    publication.publish(settings, state)
                    job = runtime.Quiesce(settings, state, '20270103T000000Z-12345678', 'resources')
                    item = dict(kind='deployments', name='cloudflare', namespace='cloudflare', uid='id', replicas=1)
                    info = Path.stat
                    stack.enter_context(patch.object(Path, 'stat', lambda path, **kw: types.SimpleNamespace(st_mode=info(path).st_mode & ~0o077) if not kw and path.parent == state else info(path, **kw)))
                    job.saved = dict(session=job.tunnel_session(), applications=dict(cloudflare=dict(uid='id', automated=None)), workloads=[item], crons=[])
                    stack.enter_context(patch.object(job, 'check_uid'))
                    stack.enter_context(patch.object(runtime, 'patch_resource'))
                    scale = stack.enter_context(patch.object(runtime, 'kubectl', return_value=Mock(stdout=b'')))
                    job.resume()
                    scale.assert_any_call('-n', 'cloudflare', 'scale', 'deployments/cloudflare', '--replicas=1')

    ##################################################################################################################################################
    # test_pending_tunnelメソッド
    # ゲームの停止印がなくてもTunnelの停止記録があれば公開しない。
    ##################################################################################################################################################
    def test_pending_tunnel(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            (state / 'cloudflare-close.json').write_text('{}')
            for options in ({}, {'minutes': 5}, {'external_access': Path('fixture')}):
                with self.subTest(options=options), patch('apps.publication_closed', side_effect=AssertionError('started')), self.assertRaisesRegex(SetupError, 'unpublish'):
                    publication.publish({}, state, **options)


if __name__ == '__main__':
    unittest.main()
