######################################################################################################################################################
# ファイル   : test_document_contracts.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Regressions for documented database setup and tool update failures."""
import hashlib
import io
import json
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import yaml
from jinja2 import Template, select_autoescape
from validate import validate_settings
from validate.crosscutting.test_shell_behavior import ROOT; from validate.crosscutting.test_shell_behavior import run
from validate.crosscutting.test_validate_settings import valid_settings


######################################################################################################################################################
# DocumentContractTestsクラス
# 配布物検証・DB初期化順序・CLI更新の失敗伝播を確認する。
######################################################################################################################################################
class DocumentContractTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_release_discovery_loads_moved_packagesメソッド
    # 提案PRの検査コマンドを使い、検査と実装の同名フォルダを取り違えない。
    ##################################################################################################################################################
    def test_release_discovery_loads_moved_packages(self):
        import os
        import subprocess
        from validate import check_release
        arguments = next(args for name, args, data in check_release.checks() if name == 'test_all')
        arguments[arguments.index('-p') + 1] = 'test_validate_settings.py'
        environment = {key: value for key, value in os.environ.items() if key != 'PYTHONPATH'}
        environment.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(arguments, cwd=directory, env=environment, capture_output=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stderr.decode())
        self.assertRegex(result.stderr.decode(), r'Ran [1-9][0-9]* tests')
        self.assertIn('模擬の試験です。本番のサーバーには接続しません', result.stderr.decode())
        self.check_simulation_log(arguments)

    ##################################################################################################################################################
    # check_simulation_logメソッド
    # 同じ試験を標準の実行と比べ、別プロセスの成否と見送りも照合する。
    ##################################################################################################################################################
    def check_simulation_log(self, arguments):
        import os
        import re
        import subprocess
        from validate import check_release
        source = r"""
import subprocess, sys, unittest
class Sample(unittest.TestCase):
    def test_pass(self):
        print('PASS_PRIVATE')
        subprocess.run(['bash','-c','echo SHELL_PASS >&2'], check=True)
    @unittest.skip('not supported here')
    def test_skip(self):
        pass
    def test_fail(self):
        print('failure context')
        print('token=' + 'hidden' + 'value', file=sys.stderr)
        subprocess.run(['bash','-c','echo SHELL_FAIL; echo password=$1 >&2','fixture','hidden'+'value'], check=True)
        with self.subTest(token='hidden' + 'value'):
            self.fail('test failure reason')
    def test_error(self):
        subprocess.run([sys.executable,'-c','import sys;print("CHILD_ERROR",file=sys.stderr)'], check=True)
        raise ValueError('test error reason')
"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'test_display.py'
            path.write_text(source, encoding='utf-8')
            options = ['-s', folder, '-t', folder, '-p', path.name]
            command = arguments[:arguments.index('-s')] + options
            env = dict(os.environ, PYTHONUTF8='1')
            normal = subprocess.run([sys.executable, '-m', 'unittest', 'discover', *options], capture_output=True, env=env, timeout=30)
            with redirect_stdout(io.StringIO()) as visible:
                item = check_release.execute(('test_all', command, None))
            self.assertIn('test failure reason', visible.getvalue())
            self.assertNotIn('hiddenvalue', visible.getvalue())
            log = item['output']
            self.assertEqual(1, normal.returncode)
            self.assertEqual(normal.returncode, item['exit'])
            self.assertEqual(int(re.search(rb'Ran (\d+) tests', normal.stderr)[1]), item['tests'])
            self.assertEqual(1, item['skipped'])
            self.assertEqual(1, log.count('模擬の試験です。本番のサーバーには接続しません'))
            for message in ('failure context', 'SHELL_FAIL', 'CHILD_ERROR', 'test failure reason', 'test error reason', 'test_skip', 'not supported here', '実行4件、失敗1件、エラー1件、見送り1件'):
                self.assertIn(message, log)
            for message in ('PASS_PRIVATE', 'SHELL_PASS', 'hiddenvalue'):
                self.assertNotIn(message, log)
            path.write_text(source.split('    def test_fail')[0], encoding='utf-8')
            good = subprocess.run(command, capture_output=True, env=env, timeout=30)
            self.assertEqual(0, good.returncode)
            self.assertNotIn(b'PASS_PRIVATE', good.stdout + good.stderr)
            self.assertNotIn(b'SHELL_PASS', good.stdout + good.stderr)
            self.assertIn('実行2件、失敗0件、エラー0件、見送り1件', good.stderr.decode())

    ##################################################################################################################################################
    # test_workflow_synthetic_settings_commandメソッド
    # workflowに記載したPythonの入口を実行し、移動した検査部品を実際に読み込む。
    ##################################################################################################################################################
    def test_workflow_synthetic_settings_command(self):
        import os
        import subprocess
        workflow = yaml.safe_load((ROOT / '.github/workflows/validate.yml').read_text(encoding='utf-8'))
        steps = workflow['jobs']['python-validate']['steps']
        command = next(step['run'] for step in steps if step.get('name') == 'Validate synthetic settings through the command entry')
        tokens = shlex.split(command.split('|')[0].replace('\\\n', ''))
        environment = dict(os.environ, PYTHONPATH=str(ROOT / tokens[0].split('=', 1)[1]), PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        generated = subprocess.run([sys.executable, *tokens[2:]], cwd=ROOT, env=environment, capture_output=True, timeout=30)
        self.assertEqual(0, generated.returncode, generated.stderr.decode())
        checked = subprocess.run([sys.executable, str(ROOT / 'platforms/setup/validate/validate_settings.py')], input=generated.stdout, cwd=ROOT, env=environment, capture_output=True, timeout=30)
        self.assertEqual(0, checked.returncode, checked.stderr.decode())

    ##################################################################################################################################################
    # test_required_runtime_entry_loads_from_other_directoryメソッド
    # PYTHONPATHや作業場所に頼らず必須検査を発見でき、読み込み失敗を見逃さない。
    ##################################################################################################################################################
    def test_required_runtime_entry_loads_from_other_directory(self):
        import os
        import subprocess
        source = '''import runpy, sys, unittest
from unittest.mock import patch
def load(names):
    suite = unittest.TestLoader().loadTestsFromNames(names)
    def check(value):
        if isinstance(value, unittest.TestSuite):
            for item in value: check(item)
        else:
            assert not isinstance(value, unittest.loader._FailedTest), str(value)
    check(suite)
    assert suite.countTestCases() >= 4
    raise SystemExit(0)
with patch('unittest.defaultTestLoader.loadTestsFromNames', side_effect=load):
    sys.argv = sys.argv[1:]
    runpy.run_path(sys.argv[0], run_name='__main__')
'''
        environment = {key: value for key, value in os.environ.items() if key != 'PYTHONPATH'}
        environment.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, '-c', source, str(ROOT / 'platforms/setup/validate/required_runtime_tests.py')], cwd=directory, env=environment, capture_output=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stderr.decode())

    ##################################################################################################################################################
    # test_import_order_and_repository_rootsメソッド
    # 読み込みの順序と基点の重複、長い資材パスへの差し戻しを検出する。
    ##################################################################################################################################################
    def test_import_order_and_repository_roots(self):
        import ast
        import re
        standalone = {'host_baseline.py', 'teardown_remote.py', 'teardown_rules.py', 'proxmox_checks.py', 'publication_guard.py', 'node_guard.py'}
        for path in (ROOT / 'platforms/setup').rglob('*.py'):
            if 'validate' in path.parts or path.name in standalone:
                continue
            with self.subTest(file=path.name):
                source = path.read_text(encoding='utf-8')
                tree = ast.parse(source)
                imports = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
                anchors = [node for node in tree.body if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and ast.unparse(node.value.func) == 'sys.path.insert']
                if 'next(parent for parent' in source:
                    self.assertEqual(1, len(anchors))
                    for node in imports:
                        name = node.module if isinstance(node, ast.ImportFrom) else node.names[0].name
                        if name.split('.')[0] in sys.stdlib_module_names:
                            self.assertLess(node.lineno, anchors[0].lineno)
                for node in tree.body:
                    if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == 'ROOT' for target in node.targets):
                        self.assertTrue(all(item.lineno < node.lineno for item in imports))
                self.assertNotRegex(source, r"Path\(__file__\)\.resolve\(\)\.parents\[\d+\] / ['\"](?:docs|platforms)/")
                self.assertNotRegex(source, r"\(\(ROOT / '[^']+'\)\)")

    ##################################################################################################################################################
    # test_folder_table_detects_driftメソッド
    # 親行の継承を保ち、説明漏れ・重複・空欄・広すぎる指定を拒否する。
    ##################################################################################################################################################
    def test_folder_table_detects_drift(self):
        from validate.validate_readme_assets import folder_errors, publication_names
        with tempfile.TemporaryDirectory() as directory, patch('subprocess.run') as listed, patch('subprocess.check_output', return_value=b'candidate.py\0') as candidates:
            listed.return_value.stdout = b'tracked.py\0'
            self.assertEqual(['tracked.py'], publication_names(Path(directory)))
            candidates.assert_not_called()
            listed.return_value.stdout = b''
            self.assertEqual(['candidate.py'], publication_names(Path(directory)))
            self.assertIn('--others', candidates.call_args.args[0])
            (Path(directory) / '.git').mkdir()
            (Path(directory) / '.git/index').touch()
            self.assertEqual([], publication_names(Path(directory)))
        heading = '| フォルダ | 役割 | 新しい資材を加えるとき |\n|---|---|---|\n'
        table = heading + '| `platforms` | role | add |\n| `platforms/setup` | role | add |\n| `platforms/setup/game` | role | add |\n'
        names = ['platforms/setup/game/new_game/client.py']
        self.assertEqual([], folder_errors(names, table))
        self.assertEqual([], folder_errors(names, table + '\n| Type | Meaning |\n|---|---|\n| `fix` | bug |\n'))
        self.assertTrue(folder_errors(names, table + '\n' + table))
        for broken in (table + '| `target` | role | add |\n', table + '| `platforms` | role | add |\n', table.replace('| role |', '| |', 1), table.replace('`platforms/setup/game`', '`platforms/setup/**`'), table.replace('`platforms`', '`.`'), table.replace('| `platforms/setup/game` | role | add |\n', ''), table.replace('フォルダ', 'wrong')):
            with self.subTest(table=broken):
                self.assertTrue(folder_errors(names, broken))
        self.assertTrue(folder_errors(names + ['platforms/setup/unknown/main.py'], table))

    ##################################################################################################################################################
    # test_applications_contains_java_onlyメソッド
    # Javaのソースと資源を許し、別アプリや画面用の処理が入ったら拒否する。
    ##################################################################################################################################################
    def test_applications_contains_java_only(self):
        from validate.validate_readme_assets import folder_errors
        table = '| フォルダ | 役割 | 新しい資材を加えるとき |\n|---|---|---|\n| `platforms` | 資材 | 用途別 |\n| `platforms/applications` | Java | Javaだけ |\n'
        prefix = 'platforms/applications/minecraft/greetmate/'
        names = [prefix + name for name in ('pom.xml', 'src/main/java/Plugin.java', 'src/main/resources/plugin.yml')]
        self.assertEqual([], folder_errors(names, table))
        for name in ('platforms/applications/another/main.py', prefix + 'server.cjs', prefix + 'page.js', prefix + 'page.html'):
            self.assertTrue(any('Java開発以外' in error for error in folder_errors(names + [name], table)))

    ##################################################################################################################################################
    # test_argocd_installs_only_verified_binaryメソッド
    # 各CPUのArgo CDでchecksumの欠落・重複・不正・不一致・取得失敗を配置前に止める。
    ##################################################################################################################################################
    def test_argocd_installs_only_verified_binary(self):
        tasks = yaml.safe_load((ROOT / 'platforms/setup/roles/control_plane/tasks/apps_base.yml').read_text(encoding='utf-8'))
        source = next(t['ansible.builtin.shell'] for t in tasks if t.get('register') == '_argocd_cli_install')
        source = source.replace('{{ _resolved_github_api_version }}', '2022-11-28')
        source = source.replace('{{ versions.argocd_cli }}', 'v3.6.7')
        digest = hashlib.sha256(b'verified binary').hexdigest()
        for arch in ('x86_64', 'aarch64'):
            artifact = 'argocd-linux-' + {'x86_64': 'amd64', 'aarch64': 'arm64'}[arch]
            row = f'{digest}  {artifact}\n'
            for failure in ('none', 'missing', 'duplicate', 'invalid', 'mismatch', 'download'):
                with self.subTest(arch=arch, failure=failure):
                    metadata = {
                        'none': row, 'missing': '', 'duplicate': row * 2,
                        'invalid': f'bad  {artifact}\n', 'mismatch': row, 'download': row
                    }[failure]
                    script = 'export PATH=/usr/bin:/bin:$PATH\n'
                    script += 'metadata=' + shlex.quote(metadata) + '\n'
                    script += 'payload=' + shlex.quote('bad binary' if failure == 'mismatch' else 'verified binary') + '\n'
                    script += 'uname() { echo ' + shlex.quote(arch) + '; }\n'
                    script += '''argocd() { return 1; }
install() { echo INSTALL; }
curl() {
    if [ "$2" = -H ]; then printf '{"tag_name":"v3.5.2"}'; return; fi
'''
                    script += 'return 22;\n' if failure == 'download' else '''case "$4" in
    */cli_checksums.txt) printf '%s' "$metadata" > "$3";;
    *) printf '%s' "$payload" > "$3";;
esac
'''
                    result = run(script + '}\n' + source)
                    self.assertEqual(failure == 'none', result.returncode == 0, result.stderr)
                    self.assertEqual(failure == 'none', 'INSTALL' in result.stdout)

    ##################################################################################################################################################
    # test_common_yq_checksum_metadata_is_requiredメソッド
    # yqのchecksum列を配布情報から解決し、不正や重複を導入前に拒否する。
    ##################################################################################################################################################
    def test_common_yq_checksum_metadata_is_required(self):
        tasks = yaml.safe_load((ROOT / 'platforms/setup/roles/common/tasks/os_base.yml').read_text(encoding='utf-8'))
        resolver = next(t for t in tasks if t.get('register') == 'common_yq_checksum')
        installer = next(t for t in tasks if t.get('ansible.builtin.get_url', {}).get('dest') == '/usr/local/bin/yq')
        self.assertEqual('sha256:{{ common_yq_checksum.stdout | trim }}', installer['ansible.builtin.get_url']['checksum'])
        self.assertLess(tasks.index(resolver), tasks.index(installer))
        template = Template(resolver['ansible.builtin.shell'].replace(' | quote', ' | tojson'), autoescape=select_autoescape(default_for_string=False))
        for arch in ('amd64', 'arm64'):
            for failure in ('none', 'download', 'missing', 'duplicate', 'invalid', 'column'):
                with self.subTest(arch=arch, failure=failure):
                    digest = 'a' * 64
                    row = f'yq_linux_{arch} {digest}\n'
                    metadata = {
                        'none': row, 'download': row, 'missing': '', 'duplicate': row * 2,
                        'invalid': f'yq_linux_{arch} bad\n', 'column': row
                    }[failure]
                    script = 'export PATH=/usr/bin:/bin:$PATH\n'
                    script += 'metadata=' + shlex.quote(metadata) + '\n'
                    script += 'order=' + shlex.quote('SHA-512\n' if failure == 'column' else 'SHA-256\n') + '\n'
                    script += 'curl() { '
                    if failure == 'download':
                        script += 'return 22; }\n'
                    else:
                        script += 'case "$2" in */checksums) printf "%s" "$metadata" > "$4";; *) printf "%s" "$order" > "$4";; esac; }\n'
                    script += template.render(versions={'yq': 'v4.1.2'}, deb_arch=arch)
                    result = run(script)
                    self.assertEqual(failure == 'none', result.returncode == 0, result.stderr)
                    if failure == 'none':
                        self.assertEqual(digest, result.stdout.strip())

    ##################################################################################################################################################
    # test_kubeconform_never_extracts_or_installs_unverified_archiveメソッド
    # kubeconformの未検証配布物を展開・導入・実行しないことを確かめる。
    ##################################################################################################################################################
    def test_kubeconform_never_extracts_or_installs_unverified_archive(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/validate.yml').read_text(encoding='utf-8'))
        command = next(s['run'] for s in workflow['jobs']['kubeconform']['steps'] if s.get('name') == 'Install kubeconform')
        digest = hashlib.sha256(b'verified archive').hexdigest()
        row = f'{digest}  kubeconform-linux-amd64.tar.gz\n'
        for failure in ('none', 'download', 'missing', 'duplicate', 'invalid', 'mismatch'):
            with self.subTest(failure=failure):
                metadata = {
                    'none': row, 'download': row, 'missing': '', 'duplicate': row * 2,
                    'invalid': 'bad  kubeconform-linux-amd64.tar.gz\n', 'mismatch': row
                }[failure]
                payload = 'corrupt archive' if failure == 'mismatch' else 'verified archive'
                script = 'export PATH=/usr/bin:/bin:$PATH\n'
                script += 'metadata=' + shlex.quote(metadata) + '\npayload=' + shlex.quote(payload) + '\n'
                script += '''curl() {
    if [ "$3" = /dev/null ]; then printf https://github.com/yannh/kubeconform/releases/tag/v0.8.0; return; fi
'''
                script += 'return 22;\n' if failure == 'download' else '''case "$2" in
    */CHECKSUMS) printf '%s' "$metadata" > "$4";;
    *) printf '%s' "$payload" > "$4";;
esac
'''
                script += '''}
tar() { echo EXTRACT; }
sudo() { echo INSTALL; }
kubeconform() { echo EXECUTE; }
'''
                result = run(script + command)
                self.assertEqual(failure == 'none', result.returncode == 0, result.stderr)
                for marker in ('EXTRACT', 'INSTALL', 'EXECUTE'):
                    self.assertEqual(failure == 'none', marker in result.stdout, result.stdout)

    ##################################################################################################################################################
    # test_database_endpoint_matches_internal_serviceメソッド
    # DB接続先は内部Service名かService CIDR内IPだけを許可することを確かめる。
    ##################################################################################################################################################
    def test_database_endpoint_matches_internal_service(self):
        for address, expected in (
            ('mariadb-phpmyadmin-mariadb-service.mariadb-phpmyadmin.svc.cluster.local', 0),
            ('10.96.0.20', 0), ('192.168.11.10', 1),
            ('192.168.11.10:30306', 1), ('', 1), ('invalid', 1),
        ):
            with self.subTest(address=address):
                data = valid_settings()
                data['databases']['address'] = address
                with patch.object(sys, 'argv', ['validate_settings.py']), \
                    patch.object(sys, 'stdin', io.StringIO(json.dumps(data))), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(expected, validate_settings.main())

    ##################################################################################################################################################
    # test_smb_consumersメソッド
    # SMBの切替で未使用を確認できた場合だけPVC、PVの順に削除する。
    ##################################################################################################################################################
    def test_smb_consumers(self):
        tasks = yaml.safe_load((ROOT / 'platforms/setup/roles/control_plane/tasks/apps_extras.yml').read_text(encoding='utf-8'))
        script = next(t['ansible.builtin.command']['stdin'] for t in tasks if t.get('register') == '_navidrome_smb_apply')
        from jinja2 import Environment
        env = Environment(autoescape=select_autoescape(default_for_string=False))
        env.filters.update(quote=shlex.quote, ternary=lambda test, yes, no: yes if test else no)
        section = env.from_string(script).render(smb={'ip': '192.0.2.1', 'share': 'music'}, repo_root='.')
        claim = {'persistentVolumeClaim': {'claimName': 'navidrome-music-pvc'}}
        pod = {'metadata': {'deletionTimestamp': 'pending'}, 'spec': {'volumes': [claim]}}
        for items, allowed in (
            ([], True), ([{'spec': {'volumes': [{'emptyDir': {}}]}}], True), ([pod], False),
            ({}, False), ([{}], False), ([{'spec': {'volumes': [{}]}}], False),
            ([{'spec': {'volumes': [{'persistentVolumeClaim': {}}]}}], False),
        ):
            self.check_smb(section, json.dumps({'items': items}), allowed)
        for text in ('{', '{}', 'null', '{"items":null}'):
            self.check_smb(section, text, False)
        for failed in ('pv', 'deployment', 'pods', 'pvc-delete'):
            self.check_smb(section, '{"items":[]}', False, failed)
        self.check_smb(section, '{"items":[]}', False, replicas='1')

    ##################################################################################################################################################
    # check_smbメソッド
    # 実際のシェルへ模擬APIの応答と終了コードを渡す。
    ##################################################################################################################################################
    def check_smb(self, section, payload, allowed, failed='', replicas='0'):
        script = r"""
envsubst() { cat; }
kubectl() {
    case "$*" in
        'get csidriver '*|'get namespace '*|*'get secret '*) return 0;;
        'apply -f -') cat >/dev/null;;
        'get pv '*) echo old; [[ "$failed" != pv ]];;
        *'get deployment '*) echo "$replicas"; [[ "$failed" != deployment ]];;
        *'get pods '*) printf '%s' "$payload"; [[ "$failed" != pods ]];;
        *'delete pvc '*) echo PVC; [[ "$failed" != pvc-delete ]];;
        'delete pv '*) echo PV;;
        *) return 42;;
    esac
}
"""
        script += 'python3() { ' + shlex.quote(Path(sys.executable).as_posix()) + ' "$@"; }\n'
        result = run(script + 'payload=' + shlex.quote(payload) + '\nfailed=' + shlex.quote(failed) + '\nreplicas=' + replicas + '\n' + section)
        self.assertEqual(allowed, result.returncode == 0, (failed, payload, result.stderr))
        expected = ['PVC', 'PV'] if allowed else ['PVC'] if failed == 'pvc-delete' else []
        self.assertEqual(expected, [row for row in result.stdout.splitlines() if row in ('PVC', 'PV')])

    ##################################################################################################################################################
    # test_database_initialization_precedes_other_applicationsメソッド
    # DB配備・起動待ち・SQL初期化の後に他アプリを反映し、SQLは標準入力で渡す。
    ##################################################################################################################################################
    def test_database_initialization_precedes_other_applications(self):
        tasks = yaml.safe_load((ROOT / 'platforms/setup/roles/control_plane/tasks/apps_extras.yml').read_text(encoding='utf-8'))
        database_only = next(i for i, t in enumerate(tasks) if t.get('register') == '_apply_database_app')
        database_ready = next(i for i, t in enumerate(tasks) if 'rollout status' in t.get('ansible.builtin.command', ''))
        sql = next(i for i, t in enumerate(tasks) if isinstance(t.get('ansible.builtin.command'), dict) and 'CREATE DATABASE' in t['ansible.builtin.command'].get('stdin', ''))
        all_apps = next(i for i, t in enumerate(tasks) if t.get('register') == '_apply_d4')
        self.assertLess(database_only, database_ready)
        self.assertLess(database_ready, sql)
        self.assertLess(sql, all_apps)
        self.assertEqual(['/bin/bash'], tasks[sql]['ansible.builtin.command']['argv'])
        self.assertNotIn('--execute=', tasks[sql]['ansible.builtin.command']['stdin'])
        self.assertIn('argocd_apply.py', tasks[database_only]['ansible.builtin.shell'])
        self.assertIn('3 --only mariadb-phpmyadmin', tasks[database_only]['ansible.builtin.shell'])

    ##################################################################################################################################################
    # test_tool_update_reports_failures_and_checks_versionsメソッド
    # 一時領域・取得・照合・展開・配置前後の版検証の各失敗を成功として報告しない。
    ##################################################################################################################################################
    def test_tool_update_reports_failures_and_checks_versions(self):
        source = (ROOT / 'platforms/setup/tools/update-local-tools.sh').read_text(encoding='utf-8')
        function = source[source.index('function update_tool()'):source.index('declare -a TOOL_NAMES=')]
        mocks = r'''
export PATH=/usr/bin:/bin:$PATH
set -euo pipefail
APPLY=1
PREFIX=/synthetic-document-no-files
TOOL_REPOS=([0]=synthetic)
TOOL_COMMANDS=([0]=synthetic)
log() { printf '%s\n' "$*"; }
log_error() { printf '%s\n' "$*" >&2; }
github_release_json() { printf '{}'; }
json_field() { printf v1.2.3; }
asset_url_for_tool() { printf https://invalid.example/asset; }
normalize_version() { printf '%s' "${1#v}"; }
local_version_for_command() {
    if [ "$2" = /candidate ]; then
        [ "$FAILURE" != candidate ] || { printf v0.0.0; return; }
    elif [ -n "$2" ]; then
        [ "$FAILURE" != installed ] || { printf v0.0.0; return; }
    fi
    printf v1.2.3
}
status_for_versions() { printf missing; }
reason_for_status() { printf missing; }
add_summary_row() { :; }
mktemp() { [ "$FAILURE" != temporary ] || return 1; printf /synthetic-no-directory; }
rm() { :; }
curl() { [ "$FAILURE" != download ]; }
verify_asset_digest() { [ "$FAILURE" != digest ]; }
extract_binary_from_asset() { echo EXTRACT >&2; [ "$FAILURE" != extract ] || return 1; printf /candidate; }
install_binary() { [ "$FAILURE" != install ]; }
'''
        for failure in ('none', 'temporary', 'download', 'digest', 'extract', 'candidate', 'install', 'installed'):
            with self.subTest(failure=failure):
                result = run(
                    mocks + '\nFAILURE=' + failure + '\n' + function + '''
overall_status=0
if ! update_tool 0 amd64; then overall_status=1; fi
exit "$overall_status"
'''
                )
                self.assertEqual(0 if failure == 'none' else 1, result.returncode, result.stderr)
                self.assertEqual(failure == 'none', 'installed:' in result.stdout)
                if failure == 'digest':
                    self.assertNotIn('EXTRACT', result.stderr)

    ##################################################################################################################################################
    # test_asset_digest_rejects_untrusted_downloadsメソッド
    # Release assetの一意なURLとSHA-256を要求し、不正・重複・内容不一致を拒否する。
    ##################################################################################################################################################
    def test_asset_digest_rejects_untrusted_downloads(self):
        source = (ROOT / 'platforms/setup/tools/update-local-tools.sh').read_text(encoding='utf-8')
        function = source[source.index('function verify_asset_digest()'):source.index('function local_version_for_command()')]
        url = 'https://github.com/example/tool/releases/download/v1/tool'
        digest = 'sha256:' + hashlib.sha256(b'verified bytes').hexdigest()
        with tempfile.TemporaryDirectory(prefix='.validation-digest-', dir=ROOT) as directory:
            asset = Path(directory) / 'asset'
            asset.write_bytes(b'verified bytes')
            valid = dict(browser_download_url=url, digest=digest)
            for assets, accepted in (
                ([valid], True), ([], False), ([valid, valid], False),
                ([dict(valid, digest=None)], False), ([dict(valid, digest='sha256:bad')], False),
                ([dict(valid, digest='sha256:' + '0' * 64)], False),
                ([dict(valid, browser_download_url=url + '-other')], False),
            ):
                with self.subTest(assets=assets):
                    script = 'set -euo pipefail\n'
                    script += 'python3() { ' + shlex.quote(Path(sys.executable).as_posix()) + ' "$@"; }\n'
                    script += 'log_error() { echo "$*" >&2; }\n' + function
                    script += '\nverify_asset_digest ' + ' '.join(
                        map(
                            shlex.quote, (
                                json.dumps({'assets': assets}), url, asset.as_posix()
                            )
                        )
                    ) + '\n'
                    result = run(script)
                    self.assertEqual(accepted, result.returncode == 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
