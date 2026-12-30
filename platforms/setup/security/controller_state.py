######################################################################################################################################################
# ファイル   : controller_state.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""101の実配置と禁止印を照合する。"""
import ipaddress
from pathlib import Path

HOSTS = ('pve-01', 'pve-02', 'pve-03')


######################################################################################################################################################
# definition 関数
# 停止中も定義が1台に限られることを確かめる。
######################################################################################################################################################
def definition(folder):
    paths = list(folder.glob('*/qemu-server/101.conf'))
    if len(paths) != 1 or paths[0].parents[1].name not in HOSTS:
        raise ValueError('101 definition')
    return paths[0].parents[1].name


######################################################################################################################################################
# classify 関数
# 所有の照合後に呼び、一覧と定義が食い違う時は通常運転に戻さない。
######################################################################################################################################################
def classify(rows, defined, *, isolated=False, maintenance=False, moving=False):
    if isolated:
        return 'isolated'
    candidates = [row for row in rows if row.get('vmid') == 101]
    if len(candidates) != 1 or defined not in HOSTS:
        return 'unknown'
    row = candidates[0]
    if row.get('node') != defined or row.get('type') != 'qemu' or row.get('status') not in ('running', 'stopped'):
        return 'unknown'
    if maintenance:
        return 'unknown' if moving or defined != HOSTS[0] else 'maintenance'
    if moving:
        return 'moving'
    if defined != HOSTS[0] or row.get('lock'):
        return 'unknown'
    return row['status']


######################################################################################################################################################
# physical 関数
# 物理機の共有記録と緊急停止のローカル記録も見る。
######################################################################################################################################################
def physical(rows, nodes=Path('/etc/pve/nodes'), shared=Path('/etc/pve/priv'), local=Path('/var/lib/linux-incident')):
    try:
        if (local / 'blocked').exists() or any(shared.glob('linux-incident-*')):
            return 'isolated'
        markers = {p.name for p in shared.iterdir() if p.name.startswith('linux-101-')}
        if markers - {'linux-101-move', 'linux-101-maintenance'}:
            return 'unknown'
        return classify(rows, definition(nodes), maintenance='linux-101-maintenance' in markers, moving='linux-101-move' in markers)
    except (OSError, ValueError, TypeError, AttributeError):
        return 'unknown'


######################################################################################################################################################
# pinned_ssh 関数
# 復旧時の接続を登録済みのアドレスと機器別のホスト鍵に限定する。
######################################################################################################################################################
def pinned_ssh(folder, addresses, node):
    if node not in HOSTS:
        raise ValueError('ssh host')
    address = str(ipaddress.ip_address(addresses[node]))
    return [
        'ssh', '-oBatchMode=yes', '-oGlobalKnownHostsFile=/dev/null', '-oConnectTimeout=5',
        '-oStrictHostKeyChecking=yes', '-oHostKeyAlias=' + node,
        '-oUserKnownHostsFile=' + str(folder / 'recovery-hosts'), 'root@' + address
    ]


######################################################################################################################################################
# observation 関数
# 101が使えない間は物理機に項目ごとの最新の実測値を置く。
######################################################################################################################################################
def observation(number, facts, uid=''):
    try:
        import json
        import os
        import socket
        import time
        import uuid
        base = Path('/var/lib/linux-incident')
        if not base.is_dir() or base.is_symlink() or base.stat().st_uid or base.stat().st_mode & 0o077:
            return
        machine = socket.gethostname().split('.')[0]
        owner = Path('/var/lib/linux-setup/cluster-owner').read_text().strip()
        sequence = uuid.uuid4().hex
        row = dict(number=number, machine=machine, owner=owner, at=time.time(), sequence=sequence, facts=facts, uid=uid)
        prior = base / ('observation-' + number + '.json')
        if number == 'H08-03' and facts.get('generation_id') and prior.is_file() and not prior.is_symlink():
            old = json.loads(prior.read_bytes())
            if all(old[key] == row[key] for key in ('number', 'machine', 'owner', 'uid')) and 0 <= row['at'] - old['at'] <= 86400:
                if old['facts'].get('generation_id') == facts['generation_id'] and old['facts'].get('moved_at') == facts.get('moved_at'):
                    row['facts'] = {**old['facts'], **facts}
        path = base / ('.observation-' + sequence)
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w') as stream:
            json.dump(row, stream)
            stream.flush()
            os.fsync(stream.fileno())
        path.replace(base / ('observation-' + number + '.json'))
    except Exception:
        return
