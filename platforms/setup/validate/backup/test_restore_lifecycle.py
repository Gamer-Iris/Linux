######################################################################################################################################################
# ファイル   : test_restore_lifecycle.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import contextlib
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from teardown import host_baseline as baseline
from backup import backup_retired
from backup import backup_store

OWNER = '00000000-0000-4000-8000-000000000001'
OTHER = '00000000-0000-4000-8000-000000000002'


######################################################################################################################################################
# unprivileged 関数
# 一般ユーザーから実機の管理領域を参照できない条件を再現する。
######################################################################################################################################################
def unprivileged(test):
    import functools
    original = Path.stat

    ##################################################################################################################################################
    # guarded 関数
    # 試験が実際の管理領域を見に行けば失敗する。
    ##################################################################################################################################################
    def guarded(path, *args, **kwargs):
        if path.as_posix().startswith(('/root/', '/var/lib/')):
            raise PermissionError('管理領域の参照')
        return original(path, *args, **kwargs)

    ##################################################################################################################################################
    # run 関数
    # 権限を制限した状態で試験を実行する。
    ##################################################################################################################################################
    @functools.wraps(test)
    def run(*args):
        with patch.object(Path, 'stat', guarded):
            return test(*args)
    return run


######################################################################################################################################################
# RestoreLifecycleTestsクラス
# 通常運用後の復旧・中断再開・対象外への拒否を、隔離した実ファイルで検査する。
######################################################################################################################################################
class RestoreLifecycleTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_settings_packages_and_sync_restore_after_interruptionメソッド
    # 更新済みOSを維持し、設定・同期コピーを戻して、復旧途中から完了まで再開する。
    ##################################################################################################################################################
    def test_settings_packages_and_sync_restore_after_interruption(self):
        with tempfile.TemporaryDirectory() as temporary, contextlib.chdir(temporary):
            root = Path(temporary)
            state, copies, home = root / 'state', root / 'copies', Path('home')
            state.mkdir()
            home.mkdir()
            config = home / 'setting'
            config.write_bytes(b'original-setting')
            before_files = baseline.inventory([config])
            backup = state / 'files' / str(config).lstrip('/')
            backup.parent.mkdir(parents=True)
            backup.write_bytes(b'original-setting')
            sync = home / 'Linux-before-sync-abcdefgh'
            sync.mkdir()
            (sync / 'managed.py').write_bytes(b'reviewed-repository')
            config.write_bytes(b'changed-by-apply-settings')
            paths = [str(config), str(sync)]
            original_account = dict(uid=1000, home=str(home), shadow='original-shadow')
            current_account = dict(original_account, shadow='rotated-shadow')
            before = dict(name='pve-04', machine_id='synthetic-machine', username='pve-04', generation=OWNER, account=original_account, files=before_files, paths=[str(config)], packages={'base': '1'}, services={'ufw': dict(enabled='enabled', active='active')}, swap='', timezone='UTC')
            after = dict(account=current_account, files=baseline.inventory(paths), paths=paths, packages={'base': '2', 'added': '3'})
            installed = {'base': '2', 'added': '3'}
            services = {'ufw': 'inactive'}
            commands = []
            real_path = Path

            ##########################################################################################################################################
            # path 関数
            # OSの機器IDだけを隔離したfixtureへ置き換える。
            ##########################################################################################################################################
            def path(value):
                return root / 'machine-id' if str(value) == '/etc/machine-id' else real_path(value)
            (root / 'machine-id').write_text('synthetic-machine')

            ##########################################################################################################################################
            # command 関数
            # パッケージとサービスのOS境界を模し、呼出順と更新済み版を保持する。
            ##########################################################################################################################################
            def command(args, accepted=(0,)):
                commands.append(args)
                if args[:3] == ['apt-get', '-s', 'purge']:
                    return 'Purg added [3]'
                if args[:3] == ['apt-get', '-y', 'purge']:
                    installed.pop('added', None)
                if args[:2] == ['systemctl', 'start']:
                    services[args[-1]] = 'active'
                if args[:2] == ['systemctl', 'is-active']:
                    return services[args[-1]]
                return ''
            original_stat = Path.stat

            ##########################################################################################################################################
            # private_stat 関数
            # WindowsでもLinuxの所有者限定modeを検査fixtureとして返す。
            ##########################################################################################################################################
            def private_stat(path, *args, **kwargs):
                value = original_stat(path, *args, **kwargs)
                return SimpleNamespace(st_mode=0o40700, st_uid=0) if path in (copies, copies / OWNER) else value
            real_restore = baseline.restore_files
            fail = [True]

            ##########################################################################################################################################
            # restore_files 関数
            # ファイルを実際に戻した直後に1回だけ中断する。
            ##########################################################################################################################################
            def restore_files(saved, changed):
                real_restore(saved, changed)
                if fail.pop() if fail else False:
                    raise OSError('interrupted after restoring files')
            with contextlib.ExitStack() as stack:
                stack.enter_context(patch.object(Path, 'stat', private_stat))
                for name, value in [('STATE', state), ('RESTORE_COPIES', copies), ('Path', path)]:
                    stack.enter_context(patch.object(baseline, name, value))
                stack.enter_context(patch.object(baseline.socket, 'gethostname', return_value='pve-04'))
                stack.enter_context(patch.object(baseline, 'account', return_value=current_account))
                stack.enter_context(patch.object(baseline, 'check_account'))
                restore_account = stack.enter_context(patch.object(baseline, 'restore_account'))
                stack.enter_context(patch.object(baseline, 'packages', side_effect=lambda: dict(installed)))
                stack.enter_context(patch.object(baseline.shutil, 'which', return_value=None))
                stack.enter_context(patch.object(baseline.os, 'chown', create=True))
                stack.enter_context(patch.object(baseline, 'run', side_effect=command))
                stack.enter_context(patch.object(baseline, 'restore_files', side_effect=restore_files))
                baseline.save(state / 'before.json', before)
                baseline.save(state / 'after.json', after)
                with self.assertRaises(OSError):
                    baseline.restore('')
                self.assertFalse((state / 'restored.json').exists())
                restore_account.assert_not_called()
                result = baseline.restore('')
                self.assertEqual('restored', result['status'])
                self.assertEqual({'base': '2'}, installed)
                self.assertEqual(b'original-setting', config.read_bytes())
                self.assertFalse(sync.exists())
                self.assertEqual('active', services['ufw'])
                restore_account.assert_called_once_with(before, after, '')
                record = json.loads((copies / OWNER / 'current.json').read_text())
                self.assertEqual('rotated-shadow', record['account']['shadow'])
                self.assertEqual(b'changed-by-apply-settings', (copies / OWNER / 'files' / str(config).lstrip('/')).read_bytes())
                self.assertEqual([dict(name='base', before='1', after='2')], result['retained_packages'])
                self.assertEqual(1, sum(args[:3] == ['apt-get', '-y', 'purge'] for args in commands))

    ##################################################################################################################################################
    # test_managed_key_change_preserves_identity_checksメソッド
    # 鍵・パスワードの通常変更は受け入れ、別UIDと未知のSSHファイルは拒否する。
    ##################################################################################################################################################
    def test_managed_key_change_preserves_identity_checks(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            ssh = home / '.ssh'
            ssh.mkdir()
            (ssh / 'authorized_keys').write_text('synthetic-new-key\n')
            current = dict(uid=1000, home=str(home), shadow='changed')
            before = dict(username='pve-04', account=dict(current, shadow='original'))
            after = dict(account=current, authorized_keys=['synthetic-old-key'])
            with patch.object(baseline, 'account', return_value=current):
                baseline.check_account(before, after)
                (ssh / 'foreign').write_text('keep')
                with self.assertRaises(ValueError):
                    baseline.check_account(before, after)
            with patch.object(baseline, 'account', return_value=dict(current, uid=1001)), self.assertRaises(ValueError):
                baseline.check_account(before, after)

    ##################################################################################################################################################
    # test_unknown_file_stops_before_destructive_commandsメソッド
    # 管理一覧外のファイルを検出した時点でapt削除や復旧へ進まない。
    ##################################################################################################################################################
    def test_unknown_file_stops_before_destructive_commands(self):
        before = dict(name='pve-04', files={}, packages={}, paths=[], services={})
        after = dict(files={}, packages={})
        with patch.object(baseline, 'check_account'), patch.object(baseline, 'current_inventory', return_value={'foreign': {'kind': 'file'}}), patch.object(baseline, 'packages', return_value={}), patch.object(baseline, 'run') as command:
            with self.assertRaises(ValueError):
                baseline.validate_restore(before, after)
            command.assert_not_called()

    ##################################################################################################################################################
    # test_pve_scope_accepts_managed_content_changes_not_new_objectsメソッド
    # 既知DB内の内容変更は許可し、別のVM・storage・設定追加を拒否する。
    ##################################################################################################################################################
    @unprivileged
    def test_pve_scope_accepts_managed_content_changes_not_new_objects(self):
        original = {'storage.cfg': {'sha256': 'original'}}
        after = dict(pve_configuration=dict(original, **{'corosync.conf': {'sha256': 'built'}}), storage_names=['local', 'owned'])
        current = {'storage.cfg': {'sha256': 'updated'}, 'corosync.conf': {'sha256': 'updated'}}
        with tempfile.TemporaryDirectory() as temporary, patch.object(baseline, 'STATE', Path(temporary)), patch.object(baseline, 'Path', side_effect=lambda path: Path(temporary) / str(path).lstrip('/')), patch.object(baseline, 'storage_names', side_effect=lambda path: {'local'} if path.name == 'pve-before.db' else {'local', 'owned'}), patch.object(baseline, 'pve_configuration', side_effect=lambda *args: original if args else current):
            (Path(temporary) / 'pve-before.db').write_bytes(b'fixture')
            before = {'pve_database_sha256': hashlib.sha256(b'fixture').hexdigest()}
            (Path(temporary) / 'storage-names.json').write_text(json.dumps(['owned', 'owned-fs']))
            baseline.validate_pve_scope(before, after)
            current['nodes/pve-04/qemu-server/401.conf'] = {}
            with self.assertRaises(ValueError):
                baseline.validate_pve_scope(before, after)
            current.pop('nodes/pve-04/qemu-server/401.conf')
            current['foreign.cfg'] = {}
            with self.assertRaises(ValueError):
                baseline.validate_pve_scope(before, after)

    ##################################################################################################################################################
    # test_preexisting_residue_is_reported_without_reading_keysメソッド
    # 既存ユーザー・鍵・Tailscaleを種類で記録し、鍵の内容を表示しない。
    ##################################################################################################################################################
    @unprivileged
    def test_preexisting_residue_is_reported_without_reading_keys(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            (home / '.ssh').mkdir()
            (home / '.ssh/key').write_text('synthetic-private-value')

            ##########################################################################################################################################
            # local_path 関数
            # 試験用のホーム以外は作成した管理領域へ向ける。
            ##########################################################################################################################################
            def local_path(path):
                return home if path == str(home) else home / 'system' / str(path).lstrip('/')
            local_path('/root/.ssh').mkdir(parents=True)
            with patch.object(baseline, 'Path', side_effect=local_path), patch.object(baseline.shutil, 'which', return_value='tailscale'):
                items = baseline.preexisting_items({'uid': 1000}, str(home))
            self.assertTrue({'account', 'user-ssh', 'root-ssh', 'tailscale'}.issubset({item['kind'] for item in items}))
            self.assertNotIn('synthetic-private-value', json.dumps(items))

    ##################################################################################################################################################
    # test_managed_operations_register_new_software_and_synced_treesメソッド
    # 4種の運用変更と失敗を模し、追加物を一覧へ引き継いで復旧可能にする。
    ##################################################################################################################################################
    def test_managed_operations_register_new_software_and_synced_trees(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, home = root / 'state', root / 'home'
            state.mkdir()
            home.mkdir()
            config = home / 'setting'
            config.write_text('original')
            before = dict(name='pve-04', machine_id='fixture-machine', username='pve-04', paths=[str(config)], files=baseline.inventory([config]), packages={'base': '1'})
            account = dict(uid=1000, home=str(home), shadow='original')
            after = dict(files=before['files'], packages=before['packages'], paths=before['paths'], account=account)
            baseline.save(state / 'before.json', before)
            baseline.save(state / 'after.json', after)
            installed = {'base': '1'}
            (root / 'machine-id').write_text('fixture-machine')
            real_path = Path

            ##########################################################################################################################################
            # path 関数
            # 機器IDだけをローカルfixtureへ切り替える。
            ##########################################################################################################################################
            def path(value):
                return root / 'machine-id' if str(value) == '/etc/machine-id' else real_path(value)

            ##########################################################################################################################################
            # operation 関数
            # 外部接続をせず、各運用が管理対象へ書く変更と終了コードを再現する。
            ##########################################################################################################################################
            def operation(argv, input=None, text=None, check=None):
                if input == 'update':
                    installed.update(base='2', added='1')
                elif input == 'apply-settings':
                    config.write_text('updated-setting')
                elif input == 'rotate-passwords':
                    account['shadow'] = 'rotated'
                elif input == 'sync-repository':
                    tree = home / 'Linux-before-sync-abcdefgh'
                    tree.mkdir()
                    (tree / 'source.py').write_text('reviewed-source')
                    return SimpleNamespace(returncode=1)
                return SimpleNamespace(returncode=0)
            with patch.object(baseline, 'STATE', state), patch.object(baseline, 'Path', path), patch.object(baseline.socket, 'gethostname', return_value='pve-04'), patch.object(baseline, 'account', side_effect=lambda _: dict(account)), patch.object(baseline, 'packages', side_effect=lambda: dict(installed)), patch.object(baseline.shutil, 'which', return_value=None), patch.object(baseline.subprocess, 'run', side_effect=operation), patch.dict(sys.modules, {'fcntl': SimpleNamespace(flock=lambda *args: None, LOCK_EX=1, LOCK_NB=2)}):
                with patch.object(baseline, 'checkpoint', side_effect=OSError('fixture')):
                    self.assertEqual(0, baseline.tracked_operation(script='update'))
                self.assertTrue((state / 'checkpoint-pending.json').exists())
                for label in ('update', 'apply-settings', 'rotate-passwords'):
                    baseline.tracked_operation(script=label)
                self.assertFalse((state / 'checkpoint-pending.json').exists())
                self.assertEqual(1, baseline.tracked_operation(script='sync-repository'))
            after = json.loads((state / 'after.json').read_text())
            changed, added = baseline.restoration_plan(before, after, baseline.inventory(after['paths']), installed)
            self.assertEqual(['added'], added)
            self.assertIn(str(home / 'Linux-before-sync-abcdefgh/source.py'), changed)
            self.assertEqual('rotated', after['account']['shadow'])
            self.assertEqual('2', after['packages']['base'])
            (home / 'Linux-before-sync-abcdefgh/foreign').write_text('keep')
            with self.assertRaises(ValueError):
                baseline.restoration_plan(before, after, baseline.inventory(after['paths']), installed)

    ##################################################################################################################################################
    # test_account_restores_original_password_and_groupsメソッド
    # 通常変更後の認証を元へ戻し、別ユーザーのshadow行を保ったまま再実行できる。
    ##################################################################################################################################################
    def test_account_restores_original_password_and_groups(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home = root / 'home'
            (home / '.ssh').mkdir(parents=True)
            (home / '.ssh/authorized_keys').write_text('synthetic-new-key')
            shadow = root / 'shadow'
            shadow.write_text('managed:rotated:1\nunrelated:keep:2\n')
            current = dict(uid=1000, home=str(home), groups=['sudo'], shell='/bin/bash')
            old = dict(current, groups=['original'], shell='/bin/sh', shadow='managed:original:0')
            before = dict(name='pve-04', username='managed', account=old)
            after = dict(account=current)
            real_path = Path

            ##########################################################################################################################################
            # path 関数
            # shadowとlockだけを隔離し、実際のOS認証ファイルへ触れない。
            ##########################################################################################################################################
            def path(value):
                return {'/etc/shadow': shadow, '/etc/.pwd.lock': root / 'password-lock'}.get(str(value), real_path(value))
            with patch.object(baseline, 'Path', path), patch.object(baseline, 'account', return_value=current), patch.object(baseline, 'run') as command, patch.object(baseline.os, 'chown', create=True), patch.dict(sys.modules, {'fcntl': SimpleNamespace(lockf=lambda *args: None, LOCK_EX=1)}):
                baseline.restore_account(before, after, '')
                baseline.restore_account(before, after, '')
            self.assertFalse((home / '.ssh').exists())
            self.assertEqual('managed:original:0\nunrelated:keep:2\n', shadow.read_text())
            self.assertEqual(2, command.call_count)
            self.assertEqual(['usermod', '-G', 'original', '-s', '/bin/sh', 'managed'], command.call_args.args[0])

    ##################################################################################################################################################
    # test_shared_home_directories_do_not_adopt_other_appsメソッド
    # .localの他アプリを管理一覧に取り込まず、専用stateと親だけを記録する。
    ##################################################################################################################################################
    def test_shared_home_directories_do_not_adopt_other_apps(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            parent = home / '.local'
            managed = parent / 'state/linux-setup'
            managed.mkdir(parents=True)
            (managed / 'owned.json').write_text('{}')
            (parent / 'other-app').write_text('untouched')
            shallow = [str(parent), str(parent / 'state')]
            files = baseline.inventory([parent, parent / 'state', managed], shallow)
            self.assertIn(str(managed / 'owned.json'), files)
            self.assertNotIn(str(parent / 'other-app'), files)
            self.assertIn(str(parent), files)


######################################################################################################################################################
# RetiredBackupTestsクラス
# 旧クラスタだけの削除、取り違え拒否、部分削除後の再開を確認する。
######################################################################################################################################################
class RetiredBackupTests(unittest.TestCase):
    ##################################################################################################################################################
    # create_folderメソッド
    # 作成記録を伴う旧クラスタと、触れてはいけない隣接データを作る。
    ##################################################################################################################################################
    def create_folder(self, root):
        folder = root / 'linux-production' / OWNER
        folder.mkdir(parents=True)
        owner = dict(purpose='linux-production-backup', cluster_uid=OWNER)
        (folder / 'owner.json').write_text(json.dumps(owner))
        (folder / 'created.json').write_text(json.dumps(dict(owner, creation_id=OTHER, paths=['owner.json', 'created.json'])))
        data = folder / 'generation' / 'data.gpg'
        backup_store.register_artifacts(folder, [data])
        data.parent.mkdir()
        data.write_bytes(b'synthetic-ciphertext')
        neighbor = folder.parent / OTHER
        neighbor.mkdir()
        (neighbor / 'keep').write_bytes(b'current-cluster')
        return folder, neighbor

    ##################################################################################################################################################
    # test_daily_rehearsalメソッド
    # 日次はDBとPVCを隔離し、全退避の検査済み記録と分ける。
    ##################################################################################################################################################
    def test_daily_rehearsal(self):
        from backup import backup_operations as ops, degraded
        from validate.backup.test_backup import RUN, settings
        from security.ssh_keys import SetupError
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            state = Path(directory)
            (state / 'cluster-uid').write_text(OWNER)
            full = state / 'restore-verified.json'
            full.write_text('unchanged')
            value = settings()
            store = backup_store.Store(value, state, state / OWNER)
            store.folder.mkdir()
            plan = dict(cluster_uid=OWNER, run=RUN, full=False, backup_complete=True, database={}, volumes=[dict(key='pvc-test')], records={})
            stack.enter_context(patch.object(ops, 'open_store', return_value=store))
            stack.enter_context(patch.object(store, 'read', side_effect=lambda run, name: json.dumps(plan if name == 'catalogue' else {})))
            from backup.offline_recovery import components
            plan.update(settings_sha256='hash', complete_volumes=['pvc-test'])
            plan['records'] = {key: dict(plaintext_sha256='hash') for key in components(plan)}
            plan['authentication'] = degraded.signature(store, plan)
            stack.enter_context(patch.object(degraded, 'records', return_value=plan['records']))
            stack.enter_context(patch('core.operations_runtime.Remote'))
            stack.enter_context(patch.object(ops.machines, 'capacity'))
            stack.enter_context(patch.object(ops, 'isolated_namespace', return_value='isolated'))
            pvc = stack.enter_context(patch.object(ops.volumes, 'restore_test'))
            db = stack.enter_context(patch.object(ops.database, 'restore_test', side_effect=[SetupError('database'), None]))
            with self.assertRaises(SetupError):
                ops.verify_restore(value, state, RUN)
            with self.assertRaises(SetupError):
                ops.verify_restore(value, state, RUN, allow_apps=True)
            mark = state / 'apps-verified.json'
            self.assertFalse(mark.exists())
            ops.verify_restore(value, state, RUN, allow_apps=True)
            self.assertEqual(json.loads(mark.read_text())['run'], RUN)
            self.assertEqual(full.read_text(), 'unchanged')
            self.assertEqual(db.call_count, 2)
            self.assertEqual(pvc.call_count, 2)
            plan['run'] = 'another'
            with self.assertRaises(SetupError):
                ops.verify_restore(value, state, RUN, allow_apps=True)
            self.assertEqual(db.call_count, 2)
            from backup import restore_applications as restore
            plan['run'] = RUN
            plan['cluster_uid'] = 'previous'
            plan['volumes'].append(dict(key='second'))
            db.side_effect = None
            db.reset_mock()
            pvc.reset_mock()
            with patch.object(ops.etcd, 'restore_test') as etcd, patch.object(ops.machines, 'restore_test') as guest:
                restore.verify_source_apps(value, state, store, RUN, plan, {})
                evidence = json.loads((state / 'rebuild-restore-verified.json').read_text())
                self.assertEqual((RUN, 'previous'), (evidence['run'], evidence['source_uid']))
                self.assertEqual(hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest(), evidence['source_hash'])
                self.assertEqual([c.args[2] for c in pvc.call_args_list], plan['volumes'])
                self.assertTrue(all(c.args[1] == RUN for c in pvc.call_args_list))
                db.assert_called_once_with(store, RUN, {}, plan['database'], 'isolated')
                guest.assert_not_called()
                etcd.assert_not_called()
                self.assertEqual(full.read_text(), 'unchanged')
            plan['cluster_uid'] = OWNER
            plan['volumes'] = [dict(namespace='homepage', name='data', key='first')]
            source = stack.enter_context(patch('game.minecraft.minecraft_backup.source', return_value=(store, plan)))
            for name in ('apps', 'configure_diagnostics', 'changes', 'open_store', 'run_backup', 'switch_volume', 'confirm'):
                stack.enter_context(patch.object(restore, name))
            stack.enter_context(patch.object(restore.volumes, 'check_identity'))
            restore.apps.SETTINGS.read_bytes.return_value = b'fixture'
            restore.confirm.side_effect = SetupError('cancel')
            with self.assertRaisesRegex(SetupError, 'cancel'):
                restore.restore(value, state, RUN)
            source.assert_called_once()
            restore.run_backup.assert_not_called()
            restore.switch_volume.assert_not_called()
            self.assertFalse((state / 'restore-pending.json').exists())

    ##################################################################################################################################################
    # test_game_switchメソッド
    # ゲームは世代とDBを照合し、承認後の中断から両PVCだけを戻す。
    ##################################################################################################################################################
    def test_game_switch(self):
        from backup import backup_operations as ops, restore_applications as restore
        from game.minecraft import minecraft_backup as game
        from validate.backup.test_backup import RUN, settings
        from security.ssh_keys import SetupError
        with tempfile.TemporaryDirectory() as directory, contextlib.ExitStack() as stack:
            state = Path(directory)
            value = settings()
            (state / 'cluster-uid').write_text(OWNER)
            folder = state / OWNER
            folder.mkdir()
            store = backup_store.Store(value, state, folder)
            items = [dict(namespace='minecraft', name=name + '-pvc', size='1Gi') for name in game.SERVER_NAMES]
            items.append(dict(name='mariadb-phpmyadmin-pvc', namespace='mariadb-phpmyadmin', size='1Gi'))
            summary = dict(identity='same', rows='one', samples='two')
            measure = stack.enter_context(patch.object(game, 'database_summary', return_value=summary))
            stack.enter_context(patch.object(game, 'new_run', return_value=RUN))
            stack.enter_context(patch.object(game, 'resource', return_value={'metadata': {'uid': OWNER}}))
            stack.enter_context(patch.object(game, 'kubectl'))
            stack.enter_context(patch.object(ops.volumes, 'inventory', return_value=items))
            for module in (game, ops, restore):
                stack.enter_context(patch.object(module, 'open_store', return_value=store))

            ##########################################################################################################################################
            # export 関数
            # 架空の転送結果を実際の目録へ渡す。
            ##########################################################################################################################################
            def export(current, run, name, *args, **kwargs):
                target = current.target(run, name)
                target.write_bytes(b'fixture')
                row = dict(ciphertext_sha256=game.checksum(target))
                target.with_suffix('.json').write_text(json.dumps(row))
                current.written[run, name] = row
            stack.enter_context(patch.object(game.GameStore, 'export', export))
            game.backup(value, state)
            stack.enter_context(patch('core.operations_runtime.Remote'))
            stack.enter_context(patch.object(ops.machines, 'capacity'))
            stack.enter_context(patch.object(ops, 'isolated_namespace', return_value='isolated'))
            for name in ('pod', 'release', 'check_identity'):
                stack.enter_context(patch.object(ops.volumes, name))
            stack.enter_context(patch.object(ops.volumes, 'content_digest', return_value='a' * 64))
            claims = {}
            markers = iter((b'empty', b'empty', b'empty', b'present', b'empty'))

            ##########################################################################################################################################
            # kubectl 関数
            # 隔離先のPVCと展開済みの状態を再現する。
            ##########################################################################################################################################
            def kubectl(*args, data=None):
                if 'exec' in args:
                    return SimpleNamespace(stdout=next(markers))
                if 'create' in args:
                    obj = json.loads(data)
                    name = obj['metadata']['name']
                    obj['metadata']['uid'] = 'uid-' + name
                    claims[name] = obj
                    return
                return SimpleNamespace(stdout=json.dumps(claims[args[4]]) if args[4] in claims else b'')
            stack.enter_context(patch.object(ops.volumes, 'kubectl', side_effect=kubectl))
            stack.enter_context(patch.object(ops.volumes, 'resource', side_effect=lambda kind, name, ns: claims[name]))
            load = stack.enter_context(patch.object(game.GameStore, 'restore', side_effect=[None, SetupError('second'), None]))
            with self.assertRaisesRegex(SetupError, 'second'):
                ops.verify_restore(value, state, RUN, allow_apps=True)
            progress = state / 'operations' / RUN / 'game-check.json'
            saved = json.loads(progress.read_text())
            self.assertEqual(list(saved['claims']), [game.SERVER_NAMES[0]])
            self.assertFalse((state / 'apps-verified.json').exists())
            for key in ('source_hash', 'run', 'source_uid'):
                progress.write_text(json.dumps(dict(saved, **{key: 'other'})))
                with self.assertRaises(SetupError):
                    ops.verify_restore(value, state, RUN, allow_apps=True)
            progress.write_text(json.dumps(saved))
            ops.verify_restore(value, state, RUN, allow_apps=True)
            self.assertEqual([c.args[1] for c in load.call_args_list], [game.SERVER_NAMES[0], game.SERVER_NAMES[1], game.SERVER_NAMES[1]])
            first = next(iter(claims.values()))['metadata']
            first['uid'] = 'replacement'
            with self.assertRaisesRegex(SetupError, 'PVC'):
                ops.verify_restore(value, state, RUN, allow_apps=True)
            self.assertFalse((state / 'apps-verified.json').exists())
            first['uid'] = 'uid-' + first['name']
            markers = iter((b'present', b'present'))
            ops.verify_restore(value, state, RUN, allow_apps=True)
            self.assertEqual(load.call_count, 3)
            for name in ('configure_diagnostics', 'apps', 'Quiesce', 'restore_volume', 'switch_volume', 'confirm', 'restore_logical_database', 'apply_secrets'):
                stack.enter_context(patch.object(restore, name))
            restore.apps.SETTINGS.read_bytes.return_value = b'fixture'
            save = stack.enter_context(patch.object(restore, 'run_backup', return_value='before'))
            stack.enter_context(patch('core.operations_runtime.operation_origin', return_value={}))
            measure.return_value = dict(summary, identity='different')
            with self.assertRaises(SetupError):
                restore.restore(value, state, RUN)
            restore.confirm.assert_not_called()
            measure.return_value = summary
            restore.confirm.side_effect = SetupError('cancel')
            with self.assertRaises(SetupError):
                restore.restore(value, state, RUN)
            save.assert_not_called()
            restore.confirm.side_effect = None
            restore.restore_volume.side_effect = [None, SetupError('interrupt'), None]
            with self.assertRaises(SetupError):
                restore.restore(value, state, RUN)
            restore.switch_volume.assert_not_called()
            measure.return_value = dict(summary, rows='updated')
            restore.confirm.side_effect = SetupError('decline changed database')
            with self.assertRaises(SetupError):
                restore.restore(value, state, RUN)
            restore.switch_volume.assert_not_called()
            restore.confirm.side_effect = None
            restore.restore(value, state, RUN)
            restore.Quiesce.return_value.stop.assert_called_with(database=False)
            for operation in (restore.restore_volume, restore.switch_volume):
                for call in operation.call_args_list:
                    self.assertIs(call.kwargs['owner'], restore.Quiesce.return_value)
            save.assert_called_once()
            self.assertEqual(restore.restore_volume.call_count, 3)
            self.assertEqual([c.args[0]['key'] for c in restore.switch_volume.call_args_list], list(game.SERVER_NAMES) * 2)
            restore.restore_logical_database.assert_not_called()
            restore.apply_secrets.assert_not_called()
            self.assertFalse((state / 'restore-pending.json').exists())
            with patch.object(restore, 'recovered_store', return_value=store), patch.object(store, 'read', side_effect=SetupError('no catalogue')):
                with self.assertRaisesRegex(SetupError, 'no catalogue'):
                    restore.restore(value, state, RUN, 'old')
                store.read.assert_called_once_with(RUN, 'catalogue')
            marker = folder / 'minecraft-six-hour' / RUN / 'complete.json'
            record = json.loads(marker.read_text())
            record['comparison']['identity'] = 'changed'
            marker.write_text(json.dumps(record))
            with self.assertRaises(SetupError):
                game.source(store, RUN, OWNER)

    ##################################################################################################################################################
    # test_complete_and_partial_deletion_keep_neighborsメソッド
    # ファイル削除直後の中断後も一覧を照合して完了し、隣の現クラスタを保持する。
    ##################################################################################################################################################
    def test_complete_and_partial_deletion_keep_neighbors(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder, neighbor = self.create_folder(Path(temporary))
            creation, files = backup_retired.validate_creation(folder, OWNER, OTHER)
            self.assertEqual(OTHER, creation)
            (folder / 'generation/data.gpg').unlink()
            backup_retired.remove_listed(folder, files)
            backup_retired.remove_listed(folder, files)
            self.assertFalse(folder.exists())
            self.assertEqual(b'current-cluster', (neighbor / 'keep').read_bytes())

    ##################################################################################################################################################
    # test_foreign_file_and_current_cluster_refuse_deletionメソッド
    # 現クラスタ、未知ファイル、所有印違いは削除計画を作れない。
    ##################################################################################################################################################
    def test_foreign_file_and_current_cluster_refuse_deletion(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder, _ = self.create_folder(Path(temporary))
            with self.assertRaises(backup_retired.SetupError):
                backup_retired.validate_creation(folder, OWNER, OWNER)
            (folder / 'unmanaged').write_bytes(b'keep')
            with self.assertRaises(backup_retired.SetupError):
                backup_retired.validate_creation(folder, OWNER, OTHER)
            (folder / 'unmanaged').unlink()
            (folder / 'owner.json').write_text('{}')
            with self.assertRaises(backup_retired.SetupError):
                backup_retired.validate_creation(folder, OWNER, OTHER)
            self.assertTrue((folder / 'generation/data.gpg').exists())

    ##################################################################################################################################################
    # test_change_after_confirmation_blocks_every_deletionメソッド
    # 確認後に内容が変わった場合、記録済みの他のファイルも消す前に停止する。
    ##################################################################################################################################################
    def test_change_after_confirmation_blocks_every_deletion(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder, _ = self.create_folder(Path(temporary))
            _, files = backup_retired.validate_creation(folder, OWNER, OTHER)
            (folder / 'generation/data.gpg').write_bytes(b'changed')
            with self.assertRaises(backup_retired.SetupError):
                backup_retired.remove_listed(folder, files)
            self.assertTrue((folder / 'owner.json').exists())

    ##################################################################################################################################################
    # test_unknown_file_guard_mutation_is_detectedメソッド
    # 一覧外を拒否する条件をわざと外すと、拒否試験が失敗する。
    ##################################################################################################################################################
    def test_unknown_file_guard_mutation_is_detected(self):
        import inspect
        source = inspect.getsource(backup_retired.validate_creation)
        mutant = source.replace('if set(files) - allowed:', 'if False:')
        self.assertNotEqual(source, mutant)
        namespace = dict(vars(backup_retired))
        exec(compile(mutant, 'mutation', 'exec'), namespace)
        with tempfile.TemporaryDirectory() as temporary:
            folder, _ = self.create_folder(Path(temporary))
            (folder / 'unmanaged').write_bytes(b'keep')
            with self.assertRaises(AssertionError):
                with self.assertRaises(backup_retired.SetupError):
                    namespace['validate_creation'](folder, OWNER, OTHER)

    ##################################################################################################################################################
    # test_cleanup_entry_requires_confirmation_and_resumes_same_folderメソッド
    # 入口で新環境の退避と承認を確認し、部分削除後は同じ記録だけで再開する。
    ##################################################################################################################################################
    def test_cleanup_entry_requires_confirmation_and_resumes_same_folder(self):
        from backup import backup_operations
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            folder, neighbor = self.create_folder(root)
            state = root / 'state'
            state.mkdir()
            settings_file = root / 'settings'
            settings_file.write_bytes(b'synthetic-settings')
            digest = backup_store.checksum(settings_file)
            (state / 'cluster-uid').write_text(OTHER)
            (state / 'restore-verified.json').write_text(json.dumps(dict(run='fixture-run', settings_sha256=digest)))
            store = SimpleNamespace(read=lambda *args: json.dumps(dict(cluster_uid=OTHER, full=True, backup_complete=True, settings_sha256=digest)))
            original_remove = backup_retired.remove_listed
            fail = [True]

            ##########################################################################################################################################
            # remove 関数
            # 承認済みの1ファイルを消した所で中断し、再実行だけを最後まで通す。
            ##########################################################################################################################################
            def remove(path, files):
                if fail.pop() if fail else False:
                    (path / 'generation/data.gpg').unlink()
                    raise OSError('interrupted')
                original_remove(path, files)
            with patch.object(backup_retired, 'SETTINGS', settings_file), patch.object(backup_store, 'MOUNT', root), patch.object(backup_retired, 'mount_store', return_value=folder), patch.object(backup_operations, 'open_store', return_value=store), patch.object(backup_retired, 'share_identity', return_value='fixture-share'), patch('builtins.print'):
                with patch.object(backup_retired, 'confirm', side_effect=backup_retired.SetupError('declined')):
                    with self.assertRaises(backup_retired.SetupError):
                        backup_retired.cleanup({}, state, OWNER)
                self.assertTrue((folder / 'generation/data.gpg').exists())
                self.assertFalse((state / ('retired-backup-' + OWNER + '.json')).exists())
                with patch.object(backup_retired, 'confirm') as confirm, patch.object(backup_retired, 'remove_listed', side_effect=remove):
                    with self.assertRaises(OSError):
                        backup_retired.cleanup({}, state, OWNER)
                    backup_retired.cleanup({}, state, OWNER)
                    backup_retired.cleanup({}, state, OWNER)
                    confirm.assert_called_once()
                self.assertFalse(folder.exists())
                self.assertTrue((neighbor / 'keep').exists())
                saved = json.loads((state / ('retired-backup-' + OWNER + '.json')).read_text())
                self.assertTrue(saved['completed'])
                with self.assertRaises(backup_retired.SetupError):
                    backup_retired.cleanup({}, state, OTHER)


if __name__ == '__main__':
    unittest.main()
