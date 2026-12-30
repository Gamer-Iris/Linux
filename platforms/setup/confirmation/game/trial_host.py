######################################################################################################################################################
# ファイル   : trial_host.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""pve-01上で試験機と専用媒体だけを扱う。"""
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys

GIB = 1024 ** 3
BASE = Path('/var/lib/linux-setup/game-trial')
ISO = Path('/var/lib/vz/template/iso')
VM = '904'


######################################################################################################################################################
# command 関数
# 成否を必ず確認し出力を呼出元だけに返す。
######################################################################################################################################################
def command(*args, timeout=90):
    return subprocess.check_output(args, timeout=timeout, stdin=subprocess.DEVNULL)


######################################################################################################################################################
# inventory 関数
# クラスタ全体の配置を読み直す。
######################################################################################################################################################
def inventory():
    return json.loads(command('pvesh', 'get', '/cluster/resources', '--type', 'vm', '--output-format', 'json'))


######################################################################################################################################################
# volumes 関数
# ゲストと残存ディスクを別に調べる。
######################################################################################################################################################
def volumes(pool):
    return json.loads(command('pvesm', 'list', pool, '--vmid', VM, '--output-format', 'json'))


######################################################################################################################################################
# shortage 関数
# 予約量または実際の空きの厳しい側で不足量を返す。
######################################################################################################################################################
def shortage(total, available, cpus, ceph, local):
    deficits = {
        'CPU数': 8 - cpus,
        '物理MiB': max(48 * GIB - total * 9 // 10, 27 * GIB + (total + 9) // 10 - available),
        'RBD MiB': 120 * GIB - ceph,
        '媒体MiB': 24 * GIB - local
    }
    return {key: value if key == 'CPU数' else (value + 1048575) // 1048576 for key, value in deficits.items() if value > 0}


######################################################################################################################################################
# controller_at_home 関数
# 101が本来の物理機で稼働中かを判定する。
######################################################################################################################################################
def controller_at_home(rows):
    if __package__:
        from security.controller_state import physical
    else:
        sys.path.insert(0, '/var/lib/linux-setup')
        from controller_state import physical
    return physical(rows) == 'running'


######################################################################################################################################################
# preflight 関数
# 101の現在地と物理機の余裕をVM作成前に検査する。
######################################################################################################################################################
def preflight(pool):
    rows = inventory()
    if not controller_at_home(rows):
        return {'error': '101がpve-01で稼働していません'}
    if any(BASE.parent.glob('game-trial-*')) or BASE.exists() or BASE.is_symlink() or any(row['vmid'] == int(VM) for row in rows) or volumes(pool):
        return {'error': '試験機または所有記録が残っています'}
    if json.loads(command('ceph', 'health', '-f', 'json'))['status'] != 'HEALTH_OK':
        return {'error': 'Cephが正常ではありません'}
    pools = json.loads(command('ceph', 'df', '-f', 'json'))['pools']
    free = next(item['stats']['max_avail'] for item in pools if item['name'] == pool)
    mem = {line.split(':')[0]: int(line.split()[1]) * 1024 for line in Path('/proc/meminfo').read_text().splitlines()}
    lack = shortage(mem['MemTotal'], mem['MemAvailable'], len(os.sched_getaffinity(0)), free, min(shutil.disk_usage(folder).free for folder in (ISO, BASE.parent)))
    return {'rows': rows, 'lack': lack}


######################################################################################################################################################
# ownership 関数
# 他の機器や取り替えたディスクを削除対象にしない。
######################################################################################################################################################
def ownership(config, run, pool):
    if config.get('description', '').strip() != 'game-trial-' + run or config.get('name') != 'game-trial-' + run:
        raise ValueError('owner')
    for key, value in config.items():
        if re.match(r'^(?:net|hostpci|usb|args|hookscript|unused|efidisk|tpmstate|virtiofs)', key):
            raise ValueError('device')
        if re.fullmatch(r'(?:ide|sata|scsi|virtio)\d+', key):
            expected = {'scsi0': pool + ':vm-904-disk-0', 'ide2': 'local:iso/game-' + run + '.iso'}
            if value.split(',')[0] != expected.get(key):
                raise ValueError('disk')
    if int(config.get('onboot', 0)) or config.get('lock'):
        raise ValueError('boot')


######################################################################################################################################################
# inspect_vm 関数
# 作成直後と削除直前に同じ所有条件を確認する。
######################################################################################################################################################
def inspect_vm(run, pool):
    if BASE.is_symlink() or (BASE / 'owner').is_symlink() or (BASE / 'owner').read_text() != run + ':' + pool:
        raise ValueError('journal')
    rows = [row for row in inventory() if row['vmid'] == int(VM)]
    if not rows:
        return None
    row, = rows
    if row['type'] != 'qemu' or row['node'] != 'pve-01':
        raise ValueError('target')
    config = json.loads(command('pvesh', 'get', '/nodes/pve-01/qemu/904/config', '--output-format', 'json'))
    ownership(config, run, pool)
    return config


######################################################################################################################################################
# reserve 関数
# 一時入力は所有記録を確定してから受け取る。
######################################################################################################################################################
def reserve(run, pool):
    result = preflight(pool)
    if result.get('error') or result.get('lack'):
        return result
    staging = BASE.with_name('game-trial-' + run)
    staging.mkdir(mode=0o700)
    (staging / 'owner').write_text(run + ':' + pool)
    (staging / 'input').mkdir()
    staging.rename(BASE)
    os.sync()
    return result


######################################################################################################################################################
# arm 関数
# 101と独立した一回限りの停止処理を起動前に登録する。
######################################################################################################################################################
def arm(run, pool, source, seconds):
    unit = 'game-trial-stop-' + run
    path = BASE / (unit + '.py')
    with path.open('x') as stream:
        stream.write(source + f"\nmain('expire', {run!r}, {pool!r})\n")
    command('systemd-run', '--quiet', '--collect', '--unit=' + unit, '--on-active=' + str(seconds) + 's', '--timer-property=AccuracySec=1s', '/usr/bin/python3', '-I', path)
    command('systemctl', 'is-active', '--quiet', unit + '.timer')


######################################################################################################################################################
# disarm 関数
# 再起動済みや発火済みなら消えた一時ユニットは操作しない。
######################################################################################################################################################
def disarm(run):
    for suffix in ('.timer', '.service'):
        name = 'game-trial-stop-' + run + suffix
        if command('systemctl', 'list-units', '--all', '--no-legend', '--plain', name).strip():
            command('systemctl', 'stop', name)


######################################################################################################################################################
# expire 関数
# 発火時の実行印と機器を照合し、一致する試験機だけを停止する。
######################################################################################################################################################
def expire(run, pool):
    try:
        if inspect_vm(run, pool) is None:
            return
    except (FileNotFoundError, ValueError):
        return
    if command('qm', 'status', VM).strip() != b'status: stopped':
        command('qm', 'stop', VM)


######################################################################################################################################################
# boot 関数
# 固定したOSと読取り専用の入力媒体だけから起動する。
######################################################################################################################################################
def boot(run, pool, cloud, source, seconds):
    if inspect_vm(run, pool) is not None or volumes(pool):
        raise ValueError('in use')
    image = ISO / cloud['file']
    if not image.is_file() or command('sha256sum', image).split()[0].decode() != cloud['sha256']:
        image = BASE / 'ubuntu.img'
        command('wget', '-q', '-O', image, cloud['url'] + '/' + cloud['file'], timeout=240)
        if command('sha256sum', image).split()[0].decode() != cloud['sha256']:
            raise ValueError('ubuntu digest')
    iso = ISO / ('game-' + run + '.iso')
    if iso.exists() or iso.is_symlink():
        raise ValueError('iso')
    command('genisoimage', '-quiet', '-V', 'cidata', '-J', '-R', '-iso-level', '3', '-o', iso, BASE / 'input', timeout=180)
    if not controller_at_home(inventory()):
        raise ValueError('101')
    tag = 'game-trial-' + run
    command('qm', 'create', VM, '--name', tag, '--description', tag, '--onboot', '0', '--cores', '8', '--memory', '26624', '--balloon', '0', '--cpu', 'host', '--cpuunits', '25', '--boot', 'order=scsi0', '--serial0', 'socket', '--serial1', 'socket', '--scsihw', 'virtio-scsi-pci', '--ide2', 'local:iso/' + iso.name + ',media=cdrom', '--scsi0', pool + ':0,import-from=' + str(image) + ',backup=0', timeout=240)
    config = inspect_vm(run, pool)
    if not all(key in config for key in ('scsi0', 'ide2')) or (config['cores'], int(config['memory'])) != (8, 26624):
        raise ValueError('hardware')
    command('qm', 'resize', VM, 'scsi0', '96G')
    config = inspect_vm(run, pool)
    if str(config.get('onboot')) != '0':
        raise ValueError('onboot')
    arm(run, pool, source, seconds)
    command('qm', 'start', VM)
    return {'started': run}


######################################################################################################################################################
# cleanup 関数
# 所有一致時だけ停止しクラスタと記憶域の両方から消えたことを確認する。
######################################################################################################################################################
def cleanup(run, pool):
    if not controller_at_home(inventory()):
        return {'deferred': True}
    staging = BASE.with_name('game-trial-' + run)
    if staging.exists():
        if staging.is_symlink() or (staging / 'owner').read_text() != run + ':' + pool:
            raise ValueError('owner')
        shutil.rmtree(staging)
    if BASE.exists():
        if inspect_vm(run, pool) is not None:
            if command('qm', 'status', VM).strip() != b'status: stopped':
                command('qm', 'stop', VM)
            if inspect_vm(run, pool) is None or command('qm', 'status', VM).strip() != b'status: stopped':
                raise ValueError('stop')
            command('qm', 'destroy', VM, timeout=180)
        if inspect_vm(run, pool) is not None or volumes(pool):
            raise ValueError('residue')
        disarm(run)
        (ISO / ('game-' + run + '.iso')).unlink(missing_ok=True)
        shutil.rmtree(BASE)
    if BASE.is_symlink() or volumes(pool) or (ISO / ('game-' + run + '.iso')).exists():
        raise ValueError('storage')
    rows = inventory()
    if any(row['vmid'] == int(VM) for row in rows):
        raise ValueError('guest')
    return {'rows': rows, 'removed': run}


######################################################################################################################################################
# relay 関数
# シリアルポートから一要求に一応答だけを中継する。
######################################################################################################################################################
def relay(run, pool):
    if not inspect_vm(run, pool):
        raise ValueError('absent')
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(900)
        channel.connect('/run/qemu-server/904.serial1')
        reader = channel.makefile('rb')
        while True:
            line = reader.readline(32769)
            if not line or len(line) > 32768 or not line.endswith(b'\n'):
                raise ValueError('response')
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
            request = sys.stdin.buffer.readline(32769)
            if not request:
                break
            channel.sendall(request)


######################################################################################################################################################
# main 関数
# 固定機の操作を直列化して結果だけを返す。
######################################################################################################################################################
def main(action, run, pool, cloud=None, source=None, seconds=None):
    import fcntl
    if socket.gethostname().split('.')[0] != 'pve-01' or not re.fullmatch('[a-f0-9]{32}', run) or not re.fullmatch('[A-Za-z0-9_-]+', pool):
        raise ValueError('identity')
    os.umask(0o077)
    if action == 'relay':
        return relay(run, pool)
    if action == 'check':
        print(json.dumps(preflight(pool)))
        return
    with Path('/run/game-trial.lock').open('a') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        if action == 'expire':
            return expire(run, pool)
        if action == 'reserve':
            response = reserve(run, pool)
        elif action == 'boot':
            response = boot(run, pool, cloud, source, seconds)
        elif action == 'cleanup':
            response = cleanup(run, pool)
        else:
            raise ValueError('operation')
        print(json.dumps(response))
