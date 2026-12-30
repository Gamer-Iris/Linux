######################################################################################################################################################
# ファイル   : test_proposal_setup.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import base64
import contextlib
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from versions import proposal_setup as proposal
from security.ssh_keys import SetupError


######################################################################################################################################################
# ProposalSetupTestsクラス
# 対象リポジトリの制限と、暗号化・読戻しの成功条件を確認する。
######################################################################################################################################################
class ProposalSetupTests(unittest.TestCase):
    ##################################################################################################################################################
    # settingsメソッド
    # 試験専用のリポジトリ名と架空の認証値を作る。
    ##################################################################################################################################################
    def settings(self):
        return {'github': {'owner': 'fixture', 'repo': 'Linux', 'token': 'synthetic-registration-token', 'renovate_token': 'synthetic-proposal-token'}}

    ##################################################################################################################################################
    # test_other_repository_stops_before_any_api_or_installメソッド
    # 対象外リポジトリではAPIや導入処理を呼ばずに止まることを確かめる。
    ##################################################################################################################################################
    def test_other_repository_stops_before_any_api_or_install(self):
        settings = self.settings()
        settings['github']['repo'] = 'Windows'
        with patch.object(proposal, 'github') as api, patch.object(proposal, 'privileged') as install, self.assertRaises(SetupError):
            proposal.install(settings, Path('.'))
        api.assert_not_called()
        install.assert_not_called()

    ##################################################################################################################################################
    # test_public_repository_requiredメソッド
    # 非公開の登録先を拒否する。
    ##################################################################################################################################################
    def test_public_repository_required(self):
        with patch.object(proposal, 'github', return_value={'private': True}) as api, self.assertRaisesRegex(SetupError, '非公開'):
            proposal.install(self.settings(), Path('.'))
        api.assert_called_once_with('GET', '/repos/fixture/Linux', self.settings()['github']['token'])

    ##################################################################################################################################################
    # test_only_encrypted_secret_is_registered_and_failed_registration_is_not_readyメソッド
    # 暗号化値だけを登録し、登録先の読戻しが失敗したら準備完了にしないことを確かめる。
    ##################################################################################################################################################
    def test_only_encrypted_secret_is_registered_and_failed_registration_is_not_ready(self):
        from bootstrap.automation_gate import update
        for success, enabled in ((result, flag) for result in (True, False) for flag in (True, False)):
            with self.subTest(success=success), tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
                state = Path(temp)
                settings = self.settings()
                settings['github']['enabled'] = enabled
                encrypted = base64.b64encode(b'0' * (len(settings['github']['renovate_token'].encode()) + 48))
                calls = []

                ######################################################################################################################################
                # api 関数
                # 登録を記録し、指定した名前の読戻し結果を返す。
                ######################################################################################################################################
                def api(method, path, token, data=None):
                    calls.append((method, path, data))
                    if path.endswith('/Linux'):
                        return {'id': 1, 'private': False, 'full_name': 'fixture/Linux', 'default_branch': 'main'}
                    if path.endswith('/public-key'):
                        return {'key': 'synthetic-public-key', 'key_id': 'fixture'}
                    if method == 'GET' and path.endswith('/RENOVATE_TOKEN'):
                        return {'name': 'RENOVATE_TOKEN' if success else 'other'}
                    return {}
                stack.enter_context(patch.object(proposal, 'github', side_effect=api))
                api_update = stack.enter_context(patch('core.automation_runtime.github_api'))
                readiness = stack.enter_context(patch('bootstrap.automation_gate.update', side_effect=update if not enabled else None))
                stack.enter_context(patch.object(proposal, 'privileged'))
                command = stack.enter_context(patch.object(proposal, 'command', return_value=types.SimpleNamespace(stdout=encrypted)))
                if success:
                    proposal.install(settings, state)
                else:
                    with self.assertRaises(SetupError):
                        proposal.install(settings, state)
                self.assertEqual(success, (state / 'proposal-ready.json').exists())
                self.assertEqual(int(success), readiness.call_count)
                api_update.assert_not_called()
                self.assertIn(('GET', '/repos/fixture/Linux/environments/production/secrets/public-key', None), calls)
                self.assertIn('/repos/fixture/Linux/environments/production/secrets/RENOVATE_TOKEN', [path for method, path, data in calls if method == 'PUT'])
                registration = next(data for method, path, data in calls if method == 'PUT' and path.endswith('/RENOVATE_TOKEN'))
                self.assertEqual({'encrypted_value': encrypted.decode(), 'key_id': 'fixture'}, registration)
                self.assertNotIn(settings['github']['renovate_token'], ' '.join(command.call_args.args[0]))
                self.assertFalse(any(method == 'POST' for method, _, _ in calls))


if __name__ == '__main__':
    unittest.main()
