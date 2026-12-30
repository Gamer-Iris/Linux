######################################################################################################################################################
# ファイル   : test_confirmation_comparison.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""比較・認証の正常、差分、欠落、中断、後片付けを外部接続なしで確かめる。"""
import copy
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.recovery import confirmation_compare as common
from confirmation.recovery import confirmation_comparison as trial
from confirmation.run import confirmation_collect as collect
from confirmation.recovery import confirmation_cleanup as cleanup
from confirmation.run import confirmation_suite as suite

RUN = 'test-' + 'a' * 32
COMMIT = 'a' * 40


######################################################################################################################################################
# read 関数
# 合成記録だけを読む。所有者権限の機能は別の拒否検査で確かめる。
######################################################################################################################################################
def read(path):
    return json.loads(path.read_text(encoding='utf8'))


######################################################################################################################################################
# ComparisonTestsクラス
# 三種の比較で、空の成功や値の漏えいを防ぐ。
######################################################################################################################################################
class ComparisonTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_normal_different_unreadable_interrupted_and_cleanupメソッド
    # 全対象で五つの経路を通し、失敗後も鍵を消せる。
    ##################################################################################################################################################
    def test_normal_different_unreadable_interrupted_and_cleanup(self):
        for domain in ('configuration', 'protected', 'repository'):
            for case in ('normal', 'difference', 'unreadable', 'interrupted', 'cleanup-failure'):
                with self.subTest(domain=domain, case=case), tempfile.TemporaryDirectory() as folder, patch.object(common, 'private_json', side_effect=read):
                    state = Path(folder)
                    values = {'nested': {'credential': 'synthetic-private-value'}, 'empty': [], 'commit': 'before'}
                    before = lambda: {'target': lambda: values}
                    common.capture(state, RUN, domain, 'before', COMMIT, before)
                    values = copy.deepcopy(values)
                    if case == 'difference':
                        values['nested']['credential'] = 'synthetic-changed-value'
                    if case == 'interrupted':
                        after = Mock(side_effect=RuntimeError('fixture'))
                        with self.assertRaises(RuntimeError):
                            common.capture(state, RUN, domain, 'after', COMMIT, after)
                    else:
                        after = (lambda: {'target': Mock(side_effect=OSError('fixture'))}) if case == 'unreadable' else before
                        result = common.capture(state, RUN, domain, 'after', COMMIT, after)
                        self.assertEqual(result['status'], {'normal': 'OK', 'cleanup-failure': 'OK', 'difference': 'NG', 'unreadable': '未確認'}[case])
                        self.assertNotIn('synthetic-', json.dumps(result))
                        if case == 'difference':
                            self.assertEqual(result['differences'], ['target/nested/credential'])
                    for path in state.glob('*.json'):
                        self.assertNotIn('synthetic-private-value', path.read_text())
                    if case == 'cleanup-failure':
                        with patch.object(Path, 'unlink', side_effect=PermissionError('fixture')), self.assertRaises(PermissionError):
                            common.cleanup(state)
                        self.assertTrue(list(state.glob('*.key.json')))
                    common.cleanup(state)
                    self.assertFalse(list(state.glob('*.key.json')))
                    self.assertTrue(list(state.glob('*.before.json')))

    ##################################################################################################################################################
    # test_structure_keys_identity_and_no_overwriteメソッド
    # 実行ごとにHMACを変え、違う所属・空対象・上書きを拒否する。
    ##################################################################################################################################################
    def test_structure_keys_identity_and_no_overwrite(self):
        self.assertNotEqual(common.encoded({'a': []}, b'a' * 32), common.encoded({'a': []}, b'b' * 32))
        self.assertEqual(set(common.flatten({'a/b': {'~c': None}, 'd': [False, 0]})), {'/a~1b/~0c', '/d/0', '/d/1'})
        with tempfile.TemporaryDirectory() as folder, patch.object(common, 'private_json', side_effect=read):
            state = Path(folder)
            with self.assertRaises(trial.SetupError):
                common.capture(state, RUN, 'protected', 'before', COMMIT, lambda: {})
            self.assertFalse(list(state.glob('*.key.json')))
            common.capture(state, RUN, 'protected', 'before', COMMIT, lambda: {'target': lambda: {}})
            with self.assertRaises(trial.SetupError):
                common.capture(state, RUN, 'protected', 'before', COMMIT, lambda: {})
            path = next(state.glob('*.key.json'))
            value = read(path)
            value['run'] = 'test-' + 'b' * 32
            path.write_text(json.dumps(value))
            with self.assertRaises(trial.SetupError):
                common.cleanup(state)
            self.assertTrue(path.exists())

    ##################################################################################################################################################
    # test_secret_permissions_are_not_optionalメソッド
    # 通常ファイルでも他の人に読める記録は受け入れない。
    ##################################################################################################################################################
    def test_secret_permissions_are_not_optional(self):
        from confirmation.recovery.confirmation_operations import private_json
        path = Mock()
        path.exists.return_value = True
        path.is_symlink.return_value = False
        path.is_file.return_value = True
        path.stat.return_value = SimpleNamespace(st_mode=0o644)
        with self.assertRaises(trial.SetupError):
            private_json(path)
        path.read_text.assert_not_called()

    ##################################################################################################################################################
    # test_required_changes_missing_or_unchanged_failメソッド
    # 更新するはずの項目が同じ、または両側から欠ける場合も拒否する。
    ##################################################################################################################################################
    def test_required_changes_missing_or_unchanged_fail(self):
        for row in ({'commit': 'same'}, {}):
            with tempfile.TemporaryDirectory() as folder, patch.object(common, 'private_json', side_effect=read):
                state = Path(folder)
                task = lambda: {'target': lambda: row}
                common.capture(state, RUN, 'repository', 'before', COMMIT, task)
                result = common.capture(state, RUN, 'repository', 'after', COMMIT, task, ('target/commit',))
                self.assertEqual(result['status'], 'NG')
                common.cleanup(state)

    ##################################################################################################################################################
    # test_known_difference_is_not_hidden_by_unreadable_targetメソッド
    # 別の対象が読めなくても、読めた差分のNGを未確認へ戻さない。
    ##################################################################################################################################################
    def test_known_difference_is_not_hidden_by_unreadable_target(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(common, 'private_json', side_effect=read):
            state = Path(folder)
            common.capture(state, RUN, 'protected', 'before', COMMIT, lambda: {'one': lambda: 1, 'two': lambda: 2})
            result = common.capture(state, RUN, 'protected', 'after', COMMIT, lambda: {'one': lambda: 3, 'two': Mock(side_effect=OSError('fixture'))})
            self.assertEqual(result['status'], 'NG')
            self.assertEqual(result['differences'], ['one/'])
            self.assertEqual(result['unreadable'], ['two'])
            common.cleanup(state)

    ##################################################################################################################################################
    # test_repository_expected_changes_and_preserved_versionsメソッド
    # 九台の新旧一致、実image ID、変更なしを判定し、読取り失敗も記録する。
    ##################################################################################################################################################
    def test_repository_expected_changes_and_preserved_versions(self):
        hosts = ['pve-0' + str(i) for i in range(1, 7)] + ['ubuntu-101', 'ubuntu-201', 'ubuntu-301']
        from confirmation.run import confirmation_automatic as auto
        import time
        for case in ('normal', 'wrong-commit', 'unchanged-origin', 'dirty', 'pods-changed', 'unreadable', 'interrupted', 'no-guide', 'bad-guide'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as folder, patch.object(common, 'private_json', side_effect=read):
                state = Path(folder)
                settings = {'github': {'owner': 'before', 'repo': 'fixture'}}
                data = {name: {'commit': COMMIT, 'origin': 'https://github.com/before/fixture.git', 'dirty': ''} for name in hosts}
                data['pods'] = [{'imageID': 'test-digest'}]

                ######################################################################################################################################
                # tasks 関数
                # 外部に出ず、その時点の合成状態を読み取る。
                ######################################################################################################################################
                def tasks(settings):
                    return {name: (Mock(side_effect=OSError('fixture')) if row is None else lambda row=row: row) for name, row in data.items()}
                with patch.object(collect, 'repository', side_effect=tasks) as source:
                    trial.exercise(settings, state, RUN, 'repository', 'before', COMMIT)
                    for name in hosts:
                        data[name] = {'commit': 'b' * 40, 'origin': 'https://github.com/after/fixture.git', 'dirty': ''}
                    settings['github']['owner'] = 'after'
                    if case == 'wrong-commit':
                        data[hosts[0]]['commit'] = 'c' * 40
                    if case == 'unchanged-origin':
                        data[hosts[0]]['origin'] = 'https://github.com/before/fixture.git'
                    if case == 'dirty':
                        data[hosts[0]]['dirty'] = ' M changed'
                    if case == 'pods-changed':
                        data['pods'][0]['imageID'] = 'changed'
                    if case == 'unreadable':
                        data[hosts[0]] = None
                    if case == 'interrupted':
                        source.side_effect = RuntimeError('fixture')
                        with self.assertRaises(RuntimeError):
                            trial.exercise(settings, state, RUN, 'repository', 'after', 'b' * 40)
                    else:
                        proof = dict(action='sync-repository', commit='b' * 40, environment=dict(uid='current'), at=time.time(), status='NG' if case == 'bad-guide' else 'OK')
                        saved = dict(items={} if case == 'no-guide' else {'R05-01': proof})
                        with patch.object(trial, 'private_json', side_effect=read), patch.object(auto, 'history', return_value=saved), patch.object(auto, 'environment', return_value=proof['environment']):
                            answer = trial.exercise(settings, state, RUN, 'repository', 'after', 'b' * 40)['R05-01']
                        self.assertEqual(answer['status'], 'OK' if case == 'normal' else '未確認' if case in ('unreadable', 'no-guide') else 'NG')
                    common.cleanup(state)
                    self.assertFalse(list(state.glob('*.key.json')))

    ##################################################################################################################################################
    # test_configuration_authentication_and_interrupt_not_retriedメソッド
    # 現在成功と一時値拒否の組だけを合格とし、再試行を増やさない。
    ##################################################################################################################################################
    def test_configuration_authentication_and_interrupt_not_retried(self):
        for case, passed in [('normal', True), ('difference', False), ('unreadable', None), ('interrupted', None)]:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as folder, patch.object(common, 'private_json', side_effect=read), patch.object(trial, 'private_json', side_effect=read):
                state = Path(folder)

                ######################################################################################################################################
                # auth 関数
                # 対象一つずつの認証結果を返す。
                ######################################################################################################################################
                def auth(settings, temporary, *arguments):
                    if case == 'interrupted':
                        raise OSError('fixture')
                    return {number: passed for number in arguments[-1]}
                with patch.object(trial, 'changed_targets', return_value={'O13-01','O13-02','O13-03'}), patch.object(collect, 'configuration', return_value={'settings': lambda: {'test': 'secret'}}), patch.object(collect, 'physical_auth', side_effect=auth) as physical, patch.object(collect, 'service_auth', side_effect=auth) as service:
                    trial.exercise({}, state, RUN, 'configuration', 'before', COMMIT)
                    answer = trial.exercise({}, state, RUN, 'configuration', 'after', COMMIT, {})
                    self.assertEqual(len(answer), 8)
                    self.assertEqual({row['status'] for row in answer.values()}, {'OK' if passed is True else 'NG' if passed is False else '未確認'})
                    trial.authentication({}, {}, state, RUN)
                    self.assertEqual(physical.call_count, 3)
                    self.assertEqual(service.call_count, 5)
                common.cleanup(state)
                self.assertFalse(list(state.glob('*.key.json')))

    ##################################################################################################################################################
    # test_shared_key_blocks_completion_until_removedメソッド
    # 後片付け済みになるまで合格結果の公開を認めない。
    ##################################################################################################################################################
    def test_shared_key_blocks_completion_until_removed(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(common, 'private_json', side_effect=read):
            state = Path(folder)
            common.capture(state, RUN, 'protected', 'before', COMMIT, lambda: {'vm': lambda: {'state': 'running'}})
            with self.assertRaises(trial.SetupError):
                cleanup.clean(state)
            common.cleanup(state)
            self.assertTrue(cleanup.clean(state))


######################################################################################################################################################
# CollectorTestsクラス
# 実際の読取り命令と認証の一回制限を模擬する。
######################################################################################################################################################
class CollectorTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_protected_readonly_and_volatile_ignoredメソッド
    # 二台と二VMを読み、起動時間だけの違いを除く。
    ##################################################################################################################################################
    def test_protected_readonly_and_volatile_ignored(self):
        ##############################################################################################################################################
        # run 関数
        # 一覧とVM設定を、実機の応答形式で返す。
        ##############################################################################################################################################
        def run(host, script):
            if script.startswith('qm config'):
                value = 'name: fixture\nscsi0: store:disk\n'
            elif script.startswith('qm status'):
                value = 'status: running'
            elif '/network' in script:
                value = '[{"iface":"test","address":"fixture"}]'
            else:
                value = '[{"vmid":401,"name":"fixture","status":"running","uptime":123}]'
            return SimpleNamespace(stdout=value.encode())
        remote = Mock()
        remote.run.side_effect = run
        with patch.object(collect, 'Remote', return_value=remote):
            tasks = collect.protected({})
            self.assertEqual(len(tasks), 10)
            values = {name: operation() for name, operation in tasks.items()}
        self.assertNotIn('uptime', json.dumps(values))
        self.assertEqual(values['VM-401']['disks'], {'scsi0': 'store:disk'})
        self.assertTrue(all(call.args[1].startswith(('qm config ', 'qm status ', 'pvesh get ')) for call in remote.run.call_args_list))

    ##################################################################################################################################################
    # test_protected_malformed_and_transport_failureメソッド
    # VMのdisk欠落や一覧の読取り中断を合格にしない。
    ##################################################################################################################################################
    def test_protected_malformed_and_transport_failure(self):
        remote = Mock()
        remote.run.return_value = SimpleNamespace(stdout=b'name: fixture\n')
        with patch.object(collect, 'Remote', return_value=remote):
            with self.assertRaises(trial.SetupError):
                collect.protected({})['VM-401']()
            remote.run.side_effect = OSError('fixture')
            with self.assertRaises(OSError):
                collect.protected({})['pve-04-storage']()

    ##################################################################################################################################################
    # test_physical_auth_only_one_rejectionメソッド
    # 拒否、受付、通信失敗を区別し、対象ごとに二回を超えて接続しない。
    ##################################################################################################################################################
    def test_physical_auth_only_one_rejection(self):
        for code, error, expected in [(1, b'incorrect password', True), (0, b'', False), (255, b'network', None)]:
            current = Mock(hosts={'pve-04': {'password': 'current'}})
            current.base.return_value = ['ssh', 'fixture']
            previous = Mock(hosts={'pve-04': {'password': 'temporary'}})
            with patch.object(collect, 'Remote', side_effect=[current, previous]), patch('confirmation.configuration.confirmation_credentials.subprocess.run', side_effect=[SimpleNamespace(returncode=1, stderr=b'password required'), SimpleNamespace(returncode=0, stderr=b''), SimpleNamespace(returncode=code, stderr=error)]) as execute:
                answer = collect.physical_auth({}, {}, ['O13-01'])
            self.assertIs(answer['O13-01'], expected)
            self.assertEqual(execute.call_count, 3)

    ##################################################################################################################################################
    # test_smb_cleanup_on_success_failure_and_retryメソッド
    # 接続中断と解除失敗でも記録を残し、再実行で解除する。
    ##################################################################################################################################################
    def test_smb_cleanup_on_success_failure_and_retry(self):
        from confirmation.recovery import confirmation_operations
        value = {'username': 'fixture', 'password': 'synthetic', 'ip': 'fixture', 'share': 'fixture'}
        for case in ('normal', 'denied', 'unreadable', 'interrupted', 'cleanup-failure'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as folder, patch.object(confirmation_operations, 'private_json', side_effect=read):
                state = Path(folder)
                remote = Mock()
                first = OSError('fixture') if case == 'interrupted' else SimpleNamespace(stdout={'normal': b'OK', 'denied': b'DENIED'}.get(case, b'UNREADABLE'))
                second = OSError('cleanup') if case == 'cleanup-failure' else SimpleNamespace(stdout=b'')
                remote.run.side_effect = [first, second]
                with patch.object(collect, 'Remote', return_value=remote):
                    if case in ('interrupted', 'cleanup-failure'):
                        with self.assertRaises(OSError):
                            collect.smb_auth({}, value, state)
                    else:
                        self.assertIs(collect.smb_auth({}, value, state), True if case == 'normal' else False if case == 'denied' else None)
                    if case == 'cleanup-failure':
                        self.assertTrue((state / 'confirmation-compare-smb.json').exists())
                        remote.run.side_effect = None
                        remote.run.return_value = SimpleNamespace(stdout=b'')
                        collect.cleanup_smb({}, state)
                self.assertFalse((state / 'confirmation-compare-smb.json').exists())
                self.assertIn('trap cleanup EXIT', remote.run.call_args_list[0].args[1])
                self.assertIn('ro,vers=3.1.1,seal', remote.run.call_args_list[0].args[1])

    ##################################################################################################################################################
    # test_service_auth_denial_is_not_network_failureメソッド
    # 外部認証の成功と明示的拒否だけを数え、再送や転送をしない。
    ##################################################################################################################################################
    def test_service_auth_denial_is_not_network_failure(self):
        import urllib.request
        import urllib.error
        settings = {'github': {'token': 'current'}}
        temporary = {'github': {'token': 'temporary'}}
        for case in ('normal', 'accepted', 'unreadable', 'interrupted', 'rate-limit'):
            response = Mock(status=200)
            response.read.return_value = b'{}'
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            refused = urllib.error.HTTPError('https://api.github.com/user', 401, 'fixture', {}, None)
            second = response if case == 'accepted' else refused if case == 'normal' else urllib.error.HTTPError('https://api.github.com/user', 403, 'rate-limit', {}, None) if case == 'rate-limit' else OSError('fixture')
            opener = Mock()
            opener.open.side_effect = [OSError('fixture')] if case == 'interrupted' else [response, second]
            with patch.object(urllib.request, 'build_opener', return_value=opener):
                result = collect.service_auth(settings, temporary, numbers=['O13-04'])
            self.assertIs(result['O13-04'], True if case == 'normal' else False if case == 'accepted' else None)
            self.assertEqual(opener.open.call_count, 1 if case == 'interrupted' else 2)

    ##################################################################################################################################################
    # test_repository_reads_nine_hosts_and_running_image_idsメソッド
    # 取得や更新を行わず、再作成で変わるPod名も比較しない。
    ##################################################################################################################################################
    def test_repository_reads_nine_hosts_and_running_image_ids(self):
        hosts = ['pve-0' + str(i) for i in range(1, 7)] + ['ubuntu-101', 'ubuntu-201', 'ubuntu-301']
        remote = Mock(hosts=dict.fromkeys(hosts))
        remote.base.side_effect = lambda name: ['ssh', name]

        ##############################################################################################################################################
        # command 関数
        # 三つの読取り命令だけに合成した応答を返す。
        ##############################################################################################################################################
        def command(arguments, data):
            ending = data.decode().splitlines()[-1]
            value = {'git rev-parse HEAD': COMMIT, 'git remote get-url origin': 'https://github.com/test/fixture.git', 'git status --porcelain --untracked-files=normal': ''}[ending]
            return SimpleNamespace(stdout=value.encode())
        pod = {'metadata': {'namespace': 'test', 'name': 'changing'}, 'status': {'phase': 'Running', 'containerStatuses': [{'name': 'test', 'image': 'fixed', 'imageID': 'digest'}]}}
        with patch.object(collect, 'wait_workloads'), patch.object(collect, 'Remote', return_value=remote), patch.object(collect, 'command', side_effect=command) as execute, patch.object(collect, 'kubectl', return_value=SimpleNamespace(stdout=json.dumps({'items': [pod]}).encode())):
            values = {name: operation() for name, operation in collect.repository({}).items()}
        self.assertEqual(execute.call_count, 27)
        self.assertNotIn('changing', json.dumps(values))
        self.assertEqual(values['pods'][0]['imageID'], 'digest')


######################################################################################################################################################
# EntryTestsクラス
# 公開入口から記録、比較、鍵削除へ実際につながることを確かめる。
######################################################################################################################################################
class EntryTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_before_after_cleanup_uses_shared_implementationメソッド
    # 構築前にはcontrollerを要求せず、構築後は通常の結果へ統合する。
    ##################################################################################################################################################
    def test_before_after_cleanup_uses_shared_implementation(self):
        from core import automation_runtime
        from confirmation.recovery import confirmation_operations; from confirmation.recovery import confirmation_restore; from confirmation.external import confirmation_screen
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            store = home / 'protected-records'
            store.mkdir()
            lock = SimpleNamespace(LOCK_EX=1, LOCK_NB=2, flock=lambda *args: None)
            with patch.dict(sys.modules, {'fcntl': lock}), patch.object(Path, 'home', return_value=home), patch.object(trial, 'directory', return_value=store), patch.object(automation_runtime, 'load_settings', return_value={}), patch.object(automation_runtime, 'require_controller') as controller, patch.object(automation_runtime, 'command', return_value=SimpleNamespace(stdout=COMMIT.encode())), patch.object(suite, 'identity', return_value={'tools': 'fixture'}), patch.object(collect, 'protected', return_value={'vm': lambda: {'disk': 'same'}}), patch.object(common, 'private_json', side_effect=read), patch.object(confirmation_operations, 'private_json', side_effect=read), patch.object(suite, 'run_group') as group:
                base = ['confirmation-test', '--group', 'cluster', '--phase', '作り直し後', '--comparison', 'protected', '--comparison-run', RUN, '--comparison-store', str(store)]
                with patch.object(sys, 'argv', base + ['--comparison-mode', 'before', '--output', str(home / 'before.json')]):
                    self.assertEqual(suite.main(), 0)
                controller.assert_not_called()
                with patch.object(sys, 'argv', base + ['--comparison-mode', 'after', '--output', str(home / 'after.json')]):
                    suite.main()
                answer = read(home / 'after.json')
                self.assertEqual(answer['items']['H02-01']['status'], 'OK')
                self.assertFalse(answer['cleanup'])
                group.assert_not_called()
                with patch.object(confirmation_operations, 'exclusive'), patch.object(confirmation_restore, 'cleanup'), patch.object(sys, 'argv', ['confirmation-test', '--cleanup', '--comparison-store', str(store), '--output', str(home / 'cleanup.json')]):
                    suite.main()
                self.assertTrue(read(home / 'cleanup.json')['cleanup'])
                self.assertFalse(list(store.glob('*.key.json')))

    ##################################################################################################################################################
    # test_expiration_exact_boundaries_and_unreadableメソッド
    # 残り三十分と七日は許可し、その外側や欠落を拒否する。
    ##################################################################################################################################################
    def test_expiration_exact_boundaries_and_unreadable(self):
        from datetime import datetime, timedelta, timezone
        from validate.confirmation.run.test_confirmation_repository_permissions import access
        from confirmation.external import confirmation_external as external
        now = datetime(2026, 12, 29, tzinfo=timezone.utc)
        clock = Mock()
        clock.now.return_value = now
        clock.fromisoformat.side_effect = datetime.fromisoformat
        with patch.object(external, 'datetime', clock):
            for seconds in (1800, 172800, 604800):
                external.validate_access({**access(), 'expires_at': (now + timedelta(seconds=seconds)).isoformat()})
            for seconds in (1799, 604801):
                with self.assertRaises(trial.SetupError):
                    external.validate_access({**access(), 'expires_at': (now + timedelta(seconds=seconds)).isoformat()})
            for value in ({}, {'expires_at': 'unreadable'}, {'expires_at': (now + timedelta(days=1)).isoformat()}):
                with self.assertRaises((trial.SetupError, ValueError, KeyError)):
                    external.validate_access(value)


if __name__ == '__main__':
    unittest.main()
