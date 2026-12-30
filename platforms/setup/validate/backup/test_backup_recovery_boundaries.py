######################################################################################################################################################
# ファイル   : test_backup_recovery_boundaries.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Behavior and failure tests for backup and recovery boundaries; all remote interfaces are mocked."""
import contextlib
import copy
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backup import backup_operations as backup
from backup import backup_store as storage
from backup import backup_cleanup as cleanup
from backup import backup_virtual_machines as machines
from backup import backup_volumes as volumes
from core import operations_runtime as runtime
from core import operation_lock
from game.minecraft import resource_datapack as datapack
from backup import restore_applications as restore
from maintenance import configuration_changes as config
from game.minecraft import minecraft_resources as resources
from game.minecraft import minecraft_initial as minecraft
from maintenance import update_operations as updates
from maintenance import sync_repository
import operations
from core.automation_runtime import require_no_maintenance
from security.ssh_keys import SetupError
from validate.backup.test_backup import settings; from validate.backup.test_backup import RUN
from validate.maintenance import test_update_operations


######################################################################################################################################################
# StoreTestsクラス
# 共有全体や別クラスタの領域を変更しないことを確認する。
######################################################################################################################################################
class StoreTests(unittest.TestCase):
    ##################################################################################################################################################
    # mount_fixtureメソッド
    # 一時mountと安全なCIFS情報を作り、OS操作・空き容量を模擬する。
    ##################################################################################################################################################
    def mount_fixture(self, directory, stack):
        mount = Path(directory).resolve() / 'mount'
        mount.mkdir()
        stack.enter_context(patch.object(storage, 'MOUNT', mount))
        stack.enter_context(patch.object(storage.os, 'getuid', return_value=1000, create=True))
        stack.enter_context(patch.object(storage.os, 'getgid', return_value=1000, create=True))
        value = settings()
        row = {
            'source': '//' + value['backup']['smb_server'] + '/' + value['backup']['smb_share'],
            'fstype': 'cifs', 'target': str(mount), 'options': 'vers=3.1.1,seal,nosuid,nodev,noexec,soft,nodfs,nounix,cache=none,echo_interval=5,uid=1000,gid=1000,forceuid,forcegid,file_mode=0600,dir_mode=0700'
        }
        call = stack.enter_context(patch.object(storage, 'command', return_value=types.SimpleNamespace(returncode=0, stdout=json.dumps({'filesystems':[row]}).encode())))
        privileged = stack.enter_context(patch.object(storage, 'privileged'))
        stack.enter_context(patch.object(storage.shutil, 'disk_usage', return_value=types.SimpleNamespace(free=1000 * 1024**3)))
        return mount, value, row, call, privileged

    ##################################################################################################################################################
    # test_cleanup_below_limitメソッド
    # 空き不足時も所有と鍵の照合後だけ整理を許す。
    ##################################################################################################################################################
    def test_cleanup_below_limit(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            state = Path(directory)
            _, value, _, _, _ = self.mount_fixture(directory, stack)
            (state / 'cluster-uid').write_text('current')
            folder = storage.mount_store(value, 'current')
            storage.shutil.disk_usage.return_value.free = value['backup']['minimum_free_gib'] * 1024 ** 3 - 1
            with self.assertRaises(SetupError):
                backup.open_store(value, state)
            with self.assertRaises(SetupError):
                backup.open_store(value, state, cleanup=True)
            self.assertFalse((folder / 'recovery').exists())
            (folder / 'recovery').mkdir()
            local = state / 'backup-keys'
            for key in ('recipient.gpg', 'recovery-key.gpg'):
                (local / key).write_bytes(b'fixture')
                (folder / 'recovery' / key).write_bytes(b'foreign')
            with patch.object(storage.os, 'urandom', return_value=b'fixture'), patch.object(storage, 'command', return_value=Mock(stdout=b'fixture')):
                with self.assertRaisesRegex(SetupError, '外部の復号鍵'):
                    storage.Store(value, state, folder).initialize_key(cleanup=True)
            with patch.object(storage.Store, 'initialize_key') as keys:
                store = backup.open_store(value, state, cleanup=True)
                keys.assert_called_once_with(cleanup=True)
                self.assertTrue(store.read_only)
                with self.assertRaises(SetupError):
                    store.export(RUN, 'settings', [])
                (folder / 'owner.json').write_text('{}')
                with self.assertRaises(SetupError):
                    cleanup.prune(value, state)
                self.assertEqual(keys.call_count, 1)

    ##################################################################################################################################################
    # test_prune_residueメソッド
    # 転送断の残りは復帰と承認を待ち、管理外を残して再整理する。
    ##################################################################################################################################################
    def test_prune_residue(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            state = Path(directory)
            _, value, _, _, _ = self.mount_fixture(directory, stack)
            (state / 'cluster-uid').write_text('current')
            folder = storage.mount_store(value, 'current')
            store = storage.Store(value, state, folder)
            stack.enter_context(patch.object(cleanup, 'open_store', return_value=store))
            confirm = stack.enter_context(patch.object(cleanup, 'confirm'))
            marker = state / 'operations' / RUN / 'backup-incomplete.json'
            marker.parent.mkdir(parents=True)
            failed = dict(run=RUN, cluster_uid='current', incomplete=True, backup_complete=False)
            marker.write_text(json.dumps(failed))
            target = store.target(RUN, 'database')
            partial = target.with_suffix('.gpg.123.partial')
            partial.write_bytes(b'fixture')
            target.write_bytes(b'fixture')
            foreign = target.with_name('unmanaged.gpg')
            foreign.write_bytes(b'fixture')
            storage.register_artifacts(folder, [partial])
            pending = state / 'backup-pending.json'
            pending.write_text(json.dumps(failed))
            cleanup.prune(value, state)
            confirm.assert_not_called()
            self.assertTrue(partial.exists())
            pending.unlink()
            confirm.side_effect = SetupError('cancel')
            with self.assertRaises(SetupError):
                cleanup.prune(value, state)
            self.assertTrue(partial.exists())
            confirm.side_effect = lambda *_: partial.write_bytes(b'changed size')
            with self.assertRaises(SetupError):
                cleanup.prune(value, state)
            self.assertTrue(target.exists())
            confirm.side_effect = None
            target.unlink()
            cleanup.prune(value, state)
            self.assertFalse(partial.exists())
            self.assertTrue(foreign.exists())
            self.assertNotIn(RUN + '/' + partial.name, cleanup.creation_record(folder)['paths'])
            self.assertEqual(confirm.call_args.args[1], 'DELETE INCOMPLETE')

    ##################################################################################################################################################
    # test_prune_full_under_limitメソッド
    # 空き不足時も検証と承認を経て切戻し対象外の全退避だけを消す。
    ##################################################################################################################################################
    def test_prune_full_under_limit(self):
        from backup.offline_recovery import components, manifest_tag
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            state = Path(directory)
            _, value, _, _, _ = self.mount_fixture(directory, stack)
            (state / 'cluster-uid').write_text('current')
            folder = storage.mount_store(value, 'current')
            storage.shutil.disk_usage.return_value.free = 1
            runs = ['2027010' + str(index) + 'T000000Z-abcdef12' for index in range(1, 4)]
            plans = {}
            for run in runs:
                plan = dict(
                    run=run, cluster_uid='current', backup_complete=True, full=True, settings_sha256='hash',
                    volumes=[dict(key='pvc-test')], complete_volumes=['pvc-test'], vms=[dict(vmid=i) for i in (101, 201, 301)]
                )
                plan['records'] = {key: dict(plaintext_sha256='hash') for key in components(plan)}
                plan['authentication'] = manifest_tag(storage.Store(value, state, folder).passphrase(), plan)
                plans[run] = json.dumps(plan)
                path = folder / run / 'catalogue.gpg'
                path.parent.mkdir()
                path.write_bytes(b'fixture')
                storage.register_artifacts(folder, [path])
            value['backup']['keep_weekly'] = 1
            (state / 'upgrade-complete.json').write_text(json.dumps(dict(run=RUN, backup=runs[0], complete=True, rollback_until=time.time() + 3600)))
            stack.enter_context(patch.object(storage.Store, 'initialize_key'))
            stack.enter_context(patch.object(storage.Store, 'read', side_effect=lambda run, name: plans[run]))
            remote = stack.enter_context(patch.object(cleanup, 'Remote'))
            confirm = stack.enter_context(patch.object(cleanup, 'confirm', side_effect=SetupError('cancel')))
            with self.assertRaises(SetupError):
                cleanup.prune(value, state)
            remote.assert_not_called()
            self.assertTrue(all((folder / run).exists() for run in runs))
            confirm.side_effect = None
            cleanup.prune(value, state)
            self.assertEqual([run for run in runs if (folder / run).exists()], [runs[0], runs[2]])
            remote.return_value.run.assert_called_once()

    ##################################################################################################################################################
    # test_rollback_windowメソッド
    # 更新ごとの期限を守り、未完了の設定を残す。
    ##################################################################################################################################################
    def test_rollback_window(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / 'cluster-uid').write_text('current')
            pending = state / 'upgrade-pending.json'
            pending.write_text(json.dumps(dict(run=RUN)))
            folder = state / 'upgrades' / RUN
            folder.mkdir(parents=True)
            copy_path = folder / 'before-settings.yml'
            copy_path.write_bytes(b'fixture')
            plan = dict(
                run=RUN, cluster_uid='current', phase='complete', backup='before', rollback_until=200,
                complete=['verify-before', 'verify-after'], before_settings=storage.checksum(copy_path)
            )
            (folder / 'complete.json').write_text(json.dumps(plan))
            for instant, active, retain in ((300, True, True), (200, False, True), (201, False, False)):
                if not active:
                    pending.unlink(missing_ok=True)
                protected = set()
                with patch('time.time', return_value=instant):
                    cleanup.protect_upgrades(settings(), state, protected)
                self.assertEqual('before' in protected, retain)
                self.assertEqual(copy_path.exists(), active)

    ##################################################################################################################################################
    # test_old_copiesメソッド
    # 検査済みの全退避より古く保護外の控えだけを承認後に整理する。
    ##################################################################################################################################################
    def test_old_copies(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            state = Path(directory)
            value = settings()
            value['backup']['keep_weekly'] = 1
            (state / 'cluster-uid').write_text('current')
            folder = state / 'upgrades' / RUN
            jars = folder / 'before-jars'
            jars.mkdir(parents=True)
            (jars / 'sample.jar').write_bytes(b'fixture')
            from backup.backup_retired import listed_files
            update = dict(copies={'before-jars': listed_files(jars)})
            (folder / 'complete.json').write_text('{}')
            os.utime(folder / 'complete.json', (10, 10))
            store = Mock(folder=state / 'current')
            catalogue = dict(full=True, run=RUN)
            store.read.return_value = json.dumps(catalogue)
            stack.enter_context(patch('backup.offline_recovery.authenticate'))
            remote = stack.enter_context(patch.object(runtime, 'Remote')).return_value
            remote.hosts = {'ubuntu-201': dict(user='fixture')}
            confirm = stack.enter_context(patch.object(cleanup, 'confirm'))
            for index in range(3):
                with patch.object(sync_repository.time, 'time', return_value=100 + index):
                    sync_repository.remember_copy(state, 'ubuntu-201', 'linux-sync Linux-before-sync-0000000' + str(index) + ' ' + str(index) * 40 + ' ' + 'a' * 64)
            unchecked = next(state.glob('sync-copies/*/Linux-before-sync-00000000.json'))
            raw = unchecked.read_bytes()
            without = json.loads(raw)
            del without['history_checked']
            unchecked.write_text(json.dumps(without))
            protected = {'1' * 40}
            sync_repository.prune_copies(value, state, protected, 300)
            confirm.assert_not_called()
            unchecked.write_bytes(raw)
            expired = [(folder, update)]
            cleanup.prune_copies(value, state, store, protected, expired)
            confirm.assert_not_called()
            mark = dict(run=RUN, source_hash=hashlib.sha256(json.dumps(catalogue, sort_keys=True).encode()).hexdigest())
            (state / 'restore-verified.json').write_text(json.dumps(mark))
            confirm.side_effect = SetupError('cancel')
            with self.assertRaises(SetupError):
                cleanup.prune_copies(value, state, store, protected, expired)
            remote.run.assert_not_called()
            self.assertTrue(jars.exists())
            confirm.side_effect = None
            cleanup.prune_copies(value, state, store, protected, expired)
            remote.run.assert_called_once()
            script = remote.run.call_args.args[1]
            self.assertIn('COPY=Linux-before-sync-00000000', script)
            self.assertLess(script.index('sha256sum'), script.index('rm -rf'))
            self.assertEqual(len(list(state.glob('sync-copies/*/*.json'))), 2)
            self.assertFalse(jars.exists())
            self.assertTrue((folder / 'complete.json').is_file())

    ##################################################################################################################################################
    # test_old_mountメソッド
    # 専用の読取接続でのみ旧UIDを読み、書込可能な接続を拒否する。
    ##################################################################################################################################################
    def test_old_mount(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            mount, value, row, call, privileged = self.mount_fixture(folder, stack)
            source = mount.with_name(mount.name + '-source')
            original = source / 'linux-production' / 'old'
            original.mkdir(parents=True)
            (original / 'owner.json').write_text(json.dumps({'purpose': 'linux-production-backup', 'cluster_uid': 'old'}))
            for option in ('rw', 'rw,ro', 'ro'):
                response = dict(row, target=str(source), options=row['options'] + ',' + option)
                call.return_value.stdout = json.dumps({'filesystems': [response]}).encode()
                if option == 'ro':
                    self.assertEqual(storage.mount_store(value, 'old', read_only=True), original)
                else:
                    with self.assertRaises(SetupError):
                        storage.mount_store(value, 'old', read_only=True)
                self.assertIn(str(source), call.call_args.args[0])
            self.assertFalse(list(mount.iterdir()))
            call.side_effect = [types.SimpleNamespace(returncode=1), call.return_value]
            with patch.object(Path, 'iterdir', return_value=iter(())), patch.object(storage, 'private_write'):
                self.assertEqual(storage.mount_store(value, 'old', read_only=True), original)
            request = privileged.call_args.args[1]
            self.assertEqual(request[-1], str(source))
            self.assertTrue({'ro', 'nosharesock', 'seal'} <= set(request[4].split(',')))

    ##################################################################################################################################################
    # test_mount_touches_only_dedicated_cluster_folderメソッド
    # クラスタ専用領域だけを作り、共有の既存ファイルと領域外パスを保護する。
    ##################################################################################################################################################
    def test_mount_touches_only_dedicated_cluster_folder(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            mount, value, _, _, privileged = self.mount_fixture(temp, stack)
            other = mount / 'unrelated-existing-backup'
            other.write_bytes(b'existing-untouched')
            first = storage.mount_store(value, 'cluster-one')
            second = storage.mount_store(value, 'cluster-two')
            self.assertNotEqual(first, second)
            self.assertEqual(b'existing-untouched', other.read_bytes())
            self.assertEqual({'unrelated-existing-backup','linux-production'}, {p.name for p in mount.iterdir()})
            self.assertFalse(any('install' in call.args[1] and '-d' in call.args[1] for call in privileged.call_args_list))
            for uid in ('../outside', '/outside', 'x/../../outside'):
                with self.assertRaises(SetupError): storage.mount_store(value, uid)
            self.assertEqual(b'existing-untouched', other.read_bytes())

    ##################################################################################################################################################
    # test_existing_foreign_owner_and_insecure_mount_refused_before_writesメソッド
    # 所有記録の不一致やSMB暗号化なしを、新規領域作成より先に拒否する。
    ##################################################################################################################################################
    def test_existing_foreign_owner_and_insecure_mount_refused_before_writes(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            mount, value, row, call, _ = self.mount_fixture(temp, stack)
            folder = storage.mount_store(value, 'cluster-one')
            (folder / 'owner.json').write_text('{"purpose":"foreign"}')
            with self.assertRaises(SetupError): storage.mount_store(value, 'cluster-one')
            row['options'] = row['options'].replace('seal,','')
            call.return_value.stdout = json.dumps({'filesystems':[row]}).encode()
            with self.assertRaises(SetupError): storage.mount_store(value, 'cluster-two')
            self.assertFalse((mount / 'linux-production/cluster-two').exists())

    ##################################################################################################################################################
    # test_old_cluster_is_read_only_even_with_missing_generationメソッド
    # 旧クラスタの読み取り専用Storeは世代作成・鍵初期化・書き込みを拒否する。
    ##################################################################################################################################################
    def test_old_cluster_is_read_only_even_with_missing_generation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / 'external'
            folder.mkdir()
            store = storage.Store(settings(), root / 'local', folder, read_only=True)
            with self.assertRaises(SetupError): store.export(RUN, 'fixture', ['never-execute'])
            with self.assertRaises(SetupError): store.target(RUN, 'fixture')
            with self.assertRaises(SetupError): store.initialize_key()
            self.assertEqual([], list(folder.iterdir()))

    ##################################################################################################################################################
    # test_unmount_failure_is_not_accepted_for_rebootメソッド
    # mountが残れば再起動準備を失敗にし、別の共有はumountしないことを確かめる。
    ##################################################################################################################################################
    def test_unmount_failure_is_not_accepted_for_reboot(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            _, value, row, call, privileged = self.mount_fixture(temp, stack)
            with self.assertRaises(SetupError): storage.unmount_store(value)
            self.assertIn('umount', privileged.call_args.args[1])
            row['source'] = '//different/other'
            call.return_value.stdout = json.dumps({'filesystems':[row]}).encode()
            privileged.reset_mock()
            with self.assertRaises(SetupError): storage.unmount_store(value)
            privileged.assert_not_called()

    ##################################################################################################################################################
    # test_automatic_pruning_requires_explicit_trueメソッド
    # 自動削除の明示設定がなければ保存先を開く前に止めることを確かめる。
    ##################################################################################################################################################
    def test_automatic_pruning_requires_explicit_true(self):
        with patch.object(cleanup, 'open_store') as opened, self.assertRaises(SetupError):
            cleanup.prune(settings(), Path('unused'), automatic=True)
        opened.assert_not_called()

    ##################################################################################################################################################
    # test_dedicated_folder_symlink_is_refused_before_any_writeメソッド
    # 専用領域がsymlinkならファイル作成前に拒否することを確かめる。
    ##################################################################################################################################################
    def test_dedicated_folder_symlink_is_refused_before_any_write(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            mount, value, _, _, _ = self.mount_fixture(temp, stack)
            original = Path.is_symlink
            with patch.object(Path, 'is_symlink', lambda path: path == mount / 'linux-production' or original(path)):
                with self.assertRaises(SetupError): storage.mount_store(value, 'fixture')
            self.assertFalse((mount / 'linux-production').exists())

    ##################################################################################################################################################
    # test_music_is_checked_read_only_and_excluded_from_backup_inventoryメソッド
    # 音楽共有は読み取り専用を検証して退避対象から外し、書込可能なら拒否する。
    ##################################################################################################################################################
    def test_music_is_checked_read_only_and_excluded_from_backup_inventory(self):
        value=settings();value['smb']={'ip':'192.168.11.61','share':'Music'}
        claims=[('minecraft',name+'-pvc') for name in ('minecraft-proxy','minecraft-server1','minecraft-server2')]
        claims += [('navidrome','navidrome-data-pvc'),('navidrome','navidrome-music-pvc'),('mariadb-phpmyadmin','mariadb-phpmyadmin-pvc')]
        readonly = True

        ##############################################################################################################################################
        # resource 関数
        # CephFSと音楽SMBのPVC・PVを模擬し、音楽共有の書込可否を切り替える。
        ##############################################################################################################################################
        def resource(kind,name=None,namespace=None):
            if kind=='pvc': return {'items':[{'metadata':{'name':n,'uid':n},'status':{'phase':'Bound'},'spec':{'volumeName':n,'storageClassName':'fixture','resources':{'requests':{'storage':'10Gi'}}}} for ns,n in claims if ns==namespace]}
            if kind=='storageclass': return {'provisioner':'rook-ceph.cephfs.csi.ceph.com','parameters':{'clusterID':'rook-ceph-external'}}
            if kind=='pv':
                ns=next(ns for ns,n in claims if n==name)
                driver={'driver':'rook-ceph.cephfs.csi.ceph.com','volumeAttributes':{'clusterID':'rook-ceph-external'},'volumeHandle':name}
                if name=='navidrome-music-pvc': driver={'driver':'smb.csi.k8s.io','readOnly':readonly,'volumeAttributes':{'source':'//192.168.11.61/Music'}}
                return {'metadata':{'uid':name+'-pv'},'spec':{'claimRef':{'namespace':ns,'name':name,'uid':name},'csi':driver}}
            raise AssertionError('Unexpected resource type')
        with patch.object(volumes,'resource',side_effect=resource):
            result=volumes.inventory(value)
            self.assertEqual(5,len(result))
            self.assertNotIn('navidrome-music-pvc',{item['name'] for item in result})
            readonly=False
            with self.assertRaises(SetupError): volumes.inventory(value)


######################################################################################################################################################
# RecoveryTestsクラス
# 中断後の後始末と、再開してよい操作の範囲を確認する。
######################################################################################################################################################
class RecoveryTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_backup_helper_cleanup_checks_owner_readonly_and_uid_preconditionメソッド
    # 退避Podの実行ID・読取専用・UIDを確認してから削除することを確かめる。
    ##################################################################################################################################################
    def test_backup_helper_cleanup_checks_owner_readonly_and_uid_precondition(self):
        value={
            'metadata':{'uid':'helper-uid','annotations':{'linux-setup-purpose':'backup-volume','linux-setup-run':RUN}},
            'spec':{
                'volumes':[{'persistentVolumeClaim':{'claimName':'fixture','readOnly':True}}],
                'containers':[{'image':volumes.IMAGE,'volumeMounts':[{'name':'volume','readOnly':True}]}]
            }
        }
        for changed in ('none','run','writable'):
            current=copy.deepcopy(value)
            if changed=='run': current['metadata']['annotations']['linux-setup-run']='foreign'
            if changed=='writable': current['spec']['volumes'][0]['persistentVolumeClaim']['readOnly']=False
            with patch.object(volumes,'kubectl',return_value=types.SimpleNamespace(stdout=json.dumps(current).encode())) as command:
                if changed=='none':
                    volumes.release_readonly('navidrome',RUN)
                    deletion=next(call for call in command.call_args_list if call.args[0]=='delete')
                    self.assertEqual({'uid':'helper-uid'},json.loads(deletion.kwargs['data'])['preconditions'])
                else:
                    with self.assertRaises(SetupError): volumes.release_readonly('navidrome',RUN)
                    self.assertEqual(1,command.call_count)

    ##################################################################################################################################################
    # test_operation_unmounts_even_when_early_recovery_failsメソッド
    # 運用開始直後の復帰失敗でも外部共有のumountを試みることを確かめる。
    ##################################################################################################################################################
    def test_operation_unmounts_even_when_early_recovery_fails(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(operations.Path,'home',return_value=Path(temp)))
            stack.enter_context(patch.object(operations.sys,'argv',['operations.py','backup']))
            stack.enter_context(patch.dict(sys.modules,{'fcntl':types.SimpleNamespace()}))
            stack.enter_context(patch.object(operations,'load_settings',return_value=settings()))
            stack.enter_context(patch('core.transient_settings.consume'))
            stack.enter_context(patch.object(operations,'require_controller'))
            stack.enter_context(patch.object(operations,'configure_diagnostics'))
            stack.enter_context(patch.object(operation_lock,'acquire'))
            stack.enter_context(patch.object(operations,'execute_locked',side_effect=SetupError('synthetic-recovery-failure')))
            stack.enter_context(patch.object(storage,'close_recovery_keyrings'))
            unmount=stack.enter_context(patch.object(storage,'unmount_store'))
            with self.assertRaises(SetupError): operations.main()
            unmount.assert_called_once()

    ##################################################################################################################################################
    # test_one_failed_readiness_does_not_leave_other_apps_or_sync_pausedメソッド
    # 一つの起動確認が失敗しても他のアプリと同期の復帰を試み、再試行で完了できる。
    ##################################################################################################################################################
    def test_one_failed_readiness_does_not_leave_other_apps_or_sync_paused(self):
        with tempfile.TemporaryDirectory() as temp:
            quiet=runtime.Quiesce(settings(),Path(temp),RUN)
            quiet.saved={
                'applications':{'navidrome':{'uid':'app','automated':{'selfHeal':True}}},
                'crons':[{'name':'fixture','namespace':'navidrome','uid':'cron','suspend':False}],
                'workloads':[{'kind':'deployments','namespace':'navidrome','name':name,'uid':name,'replicas':1} for name in ('one','two')]
            }

            ##########################################################################################################################################
            # command 関数
            # 特定workloadの起動確認だけを失敗させ、他の復帰操作は成功させる。
            ##########################################################################################################################################
            def command(*args):
                if 'rollout' in args and 'deployments/one' in args: raise SetupError('synthetic-readiness-failure')
                return types.SimpleNamespace(stdout=b'')
            with patch.object(quiet,'check_uid'), patch.object(runtime,'kubectl',side_effect=command) as calls, patch.object(runtime,'patch_resource') as patches:
                with self.assertRaises(SetupError): quiet.resume()
                self.assertEqual(2,len([c for c in calls.call_args_list if 'scale' in c.args]))
                self.assertEqual(2,patches.call_count)
                self.assertFalse((Path(temp)/'resumed').exists())
                calls.side_effect=lambda *args: types.SimpleNamespace(stdout=b'')
                quiet.resume()
                self.assertTrue((Path(temp)/'resumed').exists())

    ##################################################################################################################################################
    # test_forced_process_exit_recovers_from_disk_without_memory_stateメソッド
    # 子プロセス強制終了後、ディスク記録だけで一度復帰し、不完全な退避は完了にしない。
    ##################################################################################################################################################
    def test_forced_process_exit_recovers_from_disk_without_memory_state(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            work = state / 'operations' / RUN / 'group-database'
            work.mkdir(parents=True)
            # 記録の永続化後に子プロセスを止めてから再開する。
            code = "import json,os,pathlib,sys; p=pathlib.Path(sys.argv[1]); (p/'backup-pending.json').write_text(json.dumps({'run':sys.argv[2],'cluster_uid':'fixture'})); q=p/'operations'/sys.argv[2]/'group-database'/'quiesce.json'; q.write_text(json.dumps({'purpose':'backup','run':sys.argv[2],'cluster_uid':'fixture','workloads':[]})); os._exit(137)"
            result = subprocess.run([sys.executable, '-c', code, str(state), RUN], capture_output=True, timeout=15)
            self.assertNotEqual(0, result.returncode)
            quiet = Mock()
            quiet.resume.side_effect = lambda: (work / 'resumed').write_text('complete')
            with patch.object(backup, 'Quiesce', return_value=quiet), patch.object(backup, 'resource', return_value={'metadata':{'uid':'fixture'}}):
                backup.recover_backup(settings(), state)
                quiet.resume.assert_called_once()
                backup.recover_backup(settings(), state)
                quiet.resume.assert_called_once()
            self.assertFalse((state / 'backup-pending.json').exists())
            self.assertTrue((work.parent / 'backup-incomplete.json').exists())
            self.assertFalse((work.parent / 'backup-complete.json').exists())

    ##################################################################################################################################################
    # test_recovery_never_resumes_data_changing_maintenanceメソッド
    # 復元・認証変更・資源更新・設定変更を読み取り退避の復帰として再開しない。
    ##################################################################################################################################################
    def test_recovery_never_resumes_data_changing_maintenance(self):
        for purpose in ('restore','credentials','resources','settings'):
            with self.subTest(purpose=purpose), tempfile.TemporaryDirectory() as temp:
                state=Path(temp);work=state/'operations'/RUN
                work.mkdir(parents=True)
                (state/'backup-pending.json').write_text(json.dumps({'run':RUN}))
                (work/'quiesce.json').write_text(json.dumps({'purpose':purpose,'run':RUN}))
                with patch.object(backup,'Quiesce') as quiet, self.assertRaises(SetupError): backup.recover_backup(settings(),state)
                quiet.assert_not_called()

    ##################################################################################################################################################
    # test_reboot_waiting_releases_lock_and_does_not_block_next_backupメソッド
    # 確認待ちhostを再起動せずロックを解放し、後続バックアップが保存先へ進める。
    ##################################################################################################################################################
    def test_reboot_waiting_releases_lock_and_does_not_block_next_backup(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state, calls, _, _ = test_update_operations.UpdateTests().harness(temp,stack,reboot=('pve-04','pve-05'))
            self.assertTrue(updates.update(settings(),state,scheduled=True))
            self.assertTrue(updates.update_lock.call_args.kwargs['release'])
            require_no_maintenance(state)
            # 次のバックアップが入口を通り保存先まで進むことを確認する。
            with patch.object(backup,'open_store',side_effect=SetupError('synthetic-storage-unavailable')) as opened:
                with self.assertRaisesRegex(SetupError,'synthetic-storage-unavailable'):
                    backup.run_backup(settings(),state,settings_content=b'fixture')
            opened.assert_called_once()
            self.assertFalse(any(name in ('pve-04','pve-05') and 'systemctl reboot' in script for name,script in calls))

    ##################################################################################################################################################
    # test_managed_emptydir_drains_without_approval_but_unowned_pod_does_notメソッド
    # 所有controllerのUIDを確認できるPodだけをdrainし、未確認・所有者なしは止める。
    ##################################################################################################################################################
    def test_managed_emptydir_drains_without_approval_but_unowned_pod_does_not(self):
        for kind in ('ReplicaSet','StatefulSet','Job'):
            pod={'metadata':{'name':'fixture','namespace':'fixture','uid':'one','ownerReferences':[{'kind':kind,'controller':True,'name':'controller','uid':'controller-uid'}]},'spec':{'volumes':[{'emptyDir':{}}]}}

            ##########################################################################################################################################
            # response 関数
            # Pod一覧と、その所有controllerのUIDを模擬APIから返す。
            ##########################################################################################################################################
            def response(*args):
                data = {'items':[pod]} if args[0] == 'get' else {'metadata':{'uid':'controller-uid'}}
                return types.SimpleNamespace(stdout=json.dumps(data).encode())
            with patch.object(updates,'kubectl',side_effect=response) as call:
                self.assertTrue(updates.drain_node('ubuntu-201',{},Mock(),scheduled=True))
                self.assertIn('--delete-emptydir-data',call.call_args.args)
                self.assertNotIn('--force',call.call_args.args)
            with patch.object(updates,'kubectl',return_value=types.SimpleNamespace(stdout=json.dumps({'items':[pod]}).encode())) as call:
                self.assertFalse(updates.drain_node('ubuntu-201',{},Mock(),scheduled=True))
                self.assertFalse(any('drain' in item.args for item in call.call_args_list))
            pod['metadata'].pop('ownerReferences')
            with patch.object(updates,'kubectl',return_value=types.SimpleNamespace(stdout=json.dumps({'items':[pod]}).encode())) as call:
                self.assertFalse(updates.drain_node('ubuntu-201',{},Mock(),scheduled=True))
                self.assertFalse(any('drain' in item.args for item in call.call_args_list))


######################################################################################################################################################
# LockTestsクラス
# 運用の排他待機と、同日バックアップを省略できる条件を確認する。
######################################################################################################################################################
class LockTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_concurrent_start_waits_until_prior_operation_releasesメソッド
    # 先行操作がロックを解放するまで待ち、解放後に一度だけ取得することを確かめる。
    ##################################################################################################################################################
    def test_concurrent_start_waits_until_prior_operation_releases(self):
        gate=threading.Lock();gate.acquire(); acquired=[]

        ##############################################################################################################################################
        # flock 関数
        # threadのロックを使い、非同期のflock取得失敗と成功を再現する。
        ##############################################################################################################################################
        def flock(*_):
            if not gate.acquire(blocking=False): raise BlockingIOError()
            acquired.append(True)
        fake=types.SimpleNamespace(flock=flock,LOCK_EX=1,LOCK_NB=2)
        failures=[]

        ##############################################################################################################################################
        # target 関数
        # 別threadで排他待機を実行し、発生した例外の種類だけを収集する。
        ##############################################################################################################################################
        def target():
            try: operation_lock.acquire(object(),scheduled=True,timeout=3)
            except Exception as error: failures.append(type(error).__name__)
        with patch.dict(sys.modules,{'fcntl':fake}):
            thread=threading.Thread(target=target);thread.start()
            time.sleep(.05)
            self.assertEqual([],acquired)
            self.assertTrue(thread.is_alive())
            gate.release();thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual([],failures)
        self.assertEqual([True],acquired)
        gate.release()

    ##################################################################################################################################################
    # test_lock_deadline_has_explanatory_errorメソッド
    # 待機期限を超えた場合にrunning.lockを示すエラーになることを確かめる。
    ##################################################################################################################################################
    def test_lock_deadline_has_explanatory_error(self):
        fake=types.SimpleNamespace(flock=Mock(side_effect=BlockingIOError()),LOCK_EX=1,LOCK_NB=2)
        with patch.dict(sys.modules,{'fcntl':fake}), self.assertRaisesRegex(SetupError,'running.lock'):
            operation_lock.acquire(object(),timeout=0)

    ##################################################################################################################################################
    # test_only_completed_same_day_update_backup_is_skippedメソッド
    # 同日・同設定・完了済みの更新前バックアップがある場合だけ重複を省く。
    ##################################################################################################################################################
    def test_only_completed_same_day_update_backup_is_skipped(self):
        with tempfile.TemporaryDirectory() as temp:
            state=Path(temp);source=state/'settings.yml';source.write_bytes(b'synthetic')
            today=datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date().isoformat()
            marker={'run':RUN,'date':today,'settings_sha256':hashlib.sha256(source.read_bytes()).hexdigest()}
            (state/'update-backup.json').write_text(json.dumps(marker))
            with patch.object(updates,'SETTINGS',source):
                self.assertFalse(updates.redundant_backup(state))
                work=state/'operations'/RUN;work.mkdir(parents=True)
                (work/'backup-complete.json').write_text('{"backup_complete":true}')
                self.assertTrue(updates.redundant_backup(state))
                source.write_bytes(b'changed')
                self.assertFalse(updates.redundant_backup(state))


######################################################################################################################################################
# RestoreAndResourceTestsクラス
# 隔離復元、設定反映、資源ワールド操作が対象を取り違えないことを確認する。
######################################################################################################################################################
class RestoreAndResourceTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_initialization_waits_for_all_six_bluemap_configsメソッド
    # 全次元のBlueMap設定がそろうまで待ち、欠落が続けば時間切れになることを確かめる。
    ##################################################################################################################################################
    def test_initialization_waits_for_all_six_bluemap_configs(self):
        for ready in (True, False):
            counts=[]

            ##########################################################################################################################################
            # command 関数
            # 生成済みmap数を段階的に増やす応答と、欠落し続ける応答を作る。
            ##########################################################################################################################################
            def command(*args, **kwargs):
                if 'sh' in args:
                    counts.append(True)
                    return types.SimpleNamespace(returncode=0,stdout=b'6' if ready and len(counts)>1 else b'5')
                return types.SimpleNamespace(returncode=0,stdout=b'')
            with patch.object(minecraft,'kubectl',side_effect=command), patch.object(minecraft.time,'sleep'):
                if ready:
                    minecraft.wait_generated()
                    self.assertEqual(3,len(counts))
                else:
                    with self.assertRaises(SetupError): minecraft.wait_generated()
                    self.assertEqual(120,len(counts))

    ##################################################################################################################################################
    # test_test_vm_memory_guard_and_shutdown_after_failed_guest_checkメソッド
    # 検査VMの容量・NIC削除を確認し、空きメモリ不足やguest失敗後に停止を試みる。
    ##################################################################################################################################################
    def test_test_vm_memory_guard_and_shutdown_after_failed_guest_check(self):
        for available in (1024**2, 8*1024**2):
            calls=[]

            ##########################################################################################################################################
            # remote_call 関数
            # 検査VMのリモートPythonだけを模擬OS情報で実行し、VM操作を記録する。
            ##########################################################################################################################################
            def remote_call(node, script, read_only=False):
                self.assertEqual('pve-01',node)
                if 'record=' in script: return types.SimpleNamespace(stdout=b'present')
                if 'qm agent' in script: raise SetupError('synthetic-guest-failure')

                ######################################################################################################################################
                # output 関数
                # 復元検査用VMの設定と状態を返し、本番VMへの接続を不要にする。
                ######################################################################################################################################
                def output(argv):
                    value={'description':'linux-restore-'+RUN,'net0':'fixture'} if argv[2].endswith('/config') else {'status':'stopped'}
                    if 'MemAvailable' not in script and 'description' in value: value.pop('net0')
                    return json.dumps(value).encode()
                with patch.dict(os.environ,{'NODE':'pve-01','TARGET':'901','RUN':RUN}), patch.object(subprocess,'check_output',side_effect=output), patch.object(subprocess,'run',side_effect=lambda argv,**kwargs:calls.append(argv)), patch.object(Path,'read_text',return_value='MemAvailable: '+str(available)+' kB\n'):
                    for body in re.findall("python3 - <<'PY'\n(.*?)\nPY",script,re.S):
                        try: exec(compile(body,'synthetic-remote-check','exec'),{})
                        except AssertionError as error: raise SetupError('synthetic-insufficient-memory') from error
                if 'qm start' in script: calls.append(['start','901'])
                else: calls.append(['shutdown-check','901'])
                return types.SimpleNamespace(stdout=b'')
            remote=Mock();remote.run.side_effect=remote_call
            with self.assertRaises(SetupError): machines.restore_test(Mock(),remote,RUN,settings(),{'vmid':101,'node':'pve-01','restore_vmid':901})
            configured=next(row for row in calls if row[:2]==['qm','set'])
            self.assertEqual('2048',configured[configured.index('--memory')+1])
            self.assertEqual('1',configured[configured.index('--cores')+1])
            self.assertIn('--delete',configured)
            self.assertEqual(available >= 5*1024**2,['start','901'] in calls)
            self.assertIn(['shutdown-check','901'],calls)

    ##################################################################################################################################################
    # test_settings_finalization_resumes_only_with_matching_completionメソッド
    # 設定の最終処理は完了記録が一致するときだけ再開し、再バックアップしない。
    ##################################################################################################################################################
    def test_settings_finalization_resumes_only_with_matching_completion(self):
        import yaml
        with tempfile.TemporaryDirectory() as temp:
            state=Path(temp);content=yaml.safe_dump(settings()).encode()
            source=state/'settings.yml';source.write_bytes(content)
            (state/'current-settings.yml').write_bytes(content)
            (state/'apps-ready').write_text('{}')
            from maintenance.homepage_settings import fingerprint
            digest = fingerprint(settings())
            (state/'homepage-configuration.sha256').write_text(digest)
            plan={'run':RUN,'sha256':hashlib.sha256(content).hexdigest(),'homepage_sha256':digest,'complete':[]}
            pending=state/'settings-pending.json';pending.write_text(json.dumps(plan))
            with patch.object(config.apps,'SETTINGS',source), patch.object(config.apps,'validate_app_settings',return_value=[]), patch.object(config,'run_backup') as backup_call:
                with self.assertRaises(SetupError): config.apply(settings(),state)
                self.assertTrue(pending.exists())
                (state/'settings-complete.json').write_text(json.dumps(plan))
                config.apply(settings(),state)
                self.assertFalse(pending.exists())
                backup_call.assert_not_called()

    ##################################################################################################################################################
    # test_bootstrap_sync_pins_main_and_runs_locally_without_sshメソッド
    # mainのSHAを固定してローカル同期し、不正SHAでは実行せずSSHも使わない。
    ##################################################################################################################################################
    def test_bootstrap_sync_pins_main_and_runs_locally_without_ssh(self):
        value=settings();value['github'].update(owner='fixture',repo='Linux')
        for revision in ('a'*40,'invalid'):
            with patch.object(sync_repository,'command',return_value=types.SimpleNamespace(stdout=(revision+' refs/heads/main').encode())) as call, patch.object(sync_repository,'Connection') as ssh:
                if revision=='invalid':
                    with self.assertRaises(SetupError): sync_repository.synchronize_bootstrap(value)
                    self.assertEqual(1,call.call_count)
                else:
                    sync_repository.synchronize_bootstrap(value)
                    self.assertEqual(['python3', '/var/lib/linux-setup-baseline/runtime.py', 'track'],call.call_args_list[1].args[0])
                    self.assertIn(('COMMIT='+revision).encode(),call.call_args_list[1].kwargs['data'])
                    self.assertEqual('mv', call.call_args.args[0][0])
                ssh.assert_not_called()

    ##################################################################################################################################################
    # test_auto_prune_preserves_verified_pending_foreign_and_incompleteメソッド
    # 復元確認済み・復元途中・別クラスタ・不完全の世代を自動削除から保護する。
    ##################################################################################################################################################
    def test_auto_prune_preserves_verified_pending_foreign_and_incomplete(self):
        with tempfile.TemporaryDirectory() as temp:
            state=Path(temp);folder=state/'current';folder.mkdir()
            owner = dict(purpose='linux-production-backup', cluster_uid='current')
            (folder / 'owner.json').write_text(json.dumps(owner))
            (folder / 'created.json').write_text(json.dumps(dict(owner, creation_id=str(storage.uuid.uuid4()), paths=[])))
            runs=['2027010'+str(i)+'T000000Z-abcdef12' for i in range(1,8)]
            for run in runs:
                (folder/run).mkdir();(folder/run/'catalogue.gpg').write_bytes(b'fixture')
            (state/'cluster-uid').write_text('current')
            storage.register_artifacts(folder, [folder / run / 'catalogue.gpg' for run in runs])
            (state/'restore-verified.json').write_text(json.dumps({'run':runs[0]}))
            (state/'restore-pending.json').write_text(json.dumps({'source_run':runs[1]}))
            value=settings();value['backup'].update(auto_prune=True,keep_daily=1)
            store=Mock(folder=folder)
            store.passphrase.return_value = b'fixture'

            ##########################################################################################################################################
            # read 関数
            # 所有違いと未完了を含む日次目録を世代別に認証する。
            ##########################################################################################################################################
            def read(run, name):
                from backup.offline_recovery import components, manifest_tag
                plan = dict(
                    run=run, cluster_uid='foreign' if run == runs[2] else 'current', backup_complete=run != runs[3], full=False,
                    settings_sha256='hash', volumes=[dict(key='pvc-test')], complete_volumes=['pvc-test']
                )
                plan['records'] = {key: dict(plaintext_sha256='hash') for key in components(plan)}
                plan['authentication'] = manifest_tag(store.passphrase(), plan)
                return json.dumps(plan)
            store.read.side_effect = read
            with patch.object(cleanup,'open_store',return_value=store), patch.object(cleanup,'Remote') as remote, patch.object(cleanup,'confirm') as confirm:
                cleanup.prune(value,state,automatic=True)
                confirm.assert_not_called()
                self.assertEqual(2,remote.return_value.run.call_count)
            self.assertEqual(set(runs[:4]+runs[6:]+['owner.json', 'created.json']),{p.name for p in folder.iterdir()})

    ##################################################################################################################################################
    # test_old_uid_maps_to_new_identity_only_by_unique_namespace_and_pvcメソッド
    # 旧退避を一意な現PVCへ対応付け、名前違い・重複・容量不足を拒否する。
    ##################################################################################################################################################
    def test_old_uid_maps_to_new_identity_only_by_unique_namespace_and_pvc(self):
        source=[{'namespace':'navidrome','name':'navidrome-data-pvc','size':'10Gi','uid':'old','pv_uid':'old-pv','handle':'old-handle','storage_class':'old-class','key':'source-archive'}]
        current=[dict(source[0],uid='new',pv_uid='new-pv',handle='new-handle',storage_class='new-class')]
        mapped=restore.map_targets(source,current)
        self.assertEqual('new',mapped[0]['uid']);self.assertEqual('source-archive',mapped[0]['key'])
        for wrong in ([dict(current[0],name='other')],current*2,[dict(current[0],size='1Gi')]):
            with self.assertRaises(SetupError): restore.map_targets(source,wrong)

    ##################################################################################################################################################
    # test_resource_pack_contains_exact_three_standard_generators_and_versionメソッド
    # 資源datapackの形式・次元・生成器を照合し、起動結果の欠落を拒否する。
    ##################################################################################################################################################
    def test_resource_pack_contains_exact_three_standard_generators_and_version(self):
        files=datapack.files();meta=json.loads(files['pack.mcmeta'])['pack']
        self.assertEqual((121,121),(meta['min_format'],meta['max_format']))
        self.assertEqual(4,len(files))
        for name,typ,noise in [('resource','overworld','overworld'),('resource_nether','the_nether','nether'),('resource_the_end','the_end','end')]:
            value=json.loads(files['data/minecraft/dimension/'+name+'.json'])
            self.assertEqual('minecraft:'+typ,value['type'])
            self.assertEqual('minecraft:'+noise,value['generator']['settings'])
        good=dict.fromkeys(datapack.DEFINITIONS,True)
        datapack.health('LINUX_SETUP_DIMENSIONS:'+json.dumps(good))
        for name in good:
            with self.assertRaises(SetupError): datapack.health('LINUX_SETUP_DIMENSIONS:'+json.dumps(dict(good,**{name:False})))

    ##################################################################################################################################################
    # test_foreign_resource_datapack_never_overwrittenメソッド
    # 既存の異なるdatapackを上書きしないことを確かめる。
    ##################################################################################################################################################
    def test_foreign_resource_datapack_never_overwritten(self):
        with patch.object(minecraft,'read_file',return_value=b'foreign'), patch.object(minecraft,'write_file') as write, self.assertRaises(SetupError): datapack.install()
        write.assert_not_called()

    ##################################################################################################################################################
    # test_baseline_captures_three_dimensions_on_both_serversメソッド
    # 両サーバーの全資源次元を必須とし、保存位置をworld配下に限定する。
    ##################################################################################################################################################
    def test_baseline_captures_three_dimensions_on_both_servers(self):
        for server in resources.SERVERS:
            with patch.object(resources,'shell',return_value=types.SimpleNamespace(stdout=b'resource\nresource_nether\nresource_the_end\n')):
                self.assertTrue(resources.existing(server))
            with patch.object(resources,'shell',return_value=types.SimpleNamespace(stdout=b'resource\n')), self.assertRaises(SetupError): resources.existing(server)
            self.assertTrue(resources.base(server).endswith('/world/dimensions/minecraft'))

    ##################################################################################################################################################
    # test_restore_capacity_rejects_before_any_vm_creationメソッド
    # Ceph空き容量不足をVM作成前の照会だけで検出することを確かめる。
    ##################################################################################################################################################
    def test_restore_capacity_rejects_before_any_vm_creation(self):
        plan={'volumes':[{'size':'10Gi'}],'database':{'size':'10Gi'},'vms':[{'disk_bytes':100*1024**3}]*3}
        remote=Mock()
        remote.run.return_value.stdout=json.dumps({'pools':[{'name':name,'stats':{'max_avail':1024}} for name in ('rbd','cephfs_data')]}).encode()
        with self.assertRaises(SetupError): machines.capacity(settings(),remote,plan)
        self.assertEqual(1,remote.run.call_count)
        remote.run.return_value.stdout=json.dumps({'pools':[{'name':name,'stats':{'max_avail':1000*1024**3}} for name in ('rbd','cephfs_data')]}).encode()
        self.assertGreater(machines.capacity(settings(),remote,plan),300*1024**3)

    ##################################################################################################################################################
    # test_settings_entry_accepts_routine_changes_and_refuses_topologyメソッド
    # 保管数と入場者追加は許可し、nodeのIP変更は通常設定変更で拒否する。
    ##################################################################################################################################################
    def test_settings_entry_accepts_routine_changes_and_refuses_topology(self):
        before=settings();after=copy.deepcopy(before)
        after['backup']['keep_daily']+=1
        after['applications']['minecraft']['whitelist'].append('NewFixture')
        with patch.object(config.apps,'validate_app_settings',return_value=[]):
            self.assertIn('backup.keep_daily',config.changes(before,after))
            after['nodes']['control_plane'][0]['ip']='192.168.11.44'
            with self.assertRaises(SetupError): config.changes(before,after)


if __name__ == '__main__':
    unittest.main()
