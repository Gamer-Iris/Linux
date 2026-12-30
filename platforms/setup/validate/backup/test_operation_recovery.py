######################################################################################################################################################
# ファイル   : test_operation_recovery.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import contextlib
import io
from itertools import product
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backup import backup_cleanup as cleanup
from backup import backup_volumes as volumes
from game.minecraft import minecraft_resources as resources
from backup import restore_applications as restore
from security.ssh_keys import SetupError

RUN = '20270102T000000Z-12345678'


######################################################################################################################################################
# RestoreTestsクラス
# 対話承認、対象同一性、書き手の不在を復元・削除の前提にすることを確認する。
######################################################################################################################################################
class RestoreTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_deletion_requires_exact_interactive_confirmationメソッド
    # 対話端末で対象を含む完全一致の確認文を入力した場合だけ削除を許可する。
    ##################################################################################################################################################
    def test_deletion_requires_exact_interactive_confirmation(self):
        for interactive, answer, accepted in ((False, 'DELETE fixture', False), (True, 'yes', False), (True, 'DELETE other', False), (True, 'DELETE fixture', True)):
            with patch.object(cleanup.sys.stdin, 'isatty', return_value=interactive), patch('builtins.input', return_value=answer):
                if accepted:
                    cleanup.confirm('synthetic target', 'DELETE fixture')
                else:
                    with self.assertRaises(SetupError):
                        cleanup.confirm('synthetic target', 'DELETE fixture')

    ##################################################################################################################################################
    # itemメソッド
    # UID・volumeHandle・内容digestを備えた試験PVC情報を作る。
    ##################################################################################################################################################
    def item(self):
        return {'namespace': 'navidrome', 'name': 'navidrome-data-pvc', 'uid': 'claim', 'pv_uid': 'volume', 'handle': 'handle', 'key': 'pvc-navidrome', 'restore_size': '1Gi', 'content_sha256': 'a' * 64}

    ##################################################################################################################################################
    # test_live_restore_refuses_changed_volume_before_writingメソッド
    # 復元先PVCの同一性が失われたら書き込みPodも転送も始めない。
    ##################################################################################################################################################
    def test_live_restore_refuses_changed_volume_before_writing(self):
        store = Mock()
        with patch.object(volumes, 'check_identity', side_effect=SetupError('synthetic')), patch.object(volumes, 'pod') as pod, self.assertRaises(SetupError):
            restore.restore_volume(store, RUN, RUN, self.item())
        pod.assert_not_called()
        store.restore.assert_not_called()

    ##################################################################################################################################################
    # test_live_restore_refuses_other_writerメソッド
    # 同じPVCを使う別Podがある場合、復元を開始しないことを確かめる。
    ##################################################################################################################################################
    def test_live_restore_refuses_other_writer(self):
        store = Mock()
        pods = {'items': [{'metadata': {'name': 'foreign'}, 'spec': {'volumes': [{'persistentVolumeClaim': {'claimName': 'navidrome-data-pvc'}}]}}]}
        with patch.object(volumes, 'check_identity'), patch.object(restore.apps, 'resource', return_value=pods), patch.object(volumes, 'pod') as pod, self.assertRaises(SetupError):
            restore.restore_volume(store, RUN, RUN, self.item())
        pod.assert_not_called()
        store.restore.assert_not_called()

    ##################################################################################################################################################
    # test_failed_live_content_check_never_releases_writerメソッド
    # 復元後の内容不一致では書き込みPodを解放せず、mount確認付きで転送する。
    ##################################################################################################################################################
    def test_failed_live_content_check_never_releases_writer(self):
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(volumes, 'check_identity'))
            stack.enter_context(patch.object(restore.apps, 'resource', return_value={'items': []}))
            stack.enter_context(patch.object(volumes, 'pod'))
            stack.enter_context(patch.object(volumes, 'content_digest', return_value='b' * 64))
            release = stack.enter_context(patch.object(volumes, 'release'))
            store = Mock(verified_records={'pvc-navidrome': {'plaintext_bytes': 1024}})
            with self.assertRaises(SetupError):
                restore.restore_volume(store, RUN, RUN, self.item())
            release.assert_not_called()
            self.assertIn('mountpoint -q /volume', store.restore.call_args.args[-1][-1])

    ##################################################################################################################################################
    # test_recover_work_podメソッド
    # 復元と権限変更の中断後に同じPodとPVCだけを待機前に回収する。
    ##################################################################################################################################################
    def test_recover_work_pod(self):
        from core import operations_runtime as runtime
        from game.minecraft import minecraft_initial
        failures = ('recorded', 'legacy', 'response', 'pvc', 'save', 'absent', 'prepare')
        for purpose, failure in product(('restore', 'settings'), failures):
            with self.subTest(purpose=purpose, failure=failure), tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
                work = Path(directory)
                quiet = runtime.Quiesce({}, work, RUN, purpose, namespaces=('minecraft',))
                quiet.saved = dict(run=RUN, purpose=purpose, workloads=[])
                write = runtime.private_write
                write(quiet.record, json.dumps(quiet.saved))
                inject = failure
                submitted = []
                pods = []
                deleted = []
                claims = {name: 'uid-' + name for name in minecraft_initial.PVCS}

                ######################################################################################################################################
                # command 関数
                # 作成応答を返し、削除時にAPIのUID条件を照合する。
                ######################################################################################################################################
                def command(*args, data=None):
                    if 'create' in args:
                        submitted.append(data)
                        obj = json.loads(data)
                        pending = json.loads(quiet.record.read_text())['work_pod']
                        self.assertIsNone(pending['uid'])
                        self.assertEqual(pending['run'], RUN)
                        self.assertEqual(pending['purpose'], obj['metadata']['annotations']['linux-setup-purpose'])
                        self.assertEqual(pending['mark'], obj['metadata']['annotations']['linux-setup-work-id'])
                        self.assertEqual(pending['claims']['minecraft-server1-pvc'], claims['minecraft-server1-pvc'])
                        if inject == 'absent':
                            raise SetupError(inject)
                        obj['metadata']['uid'] = 'created'
                        obj['spec']['nodeName'] = 'worker'
                        if purpose == 'restore':
                            obj['spec']['volumes'][0]['persistentVolumeClaim'].pop('readOnly', None)
                            obj['spec']['containers'][0]['volumeMounts'][0].pop('readOnly', None)
                        pods.append(obj)
                        if inject == 'response':
                            raise SetupError(inject)
                        return types.SimpleNamespace(stdout=json.dumps(obj))
                    if 'get' in args:
                        return types.SimpleNamespace(stdout=json.dumps(pods[0]) if pods else b'')
                    if 'delete' in args:
                        self.assertIn('--raw', args)
                        self.assertEqual(json.loads(data)['preconditions']['uid'], 'created')
                        self.assertEqual(json.loads(quiet.record.read_text())['work_pod']['uid'], 'created')
                        if inject == 'delete':
                            raise SetupError(inject)
                        deleted.append(pods.pop())
                    if '--for=condition=Ready' in args and purpose == 'restore':
                        raise SetupError('interrupt')

                ######################################################################################################################################
                # resource 関数
                # 存在中のPodと接続先PVCのUIDを返す。
                ######################################################################################################################################
                def resource(kind, name=None, namespace=None):
                    if kind == 'pods':
                        return {'items': pods}
                    self.assertEqual(kind, 'pvc')
                    if inject == 'pvc' and pods:
                        raise SetupError(inject)
                    return {'metadata': {'uid': claims[name]}}

                ######################################################################################################################################
                # save 関数
                # 作成前か作成後の保守記録の保存を中断する。
                ######################################################################################################################################
                def save(path, data):
                    if inject == 'prepare' or (inject == 'save' and pods):
                        raise SetupError(inject)
                    write(path, data)
                stack.enter_context(patch.object(runtime, 'private_write', side_effect=save))
                for module in (runtime, volumes, minecraft_initial):
                    stack.enter_context(patch.object(module, 'kubectl', side_effect=command))
                stack.enter_context(patch.object(runtime, 'resource', side_effect=resource))
                stack.enter_context(patch.object(restore.apps, 'resource', side_effect=resource))
                stack.enter_context(patch.object(volumes, 'check_identity'))
                sleep = stack.enter_context(patch.object(runtime.time, 'sleep'))
                recorded = failure in ('recorded', 'legacy')
                with self.assertRaisesRegex(SetupError, 'interrupt' if recorded else failure):
                    if purpose == 'restore':
                        item = dict(self.item(), namespace='minecraft', name='minecraft-server1-pvc', uid=claims['minecraft-server1-pvc'])
                        restore.mount_volume(item, RUN, owner=quiet)
                    else:
                        import hashlib
                        from maintenance import configuration_changes as config
                        baseline = work / 'current-settings.yml'
                        settings = {'safety': {'protected_hosts': []}}
                        baseline.write_text(json.dumps(settings))
                        (work / 'apps-ready').touch()
                        plan = dict(run=RUN, sha256=hashlib.sha256(baseline.read_bytes()).hexdigest(), complete=['backup'])
                        (work / 'settings-pending.json').write_text(json.dumps(plan))
                        stack.enter_context(patch.object(config.apps, 'SETTINGS', baseline))
                        stack.enter_context(patch.object(config, 'changes', return_value=['applications.minecraft.operators.0']))
                        stack.enter_context(patch.object(config, 'configure_diagnostics'))
                        stack.enter_context(patch.object(config, 'Quiesce', return_value=quiet))
                        stack.enter_context(patch.object(quiet, 'acquire'))
                        stack.enter_context(patch.object(minecraft_initial, 'verify_volumes'))
                        stack.enter_context(patch.object(minecraft_initial, 'configure_players', side_effect=SetupError('interrupt')))
                        config.apply(settings, work)
                inject = None
                quiet.saved = json.loads(quiet.record.read_text())
                if failure == 'prepare':
                    self.assertFalse(submitted)
                    self.assertNotIn('work_pod', quiet.saved)
                    continue
                saved = quiet.saved['work_pod']
                self.assertEqual(saved['uid'], 'created' if recorded else None)
                if failure == 'absent':
                    quiet.stop()
                    self.assertFalse(deleted)
                    self.assertNotIn('work_pod', json.loads(quiet.record.read_text()))
                    late = json.loads(submitted[0])
                    late['metadata']['uid'] = 'late'
                    pods.append(late)
                    with patch.object(runtime.time, 'sleep') as blocked, self.assertRaisesRegex(SetupError, 'PVC'):
                        quiet.stop()
                    self.assertEqual(120, blocked.call_count)
                    self.assertFalse(deleted)
                    self.assertIs(pods.pop(), late)
                    quiet.create_work_pod(json.loads(submitted[0]))
                    self.assertNotEqual(saved['mark'], quiet.saved['work_pod']['mark'])
                    recorded = True
                metadata = pods[0]['metadata']
                annotations = metadata['annotations']
                changes = [(annotations, 'linux-setup-run'), (annotations, 'linux-setup-purpose'), (claims, 'minecraft-server1-pvc')]
                if recorded:
                    changes.append((metadata, 'uid'))
                if failure == 'legacy':
                    del saved['mark'], saved['spec'], annotations['linux-setup-work-id']
                    write(quiet.record, json.dumps(quiet.saved))
                else:
                    container = pods[0]['spec']['containers'][0]
                    changes.extend([(annotations, 'linux-setup-work-id'), (container, 'image'), (container['volumeMounts'][0], 'mountPath')])
                for target, key in changes:
                    with patch.dict(target, {key: 'other'}), self.assertRaises(SetupError):
                        quiet.stop()
                    self.assertFalse(deleted)
                    self.assertEqual(quiet.saved, json.loads(quiet.record.read_text()))
                if not recorded:
                    with patch.dict(metadata, uid='foreign', annotations=dict(annotations, **{'linux-setup-work-id': 'other'})), self.assertRaises(SetupError):
                        quiet.stop()
                    self.assertFalse(deleted)
                    self.assertIsNone(quiet.saved['work_pod']['uid'])
                    inject = 'delete'
                    with self.assertRaisesRegex(SetupError, 'delete'):
                        quiet.stop()
                    inject = None
                    quiet.saved = json.loads(quiet.record.read_text())
                    with patch.dict(metadata, uid='replaced'), self.assertRaises(SetupError):
                        quiet.stop()
                    self.assertFalse(deleted)
                quiet.stop()
                sleep.assert_not_called()
                self.assertEqual(len(deleted), 1)
                self.assertNotIn('work_pod', json.loads(quiet.record.read_text()))
                pods.extend(deleted)
                with self.assertRaises(SetupError):
                    quiet.stop()
                self.assertEqual(len(deleted), 1)
                self.assertEqual(len(pods), 1)

    ##################################################################################################################################################
    # test_writing_helper_requires_matching_confirmed_claimメソッド
    # 承認したPVC名とUIDが一致しなければ書き込みPodを作れないことを確かめる。
    ##################################################################################################################################################
    def test_writing_helper_requires_matching_confirmed_claim(self):
        for approved in (None, {'namespace': 'navidrome', 'name': 'other-pvc'}):
            with patch.object(volumes, 'kubectl') as command, self.assertRaises(SetupError):
                volumes.pod('navidrome', 'navidrome-data-pvc', RUN, writable=True, approved_item=approved)
            command.assert_not_called()
        with patch.object(volumes, 'check_identity', side_effect=SetupError('different')), patch.object(volumes, 'kubectl') as command, self.assertRaises(SetupError):
            volumes.pod('navidrome', 'navidrome-data-pvc', RUN, writable=True, approved_item=self.item())
        command.assert_not_called()

    ##################################################################################################################################################
    # test_cleanup_recovers_after_namespace_was_already_removedメソッド
    # namespace削除後の再実行で不要なVM破棄やPV変更をせず完了できる。
    ##################################################################################################################################################
    def test_cleanup_recovers_after_namespace_was_already_removed(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state = Path(temp)
            (state / 'cluster-uid').write_text('fixture')
            folder = state / 'operations' / RUN
            folder.mkdir(parents=True)
            (folder / 'cleanup.json').write_text(json.dumps({'run': RUN, 'cluster_uid': 'fixture', 'namespace_uid': 'namespace', 'claims': 1, 'volumes': [['pv-fixture', 'pv-uid']]}))
            commands = stack.enter_context(patch.object(cleanup, 'kubectl', return_value=types.SimpleNamespace(stdout=b'')))
            remote = Mock()
            remote.run.return_value.stdout = b'absent'
            stack.enter_context(patch.object(cleanup, 'Remote', return_value=remote))
            stack.enter_context(patch.object(cleanup, 'confirm'))
            cleanup.restore_check({}, state, RUN)
            self.assertTrue((folder / 'cleanup-complete').exists())
            self.assertFalse(any('qm destroy' in call.args[1] for call in remote.run.call_args_list))
            self.assertFalse(any(call.args[0] == 'patch' for call in commands.call_args_list))

    ##################################################################################################################################################
    # test_cleanup_refuses_recreated_namespaceメソッド
    # 同名でもUIDが違うnamespaceは削除確認へ進まず拒否する。
    ##################################################################################################################################################
    def test_cleanup_refuses_recreated_namespace(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state = Path(temp)
            (state / 'cluster-uid').write_text('fixture')
            folder = state / 'operations' / RUN
            folder.mkdir(parents=True)
            (folder / 'cleanup.json').write_text(json.dumps({'run': RUN, 'cluster_uid': 'fixture', 'namespace_uid': 'original', 'claims': 1, 'volumes': []}))
            commands = stack.enter_context(patch.object(cleanup, 'kubectl', return_value=types.SimpleNamespace(stdout=b'{"metadata":{"uid":"changed"}}')))
            confirm = stack.enter_context(patch.object(cleanup, 'confirm'))
            with self.assertRaises(SetupError):
                cleanup.restore_check({}, state, RUN)
            confirm.assert_not_called()
            self.assertEqual(1, commands.call_count)


######################################################################################################################################################
# ResourceTestsクラス
# 資源ワールドの退避と更新が通常ワールドや未知ファイルを巻き込まないことを確認する。
######################################################################################################################################################
class ResourceTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_cleanup_only_completed_retained_paths_and_refuses_unknown_contentメソッド
    # 既知の退避・展開領域だけを削除し、未知の内容があれば全て残して止める。
    ##################################################################################################################################################
    def test_cleanup_only_completed_retained_paths_and_refuses_unknown_content(self):
        bash = shutil.which('bash') or r'C:\Program Files\Git\bin\bash.exe'
        for foreign in (False, True):
            with self.subTest(foreign=foreign), tempfile.TemporaryDirectory(prefix='.resource-clean-', dir=Path.cwd()) as temp:
                root = Path(temp)
                self.assertTrue(root.resolve().is_relative_to(Path.cwd().resolve()))
                before, stage = root / ('.resource-before-' + RUN), root / ('.resource-next-' + RUN)
                for folder in (before, stage, root / 'overworld'):
                    folder.mkdir()
                (before / 'resource').mkdir()
                (stage / '.extracted').touch()
                if foreign:
                    (stage / 'unknown').touch()
                posix = root.as_posix()
                if os.name == 'nt':
                    posix = '/' + posix[0].lower() + posix[2:]
                with patch.object(resources, 'base', return_value=posix):
                    script = resources.cleanup_script('minecraft-server1', RUN)
                result = subprocess.run([bash, '-c', script], capture_output=True, timeout=15)
                self.assertEqual(24 if foreign else 0, result.returncode, result.stderr.decode(errors='replace'))
                self.assertEqual(foreign, before.exists())
                self.assertEqual(foreign, stage.exists())
                self.assertTrue((root / 'overworld').is_dir())

    ##################################################################################################################################################
    # test_wrong_server_and_run_are_refusedメソッド
    # 対象外サーバー名や領域外へ出る実行IDを拒否することを確かめる。
    ##################################################################################################################################################
    def test_wrong_server_and_run_are_refused(self):
        for name in ('minecraft-proxy', '../server1', '/tmp'):
            with self.assertRaises(SetupError):
                resources.base(name)
        with self.assertRaises(SetupError):
            resources.reset_script('minecraft-server1', '../outside', 'a' * 64, 'prepare')

    ##################################################################################################################################################
    # test_incomplete_resource_set_is_not_resetメソッド
    # 全資源次元がそろっていなければ更新へ進まないことを確かめる。
    ##################################################################################################################################################
    def test_incomplete_resource_set_is_not_reset(self):
        with patch.object(resources, 'shell', return_value=types.SimpleNamespace(stdout=b'resource\n')) as commands, self.assertRaises(SetupError):
            resources.existing('minecraft-server1')
        self.assertEqual(1, commands.call_count)

    ##################################################################################################################################################
    # test_reset_resumes_each_interrupted_rename_and_keeps_ordinary_worldメソッド
    # 各rename直後の中断から再開し、旧資源の退避と通常ワールドを保つことを確かめる。
    ##################################################################################################################################################
    def test_reset_resumes_each_interrupted_rename_and_keeps_ordinary_world(self):
        bash = shutil.which('bash') or r'C:\Program Files\Git\bin\bash.exe'
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode='w') as output:
            for name in resources.DIMENSIONS:
                directory = tarfile.TarInfo(name)
                directory.type = tarfile.DIRTYPE
                directory.mode = 0o755
                output.addfile(directory)
                content = b'synthetic-baseline'
                file = tarfile.TarInfo(name + '/region.dat')
                file.size = len(content)
                output.addfile(file, io.BytesIO(content))
        with tempfile.TemporaryDirectory() as folder:
            measure = 'umask 077; tar --numeric-owner --acls --xattrs -xpf - && ' + resources.RESOURCE_INVENTORY.replace('cd /volume', 'cd .')
            expected = subprocess.run([bash, '-c', measure], cwd=folder, input=archive.getvalue(), capture_output=True, check=True).stdout.decode().strip()
        for interruption in (0, 1, 2, 3, 4, 5, 6):
            with self.subTest(interruption=interruption), tempfile.TemporaryDirectory(prefix='.resources-fixture-', dir=Path.cwd()) as temp:
                root = Path(temp)
                for name in (*resources.DIMENSIONS, 'overworld'):
                    (root / name).mkdir()
                    (root / name / 'region.dat').write_bytes(b'synthetic-current')
                posix = root.as_posix()
                if os.name == 'nt':
                    posix = '/' + posix[0].lower() + posix[2:]
                with patch.object(resources, 'base', return_value=posix):
                    prepare = resources.reset_script('minecraft-server1', RUN, expected, 'prepare')
                    script = resources.reset_script('minecraft-server1', RUN, expected, 'switch')
                subprocess.run([bash, '-c', prepare], input=archive.getvalue(), capture_output=True, check=True, timeout=15)
                if not interruption:
                    bad = subprocess.run([bash, '-c', script.replace(expected, 'a' * 64)], capture_output=True, timeout=15)
                    self.assertNotEqual(bad.returncode, 0)
                    for name in resources.DIMENSIONS:
                        self.assertEqual(b'synthetic-current', (root / name / 'region.dat').read_bytes())
                trap = f'''count=0
mv() {{ command mv "$@"; count=$((count+1)); if [ "$count" = {interruption} ]; then exit 97; fi; }}
'''
                result = subprocess.run([bash, '-c', trap + script], input=archive.getvalue(), capture_output=True, timeout=15)
                self.assertEqual(97 if interruption else 0, result.returncode, result.stderr.decode(errors='replace'))
                if interruption:
                    for name in resources.DIMENSIONS:
                        self.assertEqual(b'synthetic-current', (root / name / 'region.dat').read_bytes())
                    result = subprocess.run([bash, '-c', script], input=archive.getvalue(), capture_output=True, timeout=15)
                    self.assertEqual(0, result.returncode, result.stderr.decode(errors='replace'))
                self.assertEqual(b'synthetic-current', (root / 'overworld/region.dat').read_bytes())
                for name in resources.DIMENSIONS:
                    self.assertEqual(b'synthetic-baseline', (root / name / 'region.dat').read_bytes())
                    self.assertEqual(b'synthetic-current', (root / ('.resource-before-' + RUN) / name / 'region.dat').read_bytes())


if __name__ == '__main__':
    unittest.main()
