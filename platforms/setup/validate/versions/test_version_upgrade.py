######################################################################################################################################################
# ファイル   : test_version_upgrade.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import copy
import base64
from contextlib import ExitStack
import hashlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
import urllib.request
from unittest.mock import Mock, patch

import yaml
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from versions import upgrade
from versions import upgrade_runtime
from versions import version_catalog
from versions import version_compatibility
from versions import version_proposal
from versions import version_sources
from game.minecraft import minecraft_release
from versions import version_health
from validate.maintenance.test_optional_services import TemporaryWorkspace
from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[4]


######################################################################################################################################################
# VersionUpgradeTestsクラス
# 版のずれ、取得失敗、未承認、処理中断を注入し、変更前の停止と再開を確かめる。
######################################################################################################################################################
class VersionUpgradeTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_admin_copyメソッド
    # 管理元の更新が成功した後に限り、制御機のユーザー権限で設定を置き換える。
    ##################################################################################################################################################
    def test_admin_copy(self):
        from versions.upgrade_runtime import kubernetes_script
        script = kubernetes_script('ubuntu-101', '1.32.1', 'kubeadm')
        self.assertLess(script.index('kubeadm upgrade apply'), script.rindex('/etc/kubernetes/admin.conf'))
        self.assertIn('runuser -u "$SUDO_USER"', script)
        self.assertIn('chmod 600', script)
        self.assertIn('mv -fT', script)
        for node in ('ubuntu-201', 'ubuntu-301'):
            self.assertNotIn('admin.conf', kubernetes_script(node, '1.32.1', 'kubeadm'))
        self.assertNotIn('admin.conf', kubernetes_script('ubuntu-101', '1.32.1', 'kubelet'))
        import os
        import subprocess
        body = script.split('= "v${TARGET}" ]\n', 1)[1]
        fixture = '''set -eu
export HOME="$PWD" SUDO_USER=fixture TARGET=fixture
runuser() { shift 3; export CHANGE; "$@"; }
chmod() {
    command chmod "$@"
    if test "$CHANGE" = late; then echo added >> config; fi
}
export -f chmod
kubeadm() {
    if test "$2" = apply; then
        echo new > source
        if test "$1" = upgrade && test "$CHANGE" = yes; then echo added >> .kube/config; fi
    fi
}
'''
        if os.name == 'nt':
            fixture += 'stat() { echo "$(id -u):600"; }\nexport -f stat\n'
        for initial, edit, expected in (('old', 'no', 'new'), ('old\nother', 'no', 'old\nother'), ('old', 'yes', 'old\nadded'), ('old', 'late', 'old\nadded')):
            with self.subTest(initial=initial, edit=edit), tempfile.TemporaryDirectory() as temp:
                folder = Path(temp) / '.kube'
                folder.mkdir()
                config = folder / 'config'
                config.write_bytes((initial + '\n').encode())
                (Path(temp) / 'source').write_bytes(b'old\n')
                code = fixture + 'CHANGE=' + edit + '\n' + body.replace('/etc/kubernetes/admin.conf', './source')
                result = subprocess.run(['bash', '-s'], input=code.encode(), cwd=temp, capture_output=True)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(config.read_text(), expected + '\n')
                self.assertEqual(b'kubeconfig-drift' in result.stdout, expected != 'new')
                self.assertEqual(list(folder.iterdir()), [config])

    ##################################################################################################################################################
    # test_release_waits_for_push_and_both_assetsメソッド
    # push実行と公開途中のassetを待ち、別の失敗runがあっても完成したReleaseを使う。
    ##################################################################################################################################################
    def test_release_waits_for_push_and_both_assets(self):
        self.enterContext(patch("game.minecraft.minecraft_artifacts.verify_build"))
        from game.minecraft import minecraft_artifacts as artifacts
        import xml.etree.ElementTree as ET
        pom = ET.parse((Path(__file__).resolve().parents[4] / 'platforms/applications/minecraft/greetmate/pom.xml')).getroot()
        ns = {'m': 'http://maven.apache.org/POM/4.0.0'}
        version = pom.findtext('m:version', namespaces=ns)
        name = pom.findtext('m:artifactId', namespaces=ns) + '-' + version + '.jar'
        release = {'tag_name': 'v' + version, 'assets': [{'name': name, 'browser_download_url': 'https://example.invalid/jar'}, {'name': name + '.source.json', 'browser_download_url': 'https://example.invalid/proof'}]}
        incomplete = dict(release, assets=release['assets'][:1])
        calls = []
        replies = iter([None, incomplete, release])

        ##############################################################################################################################################
        # api 関数
        # 同じcommitのpush実行と、順にそろうReleaseを返す。
        ##############################################################################################################################################
        def api(path, token, **options):
            calls.append((path, options))
            if '/releases/' in path:
                value = next(replies)
                if value is None:
                    raise artifacts.urllib.error.HTTPError('https://example.invalid', 404, '', {}, None)
                return value
            return {'workflow_runs': [{'id': 1, 'head_sha': 'a' * 40, 'event': 'push', 'status': 'in_progress'}, {'id': 2, 'head_sha': 'a' * 40, 'status': 'completed', 'conclusion': 'failure'}]}
        content = b'synthetic-jar'
        proof = json.dumps({'source_tree': 'a' * 40, 'version': version, 'sha256': hashlib.sha256(content).hexdigest()}).encode()
        with TemporaryWorkspace() as temporary, patch.object(artifacts, 'command', return_value=SimpleNamespace(stdout=b'a' * 40)), patch.object(artifacts, 'github_api', side_effect=api), patch.object(artifacts, 'download', side_effect=[proof, content]), patch.object(artifacts.time, 'sleep'):
            self.assertEqual(content, artifacts.greetmate({'github': {'owner': 'fixture', 'repo': 'Linux', 'token': 'synthetic'}}, Path(temporary)))
        self.assertFalse(any(options.get('method') == 'POST' or 'event=' in path for path, options in calls))

    ##################################################################################################################################################
    # test_release_retries_only_old_failures_and_tracks_current_runsメソッド
    # 前回の失敗を除いて一度だけ起動し、今回の失敗は停止、実行中と成功済みは待つ。
    ##################################################################################################################################################
    def test_release_retries_only_old_failures_and_tracks_current_runs(self):
        self.enterContext(patch("game.minecraft.minecraft_artifacts.verify_build"))
        from game.minecraft import minecraft_artifacts as artifacts
        import xml.etree.ElementTree as ET
        pom = ET.parse((Path(__file__).resolve().parents[4] / 'platforms/applications/minecraft/greetmate/pom.xml')).getroot()
        ns = {'m': 'http://maven.apache.org/POM/4.0.0'}
        version = pom.findtext('m:version', namespaces=ns)
        name = pom.findtext('m:artifactId', namespaces=ns) + '-' + version + '.jar'
        content = b'synthetic-jar'
        proof = json.dumps({'source_tree': 'a' * 40, 'version': version, 'sha256': hashlib.sha256(content).hexdigest()}).encode()
        release = {'tag_name': 'v' + version, 'assets': [{'name': name, 'browser_download_url': 'https://example.invalid/jar'}, {'name': name + '.source.json', 'browser_download_url': 'https://example.invalid/proof'}]}
        for mode in ('retry-success', 'retry-failure', 'rerun-failure', 'active', 'prior-success', 'skipped', 'deferred-success'):
            with self.subTest(mode=mode):
                polls, dispatched = [], []
                old = {'id': 1, 'run_attempt': 1, 'head_sha': 'a' * 40, 'status': 'completed', 'conclusion': 'failure'}
                initial = [dict(old, status='in_progress')] if mode == 'active' else [dict(old, conclusion='success')] if mode == 'prior-success' else [old]
                if mode in ('skipped', 'deferred-success'):
                    initial = [dict(old, conclusion='skipped' if mode == 'skipped' else 'success', display_title='Preparation deferred')]

                ######################################################################################################################################
                # api 関数
                # 起動直後は前回だけを返し、今回のrunの反映遅延も再現する。
                ######################################################################################################################################
                def api(path, token, **options):
                    if '/releases/' in path:
                        polls.append(path)
                        if len(polls) >= 10:
                            return release
                        raise artifacts.urllib.error.HTTPError('https://example.invalid', 404, '', {}, None)
                    if path.endswith('/commits/main'):
                        return {'sha': 'a' * 40}
                    if options.get('method') == 'POST':
                        dispatched.append(options)
                        return None
                    if len(polls) < 9 or mode in ('active', 'prior-success', 'skipped', 'deferred-success'):
                        return {'workflow_runs': initial}
                    current = dict(old, id=2, conclusion='success' if mode in ('retry-success', 'skipped', 'deferred-success') else 'failure')
                    if mode == 'rerun-failure':
                        current.update(id=1, run_attempt=2)
                    return {'workflow_runs': [old, current]}
                with TemporaryWorkspace() as temporary, patch.object(artifacts, 'command', return_value=SimpleNamespace(stdout=b'a' * 40)), patch.object(artifacts, 'github_api', side_effect=api), patch.object(artifacts, 'download', side_effect=[proof, content]), patch.object(artifacts.time, 'sleep'):
                    if mode in ('retry-failure', 'rerun-failure'):
                        with self.assertRaisesRegex(SetupError, 'buildが失敗'):
                            artifacts.greetmate({'github': {'owner': 'fixture', 'repo': 'Linux', 'token': 'synthetic'}}, Path(temporary))
                        self.assertFalse((Path(temporary) / 'greetmate.jar').exists())
                    else:
                        self.assertEqual(content, artifacts.greetmate({'github': {'owner': 'fixture', 'repo': 'Linux', 'token': 'synthetic'}}, Path(temporary)))
                self.assertEqual(0 if mode in ('active', 'prior-success') else 1, len(dispatched))
                self.assertGreaterEqual(len(polls), 9)

    ##################################################################################################################################################
    # test_atomic_write_failure_preserves_original_and_retriesメソッド
    # 置換拒否では旧内容を保ち、一時ファイルを片付け、同じ書込みを再実行できる。
    ##################################################################################################################################################
    def test_atomic_write_failure_preserves_original_and_retries(self):
        from core import automation_runtime
        with TemporaryWorkspace() as temporary:
            path = Path(temporary) / 'settings.yml'
            path.write_bytes(b'old')
            for code in (5, 32):
                error = PermissionError('synthetic-sharing-error')
                error.winerror = code
                with patch.object(automation_runtime.os, 'replace', side_effect=error), self.assertRaises(PermissionError):
                    automation_runtime.private_write(path, b'new')
                self.assertEqual(b'old', path.read_bytes())
                self.assertEqual([path], list(path.parent.iterdir()))
            automation_runtime.private_write(path, b'new')
            self.assertEqual(b'new', path.read_bytes())

    ##################################################################################################################################################
    # test_settings_transfer_can_retry_failed_outputメソッド
    # 統合結果の保存失敗で今回の空フォルダを戻し、同じ引数で再実行する。
    ##################################################################################################################################################
    def test_settings_transfer_can_retry_failed_output(self):
        from tools import settings_transfer as transfer
        with TemporaryWorkspace() as temporary:
            root = Path(temporary)
            archive = root / 'archive.yml'
            archive.write_text('fixture: value\n')
            key = root / 'keys/ubuntu-101/id_ed25519'
            key.parent.mkdir(parents=True)
            key.write_text('synthetic')
            (root / 'known_hosts').write_text('synthetic')
            self.enterContext(patch.object(transfer, 'key_state', return_value=root))
            output = root / 'output/settings.yml'
            argv = ['transfer', 'reconcile', '--archive', str(archive), '--keys', str(root / 'keys'), '--output', str(output)]
            archive.chmod(0o600)
            with patch.object(sys, 'argv', argv), patch.object(transfer, 'private_file'), patch.object(transfer, 'select_ssh', return_value='synthetic'), patch.object(transfer, 'load_hosts', return_value=[{'name': 'ubuntu-101'}]), patch.object(transfer, 'ssh', return_value=b'current'), patch.object(transfer, 'reconcile', return_value=b'combined'), patch.object(transfer, 'private_directory', side_effect=lambda path: path.mkdir()):
                with patch.object(transfer, 'private_write', side_effect=PermissionError('synthetic')), self.assertRaises(PermissionError):
                    transfer.main()
                self.assertFalse(output.parent.exists())
                transfer.main()
                self.assertEqual(b'combined', output.read_bytes())
                argv[1] = 'restore'
                with patch.object(transfer, 'leaves', return_value=dict.fromkeys(transfer.FIELDS, 'synthetic')), patch.object(transfer, 'ssh') as restore:
                    transfer.main()
                    self.assertEqual(root / 'known_hosts', restore.call_args.args[2])
                    self.assertIn(str(key), restore.call_args.args[4])

    ##################################################################################################################################################
    # test_server_jar_download_has_public_https_and_dnsメソッド
    # 3つのPodのinit containerも、既存の公開HTTPSとDNSの許可を受ける。
    ##################################################################################################################################################
    def test_server_jar_download_has_public_https_and_dns(self):
        import ipaddress
        policies = list(yaml.safe_load_all(((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/minecraft/minecraft-netpol.yml')).read_text(encoding='utf-8')))
        for name in ('minecraft-proxy', 'minecraft-server1', 'minecraft-server2'):
            policy = next(item for item in policies if item and item.get('metadata', {}).get('name') == 'allow-' + name)
            self.assertEqual(name, policy['spec']['podSelector']['matchLabels']['app'])
            external = [rule for rule in policy['spec']['egress'] if {'protocol': 'TCP', 'port': 443} in rule.get('ports', [])]
            for address in ('8.8.8.8', '2606:4700::1111'):
                ip = ipaddress.ip_address(address)
                self.assertTrue(any(ip in ipaddress.ip_network(peer['ipBlock']['cidr']) and not any(ip in ipaddress.ip_network(value) for value in peer['ipBlock'].get('except', [])) for rule in external for peer in rule.get('to', []) if 'ipBlock' in peer))
        dns = next(item for item in policies if item and item.get('metadata', {}).get('name') == 'allow-dns')
        self.assertEqual({}, dns['spec']['podSelector'])
        self.assertTrue(any(port.get('port') == 53 for rule in dns['spec']['egress'] for port in rule['ports']))

    ##################################################################################################################################################
    # test_mixed_application_commits_require_same_versions_on_mainメソッド
    # 設定だけが異なる承認履歴を許し、別の採用版・履歴外・可変参照は拒否する。
    ##################################################################################################################################################
    def test_mixed_application_commits_require_same_versions_on_main(self):
        lock = self.lock()
        with patch.object(version_health, 'command', return_value=SimpleNamespace(returncode=0)), patch.object(upgrade, 'release_at', return_value=lock):
            self.assertTrue(version_health.equivalent_revision(lock, 'a' * 40, {}))
            changed = copy.deepcopy(lock)
            changed['versions']['yq'] = 'different'
            self.assertFalse(version_health.equivalent_revision(changed, 'a' * 40, {}))
        with patch.object(version_health, 'command', return_value=SimpleNamespace(returncode=1)), patch.object(upgrade, 'release_at') as read:
            self.assertFalse(version_health.equivalent_revision(lock, 'a' * 40, {}))
            self.assertFalse(version_health.equivalent_revision(lock, 'main', {}))
            read.assert_not_called()

    ##################################################################################################################################################
    # lockメソッド
    # 公開された正本だけを各試験の独立した入力にする。
    ##################################################################################################################################################
    def lock(self):
        return json.loads((ROOT / version_catalog.LOCK).read_text(encoding='utf-8'))

    ##################################################################################################################################################
    # test_health_compares_remote_history_without_local_mainメソッド
    # 手元にないmainも固定SHAで照合し、同じ版だけを許し、取得失敗と版ずれを分ける。
    ##################################################################################################################################################
    def test_health_compares_remote_history_without_local_main(self):
        lock = self.lock()
        settings = {'github': {'owner': 'fixture', 'repo': 'Linux'}}
        for mode in ('same', 'different', 'behind', 'diverged', 'wrong-base', 'mutable', 'missing', 'unavailable'):
            with self.subTest(mode=mode), TemporaryWorkspace() as temporary:
                candidate = 'main' if mode == 'mutable' else 'a' * 40
                deployed = copy.deepcopy(lock)
                if mode == 'different':
                    deployed['versions']['yq'] = 'different'
                calls = []

                ######################################################################################################################################
                # api 関数
                # GitHubだけにあるmainと履歴を返し、比較中の可変mainの再読取りを許さない。
                ######################################################################################################################################
                def api(config, path):
                    calls.append(path)
                    if path == '/commits/main':
                        return {'sha': 'b' * 40}
                    if path.startswith('/contents/'):
                        value = deployed if path.endswith('a' * 40) else lock
                        return {'content': base64.b64encode(json.dumps(value).encode()).decode()}
                    if path == '/compare/' + 'a' * 40 + '...' + 'b' * 40 + '?per_page=1':
                        if mode in ('missing', 'unavailable'):
                            raise version_health.urllib.error.HTTPError('https://example.invalid', 404 if mode == 'missing' else 503, '', {}, None)
                        return {'status': mode if mode in ('behind', 'diverged') else 'ahead', 'merge_base_commit': {'sha': ('c' if mode == 'wrong-base' else 'a') * 40}}
                    if '/actions/' in path:
                        return {'workflow_runs': []}
                    if '/pulls?' in path:
                        return []
                    self.fail('Unexpected API path')

                ######################################################################################################################################
                # resource 関数
                # 同じnode版と、設定変更でcommitが分かれたApplicationを返す。
                ######################################################################################################################################
                def resource(kind, **options):
                    if kind == 'nodes':
                        return {'items': [{'metadata': {'name': 'ubuntu-' + suffix}, 'status': {'nodeInfo': {'kubeletVersion': 'v' + lock['kubernetes']['version'], 'containerRuntimeVersion': 'containerd://' + lock['versions']['containerd']}}} for suffix in ('101', '201', '301')]}
                    return {'items': [{'spec': {'sources': [{'path': 'fixture', 'targetRevision': candidate}, {'ref': 'values', 'targetRevision': candidate}, {'path': 'new', 'targetRevision': 'b' * 40}]}}]}

                ######################################################################################################################################
                # command 関数
                # 手元のGit履歴の参照を失敗させ、Helmの読取りだけを許す。
                ######################################################################################################################################
                def command(argv, **options):
                    self.assertEqual('helm', argv[0])
                    return SimpleNamespace(stdout=json.dumps([{'name': 'argocd', 'chart': 'argo-cd-' + lock['versions']['argocd_chart']}, {'name': 'metallb', 'chart': 'metallb-' + lock['versions']['metallb_chart']}]))
                with patch.object(version_health, 'github', side_effect=api), patch.object(version_health.apps, 'resource', side_effect=resource), patch.object(version_health.apps, 'kubectl', return_value=SimpleNamespace(stdout='{"items": []}')), patch.object(version_health, 'command', side_effect=command), patch('maintenance.health_operations.security_notify') as notify:
                    state = Path(temporary)
                    version_health.check(settings, state)
                    if mode in ('missing', 'unavailable'):
                        self.assertFalse((state / 'version-health.json').exists())
                        self.assertEqual('FAILED', notify.call_args.args[2])
                        self.assertEqual('version-proposal', notify.call_args.args[1])
                    else:
                        result = json.loads((state / 'version-health.json').read_text())
                        self.assertEqual([] if mode == 'same' else ['application-commit'], result['drift'])
                        if mode == 'same':
                            notify.assert_not_called()
                        else:
                            self.assertEqual('version-drift', notify.call_args.args[1])
                    self.assertEqual(['application-commit'], version_health.actual(lock, 'b' * 40))
                self.assertEqual(0 if mode == 'mutable' else 1, sum('/compare/' in path for path in calls))
                self.assertEqual(1, calls.count('/commits/main'))

    ##################################################################################################################################################
    # test_remote_lock_reads_legacy_minecraft_at_same_commitメソッド
    # plugin台帳の不足を同じ固定commitで補い、可変参照は取得前に拒否する。
    ##################################################################################################################################################
    def test_remote_lock_reads_legacy_minecraft_at_same_commit(self):
        lock = self.lock()
        old = copy.deepcopy(lock)
        minecraft = old.pop('minecraft')
        replies = [{'content': base64.b64encode(json.dumps(value).encode()).decode()} for value in (old, minecraft)]
        with patch.object(version_health, 'github', side_effect=replies) as api:
            self.assertEqual(lock, version_health.remote_lock({}, 'a' * 40))
            self.assertTrue(all(call.args[1].endswith('?ref=' + 'a' * 40) for call in api.call_args_list))
            with self.assertRaises(SetupError):
                version_health.remote_lock({}, 'main')
            self.assertEqual(2, api.call_count)

    ##################################################################################################################################################
    # test_real_catalog_and_minecraft_guardsメソッド
    # 全写しを照合し、本体jarの検証を外したmanifestを許さない。
    ##################################################################################################################################################
    def test_real_catalog_and_minecraft_guards(self):
        self.assertEqual(0, version_catalog.synchronize())
        lock = self.lock()
        version_compatibility.verify_ranges(lock, lock)
        for filename in ('minecraft-deployment.yml', 'minecraft-proxy.yml'):
            path = ROOT / 'platforms/kubernetes/apps/minecraft' / filename
            if not path.exists():
                continue
            for document in yaml.safe_load_all(path.read_text(encoding='utf-8')):
                if not document or document.get('kind') != 'Deployment':
                    continue
                spec = document['spec']['template']['spec']
                server = next((item for item in spec['containers'] if any(env['name'] in ('PAPER_BUILD', 'BUNGEE_JAR_FILE') for env in item.get('env', []))), None)
                if server:
                    guard = next(item for item in spec['initContainers'] if item['name'] == 'verify-server-jar')
                    self.assertIn('sha256sum -c', guard['command'][2])
                    self.assertLess(guard['command'][2].index('sha256sum -c'), guard['command'][2].index('mv '))
                    self.assertTrue(next(item for item in server['volumeMounts'] if item['name'] == 'verified-server-jar')['readOnly'])

    ##################################################################################################################################################
    # test_catalog_detects_one_old_copy_and_unowned_versionメソッド
    # 写し1か所の旧版と、担当のない版の追加を別々に検出する。
    ##################################################################################################################################################
    def test_catalog_detects_one_old_copy_and_unowned_version(self):
        lock = self.lock()
        with TemporaryWorkspace() as temporary:
            root = Path(temporary)
            relatives = set(lock['catalog']['bindings']) | set(lock['catalog'].get('file_locks', {})) | {row['path'] for row in lock['catalog']['structured']} | set(version_catalog.GENERATED) | {version_catalog.LOCK, 'platforms/kubernetes/apps/minecraft/minecraft-jar-lock.yml'}
            for name in relatives:
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / name, target)
            listed = [root / name for name in relatives if name not in version_catalog.GENERATED and Path(name).name not in version_catalog.EXCLUDED_FILES]
            with patch.object(version_catalog, 'files', return_value=listed):
                self.assertEqual(0, version_catalog.synchronize(root))
                template = root / 'platforms/settings/settings_secret_template.yml'
                raw = template.read_bytes()
                template.write_bytes(raw.replace(lock['versions']['yq'].encode(), b'v0.0.1', 1))
                with self.assertRaises(SetupError):
                    version_catalog.synchronize(root)
                template.write_bytes(raw)
                with template.open('a', encoding='utf-8') as stream:
                    stream.write('\n# new dependency 92.81.73\n')
                with self.assertRaises(SetupError):
                    version_catalog.synchronize(root)

    ##################################################################################################################################################
    # test_range_minor_jump_and_missing_evidenceメソッド
    # minor飛越し、対応範囲外と未確認の部品をそれぞれ拒否する。
    ##################################################################################################################################################
    def test_range_minor_jump_and_missing_evidence(self):
        before = self.lock()
        self.assertFalse(version_compatibility.chart_kubernetes('>=1.37.0-0', '1.36.8'))
        self.assertTrue(version_compatibility.chart_kubernetes('>=1.34.0-0 <1.37.0', '1.36.8'))
        self.assertIsNone(version_compatibility.chart_kubernetes('^1.34', '1.36.8'))
        for version in ('1.38.1', '1.37.1', '1.35.9'):
            target = copy.deepcopy(before)
            target['kubernetes']['version'] = version
            version_proposal.derive(target)
            with self.subTest(version=version), self.assertRaises(SetupError):
                version_compatibility.verify(before, target)
        target = copy.deepcopy(before)
        target['versions']['calico'] = 'v3.34.0'
        with self.assertRaises(SetupError):
            version_compatibility.verify(before, target)
        target = copy.deepcopy(before)
        target['minecraft']['paper']['version'] = '26.4'
        with self.assertRaises(SetupError):
            version_compatibility.verify(before, target)

    ##################################################################################################################################################
    # test_download_failure_and_tampered_cacheメソッド
    # 取得の失敗や公表hashとの不一致では保存・反映へ進まない。
    ##################################################################################################################################################
    def test_download_failure_and_tampered_cache(self):
        with patch.object(version_sources, 'fetch', return_value=b'changed'):
            with self.assertRaises(SetupError):
                version_sources.artifact('https://example.invalid/artifact', 'a' * 64)
        with patch.object(version_sources, 'fetch', side_effect=OSError('synthetic-private-detail')):
            before = self.lock()
            before['sources'] = {'versions/calico': before['sources']['versions/calico']}
            after, reports = version_proposal.propose(before)
            self.assertEqual(before['versions'], after['versions'])
            self.assertEqual('held-fetch-or-compatibility', reports[0]['status'])
            self.assertNotIn('synthetic-private-detail', json.dumps(reports))
        with TemporaryWorkspace() as temporary:
            folder = Path(temporary)
            (folder / 'fixture').write_bytes(b'tampered')
            with patch.object(upgrade_runtime, 'fetch') as fetch:
                with self.assertRaises(SetupError):
                    upgrade_runtime.verified_artifact({'url': 'https://example.invalid/a', 'sha256': 'a' * 64}, folder, 'fixture')
                fetch.assert_not_called()

    ##################################################################################################################################################
    # test_duplicate_and_no_secret_in_proposalメソッド
    # 同じ候補の識別子が変わらず、例外の秘密をPRへ持ち出さない。
    ##################################################################################################################################################
    def test_duplicate_and_no_secret_in_proposal(self):
        before = self.lock()
        before['sources'] = {'versions/yq': before['sources']['versions/yq']}
        with patch.object(version_sources, 'candidate', side_effect=SetupError('SYNTHETIC_SECRET')):
            first, rows = version_proposal.propose(before)
            second, _ = version_proposal.propose(before)
        self.assertEqual(first['proposal']['fingerprint'], second['proposal']['fingerprint'])
        self.assertNotIn('SYNTHETIC_SECRET', json.dumps(rows))
        workflow = yaml.safe_load(((Path(__file__).resolve().parents[4] / '.github/workflows/version-proposal.yml')).read_text(encoding='utf-8'))
        publication = workflow['jobs']['publish']
        self.assertEqual('propose', publication['needs'])
        self.assertEqual({'checks': 'write'}, publication['permissions'])
        self.assertEqual("github.ref == 'refs/heads/main'", publication['if'])
        self.assertEqual('production', publication['environment'])
        self.assertNotIn('checkout@', str(publication))
        self.assertNotIn('secrets.', str(publication))
        self.assertIn('proposal-proof-', str(publication))
        self.assertIn('steps.binding.outputs.name', str(publication))
        steps = workflow['jobs']['propose']['steps']
        report = next(step for step in steps if step.get('id') == 'report')
        self.assertIn('result["fingerprint"] not in body', report['run'])
        self.assertIn('GITHUB_RUN_ATTEMPT', report['run'])
        self.assertNotIn('row["output"]', report['run'])
        pr = next(step for step in steps if step.get('uses', '').startswith('peter-evans/create-pull-request@'))
        self.assertEqual('automation/reviewed-versions', pr['with']['branch'])
        checkout = next(step for step in steps if step.get('uses', '').startswith('actions/checkout@'))
        self.assertEqual('main', checkout['with']['ref'])
        self.assertEqual('main', pr['with']['base'])
        refs = {'main': 'initial', 'test-result': 'csv', 'old-dependency': 'old'}
        refs.pop('old-dependency')
        for revision in ('first', 'next'):
            base = refs[checkout['with']['ref']]
            branch = pr['with']['branch']
            self.assertNotIn(branch, refs)
            self.assertNotIn(branch, ('main', 'test-result'))
            refs[branch] = (base, revision)
            refs[pr['with']['base']] = refs.pop(branch)[1]
        self.assertEqual({'main': 'next', 'test-result': 'csv'}, refs)
        self.assertNotIn('automerge', json.dumps(workflow))
        self.assertLess(next(i for i, step in enumerate(steps) if 'check_release.py' in step.get('run', '')), steps.index(pr))

    ##################################################################################################################################################
    # exerciseメソッド
    # 外部境界だけを模擬し、同じ保存計画の本体処理を最後まで実行する。
    ##################################################################################################################################################
    def exercise(self, decline=False, failure=False):
        lock = self.lock()
        before = copy.deepcopy(lock)
        before['versions']['yq'] = 'v4.55.0'
        settings = {'kubernetes': before['kubernetes'], 'versions': before['versions'], 'backup': {'keep_weekly': 2}}
        with TemporaryWorkspace() as temporary, ExitStack() as stack:
            state = Path(temporary)
            (state / 'cluster-uid').write_text('a' * 8 + '-aaaa-aaaa-aaaa-' + 'a' * 12)
            settings_path = state / 'settings.yml'
            settings_path.write_text(yaml.safe_dump(settings), encoding='utf-8')
            stack.enter_context(patch.object(upgrade.apps, 'SETTINGS', settings_path))
            stack.enter_context(patch.object(upgrade.argocd_apply, 'approved_revision', return_value='b' * 40))
            stack.enter_context(patch.object(upgrade.version_catalog, 'synchronize'))
            stack.enter_context(patch.object(upgrade, 'deployed_revision', return_value='a' * 40))
            stack.enter_context(patch.object(upgrade, 'release_at', return_value=before))
            stack.enter_context(patch.object(upgrade, 'validate_artifact_plan'))
            stack.enter_context(patch('operations.verify_configuration'))
            stack.enter_context(patch('versions.version_health.actual', return_value=[]))
            stack.enter_context(patch.object(upgrade.sys.stdin, 'isatty', return_value=True))
            stack.enter_context(patch('builtins.input', return_value='NO' if decline else 'UPGRADE'))
            backup = stack.enter_context(patch.object(upgrade, 'run_backup', return_value='20270103T000000Z-abcdef123456'))
            verify = stack.enter_context(patch.object(upgrade, 'verify_restore'))
            stack.enter_context(patch('backup.backup_cleanup.restore_check'))
            stack.enter_context(patch.object(upgrade, 'stage_jars', return_value={}))
            stack.enter_context(patch.object(upgrade, 'Quiesce', return_value=Mock()))
            stack.enter_context(patch.object(upgrade.minecraft_release, 'replace_plugins'))
            stack.enter_context(patch.object(upgrade.minecraft_release, 'replace_datapack'))
            stack.enter_context(patch.object(upgrade.minecraft_release.minecraft, 'maintenance_pod'))
            stack.enter_context(patch.object(upgrade.apps, 'kubectl'))
            for name in ('update_tools', 'update_dependencies', 'update_nodes'):
                stack.enter_context(patch.object(upgrade_runtime, name))
            platform = stack.enter_context(patch.object(upgrade_runtime, 'update_platform', side_effect=SetupError('injected') if failure == 'platform' else None))
            applications = stack.enter_context(patch.object(upgrade_runtime, 'update_applications', side_effect=SetupError('injected') if failure == 'applications' else None))
            if decline:
                with self.assertRaises(SetupError):
                    upgrade.run(settings, state)
                backup.assert_not_called()
                platform.assert_not_called()
                self.assertFalse((state / 'upgrade-pending.json').exists())
                return
            if failure == 'prepare':
                from backup.backup_cleanup import protect_upgrades
                write = upgrade.private_write

                ######################################################################################################################################
                # interrupt 関数
                # 写しより先に記録されたことを確認して開始記録で中断する。
                ######################################################################################################################################
                def interrupt(path, data):
                    if path.name.endswith('-settings.yml'):
                        self.assertTrue((path.parent / 'preparing.json').is_file())
                    if path.name == 'upgrade-pending.json':
                        raise OSError('interrupted')
                    write(path, data)
                with patch.object(upgrade, 'private_write', side_effect=interrupt), self.assertRaises(OSError):
                    upgrade.run(settings, state)
                backup.assert_not_called()
                receipt = next(state.glob('upgrades/*/preparing.json'))
                copies = list(receipt.parent.glob('*-settings.yml'))
                self.assertEqual(len(copies), 2)
                original = copies[-1].read_bytes()
                copies[-1].write_bytes(b'changed')
                with self.assertRaises(SetupError):
                    protect_upgrades(settings, state, set())
                self.assertTrue(all(path.exists() for path in copies))
                copies[-1].write_bytes(original)
                protect_upgrades(settings, state, set())
                self.assertFalse(any(path.exists() for path in [*copies, receipt]))
                return
            if failure:
                with self.assertRaises(SetupError):
                    upgrade.run(settings, state)
                if failure == 'platform':
                    applications.assert_not_called()
                plan = json.loads((state / 'upgrade-pending.json').read_text())
                self.assertEqual(failure, plan['phase'])
                self.assertEqual(2, len(list((state / 'upgrades' / plan['run']).glob('*-settings.yml'))))
                self.assertIn('verify-before', plan['complete'])
                self.assertNotIn(failure, plan['complete'])
                self.assertFalse((state / 'upgrade-complete.json').exists())
                platform.side_effect = None
                applications.side_effect = None
            upgrade.run(settings, state)
            self.assertTrue(json.loads((state / 'upgrade-complete.json').read_text())['complete'])
            self.assertFalse((state / 'upgrade-pending.json').exists())
            self.assertFalse(list(state.glob('upgrades/*/*-settings.yml')))
            self.assertGreater(json.loads((state / 'upgrade-complete.json').read_text())['rollback_until'], upgrade.time.time() + 13 * 86400)
            self.assertEqual(2, backup.call_count)
            self.assertEqual(2, verify.call_count)
            self.assertEqual(lock['versions'], yaml.safe_load(settings_path.read_bytes())['versions'])
            rollback = next((state / 'upgrades').glob('*/versions_rollback.yml'))
            self.assertEqual('v4.55.0', yaml.safe_load(rollback.read_bytes())['versions']['yq'])

    ##################################################################################################################################################
    # test_settings_before_pendingメソッド
    # 更新の開始記録に失敗した設定だけを照合後に回収する。
    ##################################################################################################################################################
    def test_settings_before_pending(self):
        self.exercise(failure='prepare')

    ##################################################################################################################################################
    # test_confirmation_decline_stops_before_backupメソッド
    # 確認を断ったときは退避も変更も開始しない。
    ##################################################################################################################################################
    def test_confirmation_decline_stops_before_backup(self):
        self.exercise(decline=True)

    ##################################################################################################################################################
    # test_failure_stops_next_phase_and_resumes_same_planメソッド
    # 基盤・アプリ更新の故障箇所を残し、完了済み退避を繰り返さず再開する。
    ##################################################################################################################################################
    def test_failure_stops_next_phase_and_resumes_same_plan(self):
        for phase in ('platform', 'applications'):
            with self.subTest(phase=phase):
                self.exercise(failure=phase)

    ##################################################################################################################################################
    # test_paper_only_stable_and_redirect_drops_credentialsメソッド
    # 新系列のBETAを飛ばし、配布先の転送へ認証を持ち出さない。
    ##################################################################################################################################################
    def test_paper_only_stable_and_redirect_drops_credentials(self):
        jar = {'url': 'https://example.invalid/paper.jar', 'checksums': {'sha256': 'a' * 64}}
        documents = [{'versions': {'26': ['26.3', '26.4']}}, [{'id': 99, 'channel': 'BETA'}], [{'id': 3, 'channel': 'STABLE', 'downloads': {'server:default': jar}}, {'id': 4, 'channel': 'ALPHA'}]]
        with patch.object(version_sources, 'json_document', side_effect=documents), patch.object(version_sources, 'artifact', return_value=({'sha256': 'a' * 64}, b'jar')):
            result = version_sources.paper({})
        self.assertEqual(('26.3', 3), (result['version'], result['build']))
        request = urllib.request.Request('https://api.github.com/test', headers={'Authorization': 'synthetic'})
        handler = version_sources.PublicRedirect()
        redirected = handler.redirect_request(request, None, 302, '', {}, 'https://example.invalid/asset')
        self.assertIsNone(redirected.get_header('Authorization'))
        with self.assertRaises(SetupError):
            handler.redirect_request(request, None, 302, '', {}, 'http://example.invalid/asset')

    ##################################################################################################################################################
    # test_rook_upgrade_keeps_existing_restricted_usersメソッド
    # 既存の4利用者だけを更新し、世代と許可済みのCeph名を保つ。
    ##################################################################################################################################################
    def test_rook_upgrade_keeps_existing_restricted_users(self):
        import orchestrate
        from validate.bootstrap.test_orchestrate import exports
        users = (
            ('CSI_RBD_NODE_SECRET_NAME', 'rbd', 'node'), ('CSI_RBD_PROVISIONER_SECRET_NAME', 'rbd', 'provisioner'),
            ('CSI_CEPHFS_NODE_SECRET_NAME', 'cephfs', 'node'), ('CSI_CEPHFS_PROVISIONER_SECRET_NAME', 'cephfs', 'provisioner')
        )
        names = {key: 'csi-' + family + '-' + role + '-production-test_pool' for key, family, role in users}
        content = exports() + 'export CEPHX_KEY_GENERATION=2\n' + ''.join('export ' + key + '=' + name + '\n' for key, name in names.items())
        settings = {'versions': self.lock()['versions'], 'storage': {'cephfs_name': 'test_pool', 'rbd_pool': 'test_pool'}}
        with TemporaryWorkspace() as temporary, ExitStack() as stack:
            root = Path(temporary)
            destination = root / 'rook-ceph-env.sh'
            destination.write_text(content, encoding='utf-8')
            stack.enter_context(patch.object(orchestrate, 'HERE', root))
            stack.enter_context(patch.object(orchestrate, 'verified_script', return_value=b'reviewed'))
            stack.enter_context(patch.object(orchestrate, 'load_hosts', return_value=[{'name': 'pve-01'}]))
            connection = stack.enter_context(patch.object(orchestrate, 'Connection'))
            connection.return_value.with_sudo.return_value = SimpleNamespace(returncode=0, stdout=content)
            orchestrate.rook_material(settings, root, root, upgrade=True)
            script = connection.return_value.with_sudo.call_args.args[1]
            self.assertEqual(4, script.count('--upgrade --run-as-user'))
            for name in names.values():
                user = 'client.' + name + '.2'
                self.assertLess(script.index('ceph auth get ' + user), script.index('--upgrade --run-as-user ' + user))
            destination.write_text(content.replace(names['CSI_RBD_NODE_SECRET_NAME'], 'client.admin'), encoding='utf-8')
            connection.reset_mock()
            with self.assertRaises(SetupError):
                orchestrate.rook_material(settings, root, root, upgrade=True)
            connection.return_value.with_sudo.assert_not_called()

    ##################################################################################################################################################
    # test_datapack_checks_every_file_before_writingメソッド
    # 一つのdatapackが管理外の内容なら、ほかのworldにも書き込まない。
    ##################################################################################################################################################
    def test_datapack_checks_every_file_before_writing(self):
        raw = ((Path(__file__).resolve().parents[4] / 'platforms/setup/game/minecraft/resource_datapack.py')).read_bytes()
        from game.minecraft import resource_datapack
        values = iter(list(resource_datapack.files().values()) + [b'foreign'])
        with patch.object(minecraft_release, 'command', return_value=SimpleNamespace(stdout=raw)), patch.object(minecraft_release.minecraft, 'read_file', side_effect=lambda *a: next(values)), patch.object(minecraft_release.minecraft, 'write_file') as write:
            with self.assertRaises(SetupError):
                minecraft_release.replace_datapack('a' * 40)
            write.assert_not_called()

    ##################################################################################################################################################
    # test_settings_preserves_other_values_and_commentsメソッド
    # 版だけを更新し、秘密やコメントを消さず、cloud imageの将来の入力も合わせる。
    ##################################################################################################################################################
    def test_settings_preserves_other_values_and_comments(self):
        lock = self.lock()
        content = yaml.safe_dump({'kubernetes': lock['kubernetes'], 'versions': lock['versions'], 'password': 'synthetic-value', 'proxmox': {'image': {'url': 'old', 'file': 'old'}}}) + '# retained\n'
        updated = upgrade.settings_content(content.encode(), lock)
        value = yaml.safe_load(updated)
        self.assertEqual('synthetic-value', value['password'])
        self.assertTrue(updated.endswith(b'# retained\n'))
        self.assertEqual(lock['extra']['cloud-image-url'], value['proxmox']['image']['url'])

    ##################################################################################################################################################
    # test_backup_cleanup_requires_same_pending_upgradeメソッド
    # 別世代の計画では復元試験資源を自動清掃しない。
    ##################################################################################################################################################
    def test_backup_cleanup_requires_same_pending_upgrade(self):
        from backup import backup_cleanup
        with TemporaryWorkspace() as temporary:
            state = Path(temporary)
            (state / 'upgrade-pending.json').write_text(json.dumps({'run': 'different', 'backup': 'different'}))
            with self.assertRaises((SetupError, FileNotFoundError)), patch.object(backup_cleanup, 'Remote') as remote:
                backup_cleanup.restore_check({}, state, '20270103T000000Z-abcdef123456', automatic=True, upgrade_run='20270103T000000Z-aaaaaaaaaaaa')
            remote.assert_not_called()

    ##################################################################################################################################################
    # test_public_version_requestメソッド
    # 公開の版情報に管理用の認証を送らない。
    ##################################################################################################################################################
    def test_public_version_request(self):
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.url = 'https://api.github.com/repos/fixture/Linux/commits/main'
        response.read.return_value = b'{"sha":"fixture"}'
        opener = Mock()
        opener.open.return_value = response
        with patch.object(version_health.urllib.request, 'build_opener', return_value=opener):
            version_health.github({'github': {'owner': 'fixture', 'repo': 'Linux', 'token': 'do-not-use-admin'}}, '/commits/main')
        request = opener.open.call_args.args[0]
        self.assertIsNone(request.get_header('Authorization'))

    ##################################################################################################################################################
    # test_version_request_failureメソッド
    # 回数制限や通信失敗は更新なしとせず、同じ失敗の通知を重ねない。
    ##################################################################################################################################################
    def test_version_request_failure(self):
        for code in (403, 429, 404, None):
            error = urllib.error.HTTPError('https://example.invalid', code, '', {}, None) if code else urllib.error.URLError('offline')
            with self.subTest(code=code), TemporaryWorkspace() as temporary, patch.object(version_health, 'github', side_effect=error), patch('maintenance.health_operations.security_notify') as notify:
                state = Path(temporary)
                for _ in range(2):
                    version_health.check({}, state)
                notify.assert_called_once()
                self.assertEqual('FAILED', notify.call_args.args[2])
                self.assertFalse((state / 'version-health.json').exists())

    ##################################################################################################################################################
    # test_upgrade_reads_public_releaseメソッド
    # 公開の配布物と証明を認証なしで取得し、失敗時に管理権限で再試行しない。
    ##################################################################################################################################################
    def test_upgrade_reads_public_release(self):
        verify = self.enterContext(patch('game.minecraft.minecraft_artifacts.verify_build'))
        from game.minecraft import minecraft_artifacts as artifacts
        import xml.etree.ElementTree as ET
        pom = ((Path(__file__).resolve().parents[4] / 'platforms/applications/minecraft/greetmate/pom.xml')).read_bytes()
        document = ET.fromstring(pom)
        namespace = {'m': 'http://maven.apache.org/POM/4.0.0'}
        version = document.findtext('m:version', namespaces=namespace)
        name = document.findtext('m:artifactId', namespaces=namespace) + '-' + version + '.jar'
        content = b'synthetic-jar'
        provenance = json.dumps({'source_tree': 'a' * 40, 'version': version, 'sha256': hashlib.sha256(content).hexdigest()}).encode()
        release = {'tag_name': 'v' + version, 'assets': [{'name': name, 'browser_download_url': 'https://example.invalid/jar'}, {'name': name + '.source.json', 'browser_download_url': 'https://example.invalid/proof'}]}
        settings = {'github': {'owner': 'fixture', 'repo': 'Linux', 'token': 'must-not-use-admin'}}
        for code in (200, 404, 403, 429, None):
            commands = [SimpleNamespace(stdout=pom), SimpleNamespace(stdout=b'a' * 40), SimpleNamespace(stdout=b'b' * 40)]
            with self.subTest(code=code), TemporaryWorkspace() as temporary, patch.object(artifacts, 'command', side_effect=commands), patch.object(artifacts, 'github_api', return_value=release) as api, patch.object(artifacts, 'download', side_effect=[provenance, content]) as fetch:
                if code == 200:
                    self.assertEqual(content, artifacts.greetmate(settings, Path(temporary), revision='b' * 40))
                    self.assertEqual([('https://example.invalid/proof', 65536), ('https://example.invalid/jar',)], [call.args for call in fetch.call_args_list])
                    verify.assert_called_once_with('/repos/fixture/Linux', '', 'a' * 40, hashlib.sha256(content).hexdigest(), rebuild=False)
                else:
                    api.side_effect = urllib.error.HTTPError('https://example.invalid', code, '', {}, None) if code else urllib.error.URLError('offline')
                    with self.assertRaisesRegex(SetupError, '非公開' if code == 404 else '通信'):
                        artifacts.greetmate(settings, Path(temporary), revision='b' * 40)
                    fetch.assert_not_called()
                    self.assertFalse((Path(temporary) / 'greetmate.jar').exists())
                api.assert_called_once_with('/repos/fixture/Linux/releases/tags/v' + version, '')

    ##################################################################################################################################################
    # test_chart_swapメソッド
    # 配布先、索引、配布物が固定版と違えば適用しない。
    ##################################################################################################################################################
    def test_chart_swap(self):
        from bootstrap import argocd_apply as apply
        lock = json.loads((ROOT / 'platforms/settings/versions.lock.json').read_bytes())
        for key in ('monitoring_chart', 'rook_chart', 'sealed_secrets_chart', 'smb_csi_chart'):
            source = lock['sources']['versions/' + key]
            row = lock['audit']['images'][key]
            row['sha256'] = hashlib.sha256(b'reviewed').hexdigest()
            chart = source['chart']
            item = dict(version=row['version'], digest=row['sha256'], urls=['archive.tgz'])
            index = yaml.safe_dump(dict(entries={chart: [item]})).encode()
            name = {'monitoring_chart': 'monitoring', 'rook_chart': 'rook-release', 'sealed_secrets_chart': 'sealed-secrets', 'smb_csi_chart': 'csi-driver-smb'}[key]
            app = dict(metadata=dict(name=name), spec=dict(source=dict(chart=chart, targetRevision=row['version'], repoURL=source['index'].rsplit('/', 1)[0])))
            for mode in ('match', 'changed', 'source', 'index'):
                with self.subTest(name=name, mode=mode):
                    app['spec']['source']['repoURL'] = 'https://example.invalid' if mode == 'source' else source['index'].rsplit('/', 1)[0]
                    data = [index if mode != 'index' else index.replace(row['sha256'].encode(), b'0' * 64), b'other' if mode == 'changed' else b'reviewed']
                    with patch.object(version_sources, 'fetch', side_effect=data) as fetch:
                        if mode == 'match':
                            apply.verify_chart(app, lock)
                        else:
                            with self.assertRaises(SetupError):
                                apply.verify_chart(app, lock)
                        self.assertEqual(fetch.call_count, {'source': 0, 'index': 1}.get(mode, 2))

    ##################################################################################################################################################
    # test_chart_deliveryメソッド
    # 初回と更新は適用前だけ検算し、監視は非同期で続ける。
    ##################################################################################################################################################
    def test_chart_delivery(self):
        from bootstrap import argocd_apply as apply
        import maintenance.optional_services as optional
        app = next(doc for doc in yaml.safe_load_all((ROOT / 'platforms/kubernetes/argo-cd-apps-deployment2.yml').read_bytes()) if doc['metadata']['name'] == 'rook-release')
        with patch.object(apply, 'approved_revision', return_value='a' * 40), patch.object(apply, 'command') as command:
            with patch.object(version_sources, 'fetch', side_effect=SetupError('changed')), self.assertRaises(SetupError):
                apply.main(['2', '--only', 'rook-release'])
            command.assert_not_called()
            with patch.object(apply, 'verify_chart') as verify:
                apply.main(['2', '--only', 'rook-release'])
                verify.assert_called_once()
            initial = yaml.safe_load(command.call_args.kwargs['data'])
            self.assertEqual(initial['spec']['syncPolicy'], app['spec']['syncPolicy'])
            tasks = yaml.safe_load((ROOT / 'platforms/setup/roles/control_plane/tasks/apps_extras.yml').read_bytes())
            task = next(task for task in tasks if task.get('register') == '_monitoring_sync')
            self.assertIn('sync monitoring --async', task['ansible.builtin.command'])
            self.assertIs(task['failed_when'], False)
        lock = self.lock()
        plan = dict(run='trial', commit='a' * 40, previous_commit='b' * 40, target_lock=lock, before_lock=lock)
        with ExitStack() as stack:
            stack.enter_context(patch.object(optional, 'enabled'))
            stack.enter_context(patch.object(optional, 'filter_documents', return_value=[app]))
            stack.enter_context(patch.object(apply, 'prepare_workers'))
            stack.enter_context(patch.object(upgrade_runtime.apps, 'kubectl', return_value=Mock(stdout=b'contexts: []')))
            stack.enter_context(patch.object(upgrade_runtime, 'private_write'))
            stack.enter_context(patch.object(upgrade_runtime.apps, 'resource', return_value=dict(status=dict(sync=dict(status='Synced'), health=dict(status='Healthy')))))
            stack.enter_context(patch.object(version_sources, 'fetch', side_effect=SetupError('changed')))
            calls = stack.enter_context(patch.object(upgrade_runtime, 'command'))
            with self.assertRaises(SetupError):
                upgrade_runtime.update_applications({}, plan, Mock())
            calls.assert_not_called()
            fetched = version_sources.fetch
            fetched.reset_mock()
            row = lock['audit']['images']['rook_chart']
            row['sha256'] = hashlib.sha256(b'old').hexdigest()
            target = copy.deepcopy(lock)
            plan['target_lock'] = target
            origin = target['sources']['versions/rook_chart']
            url = origin['index'].rsplit('/', 1)[0] + '/archive.tgz'
            target['upgrade_artifacts']['rook_chart'] = dict(url=url, sha256=hashlib.sha256(b'new').hexdigest())
            index = lambda data: yaml.safe_dump(dict(entries={'rook-ceph': [dict(version=row['version'], urls=[url], digest=hashlib.sha256(data).hexdigest())]})).encode()
            fetched.side_effect = [index(b'new'), b'new']
            upgrade_runtime.update_applications({}, plan, Mock())
            self.assertEqual(fetched.call_count, 2)
            self.assertEqual([call.args[0][2] for call in calls.call_args_list], ['sync', 'wait'])
            self.assertIn('rook-release', plan['applications'])
            deployed = next(call for call in upgrade_runtime.apps.kubectl.call_args_list if 'data' in call.kwargs)
            self.assertTrue(list(yaml.safe_load_all(deployed.kwargs['data']))[1]['spec']['syncPolicy']['automated'])


if __name__ == '__main__':
    unittest.main()
