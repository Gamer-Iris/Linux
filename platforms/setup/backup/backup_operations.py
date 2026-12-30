######################################################################################################################################################
# ファイル   : backup_operations.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Coordinate resumable backups and independent restore checks without exposing secrets."""
import base64
import datetime
import hashlib
import json
from pathlib import Path
import re
import secrets
import tempfile
import time

import yaml
from apps import ROOT, SETTINGS, kubectl, resource
from core.automation_runtime import command; from core.automation_runtime import private_write
from backup.backup_store import Store; from backup.backup_store import mount_store; from backup.backup_store import RUN_PATTERN
from core.operations_runtime import Quiesce; from core.operations_runtime import Remote
from security.ssh_keys import SetupError; from security.ssh_keys import with_values
from backup import backup_database as database
from backup import backup_etcd as etcd
from backup import backup_virtual_machines as machines
from backup import backup_volumes as volumes


######################################################################################################################################################
# new_run 関数
# UTC日時と乱数で、並ぶ世代を区別できる識別子を作る。
# @return 値                  : 保存世代の文字列
######################################################################################################################################################
def new_run():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ-') + secrets.token_hex(4)


######################################################################################################################################################
# open_store 関数
# 現在のクラスタ用SMB保存先を検証し、復号鍵の退避と復号確認を済ませる。
# @param  settings           : 保存先設定
# @param  state              : クラスタUIDと鍵の保存先
# @param  cleanup            : 既存世代の整理だけに使う指定
# @return 値                  : 所有と鍵を照合したStore
######################################################################################################################################################
def open_store(settings, state, *, cleanup=False):
    uid = (state / 'cluster-uid').read_text().strip()
    store = Store(settings, state, mount_store(settings, uid, cleanup=cleanup))
    store.initialize_key(cleanup=cleanup)
    store.read_only = cleanup
    return store


######################################################################################################################################################
# host_configs 関数
# 通常は9台、縮退時は管理VMだけの構成を退避する。
# @param  store              : 暗号化先
# @param  remote             : 接続先を固定したSSH窓口
# @param  run                : 保存世代
# @return なし
# @note   各ホストの収集データは直接暗号化する。
######################################################################################################################################################
def host_configs(store, remote, run):
    for node in (['ubuntu-101'] if getattr(store, 'degraded', False) is True else sorted(remote.hosts)):
        user = remote.hosts[node]['user']
        script = with_values(
            r'''
home=$(getent passwd "$USER_NAME" | cut -d: -f6)
[ "$home" = "/home/$USER_NAME" ] && [ -d "$home/.ssh" ] && [ ! -L "$home/.ssh" ]
paths=(etc/ssh etc/hosts etc/ufw etc/systemd/system etc/network etc/netplan etc/fstab etc/passwd etc/group etc/shadow etc/gshadow root/.ssh "home/$USER_NAME/.ssh" var/lib/linux-setup)
case "$NODE" in
    pve-01|pve-02|pve-03) paths+=(etc/pve etc/ceph);;
    ubuntu-101) paths+=(etc/kubernetes "home/$USER_NAME/.local/state/linux-setup/confirmation-automatic.json");;
esac
existing=()
for path in "${paths[@]}"; do
    if [ -e "/$path" ]; then existing+=("$path"); fi
done
tar --numeric-owner --acls --xattrs -cpf - -C / "${existing[@]}"
''', USER_NAME=user, NODE=node
        )
        argv, payload = remote.source(node, script, read_only=True)
        store.export(run, 'config-' + node, argv, data=payload)


######################################################################################################################################################
# recover_backup 関数
# 読取り専用のバックアップ停止状態だけを復旧し、データ変更中のロックは解除しない。
######################################################################################################################################################
def recover_backup(settings, state):
    pending = state / 'backup-pending.json'
    if not pending.exists():
        return
    plan = json.loads(pending.read_text())
    run = plan['run']
    if not re.fullmatch(RUN_PATTERN, run):
        raise SetupError('中断したバックアップの識別子が不正です')
    work = state / 'operations' / run
    for directory in [work] + sorted(work.glob('group-*')):
        record = directory / 'quiesce.json'
        if record.exists():
            saved = json.loads(record.read_text())
            if saved.get('purpose', 'backup') != 'backup' or saved.get('run', run) != run:
                raise SetupError('バックアップ以外の保守記録は自動で復帰しません')
            if saved.get('cluster_uid', plan.get('cluster_uid')) != resource('namespace', 'kube-system')['metadata']['uid']:
                raise SetupError('復帰先クラスタのUIDが記録と違います')
            try:
                for namespace in saved.get('applications', {}):
                    volumes.release_readonly(namespace, run)
            finally:
                if not (directory / 'resumed').exists():
                    quiet = Quiesce(settings, directory, run)
                    quiet.saved = saved
                    quiet.resume()
    plan['backup_complete'] = False
    plan['incomplete'] = True
    private_write(work / 'backup-incomplete.json', json.dumps(plan))
    pending.unlink()
    print('中断したバックアップのアプリと自動同期を復帰しました。不完全世代は完了として扱いません', flush=True)


######################################################################################################################################################
# current_full 関数
# 現在の合言葉と環境で認証できる全退避だけを再利用する。
######################################################################################################################################################
def current_full(settings, state, expected=None):
    from backup.offline_recovery import authenticate
    if (state / 'backup-pending.json').exists():
        return None
    try:
        run = (state / 'latest-full-backup').read_text().strip()
        if not re.fullmatch(RUN_PATTERN, run):
            return None
        uid = (state / 'cluster-uid').read_text().strip()
        plan = json.loads((state / 'operations' / run / 'backup-complete.json').read_text())
        authenticate(settings['backup']['key_passphrase'].encode() + b'\n', plan, uid, run, False)
        if plan.get('credential_pending') or plan.get('restore_pending'):
            return None
        if plan['full'] is True and (expected is None or expected == plan['settings_sha256']):
            return run
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


######################################################################################################################################################
# run_backup 関数
# 書込み元をグループごとに止めて退避し、全対象がそろった世代だけを完了として登録する。
# @param  settings           : 運用設定
# @param  state              : 状態保存先
# @param  full               : VMも含める指定
# @param  settings_content   : 保存する設定原本の差替え
# @param  degraded_host      : 縮退中の101の配置先
# @param  measurement        : 退避前後の比較結果
# @return 値 : 完了した世代の識別子。途中の障害では復帰を試し、不完全世代を残す
######################################################################################################################################################
def run_backup(settings, state, *, full=False, settings_content=None, degraded_host=None, measurement=None):
    settings_content = SETTINGS.read_bytes() if settings_content is None else settings_content
    recover_backup(settings, state)
    store = open_store(settings, state)
    if measurement is not None:
        from confirmation.run.confirmation_capture import observe
        from backup.degraded import snapshot
        before = observe(snapshot, store.folder)
    pending = state / 'backup-pending.json'
    plan = {
        'run': new_run(), 'full': full, 'settings_sha256': hashlib.sha256(settings_content).hexdigest(),
        'cluster_uid': (state / 'cluster-uid').read_text().strip(), 'volumes': volumes.inventory(settings),
        'complete_volumes': [], 'stops': []
    }
    credentials = state / 'credentials-complete.json'
    plan['credential_pending'] = (state / 'credentials-pending.json').exists()
    plan['restore_pending'] = (state / 'restore-pending.json').exists()
    if credentials.is_file():
        plan['credential_time'] = datetime.datetime.fromtimestamp(credentials.stat().st_mtime, datetime.timezone.utc).isoformat()
    if degraded_host:
        if full or degraded_host not in ('pve-02', 'pve-03'):
            raise SetupError('縮退退避の対象が不正です')
        store.degraded = True
        plan.update(host=degraded_host, omitted=sorted(set(Remote(settings).hosts) - {'ubuntu-101'}))
    run = plan['run']
    work = state / 'operations' / run
    work.mkdir(parents=True, mode=0o700, exist_ok=True)

    ##################################################################################################################################################
    # save 関数
    # 取得済みの対象と停止時間を中断記録へ保存し、次の起動で復帰できるようにする。
    # @return なし
    ##################################################################################################################################################
    def save():
        private_write(pending, json.dumps(plan))
    save()
    remote = Remote(settings)
    # MariaDBを共有する書込み元は一緒に止め、Navidromeは独立して扱う。
    # GrafanaとPrometheusの状態を含む監視用PVCは、時系列データの不整合を防ぐため停止中に複製する。
    groups = [
        ('database', ('minecraft', 'mariadb-phpmyadmin')),
        ('homepage', ('homepage',)), ('navidrome', ('navidrome',)), ('monitoring', ('monitoring',))
    ]
    try:
        from maintenance.optional_services import enabled
        for label, namespaces in groups:
            if label == 'navidrome' and not enabled(settings)['smb']:
                continue
            directory = work / ('group-' + label)
            directory.mkdir(mode=0o700, exist_ok=True)
            quiet = Quiesce(settings, directory, run, namespaces=namespaces)
            started = None
            stop_record = {'group': label, 'namespaces': namespaces}
            try:
                quiet.acquire()
                started = time.monotonic()
                stop_record['started_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                plan['stops'].append(stop_record)
                save()
                quiet.stop()
                if label == 'database':
                    plan['database'] = database.export(store, run, settings)
                    plan['database']['size'] = next(item['size'] for item in plan['volumes'] if item['name'] == 'mariadb-phpmyadmin-pvc')
                    quiet.stop(database=True)
                for item in plan['volumes']:
                    if item['namespace'] in namespaces:
                        volumes.export(store, run, item, save)
                        plan['complete_volumes'].append(item['key'])
                        save()
            finally:
                # acquireは台数や同期の変更前に全状態を記録する。
                if quiet.saved is not None or quiet.record.exists():
                    try:
                        for namespace in namespaces:
                            volumes.release_readonly(namespace, run)
                    finally:
                        quiet.resume()
                if started is not None:
                    stop_record['seconds'] = round(time.monotonic() - started, 3)
                    stop_record['resumed_at'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                save()
        if set(plan['complete_volumes']) != {item['key'] for item in plan['volumes']}:
            raise SetupError('停止と退避の対象外のPVCがあります。完了扱いにしません')
        # これらの資材は公開アプリを稼働させたまま複製する。
        plan['etcd'] = etcd.export(store, remote, run, settings)
        host_configs(store, remote, run)
        store.export(run, 'settings', ['cat'], data=settings_content)
        store.export(
            run, 'controller-state', [
                'tar', '--exclude=*.tar.gz', '--exclude=*.partial', '--exclude=artifacts', '--exclude=logs', '--exclude=confirmation-evidence',
                '-cpf', '-', '-C', str(state), '.'
            ]
        )
        keys = resource('secrets', namespace='sealed-secrets')['items']
        keys = [item for item in keys if 'sealedsecrets.bitnami.com/sealed-secrets-key' in item['metadata'].get('labels', {})]
        if not keys or any('tls.key' not in item.get('data', {}) for item in keys):
            raise SetupError('Sealed Secretsの復号鍵がありません')
        plan['sealed_fingerprints'] = fingerprints(keys)
        plan['sealed_expected'] = {}
        for namespace in ('minecraft', 'homepage'):
            secret = resource('secret', namespace + '-secret', namespace)
            if secret.get('data'):
                plan['sealed_expected'][namespace] = secret_summary(secret['data'])
        store.export(run, 'sealed-keys', ['cat'], data=json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': keys}).encode())
        if full:
            plan['vms'] = machines.export(store, remote, run, settings)
        from backup import degraded
        if degraded_host:
            degraded.verify(settings, state, store, plan)
        plan['backup_complete'] = True
        plan['records'] = degraded.records(store, run, plan)
        plan['authentication'] = degraded.signature(store, plan)
        store.export(run, 'catalogue', ['cat'], data=json.dumps(plan).encode())
        if degraded_host:
            private_write(work / 'degraded-complete.json', json.dumps(plan))
            private_write(state / 'latest-degraded-backup', run + '\n')
        else:
            private_write(state / ('latest-full-backup' if full else 'latest-backup'), run + '\n')
            private_write(work / 'backup-complete.json', json.dumps(plan))
        pending.unlink()
    except BaseException:
        plan['backup_complete'] = False
        private_write(work / 'backup-incomplete.json', json.dumps(plan))
        # レプリカの復帰に失敗しても記録を残し、起動時に再試行する。
        recover_backup(settings, state)
        raise
    warning = state / 'reader-warning.json'
    try:
        store.install_reader(remote, run, plan.get('vms', []))
        warning.unlink(missing_ok=True)
    except Exception:
        from backup.degraded import notice
        message = '退避完了。復旧ツール未配布または全退避なし。次の退避時に再試行します'
        print(message, flush=True)
        try:
            private_write(warning, json.dumps({'run': run}))
        except (OSError, SetupError):
            print('復旧ツールの警告を保存できません', flush=True)
        notice(settings, state, 'recovery-reader', 'WARNING', message)
    # 保持期限の処理に失敗しても完成済みのアーカイブは有効とする。
    # 処理自体の失敗は共通の通知処理から報告する。
    if not degraded_host and settings['backup'].get('auto_prune', False):
        from backup.backup_cleanup import prune
        prune(settings, state, automatic=True, after_full=full)
    if not degraded_host:
        (state / 'degraded-failures').unlink(missing_ok=True)
    print('外部バックアップが完了しました。識別子: ' + run, flush=True)
    if measurement is not None and before is not None:
        after = observe(snapshot, store.folder)
        if after is not None:
            measurement.update(sync=before[0] == after[0], deleted=len(before[1] - after[1]))
    return run


######################################################################################################################################################
# isolated_namespace 関数
# 所有印付きの復元検査namespaceを作り、全方向の通信遮断を適用して再確認する。
# @param  run                : 検査する世代
# @param  uid                : 元クラスタの識別子
# @return 値                  : 検査用namespace名。別所有者の同名領域は拒否する
######################################################################################################################################################
def isolated_namespace(run, uid):
    namespace = 'linux-restore-' + run.lower()
    annotation = {'linux-setup-purpose': 'restore-check', 'linux-source-cluster': uid, 'linux-setup-run': run}
    labels = {'pod-security.kubernetes.io/enforce': 'baseline'}
    old = kubectl('get', 'namespace', namespace, '--ignore-not-found', '-o', 'json').stdout
    if old:
        value = json.loads(old)
        if any(value['metadata'].get('annotations', {}).get(key) != item for key, item in annotation.items()):
            raise SetupError('同名の復元検査namespaceが別の環境のものです')
        if any(value['metadata'].get('labels', {}).get(key) != item for key, item in labels.items()):
            raise SetupError('復元検査namespaceのPod Securityがbaselineではありません')
    else:
        value = {'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': namespace, 'annotations': annotation, 'labels': labels}}
        kubectl('create', '-f', '-', data=json.dumps(value).encode())
    policies = resource('networkpolicies', namespace=namespace)['items']
    if any(item['metadata']['name'] != 'isolate-restore' for item in policies):
        raise SetupError('復元検査namespaceに別の通信許可があります。復元しません')
    policy = {
        'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy', 'metadata': {'name': 'isolate-restore', 'namespace': namespace},
        'spec': {'podSelector': {}, 'policyTypes': ['Ingress', 'Egress'], 'ingress': [], 'egress': []}
    }
    kubectl('apply', '-f', '-', data=json.dumps(policy).encode())
    actual = resource('networkpolicy', 'isolate-restore', namespace)['spec']
    if actual.get('podSelector') != {} or set(actual.get('policyTypes', [])) != {'Ingress', 'Egress'} or actual.get('ingress') or actual.get('egress'):
        raise SetupError('復元検査namespaceの通信遮断を確認できません')
    return namespace


######################################################################################################################################################
# verify_sealed_key 関数
# 外部バックアップのSealed Secrets復号鍵が、現在の暗号化資材を復号できるか照合する。
# @param  store              : 復元元
# @param  run                : 保存世代
# @param  state              : 所有者限定の一時ファイル先
# @return なし
# @note   復号したSecretが現在の内容と違えば停止する。
######################################################################################################################################################
def verify_sealed_key(store, run, state):
    keys = json.loads(store.read(run, 'sealed-keys'))['items']
    # 実際の暗号化資源で復旧用の復号処理を確認する。
    # 復元した鍵と生成したSecretはどちらも表示しない。
    encrypted = resource('sealedsecrets', namespace='minecraft')['items']
    encrypted += resource('sealedsecrets', namespace='homepage')['items']
    expected = {('minecraft', 'minecraft-secret'), ('homepage', 'homepage-secret')}
    if len(encrypted) != 2 or {(item.get('metadata', {}).get('namespace'), item.get('metadata', {}).get('name')) for item in encrypted} != expected:
        raise SetupError('Sealed Secretsの復元検査対象を確認できません')
    verified = {}
    with tempfile.TemporaryDirectory(dir=state) as directory:
        path = Path(directory) / 'keys.json'
        private_write(path, json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': keys}))
        for item in encrypted:
            result = command(['kubeseal', '--recovery-unseal', '--recovery-private-key', str(path), '--format=json'], data=json.dumps(item).encode())
            plain = json.loads(result.stdout)
            namespace = item['metadata']['namespace']
            if plain.get('metadata', {}).get('name') != item['metadata']['name'] or plain.get('metadata', {}).get('namespace') != namespace:
                raise SetupError('Sealed Secretsの復号対象が一致しません')
            current = resource('secret', item['metadata']['name'], namespace)
            if not plain.get('data') or plain['data'] != current.get('data'):
                raise SetupError('Sealed Secretsの復号結果が現在のSecretと一致しません')
            verified[namespace] = secret_summary(plain['data'])
    return dict(fingerprints=fingerprints(keys), secrets=verified)


######################################################################################################################################################
# verify_restore 関数
# 指定世代を隔離先で検査し、全退避とアプリの証跡を分けて残す。
# @param  settings           : 現在の設定
# @param  state              : 記録先
# @param  run                : 指定しなければ最新full世代
# @param  degraded_test      : 明示した縮退世代だけを確認試験で照合する
# @param  allow_apps         : 世代指定時に日次とゲームも検査する指定
# @return 値                  : 検査した世代。検査データは確認付きの後片付けまで保持する
######################################################################################################################################################
def verify_restore(settings, state, run=None, *, degraded_test=False, allow_apps=False):
    pending = state / 'game-trial-cleanup.json'
    if pending.exists() or pending.is_symlink():
        raise SetupError('試験機904の回収後に復元検査を行ってください')
    store = open_store(settings, state)
    run = run or (state / 'latest-full-backup').read_text().strip()
    if not re.fullmatch(RUN_PATTERN, run):
        raise SetupError('復元元の識別子が正しくありません')
    from backup.degraded import source_plan
    uid = (state / 'cluster-uid').read_text().strip()
    if allow_apps and not degraded_test:
        from game.minecraft import minecraft_backup
        from backup.restore_applications import verify_source_apps
        store, plan = minecraft_backup.source(store, run, uid)
        if not plan.get('full') and not store.degraded:
            game = isinstance(store, minecraft_backup.GameStore)
            old = settings if game else yaml.safe_load(store.read(run, 'settings'))
            verify_source_apps(settings, state, store, run, plan, old, current=True)
            print('アプリの隔離検査が完了しました。fullの検査記録は更新しません', flush=True)
            return run
    else:
        plan = source_plan(store, run, uid)
    if degraded_test:
        from confirmation.run import confirmation_records as records
        folder, key = records.storage(state)
        proof = records.load(folder, key, 'B09-01.json')
        anchor, facts = proof['anchor'], proof['facts']
        if anchor != records.load(folder, key, 'B09-01.current') or any(anchor[k] != v for k, v in records.identity(settings, state, 'B09-01').items()):
            raise SetupError('縮退退避の作業記録が一致しません')
        if not time.time() - records.TTL <= anchor['started'] <= proof['observed'] <= time.time() or facts['backup_run'] != run:
            raise SetupError('縮退退避の日時または世代が異なります')
        if store.degraded is not True or plan.get('full') or plan.get('vms') or not plan.get('backup_complete') or plan['cluster_uid'] != anchor['cluster']:
            raise SetupError('現在の環境の完了した縮退退避ではありません')
        if facts['source_hash'] != hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest():
            raise SetupError('縮退退避の目録が変わりました')
        machines.capacity(settings, Remote(settings), plan, vms=False)
    else:
        if not plan.get('backup_complete') or not plan.get('full') or plan['cluster_uid'] != (state / 'cluster-uid').read_text().strip():
            raise SetupError('現在の環境の完了したfullバックアップではありません')
        machines.capacity(settings, Remote(settings), plan)
    namespace = isolated_namespace(run, plan['cluster_uid'])
    original_settings = yaml.safe_load(store.read(run, 'settings'))
    checked = {'volumes': {}, 'vms': {}, 'cluster_uid': plan['cluster_uid']}
    for item in plan['volumes']:
        claim = volumes.restore_test(store, run, item, namespace)
        checked['volumes'][item['key']] = {'claim': claim, 'digest': item['content_sha256']}
    checked['databases'] = {}
    database.restore_test(store, run, original_settings, plan['database'], namespace, evidence=checked['databases'])
    checked['etcd'] = etcd.restore_test(store, run, plan['etcd'], namespace, evidence=checked)
    if degraded_test:
        facts['verified_claims'] = sorted(checked['volumes'])
        facts['verified'] = [name for name, field in [('database', 'databases'), ('pvc', 'volumes'), ('etcd', 'etcd')] if checked.get(field)]
        records.finish(settings, state, anchor, facts)
        print('縮退退避の隔離検査が完了しました。確認後にcleanup-restoreで回収してください', flush=True)
        return run
    checked['sealed'] = verify_sealed_key(store, run, state)
    remote = Remote(settings)
    for record in plan['vms']:
        checked['vms'][str(record['vmid'])] = machines.restore_test(store, remote, run, settings, record)
    private_write(
        state / 'restore-verified.json', json.dumps(
            {
                'settings_sha256': plan['settings_sha256'], 'run': run,
                'source_hash': hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest(),
                'checked': checked, 'verified_at': datetime.datetime.now(datetime.timezone.utc).isoformat()
            }
        )
    )
    print('DB・PVC・etcd・VM・復号鍵の復元検査が完了しました。検査用データは確認付きのcleanupまで保持します', flush=True)
    return run


######################################################################################################################################################
# fingerprints 関数
# 退避時と隔離復号時に同じ鍵集合の指紋を独立に計算する。
######################################################################################################################################################
def fingerprints(keys):
    return sorted(hashlib.sha256(base64.b64decode(row['data']['tls.key'], validate=True)).hexdigest() for row in keys)


######################################################################################################################################################
# secret_summary 関数
# 鍵の順序に依存しない形で退避時と復号時の値を比較する。
######################################################################################################################################################
def secret_summary(data):
    content = json.dumps(data, sort_keys=True, separators=(',', ':')).encode()
    return dict(length=len(content), sha256=hashlib.sha256(content).hexdigest())
