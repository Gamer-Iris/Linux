######################################################################################################################################################
# ファイル   : host_baseline.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import uuid

STATE = Path('/var/lib/linux-setup-baseline')
RESTORE_COPIES = Path('/var/lib/linux-setup-restore-copies')
CONFIG_PATHS = (
    '/etc/apt/sources.list.d/proxmox.sources', '/etc/apt/sources.list.d/pve-enterprise.sources',
    '/etc/apt/sources.list.d/ceph.sources', '/etc/apt/sources.list.d/tailscale.list',
    '/usr/share/keyrings/tailscale-archive-keyring.gpg', '/etc/fstab', '/etc/localtime', '/etc/timezone',
    '/etc/ufw', '/etc/default/ufw', '/etc/systemd/system/swapfile.swap',
    '/etc/systemd/system/linux-proxmox-resume.service', '/var/lib/tailscale'
)


######################################################################################################################################################
# run 関数
# OSの状態を取得・復旧し、失敗したコマンドの本文は出力しない。
# @param  args               : シェルを使わない引数の一覧
# @param  accepted           : 許容する終了コード
# @return 値                  : 標準出力の文字列
######################################################################################################################################################
def run(args, accepted=(0,)):
    result = subprocess.run(args, capture_output=True, text=True, timeout=900)
    if result.returncode not in accepted:
        raise ValueError('baseline command failed')
    return result.stdout.strip()


######################################################################################################################################################
# save 関数
# 秘密を含む記録を所有者限定の一時ファイルから置き換える。
# @param  path               : 記録先
# @param  data               : JSONで保存する値
# @return なし
######################################################################################################################################################
def save(path, data):
    temporary = path.with_suffix('.new')
    if path.is_symlink() or temporary.is_symlink():
        raise ValueError('baseline record link')
    descriptor, staging = tempfile.mkstemp(dir=path.parent, prefix=temporary.name + '.')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
            json.dump(data, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(staging, path)
    finally:
        if os.path.exists(staging):
            os.unlink(staging)


######################################################################################################################################################
# inventory 関数
# 対象パスの内容・所有者・権限を、リンク先へ入らず列挙する。
# @param  paths              : 管理するパスの一覧
# @param  shallow            : 中の管理外データへ入らず、フォルダ自身だけを記録するパス
# @return 値                  : パスごとの照合情報
######################################################################################################################################################
def inventory(paths, shallow=()):
    records = {}
    pending = list(map(Path, paths))
    while pending:
        path = pending.pop()
        if not path.exists() and not path.is_symlink():
            continue
        info = path.lstat()
        item = {'mode': stat.S_IMODE(info.st_mode), 'uid': info.st_uid, 'gid': info.st_gid}
        if path.is_symlink():
            item.update(kind='link', target=os.readlink(path))
        elif path.is_file():
            item.update(kind='file', sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        elif path.is_dir():
            item.update(kind='directory')
            if str(path) not in shallow:
                pending.extend(path.iterdir())
        else:
            raise ValueError('unsupported baseline file')
        records[str(path)] = item
    return records


######################################################################################################################################################
# packages 関数
# 導入済みパッケージの名前と版を保存・照合する。
# @return 値                  : パッケージ名と版の対応
######################################################################################################################################################
def packages():
    rows = run(['dpkg-query', '-W', '-f=${db:Status-Status}\t${binary:Package}\t${Version}\n'])
    return {parts[1]: parts[2] for row in rows.splitlines() if len(parts := row.split('\t')) == 3 and parts[0] == 'installed'}


######################################################################################################################################################
# account 関数
# 管理ユーザーだけの元のアカウント情報と所属グループを取得する。
# @param  username           : 管理ユーザー名
# @return 値                  : 元のアカウント情報。存在しない場合はNone
######################################################################################################################################################
def account(username):
    import pwd
    import grp
    try:
        entry = pwd.getpwnam(username)
    except KeyError:
        return None
    shadow = run(['getent', 'shadow', username])
    return {
        'uid': entry.pw_uid, 'gid': entry.pw_gid, 'home': entry.pw_dir, 'shell': entry.pw_shell,
        'groups': [item.gr_name for item in grp.getgrall() if username in item.gr_mem],
        'shadow': shadow
    }


######################################################################################################################################################
# pve_database 関数
# クラスタ参加前の設定DBを、SQLiteの整合した写しとして保存する。
# @return 値                  : 保存したDBのSHA-256
######################################################################################################################################################
def pve_database():
    source = Path('/var/lib/pve-cluster/config.db')
    target = STATE / 'pve-before.db'
    with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as origin, sqlite3.connect(target) as backup:
        if origin.execute("SELECT COUNT(*) FROM tree WHERE name='corosync.conf'").fetchone()[0]:
            raise ValueError('preexisting cluster')
        if json.loads(run(['pvesh', 'get', '/cluster/resources', '--type', 'vm', '--output-format', 'json'])):
            raise ValueError('preexisting guest')
        origin.backup(backup)
        backup.execute('PRAGMA journal_mode=DELETE')
        if backup.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('PVE database backup')
    origin.close()
    backup.close()
    target.chmod(0o600)
    return hashlib.sha256(target.read_bytes()).hexdigest()


######################################################################################################################################################
# pve_configuration 関数
# PVE設定DBの論理パスと内容を照合し、記録にない設定変更を検出する。
######################################################################################################################################################
def pve_configuration(path=Path('/var/lib/pve-cluster/config.db')):
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as database:
        rows = {row[0]: row[1:] for row in database.execute('SELECT inode,parent,name,type,data FROM tree')}
    database.close()
    result = {}
    for identifier, row in rows.items():
        if identifier == 0 or row[2] == 4:
            continue
        parts, seen, current = [], set(), identifier
        while current:
            if current in seen or current not in rows:
                raise ValueError('PVE configuration tree')
            seen.add(current)
            parent, name, _, _ = rows[current]
            if not name or '/' in name or name in ('.', '..'):
                raise ValueError('PVE configuration path')
            parts.append(name)
            current = parent
        name = '/'.join(reversed(parts))
        if name in result:
            raise ValueError('PVE duplicate configuration')
        data = row[3] or b''
        if isinstance(data, str):
            data = data.encode()
        result[name] = {'type': row[2], 'sha256': hashlib.sha256(data).hexdigest()}
    return result


######################################################################################################################################################
# restore_pve_database 関数
# VMとCephの解体後、対象3台だけをクラスタ参加前の設定へ戻す。
# @return なし
######################################################################################################################################################
def restore_pve_database():
    before = json.loads((STATE / 'before.json').read_text())
    if before['name'] not in ('pve-01', 'pve-02', 'pve-03') or before['name'] != socket.gethostname().split('.')[0]:
        raise ValueError('PVE database restore scope')
    if before['machine_id'] != Path('/etc/machine-id').read_text().strip():
        raise ValueError('PVE database host identity')
    if not (STATE / 'ceph-removed').is_file():
        raise ValueError('shared storage still present')
    source = STATE / 'pve-before.db'
    if hashlib.sha256(source.read_bytes()).hexdigest() != before['pve_database_sha256']:
        raise ValueError('PVE database copy changed')
    target = Path('/var/lib/pve-cluster/config.db')
    temporary = target.with_name('linux-restore.db')
    shutil.copyfile(source, temporary)
    temporary.chmod(0o600)
    native = Path('/root/.ssh/id_rsa.pub').read_bytes()
    if not native.startswith(b'ssh-rsa ') or len(native.splitlines()) != 1:
        raise ValueError('PVE native public key')
    with sqlite3.connect(temporary) as database:
        database.execute('PRAGMA journal_mode=DELETE')
        columns = [row[1] for row in database.execute('PRAGMA table_info(tree)')]
        if columns != ['inode', 'parent', 'version', 'writer', 'mtime', 'type', 'name', 'data']:
            raise ValueError('unsupported PVE database schema')
        database.execute("UPDATE tree SET data=? WHERE name='authorized_keys' AND parent IN (SELECT inode FROM tree WHERE name='priv' AND parent=0)", (native,))
        if database.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('PVE restore integrity')
    database.close()
    run(['systemctl', 'stop', 'corosync'])
    run(['systemctl', 'stop', 'pve-cluster'])
    for suffix in ('-wal', '-shm'):
        target.with_name(target.name + suffix).unlink(missing_ok=True)
    temporary.replace(target)
    run(['systemctl', 'start', 'pve-cluster'])
    if Path('/etc/pve/corosync.conf').exists() or run(['systemctl', 'is-active', 'pve-cluster']) != 'active':
        raise ValueError('PVE standalone verification')
    verify_pve_restored(before)
    save(STATE / 'pve-restored.json', {'name': before['name']})


######################################################################################################################################################
# capture 関数
# 初回変更前の設定・ソフト・サービス・ユーザーを保存し、再実行で上書きしない。
# @param  username           : 構築する管理ユーザー名
# @return なし
######################################################################################################################################################
def capture(username):
    name = socket.gethostname().split('.')[0]
    if name not in {f'pve-0{index}' for index in range(1, 7)} or username != name or os.geteuid() != 0:
        raise ValueError('baseline host identity')
    if STATE.is_symlink():
        raise ValueError('baseline link')
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if STATE.stat().st_uid != 0 or STATE.stat().st_mode & 0o077:
        raise ValueError('baseline access permissions')
    identity = Path('/etc/machine-id').read_text().strip()
    if (STATE / 'before.json').exists():
        saved = json.loads((STATE / 'before.json').read_text())
        if (saved['name'], saved['machine_id'], saved['username']) != (name, identity, username):
            raise ValueError('baseline belongs to another host')
        report_preexisting(saved)
        return
    if name in ('pve-04', 'pve-05') and Path('/etc/pve/corosync.conf').exists():
        raise ValueError('protected host already clustered')
    user = account(username)
    home = user['home'] if user else '/home/' + username
    shallow = [home + '/.local', home + '/.local/state']
    paths = [
        *CONFIG_PATHS, home + '/Linux', home + '/.local/state/linux-setup', '/var/lib/linux-setup',
        '/var/spool/cron/crontabs/root', '/var/spool/cron/crontabs/' + username
    ]
    if name == 'pve-01':
        paths.extend(('/root/Linux', '/root/.local/state/linux-setup'))
        shallow.extend(('/root/.local', '/root/.local/state'))
    paths.extend(shallow)
    for directory in (Path(home), Path('/root')) if name == 'pve-01' else (Path(home),):
        paths.extend(str(path) for pattern in ('Linux-new-*', 'Linux-before-sync-*') for path in directory.glob(pattern))
    cluster = name in ('pve-01', 'pve-02', 'pve-03')
    if cluster:
        paths.append('/etc/systemd/system/pve-guests.service.d')
    database_hash = None
    if cluster:
        if any(path.is_dir() and any(path.iterdir()) for path in (Path('/var/lib/ceph') / kind for kind in ('mon', 'osd', 'mds', 'mgr'))):
            raise ValueError('preexisting Ceph data')
        paths.extend(('/etc/ceph', '/etc/corosync', '/var/lib/corosync', '/var/lib/vz/template/iso/noble-server-cloudimg-amd64.img'))
        database_hash = pve_database()
    initial_tail = run(['systemctl', 'is-active', 'tailscaled'], accepted=(0, 1, 3, 4))
    tail_status = json.loads(run(['tailscale', 'status', '--json'], accepted=(0, 1))) if initial_tail == 'active' and shutil.which('tailscale') else {}
    if tail_status.get('BackendState') == 'Running':
        paths.remove('/var/lib/tailscale')
    files = inventory(paths, shallow)
    for path, item in files.items():
        if item['kind'] == 'file':
            target = STATE / 'files' / path.lstrip('/')
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            target.chmod(0o600)
            if hashlib.sha256(target.read_bytes()).hexdigest() != item['sha256']:
                raise ValueError('configuration changed during snapshot')
    if run(['systemctl', 'is-active', 'tailscaled'], accepted=(0, 1, 3, 4)) != initial_tail:
        raise ValueError('service changed during snapshot')
    services = {}
    units = ['ufw', 'tailscaled', 'swapfile.swap', 'linux-proxmox-resume.service', 'cron']
    if cluster:
        units.extend(('corosync', 'pve-cluster'))
    for service in units:
        services[service] = {
            'enabled': run(['systemctl', 'is-enabled', service], accepted=(0, 1, 3, 4)),
            'active': run(['systemctl', 'is-active', service], accepted=(0, 1, 3, 4))
        }
    save(
        STATE / 'before.json', {
            'name': name, 'machine_id': identity, 'username': username, 'account': user, 'pve_database_sha256': database_hash, 'generation': str(uuid.uuid4()),
            'paths': paths, 'shallow_paths': shallow, 'files': files, 'packages': packages(), 'services': services,
            'preexisting': preexisting_items(user, home), 'tailscale_running': tail_status.get('BackendState') == 'Running',
            'swap': run(['swapon', '--show=NAME', '--noheadings']),
            'timezone': run(['timedatectl', 'show', '-p', 'Timezone', '--value'])
        }
    )

    report_preexisting(json.loads((STATE / 'before.json').read_text()))


######################################################################################################################################################
# checkpoint 関数
# 構築と通常運用の管理一覧を保存し、追加したファイルとソフトを復旧へ引き継ぐ。
# @return なし
######################################################################################################################################################
def checkpoint():
    saved = json.loads((STATE / 'before.json').read_text())
    if saved['machine_id'] != Path('/etc/machine-id').read_text().strip():
        raise ValueError('baseline identity changed')
    tailscale_id = ''
    if shutil.which('tailscale'):
        tailscale_id = json.loads(run(['tailscale', 'status', '--json'])).get('Self', {}).get('ID', '')
    owner = Path('/var/lib/linux-setup/cluster-owner')
    user = account(saved['username'])
    previous = json.loads((STATE / 'after.json').read_text()) if (STATE / 'after.json').exists() else {}
    paths = previous.get('paths', saved['paths'])
    authorized = Path(user['home']) / '.ssh/authorized_keys' if user else None
    excluded = json.loads((STATE / 'unmanaged.json').read_text()) if (STATE / 'unmanaged.json').exists() else {'files': [], 'packages': []}
    save(
        STATE / 'after.json', {
            'files': dict(previous.get('files', {}), **{k: v for k, v in inventory(paths, saved.get('shallow_paths', [])).items() if k not in excluded['files']}), 'paths': paths,
            'packages': dict(previous.get('packages', {}), **{k: v for k, v in packages().items() if k not in excluded['packages']}), 'account': user,
            'pve_configuration': pve_configuration() if saved['name'] in ('pve-01', 'pve-02', 'pve-03') else None,
            'storage_names': sorted(storage_names(Path('/var/lib/pve-cluster/config.db'))) if saved['name'] in ('pve-01', 'pve-02', 'pve-03') else [],
            'tailscale_id': tailscale_id, 'cluster_owner': owner.read_text().strip() if owner.exists() else '',
            'authorized_keys': sorted(line for line in authorized.read_text().splitlines() if line) if authorized and authorized.exists() else []
        }
    )


######################################################################################################################################################
# check_account 関数
# 解体前に管理ユーザーの識別と、管理外のSSHファイル・ホーム内データを照合する。
# @param  before             : 元のアカウント情報
# @param  after              : 構築時のアカウント情報
# @return なし
######################################################################################################################################################
def check_account(before, after):
    current = account(before['username'])
    if current is None:
        if before['account'] is None and (STATE / 'common-restore-started.json').exists():
            return
        raise ValueError('managed account missing')
    if current['uid'] != after['account']['uid'] or current['home'] != after['account']['home']:
        raise ValueError('managed account changed')
    home = Path(current['home'])
    if any(path.is_symlink() for path in (home, *home.parents)):
        raise ValueError('managed home path changed')
    ssh = home / '.ssh'
    if ssh.is_symlink():
        raise ValueError('managed SSH directory changed')
    if ssh.exists():
        if any(path.name != 'authorized_keys' or not path.is_file() or path.is_symlink() for path in ssh.iterdir()):
            raise ValueError('unrecorded SSH data')
        registered = ssh / 'authorized_keys'
        if not registered.is_file():
            raise ValueError('managed SSH authorization missing')
    if before['account'] is None:
        allowed = {'.ssh', '.local', 'Linux', '.profile', '.bashrc', '.bash_logout', '.bash_history'}
        allowed.update(Path(name).name for name in after.get('paths', []) if Path(name).parent == home)
        if any(path.name not in allowed for path in home.iterdir()):
            raise ValueError('unmanaged data in new account')
        for parent, children in ((home / '.local', {'state'}), (home / '.local/state', {'linux-setup'})):
            if parent.exists() and (parent.is_symlink() or any(path.name not in children for path in parent.iterdir())):
                raise ValueError('unmanaged data in new account state')


######################################################################################################################################################
# current_inventory 関数
# 所属を照合したサービスの状態ファイルだけは、通常運転による変化を認める。
# @param  before             : 変更前の記録
# @param  after              : 構築完了時の記録
# @return 値                  : 現在のファイル一覧。照合用のafterも現在の状態へ補う
######################################################################################################################################################
def current_inventory(before, after):
    current = inventory(after.get('paths', before['paths']), before.get('shallow_paths', []))
    started = STATE / 'common-restore-started.json'
    resuming = started.exists() and json.loads(started.read_text()).get('generation') == before['generation']
    tailscale_id = ''
    if shutil.which('tailscale'):
        output = run(['tailscale', 'status', '--json'], accepted=(0, 1))
        if output:
            tailscale_id = json.loads(output).get('Self', {}).get('ID', '')
    tail_owned = bool(after.get('tailscale_id')) and (tailscale_id == after['tailscale_id'] or (resuming and not tailscale_id))
    owner = Path('/var/lib/linux-setup/cluster-owner')
    ceph_owned = bool(after.get('cluster_owner')) and (
        (owner.exists() and owner.read_text().strip() == after['cluster_owner']) or (resuming and not owner.exists())
    )
    for name in set(current) | set(after['files']):
        mutable = tail_owned and re.fullmatch(r'/var/lib/tailscale/(?:tailscaled\.(?:state(?:\.tmp)?|log[12]\.txt|log\.conf)|derp-map\.cached\.json)', name)
        mutable = mutable or (ceph_owned and re.fullmatch(r'/var/lib/corosync/ringid_\d+', name))
        if mutable:
            old = after['files'].get(name)
            now = current.get(name)
            if now and (now['kind'] != 'file' or (old and any(now[key] != old[key] for key in ('uid', 'gid', 'mode')))):
                raise ValueError('service state identity changed')
            if now:
                after['files'][name] = now
            else:
                after['files'].pop(name, None)
    return current


######################################################################################################################################################
# restoration_plan 関数
# 管理対象の一覧で復旧範囲を決め、元からあるソフトと一覧外のファイルを削除しない。
# @param  before             : 変更前の記録
# @param  after              : 構築完了時の記録
# @param  current_files      : 現在の管理対象ファイル
# @param  current_packages   : 現在の導入済みソフト
# @return 値                  : 復旧対象のパスと追加されたパッケージ
######################################################################################################################################################
def restoration_plan(before, after, current_files, current_packages):
    known = before['files'].keys() | after['files'].keys()
    if set(current_files) - known:
        raise ValueError('unrecorded file')
    for name, item in current_files.items():
        expected = after['files'].get(name, before['files'].get(name))
        kinds = {expected.get('kind'), before['files'].get(name, {}).get('kind')}
        if item.get('kind') not in kinds:
            raise ValueError('managed file type changed')
        if item.get('kind') == 'link' and item.get('target') not in (
            before['files'].get(name, {}).get('target'), after['files'].get(name, {}).get('target')
        ):
            raise ValueError('managed link target changed')
    changed = sorted(name for name in known if before['files'].get(name) != current_files.get(name))
    if set(before['packages']) - set(current_packages):
        raise ValueError('preexisting package missing')
    added = sorted(set(after['packages']) - set(before['packages']))
    if set(current_packages) - set(before['packages']) - set(added):
        raise ValueError('unrecorded package')
    return changed, [name for name in added if name in current_packages]


######################################################################################################################################################
# restore_files 関数
# 記録にあるパスだけを元へ戻し、追加されたフォルダは空の場合だけ消す。
# @param  before             : 変更前の記録
# @param  changed            : 復旧対象のパス
# @return なし
######################################################################################################################################################
def restore_files(before, changed):
    for name in changed:
        old = before['files'].get(name)
        if old and old['kind'] == 'file':
            source = STATE / 'files' / name.lstrip('/')
            if hashlib.sha256(source.read_bytes()).hexdigest() != old['sha256']:
                raise ValueError('baseline copy changed')
    for name in sorted(changed, key=lambda value: len(Path(value).parts), reverse=True):
        path = Path(name)
        old = before['files'].get(name)
        if old and old['kind'] == 'directory' and path.is_dir() and not path.is_symlink():
            continue
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            path.rmdir()
    for name in sorted(changed, key=lambda value: len(Path(value).parts)):
        old = before['files'].get(name)
        if not old:
            continue
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        if old['kind'] == 'directory':
            path.mkdir(exist_ok=True)
        elif old['kind'] == 'file':
            source = STATE / 'files' / name.lstrip('/')
            if hashlib.sha256(source.read_bytes()).hexdigest() != old['sha256']:
                raise ValueError('baseline copy changed')
            shutil.copyfile(source, path)
        else:
            path.symlink_to(old['target'])
        os.chown(path, old['uid'], old['gid'], follow_symlinks=False)
        if old['kind'] != 'link':
            path.chmod(old['mode'])


######################################################################################################################################################
# removal_packages 関数
# 削除の試算に元からあるソフトが混ざったら、何も削除せず停止する。
# @param  added              : この構築で追加したパッケージ
# @param  simulation         : apt-getの削除の試算
# @return なし
######################################################################################################################################################
def removal_packages(added, simulation):
    planned = []
    for line in simulation.splitlines():
        parts = line.split()
        if parts and parts[0] in ('Remv', 'Purg', 'Inst'):
            if parts[0] == 'Inst' or len(parts) < 2 or parts[1] not in added:
                raise ValueError('package removal affects preexisting software')
            planned.append(parts[1])
    if set(planned) != set(added):
        raise ValueError('package removal simulation incomplete')


######################################################################################################################################################
# restore_account 関数
# 元の管理ユーザーを戻し、新規ユーザーはpve-06の再構築用を除いて削除する。
# @param  before             : 変更前のアカウント記録
# @param  after              : 構築時のアカウント記録
# @param  rebuild_key        : pve-06に1件だけ残す新しい公開鍵
# @return なし
######################################################################################################################################################
def restore_account(before, after, rebuild_key):
    import fcntl
    username = before['username']
    current = account(username)
    if current is None:
        if before['account'] is not None or before['name'] == 'pve-06':
            raise ValueError('account missing')
        return
    if current['uid'] != after['account']['uid'] or current['home'] != after['account']['home']:
        raise ValueError('account identity changed')
    ssh = Path(current['home']) / '.ssh'
    if ssh.is_symlink():
        raise ValueError('account SSH link')
    if before['name'] == 'pve-06':
        if not rebuild_key.startswith('ssh-ed25519 ') or '\n' in rebuild_key:
            raise ValueError('rebuild key missing')
        registered = ssh / 'authorized_keys'
        if rebuild_key not in registered.read_text().splitlines():
            raise ValueError('rebuild key not registered')
        for path in ssh.iterdir():
            if path.name != 'authorized_keys':
                if not path.is_file() or path.is_symlink():
                    raise ValueError('unexpected SSH object')
                path.unlink()
        registered.write_text(rebuild_key + '\n', encoding='utf-8')
        registered.chmod(0o600)
    elif ssh.exists():
        for path in ssh.iterdir():
            if not path.is_file() or path.is_symlink():
                raise ValueError('unexpected SSH object')
        for path in ssh.iterdir():
            path.unlink()
        ssh.rmdir()
    old = before['account']
    if old:
        run(['usermod', '-G', ','.join(old['groups']), '-s', old['shell'], username])
        with Path('/etc/.pwd.lock').open('a') as lock:
            fcntl.lockf(lock, fcntl.LOCK_EX)
            shadow = Path('/etc/shadow')
            info = shadow.stat()
            lines = shadow.read_text().splitlines()
            if sum(line.startswith(username + ':') for line in lines) != 1:
                raise ValueError('shadow identity')
            temporary = shadow.with_name('.linux-shadow.new')
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, stat.S_IMODE(info.st_mode))
            with os.fdopen(descriptor, 'w') as output:
                output.write('\n'.join(old['shadow'] if line.startswith(username + ':') else line for line in lines) + '\n')
                output.flush()
                os.fsync(output.fileno())
            os.chown(temporary, info.st_uid, info.st_gid)
            temporary.replace(shadow)
    elif before['name'] != 'pve-06':
        home = Path(current['home'])
        allowed = {'.profile', '.bashrc', '.bash_logout', '.bash_history'}
        remaining = list(home.iterdir())
        if any(path.name not in allowed or not path.is_file() or path.is_symlink() for path in remaining):
            raise ValueError('unmanaged files remain in new account')
        run(['userdel', '--force', username])
        for path in remaining:
            path.unlink()
        home.rmdir()


######################################################################################################################################################
# validate_restore 関数
# 削除前に対象と復旧元を照合し、対象外の変更や壊れた控えを拒否する。
######################################################################################################################################################
def validate_restore(before, after):
    if (STATE / 'checkpoint-pending.json').exists():
        raise ValueError('operation checkpoint incomplete')
    check_account(before, after)
    if before['name'] in ('pve-01', 'pve-02', 'pve-03'):
        validate_pve_scope(before, after)
    changed, added = restoration_plan(before, after, current_inventory(before, after), packages())
    if added:
        simulation = run(['apt-get', '-s', 'purge', *added])
        removal_packages(added, simulation)
    for name in changed:
        old = before['files'].get(name)
        if old and old['kind'] == 'file':
            source = STATE / 'files' / name.lstrip('/')
            if hashlib.sha256(source.read_bytes()).hexdigest() != old['sha256']:
                raise ValueError('baseline copy changed')
    return changed, added


######################################################################################################################################################
# restore 関数
# 記録と現在の所属を照合して共通設定を戻し、元から稼働していたサービスを止めない。
# @param  rebuild_key        : pve-06の新しいログイン公開鍵
# @return 値                  : 復旧完了の状態とサーバー名
######################################################################################################################################################
def restore(rebuild_key):
    before = json.loads((STATE / 'before.json').read_text())
    after = json.loads((STATE / 'after.json').read_text())
    if before['name'] != socket.gethostname().split('.')[0] or before['machine_id'] != Path('/etc/machine-id').read_text().strip():
        raise ValueError('restore host identity')
    changed, added = validate_restore(before, after)
    preserve_current(before, after)
    retained = retained_packages(before, packages())
    save(STATE / 'common-restore-started.json', {'generation': before['generation']})
    for service, original in before['services'].items():
        if original['active'] != 'active':
            active = run(['systemctl', 'is-active', service], accepted=(0, 1, 3, 4))
            if active == 'active':
                if service == 'tailscaled' and 'tailscale' not in before['packages']:
                    run(['tailscale', 'logout'])
                run(['systemctl', 'stop', service])
        if original['enabled'] not in ('enabled', 'enabled-runtime'):
            run(['systemctl', 'disable', service], accepted=(0, 1))
    if before['services'].get('tailscaled', {}).get('active') == 'active' and not before.get('tailscale_running', False):
        run(['tailscale', 'logout'])
    if added:
        removal_packages(added, run(['apt-get', '-s', 'purge', *added]))
        run(['apt-get', '-y', 'purge', *added])
    restore_files(before, changed)
    run(['systemctl', 'daemon-reload'])
    run(['timedatectl', 'set-timezone', before['timezone']])
    active_swap = set(run(['swapon', '--show=NAME', '--noheadings']).splitlines())
    for swap in before['swap'].splitlines():
        if swap not in active_swap:
            run(['swapon', '--', swap])
    for service, original in before['services'].items():
        enabled = original['enabled']
        if enabled.startswith('masked'):
            run(['systemctl', 'mask', *(['--runtime'] if enabled == 'masked-runtime' else []), service])
        elif enabled in ('enabled', 'enabled-runtime'):
            run(['systemctl', 'unmask', service])
            run(['systemctl', 'enable', *(['--runtime'] if enabled == 'enabled-runtime' else []), service])
        else:
            run(['systemctl', 'unmask', service], accepted=(0, 1))
            run(['systemctl', 'disable', service], accepted=(0, 1))
        if original['active'] == 'active':
            run(['systemctl', 'start', service])
            if service == 'ufw':
                run(['ufw', 'reload'])
            if run(['systemctl', 'is-active', service], accepted=(0, 1, 3, 4)) != 'active':
                raise ValueError('preexisting service restore failed')
    restore_account(before, after, rebuild_key)
    save(STATE / 'restored.json', {'name': before['name'], 'retained_packages': retained, 'removed_packages': len(added), 'restored_paths': len(changed), 'rebuild_key_retained': before['name'] == 'pve-06'})
    return {'status': 'restored', 'name': before['name'], 'retained_packages': retained, 'copies': before['generation']}


######################################################################################################################################################
# report_preexisting 関数
# 構築前から存在する物の種類と件数だけを表示する。
######################################################################################################################################################
def report_preexisting(saved):
    for item in saved.get('preexisting', []):
        print('構築前から存在: ' + item['kind'] + ' ' + str(item['count']) + '件', file=sys.stderr)


######################################################################################################################################################
# preexisting_items 関数
# 前の構築の残りを、秘密の内容を出さず種類と件数で区別する。
######################################################################################################################################################
def preexisting_items(user, home):
    result = []
    if user:
        result.append({'kind': 'account', 'count': 1})
    for kind, path in (('user-ssh', Path(home) / '.ssh'), ('root-ssh', Path('/root/.ssh')), ('repository', Path(home) / 'Linux'), ('state', Path('/var/lib/linux-setup'))):
        if path.exists() or path.is_symlink():
            result.append({'kind': kind, 'count': len(list(path.iterdir())) if path.is_dir() and not path.is_symlink() else 1})
    if shutil.which('tailscale'):
        result.append({'kind': 'tailscale', 'count': 1})
    return result


######################################################################################################################################################
# retained_packages 関数
# 既存ソフトの更新だけを一覧にし、旧版の再導入や削除はしない。
######################################################################################################################################################
def retained_packages(before, current):
    return [dict(name=name, before=version, after=current[name]) for name, version in sorted(before['packages'].items()) if name in current and current[name] != version]


######################################################################################################################################################
# preserve_current 関数
# 復旧前の内容を別の所有者限定領域へ一度保存し、再開時も最初の控えを保持する。
######################################################################################################################################################
def preserve_current(before, after):
    generation = str(uuid.UUID(before['generation']))
    if generation != before['generation'] or RESTORE_COPIES.is_symlink():
        raise ValueError('restore copy identity')
    RESTORE_COPIES.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder = RESTORE_COPIES / generation
    if folder.is_symlink() or RESTORE_COPIES.stat().st_mode & 0o077 or RESTORE_COPIES.stat().st_uid != 0:
        raise ValueError('restore copy permissions')
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.stat().st_mode & 0o077 or folder.stat().st_uid != 0:
        raise ValueError('restore copy directory permissions')
    record = folder / 'current.json'
    if record.is_symlink():
        raise ValueError('restore record link')
    if record.exists():
        saved = json.loads(record.read_text())
        if saved['machine_id'] != before['machine_id'] or saved['generation'] != generation:
            raise ValueError('restore copy belongs to another host')
        for name, item in saved['files'].items():
            if item['kind'] == 'file':
                copy = folder / 'files' / name.lstrip('/')
                if copy.is_symlink() or hashlib.sha256(copy.read_bytes()).hexdigest() != item['sha256']:
                    raise ValueError('restore copy changed')
        if saved.get('pve_database_sha256'):
            database = folder / 'pve-current.db'
            if database.is_symlink() or hashlib.sha256(database.read_bytes()).hexdigest() != saved['pve_database_sha256']:
                raise ValueError('restore database copy changed')
        return
    paths = list(after.get('paths', before['paths']))
    if after.get('account'):
        paths.append(after['account']['home'] + '/.ssh')
    files = inventory(paths, before.get('shallow_paths', []))
    for name, item in files.items():
        if item['kind'] != 'file':
            continue
        copy = folder / 'files' / name.lstrip('/')
        copy.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if copy.is_symlink():
            raise ValueError('restore copy link')
        shutil.copyfile(name, copy)
        copy.chmod(0o600)
        if hashlib.sha256(copy.read_bytes()).hexdigest() != item['sha256']:
            raise ValueError('file changed during restore snapshot')
    database_hash = None
    if before['name'] in ('pve-01', 'pve-02', 'pve-03'):
        from contextlib import closing
        target = folder / 'pve-current.db'
        if target.is_symlink():
            raise ValueError('restore database copy link')
        with closing(sqlite3.connect('file:/var/lib/pve-cluster/config.db?mode=ro', uri=True)) as source, closing(sqlite3.connect(target)) as destination:
            source.backup(destination)
        target.chmod(0o600)
        database_hash = hashlib.sha256(target.read_bytes()).hexdigest()
    save(record, dict(pve_database_sha256=database_hash, generation=generation, machine_id=before['machine_id'], files=files, account=account(before['username']), packages=packages(), retained_packages=retained_packages(before, packages())))


######################################################################################################################################################
# validate_pve_scope 関数
# DB全体の内容一致ではなく、記録外の設定とゲスト・storageの追加を拒否する。
######################################################################################################################################################
def validate_pve_scope(before, after):
    source = STATE / 'pve-before.db'
    if source.is_symlink() or hashlib.sha256(source.read_bytes()).hexdigest() != before['pve_database_sha256']:
        raise ValueError('PVE baseline copy changed')
    original = pve_configuration(source)
    current = pve_configuration()
    known = original.keys() | (after.get('pve_configuration') or {}).keys()
    for name in current:
        if name not in known:
            if not re.fullmatch(r'nodes/pve-0[1-3]/(?:lrm_status|pve-ssl\.(?:pem|key)|ssh_known_hosts)', name):
                raise ValueError('unrecorded PVE configuration')
        guest = re.fullmatch(r'nodes/([^/]+)/(qemu-server|lxc)/(\d+)\.conf', name)
        if guest and (guest[2] != 'qemu-server' or (guest[1], guest[3]) not in {('pve-01', '101'), ('pve-02', '201'), ('pve-03', '301')}):
            raise ValueError('unmanaged PVE guest')
    plan_file = Path('/root/linux-setup/plan.json')
    # storage.cfgは複数用途を含むため、専用storage以外の追加を許可しない。
    expected = storage_names(STATE / 'pve-before.db')
    managed = set()
    if plan_file.exists():
        plan = json.loads(plan_file.read_text())
        managed = {plan['storage']['rbd_pool'], plan['storage']['cephfs_name']}
    elif (STATE / 'storage-names.json').exists():
        managed = set(json.loads((STATE / 'storage-names.json').read_text()))
    else:
        raise ValueError('storage plan missing')
    if storage_names(Path('/var/lib/pve-cluster/config.db')) - expected - managed:
        raise ValueError('unmanaged PVE storage')


######################################################################################################################################################
# storage_names 関数
# PVEのstorage.cfgからstorage IDを読み、曖昧な重複を拒否する。
######################################################################################################################################################
def storage_names(path):
    from contextlib import closing
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as database:
        rows = database.execute("SELECT data FROM tree WHERE parent=0 AND name='storage.cfg'").fetchall()
    if not rows:
        return set()
    if len(rows) != 1:
        raise ValueError('duplicate storage configuration')
    text = rows[0][0]
    if isinstance(text, bytes):
        text = text.decode()
    names = []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#') or line[0].isspace():
            continue
        match = re.fullmatch(r'[a-z][a-z0-9_-]*:\s+([A-Za-z0-9][A-Za-z0-9_-]*)\s*', line)
        if not match or match[1] in names:
            raise ValueError('invalid storage configuration')
        names.append(match[1])
    return set(names)


######################################################################################################################################################
# verify_pve_restored 関数
# 元の設定を残し、作成したゲスト・storage・クラスタ設定が消えたことを確認する。
######################################################################################################################################################
def verify_pve_restored(before):
    original = pve_configuration(STATE / 'pve-before.db')
    current = pve_configuration()
    for name, value in original.items():
        volatile = name == 'ha/manager_status' or re.fullmatch(r'nodes/pve-0[1-3]/lrm_status', name)
        if name != 'priv/authorized_keys' and not volatile and current.get(name) != value:
            raise ValueError('original PVE configuration not restored')
    if 'corosync.conf' in current or any('/qemu-server/' in name or '/lxc/' in name for name in current):
        raise ValueError('created PVE configuration remains')
    if storage_names(Path('/var/lib/pve-cluster/config.db')) != storage_names(STATE / 'pve-before.db'):
        raise ValueError('created storage remains')


######################################################################################################################################################
# unmanaged 関数
# 管理外の名前を記録し、解体対象には取り込まない。
######################################################################################################################################################
def unmanaged(before, after, files, installed):
    path = STATE / 'unmanaged.json'
    old = json.loads(path.read_text()) if path.exists() else {'files': [], 'packages': []}
    value = {
        'files': sorted(set(old['files']) | (files.keys() - before['files'].keys() - after['files'].keys())),
        'packages': sorted(set(old['packages']) | (installed.keys() - before['packages'].keys() - after['packages'].keys()))
    }
    save(path, value)
    if any(value.values()):
        print('管理外のファイル・ソフトを検出しました。unmanaged.jsonを確認してください', file=sys.stderr)
    return value


######################################################################################################################################################
# tracked_operation 関数
# 変更操作の終了コードを保持し、記録の失敗は別の警告として残す。
######################################################################################################################################################
def tracked_operation(script=None, script_file=None):
    import fcntl
    before = json.loads((STATE / 'before.json').read_text())
    if before['name'] != socket.gethostname().split('.')[0] or before['machine_id'] != Path('/etc/machine-id').read_text().strip():
        raise ValueError('operation host identity')
    lock = STATE / 'operation.lock'
    if lock.is_symlink():
        raise ValueError('operation lock link')
    with lock.open('a') as handle:
        lock.chmod(0o600)
        fcntl.flock(handle, fcntl.LOCK_EX)
        after = json.loads((STATE / 'after.json').read_text())
        current = current_inventory(before, after)
        excluded = unmanaged(before, after, current, packages())
        homes = {Path(after['account']['home'] if after.get('account') else '/home/' + before['username'])}
        if before['name'] == 'pve-01':
            homes.add(Path('/root'))
        old_trees = {str(p) for home in homes for pattern in ('Linux-new-*', 'Linux-before-sync-*') for p in home.glob(pattern)}
        pending = STATE / 'checkpoint-pending.json'
        save(pending, {'generation': before.get('generation', '')})
        result = subprocess.run(['bash', script_file] if script_file else ['bash', '-s'], input=None if script_file else script, text=True, check=False)
        try:
            paths = list(after.get('paths', before['paths']))
            for home in homes:
                for pattern in ('Linux-new-*', 'Linux-before-sync-*'):
                    for path in home.glob(pattern):
                        if str(path) in old_trees:
                            continue
                        if not re.fullmatch(r'Linux-(?:new|before-sync)-[A-Za-z0-9]{8}', path.name) or path.is_symlink():
                            raise ValueError('repository copy scope')
                        if str(path) not in paths:
                            paths.append(str(path))
            after['paths'] = paths
            after['files'].update({k: v for k, v in inventory(paths, before.get('shallow_paths', [])).items() if k not in excluded['files']})
            after['packages'].update({k: v for k, v in packages().items() if k not in excluded['packages']})
            save(STATE / 'after.json', after)
            checkpoint()
            pending.unlink()
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            print('操作の終了コード=' + str(result.returncode) + '。操作後の記録に失敗しました。次回に再記録します', file=sys.stderr)
        return result.returncode


######################################################################################################################################################
# prune_restore_copies 関数
# 同じ機器の前世代の認証情報の控えだけを削除する。
######################################################################################################################################################
def prune_restore_copies():
    before = json.loads((STATE / 'before.json').read_text())
    if before['machine_id'] != Path('/etc/machine-id').read_text().strip() or RESTORE_COPIES.is_symlink():
        raise ValueError('restore copy host')
    if not RESTORE_COPIES.exists():
        return
    for folder in RESTORE_COPIES.iterdir():
        if folder.name == before['generation']:
            continue
        if folder.is_symlink() or not folder.is_dir() or str(uuid.UUID(folder.name)) != folder.name:
            raise ValueError('restore copy scope')
        record = folder / 'current.json'
        if record.is_symlink():
            raise ValueError('restore copy record link')
        saved = json.loads(record.read_text())
        if saved['generation'] != folder.name or saved['machine_id'] != before['machine_id']:
            raise ValueError('restore copy ownership')
        expected = {'current.json'}
        for name, item in saved['files'].items():
            if item['kind'] == 'file':
                relative = Path('files') / name.lstrip('/')
                if '..' in relative.parts:
                    raise ValueError('restore copy path')
                expected.add(relative.as_posix())
        if saved.get('pve_database_sha256'):
            expected.add('pve-current.db')
        for name in list(expected):
            expected.update(p.as_posix() for p in Path(name).parents if p != Path('.'))
        if any(p.is_symlink() or p.relative_to(folder).as_posix() not in expected for p in folder.rglob('*')):
            raise ValueError('restore copy unowned path')
        shutil.rmtree(folder)


######################################################################################################################################################
# legacy_cron_line 関数
# 旧更新・検査の起動行と、そのAnsible識別行だけを選ぶ。
######################################################################################################################################################
def legacy_cron_line(line):
    return bool(
        re.search(r'(?:platforms/scripts/update|/minecraft_cron[12]|/kubernetes_cron)\.sh(?:\s|$)', line) or
        re.fullmatch(r'#Ansible: (?:update|minecraft_cron[12]|kubernetes_cron_and_update|kubernetes_cron)\s*', line)
    )


######################################################################################################################################################
# LegacyJobsBusyクラス
# 終了待ちが必要な既存ジョブを、読取り失敗と区別する。
######################################################################################################################################################
class LegacyJobsBusy(ValueError):
    pass


######################################################################################################################################################
# active_legacy_jobs 関数
# 現在の呼出し元を除き、旧ジョブとパッケージ操作の実行中は構築を拒否する。
######################################################################################################################################################
def active_legacy_jobs(proc=Path('/proc')):
    ancestors, pid = set(), os.getpid()
    while pid:
        ancestors.add(pid)
        status = (proc / str(pid) / 'status').read_text()
        pid = int(re.search(r'^PPid:\s+(\d+)$', status, re.M)[1])
    for folder in proc.iterdir():
        if not folder.name.isdigit() or int(folder.name) in ancestors:
            continue
        try:
            args = (folder / 'cmdline').read_bytes().decode('utf-8', errors='replace').split('\0')
            name = (folder / 'comm').read_text().strip()
        except (FileNotFoundError, ProcessLookupError):
            continue
        if (
            legacy_cron_line(' '.join(args)) or
            name == 'CRON' or
            re.search(r'(?:^|/)setup\.sh\s+(?:--\S+\s+)*update(?:\s|$)', ' '.join(args)) or
            Path(args[0]).name in ('apt', 'apt-get', 'dpkg', 'unattended-upgrade')
        ):
            raise LegacyJobsBusy('旧ジョブまたはパッケージ操作が実行中です')


######################################################################################################################################################
# wait_legacy_jobs 関数
# 既存ジョブを強制終了せず、期限付きで完了を待つ。
######################################################################################################################################################
def wait_legacy_jobs(timeout=1800):
    deadline = time.monotonic() + timeout
    while True:
        try:
            active_legacy_jobs()
            return
        except LegacyJobsBusy:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError('既存ジョブの終了待ちが上限に達したため、構築を止めました') from None
            print('既存ジョブの終了を待っています（残り最大' + str(int(remaining)) + '秒）', flush=True)
            time.sleep(min(10, remaining))


######################################################################################################################################################
# quiesce_cron 関数
# 元のcrontabを保った記録を確認し、共通設定より前に旧cronの競合を除く。
######################################################################################################################################################
def quiesce_cron():
    before = json.loads((STATE / 'before.json').read_text())
    if before['name'] != socket.gethostname().split('.')[0] or before['machine_id'] != Path('/etc/machine-id').read_text().strip():
        raise ValueError('cron host identity')
    users = ('root', before['username'])
    paths = [Path('/var/spool/cron/crontabs') / user for user in users]
    if any(str(path) not in before['paths'] for path in paths):
        raise ValueError('旧cronの変更前の記録がありません。構築を続けられません')
    others = [
        Path('/etc/crontab'), *Path('/etc/cron.d').glob('*'),
        *(p for p in Path('/var/spool/cron/crontabs').glob('*') if p not in paths)
    ]
    for path in others:
        if path.is_file() and any(legacy_cron_line(line) for line in path.read_text().splitlines()):
            raise ValueError('管理対象外の旧cronがあります。構築を続けられません')
    pending = STATE / 'cron-pending.json'
    legacy = False
    for user, path in zip(users, paths):
        if path.is_symlink():
            raise ValueError('crontab link')
        if path.exists():
            legacy = legacy or any(legacy_cron_line(line) for line in run(['crontab', '-u', user, '-l']).splitlines())
    if not legacy and not pending.exists():
        wait_legacy_jobs()
        return
    for path in [*paths, *others]:
        if path.is_file() and not Path('/run/crond.reboot').exists() and any(line.lstrip().startswith('@reboot') and not legacy_cron_line(line) for line in path.read_text().splitlines()):
            raise ValueError('再起動時のcronがあるため、サービスを再起動せず構築を止めました')
    active = run(['systemctl', 'is-active', 'cron'], accepted=(0, 1, 3, 4))
    if active not in ('active', 'inactive', 'unknown', 'failed'):
        raise ValueError('cron transition in progress')
    if active == 'active' and run(['systemctl', 'show', 'cron', '--property=KillMode', '--value']) != 'process':
        raise ValueError('既存ジョブを終了させずにcronを停止できません')
    for hook in ('ExecStop', 'ExecStopPost'):
        if active == 'active' and run(['systemctl', 'show', 'cron', '--property=' + hook, '--value']):
            raise ValueError('独自のcron停止処理があるため構築を続けられません')
    if active == 'active':
        wait_legacy_jobs()
    restart = active == 'active'
    if pending.exists():
        saved = json.loads(pending.read_text())
        if saved.get('generation') != before['generation'] or type(saved.get('restart')) is not bool:
            raise ValueError('cron restart record')
        restart = restart or saved['restart']
    save(pending, {'generation': before['generation'], 'restart': restart})
    save(STATE / 'checkpoint-pending.json', {'generation': before['generation']})
    try:
        if active == 'active':
            run(['systemctl', 'stop', 'cron'])
            if run(['systemctl', 'is-active', 'cron'], accepted=(0, 1, 3, 4)) != 'inactive':
                raise ValueError('cron did not stop')
        for user, path in zip(users, paths):
            if path.is_symlink():
                raise ValueError('crontab link')
            if not path.exists():
                continue
            original = run(['crontab', '-u', user, '-l'])
            lines = original.splitlines()
            kept = [line for line in lines if not legacy_cron_line(line)]
            if kept != lines:
                result = subprocess.run(['crontab', '-u', user, '-'], input='\n'.join(kept) + '\n', text=True, capture_output=True, timeout=30)
                if result.returncode or any(legacy_cron_line(line) for line in run(['crontab', '-u', user, '-l']).splitlines()):
                    raise ValueError('legacy cron removal failed')
        wait_legacy_jobs(timeout=30)
    finally:
        if restart:
            run(['systemctl', 'start', 'cron'])
            if run(['systemctl', 'is-active', 'cron'], accepted=(0, 1, 3, 4)) != 'active':
                raise ValueError('cron restart failed')
        checkpoint()
        (STATE / 'checkpoint-pending.json').unlink(missing_ok=True)
        pending.unlink()


######################################################################################################################################################
# main 関数
# 物理機の変更前と完了時の記録を扱い、失敗の詳細を表示しない。
# @return なし
######################################################################################################################################################
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('capture', 'checkpoint', 'plan', 'restore', 'restore-pve', 'track', 'track-file', 'prune-copies', 'prepare-reboot', 'quiesce-cron'))
    parser.add_argument('--user')
    parser.add_argument('--operation', default='managed-operation')
    parser.add_argument('--script-file')
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', args.operation):
        raise ValueError('operation label')
    if os.geteuid() != 0:
        raise ValueError('root required')
    if args.action in ('track', 'track-file'):
        code = tracked_operation(script=sys.stdin.read()) if args.action == 'track' else tracked_operation(script_file=args.script_file)
        if code:
            print('失敗した処理: ' + args.operation + ' exit=' + str(code), file=sys.stderr)
        raise SystemExit(code)
    elif args.action == 'quiesce-cron':
        quiesce_cron()
    elif args.action == 'prepare-reboot':
        before = json.loads((STATE / 'before.json').read_text())
        after = json.loads((STATE / 'after.json').read_text())
        unmanaged(before, after, current_inventory(before, after), packages())
        checkpoint()
        (STATE / 'checkpoint-pending.json').unlink(missing_ok=True)
    elif args.action == 'prune-copies':
        prune_restore_copies()
    elif args.action == 'capture':
        capture(args.user)
    elif args.action == 'checkpoint':
        checkpoint()
        (STATE / 'checkpoint-pending.json').unlink(missing_ok=True)
    elif args.action == 'restore':
        print(json.dumps(restore(sys.stdin.read().strip())))
    elif args.action == 'restore-pve':
        restore_pve_database()
    else:
        before = json.loads((STATE / 'before.json').read_text())
        after = json.loads((STATE / 'after.json').read_text())
        check_account(before, after)
        files, added = restoration_plan(before, after, current_inventory(before, after), packages())
        print(json.dumps({'name': before['name'], 'files': len(files), 'added_packages': len(added)}))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        print('変更前の状態を確実に保存・照合できません。変更を続けないでください', file=sys.stderr)
        raise SystemExit(1)
