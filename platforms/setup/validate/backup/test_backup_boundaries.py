######################################################################################################################################################
# ファイル   : test_backup_boundaries.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

from pathlib import Path
import contextlib, copy, json, os, sys, tempfile, types, unittest
from unittest.mock import Mock, patch

WORK = Path(__file__).resolve().parent
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import shutil
from backup import backup_operations as ops
from backup import backup_volumes as volumes
from security.ssh_keys import SetupError

RUN = '20270102T000000Z-12345678'
NS = 'linux-restore-' + RUN.lower()
UID = '11111111-1111-1111-1111-111111111111'


######################################################################################################################################################
# BackupBoundariesクラス
# 退避の網羅性と復元用Podの隔離条件を確認する。
######################################################################################################################################################
class BackupBoundaries(unittest.TestCase):
    ##################################################################################################################################################
    # save_recordメソッド
    # 退避順序の試験用記録を保存し、原子的置換は専用試験へ分ける。
    ##################################################################################################################################################
    def save_record(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode() if isinstance(content, str) else content)

    ##################################################################################################################################################
    # namespaceメソッド
    # namespaceとPolicyの応答を模擬し、API操作を記録する。
    ##################################################################################################################################################
    def namespace(self, extra=False):
        policies = []
        if extra:
            policies.append({'metadata': {'name': 'extra'}, 'spec': {'podSelector': {}, 'ingress': [{}]}})
        calls = []

        ##############################################################################################################################################
        # kubectl 関数
        # クラスタへ接続せず、指定したAPI応答を返す。
        ##############################################################################################################################################
        def kubectl(*args, **kwargs):
            calls.append((args, kwargs))
            if args[:2] == ('get', 'namespace'):
                return types.SimpleNamespace(stdout=b'')
            return types.SimpleNamespace(stdout=b'')

        ##############################################################################################################################################
        # resource 関数
        # 隔離Policyと追加Policyを模擬して返す。
        ##############################################################################################################################################
        def resource(kind, name=None, namespace=None):
            if name == 'isolate-restore':
                return {'spec': {'podSelector': {}, 'policyTypes': ['Ingress', 'Egress'], 'ingress': [], 'egress': []}}
            return {'items': policies}

        return calls, kubectl, resource

    ##################################################################################################################################################
    # test_isolation_normal_creates_baselineメソッド
    # 隔離namespaceにもPod Securityを設定する。
    ##################################################################################################################################################
    def test_isolation_normal_creates_baseline(self):
        calls, kubectl, resource = self.namespace()
        with patch.object(ops, 'kubectl', side_effect=kubectl), patch.object(ops, 'resource', side_effect=resource):
            self.assertEqual(ops.isolated_namespace(RUN, UID), NS)
        created = [json.loads(kwargs['data']) for args, kwargs in calls if args[0] == 'create'][0]
        self.assertEqual(created['metadata']['labels']['pod-security.kubernetes.io/enforce'], 'baseline')

    ##################################################################################################################################################
    # test_isolation_rejects_additive_allow_policyメソッド
    # 追加の許可Policyがある復元先を拒否する。
    ##################################################################################################################################################
    def test_isolation_rejects_additive_allow_policy(self):
        calls, kubectl, resource = self.namespace(extra=True)
        with patch.object(ops, 'kubectl', side_effect=kubectl), patch.object(ops, 'resource', side_effect=resource):
            with self.assertRaises(SetupError):
                ops.isolated_namespace(RUN, UID)

    ##################################################################################################################################################
    # test_all_pvcs_complete_and_homepage_failure_resumesメソッド
    # 全PVC退避とHomepage失敗時の同期再開、未完了扱いを確認する。
    ##################################################################################################################################################
    def test_all_pvcs_complete_and_homepage_failure_resumes(self):
        for fail in [False, True]:
            with self.subTest(fail=fail), tempfile.TemporaryDirectory(dir=WORK) as directory, contextlib.ExitStack() as stack:
                state = Path(directory)
                stack.enter_context(patch.object(ops, 'private_write', side_effect=self.save_record))
                (state / 'cluster-uid').write_text(UID)
                items = [
                    {'namespace': ns, 'name': name, 'key': name, 'size': '1Gi'}
                    for ns, name in [('mariadb-phpmyadmin', 'mariadb-phpmyadmin-pvc'), ('homepage', 'homepage-settings')]
                ]
                store = Mock()
                quiets = []
                exported = []

                ######################################################################################################################################
                # quiet 関数
                # 同期停止の対象と再開呼出しを記録する。
                ######################################################################################################################################
                def quiet(*args, **kwargs):
                    q = Mock()
                    q.saved = {}
                    q.namespace = kwargs.get('namespaces')
                    quiets.append(q)
                    return q

                ######################################################################################################################################
                # export 関数
                # Homepageの退避失敗と正常な退避一覧を模擬する。
                ######################################################################################################################################
                def export(store, run, item, save):
                    if fail and item['namespace'] == 'homepage':
                        raise SetupError('fixture failure')
                    exported.append(item['key'])

                for owner, name, value in [
                    (ops, 'open_store', store),
                    (ops, 'recover_backup', None),
                    (ops, 'new_run', RUN),
                    (ops, 'Remote', Mock()),
                    (ops, 'host_configs', None),
                    (volumes, 'inventory', items),
                    (volumes, 'release_readonly', None),
                    (ops.database, 'export', {}),
                    (ops.etcd, 'export', {}),
                ]:
                    stack.enter_context(patch.object(owner, name, return_value=value))
                stack.enter_context(
                    patch.object(
                        ops,
                        'resource',
                        return_value={
                            'items': [
                                {
                                    'metadata': {'labels': {'sealedsecrets.bitnami.com/sealed-secrets-key': 'active'}},
                                    'data': {'tls.key': 'Zml4dHVyZQ=='},
                                }
                            ]
                        },
                    )
                )
                stack.enter_context(patch.object(ops, 'Quiesce', side_effect=quiet))
                stack.enter_context(patch('backup.degraded.records', return_value={}))
                stack.enter_context(patch('backup.degraded.signature', return_value='fixture'))
                stack.enter_context(patch.object(volumes, 'export', side_effect=export))
                with contextlib.redirect_stdout(__import__('io').StringIO()):
                    if fail:
                        with self.assertRaises(SetupError):
                            ops.run_backup({'backup': {}}, state, settings_content=b'fixture')
                    else:
                        ops.run_backup({'backup': {}}, state, settings_content=b'fixture')
                self.assertTrue(any(q.namespace == ('homepage',) for q in quiets))
                for q in quiets:
                    q.resume.assert_called_once()
                self.assertEqual((state / 'operations' / RUN / 'backup-complete.json').exists(), not fail)
                if not fail:
                    self.assertEqual(set(exported), {'mariadb-phpmyadmin-pvc', 'homepage-settings'})

    ##################################################################################################################################################
    # test_existing_helper_rejects_weakened_security_and_commandメソッド
    # 既存Podの権限や実行内容が異なれば再利用を拒否する。
    ##################################################################################################################################################
    def test_existing_helper_rejects_weakened_security_and_command(self):
        created = []

        ##############################################################################################################################################
        # fresh 関数
        # 新規Podの定義を記録し、既存Podとの照合に使う。
        ##############################################################################################################################################
        def fresh(*args, **kwargs):
            if args[0] == 'create':
                created.append(json.loads(kwargs['data']))
            return types.SimpleNamespace(stdout=b'')

        with patch.object(volumes, 'kubectl', side_effect=fresh):
            volumes.pod(NS, 'fixture', RUN, writable=True)
        for field, value in [('automountServiceAccountToken', True), ('hostPID', True), ('serviceAccountName', 'unexpected')]:
            current = copy.deepcopy(created[0])
            current['spec'][field] = value
            with patch.object(volumes, 'kubectl', return_value=types.SimpleNamespace(stdout=json.dumps(current).encode())):
                with self.assertRaises(SetupError):
                    volumes.pod(NS, 'fixture', RUN, writable=True)

        for field, value in [('command', ['sh', '-c', 'fixture']), ('securityContext', {'privileged': True})]:
            current = copy.deepcopy(created[0])
            current['spec']['containers'][0][field] = value
            with patch.object(volumes, 'kubectl', return_value=types.SimpleNamespace(stdout=json.dumps(current).encode())):
                with self.assertRaises(SetupError):
                    volumes.pod(NS, 'fixture', RUN, writable=True)

    ##################################################################################################################################################
    # test_game_helper_rejects_changed_account_and_cleans_failed_writeメソッド
    # Minecraft用PodのSAを照合し、保存時の回収を保つ。
    ##################################################################################################################################################
    def test_game_helper_rejects_changed_account_and_cleans_failed_write(self):
        import yaml
        from game.minecraft import minecraft_initial as game

        template = yaml.safe_load((game.ROOT / 'platforms/setup/tools/minecraft-maintenance-pod.yml').read_text(encoding='utf-8'))
        template['metadata']['annotations'] = {'linux-setup-purpose': 'apps-initial'}
        for account in ['default', 'unexpected']:
            current = copy.deepcopy(template)
            current['spec']['serviceAccountName'] = account
            with patch.object(game, 'kubectl', return_value=types.SimpleNamespace(stdout=json.dumps(current).encode())):
                if account == 'default':
                    game.maintenance_pod()
                else:
                    with self.assertRaises(SetupError):
                        game.maintenance_pod()
        with patch.object(game, 'kubectl') as command:
            game.write_file('minecraft-server1/config.yml', b'fixture', None)
        script = command.call_args.kwargs['data'].decode()
        self.assertIn("trap 'rm -f -- \"$temporary\"' EXIT", script)

    ##################################################################################################################################################
    # test_real_file_write_cleanup_after_partial_failureメソッド
    # 実際の保存shellを通し、途中失敗でも一時ファイルを残さない。
    ##################################################################################################################################################
    def test_real_file_write_cleanup_after_partial_failure(self):
        import subprocess
        from game.minecraft import minecraft_initial as game

        with tempfile.TemporaryDirectory(dir=WORK) as directory:
            root = Path(directory)
            mount = root / 'volume'
            mount.mkdir()
            # 所有者の変更だけを模擬する。
            # 本番スクリプトの検証、mktemp、チェックサム、移動、終了時の回収をGit Bashで実行する。
            posix = ('/' + mount.drive[0].lower() + mount.as_posix()[2:] if mount.drive else mount.as_posix()) + '/'
            for broken in [False, True]:
                with patch.object(game, 'MOUNT', posix), patch.object(game, 'kubectl') as command:
                    game.write_file('minecraft-server1/' + str(broken) + '.yml', b'fixture', None)
                script = command.call_args.kwargs['data'].decode()
                script = script.replace('install -d -o 1000 -g 1000 -m 750', 'mkdir -p --').replace('chown 1000:1000 "$temporary"', ':')
                if broken:
                    script = script.replace('chmod 600 "$temporary"', 'false')
                result = subprocess.run([shutil.which('bash'), '-s'], input=script.encode(), capture_output=True, timeout=15)
                self.assertEqual(result.returncode, 1 if broken else 0, result.stderr.decode(errors='replace'))
                self.assertEqual((mount / 'minecraft-server1' / f'{broken}.yml').exists(), not broken)
                self.assertFalse(list(mount.rglob('*.initial-*')))


if __name__ == '__main__':
    unittest.main(verbosity=2)
