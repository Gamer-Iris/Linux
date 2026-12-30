######################################################################################################################################################
# ファイル   : test_homepage_configuration.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""表示の原本、URL制限、認証変更の中断と再開を確認する。"""
import contextlib
import copy
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import sys
import yaml
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from maintenance import homepage_configuration as config
from network import homepage_public
from maintenance import homepage_settings
from validate.crosscutting.test_validate_settings import valid_settings


######################################################################################################################################################
# HomepageConfigurationTestsクラス
# 公開値と認証値を別の経路で検査する。
######################################################################################################################################################
class HomepageConfigurationTests(unittest.TestCase):
    ##################################################################################################################################################
    # fixtureメソッド
    # 実資材の写しに公開値だけを入れて試験する。
    ##################################################################################################################################################
    @contextlib.contextmanager
    def fixture(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'platforms/settings').mkdir(parents=True)
            shutil.copytree(homepage_settings.ROOT / 'platforms/kubernetes/apps/homepage/site', root / 'platforms/kubernetes/apps/homepage/site')
            choice = root / 'platforms/kubernetes/apps/homepage/settings/homepage.yml'
            choice.parent.mkdir(parents=True)
            shutil.copyfile((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/homepage/settings/homepage.yml'), choice)
            yield root, choice

    ##################################################################################################################################################
    # test_both_backgroundsメソッド
    # 両画像の完全性と位置指定を維持する。
    ##################################################################################################################################################
    def test_both_backgrounds(self):
        for name in ('starlit-lake', 'flame-warrior'):
            result = config.background(name)
            self.assertIn('%', result['desktop'])
            self.assertIn('%', result['mobile'])

    ##################################################################################################################################################
    # test_manifest_location_rules_and_workflowメソッド
    # 用途別の配置だけを外し、普通の配備先の誤記を隠さない。
    ##################################################################################################################################################
    def test_manifest_location_rules_and_workflow(self):
        import subprocess
        from core.manifest_paths import is_manifest_path, kubeconform_paths
        root = homepage_settings.ROOT
        apps = root / 'platforms/kubernetes/apps'
        for name in ('metallb/helm/new.yml', 'cloudflare/monitor/new.yml', 'homepage/site/nested/new.yml', 'homepage/settings/new.yml', 'minecraft/settings/new.yml', 'argo-cd/new.yml', 'calico/new.yml', 'kube-proxy/new.yml'):
            self.assertFalse(is_manifest_path(apps / name, apps))
        for name in ('metallb/new.yml', 'cloudflare/new.yml', 'homepage/new.yml', 'rook-ceph/new.yml', 'other/metallb-custom.yml', 'other/helmish/new.yml'):
            self.assertTrue(is_manifest_path(apps / name, apps))
        result = subprocess.run([sys.executable, str(root / 'platforms/setup/core/manifest_paths.py'), str(apps)], capture_output=True, check=True)
        self.assertEqual([str(path) for path in kubeconform_paths(apps)], result.stdout.decode('utf8').rstrip('\0').split('\0'))
        workflow = yaml.safe_load((root / '.github/workflows/validate.yml').read_text(encoding='utf8'))
        command = next(step['run'] for job in workflow['jobs'].values() for step in job['steps'] if step.get('name') == 'Run kubeconform on Kubernetes manifests')
        self.assertIn('python3 platforms/setup/core/manifest_paths.py platforms/kubernetes/apps', command)
        self.assertIn('xargs -0 -r kubeconform', command)
        self.assertIn('set -euo pipefail', command)
        self.assertNotIn('find ', command)

    ##################################################################################################################################################
    # test_empty_manifest_selection_failsメソッド
    # 空・存在しないフォルダ・設定だけの一覧を成功として渡さない。
    ##################################################################################################################################################
    def test_empty_manifest_selection_fails(self):
        import subprocess
        from core.manifest_paths import kubeconform_paths
        script = homepage_settings.ROOT / 'platforms/setup/core/manifest_paths.py'
        with tempfile.TemporaryDirectory() as folder:
            apps = Path(folder)
            settings = apps / 'homepage/settings'
            settings.mkdir(parents=True)
            (settings / 'only.yml').write_text('value: true\n', encoding='utf8')
            for target in (apps, apps / 'missing', apps / 'empty'):
                if target.name == 'empty':
                    target.mkdir()
                with self.assertRaises(ValueError):
                    kubeconform_paths(target)
                result = subprocess.run([sys.executable, str(script), str(target)], capture_output=True)
                self.assertNotEqual(0, result.returncode)
                self.assertEqual(b'', result.stdout)

    ##################################################################################################################################################
    # test_all_application_directories_and_secret_coverageメソッド
    # 全配備先の再帰・値の混入と、Secretひな型の登録漏れを拒否する。
    ##################################################################################################################################################
    def test_all_application_directories_and_secret_coverage(self):
        from validate.validate_k8s_policy import directory_errors
        from security.application_secrets import desired
        source = homepage_settings.ROOT / 'platforms/kubernetes'
        applications = [doc for path in source.glob('argo-cd-apps-deployment*.yml') for doc in yaml.safe_load_all(path.read_text(encoding='utf8'))]
        self.assertEqual([], directory_errors(source, applications))
        for index, app in enumerate(applications):
            if app.get('kind') != 'Application':
                continue
            changed = copy.deepcopy(applications)
            spec = changed[index]['spec']
            for item in spec.get('sources', [spec.get('source', {})]):
                item['directory'] = {'recurse': True}
            self.assertTrue(directory_errors(source, changed))
        settings = valid_settings()
        settings['discord'] = {'url': 'https://example.invalid/fixture'}
        settings['smb'].update(username='fixture', password='fixture')
        expected = {(namespace, name) for namespace, name, data in desired(settings)}
        expected.add(('homepage', 'homepage-secret'))
        actual = {(doc['metadata']['namespace'], doc['metadata']['name']) for path in (source / 'apps/secrets').glob('*.yml') for doc in yaml.safe_load_all(path.read_text(encoding='utf8'))}
        self.assertEqual(expected, actual)
        for name in ('metallb', 'cloudflare'):
            for value in ('*', '*.yml'):
                changed = copy.deepcopy(applications)
                app = next(item for item in changed if item['metadata']['name'] == name)
                app['spec']['source']['directory'] = {'exclude': value}
                self.assertTrue(directory_errors(source, changed))
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'platforms/kubernetes'
            shutil.copytree(source, target)
            for relative in ('unexpected.yml', 'apps/metallb/values.yml', 'apps/cloudflare/monitor.json', 'apps/homepage/homepage.yml', 'apps/minecraft/minecraft-presentation.yml', 'apps/minecraft/minecraft-jars.lock.json'):
                path = target / relative
                path.write_text('value: true\n', encoding='utf8')
                self.assertTrue(directory_errors(target, applications))
                path.unlink()
                self.assertEqual([], directory_errors(target, applications))

    ##################################################################################################################################################
    # test_argo_directory_reads_only_manifest_rootメソッド
    # 既定と明示falseを許し、再帰・別の場所・重複・欠落を拒否する。
    ##################################################################################################################################################
    def test_argo_directory_reads_only_manifest_root(self):
        from validate.validate_k8s_policy import homepage_directory_valid
        documents = [doc for path in (homepage_settings.ROOT / 'platforms/kubernetes').glob('argo-cd-apps-deployment*.yml') for doc in yaml.safe_load_all(path.read_text(encoding='utf-8'))]
        self.assertTrue(homepage_directory_valid(documents))
        application = next(doc for doc in documents if doc.get('metadata', {}).get('name') == 'homepage')
        self.assertNotIn('directory', application['spec']['source'])
        for directory, expected in (({}, True), ({'recurse': False}, True), ({'recurse': True}, False), ({'recurse': 'false'}, False), (None, False)):
            changed = copy.deepcopy(application)
            changed['spec']['source']['directory'] = directory
            self.assertEqual(expected, homepage_directory_valid([changed]))
        changed = copy.deepcopy(application)
        changed['spec']['source']['path'] += '/site'
        self.assertFalse(homepage_directory_valid([changed]))
        self.assertFalse(homepage_directory_valid([application, application]))
        self.assertFalse(homepage_directory_valid([]))

    ##################################################################################################################################################
    # test_manifest_readers_ignore_site_but_check_parentメソッド
    # 画面用の不正YAMLを読み飛ばし、親の不正manifestは5つの入口で拒否する。
    ##################################################################################################################################################
    def test_manifest_readers_ignore_site_but_check_parent(self):
        import io
        from types import SimpleNamespace
        from validate import validate_capacity, validate_k8s_policy
        from maintenance import optional_services
        from confirmation.run import confirmation_readonly
        from network import public_security
        from validate.network.test_public_security import PublicSecurityTests, placement_resources
        security = PublicSecurityTests()
        security.setUp()
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            root = Path(folder)
            shutil.copytree(homepage_settings.ROOT / 'platforms/kubernetes', root / 'platforms/kubernetes')
            apps = root / 'platforms/kubernetes/apps'
            documents = [doc for path in apps.rglob('*.yml') for doc in yaml.safe_load_all(path.read_text(encoding='utf-8')) if isinstance(doc, dict) and 'kind' in doc]
            lookup = {(doc['kind'].lower(), doc.get('metadata', {}).get('namespace'), doc.get('metadata', {}).get('name')): doc for doc in documents}
            lookup.update(placement_resources(lookup))
            stack.enter_context(patch.object(public_security, 'ROOT', root))
            stack.enter_context(patch.object(public_security, 'resource', side_effect=lambda kind, name=None, namespace=None: {'items': [doc for doc in security.policies if doc['metadata']['namespace'] == namespace]} if kind == 'networkpolicy' else lookup[(kind, namespace, name)]))
            stack.enter_context(patch.object(confirmation_readonly, 'HERE', root / 'platforms/setup'))
            stack.enter_context(patch.object(confirmation_readonly, 'command', side_effect=lambda args: SimpleNamespace(stdout='[{"name":"fixture","namespace":"default"}]' if args[1] == 'list' else '')))
            stack.enter_context(patch.object(validate_k8s_policy, 'ROOT', apps))
            stack.enter_context(patch.object(validate_k8s_policy, 'REPO_ROOT', root))
            stack.enter_context(patch.object(validate_k8s_policy, 'DATABASE_MANIFEST', apps / 'mariadb-phpmyadmin/mariadb-phpmyadmin-mariadb-deployment.yml'))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            readers = [lambda: validate_capacity.calculate(root), confirmation_readonly.planned_resources, lambda: public_security.verify(security.settings), validate_k8s_policy.main]
            expected = [read() for read in readers]
            self.assertEqual(0, expected[-1])
            poisoned = [apps / relative / ('fixture.' + extension) for relative in ('homepage/site', 'homepage/settings', 'minecraft/settings') for extension in ('yml', 'yaml', 'json')]
            for file in poisoned:
                file.write_text('[invalid', encoding='utf-8')
            self.assertEqual(expected, [read() for read in readers])
            readers.append(lambda: optional_services.apply(root, {'features': {'discord': False}}))
            readers[-1]()
            self.assertTrue(all(file.read_text(encoding='utf-8') == '[invalid' for file in poisoned))
            (apps / 'homepage/fixture.yml').write_text('[invalid', encoding='utf-8')
            for read in readers:
                with self.assertRaises(yaml.YAMLError):
                    read()

    ##################################################################################################################################################
    # test_source_format_exclusions_keep_manifestsメソッド
    # 画像の整形は外し、既存資材と追加の書体資材を除外しない。
    ##################################################################################################################################################
    def test_source_format_exclusions_keep_manifests(self):
        import fnmatch
        import re
        root = homepage_settings.ROOT
        site = 'platforms/kubernetes/apps/homepage/site/'
        manifests = [path.relative_to(root).as_posix() for path in (root / 'platforms/kubernetes/apps/homepage').glob('*.yml')]
        required = {'homepage-' + name + '.yml' for name in ('assets', 'configuration', 'deployment', 'fonts', 'information', 'netpol')}
        actual = {Path(name).name for name in manifests}
        self.assertEqual(required, actual)
        self.assertLessEqual(sum((root / name).stat().st_size for name in manifests), 9000000)
        hooks = yaml.safe_load((root / '.pre-commit-config.yml').read_text(encoding='utf-8'))['repos'][0]['hooks']
        for hook in hooks:
            if hook['id'] in ('check-yaml', 'end-of-file-fixer', 'trailing-whitespace'):
                self.assertIsNotNone(re.search(hook['exclude'], site + 'images/icons/fixture.svg'))
                self.assertTrue(all(re.search(hook['exclude'], name) is None for name in manifests))
        excluded = yaml.safe_load((root / '.config/ansible-lint.yml').read_text(encoding='utf-8'))['exclude_paths']
        self.assertIn(site, excluded)
        self.assertFalse(any(name.startswith(prefix) for prefix in excluded for name in manifests))
        ignored = yaml.safe_load((root / '.config/yamllint.yml').read_text(encoding='utf-8'))['ignore'].splitlines()
        self.assertTrue(any(fnmatch.fnmatch(site + 'fixture.yml', pattern) for pattern in ignored))
        self.assertFalse(any(fnmatch.fnmatch(name, pattern) for pattern in ignored for name in manifests))

    ##################################################################################################################################################
    # test_svg_line_endingsメソッド
    # LFとCRLFで配布する画像と再起動用の値を一致させる。
    ##################################################################################################################################################
    def test_svg_line_endings(self):
        from maintenance.homepage_resources import write
        with self.fixture() as (root, choice):
            relative = 'platforms/kubernetes/apps/homepage'
            folder = root / relative
            shutil.copytree(homepage_settings.ROOT / relative, folder, dirs_exist_ok=True)
            icon = folder / 'site/images/icons/router.svg'
            lf = icon.read_bytes().replace(b'\r\n', b'\n')
            self.assertIn(b'\n', lf)
            icon.write_bytes(lf)
            write(root)
            expected = {p.name: p.read_bytes() for p in folder.glob('*.yml')}
            icon.write_bytes(lf.replace(b'\n', b'\r\n'))
            write(root)
            for name, content in expected.items():
                self.assertEqual(content, (folder / name).read_bytes(), name)

    ##################################################################################################################################################
    # test_generated_files_and_argo_restart_match_sourceメソッド
    # Git原本と生成物のずれを拒否し、表示変更がPodの再作成まで届くことを確かめる。
    ##################################################################################################################################################
    def test_generated_files_and_argo_restart_match_source(self):
        from maintenance.homepage_resources import write; from maintenance.homepage_resources import refresh_display_records
        with self.fixture() as (root, choice):
            relative = 'platforms/kubernetes/apps/homepage'
            shutil.copytree(homepage_settings.ROOT / relative, root / relative, dirs_exist_ok=True)
            original = {file.name:file.read_bytes() for file in (root / relative).glob('*.yml')}
            write(root)
            self.assertEqual(original, {file.name:file.read_bytes() for file in (root / relative).glob('*.yml')})
            config = yaml.safe_load(choice.read_text(encoding='utf-8'))
            config['title'] = 'Changed display'
            choice.write_text(yaml.safe_dump(config, allow_unicode=True), encoding='utf-8')
            write(root)
            self.assertNotEqual(original['homepage-configuration.yml'], (root / relative / 'homepage-configuration.yml').read_bytes())
            self.assertEqual(original['homepage-fonts.yml'], (root / relative / 'homepage-fonts.yml').read_bytes())
            logo = next((root / relative / 'site/images/icons').glob('*.svg'))
            logo.write_bytes(logo.read_bytes() + b'\n<!-- isolated logo change -->\n')
            write(root)
            self.assertEqual(original['homepage-fonts.yml'], (root / relative / 'homepage-fonts.yml').read_bytes())
            self.assertNotEqual(original['homepage-deployment.yml'], (root / relative / 'homepage-deployment.yml').read_bytes())
            lockfile = root / 'platforms/settings/versions.lock.json'
            shutil.copyfile((Path(__file__).resolve().parents[4] / 'platforms/settings/versions.lock.json'), lockfile)
            refresh_display_records(root)
            lock = json.loads(lockfile.read_text(encoding='utf-8'))
            references = json.dumps(lock['catalog'])
            for key in lock['extra']:
                if key.startswith('homepage-fixed-'):
                    self.assertIn(json.dumps(key), references)
            deployment = root / relative / 'homepage-deployment.yml'
            text = deployment.read_text(encoding='utf-8')
            import re
            text = re.sub(r'sha256:[a-f0-9]{64}', 'sha256:' + '0' * 64, text, count=1)
            deployment.write_text(text, encoding='utf-8')
            with self.assertRaises(ValueError):
                refresh_display_records(root)

    ##################################################################################################################################################
    # test_bundle_rejects_old_files_and_total_over_budgetメソッド
    # 旧ファイルの二重登録と9MB超過を実際のファイルで検出する。
    ##################################################################################################################################################
    def test_bundle_rejects_old_files_and_total_over_budget(self):
        from maintenance.homepage_resources import validate_bundle
        with self.fixture() as (root, _):
            relative = 'platforms/kubernetes/apps/homepage'
            shutil.copytree(homepage_settings.ROOT / relative, root / relative, dirs_exist_ok=True)
            validate_bundle(root)
            for name in ('homepage-environment.yml', 'homepage-fonts-noto-0.yml'):
                extra = root / relative / name
                extra.write_text('---\n', encoding='utf-8')
                with self.assertRaises(ValueError):
                    validate_bundle(root)
                extra.unlink()
            target = root / relative / 'homepage-fonts.yml'
            with target.open('ab') as handle:
                handle.write(b' ' * 9000000)
            with self.assertRaises(ValueError):
                validate_bundle(root)

    ##################################################################################################################################################
    # test_unknown_and_corrupt_backgroundメソッド
    # 未知名・パス指定・画像破損を拒否する。
    ##################################################################################################################################################
    def test_unknown_and_corrupt_background(self):
        for name in ('unknown', '../starlit-lake', ''):
            with self.assertRaises(ValueError):
                config.background(name)
        with self.fixture() as (root, _):
            assets = root / 'platforms/kubernetes/apps/homepage/site/images/backgrounds'
            file = assets / 'starlit-lake.webp'
            raw = bytearray(file.read_bytes())
            raw[-1] ^= 1
            file.write_bytes(raw)
            with self.assertRaises(ValueError):
                config.background('starlit-lake', assets)

    ##################################################################################################################################################
    # test_initial_29_and_empty_linkメソッド
    # 初期29件を維持し、未設定URLを架空のURLに置き換えない。
    ##################################################################################################################################################
    def test_initial_29_and_empty_link(self):
        with self.fixture() as (root, choice):
            value = yaml.safe_load(choice.read_text(encoding='utf-8'))
            value['links']['router'] = {'url': ''}
            choice.write_text(yaml.safe_dump(value), encoding='utf-8')
            rows = config.links(root)
            self.assertEqual(29, len(rows))
            self.assertEqual(29, len({row['id'] for row in rows}))
            self.assertEqual('', next(row['url'] for row in rows if row['id'] == 'router'))

    ##################################################################################################################################################
    # test_routes_share_one_public_sourceメソッド
    # 表示リンクと14経路が同じGitの公開名を参照する。
    ##################################################################################################################################################
    def test_routes_share_one_public_source(self):
        with self.fixture() as (root, choice):
            value = yaml.safe_load(choice.read_text(encoding='utf-8'))
            value['routes']['bluemap1']['hostname'] = 'map.example.invalid'
            choice.write_text(yaml.safe_dump(value), encoding='utf-8')
            current = homepage_public.settings({}, root)
            self.assertEqual(14, len(current['cloudflare']['hostnames']))
            self.assertEqual('https://map.example.invalid/', next(row['url'] for row in config.links(root) if row['id'] == 'bluemap1'))

    ##################################################################################################################################################
    # test_reject_executable_and_credential_urlsメソッド
    # 実際に読む公開設定でスクリプト・認証・秘密queryを拒否する。
    ##################################################################################################################################################
    def test_reject_executable_and_credential_urls(self):
        for url in ('javascript:alert(1)', 'https://' + 'user:password' + '@example.invalid/', 'https://example.invalid/?token=fixture', 'https://example.invalid/\\n'):
            with self.fixture() as (root, choice):
                value = yaml.safe_load(choice.read_text(encoding='utf-8'))
                value['links']['router'] = {'url': url}
                choice.write_text(yaml.safe_dump(value), encoding='utf-8')
                with self.assertRaises(ValueError):
                    config.links(root)

    ##################################################################################################################################################
    # test_private_values_not_in_configmapメソッド
    # 許可した公開値だけを生成し、passwordや任意の秘密項目を含めない。
    ##################################################################################################################################################
    def test_private_values_not_in_configmap(self):
        settings = valid_settings()
        settings['unused_private'] = 'synthetic-sentinel'
        output = json.dumps(homepage_settings.desired(settings))
        for forbidden in ('synthetic-sentinel', settings['applications']['homepage']['settings_password'], settings['databases']['root_password']):
            self.assertNotIn(forbidden, output)

    ##################################################################################################################################################
    # test_unknown_settings_have_names_onlyメソッド
    # ひな型にない項目と不正な型を、値を含まないエラーで拒否する。
    ##################################################################################################################################################
    def test_unknown_settings_have_names_only(self):
        for path in (('applications',), ('applications', 'homepage'), ('databases',), ('network', 'service_ips'), ('cloudflare', 'hostnames')):
            for invalid in ({'unknown': 'synthetic-secret'}, 'synthetic-secret'):
                settings = {}
                current = settings
                for key in path[:-1]:
                    current = current.setdefault(key, {})
                current[path[-1]] = invalid
                with self.subTest(path=path, invalid_type=type(invalid).__name__), self.assertRaises(ValueError) as caught:
                    config.validate_fields(settings)
                self.assertNotIn('synthetic-secret', str(caught.exception))
        config.validate_fields(valid_settings())

    ##################################################################################################################################################
    # test_empty_settings_fields_are_allowedメソッド
    # 任意項目の省略を許し、必須値の検査は既存の検査に任せる。
    ##################################################################################################################################################
    def test_empty_settings_fields_are_allowed(self):
        config.validate_fields({})

    ##################################################################################################################################################
    # test_background_changes_generated_configurationメソッド
    # Gitの背景変更が生成ConfigMapにも反映される。
    ##################################################################################################################################################
    def test_background_changes_generated_configuration(self):
        with self.fixture() as (root, choice):
            first = homepage_settings.desired(valid_settings(), root)
            value = yaml.safe_load(choice.read_text(encoding='utf-8'))
            value['background'] = 'flame-warrior'
            choice.write_text(yaml.safe_dump(value), encoding='utf-8')
            second = homepage_settings.desired(valid_settings(), root)
            self.assertNotEqual(first, second)

    ##################################################################################################################################################
    # test_only_password_is_runtime_secret_changeメソッド
    # 認証の変更を通し、公開設定や構成の秘密原本への二重指定を拒否する。
    ##################################################################################################################################################
    def test_only_password_is_runtime_secret_change(self):
        from maintenance import configuration_changes
        from security.ssh_keys import SetupError
        before = valid_settings()
        after = copy.deepcopy(before)
        after['applications']['homepage']['settings_password'] = 'different-synthetic-password'
        self.assertEqual(['applications.homepage.settings_password'], configuration_changes.changes(before, after))
        for key in ('title', 'links'):
            changed = copy.deepcopy(after)
            changed['applications']['homepage'][key] = 'not-allowed'
            with self.assertRaises(SetupError):
                configuration_changes.changes(before, changed)

    ##################################################################################################################################################
    # test_password_change_failure_and_resumeメソッド
    # 旧設定を退避し、認証反映が失敗したときは完了せず同じ変更で再開する。
    ##################################################################################################################################################
    def test_password_change_failure_and_resume(self):
        import apps
        from maintenance import configuration_changes as changes
        from security.ssh_keys import SetupError
        settings = valid_settings()
        after = copy.deepcopy(settings)
        after['applications']['homepage']['settings_password'] = 'different-synthetic-password'
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            state = Path(folder)
            (state / 'current-settings.yml').write_text(yaml.safe_dump(settings), encoding='utf-8')
            source = state / 'settings.yml'
            source.write_text(yaml.safe_dump(after), encoding='utf-8')
            (state / 'apps-ready').write_text('{}')
            (state / 'minecraft').mkdir()
            stack.enter_context(patch.object(apps, 'SETTINGS', source))
            backup = stack.enter_context(patch.object(changes, 'run_backup'))
            confirm = stack.enter_context(patch.object(changes, 'confirm'))
            stack.enter_context(patch.object(changes, 'configure_diagnostics'))
            stack.enter_context(patch.object(changes, 'distribute'))
            stack.enter_context(patch('maintenance.health_operations.notify'))
            seal = stack.enter_context(patch('security.application_secrets.apply', side_effect=SetupError('fixture failure')))
            with self.assertRaises(SetupError):
                changes.apply(after, state)
            self.assertFalse((state / 'settings-complete.json').exists())
            self.assertEqual(['backup'], json.loads((state / 'settings-pending.json').read_text())['complete'])
            original = source.read_bytes()
            source.write_bytes(original + b'\n')
            with self.assertRaises(SetupError):
                changes.apply(after, state)
            source.write_bytes(original)
            seal.side_effect = None
            changes.apply(after, state)
            self.assertFalse((state / 'settings-pending.json').exists())
            backup.assert_called_once()
            confirm.assert_called_once()
            changes.apply(after, state)
            self.assertEqual(2, seal.call_count)


if __name__ == '__main__':
    unittest.main()
