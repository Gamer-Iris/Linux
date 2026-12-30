######################################################################################################################################################
# ファイル   : test_apps.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import apps
from game.minecraft import minecraft_initial as minecraft
from game.minecraft import minecraft_artifacts as artifacts
from security.ssh_keys import SetupError
from validate.crosscutting.test_validate_settings import valid_settings


######################################################################################################################################################
# ApplicationTestsクラス
# 初期設定の入力検査と、既存管理者・クラスタ・DBの保護を確認する。
######################################################################################################################################################
class ApplicationTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_password_and_operator_validation_precedes_any_workメソッド
    # 空・弱い・改行入りのパスワードと不正な管理者設定を実処理より先に拒否する。
    ##################################################################################################################################################
    def test_password_and_operator_validation_precedes_any_work(self):
        settings = valid_settings()
        self.assertEqual([], apps.validate_app_settings(settings))
        for password in ('', None, 'short', 'a'*16 + '\n'):
            settings['app_secrets']['monitoring']['grafana_admin_password'] = password
            self.assertIn('app_secrets.monitoring.grafana_admin_password', apps.validate_app_settings(settings))
        settings['applications']['minecraft']['operators'] = [{}]
        with patch.object(apps, 'verify_cluster') as cluster, self.assertRaises(SetupError):
            apps.run(settings, Path('.'))
        cluster.assert_not_called()

    ##################################################################################################################################################
    # test_music_disabledメソッド
    # 音楽を使わないときだけ管理者設定と起動確認を省くことを確かめる。
    ##################################################################################################################################################
    def test_music_disabled(self):
        from confirmation.external import confirmation_screen
        from security.password_policy import policy_errors
        settings = valid_settings()
        settings['network']['service_ips'].update(grafana='192.0.2.1', phpmyadmin='192.0.2.2')
        del settings['applications']['navidrome']
        settings['features'] = {'smb': False}
        self.assertEqual([], apps.validate_app_settings(settings))
        self.assertFalse(any('navidrome' in e for e in policy_errors(settings)))
        with patch.object(confirmation_screen, 'kubectl') as dashboards:
            dashboards.return_value.stdout = b'{"items":[]}'
            targets = confirmation_screen.configuration(settings, '画面とゲーム', authentication=True)['targets']
        self.assertNotIn('navidrome', targets)
        self.assertEqual({'homepage', 'grafana', 'phpmyadmin', 'argocd'}, set(targets))
        with patch.object(apps, 'kubectl') as call:
            apps.navidrome(settings)
            apps.navidrome(settings, verify_only=True)
            call.assert_not_called()
        settings['features']['smb'] = True
        self.assertIn('applications.navidrome.admin_password', apps.validate_app_settings(settings))
        self.assertTrue(any('navidrome' in e for e in policy_errors(settings)))

    ##################################################################################################################################################
    # test_navidrome_creates_only_first_admin_and_never_resets_existingメソッド
    # 初回管理者だけを作成し、既存認証の失敗や管理者権限不足を上書きで隠さない。
    ##################################################################################################################################################
    def test_navidrome_creates_only_first_admin_and_never_resets_existing(self):
        settings = valid_settings()
        good = {'username': 'fixture', 'isAdmin': True}
        for responses, ok, expected in (
            ([(200, good)], True, 1), ([(401, {}), (200, good)], True, 2),
            ([(401, {}), (403, {})], False, 2), ([(200, dict(good, isAdmin=False))], False, 1)
        ):
            with contextlib.ExitStack() as stack:
                stack.enter_context(patch.object(apps, 'kubectl'))
                stack.enter_context(patch.object(apps, 'forward', return_value=contextlib.nullcontext('http://127.0.0.1:1234')))
                api = stack.enter_context(patch.object(apps, 'request_json', side_effect=responses))
                if ok:
                    apps.navidrome(settings)
                else:
                    with self.assertRaises(SetupError):
                        apps.navidrome(settings)
                self.assertEqual(expected, api.call_count)
                self.assertTrue(all(call.args[1] in ('/auth/login', '/auth/createAdmin') for call in api.call_args_list))

    ##################################################################################################################################################
    # test_grafana_existing_password_mismatch_fails_without_resetメソッド
    # Grafanaへのログイン失敗をパスワードの強制変更で回避しないことを確かめる。
    ##################################################################################################################################################
    def test_grafana_existing_password_mismatch_fails_without_reset(self):
        with patch.object(apps, 'forward', return_value=contextlib.nullcontext('http://127.0.0.1:1234')), patch.object(apps, 'request_json', return_value=(401, {})) as api, self.assertRaises(SetupError):
            apps.grafana(valid_settings())
        self.assertEqual(1, api.call_count)
        self.assertEqual('/login', api.call_args.args[1])

    ##################################################################################################################################################
    # test_publication_verification_never_creates_missing_adminメソッド
    # 公開時の確認は管理者を新規作成せず、Homepageも読取りだけで確認する。
    ##################################################################################################################################################
    def test_publication_verification_never_creates_missing_admin(self):
        with patch.object(apps, 'kubectl'), patch.object(apps, 'forward', return_value=contextlib.nullcontext('http://127.0.0.1:1234')), patch.object(apps, 'request_json', return_value=(401, {})) as api, self.assertRaises(SetupError):
            apps.navidrome(valid_settings(), verify_only=True)
        self.assertEqual(1, api.call_count)
        with patch.object(apps, 'kubectl') as commands, patch.object(apps, 'forward', return_value=contextlib.nullcontext('http://127.0.0.1:1234')), patch('network.publication.http_status', return_value=200), patch('maintenance.homepage_settings.verify'):
            apps.homepage(valid_settings(), verify_only=True)
        self.assertTrue(all('apply' not in call.args and 'patch' not in call.args for call in commands.call_args_list))

    ##################################################################################################################################################
    # test_public_connector_must_be_fully_stoppedメソッド
    # Cloudflareの希望replicasと実replicasの両方が停止していることを要求する。
    ##################################################################################################################################################
    def test_public_connector_must_be_fully_stopped(self):
        for desired, actual in ((1, 0), (0, 1), (0, 0)):
            with patch.object(apps, 'resource', return_value={'spec': {'replicas': desired}, 'status': {'replicas': actual}}):
                if desired or actual:
                    with self.assertRaises(SetupError):
                        apps.publication_closed({})
                else:
                    apps.publication_closed({})

    ##################################################################################################################################################
    # test_worker_guard_before_startメソッド
    # taintが失われた場合は配備を止め、同じクラスタの停止は許可する。
    ##################################################################################################################################################
    def test_worker_guard_before_start(self):
        names = ('ubuntu-101', 'ubuntu-201', 'ubuntu-301')
        hosts = [{'ip': '192.0.2.' + str(i)} for i in (1, 2, 3)]
        settings = {'nodes': {'control_plane': hosts[:1], 'workers': hosts[1:]}}
        nodes = []
        for name, host in zip(names, hosts):
            status = {
                'addresses': [{'type': 'InternalIP', 'address': host['ip']}],
                'conditions': [{'type': 'Ready', 'status': 'True'}],
            }
            nodes.append({'metadata': {'name': name, 'labels': {'kubernetes.io/hostname': name}}, 'status': status})
        nodes[0]['metadata']['labels']['node-role.kubernetes.io/control-plane'] = ''
        replies = [{'items': nodes}, {'metadata': {'uid': 'same'}}]
        with tempfile.TemporaryDirectory() as tmp, patch.object(apps, 'resource', side_effect=replies * 2), patch.object(apps, 'private_write') as write:
            with self.assertRaises(SetupError):
                apps.verify_cluster(settings, Path(tmp))
            write.assert_not_called()
            apps.verify_cluster(settings, Path(tmp), require_workers=False)
            write.assert_called_once()

    ##################################################################################################################################################
    # test_wrong_cluster_uid_is_rejected_before_replacing_recordメソッド
    # クラスタUIDが違う場合、保存済みの識別記録を書き換えず拒否することを確かめる。
    ##################################################################################################################################################
    def test_wrong_cluster_uid_is_rejected_before_replacing_record(self):
        settings = {'nodes': {'control_plane': [{'ip': '192.0.2.1'}], 'workers': [{'ip': '192.0.2.2'}, {'ip': '192.0.2.3'}]}}
        nodes = {'items': [{'status': {'addresses': [{'type': 'InternalIP', 'address': f'192.0.2.{i}'}], 'conditions': [{'type': 'Ready', 'status': 'True'}]}} for i in range(1, 4)]}
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            (state / 'cluster-uid').write_text('approved')
            with patch.object(apps, 'resource', side_effect=[nodes, {'metadata': {'uid': 'different'}}]), self.assertRaises(SetupError):
                apps.verify_cluster(settings, state)
            self.assertEqual('approved', (state / 'cluster-uid').read_text())

    ##################################################################################################################################################
    # test_existing_incompatible_database_is_not_recreatedメソッド
    # 既存DBの構造が違ってもSELECT以外を実行せず停止することを確かめる。
    ##################################################################################################################################################
    def test_existing_incompatible_database_is_not_recreated(self):
        with patch.object(apps, 'sql', side_effect=['1\n', 'wrong\tstructure\n']) as sql, self.assertRaises(SetupError):
            apps.database(valid_settings())
        self.assertTrue(all(call.args[0].startswith('SELECT ') for call in sql.call_args_list))


######################################################################################################################################################
# MinecraftTestsクラス
# Minecraft初期設定の同一性・配布物・停止状態・再実行を確認する。
######################################################################################################################################################
class MinecraftTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_player_removalメソッド
    # 旧設定の承認分だけを両サーバーから外し、中断後もほかの権限を残すことを確かめる。
    ##################################################################################################################################################
    def test_player_removal(self):
        from maintenance import configuration_changes as changes
        new = valid_settings()
        old = copy.deepcopy(new)
        config = old['applications']['minecraft']
        config['whitelist'].extend(['Retired', 'Guest'])
        config['operators'].append('Retired')
        self.assertTrue(changes.changes(old, new))
        profiles = {name: {'name': name, 'uuid': str(minecraft.uuid.UUID(int=i))} for i, name in enumerate(config['whitelist'], 1)}
        kept = {name: profiles[name] for name in new['applications']['minecraft']['whitelist']}
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state = Path(temp)
            path = state / 'minecraft/profiles.json'
            path.parent.mkdir()
            approve = stack.enter_context(patch.object(changes, 'confirm', side_effect=SetupError('cancel')))
            with self.assertRaises(SetupError):
                changes.approve_removals(old, new, state)
            approve.assert_not_called()
            path.write_text(json.dumps(profiles))
            with self.assertRaises(SetupError):
                changes.approve_removals(old, new, state)
            approve.side_effect = None
            removed = changes.approve_removals(old, new, state)
            self.assertEqual([profiles['Retired']['uuid']], removed['operators'])
            self.assertEqual(2, len(removed['whitelist']))
            demoted = copy.deepcopy(old)
            demoted['applications']['minecraft']['operators'].remove('Retired')
            only = changes.approve_removals(old, demoted, state)
            self.assertEqual({'operators': removed['operators'], 'whitelist': []}, only)
            demoted['applications']['minecraft']['operators'].clear()
            with self.assertRaises(SetupError):
                changes.changes(old, demoted)
            files = {
                'minecraft-proxy/plugins/floodgate/config.yml': json.dumps(
                    {
                        'username-prefix': 'BE_', 'replace-spaces': True,
                        'player-link': {'enabled': True, 'enable-global-linking': True, 'enable-own-linking': False}
                    }
                )
            }
            for server in minecraft.NAMES[1:]:
                for filename, key in [('ops.json', 'operators'), ('whitelist.json', 'whitelist')]:
                    files[server + '/' + filename] = json.dumps([profiles[name] for name in config[key]])
            stack.enter_context(patch.object(minecraft, 'resolve_profiles', return_value=kept))
            stack.enter_context(patch.object(minecraft, 'update_yaml'))
            stack.enter_context(patch.object(minecraft, 'private_write'))
            stack.enter_context(patch.object(minecraft, 'read_file', side_effect=lambda name, **kw: files[name]))
            write = stack.enter_context(patch.object(minecraft, 'write_file', side_effect=lambda name, value, old: files.update({name: value})))
            sql = stack.enter_context(patch.object(minecraft, 'sql', side_effect=SetupError('interrupted')))
            last = minecraft.NAMES[-1] + '/whitelist.json'
            previous = files[last]
            files[last] = json.dumps([{'uuid': 'unknown'}])
            with self.assertRaises(SetupError):
                minecraft.configure_players(new, removed=removed)
            write.assert_not_called()
            files[last] = previous
            with self.assertRaisesRegex(SetupError, 'interrupted'):
                minecraft.configure_players(new, removed=removed)
            sql.reset_mock()
            sql.side_effect = lambda query: '4' if query.startswith('SELECT role') else '0'
            minecraft.configure_players(new, removed=removed)
            revoke = [call.args[0] for call in sql.call_args_list if call.args[0].startswith(('UPDATE', 'DELETE'))]
            self.assertEqual(5, len(revoke))
            self.assertTrue(all(profiles['Retired']['uuid'] in query for query in revoke))
            self.assertTrue(all('AND role=4' in query or "server='global'" in query for query in revoke))
            sql.side_effect = lambda query: '1' if 'role IN (3,4)' in query else '0'
            with self.assertRaisesRegex(SetupError, '管理外'):
                minecraft.configure_players(new, removed=removed)
            sql.side_effect = lambda query: '4' if query.startswith('SELECT role') else '0'
            minecraft.configure_players(new)
            for name, value in files.items():
                if name.endswith('.json'):
                    self.assertEqual(['Fixture'], [row['name'] for row in json.loads(value)])

    ##################################################################################################################################################
    # test_async_permissions_wait_for_database_despite_empty_rconメソッド
    # RCONが空応答でもDBの権限反映を待ち、反映されなければ失敗することを確かめる。
    ##################################################################################################################################################
    def test_async_permissions_wait_for_database_despite_empty_rcon(self):
        settings = valid_settings()
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            root = Path(temp)
            profile = root / '.local/state/linux-setup/minecraft/profiles.json'
            profile.parent.mkdir(parents=True)
            profile.write_text(json.dumps({'Fixture': {'uuid': '12345678-1234-4234-8234-123456789012'}}))
            stack.enter_context(patch.object(minecraft.Path, 'home', return_value=root))
            command = stack.enter_context(patch.object(minecraft, 'kubectl', return_value=types.SimpleNamespace(stdout=b'')))
            sql = stack.enter_context(patch.object(minecraft, 'sql', side_effect=['0', '1']*6))
            sleep = stack.enter_context(patch.object(minecraft.time, 'sleep'))
            minecraft.grant_permissions(settings)
            self.assertEqual(12, sql.call_count)
            self.assertEqual(6, sleep.call_count)
            self.assertEqual(6, command.call_count)
            sql.side_effect = None
            sql.return_value = '0'
            with self.assertRaises(SetupError):
                minecraft.grant_permissions(settings)

    ##################################################################################################################################################
    # test_release_poll_uses_supplied_tokenメソッド
    # Release待ちの再照会にも渡された認証を使うことを確かめる。
    ##################################################################################################################################################
    def test_release_poll_uses_supplied_token(self):
        settings = valid_settings()
        settings['github'].update(repo='Linux', token='synthetic-token')
        calls = []

        ##############################################################################################################################################
        # api 関数
        # 初回Release未作成と実行中workflowを返し、照会時のtokenを記録する。
        ##############################################################################################################################################
        def api(path, token, **kwargs):
            calls.append((path, token))
            if '/releases/' in path:
                if len([p for p, _ in calls if '/releases/' in p]) == 1:
                    raise artifacts.urllib.error.HTTPError('https://example.invalid', 404, '', {}, None)
                return {'tag_name': 'v1.0.0', 'assets': []}
            if '/runs?' in path:
                return {'workflow_runs': [{'id': 1, 'head_sha': 'a'*40, 'status': 'in_progress'}]}
            raise AssertionError('unexpected API')
        with patch.object(artifacts, 'github_api', side_effect=api), patch.object(artifacts, 'command', return_value=types.SimpleNamespace(stdout=b'a'*40)), patch.object(artifacts.time, 'sleep'), self.assertRaises(SetupError):
            artifacts.greetmate(settings, Path('.'))
        self.assertEqual(160, len([p for p, _ in calls if '/releases/' in p]))
        self.assertTrue(all(token == 'synthetic-token' for _, token in calls))

    ##################################################################################################################################################
    # test_map_ids_are_read_from_generated_files_and_world_cannot_changeメソッド
    # 生成ファイルからmapを選び、別ワールドを参照する設定は拒否することを確かめる。
    ##################################################################################################################################################
    def test_map_ids_are_read_from_generated_files_and_world_cannot_change(self):
        dimensions = ('overworld', 'the_nether', 'the_end', 'resource', 'resource_nether', 'resource_the_end')
        names = ['world-minecraft-' + dimension + '.conf' for dimension in dimensions]
        bodies = [f'world: "./world"\ndimension: "minecraft:{dimension}"\nstorage: "file"\n'.encode() for dimension in dimensions]
        with patch.object(minecraft, 'kubectl', return_value=types.SimpleNamespace(stdout=('\n'.join(names)).encode())), patch.object(minecraft, 'read_file', side_effect=bodies):
            self.assertEqual(names, minecraft.generated_maps('minecraft-server1'))
        with patch.object(minecraft, 'kubectl', return_value=types.SimpleNamespace(stdout=b'foreign.conf')), patch.object(minecraft, 'read_file', return_value=b'world: "other"\ndimension: "minecraft:overworld"\n'), self.assertRaises(SetupError):
            minecraft.generated_maps('minecraft-server1')

    ##################################################################################################################################################
    # test_plugin_digest_failure_does_not_write_or_continue_downloadsメソッド
    # 最初のpluginのdigest不一致で書き込みと後続取得を止めることを確かめる。
    ##################################################################################################################################################
    def test_plugin_digest_failure_does_not_write_or_continue_downloads(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(artifacts, 'download', return_value=b'corrupt') as download, patch.object(artifacts, 'private_write') as write, self.assertRaises(SetupError):
            artifacts.pinned_plugins(Path(temp))
        self.assertEqual(1, download.call_count)
        write.assert_not_called()

    ##################################################################################################################################################
    # test_release_with_wrong_source_is_refused_before_jar_downloadメソッド
    # Releaseのソース識別が違えば、JAR取得と配置へ進まないことを確かめる。
    ##################################################################################################################################################
    def test_release_with_wrong_source_is_refused_before_jar_download(self):
        namespace = {'m': 'http://maven.apache.org/POM/4.0.0'}
        pom = artifacts.ET.parse((Path(__file__).resolve().parents[4] / 'platforms/applications/minecraft/greetmate/pom.xml')).getroot()
        version = pom.findtext('m:version', namespaces=namespace)
        name = pom.findtext('m:artifactId', namespaces=namespace) + '-' + version + '.jar'
        release = {'tag_name': 'v' + version, 'assets': [{'name': item, 'browser_download_url': 'https://example.invalid/' + item} for item in (name, name + '.source.json')]}
        settings = valid_settings(); settings['github']['repo'] = 'Linux'
        with patch.object(artifacts, 'command', return_value=types.SimpleNamespace(stdout=b'a'*40)), patch.object(artifacts, 'github_api', return_value=release), patch.object(artifacts, 'download', return_value=json.dumps({'source_tree': 'b'*40, 'version': version}).encode()) as download, patch.object(artifacts, 'private_write') as write, self.assertRaises(SetupError):
            artifacts.greetmate(settings, Path('.'))
        self.assertEqual(1, download.call_count)
        write.assert_not_called()

    ##################################################################################################################################################
    # test_complete_initialization_rerun_backs_up_and_reapplies_settingsメソッド
    # 初回の完了後は退避して設定を再適用し、pluginとdata packを再導入しない。
    ##################################################################################################################################################
    def test_complete_initialization_rerun_backs_up_and_reapplies_settings(self):
        settings = valid_settings()
        phases = ['verify_volumes', 'pinned_plugins', 'greetmate', 'acquire', 'stop', 'maintenance_pod', 'verify_worlds', 'backup', 'install_plugins', 'forwarding', 'install_resource_datapack', 'start', 'wait_generated', 'configure_plugins', 'configure_players', 'verify_runtime', 'grant_permissions', 'restore_scheduling']
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(minecraft.Path, 'home', return_value=Path(temp)))
            seen = []

            ##########################################################################################################################################
            # record 関数
            # 呼び出された段階を記録し、各試験で必要なロック・配布物の模擬値を返す。
            ##########################################################################################################################################
            def record(name):
                seen.append(name)
                return {'crons': {}, 'automated': {}} if name == 'acquire' else {} if name == 'pinned_plugins' else None
            for name in phases:
                stack.enter_context(patch.object(minecraft, name, side_effect=lambda *a, n=name: record(n)))
            stack.enter_context(patch.object(minecraft, 'patch_resource'))
            stack.enter_context(patch.object(minecraft, 'kubectl'))
            minecraft.initialize(settings)
            self.assertTrue((Path(temp) / '.local/state/linux-setup/minecraft/complete').is_file())
            seen.clear()
            minecraft.initialize(settings)
            self.assertEqual(['verify_volumes', 'acquire', 'stop', 'maintenance_pod', 'backup', 'forwarding', 'configure_plugins', 'configure_players', 'start', 'verify_runtime', 'grant_permissions', 'restore_scheduling'], seen)

    ##################################################################################################################################################
    # test_paths_cannot_escape_the_three_volumesメソッド
    # 許可したMinecraftボリューム以外へパスを抜けられないことを確かめる。
    ##################################################################################################################################################
    def test_paths_cannot_escape_the_three_volumes(self):
        for path in ('/etc/passwd', 'minecraft-server1/../elsewhere', 'other/config.yml'):
            with self.assertRaises(SetupError):
                minecraft.safe_path(path)
        self.assertEqual('/mnt/cephfs/minecraft-server1/ops.json', minecraft.safe_path('minecraft-server1/ops.json'))

    ##################################################################################################################################################
    # test_health_requires_every_plugin_and_database_to_be_trueメソッド
    # 全pluginとDBの正常値を要求し、欠落・偽・重複応答を拒否することを確かめる。
    ##################################################################################################################################################
    def test_health_requires_every_plugin_and_database_to_be_true(self):
        good = dict.fromkeys(('database', 'Greetmate', 'BlueMap', 'LuckPerms', 'ViaVersion'), True)
        minecraft.health('LINUX_SETUP_HEALTH:' + json.dumps(good))
        for key in good:
            with self.subTest(key=key), self.assertRaises(SetupError):
                minecraft.health('LINUX_SETUP_HEALTH:' + json.dumps(dict(good, **{key: False})))
        for text in ('unknown command', 'LINUX_SETUP_HEALTH:{}', 'LINUX_SETUP_HEALTH:' + json.dumps(good) + '\nLINUX_SETUP_HEALTH:' + json.dumps(good)):
            with self.assertRaises(SetupError):
                minecraft.health(text)

    ##################################################################################################################################################
    # test_replaced_application_or_cron_never_restores_schedulingメソッド
    # ApplicationやCronJobのUIDが変われば自動同期・予定を復元しないことを確かめる。
    ##################################################################################################################################################
    def test_replaced_application_or_cron_never_restores_scheduling(self):
        saved = {'application_uid': 'application', 'cron_uids': {'fixture': 'cron'}, 'crons': {'fixture': False}, 'automated': {}}
        for objects in ([{'metadata': {'uid': 'different'}}], [{'metadata': {'uid': 'application'}}, {'metadata': {'uid': 'different'}}]):
            with patch.object(minecraft, 'resource', side_effect=objects), patch.object(minecraft, 'patch_resource') as mutate, self.assertRaises(SetupError):
                minecraft.restore_scheduling(saved)
            mutate.assert_not_called()

    ##################################################################################################################################################
    # test_foreign_world_is_rejected_before_forwarding_writeメソッド
    # world以外のワールド設定があれば転送設定を書き換えないことを確かめる。
    ##################################################################################################################################################
    def test_foreign_world_is_rejected_before_forwarding_write(self):
        with patch.object(minecraft, 'read_file', return_value=b'level-name=foreign\n'), patch.object(minecraft, 'update_yaml') as update, self.assertRaises(SetupError):
            minecraft.forwarding()
        update.assert_not_called()

    ##################################################################################################################################################
    # test_foreign_plugin_is_not_overwritten_or_duplicatedメソッド
    # 未知のplugin JARを上書きせず、追加配置もせず停止することを確かめる。
    ##################################################################################################################################################
    def test_foreign_plugin_is_not_overwritten_or_duplicated(self):
        with patch.object(minecraft, 'kubectl', return_value=types.SimpleNamespace(stdout=b'foreign.jar\n')), patch.object(minecraft, 'write_file') as write, self.assertRaises(SetupError):
            minecraft.install_plugins({})
        write.assert_not_called()

    ##################################################################################################################################################
    # test_foreign_pvc_users_prevent_maintenanceメソッド
    # 予定した停止後も未知のPVC使用Podがあれば保守を続けないことを確かめる。
    ##################################################################################################################################################
    def test_foreign_pvc_users_prevent_maintenance(self):
        pod = {'metadata': {'name': 'unknown-writer'}, 'spec': {'volumes': [{'persistentVolumeClaim': {'claimName': 'minecraft-server1-pvc'}}]}}
        with patch.object(minecraft, 'kubectl') as commands, patch.object(minecraft, 'resource', return_value={'items': [pod]}), patch.object(minecraft.time, 'sleep'), self.assertRaises(SetupError):
            minecraft.stop()
        self.assertEqual(3, commands.call_count)
        self.assertTrue(all('scale' in call.args for call in commands.call_args_list))

    ##################################################################################################################################################
    # test_known_maintenance_pod_with_wrong_mount_is_rejectedメソッド
    # 既存保守Podのimageやmountが期待と違えば再利用しないことを確かめる。
    ##################################################################################################################################################
    def test_known_maintenance_pod_with_wrong_mount_is_rejected(self):
        pod = {
            'metadata': {'annotations': {'linux-setup-purpose': 'apps-initial'}}, 'spec': {
                'volumes': [{'persistentVolumeClaim': {'claimName': name}} for name in minecraft.PVCS],
                'containers': [{'image': 'wrong', 'volumeMounts': []}]
            }
        }
        with patch.object(minecraft, 'kubectl', return_value=types.SimpleNamespace(stdout=json.dumps(pod).encode())) as commands, self.assertRaises(SetupError):
            minecraft.maintenance_pod()
        self.assertEqual(1, commands.call_count)

    ##################################################################################################################################################
    # test_same_file_is_not_rewritten_and_changes_use_stdinメソッド
    # 同じ内容は書かず、変更値は標準入力で渡し、旧digest照合後に置換する。
    ##################################################################################################################################################
    def test_same_file_is_not_rewritten_and_changes_use_stdin(self):
        with patch.object(minecraft, 'kubectl') as commands:
            minecraft.write_file('minecraft-server1/ops.json', b'same', b'same')
            commands.assert_not_called()
            minecraft.write_file('minecraft-server1/ops.json', b'synthetic-private-value', b'before')
        self.assertNotIn('synthetic-private-value', repr(commands.call_args.args))
        script = commands.call_args.kwargs['data'].decode()
        self.assertIn(minecraft.digest(b'before'), script)
        self.assertLess(script.index('sha256sum < "$FILE"'), script.index('mv --'))

    ##################################################################################################################################################
    # test_profile_lookup_handles_java_linked_and_unlinked_bedrockメソッド
    # Java・連携済みBedrock・未連携Bedrockの名前解決と、不明ユーザーの拒否を確認する。
    ##################################################################################################################################################
    def test_profile_lookup_handles_java_linked_and_unlinked_bedrock(self):
        java = {'id': '12345678123442348234123456789012', 'name': 'Fixture'}
        xuid = 2530000000000001
        linked = {'bedrock_id': xuid, 'java_id': java['id'], 'java_name': java['name']}
        for name, responses, expected in [
            ('Fixture', [java], 'Fixture'), ('bedrock:Some Player', [{'xuid': xuid}, {}], 'BE_Some_Player'),
            ('bedrock:Some Player', [{'xuid': xuid}, linked], 'Fixture')
        ]:
            with patch.object(minecraft, 'public_json', side_effect=responses):
                profile = minecraft.resolve_profiles([name])[name]
                self.assertEqual(expected, profile['name'])
        with patch.object(minecraft, 'public_json', return_value={}), self.assertRaises(SetupError):
            minecraft.resolve_profiles(['bedrock:Missing'])

    ##################################################################################################################################################
    # test_failed_configuration_does_not_restart_or_release_lockメソッド
    # 設定失敗で再停止し、後続設定・完了記録・自動同期の再開へ進まないことを確かめる。
    ##################################################################################################################################################
    def test_failed_configuration_does_not_restart_or_release_lock(self):
        settings = valid_settings()
        phases = ['verify_volumes', 'pinned_plugins', 'greetmate', 'acquire', 'stop', 'maintenance_pod', 'verify_worlds', 'backup', 'install_plugins', 'forwarding', 'install_resource_datapack', 'start', 'wait_generated', 'configure_plugins', 'configure_players', 'verify_runtime', 'grant_permissions']
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(minecraft.Path, 'home', return_value=Path(temp)))
            seen = []

            ##########################################################################################################################################
            # record 関数
            # 呼び出された段階を記録し、各試験で必要なロック・配布物の模擬値を返す。
            ##########################################################################################################################################
            def record(name):
                seen.append(name)
                if name == 'configure_plugins':
                    raise SetupError('synthetic failure')
                return {'crons': {}, 'automated': {}} if name == 'acquire' else {} if name == 'pinned_plugins' else None
            for name in phases:
                stack.enter_context(patch.object(minecraft, name, side_effect=lambda *a, n=name: record(n)))
            patcher = stack.enter_context(patch.object(minecraft, 'patch_resource'))
            commands = stack.enter_context(patch.object(minecraft, 'kubectl'))
            with self.assertRaises(SetupError):
                minecraft.initialize(settings)
            self.assertEqual(1, seen.count('start'))
            self.assertNotIn('configure_players', seen)
            self.assertNotIn('grant_permissions', seen)
            self.assertEqual(seen[-1], 'stop')
            commands.assert_not_called()
            self.assertEqual({'spec': {'syncPolicy': {'automated': None}}}, patcher.call_args.args[-1])
            self.assertFalse((Path(temp) / '.local/state/linux-setup/minecraft/complete').exists())


if __name__ == '__main__':
    unittest.main()
