######################################################################################################################################################
# ファイル   : test_github_rules.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""PRの必須検査、例外、再設定を外部接続なしで確かめる。"""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock
import yaml
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from security import github_rules as rules

ROOT = Path(__file__).resolve().parents[4]


######################################################################################################################################################
# GithubRulesTestsクラス
# 保護の作成・修復・失敗と、PRの実行経路の安全条件を検査する。
######################################################################################################################################################
class GithubRulesTests(unittest.TestCase):
    ##################################################################################################################################################
    # assert_job_permissionsメソッド
    # PRで動く全ジョブを読取りに限定し、main専用の権限と起動条件を固定する。
    ##################################################################################################################################################
    def assert_job_permissions(self, filename, key, job):
        if (filename, key) == ('validate.yml', 'codeql-main'):
            self.assertEqual("github.event_name == 'push' && github.ref == 'refs/heads/main'", job['if'])
            self.assertEqual({'contents': 'read', 'security-events': 'write'}, job['permissions'])
        else:
            self.assertNotIn('permissions', job)

    ##################################################################################################################################################
    # test_codeql_write_guardメソッド
    # PRへの開放、別ジョブへの付与、書き込み範囲の追加を拒否する。
    ##################################################################################################################################################
    def test_codeql_write_guard(self):
        doc = yaml.safe_load((ROOT / '.github/workflows/validate.yml').read_text(encoding='utf-8'))
        job = doc['jobs']['codeql-main']
        for key, changed in (
            ('codeql', job),
            ('codeql-main', {**job, 'if': "github.event_name == 'pull_request'"}),
            ('codeql-main', {**job, 'permissions': {**job['permissions'], 'contents': 'write'}})
        ):
            with self.assertRaises(AssertionError):
                self.assert_job_permissions('validate.yml', key, changed)

    ##################################################################################################################################################
    # test_all_pr_entries_cannot_use_productionメソッド
    # 任意のPR入口も本番runner・環境・秘密を使わず、権限を読取りに限定する。
    ##################################################################################################################################################
    def test_all_pr_entries_cannot_use_production(self):
        count = 0
        for path in (ROOT / '.github/workflows').glob('*.yml'):
            text = path.read_text(encoding='utf-8')
            doc = yaml.safe_load(text)
            trigger = doc.get('on', doc.get(True))
            self.assertNotIn('pull_request_target', trigger)
            if 'pull_request' not in trigger:
                continue
            count += 1
            self.assertEqual({'contents': 'read'}, doc['permissions'])
            self.assertNotRegex(text, r'\$\{\{[^}]*secrets[.\[]')
            for key, job in doc['jobs'].items():
                self.assertEqual('ubuntu-24.04', job['runs-on'])
                self.assertNotIn('environment', job)
                self.assert_job_permissions(path.name, key, job)
                self.assertNotIn('uses', job)
                for step in job['steps']:
                    if step.get('uses', '').startswith('actions/checkout@'):
                        self.assertIs(False, step['with']['persist-credentials'])
        self.assertEqual(3, count)

    ##################################################################################################################################################
    # test_setup_checks_rules_even_without_generated_changesメソッド
    # production設定後に専用鍵と保護を照合し、失敗なら後続へ進めない。
    ##################################################################################################################################################
    def test_setup_checks_rules_even_without_generated_changes(self):
        from unittest.mock import patch
        from bootstrap import github_environment
        settings = {'github': {'enabled': True}}
        with patch.object(github_environment, 'controller_home', return_value=Path.home()), patch.object(github_environment, 'ensure') as environment, patch('orchestrate.deploy_key') as deploy:
            github_environment.ensure_all(settings)
            environment.assert_called_once_with(settings)
            deploy.assert_called_once_with(settings, Path.home())
            environment.side_effect = ValueError('synthetic')
            deploy.reset_mock()
            with self.assertRaises(ValueError):
                github_environment.ensure_all(settings)
            deploy.assert_not_called()

    ##################################################################################################################################################
    # test_controller_identity_and_home_must_match_before_apiメソッド
    # HOME偽装・別ユーザー・相対ホームではAPIと鍵登録を始めない。
    ##################################################################################################################################################
    def test_controller_identity_and_home_must_match_before_api(self):
        import os
        from types import SimpleNamespace
        from unittest.mock import patch
        from bootstrap import github_environment
        home = Path.cwd().resolve()
        account = SimpleNamespace(pw_name='fixture', pw_dir=str(home))
        settings = {'github': {'enabled': True}, 'controller_user': 'fixture', 'controller_home': str(home)}
        with patch.dict(sys.modules, pwd=SimpleNamespace(getpwuid=lambda uid: account)), patch.object(os, 'geteuid', return_value=1234, create=True), patch.object(Path, 'home', return_value=home):
            self.assertEqual(home, github_environment.controller_home(settings))
            for changed in (dict(settings, controller_user='other'), dict(settings, controller_home='relative'), dict(settings, controller_home=str(home / 'other'))):
                with patch.object(github_environment, 'ensure') as api, patch('orchestrate.deploy_key') as deploy:
                    with self.assertRaises(ValueError):
                        github_environment.ensure_all(changed)
                    api.assert_not_called()
                    deploy.assert_not_called()
            with patch.object(Path, 'home', return_value=home / 'forged'), self.assertRaises(ValueError):
                github_environment.controller_home(settings)
        tasks = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/setup/roles/control_plane/tasks/github_integration.yml')).read_text(encoding='utf-8'))
        check = next(row for row in tasks if row.get('register') == '_github_repository')
        self.assertTrue(check['no_log'])
        self.assertEqual('GET', check['ansible.builtin.uri']['method'])
        self.assertEqual('{{ _github_repo_api }}', check['ansible.builtin.uri']['url'])
        stop = tasks[tasks.index(check) + 1]
        self.assertIn('非公開', stop['ansible.builtin.fail']['msg'])
        self.assertEqual('_github_repository.json.private | default(true) is not false', stop['when'])
        self.assertLess(tasks.index(stop), next(i for i, row in enumerate(tasks) if row.get('ansible.builtin.uri', {}).get('method') == 'PUT'))
        task = next(row for row in tasks if '--ensure' in row.get('ansible.builtin.command', {}).get('argv', []))
        self.assertEqual('localhost', task['delegate_to'])
        self.assertIs(False, task['become'])
        self.assertIs(True, task['no_log'])
        self.assertIn('hostvars[inventory_hostname].ansible_user', task['ansible.builtin.command']['stdin'])
        self.assertIn('hostvars[inventory_hostname].setup_user_home', task['ansible.builtin.command']['stdin'])

    ##################################################################################################################################################
    # test_runtime_skips_fail_and_remaining_checks_are_wiredメソッド
    # 道具が存在しても必須試験のskipは失敗し、設定・構文・YAMLの入口もPRで実行する。
    ##################################################################################################################################################
    def test_runtime_skips_fail_and_remaining_checks_are_wired(self):
        from validate import required_runtime_tests
        from types import SimpleNamespace
        from unittest.mock import patch
        for skipped in ([], [(self, 'another reason')]):
            result = SimpleNamespace(wasSuccessful=lambda: True, skipped=skipped, testsRun=4, failures=[], errors=[], unexpectedSuccesses=[])
            with patch.object(required_runtime_tests.unittest, 'TextTestRunner') as runner:
                runner.return_value.run.return_value = result
                self.assertEqual(1 if skipped else 0, required_runtime_tests.main())
        workflow = yaml.safe_load(((Path(__file__).resolve().parents[4] / '.github/workflows/validate.yml')).read_text(encoding='utf-8'))
        commands = '\n'.join(step.get('run', '') for job in workflow['jobs'].values() for step in job['steps'])
        for text in ('python3 platforms/setup/validate/required_runtime_tests.py', 'python3 platforms/setup/validate/validate_settings.py', 'bash -n "$file"', 'platforms/kubernetes/ platforms/setup/ platforms/settings/ .github/workflows/'):
            self.assertIn(text, commands)

    ##################################################################################################################################################
    # test_create_repair_and_retryメソッド
    # 1commitから作成し、再実行は変更せず、弱まったルールだけを修復する。
    ##################################################################################################################################################
    def test_create_repair_and_retry(self):
        stored = {}
        writes = []
        repo = {'private': False, 'owner': dict(type='User', id=42)}

        ##############################################################################################################################################
        # api 関数
        # 鍵とrepositoryルールだけを返す模擬API。
        ##############################################################################################################################################
        def api(path, token, method='GET', data=None):
            if path == '/repos/fixture/Linux':
                if method == 'PATCH':
                    self.assertEqual(data, {'delete_branch_on_merge': True})
                    repo.update(data)
                    writes.append(method)
                return repo
            if '/keys?' in path:
                return [{'key': 'ssh-ed25519 fixture comment', 'read_only': False}]
            if '/rulesets?' in path:
                return [dict(value, id=key) for key, value in stored.items()]
            if method == 'POST':
                key = len(stored) + 1
                stored[key] = copy.deepcopy(data)
                writes.append(method)
                return {'id': key}
            key = int(path.rsplit('/', 1)[1])
            if method == 'PUT':
                stored[key] = copy.deepcopy(data)
                writes.append(method)
            return dict(stored[key], id=key, source_type='Repository')
        settings = {'github': {'owner': 'fixture', 'repo': 'Linux', 'token': 'synthetic'}}
        rules.ensure(settings, 'ssh-ed25519 fixture', api)
        self.assertEqual(['PATCH'] + ['POST'] * 4, writes)
        writes.clear()
        rules.ensure(settings, 'ssh-ed25519 fixture', api)
        self.assertEqual([], writes)
        stored[2]['enforcement'] = 'disabled'
        rules.ensure(settings, 'ssh-ed25519 fixture', api)
        self.assertEqual(['PUT'], writes)
        for policy in rules.policies(dict(type='User', id=42)):
            self.assertTrue(any(rules.matches(value, policy) for value in stored.values()))

    ##################################################################################################################################################
    # test_other_writing_keys_and_api_failure_stopメソッド
    # 別の書込み鍵と権限・プラン不足を成功扱いにせず、鍵を削除しない。
    ##################################################################################################################################################
    def test_other_writing_keys_and_api_failure_stop(self):
        settings = {'github': {'owner': 'fixture', 'repo': 'Linux', 'token': 'synthetic'}}
        for keys in ([], [{'key': 'ssh-ed25519 other', 'read_only': False}], [{'key': 'ssh-ed25519 fixture', 'read_only': False}, {'key': 'ssh-ed25519 other', 'read_only': False}]):
            api = Mock(side_effect=[keys, []])
            with self.assertRaises(ValueError):
                rules.ensure(settings, 'ssh-ed25519 fixture', api)
            self.assertTrue(all(not call.kwargs for call in api.call_args_list))
        from security.ssh_keys import SetupError
        for metadata in ({'private': True}, {}):
            api = Mock(side_effect=[[{'key': 'ssh-ed25519 fixture', 'read_only': False}], [], metadata])
            with self.assertRaisesRegex(SetupError, '非公開'):
                rules.ensure(settings, 'ssh-ed25519 fixture', api)
            self.assertTrue(all(not call.kwargs for call in api.call_args_list))
        api = Mock(side_effect=PermissionError('synthetic'))
        with self.assertRaises(PermissionError):
            rules.ensure(settings, 'ssh-ed25519 fixture', api)

    ##################################################################################################################################################
    # test_policy_rejects_failed_pr_and_preserves_historyメソッド
    # 承認0でもPRと成功チェックを必須にし、鍵にも強制push・削除を許さない。
    ##################################################################################################################################################
    def test_policy_rejects_failed_pr_and_preserves_history(self):
        history, pr, result, merge = rules.policies(dict(type='User', id=42))
        self.assertEqual(['refs/heads/test-result'], result['conditions']['ref_name']['include'])
        self.assertEqual({'creation', 'update', 'deletion', 'non_fast_forward'}, {r['type'] for r in result['rules']})
        self.assertEqual(pr['bypass_actors'], result['bypass_actors'])
        self.assertEqual(history['conditions'], merge['conditions'])
        self.assertEqual([dict(type='update')], merge['rules'])
        self.assertEqual(pr['bypass_actors'] + [dict(actor_type='User', actor_id=42, bypass_mode='pull_request')], merge['bypass_actors'])
        with self.assertRaises(ValueError):
            rules.policies(dict(type='User', id=False))
        self.assertEqual([], history['bypass_actors'])
        self.assertEqual({'deletion', 'non_fast_forward'}, {item['type'] for item in history['rules']})
        self.assertEqual([{'actor_type': 'DeployKey', 'actor_id': None, 'bypass_mode': 'always'}], pr['bypass_actors'])
        self.assertEqual(['refs/heads/main'], pr['conditions']['ref_name']['include'])
        self.assertEqual([], pr['conditions']['ref_name']['exclude'])
        self.assertEqual(0, pr['rules'][0]['parameters']['required_approving_review_count'])
        checks = pr['rules'][1]['parameters']
        self.assertTrue(checks['strict_required_status_checks_policy'])
        self.assertFalse(checks['do_not_enforce_on_create'])
        self.assertEqual(set(rules.CHECKS), {item['context'] for item in checks['required_status_checks']})
        self.assertTrue(all(item['integration_id'] == 15368 for item in checks['required_status_checks']))
        for field, value in (('bypass_actors', []), ('enforcement', 'disabled'), ('rules', [])):
            changed = dict(pr, **{field: value})
            self.assertFalse(rules.matches(changed, pr))

    ##################################################################################################################################################
    # test_pr_workflow_names_safety_and_single_discoveryメソッド
    # フォークPRもhosted・読取りだけで実行し、全jobの成功だけを必須名へ集約する。
    ##################################################################################################################################################
    def test_pr_workflow_names_safety_and_single_discovery(self):
        documents = []
        for name in ('test.yml', 'validate.yml'):
            text = (ROOT / '.github/workflows' / name).read_text(encoding='utf-8')
            doc = yaml.safe_load(text)
            trigger = doc.get('on', doc.get(True))
            self.assertEqual({'branches': ['main']}, trigger['pull_request'])
            self.assertNotIn('pull_request_target', trigger)
            self.assertEqual({'contents': 'read'}, doc['permissions'])
            self.assertNotRegex(text, r'\$\{\{[^}]*secrets[.\[]')
            for key, job in doc['jobs'].items():
                self.assertEqual('ubuntu-24.04', job['runs-on'])
                self.assertNotIn('environment', job)
                self.assert_job_permissions(name, key, job)
                for step in job['steps']:
                    if step.get('uses', '').startswith('actions/checkout@'):
                        self.assertIs(False, step['with']['persist-credentials'])
            documents.append(doc)
        self.assertEqual(rules.CHECKS[0], documents[0]['jobs']['test']['name'])
        jobs = documents[1]['jobs']
        gate = jobs['pr-gate']
        self.assertEqual(rules.CHECKS[1], gate['name'])
        self.assertEqual('${{ always() }}', gate['if'])
        self.assertEqual(set(jobs) - {'pr-gate'}, set(gate['needs']))
        code = '\n'.join(gate['steps'][0]['run'].splitlines()[1:-1])
        from unittest.mock import patch
        for result in ('success', 'failure', 'skipped', 'cancelled'):
            rows = {key: {'result': 'success'} for key in gate['needs']}
            rows['codeql-main']['result'] = 'skipped'
            rows['codeql']['result'] = result
            with patch.dict('os.environ', RESULTS=json.dumps(rows), GITHUB_EVENT_NAME='pull_request'):
                if result == 'success':
                    exec(code, {})
                else:
                    with self.assertRaises(SystemExit) as stopped:
                        exec(code, {})
                    self.assertEqual(1, stopped.exception.code)
        commands = '\n'.join(step.get('run', '') for job in jobs.values() for step in job['steps'])
        self.assertEqual(1, commands.count('bash platforms/setup/validate/validate_python.sh'))
        self.assertNotIn('validate_all.sh', commands)
        discover = ((Path(__file__).resolve().parents[4] / 'platforms/setup/validate/validate_python.sh')).read_text(encoding='utf-8')
        self.assertIn("-p 'test_*.py'", discover)
        self.assertTrue(((Path(__file__).resolve().parents[4] / 'platforms/setup/validate/confirmation/run/test_confirmation_test.py')).is_file())
