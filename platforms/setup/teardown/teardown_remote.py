######################################################################################################################################################
# ファイル   : teardown_remote.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import importlib.util
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time
import sys
import tempfile


######################################################################################################################################################
# command 関数
# 解体の固定コマンドを実行し、外部出力を失敗時の表示へ含めない。
# @param  args               : シェルを介さない引数
# @return 値                  : 標準出力
######################################################################################################################################################
def command(args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=900)
    if result.returncode:
        raise ValueError('teardown command failed')
    return result.stdout.strip()


######################################################################################################################################################
# read_json 関数
# 読み取りコマンドのJSON応答を検証に渡す。
# @param  args               : 読み取り用の引数
# @return 値                  : JSONの値
######################################################################################################################################################
def read_json(args):
    return json.loads(command(args))


######################################################################################################################################################
# task 関数
# Proxmoxが非同期で返すUPIDは、正常終了まで待ってから次へ進む。
# @param  args               : Proxmoxの操作コマンド
# @return なし
######################################################################################################################################################
def task(args):
    text = command(args)
    identifiers = re.findall(r'(?m)^UPID:[^\s]+:$', text)
    if len(identifiers) > 1:
        raise ValueError('ambiguous Proxmox task')
    if identifiers:
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            state = read_json(['pvesh', 'get', '/nodes/' + socket.gethostname().split('.')[0] + '/tasks/' + identifiers[0] + '/status', '--output-format', 'json'])
            if state['status'] == 'stopped':
                if state.get('exitstatus') != 'OK':
                    raise ValueError('Proxmox task failed')
                return
            time.sleep(2)
        raise ValueError('Proxmox task timeout')


######################################################################################################################################################
# baseline 関数
# 台ごとの変更前記録を読み、別の機器や別の構築へ取り違えないよう照合する。
# @param  payload            : 対象名と、再開時の識別子
# @return 値                  : 復旧モジュールと変更前記録
######################################################################################################################################################
def baseline(payload):
    name = socket.gethostname().split('.')[0]
    if name != payload['name'] or name not in {f'pve-0{index}' for index in range(1, 7)} or os.geteuid() != 0:
        raise ValueError('teardown host scope')
    folder = Path('/var/lib/linux-setup-baseline')
    if folder.is_symlink() or folder.stat().st_uid != 0 or folder.stat().st_mode & 0o077:
        raise ValueError('baseline permissions')
    before = json.loads((folder / 'before.json').read_text())
    if before['name'] != name or before['machine_id'] != Path('/etc/machine-id').read_text().strip():
        raise ValueError('baseline host identity')
    if payload.get('generation', before['generation']) != before['generation']:
        raise ValueError('different construction')
    spec = importlib.util.spec_from_file_location('baseline_runtime', folder / 'runtime.py')
    module = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    spec.loader.exec_module(module)
    return module, before


######################################################################################################################################################
# guests 関数
# 指定3台のVMだけ設定を読み、ほかのVMやCTは存在が分かった時点で拒否する。
# @param  plan               : 初回の構築計画
# @param  owner              : 構築の所有識別子
# @return 値                  : VMの一覧と設定
######################################################################################################################################################
def guests(plan, owner):
    listed = read_json(['pvesh', 'get', '/cluster/resources', '--type', 'vm', '--output-format', 'json'])
    if any(item.get('vmid') not in VM_IDS or item.get('type') != 'qemu' or item.get('node') not in CLUSTER_NODES for item in listed):
        raise ValueError('foreign guest')
    configs = {
        str(item['vmid']): read_json(['pvesh', 'get', f"/nodes/{item['node']}/qemu/{item['vmid']}/config", '--output-format', 'json'])
        for item in listed
    }
    check_guests(listed, configs, plan, owner)
    return listed, configs


######################################################################################################################################################
# storage 関数
# Cephと、専用poolに残る全ボリュームを読み取る。
# @param  plan               : 初回のpool・filesystem名
# @return 値                  : 所属照合に必要な一覧
######################################################################################################################################################
def storage(plan):
    config = plan['storage']
    pools = read_json(['ceph', 'osd', 'pool', 'ls', '-f', 'json'])
    filesystems = read_json(['ceph', 'fs', 'ls', '-f', 'json'])
    fs_name = config['cephfs_name']
    groups = read_json(['ceph', 'fs', 'subvolumegroup', 'ls', fs_name, '-f', 'json']) if any(item['name'] == fs_name for item in filesystems) else []
    volumes = read_json(['ceph', 'fs', 'subvolume', 'ls', fs_name, '--group_name', 'csi', '-f', 'json']) if any(item['name'] == 'csi' for item in groups) else []
    return {
        'fsid': command(['ceph', 'fsid']), 'pools': pools, 'filesystems': filesystems,
        'osds': read_json(['ceph', 'osd', 'metadata', '-f', 'json']),
        'images': read_json(['rbd', 'ls', config['rbd_pool'], '--format', 'json']) if config['rbd_pool'] in pools else [],
        'subvolume_groups': [item['name'] for item in groups], 'subvolumes': [item['name'] for item in volumes]
    }


######################################################################################################################################################
# disk 関数
# by-id、製造番号、Cephの所属とOSD番号を、削除の直前にも照合する。
# @param  plan               : 対象diskを含む構築計画
# @param  fsid               : 初期化時のCeph識別子
# @return 値                  : 現在のOSD番号。消去済みならNone
######################################################################################################################################################
def disk(plan, fsid):
    name = socket.gethostname().split('.')[0]
    candidates = [item for item in plan['proxmox']['nodes'] if item['name'] == name]
    if len(candidates) != 1 or name not in CLUSTER_NODES:
        raise ValueError('disk host scope')
    node = candidates[0]
    path = node['osd_disk']
    if not re.fullmatch(r'/dev/disk/by-id/[A-Za-z0-9._-]+', path) or re.search(r'-part\d+$', path) or not Path(path).is_symlink():
        raise ValueError('persistent disk identity')
    device = str(Path(path).resolve(strict=True))
    tree = read_json(['lsblk', '--json', '--paths', '--output', 'PATH,TYPE,MOUNTPOINTS,RO,SERIAL', device])
    signatures = read_json(['wipefs', '--json', '--no-act', device])
    volumes = read_json(['ceph-volume', 'lvm', 'list', device, '--format', 'json'])
    state = disk_state(tree, signatures, volumes, device, node['osd_serial'], fsid)
    if state == 'blank':
        return None
    rows = [row for values in volumes.values() for row in values]
    return int(rows[0]['tags']['ceph.osd_id'])


######################################################################################################################################################
# finish 関数
# 復旧記録を残し、同じ構築の控えと既知の作業ファイルだけを消す。
# @param  module             : 台ごとの復旧モジュール
# @param  before             : 変更前の識別子
# @param  payload            : 所有識別子と再構築用の公開鍵
# @return 値                  : 完了の識別子と残す物の説明
######################################################################################################################################################
def finish(module, before, payload):
    validate_saved_files(module, before)
    initial = Path('/root/linux-setup')
    if before['name'] == 'pve-01' and initial.exists():
        if initial.is_symlink() or (initial / 'owner').read_text().strip() != payload['owner']:
            raise ValueError('initial state ownership')
        saved = json.loads((module.STATE / 'initial-files.json').read_text())
        if module.inventory([str(initial)]) != saved:
            raise ValueError('initial state changed after inspection')
    result = module.restore(payload.get('rebuild_key', ''))
    result.update(generation=before['generation'], machine_id=before['machine_id'], rebuild_key_retained=before['name'] == 'pve-06')
    roots = [module.STATE]
    if before['name'] == 'pve-01' and initial.exists():
        roots.append(initial)
    result['cleanup'] = module.inventory([str(path) for path in roots])
    module.save(Path('/var/lib/linux-setup-restored.json'), result)
    cleanup_receipt(result)
    return result


######################################################################################################################################################
# validate_saved_files 関数
# 構築記録の中に別用途のファイルやリンクが混ざった場合は、復旧前に拒否する。
######################################################################################################################################################
def validate_saved_files(module, before):
    names = {f'pve-0{index}' for index in range(1, 7)} | {'ubuntu-101', 'ubuntu-201', 'ubuntu-301'}
    initial = Path('/root/linux-setup')
    if before['name'] == 'pve-01':
        allowed = {'owner', 'plan.json', 'started', 'handed-over', 'running.lock', 'known_hosts', 'setup-key', 'setup-key.pub'}
        allowed |= {folder for folder in ('approved-key-replacement', 'done', 'moved', 'login-keys', 'logs')}
        allowed |= {folder + '/' + name for folder in ('approved-key-replacement', 'done', 'moved', 'login-keys') for name in names}
        allowed |= {'login-keys/' + name + '/' + key for name in names for key in ('id_ed25519', 'id_ed25519.pub')}
        allowed |= {'logs/' + name + '.log' for name in names}
        for path in initial.rglob('*'):
            if path.is_symlink() or path.relative_to(initial).as_posix() not in allowed:
                raise ValueError('foreign initial state file')
    allowed = {
        'before.json', 'after.json', 'runtime.py', 'source-commit', 'pve-before.db',
        'pve-restored.json', 'restored.json', 'common-restore-started.json', 'purge-started',
        'ceph-removed', 'initial-files.json', 'files', 'operation.lock', 'storage-names.json', 'unmanaged.json', 'checkpoint-pending.json'
    }
    for name, item in before['files'].items():
        if item['kind'] == 'file':
            path = Path('files') / name.lstrip('/')
            allowed.add(path.as_posix())
            allowed.update(parent.as_posix() for parent in path.parents)
    for path in module.STATE.rglob('*'):
        if path.is_symlink() or path.relative_to(module.STATE).as_posix() not in allowed:
            raise ValueError('foreign baseline file')


######################################################################################################################################################
# cleanup_receipt 関数
# 完了記録に保存したファイルだけを消し、中断後も未削除分を照合して再開する。
######################################################################################################################################################
def cleanup_receipt(saved):
    roots = [Path('/var/lib/linux-setup-baseline')]
    if saved['name'] == 'pve-01':
        roots.append(Path('/root/linux-setup'))
    remove_recorded(roots, saved.get('cleanup', {}))
    saved.pop('cleanup', None)
    receipt = Path('/var/lib/linux-setup-restored.json')
    temporary = receipt.with_suffix('.new')
    if receipt.is_symlink() or temporary.is_symlink():
        raise ValueError('cleanup receipt link')
    descriptor, staging = tempfile.mkstemp(dir=receipt.parent, prefix=temporary.name + '.')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
            json.dump(saved, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(staging, receipt)
    finally:
        if os.path.exists(staging):
            os.unlink(staging)


######################################################################################################################################################
# remove_recorded 関数
# 全残存ファイルを先に照合し、記録外のデータを残して停止する。
######################################################################################################################################################
def remove_recorded(roots, records):
    import hashlib
    pending = roots[:]
    found = []
    while pending:
        path = pending.pop()
        if not path.exists() and not path.is_symlink():
            continue
        item = records.get(str(path))
        if item is None or path.is_symlink():
            raise ValueError('unrecorded cleanup data')
        if path.is_dir() and item['kind'] == 'directory':
            pending.extend(path.iterdir())
        elif path.is_file() and item['kind'] == 'file':
            if hashlib.sha256(path.read_bytes()).hexdigest() != item['sha256']:
                raise ValueError('cleanup file changed')
        else:
            raise ValueError('cleanup file type changed')
        found.append(path)
    for path in sorted(found, key=lambda value: len(value.parts), reverse=True):
        if path.is_dir():
            path.rmdir()
        else:
            path.unlink()


######################################################################################################################################################
# operate 関数
# 保存した対象を毎回照合し、1つの解体操作だけを実行する。
# @param  payload            : 操作と、保存済みの対象情報
# @return 値                  : 操作結果。失敗時は例外で停止
######################################################################################################################################################
def operate(payload):
    shared = Path('/etc/pve/priv')
    if any(shared.glob('linux-101-*')) or any(shared.glob('linux-incident-*')) or Path('/var/lib/linux-incident/blocked').exists():
        raise ValueError('recovery active')
    action = payload['action']
    if payload['name'] == 'pve-01' and Path('/var/lib/linux-setup/game-trial').exists():
        raise ValueError('隔離試験機の回収後に解体してください')
    receipt = Path('/var/lib/linux-setup-restored.json')
    if action == 'finish' and receipt.exists():
        saved = json.loads(receipt.read_text())
        if saved.get('generation') == payload.get('generation') and saved.get('name') == payload['name'] and saved.get('machine_id') == Path('/etc/machine-id').read_text().strip():
            if receipt.is_symlink() or receipt.stat().st_uid != 0 or receipt.stat().st_mode & 0o077:
                raise ValueError('cleanup receipt permissions')
            cleanup_receipt(saved)
            return saved
    module, before = baseline(payload)
    if action == 'inspect':
        validate_saved_files(module, before)
        after = json.loads((module.STATE / 'after.json').read_text())
        if before['name'] in CLUSTER_NODES:
            storage_ids = payload['storage_ids']
            if len(storage_ids) != 2 or any(not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', name) for name in storage_ids):
                raise ValueError('storage plan identity')
            record = module.STATE / 'storage-names.json'
            if record.exists() and json.loads(record.read_text()) != storage_ids:
                raise ValueError('storage plan changed')
            module.save(record, storage_ids)
        changed, added = module.validate_restore(before, after)
        module.preserve_current(before, after)
        result = {'name': before['name'], 'machine_id': before['machine_id'], 'generation': before['generation'], 'files': len(changed), 'packages': len(added), 'retained_packages': module.retained_packages(before, module.packages()), 'preexisting': before.get('preexisting', [])}
        if before['name'] == 'pve-01':
            initial = module.inventory(['/root/linux-setup'])
            recorded = module.STATE / 'initial-files.json'
            if recorded.exists() and json.loads(recorded.read_text()) != initial:
                raise ValueError('initial state changed after inspection')
            module.save(recorded, initial)
            result['plan'] = json.loads(Path('/root/linux-setup/plan.json').read_text())
            result['owner'] = Path('/root/linux-setup/owner').read_text().strip()
            result['fsid'] = Path('/var/lib/linux-setup/ceph-fsid').read_text().strip()
        return result
    if action == 'finish':
        if before['name'] in CLUSTER_NODES and not (module.STATE / 'pve-restored.json').exists():
            raise ValueError('PVE restore not complete')
        return finish(module, before, payload)
    if before['name'] not in CLUSTER_NODES:
        raise ValueError('cluster teardown outside scope')
    plan, owner, fsid = payload['plan'], payload['owner'], payload['fsid']
    if action == 'restore-pve':
        module.restore_pve_database()
        module.checkpoint()
        return {'status': 'ok'}
    if Path('/var/lib/linux-setup/cluster-owner').read_text().strip() != owner:
        raise ValueError('cluster ownership')
    if action not in ('purge', 'mark-storage-removed') and command(['ceph-conf', '--lookup', 'fsid']) != fsid:
        raise ValueError('Ceph configuration identity')
    if action == 'snapshot':
        listed, configs = guests(plan, owner)
        current = storage(plan)
        check_storage(current, plan, fsid, set(payload['volume_ids']))
        return {'guests': listed, 'configs': configs, 'storage': current, 'osd': disk(plan, fsid)}
    if action == 'remove-vm':
        listed, _ = guests(plan, owner)
        identifier = payload['vmid']
        if identifier not in VM_IDS:
            raise ValueError('VM removal scope')
        match = [item for item in listed if item['vmid'] == identifier]
        if match:
            if match[0]['node'] != before['name']:
                raise ValueError('VM removal host')
            if command(['qm', 'status', str(identifier)]) != 'status: stopped':
                task(['qm', 'shutdown', str(identifier), '--timeout', '120'])
            if command(['qm', 'status', str(identifier)]) != 'status: stopped':
                raise ValueError('VM still running')
            task(['qm', 'destroy', str(identifier), '--purge', '1'])
    elif action == 'remove-daemon':
        kind = payload['kind']
        if kind not in ('mds', 'mgr', 'mon'):
            raise ValueError('Ceph daemon kind')
        name = before['name']
        if kind == 'mds':
            present = any(item.get('name') == name and item.get('hostname') == name for item in read_json(['ceph', 'mds', 'metadata', '-f', 'json']))
        elif kind == 'mgr':
            present = any(item.get('name') == name and item.get('hostname') == name for item in read_json(['ceph', 'mgr', 'metadata', '-f', 'json']))
        else:
            present = any(item['name'] == name for item in read_json(['ceph', 'mon', 'dump', '-f', 'json'])['mons'])
        if present:
            task(['pveceph', kind, 'destroy', name])
    elif action == 'remove-fs':
        current = storage(plan)
        check_storage(current, plan, fsid, set(payload['volume_ids']))
        if current['filesystems']:
            task(['pveceph', 'fs', 'destroy', plan['storage']['cephfs_name'], '--remove-storages', '1', '--remove-pools', '1'])
    elif action == 'remove-pool':
        pool = payload['pool']
        if pool not in (plan['storage']['rbd_pool'], '.mgr'):
            raise ValueError('pool removal scope')
        current = storage(plan)
        check_storage(current, plan, fsid, set(payload['volume_ids']))
        if pool in current['pools']:
            task(['pveceph', 'pool', 'destroy', pool, '--remove_storages', '1'])
    elif action == 'remove-osd':
        identifier = disk(plan, fsid)
        if identifier is not None:
            if identifier != payload['osd'] or read_json(['ceph', 'osd', 'pool', 'ls', '-f', 'json']):
                raise ValueError('OSD owner or remaining pools')
            command(['ceph', 'osd', 'out', str(identifier)])
            command(['ceph', 'osd', 'safe-to-destroy', str(identifier)])
            command(['systemctl', 'stop', 'ceph-osd@' + str(identifier)])
            task(['pveceph', 'osd', 'destroy', str(identifier), '--cleanup', '1'])
        if disk(plan, fsid) is not None:
            raise ValueError('OSD remains')
    elif action == 'purge':
        if disk(plan, fsid) is not None:
            raise ValueError('local OSD remains')
        if Path('/etc/pve/ceph.conf').exists():
            current = storage(plan)
            check_storage(current, plan, fsid, set(payload['volume_ids']))
            if current['pools'] or current['osds'] or current['filesystems']:
                raise ValueError('shared storage remains')
        elif not (module.STATE / 'purge-started').exists():
            raise ValueError('Ceph configuration disappeared')
        (module.STATE / 'purge-started').touch(mode=0o600)
        task(['pveceph', 'purge', '--logs', '1', '--crash', '1'])
    elif action == 'mark-storage-removed':
        if disk(plan, fsid) is not None:
            raise ValueError('disk still has an OSD')
        (module.STATE / 'ceph-removed').touch(mode=0o600)
    else:
        raise ValueError('unknown teardown action')
    module.checkpoint()
    return {'status': 'ok'}
