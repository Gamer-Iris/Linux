######################################################################################################################################################
# ファイル   : test_restored_operations.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""復元した定期処理とproduction制限を、実機へ接続せず確認する。"""
import datetime
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from bootstrap import github_environment as environment
from game.minecraft import minecraft_backup as backup
from game.minecraft import minecraft_configuration as configuration
from maintenance import periodic_maintenance as periodic
from security.ssh_keys import SetupError


######################################################################################################################################################
# RestoredOperationsTestsクラス
# 成功時の設定と、失敗時に維持すべき制限・保存再開を確かめる。
######################################################################################################################################################
class RestoredOperationsTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_environment_creation_and_idempotencyメソッド
    # 新規・不正な既存・正しい既存の3通りを同じmain限定へそろえる。
    ##################################################################################################################################################
    def test_environment_creation_and_idempotency(self):
        for existing in (None, [], [{'id': 1, 'name': '*', 'type': 'branch'}, {'id': 2, 'name': 'main', 'type': 'tag'}], [{'id': 1, 'name': 'main', 'type': 'branch'}]):
            current = {} if existing is None else {'name': 'production', 'deployment_branch_policy': environment.POLICY}
            policies = list(existing or [])
            mutations = []

            ##########################################################################################################################################
            # api 関数
            # 環境とbranch制限だけを保持する、秘密を出さない模擬API。
            ##########################################################################################################################################
            def api(path, token, method='GET', data=None):
                if method != 'GET':
                    mutations.append((method, path))
                if method == 'PUT':
                    current.update(name='production', **data)
                elif method == 'POST':
                    policies.append(dict(data, id=99))
                elif method == 'DELETE':
                    policies[:] = [p for p in policies if str(p['id']) != path.rsplit('/', 1)[1]]
                elif 'deployment-branch-policies' in path:
                    return {'total_count': len(policies), 'branch_policies': list(policies)}
                elif not current:
                    raise urllib.error.HTTPError('https://example.invalid', 404, '', {}, None)
                return dict(current)
            settings = {'github': {'owner': 'fixture', 'repo': 'Linux', 'token': 'synthetic'}}
            environment.ensure(settings, api)
            environment.validate(current, {'total_count': len(policies), 'branch_policies': policies})
            mutations.clear()
            environment.ensure(settings, api)
            self.assertEqual([], mutations)

    ##################################################################################################################################################
    # test_environment_rejects_weakened_rulesメソッド
    # 制限なし、全branch、同名tag、人の承認待ちを拒否する。
    ##################################################################################################################################################
    def test_environment_rejects_weakened_rules(self):
        valid = {'name': 'production', 'deployment_branch_policy': environment.POLICY}
        main = {'total_count': 1, 'branch_policies': [{'name': 'main', 'type': 'branch'}]}
        environment.validate(valid, main)
        for env, rules in (
            ({'name': 'production'}, main),
            (valid, {'total_count': 1, 'branch_policies': [{'name': '*', 'type': 'branch'}]}),
            (valid, {'total_count': 1, 'branch_policies': [{'name': 'main', 'type': 'tag'}]}),
            (dict(valid, protection_rules=[{'type': 'required_reviewers', 'reviewers': [1]}]), main),
        ):
            with self.assertRaises(ValueError):
                environment.validate(env, rules)

    ##################################################################################################################################################
    # test_auth_and_cleanupメソッド
    # 認証に成功したときだけログを整理する。
    ##################################################################################################################################################
    def test_auth_and_cleanup(self):
        with patch.object(periodic, 'check_argocd') as auth, patch.object(periodic, 'clean_logs') as clean:
            periodic.run({})
            clean.assert_called_once()
            auth.side_effect = SetupError('fixture')
            with self.assertRaises(SetupError):
                periodic.run({})
            clean.assert_called_once()

    ##################################################################################################################################################
    # test_only_dated_old_compressed_logs_are_selectedメソッド
    # 日付違い、通常ログ、子フォルダ、14日以内を残す。
    ##################################################################################################################################################
    def test_only_dated_old_compressed_logs_are_selected(self):
        rows = ['2026-12-01-1.log.gz', '2026-12-13.log.gz', '2026-12-14.log.gz', '2026-99-01.log.gz', 'latest.log.gz', '../2026-12-01.log.gz', '2026-12-01.log', '2026-12-01.tar.gz']
        self.assertEqual(rows[:2], periodic.expired_logs(rows, datetime.date(2026, 12, 28)))

    ##################################################################################################################################################
    # test_spawn_is_skipped_until_createdメソッド
    # spawnがない初回は地図を作らず、存在する場合だけ複製する。
    ##################################################################################################################################################
    def test_spawn_is_skipped_until_created(self):
        for exists in (False, True):
            with patch.object(configuration.mc, 'kubectl', return_value=types.SimpleNamespace(returncode=0 if exists else 1)), patch.object(configuration.mc, 'generated_maps', return_value=['overworld.conf']), patch.object(configuration.mc, 'read_file', side_effect=[b'world: "world"\ndimension: "minecraft:overworld"\nname: "world (overworld)"\n', None]), patch.object(configuration.mc, 'write_file') as write:
                configuration.spawn_map('minecraft-server1')
            self.assertEqual(write.call_count, int(exists))
            if exists:
                self.assertIn(b'dimension: "minecraft:spawn"', write.call_args.args[1])
                self.assertIn(b'world: "world"', write.call_args.args[1])

    ##################################################################################################################################################
    # test_configuration_targets_are_distinctメソッド
    # ChunkyとLunaChatの入口が互いの設定を書き換えない。
    ##################################################################################################################################################
    def test_configuration_targets_are_distinct(self):
        for component, plugin, expected in (
            ('chunky', 'Chunky', {'continue-on-restart': True, 'force-load-existing-chunks': True}),
            ('lunachat', 'LunaChat', {'japanizeType': 'GoogleIME'}),
        ):
            calls = []

            ##########################################################################################################################################
            # update 関数
            # 対象パスと、実際に変更したYAML値を記録する。
            ##########################################################################################################################################
            def update(path, change):
                value = {}
                change(value)
                calls.append((path, value))
            with patch.object(configuration.mc, 'update_yaml', side_effect=update):
                configuration.extra_plugins(component)
            self.assertEqual(2, len(calls))
            self.assertTrue(all('/' + plugin + '/' in path and value == expected for path, value in calls))

    ##################################################################################################################################################
    # test_interrupted_backup_resumes_both_serversメソッド
    # 1台の保存再開が失敗しても、もう1台を試して中断記録を残す。
    ##################################################################################################################################################
    def test_interrupted_backup_resumes_both_servers(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            pending = state / 'minecraft-backup-pending.json'
            pending.write_text(json.dumps({'cluster_uid': 'fixture', 'servers': list(backup.SERVER_NAMES)}))
            with patch.object(backup, 'resource', return_value={'metadata': {'uid': 'fixture'}}), patch.object(backup, 'kubectl', side_effect=[SetupError('fixture'), None]) as command:
                with self.assertRaises(SetupError):
                    backup.recover(state)
                self.assertEqual(2, command.call_count)
                self.assertTrue(all(call.args[-1] == 'save-on' for call in command.call_args_list))
            self.assertTrue(pending.exists())
            with patch.object(backup, 'resource', return_value={'metadata': {'uid': 'fixture'}}), patch.object(backup, 'kubectl'):
                backup.recover(state)
            self.assertFalse(pending.exists())

    ##################################################################################################################################################
    # test_retention_never_deletes_foreign_or_changed_filesメソッド
    # 専用の7日超の世代だけを消し、不明なファイルと改変を拒否する。
    ##################################################################################################################################################
    def test_retention_never_deletes_foreign_or_changed_files(self):
        for foreign, modified in ((False, False), (True, False), (False, True)):
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary) / 'fixture'
                folder = root / 'minecraft-six-hour/20260101T000000Z-12345678'
                folder.mkdir(parents=True)
                data = folder / 'minecraft-server1.gpg'
                data.write_bytes(b'encrypted-fixture')
                record = {'purpose': 'minecraft-six-hour', 'cluster_uid': 'fixture', 'run': folder.name, 'completed_at': 0, 'files': {data.name: backup.checksum(data)}}
                (folder / 'complete.json').write_text(json.dumps(record))
                daily = root / 'daily'; daily.write_bytes(b'keep')
                if foreign:
                    (folder / 'foreign').write_bytes(b'keep')
                if modified:
                    data.write_bytes(b'changed')
                if foreign or modified:
                    with self.assertRaises(SetupError):
                        backup.prune(types.SimpleNamespace(folder=root), 8 * 86400)
                    self.assertTrue(data.exists())
                else:
                    backup.prune(types.SimpleNamespace(folder=root), 8 * 86400)
                    self.assertFalse(folder.exists())
                self.assertTrue(daily.exists())

    ##################################################################################################################################################
    # test_legacy_arguments_are_not_ignoredメソッド
    # STEP指定を入口で拒否し、再開方法を示す。
    ##################################################################################################################################################
    def test_legacy_arguments_are_not_ignored(self):
        from validate.crosscutting.test_shell_behavior import run
        for text in ('RSTEP=STEP010 bash platforms/setup/setup.sh health', 'bash platforms/setup/setup.sh apps STEP010', 'bash platforms/setup/setup.sh restore-apps --skip-snapshot'):
            result = run(text)
            self.assertEqual(2, result.returncode, result.stderr)
            self.assertIn('--resume', result.stderr)

    ##################################################################################################################################################
    # test_runtime_and_precheck_keep_release_boundariesメソッド
    # API入力、CLI非依存、precheckの抑止条件を維持する。
    ##################################################################################################################################################
    def test_runtime_and_precheck_keep_release_boundaries(self):
        root = Path(__file__).resolve().parents[4]
        setup = ((Path(__file__).resolve().parents[4] / 'platforms/setup/setup.sh')).read_text(encoding='utf-8')
        validation = ((Path(__file__).resolve().parents[4] / 'platforms/setup/lib/validation.sh')).read_text(encoding='utf-8')
        for required in ('PUBLISH_RELEASE=auto', '--publish|--release', '--no-publish', '.github.owner', '.github.repo', '.github.token', '.github.dispatch_build_release', '/actions/workflows/', '/dispatches', 'output = /dev/null'):
            self.assertIn(required, setup)
        for forbidden in ('command -v gh', 'gh auth', 'gh workflow', 'gh run'):
            self.assertNotIn(forbidden, setup)
        for required in ('publish_release="${PUBLISH_RELEASE:-auto}"', '${publish_release}" != "0"', '${publish_release}" == "1"'):
            self.assertIn(required, validation)
        integration = ((Path(__file__).resolve().parents[4] / 'platforms/setup/roles/control_plane/tasks/github_integration.yml')).read_text(encoding='utf-8')
        self.assertNotIn('/dispatches', integration)

    ##################################################################################################################################################
    # test_production_guard_and_maintenance_image_are_fixedメソッド
    # 本番jobの前段と環境名、保守Podの固定imageを照合する。
    ##################################################################################################################################################
    def test_production_guard_and_maintenance_image_are_fixed(self):
        import re
        import yaml
        root = Path(__file__).resolve().parents[4]
        self.assertFalse((root / '.github/workflows/minecraft-maintenance.yml').exists())
        self.assertIn('minecraft-maintenance.sh', (root / 'platforms/setup/setup.sh').read_text(encoding='utf-8'))
        release = yaml.safe_load(((Path(__file__).resolve().parents[4] / '.github/workflows/build-release.yml')).read_text(encoding='utf-8'))
        self.assertNotIn('deploy-jar', release['jobs'])
        self.assertTrue(all('self-hosted' not in job.get('runs-on', []) for job in release['jobs'].values()))
        source = ((Path(__file__).resolve().parents[4] / 'platforms/setup/tools/minecraft-maintenance.sh')).read_text(encoding='utf-8')
        image = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/setup/tools/minecraft-maintenance-pod.yml')).read_text(encoding='utf-8'))['spec']['containers'][0]['image']
        self.assertRegex(image, r'^ubuntu@sha256:[a-f0-9]{64}$')
        self.assertNotIn('ubuntu:rolling', source)
        self.assertIn('image: ' + image, source)
        self.assertRegex(source, r'(?s)create_pvc_maintenance_pod\(\).*?imagePullPolicy: Always')

    ##################################################################################################################################################
    # test_save_on_runs_after_archive_failureメソッド
    # 退避を意図的に失敗させても、save-onと元の終了コードを残す。
    ##################################################################################################################################################
    def test_save_on_runs_after_archive_failure(self):
        import os
        import shlex
        import subprocess
        from validate.crosscutting.test_shell_behavior import BASH
        for failure in (0, 9):
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / 'world').mkdir()
                output = root / 'calls'
                prefix = 'TEST_ROOT=' + shlex.quote(root.as_posix()) + '\nCALLS=' + shlex.quote(output.as_posix()) + '\n'
                prefix += 'rcon-cli() { printf "%s\\n" "$*" >> "$CALLS"; }; sleep() { cd /; command sleep 0.1; };\n'
                prefix += 'timeout() { shift 3; "$@"; };\n'
                prefix += 'tar() { printf archive; return ' + str(failure) + '; };\n'
                result = subprocess.run([BASH, '-s'], input=(prefix + backup.ARCHIVE.replace('cd /data', 'cd "$TEST_ROOT"')).encode(), capture_output=True, timeout=10)
                self.assertEqual(failure, result.returncode, result.stderr)
                calls = output.read_text().splitlines()
                self.assertIn('save-off', calls)
                self.assertIn('save-all flush', calls)
                self.assertEqual('save-on', calls[-1])


if __name__ == '__main__':
    unittest.main()
