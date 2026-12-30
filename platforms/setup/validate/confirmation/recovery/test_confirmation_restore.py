######################################################################################################################################################
# ファイル   : test_confirmation_restore.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""隔離復元の途中失敗、所有権の不一致、後片付けの再開を確かめる。"""
import contextlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.recovery import confirmation_restore as trial


######################################################################################################################################################
# RestoreTrialTestsクラス
# 本番へ復元せず、今回の隔離先と鍵だけを消すことを検査する。
######################################################################################################################################################
class RestoreTrialTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_restore_success_and_failure_clean_namespace_pv_keys_and_mountメソッド
    # 復元失敗でも今回のPVと鍵を片付け、元の失敗を合格へ変えない。
    ##################################################################################################################################################
    def test_restore_success_and_failure_clean_namespace_pv_keys_and_mount(self):
        for failed in (False, True):
            with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
                state = Path(directory)
                (state / 'cluster-uid').write_text('test-new')
                objects, calls = {}, []
                run = '20261228T000000Z-12345678'

                ######################################################################################################################################
                # connection 関数
                # 今回のnamespaceを作成して消す応答だけを模擬する。
                ######################################################################################################################################
                def connection(*args, **kwargs):
                    calls.append(args)
                    if args[0] == 'create':
                        value = json.loads(kwargs['data'])
                        self.assertEqual(value['metadata']['labels']['pod-security.kubernetes.io/enforce'], 'baseline')
                        value['metadata']['uid'] = 'test-namespace-uid'
                        objects['namespace'] = value
                    if args[:2] == ('delete', 'namespace'):
                        objects.pop('namespace')
                    if args[:2] == ('get', 'namespace'):
                        value = objects.get('namespace')
                        return SimpleNamespace(stdout=json.dumps(value).encode() if value else b'')
                    if args[:2] == ('get', 'pv'):
                        return SimpleNamespace(stdout=b'{"metadata":{"uid":"test-pv-uid"}}')
                    return SimpleNamespace(stdout=b'')

                ######################################################################################################################################
                # resource 関数
                # 隔離PVCとPVの所属を返す。
                ######################################################################################################################################
                def resource(kind, name=None, namespace=None):
                    if kind == 'pvc':
                        return {'items': [{'metadata': {'uid': 'test-claim', 'annotations': {'linux-setup-run': run}}, 'spec': {'volumeName': 'test-pv'}}]}
                    if kind == 'pv':
                        return {'metadata': {'uid': 'test-pv-uid'}, 'spec': {'claimRef': {'namespace': 'linux-restore-' + run.lower(), 'uid': 'test-claim'}}}
                    return objects[kind]

                ######################################################################################################################################
                # recovered 関数
                # 保存先に既知の復旧鍵だけを作る。
                ######################################################################################################################################
                def recovered(*args):
                    keys = state / 'recovered-keys/test-old/backup-keys'
                    (keys / 'keyring').mkdir(parents=True)
                    (keys / 'recipient.gpg').write_bytes(b'test-public')
                    (keys / 'recovery-key.gpg').write_bytes(b'test-encrypted')
                    return Mock(folder=state / 'test-old', read=Mock(side_effect=[json.dumps({'cluster_uid': 'test-old', 'full': True, 'backup_complete': True}), '{}']))

                stack.enter_context(patch.object(trial, 'kubectl', side_effect=connection))
                stack.enter_context(patch.object(trial, 'resource', side_effect=resource))
                stack.enter_context(patch.object(trial, 'private_json', side_effect=lambda path: json.loads(path.read_text())))
                stack.enter_context(patch.object(trial, 'recovered_store', side_effect=recovered))
                stack.enter_context(patch.object(trial, 'compatible_rebuild'))
                stack.enter_context(patch('backup.degraded.source_plan', return_value={'cluster_uid': 'test-old', 'full': True, 'backup_complete': True}))
                verify = stack.enter_context(patch.object(trial, 'verify_source_apps', side_effect=RuntimeError('test-failure') if failed else None))
                close = stack.enter_context(patch.object(trial, 'close_recovery_keyrings'))
                unmount = stack.enter_context(patch.object(trial, 'unmount_store'))
                if failed:
                    with self.assertRaises(RuntimeError):
                        trial.exercise({}, state, 'test-old', run)
                else:
                    self.assertTrue(trial.exercise({}, state, 'test-old', run))
                verify.assert_called_once()
                close.assert_called_once()
                unmount.assert_called_once()
                self.assertNotIn('namespace', objects)
                self.assertFalse((state / 'recovered-keys/test-old').exists())
                self.assertFalse((state / 'confirmation-restore-cleanup.json').exists())
                self.assertTrue(any(call[:2] == ('patch', 'pv') for call in calls))
                self.assertTrue(any(call[:2] == ('wait', '--for=delete') for call in calls))

    ##################################################################################################################################################
    # test_foreign_namespace_stays_and_other_cleanup_still_runsメソッド
    # 別の所有者の資源は消さず、鍵とmountの後片付けを止めない。
    ##################################################################################################################################################
    def test_foreign_namespace_stays_and_other_cleanup_still_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / 'cluster-uid').write_text('test-new')
            journal = state / 'confirmation-restore-cleanup.json'
            journal.write_text(json.dumps({'run': '20261228T000000Z-12345678', 'source': 'test-old', 'namespace': 'linux-restore-20261228t000000z-12345678', 'cluster': 'test-new', 'owner': 'test-own'}))
            with patch.object(trial, 'private_json', side_effect=lambda path: json.loads(path.read_text())), patch.object(trial, 'kubectl', return_value=SimpleNamespace(stdout=b'{"metadata":{"annotations":{"confirmation-owner":"test-other"}}}')) as kube, patch.object(trial, 'close_recovery_keyrings'), patch.object(trial, 'unmount_store') as unmount:
                with self.assertRaises(trial.SetupError):
                    trial.cleanup({}, state)
                self.assertTrue(journal.exists())
                self.assertFalse(any(call.args[0] in ('delete', 'patch') for call in kube.call_args_list))
                unmount.assert_called_once()

    ##################################################################################################################################################
    # test_foreign_local_file_is_not_deletedメソッド
    # 鍵の保存先に混ざった別ファイルを消さない。
    ##################################################################################################################################################
    def test_foreign_local_file_is_not_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            other = state / 'recovered-keys/test-old/test-other'
            other.parent.mkdir(parents=True)
            other.write_bytes(b'test')
            with self.assertRaises(trial.SetupError):
                trial.local_keys(state, 'test-old')
            self.assertTrue(other.exists())


if __name__ == '__main__':
    unittest.main()
