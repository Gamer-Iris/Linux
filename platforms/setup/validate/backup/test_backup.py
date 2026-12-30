######################################################################################################################################################
# ファイル   : test_backup.py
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
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backup import backup_store as storage
from backup import backup_operations as operations
from backup import backup_volumes as volumes
from backup import backup_database as database
from backup import backup_etcd as etcd
from backup import backup_virtual_machines as machines
from core import operations_runtime as runtime
from security.ssh_keys import SetupError
from validate.crosscutting.test_validate_settings import valid_settings

RUN = '20270102T000000Z-12345678'


######################################################################################################################################################
# settings 関数
# 外部SMBと暗号化用の架空値を備えた試験設定を作る。
######################################################################################################################################################
def settings():
    value = valid_settings()
    value['backup'] = {
        'smb_server': '192.168.11.60', 'smb_share': 'Backup', 'smb_username': 'fixture', 'smb_password': 'synthetic-only', 'key_passphrase': 'synthetic-key-passphrase-for-test',
        'minimum_free_gib': 10, 'keep_daily': 7, 'keep_weekly': 4
    }
    value['databases']['root_password'] = 'synthetic-database-test-password'
    return value


######################################################################################################################################################
# BackupStoreTestsクラス
# 保存先検査と転送の成功判定、既存世代の保護を確認する。
######################################################################################################################################################
class BackupStoreTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_incomplete_writeメソッド
    # 暗号化の終了後に平文が一致しない世代を確定しない。
    ##################################################################################################################################################
    def test_incomplete_write(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = storage.Store(settings(), root / 'state', root / 'external')
            store.folder.mkdir()
            target = store.target(RUN, 'database')

            ##########################################################################################################################################
            # stream 関数
            # 保存先が短い内容を返す場合を再現する。
            ##########################################################################################################################################
            def stream(producer, consumer, **options):
                if '--output' in consumer:
                    Path(consumer[consumer.index('--output') + 1]).write_bytes(b'partial')
                    return dict(plaintext_sha256='original', plaintext_bytes=10)
                self.assertEqual(consumer, ['cat'])
                return dict(plaintext_sha256='short', plaintext_bytes=9)

            with patch.object(store, 'passphrase', return_value=b''), patch.object(storage, 'transfer', side_effect=stream) as transfer:
                with self.assertRaisesRegex(SetupError, 'checksum'):
                    store.export(RUN, 'database', ['fixture'])
                self.assertEqual(transfer.call_count, 2)
                self.assertFalse(target.exists())

    ##################################################################################################################################################
    # test_three_databases_reach_backup_catalogueメソッド
    # 現在の3DBを照合へ渡し、重複とSQLへ渡せない名前では読取りを始めない。
    ##################################################################################################################################################
    def test_three_databases_reach_backup_catalogue(self):
        value = settings()
        expected = [value['databases']['database' + str(index)]['databasename'] for index in (1, 2, 3)]
        query = Mock(side_effect=lambda text: '2' if text.startswith('SELECT COUNT') else 'sample' if text.startswith('SELECT TABLE_NAME') else 'schema')
        self.assertEqual(expected, database.names(value))
        self.assertEqual(set(expected), set(database.catalogue(value, query=query)))
        self.assertEqual(9, query.call_count)
        for invalid in (expected[0], 'bad-name', 'unsafe;DROP', ''):
            changed = copy.deepcopy(value)
            changed['databases']['database2']['databasename'] = invalid
            query.reset_mock()
            with self.subTest(invalid=invalid), self.assertRaises(SetupError):
                database.catalogue(changed, query=query)
            query.assert_not_called()

    ##################################################################################################################################################
    # test_external_store_rejects_cluster_service_root_or_weak_keyメソッド
    # 内部host・不正共有・弱い鍵・不正保管数・音楽共有との重複を拒否する。
    ##################################################################################################################################################
    def test_external_store_rejects_cluster_service_root_or_weak_key(self):
        value = settings()
        self.assertEqual([], storage.validate(value))
        for key, wrong in [
            ('smb_server', value['nodes']['control_plane'][0]['ip']), ('smb_server', '127.0.0.1'),
            ('smb_share', '/'), ('smb_share', '/safe/../other'), ('key_passphrase', 'short'), ('keep_daily', 0)
        ]:
            with self.subTest(key=key, wrong=wrong):
                changed = copy.deepcopy(value)
                changed['backup'][key] = wrong
                self.assertTrue(storage.validate(changed))
        value['safety']['protected_hosts'] = [{'name': 'protected-fixture', 'ip': value['backup']['smb_server']}]
        self.assertEqual([], storage.validate(value))
        value['smb'] = {'ip': value['backup']['smb_server'], 'share': value['backup']['smb_share'].lower()}
        self.assertTrue(storage.validate(value))

    ##################################################################################################################################################
    # test_pipe_handles_large_stdin_without_deadlock_and_checks_both_processesメソッド
    # 大量の標準入力を詰まらず転送し、生産側・消費側の失敗をどちらも検出する。
    ##################################################################################################################################################
    def test_pipe_handles_large_stdin_without_deadlock_and_checks_both_processes(self):
        payload = b'synthetic-binary-fixture\0' * 100000
        producer = [sys.executable, '-c', 'import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())']
        consumer = [sys.executable, '-c', 'import sys; sys.stdin.buffer.read()']
        result = storage.transfer(producer, consumer, producer_input=payload, consumer_prefix=b'synthetic-prefix\n', timeout=20)
        self.assertEqual(len(payload), result['plaintext_bytes'])
        self.assertEqual(hashlib.sha256(payload).hexdigest(), result['plaintext_sha256'])
        for failure in ('producer', 'consumer'):
            bad = [sys.executable, '-c', 'import sys; sys.stdin.buffer.read(); sys.exit(7)']
            with self.subTest(failure=failure), self.assertRaises(SetupError):
                storage.transfer(bad if failure == 'producer' else producer, bad if failure == 'consumer' else consumer, producer_input=b'fixture', timeout=10)

    ##################################################################################################################################################
    # test_empty_stream_or_timeout_is_not_a_backupメソッド
    # 空の出力や時間切れを成功したバックアップとして扱わないことを確かめる。
    ##################################################################################################################################################
    def test_empty_stream_or_timeout_is_not_a_backup(self):
        empty = [sys.executable, '-c', 'pass']
        sink = [sys.executable, '-c', 'import sys; sys.stdin.buffer.read()']
        with self.assertRaises(SetupError):
            storage.transfer(empty, sink, timeout=2)
        sleeping = [sys.executable, '-c', 'import time; time.sleep(60)']
        with self.assertRaises(SetupError):
            storage.transfer(sleeping, sink, timeout=.2)

    ##################################################################################################################################################
    # test_corrupt_archive_never_starts_decryption_or_consumerメソッド
    # 既存アーカイブの破損時に復号・復元・上書きを始めないことを確かめる。
    ##################################################################################################################################################
    def test_corrupt_archive_never_starts_decryption_or_consumer(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = storage.Store(settings(), root / 'state', root / 'external')
            store.folder.mkdir()
            path = store.target(RUN, 'database')
            path.write_bytes(b'corrupted')
            path.with_suffix('.json').write_text(json.dumps({'ciphertext_sha256': 'a'*64}))
            with patch.object(storage, 'transfer') as transfer, self.assertRaises(SetupError):
                store.restore(RUN, 'database', ['fixture-consumer'])
            transfer.assert_not_called()
            with patch.object(storage, 'transfer') as transfer, self.assertRaises(SetupError):
                store.export(RUN, 'database', ['fixture-producer'])
            transfer.assert_not_called()

    ##################################################################################################################################################
    # test_existing_valid_archive_is_not_replaced_and_path_escape_is_refusedメソッド
    # 検証済みの既存世代は使い回し、不正な世代名や対象名で領域外へ出られない。
    ##################################################################################################################################################
    def test_existing_valid_archive_is_not_replaced_and_path_escape_is_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = storage.Store(settings(), root / 'state', root / 'external')
            store.folder.mkdir()
            path = store.target(RUN, 'database')
            path.write_bytes(b'existing')
            record = {'ciphertext_sha256': hashlib.sha256(b'existing').hexdigest()}
            path.with_suffix('.json').write_text(json.dumps(record))
            with patch.object(storage, 'transfer') as transfer:
                self.assertEqual(record, store.export(RUN, 'database', ['fixture']))
            transfer.assert_not_called()
            for run, name in [('../other', 'database'), (RUN, '../other'), (RUN, 'Database')]:
                with self.assertRaises(SetupError):
                    store.target(run, name)


######################################################################################################################################################
# BackupTargetTestsクラス
# 退避・復元対象の取り違えと、不完全な完了記録を防ぐことを確認する。
######################################################################################################################################################
class BackupTargetTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_legacy_sidecar_cannot_prune_data_without_confirmationメソッド
    # Minecraftの旧バックアップsidecarと自動削除設定がないことを確かめる。
    ##################################################################################################################################################
    def test_legacy_sidecar_cannot_prune_data_without_confirmation(self):
        import yaml
        root = Path(__file__).resolve().parents[4]
        path = (Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/minecraft/minecraft-deployment.yml')
        deployments = [item for item in yaml.safe_load_all(path.read_text(encoding='utf-8')) if item and item.get('kind') == 'Deployment']
        self.assertEqual({'minecraft-server1', 'minecraft-server2'}, {item['metadata']['name'] for item in deployments})
        for deployment in deployments:
            containers = deployment['spec']['template']['spec']['containers']
            self.assertFalse(any('mc-backup' in item['image'] for item in containers))
            self.assertFalse(any(variable['name'].startswith('PRUNE_BACKUPS') for item in containers for variable in item.get('env', [])))

    ##################################################################################################################################################
    # test_backup_failure_resumes_apps_and_never_marks_incomplete_generation_completeメソッド
    # 各段階の失敗でアプリ復帰を試み、不完全世代を完了にせず再実行で取り直す。
    ##################################################################################################################################################
    def test_backup_failure_resumes_apps_and_never_marks_incomplete_generation_complete(self):
        for failure in ('database', 'volume', 'configuration', 'vm', 'resume'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
                state = Path(temp)
                source = state / 'settings.yml'
                source.write_bytes(b'synthetic-settings')
                (state / 'cluster-uid').write_text('synthetic-cluster')
                stack.enter_context(patch.object(operations, 'SETTINGS', source))
                stack.enter_context(patch('backup.degraded.records', return_value={}))
                stack.enter_context(patch('backup.degraded.signature', return_value='fixture'))
                store = Mock()
                stack.enter_context(patch.object(operations, 'open_store', return_value=store))
                stack.enter_context(patch.object(operations, 'Remote'))
                quiet = Mock()
                stack.enter_context(patch.object(operations, 'Quiesce', return_value=quiet))
                stack.enter_context(patch.object(volumes, 'inventory', return_value=[{'key': 'pvc-fixture', 'namespace': 'mariadb-phpmyadmin', 'name': 'mariadb-phpmyadmin-pvc', 'size': '10Gi'}]))
                stack.enter_context(patch.object(volumes, 'release_readonly'))
                methods = {
                    'database': stack.enter_context(patch.object(database, 'export', return_value={})),
                    'volume': stack.enter_context(patch.object(volumes, 'export')),
                    'configuration': stack.enter_context(patch.object(operations, 'host_configs')),
                    'vm': stack.enter_context(patch.object(machines, 'export', return_value=[])),
                    'resume': quiet.resume,
                }
                stack.enter_context(patch.object(etcd, 'export', return_value={'snapshot': {}}))
                stack.enter_context(patch.object(operations, 'resource', return_value={'items': [{'metadata': {'labels': {'sealedsecrets.bitnami.com/sealed-secrets-key': 'active'}}, 'data': {'tls.key': 'Zml4dHVyZQ=='}}]}))
                methods[failure].side_effect = SetupError('synthetic-interruption')
                with self.assertRaises(SetupError):
                    operations.run_backup(settings(), state, full=True)
                self.assertTrue(list((state / 'operations').glob('*/backup-incomplete.json')))
                self.assertFalse((state / 'latest-full-backup').exists())
                self.assertFalse(list((state / 'operations').glob('*/backup-complete.json')))
                quiet.resume.assert_called()
                database_count = methods['database'].call_count
                methods[failure].side_effect = None
                run = operations.run_backup(settings(), state, full=True)
                self.assertFalse((state / 'backup-pending.json').exists())
                self.assertEqual(run, (state / 'latest-full-backup').read_text().strip())
                self.assertGreater(methods['database'].call_count, database_count)

    ##################################################################################################################################################
    # test_virtual_machine_targets_exclude_protected_hosts_and_idsメソッド
    # 保護VM・誤った配置・保護IDへの復元をリモート操作前に拒否する。
    ##################################################################################################################################################
    def test_virtual_machine_targets_exclude_protected_hosts_and_ids(self):
        value = settings()
        self.assertEqual({101, 201, 301}, {row[0] for row in machines.TARGETS})
        for vmid, node in [(401, 'pve-04'), (501, 'pve-05'), (101, 'pve-02')]:
            with self.assertRaises(SetupError):
                machines.guard(value, vmid, node)
        remote = Mock()
        with self.assertRaises(SetupError):
            machines.restore_test(Mock(), remote, RUN, value, {'vmid': 101, 'node': 'pve-01', 'restore_vmid': 401})
        remote.assert_not_called()

    ##################################################################################################################################################
    # test_music_disabledメソッド
    # 音楽が無効でもデータベースとゲームの退避先を必須とすることを確かめる。
    ##################################################################################################################################################
    def test_music_disabled(self):
        from backup.backup_store import validate
        config = settings()
        config['features'] = {'smb': False}
        config['backup']['smb_share'] = ''
        self.assertIn('backup.smb_share', validate(config))
        driver = 'rook-ceph.cephfs.csi.ceph.com'
        cluster = {'clusterID': 'rook-ceph-external'}
        names = {'minecraft': ['minecraft-proxy', 'minecraft-server1', 'minecraft-server2'], 'mariadb-phpmyadmin': ['mariadb-phpmyadmin']}
        claims = {}
        resources = {('storageclass', 'ceph'): dict(provisioner=driver, parameters=cluster)}
        for namespace in volumes.NAMESPACES:
            claims[namespace] = []
            for name in names.get(namespace, []):
                metadata = dict(name=name + '-pvc', uid=name, namespace=namespace)
                spec = dict(volumeName=name, storageClassName='ceph', resources={'requests': {'storage': '1Gi'}})
                claims[namespace].append(dict(metadata=metadata, spec=spec, status={'phase': 'Bound'}))
                csi = dict(driver=driver, volumeAttributes=cluster, volumeHandle=name)
                resources['pv', name] = dict(metadata=metadata, spec=dict(csi=csi, claimRef=metadata))
        with patch.object(volumes, 'resource', side_effect=lambda kind, name=None, namespace=None: {'items': claims[namespace]} if kind == 'pvc' else resources[kind, name]) as read:
            self.assertEqual(4, len(volumes.inventory(config)))
            self.assertNotIn('navidrome', [call.kwargs.get('namespace') for call in read.call_args_list])
            config['features']['smb'] = True
            with self.assertRaisesRegex(SetupError, '音楽PVC'):
                volumes.inventory(config)
            config['features']['smb'] = False
            claims['minecraft'].pop()
            with self.assertRaisesRegex(SetupError, '必須アプリ'):
                volumes.inventory(config)

    ##################################################################################################################################################
    # test_foreign_pvc_identity_stops_before_creating_helperメソッド
    # PVCのUID不一致で補助Podを作る前に停止することを確かめる。
    ##################################################################################################################################################
    def test_foreign_pvc_identity_stops_before_creating_helper(self):
        claim = {'metadata': {'uid': 'changed'}, 'spec': {'volumeName': 'fixture'}}
        volume = {'metadata': {'uid': 'pv'}, 'spec': {'csi': {'volumeHandle': 'handle'}}}
        item = {'namespace': 'minecraft', 'name': 'minecraft-server1-pvc', 'uid': 'original', 'pv_uid': 'pv', 'handle': 'handle'}
        with patch.object(volumes, 'resource', side_effect=[claim, volume]), patch.object(volumes, 'pod') as create, self.assertRaises(SetupError):
            volumes.export(Mock(), RUN, item)
        create.assert_not_called()

    ##################################################################################################################################################
    # test_writing_helper_cannot_mount_production_namespaceメソッド
    # 本番namespaceに書き込み可能な復元Podを作らないことを確かめる。
    ##################################################################################################################################################
    def test_writing_helper_cannot_mount_production_namespace(self):
        with patch.object(volumes, 'kubectl') as call, self.assertRaises(SetupError):
            volumes.pod('minecraft', 'minecraft-server1-pvc', RUN, writable=True)
        call.assert_not_called()

    ##################################################################################################################################################
    # test_read_only_helper_has_no_service_account_or_host_mountsメソッド
    # 退避Podは読み取り専用で、API認証やhostPathを持たないことを確かめる。
    ##################################################################################################################################################
    def test_read_only_helper_has_no_service_account_or_host_mounts(self):
        ##############################################################################################################################################
        # call 関数
        # Pod作成用kubectlに空の正常応答を返し、送信本文の検査を可能にする。
        ##############################################################################################################################################
        def call(*args, **kwargs):
            return types.SimpleNamespace(stdout=b'')
        with patch.object(volumes, 'kubectl', side_effect=call) as command:
            volumes.pod('minecraft', 'minecraft-server1-pvc', RUN)
        payload = json.loads(next(call.kwargs['data'] for call in command.call_args_list if 'data' in call.kwargs))
        self.assertFalse(payload['spec']['automountServiceAccountToken'])
        self.assertTrue(payload['spec']['volumes'][0]['persistentVolumeClaim']['readOnly'])
        self.assertTrue(payload['spec']['containers'][0]['volumeMounts'][0]['readOnly'])
        self.assertFalse(any('hostPath' in item for item in payload['spec']['volumes']))

    ##################################################################################################################################################
    # test_foreign_helper_is_never_deleted_or_reusedメソッド
    # 別の実行が作った補助Podは削除も再利用もしないことを確かめる。
    ##################################################################################################################################################
    def test_foreign_helper_is_never_deleted_or_reused(self):
        old = {'metadata': {'annotations': {'linux-setup-run': 'foreign'}}}
        with patch.object(volumes, 'kubectl', return_value=types.SimpleNamespace(stdout=json.dumps(old).encode())) as commands, self.assertRaises(SetupError):
            volumes.pod('minecraft', 'minecraft-server1-pvc', RUN)
        self.assertEqual(1, commands.call_count)
        with patch.object(volumes, 'resource', return_value=old), patch.object(volumes, 'kubectl') as commands, self.assertRaises(SetupError):
            volumes.release('minecraft', RUN)
        commands.assert_not_called()

    ##################################################################################################################################################
    # test_wrong_etcd_node_stops_before_snapshot_or_sshメソッド
    # etcdの配置先が違えばsnapshotもSSHも始めないことを確かめる。
    ##################################################################################################################################################
    def test_wrong_etcd_node_stops_before_snapshot_or_ssh(self):
        remote = Mock()
        value = {'spec': {'nodeName': 'ubuntu-201'}, 'metadata': {'labels': {'component': 'etcd'}}}
        with patch.object(etcd, 'resource', return_value=value), patch.object(etcd, 'kubectl') as commands, self.assertRaises(SetupError):
            etcd.export(Mock(), remote, RUN, settings())
        remote.assert_not_called()
        commands.assert_not_called()

    ##################################################################################################################################################
    # test_database_restore_never_targets_productionメソッド
    # DBの復元検査に本番namespaceを指定できないことを確かめる。
    ##################################################################################################################################################
    def test_database_restore_never_targets_production(self):
        with patch.object(database, 'kubectl') as commands, self.assertRaises(SetupError):
            database.restore_test(Mock(), RUN, settings(), {}, 'mariadb-phpmyadmin')
        commands.assert_not_called()

    ##################################################################################################################################################
    # test_quiesce_refuses_changed_uid_before_scaling_anythingメソッド
    # 停止対象UIDが保存値と違えばreplicas変更より先に拒否することを確かめる。
    ##################################################################################################################################################
    def test_quiesce_refuses_changed_uid_before_scaling_anything(self):
        with tempfile.TemporaryDirectory() as temp:
            quiet = runtime.Quiesce(settings(), Path(temp), RUN)
            quiet.saved = {'applications': {}, 'crons': [], 'workloads': [{'kind': 'deployments', 'namespace': 'homepage', 'name': 'homepage', 'uid': 'original', 'replicas': 1}]}
            with patch.object(runtime, 'resource', return_value={'metadata': {'uid': 'changed'}}), patch.object(runtime, 'kubectl') as commands, self.assertRaises(SetupError):
                quiet.stop()
            commands.assert_not_called()

    ##################################################################################################################################################
    # test_restore_evidence_is_not_written_after_failed_volume_checkメソッド
    # PVCの復元検査が失敗したら復元確認済みの記録を作らないことを確かめる。
    ##################################################################################################################################################
    def test_restore_evidence_is_not_written_after_failed_volume_check(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state = Path(temp)
            (state / 'cluster-uid').write_text('fixture')
            plan = {'backup_complete': True, 'full': True, 'cluster_uid': 'fixture', 'volumes': [{}]}
            store = Mock()
            store.read.side_effect = [b'{}']
            stack.enter_context(patch('backup.degraded.source_plan', return_value=plan))
            stack.enter_context(patch.object(operations, 'open_store', return_value=store))
            stack.enter_context(patch.object(operations, 'Remote'))
            stack.enter_context(patch.object(machines, 'capacity'))
            stack.enter_context(patch.object(operations, 'isolated_namespace', return_value='linux-restore-fixture'))
            stack.enter_context(patch.object(volumes, 'restore_test', side_effect=SetupError('fixture')))
            with self.assertRaises(SetupError):
                operations.verify_restore(settings(), state, RUN)
            self.assertFalse((state / 'restore-verified.json').exists())


if __name__ == '__main__':
    unittest.main()
