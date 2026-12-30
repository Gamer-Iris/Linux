######################################################################################################################################################
# ファイル   : test_homepage_security.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import base64
import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from maintenance.homepage_settings import desired; from maintenance.homepage_settings import nginx; from maintenance.homepage_settings import verify
from validate.crosscutting.test_validate_settings import valid_settings


######################################################################################################################################################
# HomepageSecurityTestsクラス
# 公開する値の限定と、配備するJavaScriptの拒否処理を確認する。
######################################################################################################################################################
class HomepageSecurityTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_repository_annotation_preserves_all_resourcesメソッド
    # 実際の複数資源のYAMLを使い、画面用Deploymentの注釈以外が変わらないことを確認する。
    ##################################################################################################################################################
    def test_repository_annotation_preserves_all_resources(self):
        from confirmation.run import confirmation_repository
        root = Path(__file__).resolve().parents[4]
        raw = (root / confirmation_repository.PATH).read_bytes()
        expected = list(yaml.safe_load_all(raw))
        marker = 'test-' + 'a' * 32
        expected[0]['metadata'].setdefault('annotations', {})[confirmation_repository.ANNOTATION] = marker
        updated = confirmation_repository.annotate(raw, marker)
        self.assertEqual(expected, list(yaml.safe_load_all(updated)))
        self.assertEqual(raw.split(b'\n---\n', 1)[1], updated.split(b'\n---\n', 1)[1])

    ##################################################################################################################################################
    # test_restore_callback_keeps_existing_accountsメソッド
    # 復元後の実際の確認処理を動かし、認証のないHomepageに管理者変更を要求しない。
    ##################################################################################################################################################
    def test_restore_callback_keeps_existing_accounts(self):
        import ast
        import contextlib
        import types
        from unittest.mock import Mock
        import apps
        from security import credential_apps
        from backup import restore_applications
        source = ast.parse(Path(restore_applications.__file__).read_text(encoding='utf-8'))
        callback = next(node for node in ast.walk(source) if isinstance(node, ast.FunctionDef) and node.name == 'check')
        namespace = {'services': restore_applications.services, 'old': {}, 'plan': {}, 'settings': {'fixture': True}, 'apps': apps, 'credential_apps': credential_apps, 'minecraft': Mock()}
        with contextlib.ExitStack() as stack:
            account_checks = [stack.enter_context(patch.object(credential_apps, name)) for name in ('navidrome', 'grafana')]
            app_checks = [stack.enter_context(patch.object(apps, name)) for name in ('navidrome', 'grafana', 'homepage')]
            exec(compile(ast.Module(body=[callback], type_ignores=[]), '<restore-check>', 'exec'), namespace)
            namespace['check']()
            self.assertEqual(['navidrome', 'grafana', 'homepage', 'minecraft'], namespace['plan']['verified_apps'])
            for call in account_checks:
                call.assert_called_once_with(namespace['old'], namespace['settings'])
            for call in app_checks:
                call.assert_called_once_with(namespace['settings'], verify_only=True)
            namespace['settings']['features'] = {'smb': False}
            namespace['check']()
            self.assertEqual(['grafana', 'homepage', 'minecraft'], namespace['plan']['verified_apps'])
            self.assertEqual([1, 2], [call.call_count for call in account_checks])
            self.assertEqual([1, 2, 2], [call.call_count for call in app_checks])

    ##################################################################################################################################################
    # test_password_is_private_and_public_routes_are_notメソッド
    # 専用パスワードを秘密として拒否し、Gitの公開名を秘密に戻さない。
    ##################################################################################################################################################
    def test_password_is_private_and_public_routes_are_not(self):
        from core import private_output
        from security.ssh_keys import SetupError
        value = 'synthetic-homepage-private-password'
        settings = {'applications': {'homepage': {'settings_password': value}}, 'cloudflare': {'hostnames': {'homepage': 'public.example.invalid'}}}
        self.assertEqual([('applications.homepage.settings_password', value, True)], list(private_output.private_entries(settings)))
        with self.assertRaises(SetupError) as error:
            private_output.check_public_values(value.encode(), settings)
        self.assertNotIn(value, str(error.exception))
        private_output.check_public_values(b'public.example.invalid', settings)

    ##################################################################################################################################################
    # test_both_sealed_settings_recoverメソッド
    # 復号鍵で2種類のSecretを照合し、欠落・対象違い・値の不一致を拒否する。
    ##################################################################################################################################################
    def test_both_sealed_settings_recover(self):
        import tempfile
        import types
        from unittest.mock import Mock
        from backup import backup_operations
        from security.ssh_keys import SetupError
        rows = [{'metadata': {'name': name, 'namespace': namespace}} for namespace, name in (('minecraft', 'minecraft-secret'), ('homepage', 'homepage-secret'))]
        store = Mock()
        store.read.return_value = json.dumps({'items': []})
        objects = copy.deepcopy(rows)
        recovered = []

        ##############################################################################################################################################
        # resource 関数
        # 稼働Secretと、欠落を試す暗号化一覧を返す。
        ##############################################################################################################################################
        def resource(kind, name=None, namespace=None):
            return {'items': [item for item in objects if item['metadata']['namespace'] == namespace]} if kind == 'sealedsecrets' else {'data': {'value': 'fixture'}}

        ##############################################################################################################################################
        # unseal 関数
        # 復号の対象名を記録し、合成した平文だけを返す。
        ##############################################################################################################################################
        def unseal(*args, **kwargs):
            value = json.loads(kwargs['data'])
            recovered.append(value['metadata']['name'])
            value['data'] = {'value': 'fixture'}
            return types.SimpleNamespace(stdout=json.dumps(value).encode())

        with tempfile.TemporaryDirectory() as folder, patch.object(backup_operations, 'resource', side_effect=resource), patch.object(backup_operations, 'command', side_effect=unseal) as command:
            backup_operations.verify_sealed_key(store, 'fixture', Path(folder))
            self.assertEqual([row['metadata']['name'] for row in rows], recovered)
            objects.pop()
            with self.assertRaises(SetupError):
                backup_operations.verify_sealed_key(store, 'fixture', Path(folder))
            objects[:] = copy.deepcopy(rows)
            for metadata, data in (({'name': 'foreign', 'namespace': 'homepage'}, {'value': 'fixture'}), (rows[0]['metadata'], {'value': 'wrong'})):
                command.side_effect = None
                command.return_value = types.SimpleNamespace(stdout=json.dumps({'metadata': metadata, 'data': data}).encode())
                with self.assertRaises(SetupError):
                    backup_operations.verify_sealed_key(store, 'fixture', Path(folder))

    ##################################################################################################################################################
    # test_browser_worker_uses_component_idメソッド
    # 配備する部品のIDで画面試験を通し、旧IDやAPIの開放を成功扱いにしない。
    ##################################################################################################################################################
    def test_browser_worker_uses_component_id(self):
        import re
        import types
        from unittest.mock import MagicMock
        from confirmation.external import confirmation_screen_worker as worker
        root = Path(__file__).resolve().parents[4]
        script = ((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/homepage/site/web/custom.js')).read_text(encoding='utf-8')
        element = re.search(r"root.id = '([^']+)'", script)[1]
        page, runtime = MagicMock(), MagicMock()
        runtime.chromium.launch.return_value.new_context.return_value.new_page.return_value = page

        ##############################################################################################################################################
        # locator 関数
        # 実装のID以外は要素なしとして画面操作を失敗させる。
        ##############################################################################################################################################
        def locator(selector):
            if selector.startswith('#') and selector != '#' + element:
                raise RuntimeError('component missing')
            value = MagicMock()
            value.count.return_value = 29 if selector == '.service' else 0
            return value

        page.locator.side_effect = locator
        status = MagicMock(status=200)
        status.json.return_value = [dict(id=str(i), state='up') for i in range(29)]
        page.request.get.side_effect = lambda url, **kw: status if url.endswith('/information/status') else page.request.get.return_value
        page.request.get.return_value.status = 404
        page.request.get.return_value.body.return_value = b''
        page.evaluate.return_value = True
        page.route.side_effect = lambda pattern, abort: [abort(MagicMock(request=MagicMock(url=url))) for url in ('weather', 'news')]
        context = MagicMock()
        context.__enter__.return_value = runtime
        module = types.ModuleType('playwright.sync_api')
        module.sync_playwright = lambda: context
        with patch.dict(sys.modules, {'playwright': types.ModuleType('playwright'), 'playwright.sync_api': module}):
            result = worker.run({'targets': {'homepage': {'url': 'https://example.com'}}})
            self.assertTrue(all(result['checks'][name] for name in ('W01-01', 'W01-02', 'W01-03')))
            page.evaluate.return_value = False
            self.assertFalse(worker.run({'targets': {'homepage': {'url': 'https://example.com'}}})['checks']['W01-01'])
            page.evaluate.return_value = True
            page.route.side_effect = None
            self.assertFalse(worker.run({'targets': {'homepage': {'url': 'https://example.com'}}})['checks']['W01-03'])
            page.request.get.return_value.status = 200
            self.assertFalse(worker.run({'targets': {'homepage': {'url': 'https://example.com'}}})['checks']['W01-02'])
            element = 'missing-component'
            self.assertFalse(worker.run({'targets': {'homepage': {'url': 'https://example.com'}}})['checks']['W01-01'])

    ##################################################################################################################################################
    # test_image_proposal_updates_tag_and_digest_togetherメソッド
    # 公式ReleaseとOCIの照合を経て、元の台帳を変えず候補の全参照を更新する。
    ##################################################################################################################################################
    def test_image_proposal_updates_tag_and_digest_together(self):
        from versions import version_sources
        from versions import version_proposal
        from core.version_lock import read_lock
        original = read_lock()
        name = 'image_digests/ghcr.io/gethomepage/homepage'
        source = copy.deepcopy(original['sources'][name])
        release = {'tag_name': 'v2.12.0', 'draft': False, 'prerelease': False, 'html_url': 'https://github.com/gethomepage/homepage/releases/tag/v2.12.0'}
        digest = 'sha256:' + 'a' * 64
        with patch.object(version_sources, 'json_document', return_value=release), patch.object(version_sources, 'registry', return_value={'version': digest, 'digest': digest, 'artifacts': {}}) as registry:
            result = version_sources.github_image(source)
            self.assertTrue(registry.call_args.args[0]['url'].endswith('/v2.12.0'))
        candidate = copy.deepcopy(original)
        version_proposal.install_candidate(candidate, name, source, result)
        self.assertEqual(source, original['sources'][name])
        self.assertEqual(candidate['extra']['homepage-tag'], 'v2.12.0')
        self.assertEqual(candidate['images']['ghcr.io/gethomepage/homepage']['pinned'], 'ghcr.io/gethomepage/homepage:v2.12.0@' + digest)
        self.assertEqual(candidate['image_digests']['ghcr.io/gethomepage/homepage'], digest)
        release['prerelease'] = True
        with patch.object(version_sources, 'json_document', return_value=release), patch.object(version_sources, 'registry') as registry:
            with self.assertRaises(version_sources.SetupError):
                version_sources.github_image(source)
            registry.assert_not_called()

    ##################################################################################################################################################
    # test_changed_runtime_configuration_is_rejectedメソッド
    # 稼働ConfigMapの変更を故意に加え、公開直前の照合が拒否することを確認する。
    ##################################################################################################################################################
    def test_changed_runtime_configuration_is_rejected(self):
        from security.ssh_keys import SetupError
        settings = valid_settings()
        objects = {name: {'data': dict(values)} for _, name, values in desired(settings)}
        with patch('apps.resource', side_effect=lambda kind, name, namespace: objects[name]):
            verify(settings)
            objects['homepage-configuration']['data']['services.yaml'] = 'foreign-widget'
            with self.assertRaises(SetupError):
                verify(settings)

    ##################################################################################################################################################
    # test_display_has_only_selected_valuesメソッド
    # 秘密原本の追加キーや内部IPを、表示する設定へ混ぜない。
    ##################################################################################################################################################
    def test_display_has_only_selected_values(self):
        settings = valid_settings()
        settings['unused_private'] = 'private-sentinel'
        settings['nodes']['control_plane'][0]['ip'] = '192.0.2.173'
        data = dict((name, values) for _, name, values in desired(settings))
        config = data['homepage-configuration']
        display = ''.join(config[key] for key in ('services.yaml', 'widgets.yaml', 'settings.yaml', 'custom.js'))
        self.assertNotIn('private-sentinel', display)
        self.assertNotIn('192.0.2.173', display)
        services = yaml.safe_load(config['services.yaml'])
        rows = [next(iter(item.values())) for group in services for values in group.values() for item in values]
        self.assertEqual(len(rows), 29)
        self.assertTrue(all(set(row) <= {'id', 'href', 'icon', 'target', 'description'} for row in rows))
        self.assertEqual(data['homepage-environment']['HOMEPAGE_AUTH_ENABLED'], 'false')
        self.assertFalse(any('PASSWORD' in key or 'SECRET' in key for key in data['homepage-environment']))

    ##################################################################################################################################################
    # test_music_disabled_cardメソッド
    # 音楽を使わない初期画面ではカードを残し、押せるリンクと監視先を作らない。
    ##################################################################################################################################################
    def test_music_disabled_card(self):
        for music in (False, True):
            data = desired({'features': {'smb': music}})[0][2]
            runtime = json.loads(data['runtime.json'])
            links = runtime['display']['links']
            self.assertEqual(29, len(links))
            self.assertEqual(music, bool(next(link['url'] for link in links if link['id'] == 'navidrome')))
            self.assertEqual(music, any(target['id'] == 'navidrome' for target in runtime['targets']))
            services = yaml.safe_load(data['services.yaml'])
            rows = [next(iter(item.values())) for group in services for values in group.values() for item in values]
            self.assertEqual(music, 'href' in next(row for row in rows if row['id'] == 'navidrome'))

    ##################################################################################################################################################
    # test_entry_restricts_routes_hosts_and_headersメソッド
    # 既定拒否、読取り専用、入口別のHostと転送元の範囲を照合する。
    ##################################################################################################################################################
    def test_entry_restricts_routes_hosts_and_headers(self):
        config = nginx('home.example.invalid', '192.0.2.1', '10.244.0.0/16')
        self.assertEqual(config.count('location / { return 404; }'), 2)
        self.assertNotIn('/_next/image', config)
        self.assertNotIn('location /_next/ {', config)
        self.assertEqual(config.count('return 405;'), 2)
        self.assertEqual(config.count('default_server; server_name _; return 444;'), 2)
        self.assertEqual(config.count('real_ip_header CF-Connecting-IP;'), 1)
        for forbidden in ('api/revalidate', 'api/services/proxy', 'api/mcp', 'api/auth', 'auth_basic', 'limit_req zone=login'):
            self.assertNotIn(forbidden, config)
        self.assertIn('limit_req_status 429;', config)
        self.assertIn('proxy_set_header X-Forwarded-For "";', config)
        for name in ('bad; host', 'host\n', '*.invalid'):
            with self.assertRaises(ValueError):
                nginx(name, '192.0.2.1', '10.244.0.0/16')

    ##################################################################################################################################################
    # test_runtime_information_parsersメソッド
    # 実際のNode処理で過大値、外部URL、宣言、未知の経路と取得失敗を試す。
    ##################################################################################################################################################
    @unittest.skipUnless(shutil.which('node'), 'Node.jsがありません')
    def test_runtime_information_parsers(self):
        script = (Path(__file__).resolve().parents[4] / 'platforms/setup/validate/maintenance/test_homepage_information.cjs')
        result = subprocess.run(['node', str(script)], capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout.decode() + result.stderr.decode())
        self.assertIn(b'checks=25', result.stdout)


if __name__ == '__main__':
    unittest.main()
