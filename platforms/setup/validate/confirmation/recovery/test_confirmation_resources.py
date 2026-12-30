######################################################################################################################################################
# ファイル   : test_confirmation_resources.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""資源の入替と整理を、本物の処理と一時ファイルで確かめる。"""
import io
import contextlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from game.minecraft import minecraft_resources as resources


######################################################################################################################################################
# ResourceTestsクラス
# 通常worldと別世代を保護し、失敗時の再開を確かめる。
######################################################################################################################################################
class ResourceTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_refresh_observes_stopped_data_and_restores_hooks_on_failureメソッド
    # 通常データが変われば復帰を阻止し、試験の観測点は例外時も解除する。
    ##################################################################################################################################################
    def test_refresh_observes_stopped_data_and_restores_hooks_on_failure(self):
        from confirmation.game import confirmation_game_operations as trial
        for changed in (False, True):
            with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
                state = Path(directory)
                original_reset, original_digest = resources.reset_script, resources.digest
                seen = []

                ######################################################################################################################################
                # operation 関数
                # 本体と同じ順序で入替と内容の照合を呼ぶ。
                ######################################################################################################################################
                def operation(settings, state, refresh=False):
                    self.assertTrue(refresh)
                    for name in resources.SERVERS:
                        resources.digest(name)
                    for name in resources.SERVERS:
                        resources.reset_script(name, '20261228T000000Z-12345678', 'a' * 64, 'prepare')
                        resources.digest(name)
                    seen.append('resumed')

                stack.enter_context(patch.object(resources, 'run', side_effect=operation))
                unmount = stack.enter_context(patch.object(trial, 'unmount_store'))
                stack.enter_context(patch.object(resources, 'shell', return_value=Mock(stdout=('a' * 64).encode())))
                stack.enter_context(patch.object(trial, 'ordinary_world', side_effect=['b' * 64, ('c' if changed else 'b') * 64, 'b' * 64, 'b' * 64]))
                if changed:
                    with self.assertRaises(resources.SetupError):
                        trial.refresh({}, state, '作り直し前')
                    self.assertEqual(seen, [])
                else:
                    self.assertTrue(trial.refresh({}, state, '作り直し前'))
                    self.assertEqual(seen, ['resumed'])
                self.assertIs(resources.reset_script, original_reset)
                self.assertIs(resources.digest, original_digest)
                unmount.assert_called_once()
                with self.assertRaises(resources.SetupError):
                    trial.refresh({}, state, '画面とゲーム')

    ##################################################################################################################################################
    # test_world_comparison_excludes_only_resource_dataメソッド
    # 実ファイルの資源変更は除き、通常worldと別worldの変更は検出する。
    ##################################################################################################################################################
    def test_world_comparison_excludes_only_resource_data(self):
        from confirmation.game import confirmation_game_operations as trial
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            normal = root / 'world/region'
            resource = root / 'world/dimensions/minecraft/resource'
            nether = root / 'world_nether'
            for folder in (normal, resource, nether):
                folder.mkdir(parents=True)
                (folder / 'test').write_bytes(b'test-before')
            path = (root / 'world/dimensions/minecraft').as_posix()
            bash = r'C:\Program Files\Git\bin\bash.exe' if os.name == 'nt' else shutil.which('bash')

            ##########################################################################################################################################
            # execute 関数
            # 許可された一時領域だけを実際のbashで読む。
            ##########################################################################################################################################
            def execute(script):
                return subprocess.run([bash, '-c', script], capture_output=True, check=True, timeout=30)

            with patch.object(resources, 'base', return_value=path), patch.object(resources, 'shell', side_effect=execute):
                before = trial.ordinary_world('minecraft-server1')
                (resource / 'test').write_bytes(b'test-resource-after')
                self.assertEqual(trial.ordinary_world('minecraft-server1'), before)
                (nether / 'test').write_bytes(b'test-normal-after')
                self.assertNotEqual(trial.ordinary_world('minecraft-server1'), before)

    ##################################################################################################################################################
    # test_baseline_archives_both_servers_and_rejects_changed_dataメソッド
    # 基準保存の途中で内容が変われば完了を残さず再開記録を保持する。
    ##################################################################################################################################################
    def test_baseline_archives_both_servers_and_rejects_changed_data(self):
        for changed in (False, True):
            with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
                state = Path(directory)
                store = Mock(folder=state)
                store.passphrase.return_value = b'fixture'
                store.export.return_value = store.written.get.return_value = {'digest': 'test'}
                quiet = Mock()
                stack.enter_context(patch.object(resources, 'open_store', return_value=store))
                stack.enter_context(patch.object(resources, 'Quiesce', return_value=quiet))
                stack.enter_context(patch.object(resources, 'existing', return_value=True))
                stack.enter_context(patch.object(resources, 'kubectl'))
                for name in ('verify_volumes', 'stop', 'maintenance_pod'):
                    stack.enter_context(patch.object(resources.minecraft, name))
                stack.enter_context(patch.object(resources, 'digest', side_effect=['a' * 64, ('b' if changed else 'a') * 64, 'c' * 64, 'c' * 64]))
                if changed:
                    with self.assertRaises(resources.SetupError):
                        resources.run({}, state)
                    self.assertFalse((state / 'resource-baseline.json').exists())
                    self.assertTrue((state / 'resources-pending.json').exists())
                    quiet.resume.assert_not_called()
                else:
                    resources.run({}, state)
                    saved = json.loads((state / 'resource-baseline.json').read_text())
                    self.assertEqual(set(saved['digests']), set(resources.SERVERS))
                    self.assertEqual([call.args[1] for call in store.export.call_args_list], ['resources-minecraft-server1', 'resources-minecraft-server2', 'resource-catalogue'])
                    for call in store.export.call_args_list[:2]:
                        self.assertEqual(tuple(call.args[2][-3:]), resources.DIMENSIONS)
                    self.assertFalse((state / 'resources-pending.json').exists())
                    quiet.resume.assert_called_once()
                    stack.enter_context(patch.object(resources, 'confirm'))
                    stack.enter_context(patch.object(resources, 'run_backup', return_value='fixture'))
                    stack.enter_context(patch('confirmation.game.confirmation_game_operations.resource_observation'))
                    execute = stack.enter_context(patch.object(resources, 'shell'))
                    for field in ('run', 'digests', 'records'):
                        altered = dict(saved)
                        altered[field] = 'other'
                        (state / 'resource-baseline.json').write_text(json.dumps(altered))
                        with self.assertRaises(resources.SetupError):
                            resources.run({}, state, refresh=True)
                        store.restore.assert_not_called()
                    (state / 'resource-baseline.json').write_text(json.dumps(saved))
                    original = ['e' * 64, 'f' * 64]
                    resources.digest.side_effect = original
                    store.restore.side_effect = [None, resources.SetupError('second')]
                    with self.assertRaises(resources.SetupError):
                        resources.run({}, state, refresh=True)
                    execute.assert_not_called()
                    self.assertEqual(store.verified_records, saved['records'])
                    self.assertEqual(store.verified_run, saved['run'])
                    store.restore.side_effect = None
                    resources.digest.side_effect = original + ['a' * 64, 'd' * 64]
                    with self.assertRaises(resources.SetupError):
                        resources.run({}, state, refresh=True)
                    self.assertEqual(sum('PHASE=rollback' in call.args[0] for call in execute.call_args_list), 2)
                    self.assertEqual(json.loads((state / 'resources-pending.json').read_bytes())['complete'], [])
                    execute.reset_mock()
                    pending = state / 'resources-pending.json'
                    rolled_back = json.loads(pending.read_bytes())
                    rolled_back['complete'] = [resources.SERVERS[0]]
                    pending.write_text(json.dumps(rolled_back))
                    resources.digest.side_effect = ['9' * 64]
                    with self.assertRaisesRegex(resources.SetupError, 'resource-before'):
                        resources.run({}, state, refresh=True)
                    execute.assert_not_called()
                    rolled_back['switching'] = resources.SERVERS[0]
                    pending.write_text(json.dumps(rolled_back))
                    resources.digest.side_effect = original + ['a' * 64, 'c' * 64]
                    quiet.resume.side_effect = [KeyboardInterrupt(), None]
                    with self.assertRaises(KeyboardInterrupt):
                        resources.run({}, state, refresh=True)
                    self.assertEqual(execute.call_count, 3)
                    self.assertIn('PHASE=rollback', execute.call_args_list[0].args[0])
                    self.assertTrue(json.loads(pending.read_bytes())['resuming'])
                    resources.minecraft.stop.reset_mock()
                    resources.digest.side_effect = AssertionError('live data')
                    with patch.object(resources, 'private_write', side_effect=OSError()), self.assertRaises(OSError):
                        resources.run({}, state, refresh=True)
                    work = state / 'operations' / json.loads(pending.read_bytes())['run']
                    (work / 'resumed').write_text('complete')
                    quiet.resume.reset_mock()
                    with patch.object(resources.minecraft, 'verify_runtime') as verify:
                        resources.run({}, state, refresh=True)
                        verify.assert_called_once()
                    quiet.resume.assert_not_called()
                    resources.minecraft.stop.assert_not_called()
                    self.assertEqual(execute.call_count, 3)
                    self.assertFalse(pending.exists())

    ##################################################################################################################################################
    # test_reset_resume_and_cleanup_preserve_ordinary_worldメソッド
    # 中断相当の再実行と整理後にも通常worldと別世代を残す。
    ##################################################################################################################################################
    def test_reset_resume_and_cleanup_preserve_ordinary_world(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base = root / 'world/dimensions/minecraft'
            base.mkdir(parents=True)
            normal = root / 'world/region'
            normal.mkdir()
            (normal / 'test.mca').write_bytes(b'test-ordinary-world')
            other = base / '.resource-before-other'
            other.mkdir()
            (other / 'test').write_bytes(b'test-other')
            for name in resources.DIMENSIONS:
                (base / name).mkdir()
                (base / name / 'test.mca').write_bytes(b'test-before')
            data = io.BytesIO()
            with tarfile.open(fileobj=data, mode='w') as archive:
                for name in resources.DIMENSIONS:
                    info = tarfile.TarInfo(name + '/test.mca')
                    info.size = len(b'test-baseline')
                    archive.addfile(info, io.BytesIO(b'test-baseline'))
            location = base.as_posix()
            if os.name == 'nt':
                location = '/' + location[0].lower() + location[2:]
            bash = shutil.which('bash')
            if os.name == 'nt':
                bash = r'C:\Program Files\Git\bin\bash.exe'
            run = '20261228T000000Z-12345678'
            with patch.object(resources, 'base', return_value=location):
                expected = subprocess.run([bash, '-c', 'umask 077; mkdir checked && tar --numeric-owner --acls --xattrs -xpf - -C checked && ' + resources.RESOURCE_INVENTORY.replace('cd /volume', 'cd checked')], cwd=root, input=data.getvalue(), capture_output=True, check=True).stdout.decode().strip()
                for _ in range(2):
                    for phase in ('prepare', 'switch'):
                        script = resources.reset_script('minecraft-server1', run, expected, phase)
                        result = subprocess.run([bash, '-c', script], input=data.getvalue(), capture_output=True, timeout=30)
                        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
                for name in resources.DIMENSIONS:
                    self.assertEqual((base / name / 'test.mca').read_bytes(), b'test-baseline')
                    self.assertEqual((base / ('.resource-before-' + run) / name / 'test.mca').read_bytes(), b'test-before')
                unexpected = base / ('.resource-before-' + run) / 'test-unexpected'
                unexpected.write_bytes(b'test')
                clean = resources.cleanup_script('minecraft-server1', run)
                result = subprocess.run([bash, '-c', clean], capture_output=True, timeout=30)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(unexpected.exists())
                unexpected.unlink()
                for _ in range(2):
                    result = subprocess.run([bash, '-c', clean], capture_output=True, timeout=30)
                    self.assertEqual(result.returncode, 0)
                self.assertFalse((base / ('.resource-before-' + run)).exists())
                self.assertFalse((base / ('.resource-next-' + run)).exists())
            self.assertEqual((normal / 'test.mca').read_bytes(), b'test-ordinary-world')
            self.assertEqual((other / 'test').read_bytes(), b'test-other')

    ##################################################################################################################################################
    # test_baseline_generationメソッド
    # 未認証の退避を再利用せず、保守の排他を同じ識別子で再開する。
    ##################################################################################################################################################
    def test_baseline_generation(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            state = Path(folder)
            first, second = '20261228T000000Z-12345678', '20261228T000100Z-12345678'
            stack.enter_context(patch.object(resources, 'new_run', side_effect=[first, second]))
            store = Mock(folder=state)
            store.passphrase.return_value = b'fixture'
            store.export.return_value = store.written.get.return_value = {'digest': 'test'}
            stack.enter_context(patch.object(resources, 'open_store', return_value=store))
            quiet = stack.enter_context(patch.object(resources, 'Quiesce'))
            stack.enter_context(patch.object(resources, 'existing', return_value=True))
            stack.enter_context(patch.object(resources, 'kubectl'))
            for name in ('verify_volumes', 'stop', 'maintenance_pod'):
                stack.enter_context(patch.object(resources.minecraft, name))
            stack.enter_context(patch.object(resources, 'digest', side_effect=['a' * 64, KeyboardInterrupt(), *['a' * 64] * 4]))
            with self.assertRaises(KeyboardInterrupt):
                resources.run({}, state)
            resources.run({}, state)
            self.assertEqual([call.args[0] for call in store.export.call_args_list], [first, second, second, second])
            self.assertEqual([call.args[2] for call in quiet.call_args_list], [first, first])
            self.assertEqual(json.loads((state / 'resource-baseline.json').read_bytes())['run'], second)
            self.assertTrue((state / 'operations' / second / 'resources-complete.json').is_file())


if __name__ == '__main__':
    unittest.main()
