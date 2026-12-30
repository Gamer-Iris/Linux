######################################################################################################################################################
# ファイル   : controller_recovery.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""共有ディスクを持つ管理VMの停止世代と移設段階を照合する。"""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import uuid

if __package__:
    from security import incident_isolation as incident
else:
    import incident_isolation as incident

BASE = Path('/var/lib/linux-setup')
SHARED = Path('/etc/pve/priv')
NODES = Path('/etc/pve/nodes')
BLOCKED = Path('/run/linux-recovery-blocked')
BOOT_ID = Path('/proc/sys/kernel/random/boot_id')
MOVE = SHARED / 'linux-101-move'
MAINT = SHARED / 'linux-101-maintenance'
HOSTS = ('pve-01', 'pve-02', 'pve-03')
LOCAL = socket.gethostname().split('.')[0]
SCRIPT = str(BASE / 'incident_isolation.py')
GIB = 1024 ** 3
REVIEWED = None


######################################################################################################################################################
# require 関数
# 安全条件を満たさない場合は操作を打ち切る。
######################################################################################################################################################
def require(ok, reason):
    if not ok:
        raise ValueError(reason)


######################################################################################################################################################
# run 関数
# 固定したコマンドの結果を取り込み、エラー本文は表示しない。
######################################################################################################################################################
def run(*args, timeout=60):
    return subprocess.run(list(args), check=True, capture_output=True, text=True, timeout=timeout).stdout.strip()


######################################################################################################################################################
# inventory 関数
# 初回の物理機と共有領域に結び付く情報だけを保存する。
######################################################################################################################################################
def inventory(owner, pool, fs, address):
    require(LOCAL == HOSTS[0], 'inventory host')
    data = {
        'owner': owner, 'fsid': run('ceph', 'fsid'), 'pool': pool, 'fs': fs,
        'ip': address, 'machine': Path('/etc/machine-id').read_text().strip(),
        'cpu': cpu(), 'vms': {}
    }
    for vm, node in incident.TARGETS:
        item = incident.inspect_one(owner, vm, enroll=True)
        require(item['node'] == node, 'initial location')
        conf = config(node, vm)
        require(not conf.get('lock') and conf.get('onboot') == 1 and conf['digest'] == item['digest'], 'enrollment state')
        require(incident.normal(conf['net0']) == conf['net0'] and int(conf['balloon']) == 0, 'enrollment guard')
        require(all(conf[k].startswith(pool + ':vm-' + str(vm) + '-') for k in ('scsi0', 'ide2')), 'disk ownership')
        require(int(conf['memory']) > 0 and int(conf['cores']) > 0 and int(conf.get('sockets', 1)) > 0, 'capacity')
        data['vms'][str(vm)] = {k: conf[k] for k in ('net0', 'scsi0', 'ide2', 'smbios1', 'memory', 'cores', 'cpu')}
        if 'sockets' in conf:
            data['vms'][str(vm)]['sockets'] = conf['sockets']
    return data


######################################################################################################################################################
# install 関数
# 初期構築の認証済み経路で照合情報と復旧用の固定処理を配る。
######################################################################################################################################################
def install(builder):
    from maintenance.recovery_delivery import distribute
    storage = builder.settings['storage']
    data = inventory(builder.owner, storage['rbd_pool'], storage['cephfs_name'], builder.machines[0]['ip'])
    hosts = {host['name']: host for host in (*builder.cluster, *builder.machines)}

    ##################################################################################################################################################
    # execute 関数
    # 構築中の接続だけを使い、引き継ぎ前に配布する。
    ##################################################################################################################################################
    def execute(name, script, read):
        return builder.execute(hosts[name], '復旧用の所属照合' if read else '復旧用の手順の登録', script)

    distribute(data, hosts, execute, initial=True)


######################################################################################################################################################
# plan 関数
# 機器名だけで別のクラスタを受け入れない。
######################################################################################################################################################
def plan(owner):
    data = json.loads((BASE / 'recovery.json').read_text())
    require(data['owner'] == owner and LOCAL in HOSTS, 'cluster owner')
    if 'machines' in data:
        require(data['machines'][LOCAL] == Path('/etc/machine-id').read_text().strip(), 'machine')
    if LOCAL == HOSTS[0]:
        require(data['machine'] == Path('/etc/machine-id').read_text().strip(), 'machine')
    return data


######################################################################################################################################################
# config 関数
# 所有と現在の配置を再確認してから起動に使う設定を読む。
######################################################################################################################################################
def config(node, vm=101):
    return incident.api('get', f'/nodes/{node}/qemu/{vm}/config', '--current', '1')


######################################################################################################################################################
# ssh 関数
# 既存のクラスタ鍵と登録済みホスト鍵だけを使う。
######################################################################################################################################################
def ssh(node):
    if __package__:
        from security.controller_state import pinned_ssh
    else:
        from controller_state import pinned_ssh
    return pinned_ssh(BASE, json.loads((BASE / 'recovery.json').read_text())['addresses'], node)


######################################################################################################################################################
# record 関数
# 世代と実行段階を物理機に追記し、多数側にも禁止印を残す。
######################################################################################################################################################
def record(state, stage):
    state['stage'] = stage
    state['time'] = time.time_ns()
    body = json.dumps(state, sort_keys=True).encode()
    incident.save(incident.STATE / (str(state['time']) + '-' + stage + '.json'), body)
    if state['action'] == 'start':
        temp = incident.STATE / ('receipt-' + uuid.uuid4().hex)
        incident.save(temp, body)
        temp.replace(incident.STATE / ('start-' + state['generation']))
    if state['action'] == 'move':
        temp = SHARED / ('linux-stage-' + state['generation'])
        temp.write_bytes(body)
        temp.replace(MOVE)
        require(MOVE.read_bytes() == body, 'move marker')
    os.sync()


######################################################################################################################################################
# members 関数
# 復電時の単独起動や想定外の投票構成を拒否する。
######################################################################################################################################################
def members(degraded):
    rows = incident.api('get', '/cluster/status')
    nodes = [r for r in rows if r['type'] == 'node']
    clusters = [r for r in rows if r['type'] == 'cluster']
    expected = set(HOSTS[1:] if degraded else HOSTS)
    if degraded == 'away':
        expected = {r['name'] for r in nodes if r['online']}
        require(set(HOSTS[1:]) <= expected, 'PVE recovery quorum')
    if degraded is None:
        expected = {r['name'] for r in nodes if r['online']}
        require(HOSTS[0] in expected and len(expected) >= 2, 'PVE quorum')
    require(len(clusters) == 1 and clusters[0]['quorate'] == 1, 'PVE quorum')
    require(len(nodes) == 3 and {r['name'] for r in nodes} == set(HOSTS), 'PVE members')
    require({r['name'] for r in nodes if r['online']} == expected, 'PVE online')
    votes = run('pvecm', 'status')
    for label, number in [('Expected votes', 3), ('Total votes', len(expected)), ('Quorum', 2)]:
        require(re.search(r'(?m)^' + label + r':\s+' + str(number) + r'\s*$', votes), 'votes')
    return expected


######################################################################################################################################################
# ceph_warnings 関数
# Cephの警告名を表示し、起動を妨げる異常を除いて名前を返す。
######################################################################################################################################################
def ceph_warnings(health, dump):
    if __package__:
        from security.ceph_safety import warnings
    else:
        from ceph_safety import warnings
    return warnings(health, dump)


######################################################################################################################################################
# approve_warnings 関数
# ほかの承認がない段階では警告がある時だけ継続を確認する。
######################################################################################################################################################
def approve_warnings():
    if REVIEWED:
        require(input('表示されたCeph警告を確認して続ける場合だけ CEPH: ') == 'CEPH', 'warning approval')


######################################################################################################################################################
# ceph_json 関数
# Cephの照合には構造化した出力だけを使う。
######################################################################################################################################################
def ceph_json(*args):
    return json.loads(run('ceph', *args, '-f', 'json'))


######################################################################################################################################################
# storage 関数
# Cephの空き、複製先と縮退の原因を検査する。
######################################################################################################################################################
def storage(data, expected):
    status = json.loads(run('ceph', 'status', '-f', 'json'))
    mons = set(status['quorum_names'])
    require(status['fsid'] == data['fsid'] and mons <= set(HOSTS) and len(mons) >= 2, 'MON')
    if len(expected) == 2:
        require(mons == expected, 'MON membership')
    fs = json.loads(run('ceph', 'fs', 'get', data['fs'], '-f', 'json'))['mdsmap']
    require(any(m['state'] == 'up:active' and m['name'] in expected for m in fs['info'].values()), 'MDS')
    if __package__:
        from security.ceph_safety import pool_check
    else:
        from ceph_safety import pool_check
    names = (data['pool'], data['fs'] + '_data', data['fs'] + '_metadata')
    require(len(set(names)) == 3, 'pool names')
    pool_check(dict.fromkeys(names, GIB + 1), ceph_json, io_check, expected=expected, reviewed=REVIEWED)


######################################################################################################################################################
# cpu 関数
# 起動時の命令セットに影響するCPUの種類を照合する。
######################################################################################################################################################
def cpu():
    lines = Path('/proc/cpuinfo').read_text().split('\n\n')[0].splitlines()
    values = dict(line.split(':', 1) for line in lines if ':' in line)
    return {key.strip(): value.strip() for key, value in values.items() if key.strip() in ('vendor_id', 'cpu family', 'model')}


######################################################################################################################################################
# measure 関数
# 同居するworker以外の負荷を実測し、管理VM分は全割当を見込む。
######################################################################################################################################################
def measure(data):
    require(cpu() == data['cpu'] and len(cpu()) == 3, 'CPU model')
    swap = run('swapon', '--show', '--noheadings').splitlines()
    require(not swap, 'swap')
    require(Path('/sys/class/net/vmbr0/bridge').is_dir(), 'bridge')
    vm = 201 if LOCAL == HOSTS[1] else 301
    conf = config(LOCAL, vm)
    worker = data['vms'][str(vm)]
    require(all(conf[k] == worker[k] for k in ('cores', 'memory', 'cpu')) and int(conf['balloon']) == 0, 'worker')
    require(int(conf.get('sockets', 1)) == int(worker.get('sockets', 1)), 'worker sockets')
    require(incident.inspect_one(data['owner'], vm)['node'] == LOCAL, 'worker owner')
    require(not any(r['node'] == LOCAL and r['vmid'] != vm and r['status'] != 'stopped' for r in incident.api('get', '/cluster/resources', '--type', 'vm')), 'other guest')
    mem = []
    busy = []
    previous = None
    for _ in range(11):
        values = {k: int(v.split()[0]) * 1024 for k, v in (line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())}
        guest = int(Path(f'/sys/fs/cgroup/qemu.slice/{vm}.scope/memory.stat').read_text().split('anon ', 1)[1].split()[0])
        free = values['MemAvailable']
        total = values['MemTotal']
        mem.append(total - free - min(guest, int(worker['memory']) * 1024 ** 2))
        ticks = list(map(int, Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
        current = (sum(ticks), ticks[3])
        if previous:
            busy.append(1 - (current[1] - previous[1]) / (current[0] - previous[0]))
        previous = current
        time.sleep(1)
    count = len(os.sched_getaffinity(0))
    control = data['vms']['101']
    return dict(
        swap=len(swap), total=total, free=free, peak=max(mem), extra=max(mem) - mem[-1], cores=count, busy=max(busy) * count,
        worker=int(worker['memory']) * 1024 ** 2, extra_ram=int(control['memory']) * 1024 ** 2,
        extra_cpu=int(control['cores']) * int(control.get('sockets', 1))
    )


######################################################################################################################################################
# capacity 関数
# 通常点検で実測した同時負荷の上限を機器と構成に結び付ける。
######################################################################################################################################################
def capacity(data, collect=False):
    require(LOCAL in HOSTS[1:], 'worker host')
    sample = measure(data)
    key = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    path = incident.STATE / ('capacity-' + key)
    if not collect:
        require(path.is_file(), 'no peak record')
    prior = json.loads(path.read_text()) if path.exists() else sample
    require(all(sample[k] == prior[k] for k in ('total', 'cores')), 'capacity changed')
    peak = max(prior['peak'], sample['peak'])
    sample['extra'] += peak - sample['peak']
    sample['peak'] = peak
    sample['busy'] = max(prior['busy'], sample['busy'])
    if collect:
        temp = path.with_suffix('.' + uuid.uuid4().hex)
        incident.save(temp, json.dumps(sample).encode())
        temp.replace(path)
    return sample


######################################################################################################################################################
# choose 関数
# 物理余裕を一か所で計算し、不足量と選択理由を残す。
######################################################################################################################################################
def choose(samples):
    eligible = {}
    for node, s in samples.items():
        ram = min(s['total'] * .9 - s['worker'] - s['extra_ram'] - s['peak'], s['free'] - s['extra_ram'] - s['extra'] - s['total'] * .1)
        cpu_left = s['cores'] * .9 - s['busy'] - s['extra_cpu']
        score = min(ram / s['total'], cpu_left / s['cores'])
        print(f'{node} 余裕（負なら不足） RAM {ram/GIB:+.3f} GiB、CPU {cpu_left:+.3f}、小さい方 {score:+.2%}')
        if score >= 0:
            eligible[node] = score
    require(eligible, 'capacity')
    winner = max(sorted(eligible), key=eligible.get)
    print('余裕率の小さい方が最大のため選択（同率なら02） ' + winner)
    return winner


######################################################################################################################################################
# io_check 関数
# 専用名前空間だけで短い書込みと読戻しを検査する。
######################################################################################################################################################
def io_check(pool):
    key = uuid.uuid4().hex
    args = ['rados', '-p', pool, '-N', 'linux-recovery']
    started = time.monotonic()
    subprocess.run([*args, 'put', key, '-'], input=key.encode(), capture_output=True, check=True, timeout=10)
    try:
        written = time.monotonic()
        require(run(*args, 'get', key, '-', timeout=10) == key, 'I/O')
        return dict(write_ms=(written - started) * 1000, read_ms=(time.monotonic() - written) * 1000)
    finally:
        run(*args, 'rm', key, timeout=10)


######################################################################################################################################################
# boot_ready 関数
# 起動前検査による失敗は復旧の妨げにせず、処理中の起動は待たせる。
######################################################################################################################################################
def boot_ready():
    unit = 'pve-guests.service'
    state = run('systemctl', 'show', '-p', 'ActiveState', '--value', unit)
    if state == 'failed' and BLOCKED.exists():
        recovery_failure(unit)
        return
    require(state == 'active' or state == 'inactive' and BLOCKED.with_suffix('.reset').exists(), 'boot')


######################################################################################################################################################
# recovery_failure 関数
# 抑止印に加えて起動前の復旧処理自体の失敗を確認する。
######################################################################################################################################################
def recovery_failure(unit):
    pre = run('systemctl', 'show', '-p', 'ExecStartPre', '--value', unit)
    commands = re.split(r'\{\s*path=', pre)
    require(any('before-guests' in cmd and re.search(r'status=[1-9]\d*', cmd) for cmd in commands), 'unrelated failure')


######################################################################################################################################################
# clear_block 関数
# 新しい抑止を残し、復旧で止めた起動前検査の失敗だけを解除する。
######################################################################################################################################################
def clear_block(data):
    if not BLOCKED.exists():
        return True
    permitted()
    if MOVE.exists():
        require(movement(data)['stage'] == 'away', 'move incomplete')
    unit = 'pve-guests.service'
    state = run('systemctl', 'show', '-p', 'ActiveState', '--value', unit)
    if state == 'failed':
        recovery_failure(unit)
        run('systemctl', 'reset-failed', unit)
        BLOCKED.with_suffix('.reset').touch()
        state = run('systemctl', 'show', '-p', 'ActiveState', '--value', unit)
    require(state == 'active' or state == 'inactive' and BLOCKED.with_suffix('.reset').exists(), 'guest service')
    permitted()
    BLOCKED.unlink(missing_ok=True)
    return True


######################################################################################################################################################
# clear_blocks 関数
# 到達できる各機で起動抑止の通知を解除し、失敗は機器別に残す。
######################################################################################################################################################
def clear_blocks(hosts=HOSTS):
    for node in hosts:
        try:
            require(peer(node, 'clear-block') is True, 'blocked')
        except Exception:
            print(node + ' 起動抑止の解除未確認。healthとjournalを確認してください', file=sys.stderr)


######################################################################################################################################################
# probe 関数
# 多数側の両機で配置、票、OSDと利用者を照合する。
######################################################################################################################################################
def probe(data, degraded):
    expected = members(degraded)
    storage(data, expected)
    require(not incident.api('get', '/cluster/ha/resources'), 'HA')
    require(not run('swapon', '--show', '--noheadings'), 'swap')
    require(run('timedatectl', 'show', '-p', 'NTPSynchronized', '--value') == 'yes', 'clock')
    boot_ready()
    require(not Path('/run/qemu-server/101.pid').exists(), 'QEMU')
    require(not incident.api('get', '/nodes/' + LOCAL + '/tasks', '--source', 'active', '--vmid', '101'), 'active tasks')
    watchers(data)
    return location()


######################################################################################################################################################
# watchers 関数
# 停止中は利用者ゼロ、稼働中はその機器からの利用だけを認める。
######################################################################################################################################################
def watchers(data, node=None):
    disks = data['vms']['101']
    for key in ('scsi0', 'ide2'):
        pool, name = disks[key].split(',')[0].split(':')
        require(pool == data['pool'] and name.startswith('vm-101-'), 'volume')
        result = json.loads(run('rbd', 'status', pool + '/' + name, '--format', 'json', timeout=10))
        clients = result['watchers']
        if node is None:
            require(clients == [], 'RBD watchers')
        else:
            require(len(clients) == 1 and clients[0]['address'].split(':')[0] == data['addresses'][node], 'RBD owner')
    return len(clients)


######################################################################################################################################################
# peer 関数
# 固定した相手機と同じ版の補助処理だけを呼び出す。
######################################################################################################################################################
def peer(node, action):
    if node == LOCAL:
        return helper(plan((BASE / 'cluster-owner').read_text().strip()), action)
    return json.loads(run(*ssh(node), 'python3', '-B', SCRIPT, action, timeout=180))


######################################################################################################################################################
# helper 関数
# 機器ごとの検査と旧公開印の失効、起動抑止の解除を行う。
######################################################################################################################################################
def helper(data, action):
    if action in ('placement', 'backup-location'):
        if __package__:
            from security.controller_state import physical
        else:
            from controller_state import physical
        members('away' if action == 'backup-location' and MOVE.exists() else False)
        row = incident.inspect_one(data['owner'], 101)
        rows = incident.api('get', '/cluster/resources', '--type', 'vm')
        state = physical(rows, NODES, SHARED, incident.STATE)
        if state in ('isolated', 'unknown'):
            return state
        current = config(row['node'])
        if row['node'] != location() or current['digest'] != row['digest'] or current.get('lock'):
            return 'unknown'
        if state != 'moving' and row['net0'] != data['vms']['101']['net0']:
            return 'unknown'
        if action == 'backup-location':
            if state == 'moving':
                move = movement(data)
                require(move['stage'] == 'away' and move['node'] == row['node'], 'move incomplete')
            else:
                require(state == 'running', 'not running')
            require(status(row['node']) == 'running' and row['net0'] == data['vms']['101']['net0'], 'backup location')
            return row['node']
        return state
    if action == 'clear-block':
        return clear_block(data)
    if action in ('measure', 'sample'):
        values = capacity(data, action == 'sample')
        if action == 'measure':
            try:
                values.update(io_check(data['pool']))
            except Exception:
                print('I/Oの実測値が未確認です', file=sys.stderr)
        return values
    if action == 'home-check':
        require(LOCAL == HOSTS[0], 'home')
        members(False)
        permitted()
        boot_ready()
        require(not Path('/run/qemu-server/101.pid').exists(), 'duplicate')
        paths = list(NODES.glob('*/qemu-server/101.conf'))
        require(len(paths) == 1 and paths[0].parents[1].name in HOSTS[1:], 'old definition')
        return [paths[0].parents[1].name, data]
    if action == 'revoke':
        mark = BASE / 'game-production'
        mark.unlink(missing_ok=True)
        os.sync()
        require(not mark.exists() and not mark.is_symlink(), 'authority')
        return True
    require(action in ('probe', 'reduced', 'isolated-probe', 'start-probe'), 'probe')
    if action == 'isolated-probe':
        require(incident.blocked() and not MAINT.exists(), 'isolation')
    else:
        permitted()
    return [probe(data, None if action == 'start-probe' else action == 'reduced'), data]


######################################################################################################################################################
# permitted 関数
# 隔離と保守は通常の復旧操作より優先する。
######################################################################################################################################################
def permitted(isolation=None):
    require(not MAINT.exists() and not any(p != MOVE for p in SHARED.glob('linux-101-*')), 'maintenance or planned stop')
    if isolation is None:
        require(not incident.blocked(), 'isolation')
    else:
        require(isolation and isolation == set(SHARED.glob('linux-incident-*')), 'new isolation')


######################################################################################################################################################
# stopped 関数
# 起動の直前に多数側の証拠と設定を取り直す。
######################################################################################################################################################
def stopped(data, node, degraded, isolation=None):
    permitted(isolation)
    check = 'isolated-probe' if isolation else 'reduced' if degraded else 'probe'
    if degraded is None:
        check = 'start-probe'
    hosts = members(degraded)
    for host in sorted(hosts):
        require(peer(host, check) == [node, data], 'peer state')
    require(members(degraded) == hosts, 'membership changed')
    row = incident.inspect_one(data['owner'], 101)
    require(row['node'] == node, 'location')
    conf = config(node)
    require(not conf.get('lock') and conf['digest'] == row['digest'], 'config')
    require(not any('pending' in item or item.get('delete') for item in incident.api('get', f'/nodes/{node}/qemu/101/pending')), 'pending')
    require(incident.api('get', f'/nodes/{node}/qemu/101/status/current')['status'] == 'stopped', 'running')
    original = data['vms']['101']
    for key in ('scsi0', 'ide2', 'cpu', 'cores', 'memory'):
        require(conf[key] == original[key], 'configuration')
    require({k for k in conf if re.fullmatch(r'(scsi|virtio|sata|ide|efidisk|tpmstate)\d+', k)} == {'scsi0', 'ide2'}, 'extra disks')
    require(conf['cpu'] == 'host' and int(conf.get('sockets', 1)) == int(original.get('sockets', 1)), '101 capacity')
    require(not incident.api('get', '/cluster/ha/resources'), 'HA')
    require(not conf.get('template') and int(conf.get('balloon', -1)) == 0, 'template or balloon')
    result = subprocess.run(['ping', '-c', '1', '-W', '2', data['ip']], capture_output=True, timeout=5)
    require(result.returncode == 1, 'address conflict')
    return conf


######################################################################################################################################################
# task 関数
# PVEの完了記録まで待ち、応答が不明なら再発行しない。
######################################################################################################################################################
def task(node, action, *args, isolation=None, journal=None):
    permitted(isolation)
    path = f'/nodes/{node}/qemu/101/'
    upid = incident.network_step('create', path + action, *args, held=isolation)
    require(isinstance(upid, str) and upid.startswith('UPID:' + node + ':'), 'task ID')
    if journal is not None:
        journal['upid'] = upid
        record(journal, 'starting')
    for _ in range(300):
        row = incident.api('get', f'/nodes/{node}/tasks/{upid}/status')
        if row['status'] == 'stopped':
            require(row['exitstatus'] == 'OK', 'PVE task')
            return
        time.sleep(1)
    raise ValueError('task timeout')


######################################################################################################################################################
# generation 関数
# 直近の起動成功と物理機の起動を停止世代に結び付ける。
######################################################################################################################################################
def generation(owner, tasks, boot):
    starts = [t['upid'] for t in tasks if t['type'] == 'qmstart' and t.get('status') == 'OK' and str(t['id']) == '101']
    return hashlib.sha256((owner + ':' + boot + ':' + next(iter(starts), 'onboot')).encode()).hexdigest()


######################################################################################################################################################
# history 関数
# 直近の起動要求と停止世代を同じ履歴から読む。
######################################################################################################################################################
def history(node):
    return incident.api('get', f'/nodes/{node}/tasks', '--source', 'archive', '--vmid', '101', '--limit', '500')


######################################################################################################################################################
# start 関数
# 起動済みならディスクの所有とゲストの応答だけを再確認する。
######################################################################################################################################################
def start(data):
    node = HOSTS[0]
    require(not MOVE.exists(), 'moving')
    if status(node) == 'stopped':
        once(data, stopped(data, node, None))
        return
    current = running(data, node, None)
    require(current['net0'] == data['vms']['101']['net0'], 'NIC')
    boot = BOOT_ID.read_text().strip()
    receipts = (json.loads(p.read_text()) for p in incident.STATE.glob('start-*'))
    state = max((r for r in receipts if r['boot'] == boot and r['owner'] == data['owner']), key=lambda r: r.get('time', 0), default=None)
    pending = state and state.get('stage') != 'started'
    if pending:
        start_result(state, node, 'running', last_start(node))
    verify_start(node)
    if pending:
        record(state, 'started')


######################################################################################################################################################
# once 関数
# 同じ停止世代の再送には失敗か応答不明の照合と新しい承認を求める。
######################################################################################################################################################
def once(data, conf):
    node = HOSTS[0]
    require(conf.get('onboot') == 1 and conf['net0'] == data['vms']['101']['net0'], 'onboot')
    identity(conf, data['vms']['101'], False)
    tasks = history(node)
    last = last_start(node, tasks)
    boot = BOOT_ID.read_text().strip()
    key = generation(data['owner'], tasks, boot)
    path = incident.STATE / ('start-' + key)
    previous = None
    if path.exists():
        previous = json.loads(path.read_text())
        require(isinstance(previous, dict), 'receipt')
    if key == generation(data['owner'], [], boot):
        for receipt in incident.STATE.glob('start-*'):
            if receipt != path:
                require(json.loads(receipt.read_text()).get('boot') != boot, 'start history missing')
    print('101 停止世代 ' + key[:12])
    for row in tasks[:5]:
        print('直近の操作', row.get('starttime'), row.get('type'), row.get('user'), row.get('status'))
    word = 'START'
    if previous is not None:
        require(previous['owner'] == data['owner'] and previous['boot'] == boot and previous['generation'] == key and previous['node'] == node, 'receipt')
        result = start_result(previous, node, 'stopped', last)
        require(previous.get('stage') != 'started' and result != 'OK', 'start history missing')
        word = 'RETRY'
    require(input('停止理由を確認し、意図した停止・隔離・保守・破損でない場合だけ ' + word + ': ') == word, 'approval')
    require(stopped(data, node, None)['digest'] == conf['digest'] and not MOVE.exists(), 'changed')
    latest = history(node)
    require(generation(data['owner'], latest, boot) == key and last_start(node, latest) == last, 'generation changed')
    if previous is not None:
        require(start_result(previous, node, 'stopped', last) == result, 'start result changed')
        require(status(node) == 'stopped', 'changed')
    state = dict(
        owner=data['owner'], action='start', boot=boot, generation=key, approved=word, node=node,
        digest=conf['digest'], requested=time.time_ns(), previous_start=last['upid'] if last else None, upid=None
    )
    approved_at = time.time()
    record(state, 'consumed')
    require(not MOVE.exists(), 'moving')
    task(node, 'status/start', journal=state)
    verify_start(node)
    record(state, 'started')
    incident.measured('H07-03', owner=node, approved_at=approved_at, task_id=state.get('upid'), recovered=time.time(), onboot=conf.get('onboot'), retries=int(previous is not None))


######################################################################################################################################################
# verify_start 関数
# 起動後は過半数に参加している機器の応答を確認する。
######################################################################################################################################################
def verify_start(node):
    missing = set(HOSTS) - members(None)
    if missing:
        print('停止中のため照合対象外 ' + next(iter(missing)))
    verify(node, missing=missing)


######################################################################################################################################################
# verify 関数
# ゲスト応答とAPIの復帰だけを待ち、起動そのものは繰り返さない。
######################################################################################################################################################
def verify(node, releasing=False, missing=()):
    for _ in range(90):
        if not releasing:
            permitted()
        try:
            incident.guest(node, 101, 'verify-' + next(iter(missing)) if missing else 'verify')
            return
        except (ValueError, subprocess.SubprocessError):
            time.sleep(5)
    raise ValueError('guest not ready')


######################################################################################################################################################
# workers 関数
# 稼働中の公開を閉じ、再起動後も両workerで閉鎖を維持する。
######################################################################################################################################################
def workers(data, action):
    failed = []
    for vm, node in incident.TARGETS[:2]:
        try:
            row = incident.inspect_one(data['owner'], vm)
            require(row['node'] == node and row['net0'] == data['vms'][str(vm)]['net0'], 'worker NIC')
            incident.guest(node, vm, action)
        except Exception:
            failed.append(vm)
    require(not failed, 'worker guard ' + str(failed))


######################################################################################################################################################
# change 関数
# 検査した設定と同じ世代だけを変更する。
######################################################################################################################################################
def change(node, conf, *args):
    permitted()
    incident.network_step('set', f'/nodes/{node}/qemu/101/config', '--digest', conf['digest'], *args)


######################################################################################################################################################
# destination 関数
# 実測できない候補を除いて同居先を比較する。
######################################################################################################################################################
def destination():
    samples = {}
    for node in HOSTS[1:]:
        try:
            samples[node] = peer(node, 'measure')
        except Exception:
            print(node + ' 容量・CPU・bridgeの測定不能のため除外')
    winner = choose(samples)
    swap = sum(row['swap'] for row in samples.values()) if all('swap' in row for row in samples.values()) else None
    incident.measured('H08-01', candidates=samples, selected=winner, swap=swap)
    return winner


######################################################################################################################################################
# away_stop 関数
# 移設先の予期しない停止だけを承認し、電源条件と所有を再確認する。
######################################################################################################################################################
def away_stop(data, state, reduced):
    node = state['node']
    vm = data['vms']['101']
    current = stopped(data, node, reduced)
    identity(current, vm, True)
    require(not current.get('onboot') and current['net0'] == vm['net0'], 'away guard')
    last = last_start(node)
    print('移設先', node, '101停止、pve-01 機器ID', data['machine'])
    if last:
        print('直近の起動', last['upid'], last.get('status'))
    word = 'FENCED' if reduced else 'RETURN'
    condition = '01の機器一致・実電源断・自動復電と遠隔再投入禁止' if reduced else '修理済み01への停止移行'
    require(input('停止理由と外部遮断、' + condition + 'を確認し、意図した停止・隔離・保守・破損でない場合だけ ' + word + ': ') == word, 'approval')
    require(stopped(data, node, reduced)['digest'] == current['digest'] and last_start(node) == last, 'away changed')
    if reduced:
        require(choose({node: peer(node, 'measure')}) == node, 'capacity')
    require(movement(data) == state and location() == node, 'move changed')
    permitted()
    state.update(boot_node=node if reduced else HOSTS[0], upid=None, stop_approval=word, stop_time=time.time_ns())
    record(state, 'moved' if reduced else 'returning')


######################################################################################################################################################
# relocate 関数
# 旧機の停止と再投入禁止を確認し、定義だけを一度移す。
######################################################################################################################################################
def relocate(data):
    permitted()
    members(True)
    if MOVE.exists():
        state = movement(data)
        dest = state['node']
        stage = state['stage']
        if stage == 'away':
            if status(dest) == 'running':
                running(data, dest, True)
                clear_blocks(HOSTS[1:])
                return
            away_stop(data, state, True)
        else:
            if stage != 'starting':
                approve_warnings()
            if stage == 'online':
                running(data, dest, True)
                finish(data, state)
                return
            if stage in ('starting', 'running'):
                if status(dest) == 'stopped':
                    require(choose({dest: peer(dest, 'measure')}) == dest, 'capacity')
                boot(data, state, dest, True)
                return
            require(stage in ('moving', 'moved'), 'return in progress')
            require(choose({dest: peer(dest, 'measure')}) == dest, 'capacity')
    else:
        print('対象 pve-01  機器ID ' + data['machine'])
        require(input('外部遮断、機器一致、実電源断、自動復電・遠隔再投入の禁止を確認した場合だけ FENCED: ') == 'FENCED', 'fence')
        dest = destination()
        state = dict(
            action='move', vmid=101, source=HOSTS[0], coordinator=HOSTS[1], owner=data['owner'], fsid=data['fsid'],
            generation=uuid.uuid4().hex, approved='FENCED', machine=data['machine'], node=dest
        )
        require(location() == HOSTS[0], 'source')
        source_config(data, False)
        require(choose({dest: peer(dest, 'measure')}) == dest, 'capacity')
        require(not MOVE.exists(), 'move in progress')
        record(state, 'moving')
    workers(data, 'hold')
    if state['stage'] == 'moving':
        if location() == HOSTS[0]:
            transfer(data, state)
        require(location() == dest, 'move target')
        record(state, 'moved')
    require(location() == dest, 'moved owner')
    current = stopped(data, dest, True)
    vm = data['vms']['101']
    require(not current.get('onboot') and re.fullmatch('uuid=[a-fA-F0-9-]{36}', vm['smbios1']), 'VM baseline')
    if current['net0'] == vm['net0']:
        identity(current, vm, state.get('stop_approval') == 'FENCED')
        change(dest, current, '--net0', vm['net0'] + ',link_down=1', '--onboot', '0', '--smbios1', vm['smbios1'] + ',product=LinuxRecovery')
    boot(data, state, dest, True)


######################################################################################################################################################
# movement 関数
# 世代と対象機器が一致した移設だけを引き継ぐ。
######################################################################################################################################################
def movement(data):
    state = json.loads(MOVE.read_text())
    require(state['owner'] == data['owner'] and state['fsid'] == data['fsid'] and state['machine'] == data['machine'], 'move identity')
    require(state['action'] == 'move' and state['approved'] == 'FENCED' and state['node'] in HOSTS[1:], 'move approval')
    require(re.fullmatch('[a-f0-9]{32}', state['generation']), 'generation')
    require(state.get('vmid', 101) == 101 and state.get('source', HOSTS[0]) == HOSTS[0] and state.get('coordinator', HOSTS[1]) == HOSTS[1], 'coordinator')
    print('記録', state['stage'], state['node'], state['generation'], file=sys.stderr)
    return state


######################################################################################################################################################
# location 関数
# 同期された設定の移動前後を区別し、二重定義を拒む。
######################################################################################################################################################
def location():
    if __package__:
        from security.controller_state import definition
    else:
        from controller_state import definition
    return definition(NODES)


######################################################################################################################################################
# source_config 関数
# 電源断中の機器に残った設定を台帳と照合する。
######################################################################################################################################################
def source_config(data, resume):
    conf = (NODES / 'pve-01/qemu-server/101.conf').read_bytes()
    source = conf.decode().splitlines()
    require('#linux-setup-' + data['owner'] in source and 'name: ubuntu-101' in source, 'source owner')
    require(not any(line.startswith(('[', 'lock:', 'args:', 'hookscript:', 'cicustom:', 'hostpci', 'usb', 'virtiofs')) for line in source), 'source lock')
    devices = [line.split(':')[0] for line in source if re.match(r'(net|scsi|virtio|sata|ide|efidisk|tpmstate)\d+:', line)]
    require(sorted(devices) == ['ide2', 'net0', 'scsi0'], 'source devices')
    for key, value in data['vms']['101'].items():
        require(f'{key}: {value}' in source, 'source ' + key)
    require(conf.count(b'onboot:') == 1 and ('onboot: 1' in source or resume and 'onboot: 0' in source), 'onboot source')
    return conf


######################################################################################################################################################
# transfer 関数
# 自動起動の無効化と設定移動の間で中断しても複写しない。
######################################################################################################################################################
def transfer(data, state):
    conf_path = NODES / 'pve-01/qemu-server/101.conf'
    target = NODES / state['node'] / 'qemu-server/101.conf'
    conf = source_config(data, True)
    for node in HOSTS[1:]:
        require(peer(node, 'reduced') == [HOSTS[0], data], 'peer')
    permitted()
    members(True)
    disabled = conf.replace(b'onboot: 1\n', b'onboot: 0\n')
    if disabled != conf:
        temp = conf_path.with_name('101.conf.tmp.' + state['generation'])
        temp.write_bytes(disabled)
        permitted()
        require(conf_path.read_bytes() == conf, 'changed')
        temp.replace(conf_path)
    require(conf_path.read_bytes() == disabled and b'onboot: 0\n' in disabled and not target.exists(), 'source changed')
    permitted()
    conf_path.rename(target)
    state['moved_at'] = time.time()
    incident.measured('H08-03', selected=state['node'], moved_at=state['moved_at'], generation_id=state.get('generation'))


######################################################################################################################################################
# running 関数
# 稼働中は定義と実行機、両ディスクの利用元、NICと機器識別を確認する。
######################################################################################################################################################
def running(data, node, reduced, repaired=False):
    permitted()
    storage(data, members(False if repaired else reduced))
    row = incident.inspect_one(data['owner'], 101)
    require(location() == node and row['node'] == node, 'running owner')
    current = config(node)
    require(current['digest'] == row['digest'], 'running digest')
    vm = data['vms']['101']
    require(not current.get('lock') and bool(current.get('onboot')) == (reduced is None), 'running guard')
    require(all(current[k] == v for k, v in vm.items() if k not in ('net0', 'smbios1')), 'running config')
    identity(current, vm, reduced)
    require(status(node) == 'running', 'not running')
    watchers(data, node)
    return current


######################################################################################################################################################
# status 関数
# APIと処理中の要求を照合して停止と稼働を区別する。
######################################################################################################################################################
def status(node):
    path = f'/nodes/{node}'
    require(not incident.api('get', path + '/tasks', '--source', 'active', '--vmid', '101'), 'active tasks')
    result = incident.api('get', path + '/qemu/101/status/current')['status']
    require(result in ('running', 'stopped'), 'unknown status')
    return result


######################################################################################################################################################
# identity 関数
# 移設先だけに設定した識別子と元の機器IDを照合する。
######################################################################################################################################################
def identity(conf, vm, reduced):
    expected = vm['smbios1'] + (',product=LinuxRecovery' if reduced else '')
    require(sorted(conf['smbios1'].split(',')) == sorted(expected.split(',')), 'DMI')
    require(incident.normal(conf['net0']) == vm['net0'], 'NIC')


######################################################################################################################################################
# last_start 関数
# 起動要求の受領前に応答が途切れた場合に備えて直前の履歴を控える。
######################################################################################################################################################
def last_start(node, rows=None):
    if rows is None:
        rows = history(node)
    return next((r for r in rows if r['type'] == 'qmstart' and str(r['id']) == '101'), None)


######################################################################################################################################################
# start_result 関数
# 記録した要求と完了履歴を照合し、処理中の要求を拒否する。
######################################################################################################################################################
def start_result(state, node, actual, last):
    upid = state.get('upid')
    result = None
    if upid:
        require(upid.startswith('UPID:' + node + ':') and ':qmstart:101:' in upid, 'start task')
        try:
            row = incident.api('get', f'/nodes/{node}/tasks/{upid}/status')
        except (ValueError, subprocess.SubprocessError):
            row = None
        if row:
            require(row['status'] == 'stopped', 'start in progress')
            result = row.get('exitstatus')
    if last and 'previous_start' in state and last['upid'] != state['previous_start']:
        require(not upid or upid == last['upid'], 'different start task')
        require(int(last['starttime']) >= state.get('requested', state['time']) // 1000000000 - 2, 'old start')
        upid = last['upid']
        archived = last.get('status')
        if result and archived:
            require(result == archived, 'start history conflict')
        result = result or archived
    print('101', node, actual, '最後の起動要求', upid or '応答なし', result or '結果不明')
    return result


######################################################################################################################################################
# reconcile_start 関数
# 移設時は起動結果が不明な場合と失敗後の再送で承認を取る。
######################################################################################################################################################
def reconcile_start(state, node, actual):
    last = last_start(node) if 'previous_start' in state else None
    result = start_result(state, node, actual, last)
    if result in (None, '', 'unknown', 'UNKNOWN') or actual == 'stopped' and result != 'OK':
        require(input('所有・NIC・RBDを照合済み。表示した状態から続ける場合だけ RESUME: ') == 'RESUME', 'resume approval')
        state['resume'] = time.time_ns()
    else:
        require((result == 'OK') == (actual == 'running'), 'start result conflicts with VM')
        approve_warnings()
    if actual == 'running':
        record(state, 'running')


######################################################################################################################################################
# boot 関数
# 起動要求の直前と応答受領時に段階を残し、稼働中なら再送しない。
######################################################################################################################################################
def boot(data, state, node, reduced):
    require(location() == node and state.get('boot_node', node) == node, 'boot location')
    vm = data['vms']['101']
    resume = state['stage'] in ('starting', 'running')
    actual = status(node) if resume else 'stopped'
    if actual == 'running':
        current = running(data, node, reduced)
    else:
        require(state['stage'] != 'running', 'unexpected shutdown')
        current = stopped(data, node, reduced)
        require('link_down=1' in current['net0'].split(',') and not current.get('onboot'), 'isolated')
        identity(current, vm, reduced)
    if state['stage'] == 'starting':
        reconcile_start(state, node, actual)
    if actual == 'stopped':
        if resume:
            require(stopped(data, node, reduced)['digest'] == current['digest'], 'changed')
        members(reduced)
        last = last_start(node)
        state.update(boot_node=node, upid=None, requested=time.time_ns(), previous_start=last['upid'] if last else None)
        record(state, 'starting')
        task(node, 'status/start', journal=state)
        record(state, 'running')
    permitted()
    incident.guest(node, 101, 'hold', wait=True)
    locked = config(node)
    identity(locked, vm, reduced)
    require(not locked.get('onboot'), 'guest guard')
    if 'link_down=1' in locked['net0'].split(','):
        change(node, locked, '--net0', vm['net0'])
    verify(node)
    record(state, 'online' if reduced else 'home')
    finish(data, state)


######################################################################################################################################################
# move_sample 関数
# 移設後に同じ101の定義と利用者だけを再読する。
######################################################################################################################################################
def move_sample(data, state):
    try:
        node = state['node']
        rows = incident.api('get', '/cluster/resources', '--type', 'vm')
        owners = [row for row in rows if row['vmid'] == 101]
        try:
            writers = watchers(data, node)
        except ValueError as error:
            if str(error) != 'RBD owner':
                raise
            writers = 0
        tasks = history(node)
        starts = [row for row in tasks if row['type'] == 'qmstart' and str(row['id']) == '101' and row['starttime'] >= int(state['moved_at'])]
        incident.measured(
            'H08-03', moved_at=state.get('moved_at'), owners=[row['node'] for row in owners], selected=node, task_id=state.get('upid'),
            ha=bool(incident.api('get', '/cluster/ha/resources')), definitions=len(list(NODES.glob('*/qemu-server/101.conf'))),
            moves=len(starts) if any(row['upid'] == state.get('upid') for row in starts) else None,
            mismatches=[row['upid'] for row in starts if row['upid'] != state.get('upid') or row['status'] != 'OK'],
            old_writers=sum(row['node'] == HOSTS[0] and row['status'] == 'running' for row in owners),
            qemu=sum(row['status'] == 'running' for row in owners), writers=writers, generation_id=state.get('generation')
        )
    except Exception:
        return


######################################################################################################################################################
# finish 関数
# 全台正常時だけ定期運用を戻し、外部公開は閉じたままにする。
######################################################################################################################################################
def finish(data, state):
    permitted()
    if state['stage'] == 'online':
        require(incident.inspect_one(data['owner'], 101)['node'] == state['node'], 'moved owner')
        workers(data, 'hold')
        incident.guest(state['node'], 101, 'activate')
        record(state, 'away')
        move_sample(data, state)
        clear_blocks(HOSTS[1:])
        return
    require(state['stage'] in ('home', 'restored'), 'interrupted')
    node = HOSTS[0]
    members(False)
    storage(data, set(HOSTS))
    require(incident.inspect_one(data['owner'], 101)['node'] == node, 'home owner')
    verify(node)
    if state['stage'] == 'home':
        incident.guest(node, 101, 'finish')
        workers(data, 'release')
        change(node, config(node), '--onboot', '1')
        record(state, 'restored')
    incident.guest(node, 101, 'release')
    permitted()
    MOVE.unlink()
    clear_blocks()
    incident.guest(node, 101, 'backup')
    record(dict(state, action='return'), 'checked')
    incident.measured('H08-05', owners=[node], restored=state['stage'], completed_at=time.time())


######################################################################################################################################################
# return_home 関数
# 修理後の同期と単独所有を確かめ、停止したまま通常移行する。
######################################################################################################################################################
def return_home(data):
    permitted()
    state = movement(data)
    node = state['node']
    stage = state['stage']
    require(stage in ('away', 'returning', 'starting', 'running', 'home', 'restored'), 'move incomplete')
    members(False)
    storage(data, set(HOSTS))
    if stage == 'away' and status(node) == 'stopped':
        require(peer(HOSTS[0], 'home-check') == [node, data], '01 sync')
        away_stop(data, state, False)
    elif stage != 'starting':
        approve_warnings()
    if stage in ('starting', 'running'):
        boot(data, state, HOSTS[0], False)
        return
    if stage in ('home', 'restored'):
        require(location() == HOSTS[0], 'home location')
        finish(data, state)
        return
    require(peer(HOSTS[0], 'revoke'), 'authority')
    workers(data, 'hold')
    if location() == node:
        require(peer(HOSTS[0], 'home-check') == [node, data], '01 sync')
        if status(node) == 'running':
            require(state.get('stop_approval') != 'RETURN', 'unexpected start')
            running(data, node, True, repaired=True)
            incident.guest(node, 101, 'finish')
            incident.guest(node, 101, 'hold')
            state.update(boot_node=HOSTS[0], upid=None)
            record(state, 'returning')
            task(node, 'status/shutdown', '--timeout', '180')
        require(state['stage'] == 'returning', 'unexpected stop')
        conf = stopped(data, node, False)
        vm = data['vms']['101']
        require(not conf.get('onboot'), 'onboot')
        if conf['net0'] == vm['net0']:
            identity(conf, vm, True)
            change(node, conf, '--net0', vm['net0'] + ',link_down=1', '--smbios1', vm['smbios1'])
        closed = stopped(data, node, False)
        identity(closed, vm, False)
        require(not closed.get('onboot') and 'link_down=1' in closed['net0'].split(','), 'migration guard')
        task(node, 'migrate', '--target', HOSTS[0], '--online', '0')
    require(state['stage'] == 'returning' and location() == HOSTS[0], 'migration incomplete')
    boot(data, state, HOSTS[0], False)


######################################################################################################################################################
# reconnect_start 関数
# 旧機が不在だった誤遮断は承認後もNICを切ったまま一度だけ起動する。
######################################################################################################################################################
def reconnect_start(data, node, held):
    status = incident.api('get', f'/nodes/{node}/qemu/101/status/current')['status']
    if status == 'running':
        return False
    require(status == 'stopped', 'unknown state')
    conf = stopped(data, node, False, isolation=held)
    require(not conf.get('onboot') and 'link_down=1' in conf['net0'].split(','), 'not isolated')
    key = hashlib.sha256(' '.join(sorted(p.name for p in held)).encode()).hexdigest()
    state = dict(action='reconnect', owner=data['owner'], node=node, generation=key, approved='RECONNECT')
    incident.save(incident.STATE / ('reconnect-' + key), json.dumps(state).encode())
    record(state, 'consumed')
    require(config(node)['digest'] == conf['digest'], 'changed')
    task(node, 'status/start', isolation=held)
    return True


######################################################################################################################################################
# announce 関数
# 同じ期限を3台へ送り、途中で失敗した場合は残りの機器にも解除を試みる。
######################################################################################################################################################
def announce(data, plan, begin):
    target = 'maintain-' + plan['generation'] + '-' + str(plan['start']) if begin else 'maintenance-end'
    errors = []
    for vm, node in incident.TARGETS:
        try:
            row = incident.inspect_one(data['owner'], vm)
            require(row['node'] == node and row['net0'] == data['vms'][str(vm)]['net0'], 'maintenance guest')
            incident.guest(node, vm, target)
        except Exception:
            errors.append(str(vm))
    require(not errors, '保守の印を照合できません: ' + ','.join(errors))


######################################################################################################################################################
# maintenance 関数
# 計画停止の禁止印を保つ間だけ自動起動を止める。
######################################################################################################################################################
def maintenance(data, begin):
    require(not MOVE.exists() and not incident.blocked(), 'recovery')
    node = HOSTS[0]
    members(False)
    row = incident.inspect_one(data['owner'], 101)
    require(row['node'] == node and row['net0'] == data['vms']['101']['net0'], 'owner')
    if begin:
        require(not MAINT.exists(), 'held')
        plan = dict(owner=data['owner'], generation=uuid.uuid4().hex, start=int(time.time()))
        MAINT.write_text(json.dumps(plan))
        try:
            announce(data, plan, True)
        except Exception:
            announce(data, plan, False)
            raise
    else:
        require(json.loads(MAINT.read_text())['owner'] == data['owner'], 'maintenance owner')
        verify(node, releasing=True)
    require(not incident.blocked(), 'incident')
    incident.network_step('set', '/nodes/pve-01/qemu/101/config', '--onboot', '0' if begin else '1', '--digest', row['digest'], maintenance=True)
    require(bool(config(node).get('onboot')) != begin, 'onboot')
    if not begin:
        announce(data, {}, False)
        MAINT.unlink()
        clear_blocks()


######################################################################################################################################################
# before_guests 関数
# 未達だった機器でも同期前の情報でゲストを起動しない。
######################################################################################################################################################
def before_guests(data):
    while True:
        try:
            rows = incident.api('get', '/cluster/status')
        except (ValueError, subprocess.TimeoutExpired):
            time.sleep(2)
            continue
        if any(r.get('type') == 'cluster' and r.get('quorate') == 1 for r in rows):
            break
        time.sleep(2)
    folder = NODES / LOCAL / 'qemu-server'
    if MOVE.exists():
        state = json.loads(MOVE.read_text())
        require(state['owner'] == data['owner'] and state['fsid'] == data['fsid'], 'move identity')
        if LOCAL == HOSTS[0] and state['stage'] == 'away':
            require(not (folder / '101.conf').exists(), 'old definition')
            helper(data, 'revoke')
            sample = dict(selected=state['node'], old_definitions=int((folder / '101.conf').exists()), stage=state['stage'])
            try:
                lines = run('journalctl', '--list-boots', '--no-pager', '-o', 'json')
                boots = json.loads(lines)
                current = BOOT_ID.read_text().strip().replace('-', '')
                if len(boots) >= 2 and state.get('moved_at'):
                    boot_time = next(int(line.split()[1]) for line in Path('/proc/stat').read_text().splitlines() if line.startswith('btime '))
                    sample['boot_changed'] = boots[-1]['boot_id'].replace('-', '') == current != boots[-2]['boot_id'].replace('-', '') and boot_time > state['moved_at']
                sample['old_permits'] = int((BASE / 'game-production').exists())
            except Exception:
                pass
            try:
                rows = incident.api('get', '/cluster/resources', '--type', 'vm')
                owners = [row for row in rows if row['vmid'] == 101]
                sample.update(owners=[row['node'] for row in owners], qemu=sum(row['status'] == 'running' for row in owners))
                starts = [
                    row['upid'] for node in HOSTS for row in history(node)
                    if row['type'] == 'qmstart' and str(row['id']) == '101' and row['starttime'] >= int(state['moved_at'])
                ]
                if state.get('upid') in starts:
                    sample['duplicate_tasks'] = len(starts) - 1
                sample['writers'] = watchers(data, state['node'])
            except ValueError as error:
                if str(error) == 'RBD owner':
                    sample['writers'] = 0
            except Exception:
                pass
            incident.measured('H08-04', **sample)
    for vm, _ in incident.TARGETS:
        if not (folder / f'{vm}.conf').exists():
            continue
        if incident.blocked():
            row = incident.inspect_one(data['owner'], vm)
            require(row['node'] == LOCAL, 'guest host')
            print('隔離記録により自動起動を禁止', vm, file=sys.stderr)
            BLOCKED.touch()
            incident.disconnect(row)
            row = incident.inspect_one(data['owner'], vm)
            require(not row['onboot'] and 'link_down=1' in row['net0'].split(','), 'isolation')
        elif vm == 101 and (MAINT.exists() or MOVE.exists()):
            print('保守または移設により101の自動起動を禁止', file=sys.stderr)
            BLOCKED.touch()
            require(not config(LOCAL).get('onboot'), 'onboot prohibited')


######################################################################################################################################################
# execute 関数
# 受付機を限定し、移設は02だけで直列化する。
######################################################################################################################################################
def execute(owner, action):
    global REVIEWED
    import fcntl
    if action == 'before-guests':
        if MOVE.exists() or MAINT.exists() or incident.blocked():
            before_guests(plan(owner))
        return
    data = plan(owner)
    if action in ('measure', 'sample', 'probe', 'start-probe', 'reduced', 'isolated-probe', 'home-check', 'revoke', 'clear-block', 'placement', 'backup-location'):
        print(json.dumps(helper(data, action)))
        return
    require(sys.stdin.isatty(), 'console')
    release = action == 'incident-release'
    move = action in ('controller-move', 'controller-return') or release
    if move and LOCAL != HOSTS[1]:
        require(release or LOCAL == HOSTS[2], 'coordinator')
        argv = ['incident-isolate', '--release'] if release else [action]
        subprocess.run(['ssh', '-t', *ssh(HOSTS[1])[1:], 'python3', '-B', SCRIPT, *argv], check=True)
        return
    require(LOCAL == HOSTS[1 if move else 0], 'coordinator')
    lock = incident.STATE / ('move.lock' if move else 'controller.lock')
    with lock.open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if release or action in ('controller-start', 'controller-move', 'controller-return'):
            REVIEWED = ceph_warnings(ceph_json('health', 'detail'), ceph_json('osd', 'dump'))
        if release:
            incident.reconnect(owner, sys.modules[__name__])
            return
        if action in ('controller-hold', 'controller-release'):
            maintenance(data, action == 'controller-hold')
            return
        permitted()
        incident.measured('R07-01', action=action, lock=lock.name, entered=time.time(), move_pending=MOVE.exists())
        if action == 'controller-start':
            start(data)
        elif action == 'controller-move':
            relocate(data)
        elif action == 'controller-return':
            return_home(data)
        else:
            raise ValueError('action')
