######################################################################################################################################################
# ファイル   : test_private_output.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import base64
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core import automation_runtime as runtime
from core import private_output
from maintenance import sync_repository
from security.ssh_keys import SetupError


######################################################################################################################################################
# PrivateOutputTestsクラス
# 公開可能な値を限定し、秘密や失敗時の生出力を漏らさないことを確認する。
######################################################################################################################################################
class PrivateOutputTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_short_words_do_not_match_substrings_and_errors_name_fieldsメソッド
    # 短い値の誤検出を避けつつ、秘密検出時は値を出さず項目名を示す。
    ##################################################################################################################################################
    def test_short_words_do_not_match_substrings_and_errors_name_fields(self):
        settings = {'mode': 'auto', 'timezone': 'Asia/Tokyo', 'flag': 'true', 'driver': 'mysql', 'short': 'tok'}
        private_output.check_public_values(b'token: true\nmode: auto\nTZ: Asia/Tokyo\ndriver: mysql', settings)
        with self.assertRaises(SetupError) as error:
            private_output.check_public_values(b'code: tok', settings)
        self.assertIn('short', str(error.exception))
        self.assertNotIn('tok', str(error.exception))
        with self.assertRaises(SetupError):
            private_output.check_public_values(b'mode: auto', {'password': 'auto'})

    ##################################################################################################################################################
    # test_template_and_realistic_settings_allow_only_public_valuesメソッド
    # 雛形と試験設定の公開可能値は許し、追加された未知の認証値を拒否する。
    ##################################################################################################################################################
    def test_template_and_realistic_settings_allow_only_public_values(self):
        import yaml
        from validate.crosscutting.test_validate_settings import valid_settings
        template = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/settings/settings_secret_template.yml')).read_text(encoding='utf-8'))
        for settings in (template, valid_settings()):
            settings.update(mode='auto', timezone='Asia/Tokyo', flag='true')
            private_output.check_public_values(b'apiVersion: apps/v1\nkind: Deployment\nspec:\n  replicas: 1\n  mode: auto\n  flag: true\n', settings)
            settings['external_password'] = 'unique-synthetic-private-credential'
            with self.assertRaises(SetupError) as error:
                private_output.check_public_values(b'unique-synthetic-private-credential', settings)
            self.assertIn('external_password', str(error.exception))

    ##################################################################################################################################################
    # test_failure_record_redacts_values_and_retains_task_and_no_logメソッド
    # 失敗記録から秘密を除き、タスク名・終了状態・no_logの情報は残す。
    ##################################################################################################################################################
    def test_failure_record_redacts_values_and_retains_task_and_no_log(self):
        secret = 'synthetic-private-value'
        settings = {'password': secret}
        output = ('TASK [fixture deploy]\nfatal: ' + secret + '\n{"censored": "no_log enabled"}').encode()
        with tempfile.TemporaryDirectory() as temp, patch.object(runtime, '_diagnostics', None):
            runtime.configure_diagnostics(settings, Path(temp))
            with patch.object(runtime.subprocess, 'run', return_value=subprocess.CompletedProcess([], 2, output, b'')):
                with self.assertRaises(SetupError) as error:
                    runtime.command(['fixture'])
            self.assertIn('fixture deploy', str(error.exception))
            logs = list(Path(temp).glob('*.log'))
            self.assertEqual(1, len(logs))
            text = logs[0].read_text(encoding='utf-8')
            self.assertNotIn(secret, text + str(error.exception))
            self.assertIn('no_log enabled', text)
            self.assertIn('exit=2', text)

    ##################################################################################################################################################
    # test_public_fields_are_explicit_and_unknown_fields_fail_closedメソッド
    # 公開項目の明示一覧にない値と、そのbase64表現を公開不可にする。
    ##################################################################################################################################################
    def test_public_fields_are_explicit_and_unknown_fields_fail_closed(self):
        private = {'password': 'synthetic-password-unique', 'email': 'synthetic-contact-unique', 'unknown': 'synthetic-unknown-unique'}
        settings = dict(private, github={'owner': 'fixture-owner', 'repo': 'Linux'})
        settings['versions'] = {'unknown_token': 'synthetic-version-token'}
        private_output.check_public_values(b'fixture-owner/Linux', settings)
        with self.assertRaises(SetupError):
            private_output.check_public_values(b'synthetic-version-token', settings)
        for value in private.values():
            for content in (value.encode(), base64.b64encode(value.encode())):
                with self.subTest(value=value), self.assertRaises(SetupError):
                    private_output.check_public_values(content, settings)


######################################################################################################################################################
# sync_fixture 関数
# 移動の各試行を分離し、Windowsの一時的な共有違反だけ解消を待つ。
######################################################################################################################################################
@contextlib.contextmanager
def sync_fixture(prefix):
    directory = tempfile.TemporaryDirectory(prefix=prefix)
    try:
        yield directory.name
    finally:
        for attempt in range(6):
            try:
                directory.cleanup()
                break
            except PermissionError as error:
                if getattr(error, 'winerror', None) not in (5, 32) or attempt == 5:
                    raise
                print('sync fixture cleanup: Windows sharing violation, retry', attempt + 1, file=sys.stderr)
                time.sleep(0.05 * 2**attempt)


######################################################################################################################################################
# RepositorySyncTestsクラス
# 資材同期の中断復帰、秘密ファイルの移動、対象hostの限定を確認する。
######################################################################################################################################################
class RepositorySyncTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_fixture_replacement_is_boundedメソッド
    # 対象外の拒否と長引く拒否は失敗させ、再試行でも同じ保存処理へ渡す。
    ##################################################################################################################################################
    def test_fixture_replacement_is_bounded(self):
        from validate.core import fixture_io
        for target, persistent, calls in [('record', False, 2), ('record', True, 6), ('other', True, 1)]:
            error = PermissionError()
            error.winerror = 5
            error.filename2 = target
            with patch.object(fixture_io, 'private_write', side_effect=error if persistent else [error, None]) as write, patch.object(time, 'sleep'), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(PermissionError) if persistent else contextlib.nullcontext():
                    fixture_io.fixture_write(Path('record'), 'value')
                self.assertEqual(calls, write.call_count)
                self.assertTrue(all(call.args == (Path('record'), 'value') for call in write.call_args_list))

    ##################################################################################################################################################
    # test_only_transient_sharing_violation_is_retriedメソッド
    # 一時的な共有違反だけを再試行し、永続障害や別の拒否は呼出元に返す。
    ##################################################################################################################################################
    def test_only_transient_sharing_violation_is_retried(self):
        for code, repeat, count in [(32, False, 2), (5, True, 6), (13, True, 1)]:
            error = PermissionError()
            error.winerror = code
            with patch.object(tempfile, 'TemporaryDirectory') as make, patch.object(time, 'sleep'), contextlib.redirect_stderr(io.StringIO()):
                cleanup = make.return_value.cleanup
                cleanup.side_effect = error if repeat else [error, None]
                with self.assertRaises(PermissionError) if repeat else contextlib.nullcontext():
                    with sync_fixture('isolated-'):
                        pass
                self.assertEqual(count, cleanup.call_count)

    ##################################################################################################################################################
    # test_private_move_refuses_mismatch_and_escaping_journalメソッド
    # 新旧の秘密ファイルが違う場合と領域外を指す移動記録を、元の内容を保って拒否する。
    ##################################################################################################################################################
    def test_private_move_refuses_mismatch_and_escaping_journal(self):
        bash = r'C:\Program Files\Git\bin\bash.exe' if os.name == 'nt' else '/bin/bash'
        for failure in ('mismatch', 'escape'):
            with self.subTest(failure=failure), sync_fixture('sync-guard-') as temp:
                home = Path(temp)
                tree, backup, candidate = home / 'Linux', home / 'Linux-before-sync-aaaaaaaa', home / 'Linux-new-bbbbbbbb'
                for folder in (tree, backup / 'Linux'):
                    (folder / '.git').mkdir(parents=True)
                    (folder / 'platforms/settings').mkdir(parents=True)
                (tree / '.git/head').write_text('a'*40)
                old = backup / 'Linux/platforms/settings/settings_secret.yml'
                new = tree / 'platforms/settings/settings_secret.yml'
                old.write_text('synthetic-before')
                new.write_text('synthetic-different')

                ######################################################################################################################################
                # unix 関数
                # 一時パスを実行するBashに合わせてPOSIX形式へ変換する。
                ######################################################################################################################################
                def unix(path):
                    value = path.as_posix()
                    return '/' + value[0].lower() + value[2:] if os.name == 'nt' else value
                journal = home / '.local/state/linux-setup/repository-sync-private'
                journal.parent.mkdir(parents=True)
                first = unix(backup) if failure == 'mismatch' else unix(home / '../Linux-before-sync-aaaaaaaa')
                journal.write_text(first + '\n' + unix(candidate) + '\n' + 'a'*40 + '\n')
                fake = 'hostname() { echo pve-01; }\ngit() { cat "$2/.git/head"; }\n'
                result = subprocess.run(
                    [bash, '-s'], input=(fake + sync_repository.SYNC).encode(), capture_output=True,
                    env=dict(os.environ, HOME=unix(home), NODE='pve-01')
                )
                self.assertNotEqual(0, result.returncode)
                self.assertEqual('synthetic-before', old.read_text())
                self.assertEqual('synthetic-different', new.read_text())
                self.assertTrue(journal.read_text())

    ##################################################################################################################################################
    # test_private_move_recovers_interrupted_renames_without_old_copiesメソッド
    # 各rename直後の中断から復帰し、旧資材側に秘密の写しを残さない。
    ##################################################################################################################################################
    def test_private_move_recovers_interrupted_renames_without_old_copies(self):
        bash = r'C:\Program Files\Git\bin\bash.exe' if os.name == 'nt' else '/bin/bash'
        # 記録、旧・新フォルダ、専用ファイル3件の各移動直後を試す。
        for interrupted in (0, 1, 2, 3, 4, 5, 6):
            with self.subTest(interrupted=interrupted), sync_fixture('sync-rename-') as temp:
                home = Path(temp)
                tree = home / 'Linux'
                (tree / '.git').mkdir(parents=True)
                (tree / '.git/head').write_text('b'*40)
                relative = ['platforms/settings/settings_secret.yml', 'platforms/setup/rook-ceph-env.sh', 'platforms/settings/update-runtime.secret']
                for name in relative:
                    path = tree / name
                    path.parent.mkdir(exist_ok=True, parents=True)
                    path.write_text('synthetic-private-fixture')
                fake = r'''
hostname() { printf '%s\n' pve-01; }
git() {
    if [ "$1" = -C ]; then
        local folder="$2" action="$3"
        case "$action" in
            status) return 0;;
            remote) printf '%s\n' "$URL";;
            rev-parse) cat "$folder/.git/head";;
            for-each-ref)
                printf 'refs/heads/main %s\n' "$COMMIT"
                case "$HISTORY" in
                    stash) printf 'refs/stash %s\n' "$COMMIT";;
                    local) printf 'refs/heads/local %040d\n' 1;;
                    unknown) return 1;;
                esac;;
            merge-base)
                [ "$folder" = "$HOME/Linux" ] && [ "$4" = --is-ancestor ] && [ "$6" = "$COMMIT" ] || return 89
                [ "$5" = "$COMMIT" ] || { [ "$HISTORY" != detached ] && [ "$5" = "$(printf 'b%.0s' {1..40})" ]; };;
            *) return 88;;
        esac
    elif [ "$1" = -c ]; then
        local target="${!#}"
        mkdir -p "$target/.git" "$target/platforms/settings" "$target/platforms/setup"
        printf '%s' "$COMMIT" > "$target/.git/head"
    else return 89; fi
}
mv() {
    if [ "$WAIT_FOR_RELEASE" = 1 ]; then
        local attempt=0 message
        until message=$(LC_ALL=C command mv "$@" 2>&1); do
            [[ "$message" == *"Permission denied"* && -e "$2" && $attempt -lt 5 ]] || { echo "$message" >&2; return 1; }
            attempt=$((attempt + 1))
            echo "sync fixture mv: Windows sharing violation, retry $attempt" >&2
            sleep 0.2
        done
    else
        command mv "$@"
    fi
    count=$((count + 1))
    if [ "$count" = "$INTERRUPTED" ]; then exit 97; fi
}
count=0
'''
                path = home.as_posix()
                if os.name == 'nt':
                    path = '/' + path[0].lower() + path[2:]
                history = ('clean', 'stash', 'local', 'unknown', 'detached', 'clean', 'clean')[interrupted]
                env = dict(os.environ, HISTORY=history, HOME=path, WAIT_FOR_RELEASE='1' if os.name == 'nt' else '0', NODE='pve-01', COMMIT='a'*40, URL='https://example.invalid/Linux.git', INTERRUPTED=str(interrupted))
                result = subprocess.run([bash, '-s'], input=(fake + sync_repository.SYNC).encode(), capture_output=True, env=env)
                if result.stderr:
                    print(result.stderr.decode(errors='replace'), file=sys.stderr)
                self.assertEqual(97 if interrupted else 0, result.returncode, result.stderr.decode(errors='replace'))
                if interrupted:
                    env['INTERRUPTED'] = '0'
                    result = subprocess.run([bash, '-s'], input=(fake + sync_repository.SYNC).encode(), capture_output=True, env=env)
                    if result.stderr:
                        print(result.stderr.decode(errors='replace'), file=sys.stderr)
                    self.assertEqual(0, result.returncode, result.stderr.decode(errors='replace'))
                self.assertEqual(b'linux-sync ' in result.stdout, history == 'clean')
                self.assertEqual('a'*40, (tree / '.git/head').read_text())
                backups = list(home.glob('Linux-before-sync-*'))
                self.assertEqual(1, len(backups))
                for name in relative:
                    self.assertEqual('synthetic-private-fixture', (tree / name).read_text())
                    self.assertFalse((backups[0] / 'Linux' / name).exists())
                result = subprocess.run([bash, '-s'], input=(fake + sync_repository.SYNC).encode(), capture_output=True, env=env)
                self.assertEqual(0, result.returncode, result.stderr.decode(errors='replace'))
                self.assertEqual(1, len(list(home.glob('Linux-before-sync-*'))))

    ##################################################################################################################################################
    # hostsメソッド
    # 同期を許可した物理サーバーとKubernetes VMの一覧を作る。
    ##################################################################################################################################################
    def hosts(self):
        return [{'name': f'pve-0{i}', 'user': f'pve-0{i}'} for i in range(1, 7)] + [{'name': name} for name in ('ubuntu-101', 'ubuntu-201', 'ubuntu-301')]

    ##################################################################################################################################################
    # test_only_nine_targets_controller_last_and_stop_on_failureメソッド
    # 許可hostだけを同期し、controllerを最後にして、途中失敗時は次へ進まない。
    ##################################################################################################################################################
    def test_only_nine_targets_controller_last_and_stop_on_failure(self):
        for fail in (None, 'pve-03'):
            seen = []

            ##########################################################################################################################################
            # run 関数
            # 対象hostと同期scriptの保護条件を記録し、指定hostでだけ失敗を返す。
            ##########################################################################################################################################
            def run(host, script):
                if 'runtime.new' in script:
                    self.assertIn('install -m 600', script)
                    self.assertIn('mv ', script)
                    self.assertNotIn('before.json', script)
                    return types.SimpleNamespace(returncode=0, stdout='', stderr='')
                seen.append(host['name'])
                self.assertLess(script.index('hostname -s'), script.index('  finish_private_move\n'))
                self.assertIn('Linux-before-sync-', script)
                self.assertNotIn('rm -', script)
                if host['name'].startswith('pve-'):
                    self.assertIn('/runtime.py track', script)
                    self.assertIn('runuser -u ' + host['user'], script)
                return types.SimpleNamespace(returncode=int(host['name'] == fail), stdout='', stderr='')
            with contextlib.ExitStack() as stack:
                stack.enter_context(patch.object(sync_repository, 'load_hosts', return_value=self.hosts()))
                stack.enter_context(patch.object(sync_repository, 'command', return_value=types.SimpleNamespace(stdout=('a'*40 + '\trefs/heads/main').encode())))
                connection = stack.enter_context(patch.object(sync_repository, 'Connection'))
                connection.return_value.with_key.side_effect = run
                connection.return_value.with_sudo.side_effect = run
                output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                if fail:
                    with self.assertRaises(SetupError):
                        sync_repository.synchronize({'github': {'owner': 'fixture', 'repo': 'Linux'}}, Path('.'), Path('.'))
                    self.assertEqual(seen, ['pve-01', 'pve-02', 'pve-03'])
                    self.assertNotIn('setup.sh', output.getvalue())
                else:
                    home = Path.cwd() / 'fixture'
                    context = {}
                    sync_repository.synchronize({'github': {'owner': 'fixture', 'repo': 'Linux'}}, home, Path('.'), context)
                    self.assertEqual(context['announced'], 'a' * 40)
                    self.assertEqual(context['destination'], str(home / 'Linux/platforms/setup/setup.sh'))
                    self.assertIn(str(home / 'Linux/platforms/setup/setup.sh'), output.getvalue())
                    self.assertIn('a' * 40, output.getvalue())
                    self.assertEqual(len(seen), 9)
                    self.assertEqual(seen[-1], 'ubuntu-101')
                self.assertTrue(connection.call_args.kwargs['strict'])
        with patch.object(sync_repository, 'command', return_value=types.SimpleNamespace(stdout=('b'*40 + '\trefs/heads/main').encode())), contextlib.redirect_stdout(io.StringIO()) as output:
            sync_repository.synchronize_bootstrap(dict(github=dict(owner='fixture', repo='Linux')))
            self.assertIn('b'*40, output.getvalue())
            self.assertIn('bash /root/Linux/platforms/setup/setup.sh proxmox', output.getvalue())

    ##################################################################################################################################################
    # test_unknown_host_is_refused_before_any_sshメソッド
    # 未知hostが含まれる設定ではSSH接続を作る前に拒否する。
    ##################################################################################################################################################
    def test_unknown_host_is_refused_before_any_ssh(self):
        with patch.object(sync_repository, 'load_hosts', return_value=self.hosts() + [{'name': 'keep-501'}]), patch.object(sync_repository, 'command', return_value=types.SimpleNamespace(stdout=('a'*40 + '\trefs/heads/main').encode())), patch.object(sync_repository, 'Connection') as connection:
            with self.assertRaises(SetupError):
                sync_repository.synchronize({'github': {'owner': 'fixture', 'repo': 'Linux'}}, Path('.'), Path('.'))
            connection.assert_not_called()


if __name__ == '__main__':
    unittest.main()
