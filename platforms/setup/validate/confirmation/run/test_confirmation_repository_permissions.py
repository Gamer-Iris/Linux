######################################################################################################################################################
# ファイル   : test_confirmation_repository_permissions.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""外部接続を全て模擬し、範囲外の拒否と登録物の後片付けを確かめる。"""
import base64
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.external import confirmation_external as external
from confirmation.external import confirmation_external_repository as repo


######################################################################################################################################################
# access 関数
# 合成した発行記録を作り、実際のキーや設定を使わない。
######################################################################################################################################################
def access():
    return {
        'token': 'github_pat_synthetic', 'owner': 'test-owner', 'repository': 'test-confirmation',
        'expires_at': (datetime.now(timezone.utc) + timedelta(days=3)).isoformat(),
        'issuance': {'repository_access': 'selected', 'repositories': ['test-owner/test-confirmation'], 'permissions': dict(repo.PERMISSIONS), 'account_permissions': {}}
    }


######################################################################################################################################################
# FakeRepositoryクラス
# 許可したAPIだけを模擬し、作成・全体削除は即座に失敗させる。
######################################################################################################################################################
class FakeRepository:
    ##################################################################################################################################################
    # __init__メソッド
    # 目印だけの専用先を用意する。
    ##################################################################################################################################################
    def __init__(self):
        self.info = {'id': 123, 'name': 'test-confirmation', 'owner': {'login': 'test-owner'}, 'private': True, 'fork': False, 'default_branch': 'main'}
        self.files = {repo.MARKER: json.dumps(repo.MARKER_VALUE)}
        self.secrets = {}
        self.runs = []
        self.repositories = [dict(self.info, full_name='test-owner/test-confirmation')]
        self.calls = []
        self.fail = None
        self.fail_after = None
        self.completed = True
        self.bad_result = False
        self.prefix = '/repos/test-owner/test-confirmation'

    ##################################################################################################################################################
    # missingメソッド
    # 合成した404を返す。
    ##################################################################################################################################################
    def missing(self):
        raise urllib.error.HTTPError('https://example.invalid', 404, 'missing', {}, None)

    ##################################################################################################################################################
    # __call__メソッド
    # 呼出しを記録し、応答が途切れた登録も再現する。
    ##################################################################################################################################################
    def __call__(self, path, token, method='GET', data=None):
        self.calls.append((method, path))
        if self.fail and self.fail(method, path):
            raise TimeoutError('synthetic-hidden')
        result = self.respond(path, token, method, data)
        if self.fail_after and self.fail_after(method, path):
            self.fail_after = None
            raise TimeoutError('synthetic-hidden')
        return result

    ##################################################################################################################################################
    # respondメソッド
    # 試験資材の内容・実行・削除後の不存在を模擬する。
    ##################################################################################################################################################
    def respond(self, path, token, method, data):
        if path == '/user' and method == 'GET':
            return {'login': 'test-owner'}
        if path.startswith('/user/repos?') and method == 'GET':
            return self.repositories
        if path == self.prefix and method == 'GET':
            return self.info
        if not path.startswith(self.prefix + '/'):
            if method == 'GET' and path.endswith('/actions/secrets?per_page=1'):
                return self.missing()
            raise AssertionError('forbidden API: ' + method + ' ' + path)
        part = path[len(self.prefix):].split('?')[0]
        if part == '/branches':
            return [{'name': 'main'}]
        if part == '/tags':
            return []
        if part.startswith('/git/trees/'):
            return {'truncated': False, 'tree': [{'path': name, 'type': 'blob', 'mode': '100644'} for name in self.files]}
        if part.startswith('/contents/'):
            name = part[len('/contents/'):]
            if method == 'PUT':
                self.files[name] = base64.b64decode(data['content']).decode()
                return {'content': {'sha': name + '-sha'}}
            if name not in self.files:
                return self.missing()
            if method == 'DELETE':
                del self.files[name]
                return {}
            return {'sha': name + '-sha', 'type': 'file', 'content': base64.b64encode(self.files[name].encode()).decode()}
        if part == '/actions/secrets/public-key':
            return {'key': 'synthetic', 'key_id': '1'}
        if part == '/actions/secrets':
            return {'total_count': len(self.secrets), 'secrets': [{'name': name} for name in self.secrets]}
        if part == '/actions/secrets/TEST_TARGETS':
            if method == 'PUT':
                self.secrets['TEST_TARGETS'] = True
                return None
            if 'TEST_TARGETS' not in self.secrets:
                return self.missing()
            if method == 'DELETE':
                del self.secrets['TEST_TARGETS']
                return None
            return {'name': 'TEST_TARGETS'}
        if part.endswith('/dispatches'):
            marker = yaml.safe_load(self.files[repo.WORKFLOW])['run-name']
            self.runs = [{'id': 1, 'path': repo.WORKFLOW, 'display_title': marker, 'status': 'completed' if self.completed else 'in_progress', 'conclusion': 'success'}]
            self.files['result.json'] = json.dumps({'schema': 1, 'run': 'wrong' if self.bad_result else marker, 'checks': {'W07-01': 'OK', 'W08-03': 'OK'}})
            return None
        if part.endswith(('/disable', '/enable')):
            return None
        if part in ('/actions/runs', '/actions/workflows/confirmation.yml/runs'):
            return {'total_count': len(self.runs), 'workflow_runs': list(self.runs)}
        if part == '/actions/runs/1/cancel':
            self.runs[0]['status'] = 'completed'
            return None
        if part == '/actions/runs/1':
            if method == 'DELETE':
                self.runs = []
            if not self.runs:
                if method == 'DELETE':
                    return None
                return self.missing()
            return self.runs[0]
        raise AssertionError('unmodelled API: ' + method + ' ' + path)


######################################################################################################################################################
# Review35Testsクラス
# 正常・相違・読取不能・途中失敗・後片付けを各境界で検査する。
######################################################################################################################################################
class Review35Tests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 全ての接続と待機を模擬へ置き換える。
    ##################################################################################################################################################
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.state = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.fake = FakeRepository()
        self.key = access()
        self.plan = {'deadline': external.time.time() + 300, 'web': {'W07-01': 'https://example.invalid'}, 'open': True, 'full': False}
        self.stack.enter_context(patch.object(repo, 'api', side_effect=self.fake))
        self.stack.enter_context(patch.object(external, 'api', side_effect=self.fake))
        self.stack.enter_context(patch.object(repo.time, 'sleep'))
        self.stack.enter_context(patch.object(external, 'encrypt', return_value='encrypted'))

    ##################################################################################################################################################
    # test_marker_only_preflight_is_read_onlyメソッド
    # 所有者と目印だけの正常な先を読取だけで確認する。
    ##################################################################################################################################################
    def test_marker_only_preflight_is_read_only(self):
        external.validate_access(self.key)
        self.assertEqual(repo.preflight(self.key, self.state)['id'], 123)
        self.assertTrue(all(method == 'GET' for method, _ in self.fake.calls))
        self.assertFalse((self.state / repo.JOURNAL).exists())

    ##################################################################################################################################################
    # test_wrong_owner_name_privacy_marker_or_other_content_is_refusedメソッド
    # 対象の相違を全て更新前に拒否する。
    ##################################################################################################################################################
    def test_wrong_owner_name_privacy_marker_or_other_content_is_refused(self):
        variants = [('owner', {'login': 'other'}), ('name', 'other'), ('private', False), ('fork', True)]
        for field, value in variants:
            old = self.fake.info[field]
            self.fake.info[field] = value
            with self.assertRaises(external.SetupError):
                repo.preflight(self.key, self.state)
            self.fake.info[field] = old
        for name, value in ((repo.MARKER, '{}'), ('README.md', 'other')):
            old = dict(self.fake.files)
            self.fake.files[name] = value
            with self.assertRaises(external.SetupError):
                repo.preflight(self.key, self.state)
            self.fake.files = old
        self.assertTrue(all(method == 'GET' for method, _ in self.fake.calls))

    ##################################################################################################################################################
    # test_classic_source_names_and_broad_issuance_stop_before_publishメソッド
    # キー種類・取得元・全件指定・過大権限は公開前に拒否する。
    ##################################################################################################################################################
    def test_classic_source_names_and_broad_issuance_stop_before_publish(self):
        variants = []
        for token in ('ghp_synthetic', 'gho_synthetic', 'synthetic', ''):
            variants.append(dict(access(), token=token))
        for name in ('Linux', 'WINDOWS', 'Minecraft', 'other-source'):
            variants.append(dict(access(), repository=name, source_names=['other-source']))
        for field, value in (('repository_access', 'all'), ('repositories', ['test-owner/test-confirmation', 'test-owner/other']), ('account_permissions', {'emails': 'read'}), ('permissions', dict(repo.PERMISSIONS, administration='write'))):
            key = access()
            key['issuance'][field] = value
            variants.append(key)
        with patch.object(external, 'require_timed_entry'), patch.object(external, 'command') as command:
            for key in variants:
                with self.assertRaises(external.SetupError):
                    external.exercise(key, self.plan, self.state, True)
            command.assert_not_called()
        self.assertEqual(self.fake.calls, [])
        self.assertIn('other-source', repo.source_names({'source': {'repository': 'https://github.com/example/other-source.git'}}))

    ##################################################################################################################################################
    # test_other_repository_access_and_unreadable_listing_prevent_publishメソッド
    # 範囲外の非公開先と対象一覧を読めない場合に公開しない。
    ##################################################################################################################################################
    def test_other_repository_access_and_unreadable_listing_prevent_publish(self):
        self.fake.repositories.append({'id': 456, 'private': True, 'full_name': 'test-owner/other'})
        with patch.object(external, 'require_timed_entry'), patch.object(external, 'command') as command:
            with self.assertRaises(external.SetupError):
                external.exercise(self.key, self.plan, self.state, True)
            command.assert_not_called()
            self.fake.repositories.pop()
            self.fake.fail = lambda method, path: path.startswith('/user/repos?')
            with self.assertRaises(TimeoutError):
                external.exercise(self.key, self.plan, self.state, True)
            command.assert_not_called()
        self.assertTrue(all(method == 'GET' for method, _ in self.fake.calls))

    ##################################################################################################################################################
    # test_public_read_only_is_allowed_but_secret_access_is_refusedメソッド
    # 公開先の読取だけは許容し、別のsecret管理権限は拒否する。
    ##################################################################################################################################################
    def test_public_read_only_is_allowed_but_secret_access_is_refused(self):
        self.fake.repositories.append({'id': 456, 'private': False, 'full_name': 'test-owner/other'})
        repo.preflight(self.key, self.state)
        original = self.fake.respond

        ##############################################################################################################################################
        # response 関数
        # 別の公開先のsecretメタ情報を読める過大なキーを模擬する。
        ##############################################################################################################################################
        def response(path, token, method, data):
            if path == '/repos/test-owner/other/actions/secrets?per_page=1':
                return {'total_count': 0, 'secrets': []}
            return original(path, token, method, data)
        with patch.object(self.fake, 'respond', side_effect=response), self.assertRaises(external.SetupError):
            repo.preflight(self.key, self.state)

    ##################################################################################################################################################
    # test_truncated_tree_extra_refs_secrets_and_runs_are_refusedメソッド
    # 別の内容や途中までしか読めない一覧では更新しない。
    ##################################################################################################################################################
    def test_truncated_tree_extra_refs_secrets_and_runs_are_refused(self):
        variants = [('/git/trees/main', {'truncated': True, 'tree': []}), ('/branches', [{'name': 'main'}, {'name': 'other'}]), ('/tags', [{'name': 'other'}]), ('/actions/secrets', {'total_count': 1, 'secrets': [{'name': 'OTHER'}]}), ('/actions/runs', {'total_count': 1, 'workflow_runs': [{'id': 2}]})]
        original = self.fake.respond
        for suffix, value in variants:
            ##########################################################################################################################################
            # response 関数
            # 一つだけ相違のある応答を返す。
            ##########################################################################################################################################
            def response(path, token, method, data):
                return value if path.split('?')[0] == self.fake.prefix + suffix else original(path, token, method, data)
            with patch.object(self.fake, 'respond', side_effect=response), self.assertRaises(external.SetupError):
                repo.preflight(self.key, self.state)
        self.assertTrue(all(method == 'GET' for method, _ in self.fake.calls))

    ##################################################################################################################################################
    # test_public_permission_denial_and_rate_limit_are_distinguishedメソッド
    # 権限の拒否だけを認め、制限・通信・認証切れを合格にしない。
    ##################################################################################################################################################
    def test_public_permission_denial_and_rate_limit_are_distinguished(self):
        body = b'{"message":"Resource not accessible by personal access token"}'
        with patch.object(repo, 'api', side_effect=urllib.error.HTTPError('https://example.invalid', 403, 'denied', {}, io.BytesIO(body))):
            self.assertFalse(repo.can_read_other_secrets('/synthetic', 'synthetic'))
        for status, headers, data in ((403, {'X-RateLimit-Remaining': '0'}, body), (403, {}, b'{"message":"rate limit"}'), (401, {}, b'{}'), (500, {}, b'{}')):
            with patch.object(repo, 'api', side_effect=urllib.error.HTTPError('https://example.invalid', status, 'denied', headers, io.BytesIO(data))), self.assertRaises(urllib.error.HTTPError):
                repo.can_read_other_secrets('/synthetic', 'synthetic')

    ##################################################################################################################################################
    # test_normal_result_removes_registered_resources_not_repositoryメソッド
    # 正常な結果の後に全登録物の不存在を確認する。
    ##################################################################################################################################################
    def test_normal_result_removes_registered_resources_not_repository(self):
        self.assertEqual(external.hosted_run(self.key, self.plan, self.state), {'W07-01': 'OK', 'W08-03': 'OK'})
        self.assertEqual(set(self.fake.files), {repo.MARKER})
        self.assertEqual(self.fake.runs, [])
        self.assertEqual(self.fake.secrets, {})
        self.assertFalse((self.state / repo.JOURNAL).exists())
        for suffix in ('/actions/secrets/TEST_TARGETS', '/contents/result.json', '/contents/' + repo.WORKFLOW, '/actions/runs/1'):
            self.assertIn(('DELETE', self.fake.prefix + suffix), self.fake.calls)
        self.assertNotIn(('DELETE', self.fake.prefix), self.fake.calls)
        self.assertNotIn(('POST', '/user/repos'), self.fake.calls)

    ##################################################################################################################################################
    # test_interrupted_writes_are_cleaned_even_without_responseメソッド
    # workflow・secret・起動の応答を失っても片付ける。
    ##################################################################################################################################################
    def test_interrupted_writes_are_cleaned_even_without_response(self):
        for suffix in ('/contents/' + repo.WORKFLOW, '/actions/secrets/TEST_TARGETS', '/dispatches'):
            self.fake.fail_after = lambda method, path: method in ('PUT', 'POST') and path.endswith(suffix)
            with self.assertRaises(TimeoutError):
                external.hosted_run(self.key, self.plan, self.state)
            self.assertEqual(set(self.fake.files), {repo.MARKER})
            self.assertFalse(self.fake.secrets or self.fake.runs)
            self.assertFalse((self.state / repo.JOURNAL).exists())

    ##################################################################################################################################################
    # test_result_read_failure_cancels_running_job_and_cleansメソッド
    # 読取不能時も実行中のjobを止めて削除する。
    ##################################################################################################################################################
    def test_result_read_failure_cancels_running_job_and_cleans(self):
        self.fake.completed = False
        self.fake.fail = lambda method, path: '/actions/workflows/confirmation.yml/runs?' in path
        with self.assertRaises(TimeoutError):
            external.hosted_run(self.key, self.plan, self.state)
        self.assertIn(('POST', self.fake.prefix + '/actions/runs/1/cancel'), self.fake.calls)
        self.assertFalse(self.fake.secrets or self.fake.runs)
        self.assertEqual(set(self.fake.files), {repo.MARKER})

    ##################################################################################################################################################
    # test_keyboard_interrupt_still_cleans_registrationメソッド
    # 中断でも既に登録したworkflowを片付ける。
    ##################################################################################################################################################
    def test_keyboard_interrupt_still_cleans_registration(self):
        with patch.object(external, 'encrypt', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            external.hosted_run(self.key, self.plan, self.state)
        self.assertEqual(set(self.fake.files), {repo.MARKER})
        self.assertFalse((self.state / repo.JOURNAL).exists())

    ##################################################################################################################################################
    # test_deleted_run_still_visible_is_not_cleanup_successメソッド
    # 削除応答だけでは実行記録が消えたと扱わない。
    ##################################################################################################################################################
    def test_deleted_run_still_visible_is_not_cleanup_success(self):
        original = self.fake.respond

        ##############################################################################################################################################
        # response 関数
        # 削除を受け付けても実行が残る状態を返す。
        ##############################################################################################################################################
        def response(path, token, method, data):
            if method == 'DELETE' and path.endswith('/actions/runs/1'):
                return None
            return original(path, token, method, data)
        with patch.object(self.fake, 'respond', side_effect=response), patch('sys.stdout', new_callable=io.StringIO) as output, self.assertRaises(external.SetupError):
            external.hosted_run(self.key, self.plan, self.state)
        self.assertIn('workflow run 1', output.getvalue())
        self.assertTrue((self.state / repo.JOURNAL).exists())

    ##################################################################################################################################################
    # test_changed_result_is_preserved_and_named_then_cleanup_can_resumeメソッド
    # 別の結果を勝手に消さず名前と記録を残す。
    ##################################################################################################################################################
    def test_changed_result_is_preserved_and_named_then_cleanup_can_resume(self):
        self.fake.bad_result = True
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            with self.assertRaises(external.SetupError):
                external.hosted_run(self.key, self.plan, self.state)
            self.assertIn('result.json', output.getvalue())
            self.assertNotIn(self.key['token'], output.getvalue())
        saved = json.loads((self.state / repo.JOURNAL).read_text())
        self.assertIn('result.json', saved['remaining'])
        value = json.loads(self.fake.files['result.json'])
        value['run'] = saved['run']
        self.fake.files['result.json'] = json.dumps(value)
        repo.cleanup(self.key, self.state)
        self.assertFalse((self.state / repo.JOURNAL).exists())

    ##################################################################################################################################################
    # test_delete_failure_keeps_names_and_journal_and_retriesメソッド
    # 削除の失敗でも他を片付け、再実行まで次の公開を止める。
    ##################################################################################################################################################
    def test_delete_failure_keeps_names_and_journal_and_retries(self):
        self.fake.fail = lambda method, path: method == 'DELETE'
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            with self.assertRaises(external.SetupError):
                external.hosted_run(self.key, self.plan, self.state)
        self.assertIn('TEST_TARGETS', output.getvalue())
        self.assertIn(repo.WORKFLOW, output.getvalue())
        with self.assertRaises(external.SetupError):
            repo.preflight(self.key, self.state)
        self.fake.fail = None
        repo.cleanup(self.key, self.state)
        self.assertFalse((self.state / repo.JOURNAL).exists())

    ##################################################################################################################################################
    # test_unreadable_or_replaced_repository_cleanup_does_not_deleteメソッド
    # 対象を再照合できない場合は削除しない。
    ##################################################################################################################################################
    def test_unreadable_or_replaced_repository_cleanup_does_not_delete(self):
        saved = repo.preflight(self.key, self.state)
        saved.update(run='confirmation:' + '0' * 32, workflow=external.workflow())
        repo.private_write(self.state / repo.JOURNAL, json.dumps(saved))
        self.fake.info['id'] = 456
        with patch('sys.stdout', new_callable=io.StringIO), self.assertRaises(external.SetupError):
            repo.cleanup(self.key, self.state)
        self.assertTrue(all(method == 'GET' for method, _ in self.fake.calls))

    ##################################################################################################################################################
    # test_secret_hidden_by_lost_permission_is_not_removedメソッド
    # 個別404でも一覧の拒否があれば、削除済みとせず名前を残す。
    ##################################################################################################################################################
    def test_secret_hidden_by_lost_permission_is_not_removed(self):
        original = self.fake.respond
        hidden = False

        ##############################################################################################################################################
        # response 関数
        # 登録後にsecretの権限だけ失われる状態を返す。
        ##############################################################################################################################################
        def response(path, token, method, data):
            nonlocal hidden
            if path.endswith('/actions/secrets/TEST_TARGETS') and method == 'PUT':
                hidden = True
            elif hidden and method == 'GET' and '/actions/secrets/TEST_TARGETS' in path:
                return self.fake.missing()
            elif hidden and method == 'GET' and path.endswith('/actions/secrets?per_page=1'):
                raise urllib.error.HTTPError('https://example.invalid', 403, 'denied', {}, None)
            return original(path, token, method, data)
        with patch.object(self.fake, 'respond', side_effect=response), patch('sys.stdout', new_callable=io.StringIO) as output, self.assertRaises(external.SetupError):
            external.hosted_run(self.key, self.plan, self.state)
        self.assertIn('TEST_TARGETS', output.getvalue())
        self.assertTrue(self.fake.secrets)
        self.assertTrue((self.state / repo.JOURNAL).exists())
        repo.cleanup(self.key, self.state)
        self.assertFalse(self.fake.secrets)


######################################################################################################################################################
# RepositoryBoundaryTestsクラス
# API窓口自身にも全体操作がないことを確認する。
######################################################################################################################################################
class RepositoryBoundaryTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_repository_create_delete_rejected_without_requestメソッド
    # 旧操作を復活させても要求が送られない。
    ##################################################################################################################################################
    def test_repository_create_delete_rejected_without_request(self):
        with patch.object(repo, 'github_api') as api:
            for path, method in (('/user/repos', 'POST'), ('/repos/test-owner/test-confirmation', 'DELETE')):
                with self.assertRaises(external.SetupError):
                    repo.api(path, 'synthetic', method)
            api.assert_not_called()


if __name__ == '__main__':
    unittest.main()
