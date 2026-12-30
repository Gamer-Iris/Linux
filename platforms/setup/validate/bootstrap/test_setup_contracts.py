######################################################################################################################################################
# ファイル   : test_setup_contracts.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Regressions for documented dry-run, update and JDBC behavior."""
import json
import pathlib
import re
import tempfile
import unittest

import jinja2
import yaml
from validate.crosscutting.test_shell_behavior import run

ROOT = pathlib.Path(__file__).resolve().parents[4]


######################################################################################################################################################
# read 関数
# リポジトリ内の指定資材をUTF-8で読み込む。
######################################################################################################################################################
def read(path):
    return (ROOT / path).read_text(encoding='utf-8')


######################################################################################################################################################
# load 関数
# 指定資材をYAML値として読み込む。
######################################################################################################################################################
def load(path):
    return yaml.safe_load(read(path))


######################################################################################################################################################
# SetupContractTestsクラス
# sudo認証・再開service・DB接続・CLI配置の前提を確認する。
######################################################################################################################################################
class SetupContractTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_update_uses_node_sudo_without_exposing_credentialsメソッド
    # node固有のsudo認証は標準入力だけで渡し、不要な常置ファイルを作らない。
    ##################################################################################################################################################
    def test_update_uses_node_sudo_without_exposing_credentials(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import patch
        sys.path.insert(0, str(ROOT / 'platforms/setup'))
        from core.operations_runtime import Remote
        remote = Remote.__new__(Remote)
        remote.home = pathlib.Path('/home/fixture')
        remote.hosts = {'ubuntu-201': {'ip': '192.0.2.1', 'user': 'worker', 'password': 'individual'}}
        with patch('core.operations_runtime.command', return_value=SimpleNamespace(returncode=1)):
            argv, data = remote.source('ubuntu-201', 'true')
        self.assertNotIn('individual', ' '.join(argv))
        self.assertTrue(data.startswith(b'individual\n'))

    ##################################################################################################################################################
    # setUpメソッド
    # タスク条件とJSON生成に使うJinja環境を用意する。
    ##################################################################################################################################################
    def setUp(self):
        self.env = jinja2.Environment(autoescape=jinja2.select_autoescape(default_for_string=False), undefined=jinja2.StrictUndefined)
        self.env.filters['bool'] = bool
        self.env.filters['to_json'] = json.dumps

    ##################################################################################################################################################
    # enabledメソッド
    # タスクのwhen条件を、渡された試験変数で全て評価する。
    ##################################################################################################################################################
    def enabled(self, task, **variables):
        conditions = task.get('when', [])
        if isinstance(conditions, str):
            conditions = [conditions]
        return all(self.env.compile_expression(c)(**variables) for c in conditions)

    ##################################################################################################################################################
    # test_production_has_no_ai_cli_dependencyメソッド
    # 本番の共通導入・更新がAI用CLIを要求しないことを確かめる。
    ##################################################################################################################################################
    def test_production_has_no_ai_cli_dependency(self):
        tasks = load('platforms/setup/roles/common/tasks/os_base.yml')
        self.assertFalse(any('community.general.npm' in t for t in tasks))
        for path in [
            'platforms/setup/roles/common/tasks/os_base.yml',
            'platforms/setup/maintenance/update_operations.py',
            'platforms/setup/setup.sh'
        ]:
            source = (ROOT / path).read_text(encoding='utf-8')
            self.assertNotIn('codex', source.lower())
            self.assertNotIn('claude', source.lower())

    ##################################################################################################################################################
    # test_controller_resume_service_uses_saved_state_and_user_homeメソッド
    # 更新の再開serviceが保存済み状態と実行ユーザーのHOMEを使うことを確かめる。
    ##################################################################################################################################################
    def test_controller_resume_service_uses_saved_state_and_user_home(self):
        import sys
        from unittest.mock import patch
        sys.path.insert(0, str(ROOT / 'platforms/setup'))
        from maintenance import update_operations
        with patch.object(update_operations, 'privileged') as command:
            update_operations.resume_service({}, pathlib.PurePosixPath('/home/fixture/.local/state/linux-setup'), enable=True)
        unit = command.call_args_list[0].kwargs['data'].decode()
        self.assertIn('update --resume', unit)
        self.assertIn('ConditionPathExists=/home/fixture/.local/state/linux-setup/update-pending.json', unit)
        self.assertIn('Environment="HOME=', unit)
        self.assertIn('enable', command.call_args_list[-1].args[1])

    ##################################################################################################################################################
    # test_jdbc_urls_do_not_inherit_luckperms_storage_methodメソッド
    # LuckPermsのstorage指定にかかわらずGreetMateのJDBC方式をMariaDBに保つ。
    ##################################################################################################################################################
    def test_jdbc_urls_do_not_inherit_luckperms_storage_method(self):
        text = read('platforms/setup/roles/control_plane/tasks/app_secrets.yml')
        for server in (1, 2):
            expression = re.search(rf'MINECRAFT_DB_URL{server}: (.+)', text).group(1)
            for oss in ('mysql', 'mariadb'):
                value = self.env.from_string(expression).render(
                    databases={
                        'oss': oss, 'address': '192.0.2.1', f'database{server}': {'databasename': f'db{server}'}
                    }
                )
                self.assertEqual(f'jdbc:mariadb://192.0.2.1/db{server}', json.loads(value))

    ##################################################################################################################################################
    # test_documented_maven_endpoints_are_checkedメソッド
    # Mavenで必要な配布元が構築前の到達性確認に含まれることを確かめる。
    ##################################################################################################################################################
    def test_documented_maven_endpoints_are_checked(self):
        text = read('platforms/setup/lib/validation.sh')
        for host in ('repo.maven.apache.org', 'repo.papermc.io', 'jitpack.io'):
            self.assertIn(f'https://{host}/', text)

    ##################################################################################################################################################
    # test_user_tools_install_needs_no_sudoメソッド
    # 書込可能なユーザー領域へsudoなしでCLIを配置し、workflowもそのPATHを使う。
    ##################################################################################################################################################
    def test_user_tools_install_needs_no_sudo(self):
        script = read('platforms/setup/tools/update-local-tools.sh')
        function = script[script.index('function install_binary()'):script.index('function extract_binary_from_asset()')]
        with tempfile.TemporaryDirectory(prefix=".validation-tools-", dir=ROOT) as temp:
            source = pathlib.Path(temp) / 'source'
            source.write_text('synthetic binary', encoding='utf-8')
            destination = pathlib.Path(temp) / 'user-tools/bin/tool'
            result = run(
                'export PATH=/usr/bin:/bin:$PATH\nset -euo pipefail\n'
                'log() { :; }\nsudo() { echo unexpected-sudo >&2; return 99; }\n'
                + function + f'\ninstall_binary "{source.relative_to(ROOT).as_posix()}" "{destination.relative_to(ROOT).as_posix()}"\n'
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(source.read_bytes(), destination.read_bytes())
        self.assertFalse((ROOT / '.github/workflows/local-tools-auto-update.yml').exists())


if __name__ == '__main__':
    unittest.main()
