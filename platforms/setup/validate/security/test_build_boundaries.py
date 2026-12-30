######################################################################################################################################################
# ファイル   : test_build_boundaries.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import ast
import base64
import copy
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import jinja2
import yaml

HERE = Path(__file__).parent.resolve()
ROOT = Path(__file__).resolve().parents[4]
SETUP = ROOT / 'platforms/setup'
sys.path.insert(0, str(SETUP))
BASH = shutil.which('bash')
ENV = jinja2.Environment(autoescape=jinja2.select_autoescape(default_for_string=False), undefined=jinja2.StrictUndefined)
ENV.filters.update(
    quote=lambda value: shlex.quote(str(value)),
    to_json=json.dumps,
    regex_replace=lambda value, pattern, replacement: re.sub(pattern, replacement, value),
)
ENV.filters['b64encode'] = lambda value: base64.b64encode(value.encode()).decode()


######################################################################################################################################################
# tasks 関数
# 実際のroleのタスク定義を読む。
######################################################################################################################################################
def tasks(name):
    return yaml.safe_load((SETUP / 'roles' / name).read_text(encoding='utf-8-sig'))


######################################################################################################################################################
# task 関数
# 名前で対象のタスクを選ぶ。
######################################################################################################################################################
def task(name, title):
    return next(t for t in tasks(name) if t['name'] == title)


######################################################################################################################################################
# shell 関数
# 外部通信を模擬に置き換えたshellを一時フォルダで実行する。
######################################################################################################################################################
def shell(source, work):
    return subprocess.run([BASH, '-s'], input=source, text=True, encoding='utf-8', capture_output=True, cwd=work, timeout=15)


######################################################################################################################################################
# SecurityRegressionクラス
# 構築時の入力境界、一時資材、認証の守りを確認する。
######################################################################################################################################################
class SecurityRegression(unittest.TestCase):
    ##################################################################################################################################################
    # test_registry_and_restoreメソッド
    # 公式レジストリの区切りが異なれば退避・復元を始めない。
    ##################################################################################################################################################
    def test_registry_and_restore(self):
        from backup import backup_etcd, encryption_backup
        from security.ssh_keys import SetupError
        from unittest.mock import Mock
        for host in ('registryXk8s.io', 'registry.k8sXio'):
            image = host + '/etcd@sha256:' + 'a' * 64
            status = {'imageID':image}
            pod = {'spec':{'nodeName':'ubuntu-101'}, 'metadata':{'labels':{'component':'etcd'}}, 'status':{'containerStatuses':[status]}}
            remote = Mock()
            remote.run.return_value.stdout = json.dumps({'status':{'repoDigests':[image]}})
            with patch.object(backup_etcd, 'resource', return_value=pod), patch.object(encryption_backup, 'export', side_effect=AssertionError('registry accepted')):
                for status['imageID'] in (image, 'sha256:' + 'b' * 64):
                    with self.subTest(host=host, image=status['imageID']), self.assertRaises(SetupError):
                        backup_etcd.export(None, remote, 'fixture', {})
            with self.subTest(restore=host), patch.object(backup_etcd, 'kubectl', side_effect=AssertionError('registry accepted')), self.assertRaises(SetupError):
                backup_etcd.restore_test(None, 'fixture', {'image':image}, 'linux-restore-fixture')
            with self.subTest(api=host), self.assertRaises(SetupError):
                encryption_backup.containers({'image':image.replace('/etcd@', '/kube-apiserver@')})

    ##################################################################################################################################################
    # test_api_registryメソッド
    # 実行中のAPIと配布元候補の両方でホスト名を照合する。
    ##################################################################################################################################################
    def test_api_registry(self):
        from backup import encryption_backup as api
        from unittest.mock import Mock
        from security.ssh_keys import SetupError
        canary = {'metadata':{'annotations':{'linux-setup-purpose':'encryption-check'}}, 'data':{'check':base64.b64encode(bytes(32)).decode()}}
        encoded = {'count':1, 'kvs':[{'value':base64.b64encode(b'k8s:enc:aescbc:v1:initial:').decode()}]}
        for host in ('registry.k8s.io', 'registry-k8s.io', 'registry.k8s-io'):
            image = host + '/kube-apiserver@sha256:' + 'a' * 64
            for current in (image, 'sha256:' + 'b' * 64):
                pod = {'spec':{'nodeName':'ubuntu-101'}, 'metadata':{'labels':{'component':'kube-apiserver'}}, 'status':{'containerStatuses':[{'imageID':current}]}}
                remote = Mock()
                remote.run.side_effect = [Mock(stdout='{}'), Mock(stdout=json.dumps({'status':{'repoDigests':[image]}}))]
                with self.subTest(host=host, image=current), patch.object(api, 'resource', return_value=pod), patch.object(api, 'validate'), patch.object(api, 'kubectl', side_effect=[Mock(stdout=json.dumps(item)) for item in (canary, encoded)]):
                    if host == 'registry.k8s.io':
                        self.assertEqual(image, api.export(Mock(), remote, 'fixture')['image'])
                    else:
                        with self.assertRaises(SetupError):
                            api.export(Mock(), remote, 'fixture')

    ##################################################################################################################################################
    # test_private_recordsメソッド
    # 既存の一時名に触れずに構築・解体の記録を更新する。
    ##################################################################################################################################################
    def test_private_records(self):
        from teardown import host_baseline
        from teardown import teardown, teardown_remote
        for save in (host_baseline.save, teardown.save):
            with self.subTest(save=save), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'record.json'
                stale = path.with_suffix('.new')
                stale.write_bytes(b'preserve')
                save(path, {'fixture':True})
                self.assertEqual(b'preserve', stale.read_bytes())
                self.assertTrue(json.loads(path.read_text())['fixture'])
        with tempfile.TemporaryDirectory() as folder:
            receipt = Path(folder) / 'receipt.json'
            stale = receipt.with_suffix('.new')
            stale.write_bytes(b'preserve')
            with patch.object(teardown_remote, 'Path', return_value=receipt), patch.object(teardown_remote, 'remove_recorded'):
                teardown_remote.cleanup_receipt({'name':'pve-02','cleanup':{}})
            self.assertEqual(b'preserve', stale.read_bytes())
            self.assertEqual({'name':'pve-02'}, json.loads(receipt.read_text()))

    ##################################################################################################################################################
    # test_askpass_only_helperメソッド
    # 初回のSSH認証中もパスワードをファイルに保存しない。
    ##################################################################################################################################################
    def test_askpass_only_helper(self):
        from security import ssh_keys
        with tempfile.TemporaryDirectory() as folder:
            connection = ssh_keys.Connection(Path(folder))

            ##########################################################################################################################################
            # observe 関数
            # SSH起動時点で残っているファイルを確認する。
            ##########################################################################################################################################
            def observe(host, user, options, command, script, env):
                files = [p for p in Path(folder).rglob('*') if p.is_file()]
                self.assertEqual([Path(env['SSH_ASKPASS'])], files)
                self.assertNotIn(host['root_password'], files[0].read_text())
            with patch.object(connection, '_run', side_effect=observe):
                connection.with_root_password({'root_password':'synthetic-only'}, 'true')

    ##################################################################################################################################################
    # test_service_hostsメソッド
    # URLのパスと似た名前をホストとして扱わない。
    ##################################################################################################################################################
    def test_service_hosts(self):
        from confirmation.run.confirmation_collect import service_auth
        from confirmation.external.confirmation_external_repository import source_names
        from unittest.mock import MagicMock
        opener = MagicMock()
        response = opener.open.return_value.__enter__.return_value
        response.status, response.read.return_value = 200, b'{}'
        with patch('urllib.request.build_opener', return_value=opener), patch('confirmation.run.confirmation_evidence.installed', return_value=True) as installed:
            self.assertEqual({'O13-07':True}, service_auth({'discord':{'url':'https://discord.com/api.cloudflare.com'}}, numbers=['O13-07']))
            installed.assert_called_once()
            installed.return_value = False
            self.assertEqual({'O13-07':False}, service_auth({'discord':{'url':'https://discord.com/api.cloudflare.com'}}, numbers=['O13-07']))
            self.assertEqual({'O13-05':False}, service_auth({'cloudflare':{'api_token':'fixture'}}, numbers=['O13-05']))
        urls = [
            'https://notgithub.com/u/wrong', 'https://example.invalid/github.com/u/fake',
            'git@github.com:u/one.git', 'https://GitHub.com/u/two.git?ref=branch', 'ssh://git@github.com/u/three.git'
        ]
        names = source_names({'urls':urls})
        self.assertEqual(sorted(['linux','windows','minecraft','one','two','three']), names)

    ##################################################################################################################################################
    # test_settings_diagnosticsメソッド
    # 設定値や未知の項目名をエラーに含めない。
    ##################################################################################################################################################
    def test_settings_diagnostics(self):
        from validate.crosscutting.test_validate_settings import valid_settings, ValidateSettingsDnsTest
        checker = ValidateSettingsDnsTest()
        marker = 'synthetic-invalid-address'
        data = valid_settings()
        data['network']['gateway'] = marker
        data[marker] = data['applications']['homepage']['settings_password']
        for args in ([], [marker]):
            code, text = checker.run_validation(data, args)
            self.assertNotEqual(0, code)
            self.assertNotIn(marker, text)
        template = yaml.safe_load((ROOT / 'platforms/settings/settings_secret_template.yml').read_text(encoding='utf-8'))
        self.assertNotIn('router', template)
        data = valid_settings()
        self.assertEqual(0, checker.run_validation(data)[0])
        for legacy in (None, {}, {'username': marker}, {'password': marker}):
            code, text = checker.run_validation(dict(data, router=legacy))
            self.assertEqual(1, code)
            self.assertIn('router', text)
            self.assertNotIn(marker, text)
        self.assertNotIn('version_read_token', template['github'])
        for key in ('github.version_read_token', 'security.credential_expiry.github_version_read'):
            for value in (None, '', marker):
                data = valid_settings()
                section = data
                for name in key.split('.')[:-1]:
                    section = section.setdefault(name, {})
                section[key.split('.')[-1]] = value
                code, text = checker.run_validation(data)
                self.assertEqual(1, code)
                self.assertIn(key, text)
                self.assertNotIn(marker, text)

    ##################################################################################################################################################
    # test_settings_handoverメソッド
    # 設定の配置で既存の一時名を上書きしない。
    ##################################################################################################################################################
    def test_settings_handover(self):
        from proxmox import SETTINGS, SETTINGS_SCOPED
        with tempfile.TemporaryDirectory() as folder:
            stale = Path(folder) / 'fixture.new'
            stale.write_bytes(b'preserve')
            script = "set -eu\nSETTINGS_TEXT='fixture\n'\n" + SETTINGS.replace('$HOME/Linux/platforms/settings/settings_secret.yml', 'fixture')
            for _ in range(2):
                result = shell(script, folder)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(b'fixture\n', (Path(folder) / 'fixture').read_bytes())
                self.assertEqual(b'preserve', stale.read_bytes())
            scoped = SETTINGS_SCOPED.replace('$HOME/Linux/platforms/settings/settings_secret.yml', 'fixture')
            self.assertNotEqual(0, shell('SETTINGS_TEXT=value\n' + scoped, folder).returncode)
            stale.unlink()
            self.assertEqual(0, shell('SETTINGS_TEXT=value\n' + scoped, folder).returncode)
            self.assertEqual(b'value', (Path(folder) / 'fixture').read_bytes())

    ##################################################################################################################################################
    # test_settings_checkメソッド
    # 照合ごとにsaltを替え、改行を含む原本の相違を拒否する。
    ##################################################################################################################################################
    def test_settings_check(self):
        from proxmox import settings_check
        value = b'synthetic-setting\n'
        command = settings_check(value)
        self.assertNotEqual(command, settings_check(value))
        self.assertNotIn(value.decode().strip(), command)
        self.assertIn('scrypt', command)
        self.assertIn('python3 - "$original"', settings_check(value, original=True))
        self.assertIn('python3 - "$HOME/Linux/platforms/settings/settings_secret.yml"', command)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'fixture'
            for content, valid in ((value, True), (value.strip(), False)):
                path.write_bytes(content)
                result = subprocess.run([sys.executable, '-', str(path)], input=''.join(command.splitlines(True)[1:-1]), text=True, capture_output=True)
                self.assertEqual(valid, result.returncode == 0, result.stderr)
                self.assertFalse(result.stdout)

    ##################################################################################################################################################
    # test_private_creationメソッド
    # 認証値をファイルに置かず、既存の補助ファイルと一時ファイルを上書きしない。
    ##################################################################################################################################################
    def test_private_creation(self):
        from security import node_guard, ssh_keys
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            stale = root / 'rules.new'
            stale.write_bytes(b'preserve')
            with patch.object(tempfile, 'mkstemp', wraps=tempfile.mkstemp) as create:
                node_guard.write(root / 'rules', 'body')
            create.assert_called_once()
            self.assertEqual(root, create.call_args.kwargs['dir'])
            self.assertEqual('body', (root / 'rules').read_text())
            self.assertEqual(b'preserve', stale.read_bytes())
            (root / 'rules').unlink()
            helper = root / 'askpass'
            value = "fixture $'\\!"
            env = ssh_keys.askpass_environment(root, value)
            self.assertEqual([helper, stale], sorted(root.iterdir()))
            self.assertNotIn(value, helper.read_text())
            result = subprocess.run(['bash', helper.name], cwd=root, env=env, capture_output=True, check=True)
            self.assertEqual(value.encode() + b'\n', result.stdout)
            with self.assertRaises(FileExistsError):
                ssh_keys.askpass_environment(root, value)
            if os.name == 'posix':
                self.assertEqual(0o700, helper.stat().st_mode & 0o777)
            stale.unlink()
            node_guard.write(root / 'rules', 'body')
            if os.name == 'posix':
                self.assertEqual(0o600, (root / 'rules').stat().st_mode & 0o777)

    ##################################################################################################################################################
    # test_tls_floorメソッド
    # 環境の既定値に頼らずTLSの下限を指定する。
    ##################################################################################################################################################
    def test_tls_floor(self):
        from security import ssh_keys
        with patch.object(ssh_keys.ssl, 'get_server_certificate'), patch.object(ssh_keys.ssl, 'SSLContext'):
            context = ssh_keys.web_shell_context({'ip':'192.0.2.1'})
            self.assertEqual(ssh_keys.ssl.TLSVersion.TLSv1_2, context.minimum_version)

    ##################################################################################################################################################
    # test_containerd_has_no_predictable_temp_and_keeps_configメソッド
    # 固定一時パスを使わず、cgroup以外の設定を保持する。
    ##################################################################################################################################################
    def test_containerd_has_no_predictable_temp_and_keeps_config(self):
        rows = tasks('common/tasks/k8s_packages.yml')
        write = next(t['ansible.builtin.copy'] for t in rows if t.get('ansible.builtin.copy', {}).get('dest') == '/etc/containerd/config.toml')
        self.assertIn('content', write)
        self.assertNotIn('src', write)
        read = next(t for t in rows if t.get('register') == '_containerd_defaults')
        self.assertEqual(['containerd', 'config', 'default'], read['ansible.builtin.command']['argv'])
        self.assertNotIn('failed_when', read)
        source = '[plugins]\n SystemdCgroup = false\n other = "preserved"'
        actual = ENV.from_string(write['content']).render(_containerd_defaults={'stdout': source})
        self.assertEqual(source.replace('SystemdCgroup = false', 'SystemdCgroup = true') + '\n', actual)

    ##################################################################################################################################################
    # test_helm_stage_is_random_and_always_cleanedメソッド
    # 乱数フォルダの生成と成功・失敗時の回収を確認する。
    ##################################################################################################################################################
    def test_helm_stage_is_random_and_always_cleaned(self):
        rows = tasks('control_plane/tasks/apps_base.yml')
        block = next(t for t in rows if any(x.get('register') == '_helm_staging' for x in t.get('block', [])))
        create = next(t for t in block['block'] if t.get('register') == '_helm_staging')
        self.assertEqual('directory', create['ansible.builtin.tempfile']['state'])
        self.assertNotIn('path', create['ansible.builtin.tempfile'])
        cleanup = block['always'][0]
        self.assertEqual('absent', cleanup['ansible.builtin.file']['state'])
        self.assertEqual('{{ _helm_staging.path }}', cleanup['ansible.builtin.file']['path'])
        for failure_at in (None, 0, 2, 5):
            removed = []
            try:
                for index, _ in enumerate(block['block']):
                    if index == failure_at:
                        raise OSError('synthetic')
            except OSError:
                pass
            finally:
                removed.append(ENV.from_string(cleanup['ansible.builtin.file']['path']).render(_helm_staging={'path': 'owned-random-stage'}))
            self.assertEqual(['owned-random-stage'], removed)

    ##################################################################################################################################################
    # test_metallb_failure_and_success_cleanupメソッド
    # 疎通の成否と入力記号にかかわらず、一時ファイルを回収する。
    ##################################################################################################################################################
    def test_metallb_failure_and_success_cleanup(self):
        source = task('control_plane/tasks/apps_base.yml', 'MetalLB webhook 到達性を全 k8s node から確認')['ansible.builtin.shell']
        self.assertNotIn('/tmp/metallb-webhook-', source)
        rendered = ENV.from_string(source).render(
            _metallb_webhook_info={
                'service_ip': '127.0.0.1',
                'service_port': 1,
                'endpoint_ip': '127.0.0.1',
                'endpoint_port': 1,
                'endpoint_node': 'synthetic',
            }
        )
        for code in (0, 1, 124):
            with tempfile.TemporaryDirectory(dir=HERE, prefix='automation-probe-') as directory:
                # timeoutを手元で模擬し、どちらの分岐でもソケットを開かない。
                pre = 'set -e\nTMPDIR="$PWD"\nexport TMPDIR\ntimeout(){ return ' + str(code) + '; }\n'
                result = shell(pre + rendered, directory)
                self.assertEqual(code != 0, result.returncode != 0, result.stderr)
                self.assertEqual([], list(Path(directory).iterdir()))
        with tempfile.TemporaryDirectory(dir=HERE, prefix='automation-probe-data-') as directory:
            value = '$(printf changed > marker)'
            rendered = ENV.from_string(source).render(
                _metallb_webhook_info={'service_ip': value, 'service_port': 1, 'endpoint_ip': value, 'endpoint_port': 1, 'endpoint_node': value}
            )
            result = shell('TMPDIR="$PWD"; export TMPDIR\ntimeout(){ return 0; }\n' + rendered, directory)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertFalse((Path(directory) / 'marker').exists())
        self.assertNotIn('bash -c "</dev/tcp/${host}/${port}"', source)

    ##################################################################################################################################################
    # test_felix_current_is_data_not_shell_or_yamlメソッド
    # Felixの値を命令として実行せずYAMLの値として保存する。
    ##################################################################################################################################################
    def test_felix_current_is_data_not_shell_or_yaml(self):
        source = task('control_plane/tasks/init.yml', 'Calico Felix checksum offload workaround を設定（CP[0] のみ）')['ansible.builtin.shell']
        values = ['Other=true', 'semi;colon', 'quote"value', "single'quote", 'line\nnext', '-option', '$(printf changed > marker)']
        for value in values:
            with self.subTest(value=values.index(value)), tempfile.TemporaryDirectory(dir=HERE, prefix='automation-felix-') as directory:
                rendered = ENV.from_string(source).render(
                    _calico_felix_current={'stdout': value}, _calico_felix_api_version='crd.projectcalico.org/v1'
                )
                result = shell('kubectl(){ cat; }\npython3(){ python "$@"; }\n' + rendered, directory)
                self.assertEqual(0, result.returncode, result.stderr)
                document = yaml.safe_load(result.stdout)
                expected = value.replace('\n', ',') + ',ChecksumOffloadBroken=true'
                self.assertEqual(expected, document['spec']['featureDetectOverride'])
                self.assertFalse((Path(directory) / 'marker').exists())

    ##################################################################################################################################################
    # test_repository_setting_is_argument_not_shell_or_pythonメソッド
    # repositoryの記号や改行から別の命令を実行させない。
    ##################################################################################################################################################
    def test_repository_setting_is_argument_not_shell_or_python(self):
        sources = [
            t['ansible.builtin.shell']
            for t in tasks('control_plane/tasks/apps_base.yml')
            if 'ansible.builtin.shell' in t
            and ('argocd repo add' in t['ansible.builtin.shell'] or 'argocd repo list' in t['ansible.builtin.shell'])
        ]
        self.assertEqual(2, len(sources))
        for value in ('normal', 'semi;colon', 'line\nnext', 'quote"', "single'", '-option', '$(printf changed > marker)'):
            for source in sources:
                with tempfile.TemporaryDirectory(dir=HERE, prefix='automation-repo-value-') as folder:
                    rendered = ENV.from_string(source).render(github={'owner': value, 'repo': 'repository-fixture'})
                    double = 'argocd(){ if [ "$2" = list ]; then printf "[]"; else [ "$#" = 3 ] || return 1; printf "%s" "$3"; fi; }\npython3(){ python "$@"; }\n'
                    result = shell(double + rendered, folder)
                    self.assertEqual(0, result.returncode, result.stderr)
                    expected = 'https://github.com/' + value + '/repository-fixture.git' if 'argocd repo add' in source else 'absent\n'
                    self.assertEqual(expected, result.stdout)
                    self.assertFalse((Path(folder) / 'marker').exists())

    ##################################################################################################################################################
    # test_smb_rejects_before_side_effectメソッド
    # 不正なSMB指定は操作前に拒否する。
    ##################################################################################################################################################
    def test_smb_rejects_before_side_effect(self):
        source = task('control_plane/tasks/apps_extras.yml', 'Navidrome SMB PV/PVC を placeholder 資材から直接 apply')[
            'ansible.builtin.command'
        ]['stdin']
        source = source[: source.index('SMB_SOURCE=')]
        for value, accepted in [
            ('music', True),
            ('semi;colon', False),
            ('line\nnext', False),
            ('quote"', False),
            ('$(printf changed > marker)', False),
        ]:
            with tempfile.TemporaryDirectory(dir=HERE, prefix='automation-smb-') as directory:
                rendered = ENV.from_string(source).render(smb={'ip': value, 'share': 'music'})
                result = shell(rendered, directory)
                self.assertEqual(accepted, result.returncode == 0)
                self.assertFalse((Path(directory) / 'marker').exists())

    ##################################################################################################################################################
    # test_homepage_credentials_entry_existsメソッド
    # 認証初期設定が実在する入口を呼ぶ。
    ##################################################################################################################################################
    def test_homepage_credentials_entry_exists(self):
        entry = task('control_plane/tasks/app_secrets.yml', 'Homepageの設定画面の認証を暗号化して反映')['ansible.builtin.command']
        actual = ENV.from_string(entry['argv'][1]).render(playbook_dir=str(SETUP))
        self.assertTrue(Path(actual).is_file())

    ##################################################################################################################################################
    # test_private_write_rejects_symlink_and_cleans_failureメソッド
    # 秘密ファイルの排他生成と権限、失敗時の回収を確認する。
    ##################################################################################################################################################
    def test_private_write_rejects_symlink_and_cleans_failure(self):
        from core import automation_runtime as runtime
        from security.ssh_keys import SetupError

        with tempfile.TemporaryDirectory(dir=HERE, prefix='automation-private-') as directory:
            target = Path(directory) / 'record'
            with patch.object(Path, 'is_symlink', return_value=True), patch.object(runtime.tempfile, 'mkstemp') as create:
                with self.assertRaises(SetupError):
                    runtime.private_write(target, 'synthetic')
                create.assert_not_called()
            with patch.object(runtime.os, 'replace', side_effect=OSError('synthetic')):
                with self.assertRaises(OSError):
                    runtime.private_write(target, 'synthetic')
            self.assertEqual([], list(Path(directory).iterdir()))
            actual_open = os.open
            observed = []

            ##########################################################################################################################################
            # safe_open 関数
            # 実際のopenを実行し、生成時の権限と排他flagを記録する。
            ##########################################################################################################################################
            def safe_open(path, flags, mode, *args, **kwargs):
                observed.append((flags, mode))
                self.assertEqual(0o600, mode)
                self.assertTrue(flags & os.O_EXCL)
                return actual_open(path, flags, mode, *args, **kwargs)

            with patch.object(os, 'open', side_effect=safe_open):
                runtime.private_write(target, 'synthetic')
            self.assertTrue(observed)
            self.assertTrue(all(mode == 0o600 and flags & os.O_EXCL for flags, mode in observed))
            self.assertEqual('synthetic', target.read_text())

    ##################################################################################################################################################
    # test_actions_no_expression_interpolation_in_runメソッド
    # 外部PRから本番runnerへ届く経路とrunへの式展開を拒否する。
    ##################################################################################################################################################
    def test_actions_no_expression_interpolation_in_run(self):
        workflows = {path.name: yaml.safe_load(path.read_text(encoding='utf-8-sig')) for path in (ROOT / '.github/workflows').glob('*.yml')}
        for name, workflow in workflows.items():
            for job_name, job in workflow['jobs'].items():
                for step in job.get('steps', []):
                    self.assertNotIn('${{', step.get('run', ''), name + '/' + job_name)
                self.assertNotIn('self-hosted', job.get('runs-on', []))
            trigger = workflow.get('on', workflow.get(True, {}))
            self.assertNotIn('pull_request_target', trigger)
            if 'workflow_run' in trigger:
                self.assertEqual('security-review.yml', name)
                self.assertEqual(['Infrastructure Validate'], trigger['workflow_run']['workflows'])
                self.assertNotIn('github.event.workflow_run', json.dumps(workflow['jobs']))
                self.assertNotIn('download-artifact', json.dumps(workflow['jobs']))
            if 'pull_request' in trigger:
                self.assertEqual({'contents': 'read'}, workflow['permissions'])
                self.assertNotIn('self-hosted', json.dumps(workflow))

    ##################################################################################################################################################
    # test_argocd_all_credentials_use_authenticated_api_forwardメソッド
    # Argo CDの認証と後続操作をKubernetes API経由に限定する。
    ##################################################################################################################################################
    def test_argocd_all_credentials_use_authenticated_api_forward(self):
        from lib.configure_argocd_password import configure

        for replies, expected in [([True], 'ALREADY_CONFIGURED'), ([False, True, True, True], 'PASSWORD_CHANGED')]:
            calls = []

            ##########################################################################################################################################
            # terminal 関数
            # CLIを実行せず、引数と認証結果を模擬する。
            ##########################################################################################################################################
            def terminal(argv, answers):
                calls.append(argv)
                return replies.pop(0)

            self.assertEqual(
                expected, configure({'server': 'untrusted.invalid', 'desired': 'synthetic-new', 'initial': 'synthetic-old'}, terminal)
            )
            for argv in calls:
                self.assertIn('--port-forward', argv)
                self.assertEqual('argocd', argv[argv.index('--port-forward-namespace') + 1])
                self.assertNotIn('--insecure', argv)
                self.assertNotIn('untrusted.invalid', argv)
                self.assertNotIn('synthetic-new', argv)
        calls = []
        with self.assertRaises(RuntimeError):
            configure(
                {'server': 'untrusted.invalid', 'desired': 'synthetic-new', 'initial': 'synthetic-old'},
                lambda argv, answers: calls.append(argv) or False,
            )
        self.assertEqual(2, len(calls))
        for name in ('apps_base.yml', 'apps_extras.yml'):
            rows = tasks('control_plane/tasks/' + name)
            environment = next(
                t['ansible.builtin.set_fact']['_argocd_env'] for t in rows if '_argocd_env' in t.get('ansible.builtin.set_fact', {})
            )
            self.assertEqual('port-forward', environment['ARGOCD_SERVER'])
            self.assertEqual('--port-forward --port-forward-namespace argocd', environment['ARGOCD_OPTS'])
            for t in rows:
                run = t.get('ansible.builtin.command', t.get('ansible.builtin.shell', ''))
                if isinstance(run, str) and re.search(r'\bargocd (?:app|repo)\b', run):
                    self.assertEqual('{{ _argocd_env }}', t['environment'], t['name'])
        login = next(
            t['ansible.builtin.command']['argv']
            for t in tasks('control_plane/tasks/apps_extras.yml')
            if isinstance(t.get('ansible.builtin.command'), dict) and 'login' in t['ansible.builtin.command'].get('argv', [])
        )
        self.assertIn('--port-forward', login)
        self.assertNotIn('--insecure', login)

    ##################################################################################################################################################
    # test_argocd_health_failure_cleans_private_contextメソッド
    # 認証の成否によらず一時contextを回収する。
    ##################################################################################################################################################
    def test_argocd_health_failure_cleans_private_context(self):
        from maintenance import periodic_maintenance as health
        from security.ssh_keys import SetupError

        for result in (True, False):
            paths = []

            ##########################################################################################################################################
            # terminal 関数
            # CLIを実行せず、引数と認証結果を模擬する。
            ##########################################################################################################################################
            def terminal(argv, answers):
                self.assertIn('--port-forward', argv)
                self.assertNotIn('--insecure', argv)
                path = Path(argv[argv.index('--config') + 1])
                paths.append(path.parent)
                path.write_text('synthetic-context')
                return result

            with patch('lib.configure_argocd_password.terminal', terminal):
                if result:
                    health.check_argocd({'network': {'service_ips': {'argocd': 'untrusted.invalid'}}, 'argocd': {'admin_password': 'synthetic'}})
                else:
                    with self.assertRaises(SetupError):
                        health.check_argocd(
                            {'network': {'service_ips': {'argocd': 'untrusted.invalid'}}, 'argocd': {'admin_password': 'synthetic'}}
                        )
            self.assertTrue(paths)
            self.assertTrue(all(not p.exists() for p in paths))

    ##################################################################################################################################################
    # test_local_tool_archive_only_extracts_one_regular_binaryメソッド
    # 道具の展開先と種類を限定し、不正なarchiveは残さない。
    ##################################################################################################################################################
    def test_local_tool_archive_only_extracts_one_regular_binary(self):
        source = (SETUP / 'tools/update-local-tools.sh').read_text(encoding='utf-8-sig')
        self.assertIn('../core/version_lock.py', source)
        self.assertNotIn('tar -xzf "${asset_path}"', source)
        script = source.split("<<'PY_ARCHIVE'\n", 1)[1].split('\nPY_ARCHIVE', 1)[0]
        for unsafe in (None, '../escape', '/escape', 'symlink', 'hardlink', 'device', 'duplicate', 'multiple', 'empty'):
            with self.subTest(unsafe=unsafe), tempfile.TemporaryDirectory(dir=HERE, prefix='automation-archive-') as directory:
                folder = Path(directory)
                archive = folder / 'asset.tar.gz'
                out = folder / 'out'
                out.mkdir()
                with tarfile.open(archive, 'w:gz') as stream:
                    normal = tarfile.TarInfo('bin/tool')
                    normal.size = 0 if unsafe == 'empty' else 3
                    stream.addfile(normal, io.BytesIO(b'abc'))
                    if unsafe not in (None, 'empty'):
                        member = tarfile.TarInfo(
                            {'symlink': 'link', 'hardlink': 'link', 'device': 'device', 'duplicate': 'bin/tool', 'multiple': 'other/tool'}.get(
                                unsafe, unsafe
                            )
                        )
                        member.type = {'symlink': tarfile.SYMTYPE, 'hardlink': tarfile.LNKTYPE, 'device': tarfile.CHRTYPE}.get(
                            unsafe, tarfile.REGTYPE
                        )
                        member.linkname = '../escape'
                        member.size = 1 if member.isfile() else 0
                        stream.addfile(member, io.BytesIO(b'x'))
                with patch('sys.argv', ['embedded', 'tool', str(archive), str(out)]), patch('sys.stdout', io.StringIO()):
                    if unsafe is None:
                        exec(compile(script, 'safe-archive', 'exec'), {})
                    else:
                        with self.assertRaises(SystemExit):
                            exec(compile(script, 'safe-archive', 'exec'), {})
                self.assertEqual([out / 'tool'] if unsafe is None else [], list(out.iterdir()))
                if unsafe is None:
                    self.assertEqual(b'abc', (out / 'tool').read_bytes())

    ##################################################################################################################################################
    # test_curl_configuration_refuses_token_option_injectionメソッド
    # tokenからcurlの追加optionを注入できないことを確認する。
    ##################################################################################################################################################
    def test_curl_configuration_refuses_token_option_injection(self):
        for name in ('tools/check-local-tools.sh', 'tools/update-local-tools.sh'):
            source = (SETUP / name).read_text(encoding='utf-8-sig').split('\nwhile [[ $#', 1)[0]
            for value, valid in [
                ('synthetic_123', True),
                ('semi;colon', False),
                ('line\nurl = "file:///synthetic"', False),
                ('quote"', False),
                ("single'", False),
                ('-option', True),
            ]:
                with self.subTest(file=name, value=valid), tempfile.TemporaryDirectory(dir=HERE, prefix='automation-curl-') as folder:
                    script = source + '\nTMPDIR="$PWD"; export TMPDIR\nGITHUB_TOKEN=' + shlex.quote(value) + '\ncreate_curl_config\ncleanup\n'
                    result = shell(script, folder)
                    self.assertEqual(valid, result.returncode == 0, result.stderr)
                    self.assertEqual([], list(Path(folder).iterdir()))
        for name in ('setup.sh', 'lib/validation.sh'):
            source = (SETUP / name).read_text(encoding='utf-8-sig')
            self.assertLess(source.index('[[ ! "${token}" =~ ^[A-Za-z0-9_.-]+$ ]]'), source.index('local curl_config=""'))

    ##################################################################################################################################################
    # test_setting_values_remain_data_in_command_sql_and_unitsメソッド
    # shellの記号を含む設定を文字列として渡す。
    ##################################################################################################################################################
    def test_setting_values_remain_data_in_command_sql_and_units(self):
        from security.ssh_keys import with_values, SetupError
        from apps import database
        import operations

        for value in ('normal', 'semi;colon', 'line\nnext', 'quote"', "single'", '-option', '$(printf changed > marker)'):
            with tempfile.TemporaryDirectory(dir=HERE, prefix='automation-values-') as folder:
                result = shell(with_values('printf "%s" "$VALUE"\n', VALUE=value), folder)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(value, result.stdout)
                self.assertFalse((Path(folder) / 'marker').exists())

    ##################################################################################################################################################
    # test_cron_username_is_validated_before_shellメソッド
    # ユーザー名、unitのパス、SQL値の入力境界を実処理で確認する。
    ##################################################################################################################################################
    def test_cron_username_is_validated_before_shell(self):
        from validate.crosscutting.test_validate_settings import valid_settings, ValidateSettingsDnsTest
        from security.ssh_keys import SetupError
        from apps import database
        import operations

        checker = ValidateSettingsDnsTest()
        source = task('node_config/tasks/main.yml', '競合する旧更新と旧検査のcronを取り除く')['ansible.builtin.shell']
        for value, valid in [
            ('synthetic', True),
            ('semi;colon', False),
            ('line\nnext', False),
            ('quote"', False),
            ("single'", False),
            ('-option', True),
            ('$(printf changed > marker)', False),
        ]:
            settings = valid_settings()
            settings['nodes']['control_plane'][0]['username'] = value
            code, errors = checker.run_validation(settings)
            self.assertEqual(valid, code == 0, errors)
            if valid:
                with tempfile.TemporaryDirectory(dir=HERE, prefix='automation-cron-') as folder:
                    rendered = ENV.from_string(source).render(ansible_user=value)
                    double = 'crontab(){ if [ "$1" = -l ]; then printf "# keep\\n* * * * * /safe/job\\n"; else cat > "$PWD/remaining"; fi; }\n'
                    result = shell(double + rendered, folder)
                    self.assertEqual(0, result.returncode, result.stderr)
                    self.assertEqual('# keep\n* * * * * /safe/job\n', (Path(folder) / 'remaining').read_text())
            if not re.fullmatch('[A-Za-z0-9_]+', value):
                with patch('apps.sql') as sql:
                    with self.assertRaises(SetupError):
                        database({'databases': {'database1': {'databasename': value}}})
                    sql.assert_not_called()
        for path, valid in [('/safe/path', True), ('/bad/line\nnext', False), ('/bad/quote"', False), ('/bad/percent%', False)]:
            with patch.object(operations, 'ROOT', PurePosixPath(path)), patch.object(
                operations.Path, 'home', return_value=PurePosixPath('/home/synthetic')
            ), patch.object(operations, 'privileged') as write:
                if valid:
                    operations.recovery_service({}, PurePosixPath('/home/synthetic/state'))
                    self.assertIn(b'UMask=0077', write.call_args_list[0].kwargs['data'])
                else:
                    with self.assertRaises(SetupError):
                        operations.recovery_service({}, PurePosixPath('/home/synthetic/state'))
                    write.assert_not_called()
        source = next(
            t['ansible.builtin.command']['stdin']
            for t in tasks('control_plane/tasks/apps_extras.yml')
            if isinstance(t.get('ansible.builtin.command'), dict) and 'CREATE USER' in t['ansible.builtin.command'].get('stdin', '')
        )
        for value in ('normal', 'semi;colon', 'line\nnext', 'quote"', "single'", '-option', '$(printf changed > marker)'):
            with tempfile.TemporaryDirectory(dir=HERE, prefix='automation-sql-') as folder:
                rendered = ENV.from_string(source).render(
                    databases={
                        key: {'databasename': 'synthetic', 'username': 'synthetic', 'password': value}
                        for key in ('database1', 'database2', 'database3')
                    }
                )
                result = shell('kubectl(){ cat; }\n' + rendered, folder)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("IDENTIFIED BY '" + value.replace('\\', '\\\\').replace("'", "''") + "'", result.stdout)
                self.assertFalse((Path(folder) / 'marker').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
