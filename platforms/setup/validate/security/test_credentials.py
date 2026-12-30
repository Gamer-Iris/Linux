######################################################################################################################################################
# ファイル   : test_credentials.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import contextlib
import copy
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from security import credentials
from security import credential_apps as actions
from security import application_secrets
from core import operations_runtime
from security.ssh_keys import SetupError
from validate.crosscutting.test_validate_settings import valid_settings


######################################################################################################################################################
# fixture 関数
# 認証変更前の試験値と任意機能の状態を作る。
######################################################################################################################################################
def fixture():
    value = valid_settings()
    value['password'] = 'synthetic-old-os-password'
    value['databases']['root_password'] = 'synthetic-old-root-password'
    value['argocd'] = {'admin_password': 'synthetic-old-argo-password'}
    value['app_secrets']['minecraft'] = {f'rcon_password_server{i}': 'synthetic-rcon-password' for i in (1, 2)}
    value['features'] = {'discord': False, 'smb': False, 'cloudflare': True}
    return value


######################################################################################################################################################
# CredentialTestsクラス
# 認証変更の許可範囲、対象照合、事前退避と公開再開の条件を確認する。
######################################################################################################################################################
class CredentialTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_backup_password_uses_current_os_authenticationメソッド
    # OS認証の変更前後とも、新旧SMB認証を現在のsudo認証で接続する。
    ##################################################################################################################################################
    def test_backup_password_uses_current_os_authentication(self):
        before, after = fixture(), fixture()
        after['password'] = 'synthetic-new-os-password'
        after['backup']['smb_password'] = 'synthetic-new-backup-password'
        for item in (before, after):
            for node in item['nodes']['control_plane']:
                node['password'] = ''
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            (state / 'cluster-uid').write_text('synthetic-cluster')
            (state / 'latest-full-backup').write_text('20270103T000000Z-abcdef01')
            for new_os, failed in ((False, False), (True, True)):
                with self.subTest(new_os=new_os, failed=failed), patch.object(credentials, 'privileged', side_effect=[None] if new_os else [SetupError('old OS authentication required'), None]), patch.object(credentials.backup_store, 'unmount_store'), patch.object(credentials.backup_store, 'mount_store') as mount, patch.object(credentials.backup_store, 'Store') as store:
                    store.return_value.read.side_effect = SetupError('read failed') if failed else None
                    if failed:
                        with self.assertRaises(SetupError):
                            credentials.reconnect_backup(before, after, state)
                    else:
                        credentials.reconnect_backup(before, after, state)
                    for call in mount.call_args_list:
                        self.assertEqual((after if new_os else before)['password'], call.args[0]['password'])
                    self.assertEqual(after['backup'], mount.call_args_list[0].args[0]['backup'])
                    if failed:
                        self.assertEqual(before['backup'], mount.call_args_list[-1].args[0]['backup'])

    ##################################################################################################################################################
    # test_backup_password_reconnect_and_failure_restoreメソッド
    # 共有を再接続して退避物を読み、失敗時は旧認証を再接続する。
    ##################################################################################################################################################
    def test_backup_password_reconnect_and_failure_restore(self):
        before, after = fixture(), fixture()
        after['backup']['smb_password'] = 'synthetic-new-backup-password'
        self.assertEqual(['backup.smb_password'], credentials.changes(before, after))
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            (state / 'cluster-uid').write_text('synthetic-cluster')
            (state / 'latest-full-backup').write_text('20270103T000000Z-abcdef01')
            calls = []
            with patch.object(credentials.backup_store, 'unmount_store', side_effect=lambda value: calls.append(('unmount', value))), patch.object(credentials.backup_store, 'mount_store', side_effect=lambda value, uid, **options: calls.append(('mount', value))), patch.object(credentials.backup_store, 'Store') as store:
                credentials.reconnect_backup(before, after, state)
                self.assertEqual([('unmount', before), ('mount', after)], calls)
                store.return_value.read.assert_called_once_with('20270103T000000Z-abcdef01', 'settings')
                store.return_value.read.side_effect = SetupError('synthetic-failure')
                calls.clear()
                with self.assertRaises(SetupError):
                    credentials.reconnect_backup(before, after, state)
                self.assertEqual([('unmount', before), ('mount', after), ('unmount', after), ('mount', before)], calls)
                store.return_value.read.side_effect = None
                calls.clear()
                credentials.reconnect_backup(before, after, state)
                self.assertEqual([('unmount', before), ('mount', after)], calls)

    ##################################################################################################################################################
    # test_changes_reject_network_user_identity_weak_or_newline_before_mutationメソッド
    # 認証変更でネットワーク・利用者名・復号鍵を変えず、不正な新パスワードを拒否する。
    ##################################################################################################################################################
    def test_changes_reject_network_user_identity_weak_or_newline_before_mutation(self):
        value = fixture()
        for path, content in [
            ('network.gateway', '192.0.2.1'), ('applications.homepage.admin_user', 'another'),
            ('password', 'short'), ('password', 'synthetic-password\n'), ('backup.key_passphrase', 'synthetic-new-key-password')
        ]:
            other = copy.deepcopy(value)
            target = other
            keys = path.split('.')
            for key in keys[:-1]:
                target = target[key]
            target[keys[-1]] = content
            with self.subTest(path=path), self.assertRaises(SetupError):
                credentials.changes(value, other)
        other = copy.deepcopy(value)
        other['databases']['database1']['password'] = 'synthetic-new-password'
        self.assertEqual(['databases.database1.password'], credentials.changes(value, other))

    ##################################################################################################################################################
    # test_navidrome_rerun_uses_new_password_without_writeメソッド
    # 新パスワードで既に認証できればNavidromeを再変更しないことを確かめる。
    ##################################################################################################################################################
    def test_navidrome_rerun_uses_new_password_without_write(self):
        value = fixture()
        with patch.object(actions, 'forward', return_value=contextlib.nullcontext('local')), patch.object(actions, 'request_json', return_value=(200, {'username': 'fixture', 'isAdmin': True})) as api:
            actions.navidrome(value, value)
        self.assertEqual(1, api.call_count)

    ##################################################################################################################################################
    # test_navidrome_only_changes_exact_admin_then_checks_new_loginメソッド
    # 管理者の識別が一致するときだけ変更し、新しい値でログインを再確認する。
    ##################################################################################################################################################
    def test_navidrome_only_changes_exact_admin_then_checks_new_login(self):
        before, after = fixture(), fixture()
        after['applications']['navidrome']['admin_password'] = 'synthetic-new-password'
        logged = {'username': 'fixture', 'isAdmin': True, 'id': 'synthetic-id', 'token': 'synthetic-token'}
        replies = [(401, {}), (200, logged), (200, {'userName': 'fixture', 'isAdmin': True}), (200, {}), (200, logged)]
        with patch.object(actions, 'forward', return_value=contextlib.nullcontext('local')), patch.object(actions, 'request_json', side_effect=replies) as api:
            actions.navidrome(before, after)
        write = api.call_args_list[3]
        self.assertEqual('PUT', write.kwargs['method'])
        self.assertEqual(after['applications']['navidrome']['admin_password'], write.args[2]['password'])
        replies[2] = (200, {'userName': 'someone-else', 'isAdmin': True})
        with patch.object(actions, 'forward', return_value=contextlib.nullcontext('local')), patch.object(actions, 'request_json', side_effect=replies) as api, self.assertRaises(SetupError):
            actions.navidrome(before, after)
        self.assertEqual(3, api.call_count)

    ##################################################################################################################################################
    # test_grafana_checks_id_and_new_login_after_putメソッド
    # Grafana管理者IDを使って変更し、新しい認証が通らなければ失敗する。
    ##################################################################################################################################################
    def test_grafana_checks_id_and_new_login_after_put(self):
        value = fixture()
        replies = [(401, {}), (200, {}), (200, {'login': 'admin', 'isGrafanaAdmin': True, 'id': 8}), (200, {}), (401, {})]
        with patch.object(actions, 'forward', return_value=contextlib.nullcontext('local')), patch.object(actions, 'request_json', side_effect=replies) as api, self.assertRaises(SetupError):
            actions.grafana(value, value)
        self.assertEqual('/api/admin/users/8/password', api.call_args_list[3].args[1])

    ##################################################################################################################################################
    # test_database_password_stays_in_stdin_and_literals_preserve_quotesメソッド
    # DB認証は標準入力だけへ渡し、SQLの引用符と逆斜線を正しくescapeする。
    ##################################################################################################################################################
    def test_database_password_stays_in_stdin_and_literals_preserve_quotes(self):
        secret = "synthetic'quote\\password"
        with patch.object(actions, 'kubectl') as command:
            actions.sql(secret, 'SELECT 1;')
        self.assertNotIn(secret, ' '.join(command.call_args.args))
        self.assertTrue(command.call_args.kwargs['data'].startswith(secret.encode() + b'\n'))
        self.assertEqual("'synthetic\\'quote\\\\password'", actions.literal(secret))

    ##################################################################################################################################################
    # test_database_refuses_unknown_current_root_and_ambiguous_userメソッド
    # 現在のroot認証不明や一般ユーザーへのroot指定を拒否することを確かめる。
    ##################################################################################################################################################
    def test_database_refuses_unknown_current_root_and_ambiguous_user(self):
        value = fixture()
        with patch.object(actions, 'sql', return_value=types.SimpleNamespace(returncode=1, stdout=b'')) as sql, self.assertRaises(SetupError):
            actions.database(value, value)
        self.assertEqual(2, sql.call_count)
        value['databases']['database1']['username'] = 'root'
        with patch.object(actions, 'sql', return_value=types.SimpleNamespace(returncode=0, stdout=b'1')) as sql, self.assertRaises(SetupError):
            actions.database(value, value)
        self.assertEqual(1, sql.call_count)

    ##################################################################################################################################################
    # test_secrets_are_all_sealed_before_first_cluster_mutationメソッド
    # 全Secretの暗号化が済むまでクラスタへ一件も反映しないことを確かめる。
    ##################################################################################################################################################
    def test_secrets_are_all_sealed_before_first_cluster_mutation(self):
        value = fixture()
        count = 0

        ##############################################################################################################################################
        # seal 関数
        # 一件目の暗号化を模擬し、二件目で失敗を起こす。
        ##############################################################################################################################################
        def seal(args, data):
            nonlocal count
            count += 1
            plain = json.loads(data)
            if count == 2:
                raise SetupError('synthetic-seal-failure')
            return types.SimpleNamespace(stdout=json.dumps({'kind': 'SealedSecret', 'metadata': plain['metadata']}).encode())
        with patch('security.homepage_credentials.current', return_value={'password_hash': 'synthetic', 'session_key': 'synthetic'}), patch.object(application_secrets, 'command', side_effect=seal), patch.object(application_secrets, 'kubectl') as mutate, self.assertRaises(SetupError):
            application_secrets.apply(value)
        mutate.assert_not_called()

    ##################################################################################################################################################
    # test_failed_authentication_check_keeps_public_connector_stoppedメソッド
    # アプリ認証の再確認に失敗したらCloudflareを再開しないことを確かめる。
    ##################################################################################################################################################
    def test_failed_authentication_check_keeps_public_connector_stopped(self):
        with tempfile.TemporaryDirectory() as temp:
            quiet = operations_runtime.Quiesce(fixture(), Path(temp), '20270102T000000Z-12345678', 'credentials')
            quiet.saved = {
                'workloads': [
                    {'namespace': 'homepage', 'kind': 'deployments', 'name': 'homepage', 'uid': 'wp', 'replicas': 1},
                    {'namespace': 'cloudflare', 'kind': 'deployments', 'name': 'cloudflare', 'uid': 'cf', 'replicas': 1}
                ]
            }
            with patch.object(quiet, 'check_uid'), patch.object(operations_runtime, 'kubectl') as command, self.assertRaises(SetupError):
                quiet.resume(checks=Mock(side_effect=SetupError('synthetic-auth-failure')))
            self.assertFalse(any('cloudflare' in call.args for call in command.call_args_list))

    ##################################################################################################################################################
    # test_failed_backup_prevents_application_or_os_password_changesメソッド
    # 事前バックアップ失敗で認証変更を始めず、旧設定と再開記録を残す。
    ##################################################################################################################################################
    def test_failed_backup_prevents_application_or_os_password_changes(self):
        before, after = fixture(), fixture()
        after['password'] = 'synthetic-new-os-password'
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state = Path(temp)
            baseline = state / 'current-settings.yml'
            baseline.write_text(yaml.safe_dump(before), encoding='utf-8')
            settings = state / 'settings.yml'
            settings.write_text(yaml.safe_dump(after), encoding='utf-8')
            stack.enter_context(patch.object(credentials.apps, 'SETTINGS', settings))
            stack.enter_context(patch.object(credentials, 'run_backup', side_effect=SetupError('synthetic-backup-failure')))
            quiet = stack.enter_context(patch.object(credentials, 'Quiesce'))
            os_change = stack.enter_context(patch.object(credentials, 'os_password'))
            with self.assertRaises(SetupError):
                credentials.rotate(after, state)
            quiet.assert_not_called()
            os_change.assert_not_called()
            self.assertEqual(before, yaml.safe_load(baseline.read_text()))
            self.assertTrue((state / 'credentials-pending.json').exists())

    ##################################################################################################################################################
    # test_later_failure_restores_old_smb_authenticationメソッド
    # 共有の切替後の失敗でも旧認証へ戻し、次回は新認証の確認から再開する。
    ##################################################################################################################################################
    def test_later_failure_restores_old_smb_authentication(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            old = {'backup': {'smb_password': 'synthetic-old-password'}}
            new = {'backup': {'smb_password': 'synthetic-new-password'}}
            (state / 'current-settings.yml').write_text(yaml.safe_dump(old))
            (state / 'cluster-uid').write_text('fixture')
            pending = state / 'credentials-pending.json'
            pending.write_text(json.dumps({'complete': ['backup', 'backup-authentication']}))
            with patch.object(credentials, 'rotate_steps', side_effect=SetupError('later failure')), patch.object(credentials.backup_store, 'unmount_store') as unmount, patch.object(credentials.backup_store, 'mount_store') as mount:
                with self.assertRaises(SetupError):
                    credentials.rotate(new, state)
                unmount.assert_called_once_with(new)
                mount.assert_called_once_with(old, 'fixture', read_only=True)
            self.assertEqual(['backup'], json.loads(pending.read_text())['complete'])


if __name__ == '__main__':
    unittest.main()
