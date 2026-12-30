######################################################################################################################################################
# ファイル   : test_orchestrate.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import contextlib
import hashlib
import io
import itertools
import json
from pathlib import Path, PurePosixPath
import shlex
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import jinja2
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import orchestrate as module
from security.ssh_keys import SetupError


######################################################################################################################################################
# exports 関数
# 許可されたRook接続項目だけを含む複数行のexport文を作る。
######################################################################################################################################################
def exports(fsid='fixture-fsid'):
    values = {
        'ARGS': '[Configurations]\nnamespace = rook-ceph-external\n',
        'ROOK_EXTERNAL_FSID': fsid, 'ROOK_EXTERNAL_CEPH_MON_DATA': 'a=192.0.2.1:6789',
        'ROOK_EXTERNAL_USER_SECRET': 'fixture-key', 'CSI_CEPHFS_NODE_SECRET': 'fixture-node',
        'CSI_CEPHFS_PROVISIONER_SECRET': 'fixture-provisioner'
    }
    return ''.join(f'export {k}={shlex.quote(v)}\n' for k, v in values.items())


######################################################################################################################################################
# OrchestrationTestsクラス
# 自動構築の順序、再開条件、配布物とGitの反映対象を確認する。
######################################################################################################################################################
class OrchestrationTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_all_creates_app_secrets_before_rook_and_all_plays_stop_on_failureメソッド
    # Rook同期より前にアプリSecretを用意し、どのplayもエラーで停止することを確かめる。
    ##################################################################################################################################################
    def test_all_creates_app_secrets_before_rook_and_all_plays_stop_on_failure(self):
        tasks = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/setup/roles/control_plane/tasks/apps_base.yml')).read_text(encoding='utf-8'))
        task = next(t for t in tasks if t.get('ansible.builtin.include_tasks') == 'app_secrets.yml')
        check = jinja2.Environment(autoescape=jinja2.select_autoescape(default_for_string=False), undefined=jinja2.StrictUndefined).compile_expression(task['when'][1])
        self.assertTrue(check())
        self.assertTrue(check(setup_mode='all'))
        self.assertTrue(check(setup_mode='secrets'))
        self.assertLess(tasks.index(task), next(i for i, t in enumerate(tasks) if 'argocd app sync rook-release' in t.get('ansible.builtin.command', '')))
        plays = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/setup/site.yml')).read_text(encoding='utf-8'))
        self.assertTrue(all(play.get('any_errors_fatal') is True for play in plays))

    ##################################################################################################################################################
    # test_multiline_upstream_exports_and_reject_unknown_inputメソッド
    # 複数行の値を読める一方、未知項目・重複・コマンド・未解決変数は拒否する。
    ##################################################################################################################################################
    def test_multiline_upstream_exports_and_reject_unknown_input(self):
        self.assertEqual(module.parse_exports(exports())['ROOK_EXTERNAL_FSID'], 'fixture-fsid')
        for extra in ('export UNKNOWN=1', 'export ARGS=duplicate', 'echo unexpected', 'export NAMESPACE="$UNRESOLVED"'):
            with self.subTest(extra=extra), self.assertRaises(SetupError):
                module.parse_exports(exports() + extra)
        with self.assertRaises(SetupError):
            module.parse_exports('export NAMESPACE=rook-ceph-external')

    ##################################################################################################################################################
    # test_download_must_match_reviewed_digestメソッド
    # 取得したRookスクリプトが承認済みdigestと違えば使わないことを確かめる。
    ##################################################################################################################################################
    def test_download_must_match_reviewed_digest(self):
        with patch.object(module.urllib.request, 'urlopen', return_value=io.BytesIO(b'reviewed')):
            self.assertEqual(module.verified_script('import-external-cluster.sh', '1.21.5', hashlib.sha256(b'reviewed').hexdigest()), b'reviewed')
        with patch.object(module.urllib.request, 'urlopen', return_value=io.BytesIO(b'changed')):
            with self.assertRaises(SetupError):
                module.verified_script('import-external-cluster.sh', '1.21.5', hashlib.sha256(b'reviewed').hexdigest())

    ##################################################################################################################################################
    # test_order_and_failure_stopメソッド
    # 準備・Rook資材・Git反映・事前確認・試行・本実行の順を守り、各失敗で止める。
    ##################################################################################################################################################
    def test_order_and_failure_stop(self):
        for failed in (None, 'bootstrap', 'rook-material', 'publish-settings', 'precheck', 'dry-run', 'all'):
            seen = []

            ##########################################################################################################################################
            # record 関数
            # 実行順を記録し、指定した段階だけを失敗させる。
            ##########################################################################################################################################
            def record(name):
                seen.append(name)
                if name == failed:
                    raise SetupError('synthetic')

            ##########################################################################################################################################
            # command 関数
            # shellの呼び出し引数を構築段階へ対応付け、順序を記録する。
            ##########################################################################################################################################
            def command(args, **kwargs):
                name = 'bootstrap' if Path(args[1]).parts[-2:] == ('bootstrap', 'bootstrap.sh') else 'precheck' if '--precheck' in args else 'dry-run' if '--dry-run' in args else 'all'
                record(name)
            with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
                state = Path(temp)
                stack.enter_context(patch.object(module, 'install_resume'))
                privileged = stack.enter_context(patch.object(module, 'privileged'))
                stack.enter_context(patch.object(module, 'command', side_effect=command))
                for attr, name in (('deploy_key', 'deploy-key'), ('rook_material', 'rook-material'), ('publish_generated', 'publish-settings')):
                    stack.enter_context(patch.object(module, attr, side_effect=lambda *a, n=name: record(n)))
                stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                if failed:
                    with self.assertRaises(SetupError):
                        module.run({}, state, state)
                    self.assertEqual(seen[-1], failed)
                    privileged.assert_not_called()
                else:
                    self.assertEqual(module.run({}, state, state), 0)
                    self.assertEqual(seen, ['bootstrap', 'rook-material', 'publish-settings', 'precheck', 'dry-run', 'all'])

    ##################################################################################################################################################
    # test_only_planned_controller_reboot_resumesメソッド
    # 明示した再起動要求がある場合だけ、再開用の再起動へ進むことを確かめる。
    ##################################################################################################################################################
    def test_only_planned_controller_reboot_resumes(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state = Path(temp)

            ##########################################################################################################################################
            # command 関数
            # 本構築の途中で再起動要求ファイルを書き、計画済みの中断を再現する。
            ##########################################################################################################################################
            def command(args, **kwargs):
                if args[2:4] == ['all', '--yes']:
                    (state / 'reboot-requested').write_text('required')
                    raise SetupError('planned')
            for attr in ('install_resume', 'deploy_key', 'rook_material', 'publish_generated'):
                stack.enter_context(patch.object(module, attr))
            stack.enter_context(patch.object(module, 'command', side_effect=command))
            privileged = stack.enter_context(patch.object(module, 'privileged'))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            self.assertEqual(module.run({}, state, state), 75)
            self.assertIn('systemd-run', privileged.call_args.args[1])
            (state / 'operations-ready').touch()
            remote = stack.enter_context(patch('core.operations_runtime.Remote')).return_value
            self.assertEqual(module.run({}, state, state), 75)
            options = state / 'resume-options.json'
            plan = json.loads(options.read_bytes())['watch']
            self.assertEqual(module.run({}, state, state), 75)
            self.assertEqual(plan, json.loads(options.read_bytes())['watch'])
            with patch.object(module, 'command'):
                self.assertEqual(module.run({}, state, state), 0)
            self.assertNotIn('watch', json.loads(options.read_bytes()))
            self.assertEqual({'ubuntu-201', 'ubuntu-301'}, {c.args[0] for c in remote.run.call_args_list})

    ##################################################################################################################################################
    # test_resume_service_is_controller_user_and_conditionalメソッド
    # 保存された再起動要求があるときだけ、実行ユーザーで再開するserviceを生成する。
    ##################################################################################################################################################
    def test_resume_service_is_controller_user_and_conditional(self):
        with patch.object(module, 'privileged') as elevated:
            module.install_resume({}, PurePosixPath('/home/fixture'), PurePosixPath('/home/fixture/.local/state/linux-setup'))
        unit = elevated.call_args_list[0].kwargs['data'].decode()
        self.assertIn('ConditionPathExists=/home/fixture/.local/state/linux-setup/reboot-requested', unit)
        self.assertIn('User=', unit)
        self.assertNotIn('Restart=always', unit)
        self.assertIn('all --yes', unit)

    ##################################################################################################################################################
    # test_deploy_key_reuses_matching_write_key_and_rejects_read_onlyメソッド
    # 既存の書込可能鍵を再利用し、読取専用鍵を拒否してSSHの鍵・host照合を固定する。
    ##################################################################################################################################################
    def test_deploy_key_reuses_matching_write_key_and_rejects_read_only(self):
        for readonly, override in itertools.product((False, True), repeat=2):
            with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
                folder = Path(temp)
                (folder / '.ssh').mkdir()
                stack.enter_context(patch('security.deploy_transport.location'))
                stack.enter_context(patch('security.deploy_transport.owned'))
                (folder / '.ssh/linux-deploy-ed25519').write_text('fixture-only')
                commands = stack.enter_context(patch.object(module, 'command', return_value=types.SimpleNamespace(stdout=b'ssh-ed25519 fixture\n')))
                calls = []

                ######################################################################################################################################
                # api 関数
                # GitHub host鍵とDeploy Keyの一覧を返し、使う認証と変更要求を記録する。
                ######################################################################################################################################
                def api(path, token='', **kwargs):
                    calls.append((path, kwargs))
                    if path.endswith('/actions/variables/LINUX_DEPLOY_RECEIPT'):
                        import urllib.error
                        self.assertEqual('fixture-default', token)
                        raise urllib.error.HTTPError(None, 404, '', None, None)
                    if path != '/meta': self.assertEqual('fixture-override' if override else 'fixture-default', token)
                    return {'ssh_keys': ['ssh-ed25519 aG9zdGZpeHR1cmU=']} if path == '/meta' else [{'key': 'ssh-ed25519 fixture comment', 'read_only': readonly}]
                stack.enter_context(patch.object(module, 'github_api', side_effect=api))
                protection = stack.enter_context(patch('security.github_rules.ensure'))
                settings = {'github': {'owner': 'fixture', 'repo': 'Linux', 'deploy_key_token': 'fixture-override' if override else '', 'token': 'fixture-default'}}
                if readonly:
                    with self.assertRaises(SetupError):
                        module.deploy_key(settings, folder)
                else:
                    module.deploy_key(settings, folder)
                    module.deploy_key(settings, folder)
                    self.assertEqual(2, protection.call_count)
                    protection.assert_called_with(settings, 'ssh-ed25519 fixture', module.github_api)
                    from security.deploy_transport import transport
                    self.assertFalse(any(call.args[0][:3] == ['git', 'config', 'core.sshCommand'] for call in commands.call_args_list))
                    ssh, url = transport(settings, folder, module.command)
                    self.assertEqual(url, 'git@github.com:fixture/Linux.git')
                    self.assertIn('IdentityAgent=none', ssh)
                    self.assertIn('IdentitiesOnly=yes', ssh)
                    self.assertIn('StrictHostKeyChecking=yes', ssh)
                    self.assertIn('linux-deploy-ed25519', ssh)
                self.assertFalse(any(kwargs.get('method') in ('POST', 'DELETE') for _, kwargs in calls))

    ##################################################################################################################################################
    # test_rook_fsid_change_is_rejected_before_overwriteメソッド
    # Ceph FSIDが変われば旧接続資材を保ち、host照合後に制限付き権限だけを生成する。
    ##################################################################################################################################################
    def test_rook_fsid_change_is_rejected_before_overwrite(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            root = Path(temp)
            (root / 'platforms/kubernetes/apps/rook-ceph').mkdir(parents=True)
            lock = {'version': '1.21.5', 'sha256': {'create-external-cluster-resources.py': 'digest', 'import-external-cluster.sh': 'digest'}}
            (root / 'platforms/kubernetes/apps/rook-ceph/rook-scripts.lock.json').write_text(json.dumps(lock))
            old = root / 'rook-ceph-env.sh'
            old.write_text(exports('previous'))
            stack.enter_context(patch.object(module, 'HERE', root))
            stack.enter_context(patch.object(module, 'ROOT', root))
            stack.enter_context(patch.object(module, 'verified_script', return_value=b'reviewed'))
            stack.enter_context(patch.object(module, 'load_hosts', return_value=[{'name': 'pve-01'}]))
            connection = stack.enter_context(patch.object(module, 'Connection'))
            connection.return_value.with_sudo.return_value = types.SimpleNamespace(returncode=0, stdout=exports('different'))
            settings = {'versions': {'rook_chart': '1.21.5'}, 'storage': {'cephfs_name': 'cephfs', 'rbd_pool': 'vm'}}
            with self.assertRaises(SetupError):
                module.rook_material(settings, root, root)
            self.assertEqual(module.parse_exports(old.read_text())['ROOK_EXTERNAL_FSID'], 'previous')
            script = connection.return_value.with_sudo.call_args.args[1]
            self.assertLess(script.index('hostname -s'), script.index('ceph status'))
            self.assertLess(script.index('ceph fsid'), script.index('rbd namespace create'))
            self.assertIn('--restricted-auth-permission true', script)
            self.assertIn('--rbd-data-pool-name vm', script)
            self.assertIn('--cephfs-filesystem-name cephfs', script)
            self.assertTrue(connection.call_args.kwargs['strict'])

    ##################################################################################################################################################
    # test_publish_refuses_unrelated_or_staged_changesメソッド
    # 生成対象外・既にindexにある変更・未知ファイルがあれば自動反映を拒否する。
    ##################################################################################################################################################
    def test_publish_refuses_unrelated_or_staged_changes(self):
        for status in (b' M README.md\0', b'M  platforms/kubernetes/fixture.yml\0', b'?? arbitrary\0'):
            with patch.object(module, 'command', return_value=types.SimpleNamespace(stdout=status)) as called:
                with self.assertRaises(SetupError):
                    module.publish_generated({}, Path('.'))
                self.assertEqual(called.call_count, 1)

    ##################################################################################################################################################
    # test_wrong_git_branch_or_remote_is_rejected_before_publicationメソッド
    # branch・upstream・remoteの不一致をpush前に拒否することを確かめる。
    ##################################################################################################################################################
    def test_wrong_git_branch_or_remote_is_rejected_before_publication(self):
        settings = {'versions': {'git_revision': 'main'}, 'github': {'owner': 'fixture'}}
        good = ['main', 'origin/main', 'https://github.com/fixture/Linux.git']
        for index in range(3):
            values = good[:]
            values[index] = 'different'
            with patch.object(module, 'command', side_effect=[types.SimpleNamespace(stdout=v.encode()) for v in values]) as calls:
                with self.assertRaises(SetupError):
                    module.check_publication_target(settings)
                self.assertFalse(any('push' in call.args[0] for call in calls.call_args_list))

    ##################################################################################################################################################
    # test_unchanged_publication_does_not_need_token_key_or_pushメソッド
    # 変更も未送信commitもなければDeploy Key準備やpushを行わないことを確かめる。
    ##################################################################################################################################################
    def test_unchanged_publication_does_not_need_token_key_or_push(self):
        ##############################################################################################################################################
        # command 関数
        # 作業差分なし・同一revisionのGit応答を返す。
        ##############################################################################################################################################
        def command(args, **kwargs):
            return types.SimpleNamespace(stdout=b'same' if 'rev-parse' in args else b'')
        with patch.object(module, 'command', side_effect=command) as commands, patch.object(module, 'deploy_key') as keys:
            module.publish_generated({'github': {}}, Path('.'))
        keys.assert_not_called()
        self.assertFalse(any('push' in call.args[0] for call in commands.call_args_list))

    ##################################################################################################################################################
    # test_pending_commit_retries_key_and_push_without_another_commitメソッド
    # 未送信commitは鍵準備とpushだけを再試行し、commitを重ねないことを確かめる。
    ##################################################################################################################################################
    def test_pending_commit_retries_key_and_push_without_another_commit(self):
        ##############################################################################################################################################
        # command 関数
        # 作業差分なし・送信前後のrevision不一致のGit応答を返す。
        ##############################################################################################################################################
        def command(args, **kwargs):
            if 'rev-parse' in args:
                return types.SimpleNamespace(stdout=(b'a' if args[-1] == 'HEAD' else b'b') * 40)
            return types.SimpleNamespace(stdout=b'')
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            commands = stack.enter_context(patch.object(module, 'command', side_effect=command))
            keys = stack.enter_context(patch.object(module, 'deploy_key'))
            stack.enter_context(patch('security.deploy_transport.destination'))
            stack.enter_context(patch('security.deploy_transport.transport', return_value=('ssh', 'fixture')))
            stack.enter_context(patch.object(module, 'generation_record', return_value=Path(temp) / 'generated.json'))
            with self.assertRaises(SetupError):
                module.publish_generated({'github': {'owner': 'fixture'}}, Path('.'))
            (Path(temp) / 'push-generated.json').write_text(json.dumps(dict(parent='b' * 40, files={'file': 'digest'})))
            with patch.object(module, 'verify_output') as verify, patch('security.review_queue.generated', return_value=True) as generated:
                module.publish_generated({'github': {'owner': 'fixture'}}, Path('.'))
                verify.assert_called_once()
                generated.assert_called_once()
        keys.assert_called_once()
        self.assertTrue(any('push' in call.args[0] for call in commands.call_args_list))
        self.assertFalse(any('commit' in call.args[0] for call in commands.call_args_list))

    ##################################################################################################################################################
    # test_no_publish_survives_controller_rebootメソッド
    # Release起動の有効・無効指定を再開serviceへ引き継ぐことを確かめる。
    ##################################################################################################################################################
    def test_no_publish_survives_controller_reboot(self):
        for option in ('--no-publish', '--publish'):
            with patch.object(module, 'privileged') as elevated:
                module.install_resume({}, PurePosixPath('/home/fixture'), PurePosixPath('/home/fixture/state'), option)
            unit = elevated.call_args_list[0].kwargs['data'].decode()
            self.assertIn('all --yes ' + option, unit)

    ##################################################################################################################################################
    # test_confirmation_is_required_unless_yes_was_givenメソッド
    # --yesなしの非対話実行と拒否回答を止め、明示指定時だけ質問を省く。
    ##################################################################################################################################################
    def test_confirmation_is_required_unless_yes_was_given(self):
        with patch.object(module.sys.stdin, 'isatty', return_value=False), self.assertRaises(SetupError):
            module.confirm_initial(False)
        with patch('builtins.input', return_value='no'), patch.object(module.sys.stdin, 'isatty', return_value=True), self.assertRaises(SetupError):
            module.confirm_initial(False)
        with patch('builtins.input') as prompt:
            module.confirm_initial(True)
            prompt.assert_not_called()


if __name__ == '__main__':
    unittest.main()
