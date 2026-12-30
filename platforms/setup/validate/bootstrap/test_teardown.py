######################################################################################################################################################
# ファイル   : test_teardown.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import copy
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from teardown import host_baseline
from teardown import teardown
from teardown import teardown_remote
from teardown.teardown_rules import check_guests; from teardown.teardown_rules import check_storage; from teardown.teardown_rules import volume_identifiers
from security.ssh_keys import SetupError

OWNER = '00000000-0000-4000-8000-000000000001'
FSID = '00000000-0000-4000-8000-000000000002'
PLAN = {
    'proxmox': {'vms': [dict(vmid=number, node='pve-0' + str(index), name='ubuntu-' + str(number)) for index, number in enumerate((101, 201, 301), 1)]},
    'storage': {'rbd_pool': 'fixture-rbd', 'cephfs_name': 'fixture-fs'}
}


######################################################################################################################################################
# TeardownTestsクラス
# VM・diskの取り違え、途中失敗、記録外の変更を停止させる検査。
######################################################################################################################################################
class TeardownTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_maintenance_failure_warns_without_stopping_teardownメソッド
    # 登録成功・認証失敗・停止時とも解体へ進み、秘密は警告へ出さない。
    ##################################################################################################################################################
    def test_maintenance_failure_warns_without_stopping_teardown(self):
        for failure in (None, OSError('synthetic-private-token'), SetupError('synthetic-private-token')):
            saved = dict(plan=PLAN, snapshots={}, baselines={'pve-01': {'generation': OWNER}}, owner=OWNER, fsid=FSID, volume_ids=[], rebuild_key='synthetic', completed=0)
            with tempfile.TemporaryDirectory() as temporary, patch('bootstrap.automation_gate.update', side_effect=failure) as update, contextlib.redirect_stdout(io.StringIO()) as output, patch.object(teardown, 'steps', return_value=[('pve-01', 'finish', {})]):
                teardown.register_maintenance({'github': {'enabled': True}})
                teardown.execute_steps(saved, Path(temporary) / 'journal.json', lambda name, payload: {'status': 'restored'})
                update.assert_called_once_with({'github': {'enabled': True}}, 'maintenance')
                self.assertEqual(1, saved['completed'])
                self.assertEqual(failure is not None, '確認試験の見送りを登録できませんでした' in output.getvalue())
                self.assertNotIn('synthetic-private-token', output.getvalue())
                if failure:
                    self.assertIn('毎週の確認試験が失敗と通知されます', output.getvalue())

    ##################################################################################################################################################
    # test_guests_require_owner_node_and_all_disksメソッド
    # 番号が同じでも所有者・配置先・diskが違えば削除対象にしない。
    ##################################################################################################################################################
    def test_guests_require_owner_node_and_all_disks(self):
        guests = [dict(vmid=101, node='pve-01', type='qemu')]
        config = {'101': dict(name='ubuntu-101', description='linux-setup-' + OWNER, scsi0='fixture-rbd:vm-101-disk-0')}
        check_guests(guests, config, PLAN, OWNER)
        for field, value in (('description', 'foreign'), ('name', 'foreign'), ('scsi1', 'local-lvm:vm-101-disk-1')):
            bad = copy.deepcopy(config)
            bad['101'][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                check_guests(guests, bad, PLAN, OWNER)
        for change in ({'node': 'pve-04'}, {'vmid': 401}, {'type': 'lxc'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                check_guests([dict(guests[0], **change)], config, PLAN, OWNER)

    ##################################################################################################################################################
    # test_storage_refuses_foreign_pool_osd_and_volumeメソッド
    # 専用Cephの外にあるpool、OSD、未照合のvolumeを拒否する。
    ##################################################################################################################################################
    def test_storage_refuses_foreign_pool_osd_and_volume(self):
        snapshot = dict(fsid=FSID, pools=['fixture-rbd'], filesystems=[], osds=[dict(hostname='pve-01')], images=['vm-101-disk-0', 'csi-vol-' + OWNER], subvolume_groups=['csi'], subvolumes=['csi-vol-' + OWNER])
        check_storage(snapshot, PLAN, FSID, {OWNER})
        for change in ({'fsid': OWNER}, {'pools': ['foreign']}, {'osds': [dict(hostname='pve-04')]}, {'images': ['vm-401-disk-0']}, {'subvolumes': ['csi-vol-' + FSID]}, {'subvolume_groups': ['foreign']}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                check_storage(dict(snapshot, **change), PLAN, FSID, {OWNER})
        self.assertEqual({OWNER}, volume_identifiers([{'spec': {'csi': {'driver': 'rook-ceph.rbd.csi.ceph.com', 'volumeHandle': '0001-prefix-' + OWNER}}}]))
        with self.assertRaises(ValueError):
            volume_identifiers([{'spec': {'csi': {'driver': 'other', 'volumeHandle': OWNER}}}])

    ##################################################################################################################################################
    # test_music_share_is_never_a_ceph_deletion_targetメソッド
    # 既知の読取専用音楽共有だけをCeph対象から除き、未知の共有は拒否する。
    ##################################################################################################################################################
    def test_music_share_is_never_a_ceph_deletion_target(self):
        music = {'metadata': {'name': 'navidrome-music-pv'}, 'spec': {'persistentVolumeReclaimPolicy': 'Retain', 'csi': {'driver': 'smb.csi.k8s.io', 'readOnly': True, 'volumeHandle': 'navidrome-music-smb'}}}
        self.assertEqual(set(), volume_identifiers([music]))
        for section, field, value in (('metadata', 'name', 'foreign'), ('spec', 'persistentVolumeReclaimPolicy', 'Delete'), ('csi', 'readOnly', False), ('csi', 'volumeHandle', 'foreign')):
            changed = copy.deepcopy(music)
            target = changed['spec']['csi'] if section == 'csi' else changed[section]
            target[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                volume_identifiers([changed])

    ##################################################################################################################################################
    # test_baseline_keeps_upgrades_and_rejects_unknown_targetsメソッド
    # 既存ソフトの更新と管理ファイルの変更を許可し、未知の追加は拒否する。
    ##################################################################################################################################################
    def test_baseline_keeps_upgrades_and_rejects_unknown_targets(self):
        before = {'files': {'one': {'sha256': 'before'}}, 'packages': {'original': '1'}}
        after = {'files': {'one': {'sha256': 'after'}, 'new': {'sha256': 'created'}}, 'packages': {'original': '1', 'added': '2'}}
        changed, added = host_baseline.restoration_plan(before, after, after['files'], after['packages'])
        self.assertEqual({'one', 'new'}, set(changed))
        self.assertEqual(['added'], added)
        for files, packages in ((dict(after['files'], unknown={}), after['packages']), (after['files'], {'added': '2'}), (after['files'], dict(after['packages'], foreign='3'))):
            with self.assertRaises(ValueError):
                host_baseline.restoration_plan(before, after, files, packages)
        self.assertEqual(([], []), host_baseline.restoration_plan(before, after, before['files'], before['packages']))
        changed_files = {'one': {'sha256': 'updated-setting'}, 'new': {'sha256': 'updated-runtime'}}
        self.assertEqual((changed, ['added']), host_baseline.restoration_plan(before, after, changed_files, {'original': '2', 'added': '3'}))
        self.assertEqual([dict(name='original', before='1', after='2')], host_baseline.retained_packages(before, {'original': '2'}))

    ##################################################################################################################################################
    # test_restore_files_is_repeatable_and_preserves_unmanaged_dataメソッド
    # 保存した内容だけを2回復旧し、隣にある管理外のファイルを残す。
    ##################################################################################################################################################
    def test_restore_files_is_repeatable_and_preserves_unmanaged_data(self):
        import contextlib
        import hashlib
        with tempfile.TemporaryDirectory() as temporary, contextlib.chdir(temporary):
            state = Path(temporary) / 'state'
            target, new, untouched = map(Path, ('existing', 'created', 'unrelated'))
            target.write_bytes(b'after')
            new.write_bytes(b'created')
            untouched.write_bytes(b'keep')
            before = {'files': {str(target): {'kind': 'file', 'sha256': hashlib.sha256(b'before').hexdigest(), 'mode': 0o600, 'uid': 1, 'gid': 1}}}
            backup = state / 'files' / target
            backup.parent.mkdir(parents=True)
            backup.write_bytes(b'before')
            with patch.object(host_baseline, 'STATE', state), patch.object(host_baseline.os, 'chown', create=True):
                for _ in range(2):
                    host_baseline.restore_files(before, [str(target), str(new)])
                    self.assertEqual(b'before', target.read_bytes())
                    self.assertFalse(new.exists())
                    self.assertEqual(b'keep', untouched.read_bytes())

    ##################################################################################################################################################
    # test_corrupt_baseline_prevents_any_file_deletionメソッド
    # 変更前の写しが壊れている場合は、追加ファイルも削除せず停止する。
    ##################################################################################################################################################
    def test_corrupt_baseline_prevents_any_file_deletion(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            created = root / 'created'
            created.write_bytes(b'keep-until-verified')
            missing = root / 'existing'
            before = {'files': {str(missing): {'kind': 'file', 'sha256': 'mismatch'}}}
            with patch.object(host_baseline, 'STATE', root), self.assertRaises(OSError):
                host_baseline.restore_files(before, [str(created), str(missing)])
            self.assertEqual(b'keep-until-verified', created.read_bytes())

    ##################################################################################################################################################
    # test_receipt_cleanup_refuses_foreign_files_and_resumesメソッド
    # 完了記録後の中断でも再開し、記録にないファイルがあれば何も消さない。
    ##################################################################################################################################################
    def test_receipt_cleanup_refuses_foreign_files_and_resumes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / 'owned'
            root.mkdir()
            first, second, foreign = (root / name for name in ('first', 'second', 'foreign'))
            first.write_bytes(b'one')
            second.write_bytes(b'two')
            records = host_baseline.inventory([root])
            foreign.write_bytes(b'keep')
            with self.assertRaisesRegex(ValueError, 'unrecorded'):
                teardown_remote.remove_recorded([root], records)
            self.assertTrue(first.exists())
            self.assertTrue(second.exists())
            foreign.unlink()
            first.unlink()
            teardown_remote.remove_recorded([root], records)
            teardown_remote.remove_recorded([root], records)
            self.assertFalse(root.exists())

    ##################################################################################################################################################
    # test_pve_configuration_detects_foreign_changesメソッド
    # 版番号だけの更新は無視し、別用途の設定追加・変更・削除は検出する。
    ##################################################################################################################################################
    def test_pve_configuration_detects_foreign_changes(self):
        import sqlite3
        from contextlib import closing
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'config.db'
            with closing(sqlite3.connect(path)) as database, database:
                database.execute('CREATE TABLE tree(inode INTEGER,parent INTEGER,name TEXT,type INTEGER,data BLOB,version INTEGER)')
                database.executemany('INSERT INTO tree VALUES(?,?,?,?,?,?)', [(1, 0, 'nodes', 4, None, 1), (2, 1, 'example.cfg', 8, b'owned', 1)])
            before = host_baseline.pve_configuration(path)
            with closing(sqlite3.connect(path)) as database, database:
                database.execute('UPDATE tree SET version=2')
            self.assertEqual(before, host_baseline.pve_configuration(path))
            for operation in ("UPDATE tree SET data='foreign' WHERE inode=2", "INSERT INTO tree VALUES(3,0,'foreign.cfg',8,'foreign',1)", 'DELETE FROM tree WHERE inode=2'):
                with closing(sqlite3.connect(path)) as database, database:
                    database.execute(operation)
                self.assertNotEqual(before, host_baseline.pve_configuration(path))

    ##################################################################################################################################################
    # test_teardown_lock_rejects_parallel_run_and_releasesメソッド
    # 同時実行だけを拒否し、正常終了後と例外終了後には再実行できる。
    ##################################################################################################################################################
    def test_teardown_lock_rejects_parallel_run_and_releases(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for fail in (False, True):
                try:
                    with teardown.exclusive(root):
                        with self.assertRaises(OSError):
                            with teardown.exclusive(root):
                                self.fail('parallel teardown entered')
                        if fail:
                            raise ValueError('fixture')
                except ValueError:
                    pass
            with teardown.exclusive(root):
                self.assertTrue((root / 'running.lock').is_file())

    ##################################################################################################################################################
    # test_package_guard_mutation_is_detectedメソッド
    # 既存ソフトを巻き込む拒否を外すと、削除の検査が失敗する。
    ##################################################################################################################################################
    def test_package_guard_mutation_is_detected(self):
        import inspect
        original = inspect.getsource(host_baseline.removal_packages)
        mutant = original.replace("parts[1] not in added", 'False').replace("set(planned) != set(added)", 'False')
        scope = {}
        exec(compile(mutant, 'mutant', 'exec'), scope)
        with self.assertRaises(AssertionError):
            with self.assertRaises(ValueError):
                scope['removal_packages'](['added'], 'Purg added [1]\nRemv original [1]')

    ##################################################################################################################################################
    # test_removal_simulation_protects_existing_softwareメソッド
    # aptが既存ソフトの削除・導入を提案したら、実行前に拒否する。
    ##################################################################################################################################################
    def test_removal_simulation_protects_existing_software(self):
        host_baseline.removal_packages(['added'], 'Purg added [1]\n')
        for text in ('Purg original [1]', 'Purg added [1]\nRemv original [1]', 'Inst added [2]', ''):
            with self.assertRaises(ValueError):
                host_baseline.removal_packages(['added'], text)

    ##################################################################################################################################################
    # test_failure_stops_and_resumes_exact_stepメソッド
    # 失敗後に後続へ進まず、成功済みのVM削除を再実行しない。
    ##################################################################################################################################################
    def test_failure_stops_and_resumes_exact_step(self):
        baselines = {name: {'generation': OWNER} for name in teardown.PHYSICAL}
        saved = dict(plan=PLAN, snapshots={name: {'osd': index} for index, name in enumerate(teardown.CLUSTER_NODES)}, baselines=baselines, owner=OWNER, fsid=FSID, volume_ids=[], rebuild_key='synthetic', completed=0)
        calls = []

        ##############################################################################################################################################
        # operation 関数
        # 2番目だけを失敗させ、実行順を記録する。
        ##############################################################################################################################################
        def operation(name, payload):
            calls.append((name, payload['action']))
            if len(calls) == 2:
                raise SetupError('fixture')
            return {'status': 'restored' if payload['action'] == 'finish' else 'ok'}
        with tempfile.TemporaryDirectory() as temporary, patch('builtins.print'):
            path = Path(temporary) / 'journal.json'
            with self.assertRaises(SetupError):
                teardown.execute_steps(saved, path, operation)
            self.assertEqual(2, len(calls))
            self.assertEqual(1, json.loads(path.read_text())['completed'])
            first = calls[0]
            teardown.execute_steps(saved, path, operation)
            self.assertEqual(1, calls.count(first))
            count = len(calls)
            teardown.execute_steps(saved, path, operation)
            self.assertEqual(count, len(calls))
        plan = teardown.steps(PLAN, saved['snapshots'])
        self.assertTrue(all(name in teardown.CLUSTER_NODES for name, action, _ in plan if action != 'finish'))
        self.assertEqual(['pve-03', 'pve-02', 'pve-01'], [name for name, action, _ in plan if action == 'purge'])

    ##################################################################################################################################################
    # test_remote_has_no_unconditional_successメソッド
    # 操作名を誤った場合は、成功を返して後続へ進ませない。
    ##################################################################################################################################################
    def test_remote_has_no_unconditional_success(self):
        from types import SimpleNamespace
        module = SimpleNamespace(STATE=Path('unused'))
        before = dict(name='pve-01')
        with patch.object(teardown_remote, 'baseline', return_value=(module, before)), patch.object(teardown_remote.Path, 'read_text', return_value=OWNER), patch.object(teardown_remote.Path, 'exists', return_value=False), patch.object(teardown_remote, 'command', return_value=FSID), patch.object(teardown_remote, 'CLUSTER_NODES', teardown.CLUSTER_NODES, create=True):
            with self.assertRaisesRegex(ValueError, 'unknown teardown'):
                teardown_remote.operate(dict(action='unknown', name='pve-01', plan=PLAN, owner=OWNER, fsid=FSID))

    ##################################################################################################################################################
    # test_missing_host_snapshot_prevents_commandsメソッド
    # 別の機器の記録では変更コマンドを呼び出さない。
    ##################################################################################################################################################
    def test_missing_host_snapshot_prevents_commands(self):
        with patch.object(teardown_remote.socket, 'gethostname', return_value='pve-04'), patch.object(teardown_remote, 'command') as command:
            with self.assertRaises(ValueError):
                teardown_remote.baseline({'name': 'pve-01'})
            command.assert_not_called()

    ##################################################################################################################################################
    # test_owner_guard_mutation_is_detectedメソッド
    # VM所有印の検査をわざと外すと、同じVM番号の別所有者を見逃す検査が失敗する。
    ##################################################################################################################################################
    def test_owner_guard_mutation_is_detected(self):
        from teardown import teardown_rules
        original = Path(teardown_rules.__file__).read_text(encoding='utf-8')
        mutant = original.replace(" or config.get('description', '').rstrip('\\n') != 'linux-setup-' + owner", '')
        self.assertNotEqual(original, mutant)
        scope = {}
        exec(compile(mutant, 'mutant', 'exec'), scope)
        with self.assertRaises(AssertionError):
            with self.assertRaises(ValueError):
                scope['check_guests']([dict(vmid=101, node='pve-01', type='qemu')], {'101': dict(name='ubuntu-101', description='foreign', scsi0='fixture-rbd:vm-101-disk-0')}, PLAN, OWNER)


if __name__ == '__main__':
    unittest.main()
