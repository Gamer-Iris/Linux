######################################################################################################################################################
# ファイル   : backup_cleanup.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Deletion is available only after a concrete, interactive confirmation."""
import json
import hashlib
from pathlib import Path
import re
import uuid
import sys

from apps import SETTINGS, kubectl, resource
from core.automation_runtime import private_write
from backup.backup_operations import open_store
from backup.backup_store import RUN_PATTERN; from backup.backup_store import checksum
from backup.backup_virtual_machines import TARGETS
from core.operations_runtime import Remote
from security.ssh_keys import SetupError; from security.ssh_keys import with_values


######################################################################################################################################################
# confirm 関数
# 削除対象を表示し、端末から指定の確認語を入力した場合だけ進む。
# @param  description        : 削除対象と影響の説明
# @param  phrase             : 利用者が入力する確認語
# @return なし
# @note   対話で一致した場合だけ戻る。
# @error 非対話や不一致ならSetupErrorで中止する。
######################################################################################################################################################
def confirm(description, phrase):
    print(description, flush=True)
    if not sys.stdin.isatty() or input('削除を確認した場合だけ ' + phrase + ' と入力してください: ') != phrase:
        raise SetupError('削除の確認がないため、データは消していません')


######################################################################################################################################################
# restore_check 関数
# 指定世代の隔離復元検査資源を、所属とUIDを照合して確認後に削除する。
# @param  settings           : 接続対象と退避先の設定
# @param  state              : クラスタUIDと削除の再開記録の保存先
# @param  run                : 削除する検査世代の識別子
# @param  automatic          : 現在のクラスタで明示承認した検査の世代だけを削除する指定
# @param  upgrade_run        : 更新で承認・保存した計画の実行識別子。通常は未指定
# @return なし
# @note   namespace・PV・検査VMの削除後に完了印を残す。
# @error 世代・UID・用途やdiskの不一致、削除失敗は次へ進まず停止する。
######################################################################################################################################################
def restore_check(settings, state, run, *, automatic=False, upgrade_run=None):
    if not re.fullmatch(RUN_PATTERN, run or ''):
        raise SetupError('削除する復元検査の識別子が正しくありません')
    if automatic:
        if upgrade_run is None:
            from backup.monthly_restore import cleanup_authorized
            cleanup_authorized(state, run)
        else:
            path = state / 'upgrade-pending.json'
            if path.is_symlink() or not path.is_file():
                raise SetupError('承認した版更新の処理中記録がありません')
            value = json.loads(path.read_text(encoding='utf-8'))
            if value.get('run') != upgrade_run or run not in (value.get('backup'), value.get('after_backup')) or value.get('cluster_uid') != (state / 'cluster-uid').read_text().strip():
                raise SetupError('削除する復元検査が承認済み更新の退避世代と違います')
    namespace = 'linux-restore-' + run.lower()
    journal = state / 'operations' / run / 'cleanup.json'
    uid = (state / 'cluster-uid').read_text().strip()
    raw = kubectl('get', 'namespace', namespace, '--ignore-not-found', '-o', 'json').stdout
    current = json.loads(raw) if raw else None
    empty_creation = False
    if journal.exists():
        saved = json.loads(journal.read_text())
        if saved['run'] != run or saved['cluster_uid'] != uid:
            raise SetupError('削除の記録が現在の対象と違います')
        if current and current['metadata']['uid'] != saved['namespace_uid']:
            raise SetupError('削除対象のnamespaceが作り直されています')
        volumes = saved['volumes']
        count = saved['claims']
    else:
        if current is None:
            if automatic:
                monthly = json.loads((state / 'monthly-restore-pending.json').read_text())
                empty_creation = monthly.get('phase') == 'namespace'
            if empty_creation:
                remote = Remote(settings)
                for _, node, target in TARGETS:
                    rows = json.loads(remote.run(node, 'pvesh get /cluster/resources --type vm --output-format json', read_only=True).stdout)
                    if any(item.get('vmid') == target for item in rows):
                        raise SetupError('namespace作成前の記録と検査VMの存在が一致しません')
                private_write(journal.with_name('cleanup-complete'), 'complete\n')
                return
            raise SetupError('削除対象または削除を始めた記録がありません')
        annotation = current['metadata'].get('annotations', {})
        if (
            annotation.get('linux-setup-purpose') != 'restore-check' or annotation.get('linux-setup-run') != run
            or annotation.get('linux-source-cluster') != uid
        ):
            raise SetupError('削除対象は現在の環境の復元検査namespaceではありません')
        claims = resource('pvc', namespace=namespace)['items']
        count, volumes = len(claims), []
        for claim in claims:
            if claim['metadata'].get('annotations', {}).get('linux-setup-run') != run:
                raise SetupError('別の処理のPVCが混在しています。削除しません')
            if 'volumeName' in claim['spec']:
                volume = resource('pv', claim['spec']['volumeName'])
                ref = volume['spec']['claimRef']
                if ref.get('namespace') != namespace or ref.get('uid') != claim['metadata']['uid']:
                    raise SetupError('削除対象PVCとPVの対応が違います')
                volumes.append((volume['metadata']['name'], volume['metadata']['uid']))
        saved = {'run': run, 'cluster_uid': uid, 'namespace_uid': current['metadata']['uid'], 'claims': count, 'volumes': volumes}
    remote = Remote(settings)
    # 確認前に各VMを調べ、削除直前に再確認する。
    vm_scripts = []
    for _, node, target in TARGETS:
        inspect = with_values(
            r'''
export NODE TARGET RUN
python3 - <<'PY'
import json,os,subprocess
node,target,run=os.environ['NODE'],int(os.environ['TARGET']),os.environ['RUN']
rows=json.loads(subprocess.check_output(['pvesh','get','/cluster/resources','--type','vm','--output-format','json']))
matches=[r for r in rows if r['vmid']==target]
if not matches: print('absent'); raise SystemExit(0)
assert len(matches)==1 and matches[0]['node']==node and matches[0]['type']=='qemu'
c=json.loads(subprocess.check_output(['pvesh','get',f'/nodes/{node}/qemu/{target}/config','--output-format','json']))
assert c.get('description','').rstrip('\n')=='linux-restore-'+run
assert not any(k.startswith('net') and k[3:].isdigit() for k in c)
for key,value in c.items():
    if key.startswith(('scsi','virtio','sata','ide')) and key[-1].isdigit():
        assert ':vm-'+str(target)+'-' in value or 'media=cdrom' in value
print('present')
PY
''', NODE=node, TARGET=str(target), RUN=run
        )
        result = remote.run(node, inspect, read_only=True).stdout.strip()
        if result == b'present':
            vm_scripts.append((node, target, inspect))
        elif result != b'absent':
            raise SetupError('復元検査VMの状態を判定できません')
    if not automatic:
        confirm(f'復元検査 {run} のnamespace、PVC {count}件、検査VM {len(vm_scripts)}台を削除します。', 'DELETE ' + run)
    private_write(journal, json.dumps(saved))
    # 同名の別資源を取り違えないようにNamespaceのUIDを読み直す。
    if current and resource('namespace', namespace)['metadata']['uid'] != saved['namespace_uid']:
        raise SetupError('確認後に削除対象のnamespaceが変わりました')
    for name, uid in volumes:
        raw = kubectl('get', 'pv', name, '--ignore-not-found', '-o', 'json').stdout
        if not raw:
            continue
        if json.loads(raw)['metadata']['uid'] != uid:
            raise SetupError('確認後に削除対象のPVが変わりました')
        kubectl('patch', 'pv', name, '--type=merge', '--patch-file=/dev/stdin', data=b'{"spec":{"persistentVolumeReclaimPolicy":"Delete"}}')
    kubectl('delete', 'namespace', namespace, '--ignore-not-found', '--wait=true', '--timeout=600s')
    for name, _ in volumes:
        kubectl('wait', '--for=delete', 'pv/' + name, '--timeout=600s')
    for node, target, inspect in vm_scripts:
        # 調査時にPythonが終了するため、qmの実行前に対象がないことを明示的に確認する。
        script = 'result=$(\n' + inspect + ')\n[ "$result" = present ] || exit 0\n'
        script += f'if qm status {target} | grep -qx "status: running"; then qm shutdown {target} --timeout 120 >/dev/null; fi\n'
        script += f'qm destroy {target} --purge 1 --destroy-unreferenced-disks 0 >/dev/null\n'
        remote.run(node, script)
    private_write(journal.with_name('cleanup-complete'), 'complete\n')


######################################################################################################################################################
# protect_upgrades 関数
# 中断中と切戻し期限内の退避を保護し、完了済みの設定の写しを除く。
######################################################################################################################################################
def protect_upgrades(settings, state, protected):
    from versions.upgrade import discard_settings
    import time
    uid = (state / 'cluster-uid').read_text().strip()
    weeks = settings['backup'].get('keep_weekly')
    commits, expired = set(), []
    latest = state / 'upgrade-complete.json'
    pending = state / 'upgrade-pending.json'
    active = json.loads(pending.read_text())['run'] if pending.exists() else None
    parent = state / 'upgrades'
    if parent.is_symlink():
        raise SetupError('更新記録の保存先がリンクです')
    for path in parent.glob('*/preparing.json'):
        if path.is_symlink() or path.parent.is_symlink() or not re.fullmatch(RUN_PATTERN, path.parent.name):
            raise SetupError('設定の準備記録の保存先が不正です')
        if path.parent.name == active or (path.parent / 'complete.json').exists():
            continue
        receipt = json.loads(path.read_text())
        if receipt['cluster_uid'] != uid:
            raise SetupError('設定の準備記録の所有が違います')
        discard_settings(path.parent, receipt, phase='prepare')
        path.unlink()
    paths = sorted(parent.glob('*/complete.json'), reverse=True)
    if latest.exists():
        paths.append(latest)
    for index, path in enumerate(paths):
        if path.is_symlink() or path.parent.is_symlink():
            raise SetupError('更新記録がリンクです')
        plan = json.loads(path.read_text())
        if path != latest:
            if plan['cluster_uid'] != uid or plan['run'] != path.parent.name or plan['phase'] != 'complete':
                raise SetupError('更新記録の所有と世代が一致しません')
            if plan['run'] != active and {'verify-before', 'verify-after'} <= set(plan['complete']):
                discard_settings(path.parent, plan)
        until = plan.get('rollback_until')
        if until is None and weeks:
            until = path.stat().st_mtime + weeks * 7 * 86400
        if not until or time.time() <= until or plan['run'] == active:
            protected.add(plan['backup'])
            if path != latest:
                commits.update((plan.get('previous_commit'), plan.get('commit')))
        elif path != latest and index >= weeks and plan.get('copies'):
            expired.append((path.parent, plan))
    return commits, expired


######################################################################################################################################################
# creation_record 関数
# 専用領域の作成記録を照合する。
######################################################################################################################################################
def creation_record(folder):
    marker = folder / 'created.json'
    if marker.is_symlink() or not marker.is_file():
        raise SetupError('保存先の作成記録を確認できません')
    data = json.loads(marker.read_text())
    owner = folder / 'owner.json'
    expected = dict(purpose='linux-production-backup', cluster_uid=folder.name)
    if owner.is_symlink() or json.loads(owner.read_text()) != expected or any(data.get(key) != value for key, value in expected.items()):
        raise SetupError('保存先の作成記録が一致しません')
    if str(uuid.UUID(data['creation_id'])) != data['creation_id']:
        raise SetupError('保存先の作成識別子が一致しません')
    return data


######################################################################################################################################################
# remnants 関数
# 復帰済みの失敗記録と作成一覧の両方にある転送残りを数える。
######################################################################################################################################################
def remnants(state, folder, protected, data):
    names = set(data['paths'])
    targets = {}
    for pending in ('backup-pending.json', 'minecraft-backup-pending.json'):
        if (state / pending).exists():
            return targets
    for marker in (state / 'operations').glob('*/backup-incomplete.json'):
        run = marker.parent.name
        if run in protected or not re.fullmatch(RUN_PATTERN, run) or marker.is_symlink() or marker.parent.is_symlink():
            continue
        saved = json.loads(marker.read_text())
        if saved.get('cluster_uid') != folder.name or saved.get('run') != run or saved.get('incomplete') is not True or saved.get('backup_complete') is not False:
            continue
        directory = ('minecraft-six-hour/' if saved.get('game') else 'degraded-' if saved.get('host') else '') + run
        target = folder / directory
        if directory not in names or target.parent.is_symlink() or target.is_symlink() or not target.is_dir():
            continue
        children = list(target.iterdir())
        if any(path.name in ('catalogue.gpg', 'complete.json') for path in children):
            continue
        for path in children:
            name = path.relative_to(folder).as_posix()
            if name not in names or path.is_symlink() or not path.is_file():
                continue
            if re.fullmatch(r'[a-z0-9_-]+(?:\.gpg(?:\.\d+\.partial)?|\.json)', path.name):
                stat = path.stat()
                targets[name] = (stat.st_size, stat.st_mtime_ns)
    return targets


######################################################################################################################################################
# prune_remnants 関数
# 転送残りを承認後に再照合し、対象のファイルだけを消す。
######################################################################################################################################################
def prune_remnants(state, folder, protected):
    data = creation_record(folder)
    targets = remnants(state, folder, protected, data)
    if not targets:
        return
    total = sum(size for size, _ in targets.values())
    confirm(f'転送残り {total} bytes を削除します。' + '、'.join(sorted(targets)), 'DELETE INCOMPLETE')
    if data != creation_record(folder) or targets != remnants(state, folder, protected, data):
        raise SetupError('承認後に転送残りが変わりました')
    for name in targets:
        path = folder / name
        path.unlink()
        if not any(path.parent.iterdir()):
            path.parent.rmdir()


######################################################################################################################################################
# trim_record 関数
# 既に存在しない世代と一時ファイルを作成一覧から外す。
######################################################################################################################################################
def trim_record(folder):
    data = creation_record(folder)
    kept = []
    for name in data['paths']:
        path = folder / name
        if not name or Path(name).is_absolute() or '..' in Path(name).parts or Path(name).as_posix() != name or folder.resolve() not in path.resolve().parents:
            raise SetupError('作成一覧に専用領域外のパスがあります')
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        kept.append(name)
    if kept != data['paths']:
        data['paths'] = kept
        private_write(folder / 'created.json', json.dumps(data))


######################################################################################################################################################
# prune_copies 関数
# 新しい全退避の検査記録と目録を照合して旧資材と更新用の控えを整理する。
######################################################################################################################################################
def prune_copies(settings, state, store, commits, expired):
    import datetime
    from backup.backup_retired import remove_listed
    from backup.offline_recovery import authenticate
    from maintenance.sync_repository import prune_copies as prune_sync
    evidence = state / 'restore-verified.json'
    if not evidence.is_file() or (state / 'upgrade-pending.json').exists() or not (expired or (state / 'sync-copies').is_dir()):
        return
    verified = json.loads(evidence.read_text())
    run = verified['run']
    plan = json.loads(store.read(run, 'catalogue'))
    authenticate(store.passphrase(), plan, store.folder.name, run, False)
    if not plan['full'] or hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest() != verified['source_hash']:
        raise SetupError('旧資材の整理に必要な全退避の照合に失敗しました')
    started = datetime.datetime.strptime(run.split('-')[0], '%Y%m%dT%H%M%SZ').replace(tzinfo=datetime.timezone.utc).timestamp()
    prune_sync(settings, state, commits, started)
    copies = []
    for folder, update in expired:
        if (folder / 'complete.json').stat().st_mtime >= started:
            continue
        for name in ('before-jars', 'after-jars', 'artifacts'):
            if name in update['copies'] and (folder / name).exists():
                copies.append((folder / name, update['copies'][name]))
    if copies:
        confirm('期限を過ぎた更新の控えを削除します。' + '、'.join(str(path.relative_to(state)) for path, _ in copies), 'DELETE UPGRADE COPIES')
        for path, records in copies:
            remove_listed(path, records)


######################################################################################################################################################
# prune 関数
# 保護世代を残し、転送残りと旧資材は個別承認で整理する。
# @param  settings           : 保存先、保管数、自動削除への同意
# @param  state              : クラスタと進行中処理の状態
# @param automatic : Trueは設定の明示同意を使い、Falseは今回の対話確認を求める
# @param after_full : 通常の全退避直後は縮退世代も整理する
# @return なし
# @note   完了済みの設定の写しと消えた作成一覧の項目も整理する。
# @error 未同意の自動削除、symlink、保存先外のパスは拒否する。
######################################################################################################################################################
def prune(settings, state, *, automatic=False, after_full=False):
    if automatic and settings['backup'].get('auto_prune') is not True:
        raise SetupError('バックアップの自動削除に同意していません')
    store = open_store(settings, state, cleanup=True)
    from backup.offline_recovery import authenticate
    creation = creation_record(store.folder)
    groups = {True: [], False: []}
    evidence = state / 'restore-verified.json'
    protected = json.loads(evidence.read_text())['run'] if evidence.exists() else None
    pending = state / 'backup-pending.json'
    unfinished = json.loads(pending.read_text())['run'] if pending.exists() else None
    protected_runs = {protected, unfinished}

    ##################################################################################################################################################
    # references 関数
    # 保守の記録を再帰的にたどり、参照中の退避世代を削除保護へ加える。
    # @param  value              : 記録内の辞書・リスト・値
    # @return なし
    # @note   protected_runsへ該当する識別子を追加する。
    ##################################################################################################################################################
    def references(value):
        if isinstance(value, dict):
            for item in value.values():
                references(item)
        elif isinstance(value, list):
            for item in value:
                references(item)
        elif isinstance(value, str) and re.fullmatch(RUN_PATTERN, value):
            protected_runs.add(value)
    for journal in state.glob('*pending.json'):
        references(json.loads(journal.read_text()))
    commits, expired = protect_upgrades(settings, state, protected_runs)
    for record in ('apps-verified.json', 'rebuild-restore-verified.json', 'recovery-vm.json'):
        if (state / record).exists():
            references(json.loads((state / record).read_text()))
    for folder in store.folder.iterdir():
        if not re.fullmatch(RUN_PATTERN, folder.name) or folder.name in protected_runs:
            continue
        if folder.is_symlink() or not folder.is_dir():
            raise SetupError('保存先に未確認のパスがあります。削除しません')
        catalogue = folder / 'catalogue.gpg'
        if catalogue.exists():
            plan = json.loads(store.read(folder.name, 'catalogue'))
            if plan.get('backup_complete') and plan['cluster_uid'] == (state / 'cluster-uid').read_text().strip():
                authenticate(store.passphrase(), plan, store.folder.name, folder.name, False)
                groups[bool(plan['full'])].append(folder)
    candidates = []
    for full, folders in groups.items():
        keep = settings['backup']['keep_weekly' if full else 'keep_daily']
        candidates.extend(sorted(folders, key=lambda path: path.name, reverse=True)[keep:])
    if automatic and after_full:
        from backup import degraded
        candidates.extend(degraded.candidates(settings, store, protected_runs))
    if not automatic:
        prune_remnants(state, store.folder, protected_runs)
    if not candidates:
        if not automatic:
            trim_record(store.folder)
            prune_copies(settings, state, store, commits, expired)
        print('保管数を超える完了済みバックアップはありません', flush=True)
        return
    print('削除候補: ' + ', '.join(path.name for path in candidates), flush=True)
    if not automatic:
        confirm(f'外部の完了済みバックアップ {len(candidates)}世代と、同じ世代のubuntu-101上のetcd snapshotを削除します。復元確認済みと処理中の世代は残します。', 'DELETE BACKUPS')
    remote = Remote(settings)
    for path in candidates:
        if path.is_symlink() or path.resolve().parent != store.folder.resolve():
            raise SetupError('削除先が専用保存先の外です')
        run = path.name.removeprefix('degraded-')
        if not re.fullmatch(RUN_PATTERN, run):
            raise SetupError('整理対象の世代が不正です')
        if creation != creation_record(store.folder):
            raise SetupError('整理中に作成一覧が変わりました')
        files = list(path.iterdir())
        if any(file.is_symlink() or not file.is_file() or file.relative_to(store.folder).as_posix() not in creation['paths'] for file in files):
            raise SetupError('世代に未登録の物があります。削除しません')
        remote.run(
            'ubuntu-101', with_values(
                r'''folder=/var/lib/etcd/linux-backups
[ "$(realpath -m "$folder")" = "$folder" ]
[ ! -L "$folder/$RUN.db" ]
rm -f -- "$folder/$RUN.db"
''', RUN=run
            )
        )
        for file in sorted(files, key=lambda item: (item.stem == 'catalogue', item.name == 'catalogue.json')):
            file.unlink()
        path.rmdir()
    trim_record(store.folder)
    if not automatic:
        prune_copies(settings, state, store, commits, expired)


######################################################################################################################################################
# initial 関数
# 外部退避の復元確認後、初回plugin・設定退避のarchiveだけを対話確認して削除する。
# @param  settings           : 現在の設定とバックアップ保存先
# @param  state              : 復元確認記録と初回退避の保存先
# @return なし
# @note   対象がなければ削除確認も行わない。
# @error 現設定の復元確認不足、世代不一致、archiveのchecksum不一致は拒否する。
######################################################################################################################################################
def initial(settings, state):
    evidence = state / 'restore-verified.json'
    if not evidence.is_file():
        raise SetupError('外部バックアップの復元検査を先に完了してください')
    verified = json.loads(evidence.read_text())
    if verified['settings_sha256'] != hashlib.sha256(SETTINGS.read_bytes()).hexdigest():
        raise SetupError('現在の設定で外部バックアップの復元検査を完了してください')
    plan = json.loads(open_store(settings, state).read(verified['run'], 'catalogue'))
    if not plan.get('backup_complete') or not plan.get('full') or plan.get('settings_sha256') != verified['settings_sha256']:
        raise SetupError('外部の復元確認済みバックアップを確認できません')
    paths = []
    folder = state / 'minecraft'
    for label in ('before-plugins', 'before-config'):
        path = folder / (label + '.tar.gz')
        record = folder / (label + '.json')
        if path.exists():
            if path.is_symlink() or not record.is_file() or checksum(path) != json.loads(record.read_text())['sha256']:
                raise SetupError('初回退避の内容を確認できません。削除しません')
            paths.append(path)
    if paths:
        confirm(f'稼働データの外部バックアップは復元確認済みです。ubuntu-101の初回退避archive {len(paths)}件を削除すると、初期設定前の状態には戻せなくなります。', 'DELETE INITIAL BACKUPS')
        for path in paths:
            path.unlink()
