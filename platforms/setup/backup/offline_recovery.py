######################################################################################################################################################
# ファイル   : offline_recovery.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""101を使わずに全退避を照合し、隔離検査後に101を復旧する。"""
from contextlib import contextmanager, ExitStack
import io
import tarfile
import time
import ctypes
import getpass
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import uuid
import warnings as runtime_warnings
from security.ceph_safety import pool_check, warnings
from security.controller_state import pinned_ssh, observation

LOGS = Path('/var/log')
GUEST = b''
BASE = Path('/var/lib/linux-setup/recovery')
MEDIA = Path('/mnt/linux-recovery')
FLAGS = {'ro', 'nodev', 'nosuid', 'noexec'}


######################################################################################################################################################
# call 関数
# 子プロセスの出力を画面やログに残さず終了値を確かめる。
######################################################################################################################################################
def call(*args, data=b''):
    return subprocess.run(args, input=data, capture_output=True, check=True, timeout=600).stdout


######################################################################################################################################################
# check 関数
# 不一致のときは詳細を表示せず中止する。
######################################################################################################################################################
def check(condition):
    if not condition:
        raise ValueError('復旧条件が一致しません')


######################################################################################################################################################
# manifest_tag 関数
# 認証欄以外の全項目を復旧用の合言葉で認証する。
######################################################################################################################################################
def manifest_tag(password, plan):
    key = hashlib.pbkdf2_hmac('sha256', password, ('linux-degraded-' + plan['run']).encode(), 600000)
    body = {k: v for k, v in plan.items() if k != 'authentication'}
    return hmac.digest(key, json.dumps(body, sort_keys=True).encode(), 'sha256').hex()


######################################################################################################################################################
# components 関数
# 退避種別ごとの構成物を過不足なく列挙する。
######################################################################################################################################################
def components(plan):
    names = {'database', 'database-users', 'etcd', 'encryption-config', 'settings', 'controller-state', 'sealed-keys'}
    hosts = ['ubuntu-101']
    check(type(plan['full']) is bool)
    if 'host' in plan:
        check(not plan['full'] and plan['host'] in ('pve-02', 'pve-03') and (plan.get('completed_at') or plan.get('verified_at')))
    else:
        hosts += ['ubuntu-201', 'ubuntu-301'] + ['pve-0' + str(i) for i in range(1, 7)]
    names.update('config-' + host for host in hosts)
    if plan['full']:
        check(sorted(item['vmid'] for item in plan['vms']) == [101, 201, 301])
        names.update(('vm-101', 'vm-201', 'vm-301'))
    else:
        check('vms' not in plan)
    keys = [item['key'] for item in plan['volumes']]
    check(keys and len(keys) == len(set(keys)) and sorted(keys) == sorted(plan['complete_volumes']))
    check(all(re.fullmatch(r'pvc-[a-z0-9_-]+', key) for key in keys))
    return names.union(keys)


######################################################################################################################################################
# authenticate 関数
# 入力で指定された所有・世代と鍵付き目録を結び付ける。
######################################################################################################################################################
def authenticate(password, plan, uid, run, degraded):
    check(plan['cluster_uid'] == uid and plan['run'] == run and plan['backup_complete'] is True)
    check(('host' in plan) == degraded and hmac.compare_digest(plan['authentication'], manifest_tag(password, plan)))
    check(set(plan['records']) == components(plan))
    check(plan['records']['settings']['plaintext_sha256'] == plan['settings_sha256'])


######################################################################################################################################################
# digest 関数
# 通常ファイルだけを対象に保存した照合値を再計算する。
######################################################################################################################################################
def digest(path):
    check(path.is_file() and not path.is_symlink() and path.resolve() == path)
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


######################################################################################################################################################
# mount_info 関数
# 実際に取り付けた対象と必要な制限を照合する。
######################################################################################################################################################
def mount_info(path, required):
    rows = json.loads(call('findmnt', '-J', '-M', path, '-o', 'TARGET,SOURCE,FSTYPE,OPTIONS'))['filesystems']
    check(len(rows) == 1 and rows[0]['target'] == str(path) and required <= set(rows[0]['options'].split(',')))
    return rows[0]


######################################################################################################################################################
# mounted 関数
# 私有空間に一時的に取り付け、終了時は解除まで確認する。
######################################################################################################################################################
@contextmanager
def mounted(path, kind, source, options):
    call('mount', '-t', kind, '-o', options, source, path)
    try:
        yield path
    finally:
        call('umount', path)
        check(not os.path.ismount(path))


######################################################################################################################################################
# media_folder 関数
# 別媒体は私有空間で読取専用にし、同名が複数なら止める。
######################################################################################################################################################
@contextmanager
def media_folder(ram):
    if MEDIA.is_mount():
        yield MEDIA
        return
    devices = call('blkid', '-c', '/dev/null', '-t', 'LABEL=LINUX-RECOVERY', '-o', 'device').decode().splitlines()
    check(len(devices) == 1 and devices[0].startswith('/dev/'))
    path = ram / 'media'
    path.mkdir(mode=0o700)
    with mounted(path, 'ext4', devices[0], 'ro,noload,nodev,nosuid,noexec'):
        yield path


######################################################################################################################################################
# source_folder 関数
# 読取専用媒体か暗号化した読取専用共有だけを使用する。
######################################################################################################################################################
@contextmanager
def source_folder(info, ram, media):
    if media is not None:
        row = mount_info(media, FLAGS)
        check(row['source'].startswith('/dev/') and media.resolve() == media)
    uid = info['uid']
    share = info['share']
    check(str(uuid.UUID(uid)) == uid and re.fullmatch(r'[a-zA-Z0-9_$ .-]+', share) and share not in ('.', '..'))
    source = '//' + str(ipaddress.IPv4Address(info['server'])) + '/' + share
    if media is None:
        username = getpass.getpass('SMB利用者名（別媒体は空欄）: ')
        if not username:
            with media_folder(ram) as device, source_folder(info, ram, device) as folder:
                yield folder
            return
        password = getpass.getpass('SMBパスワード: ')
        check(password and not any(c in username + password for c in '\n\r\0'))
        lines = [b'username=' + username.encode(), b'password=' + password.encode()]
    else:
        auth = media / 'credentials'
        if not auth.exists():
            yield media / 'linux-production' / uid
            return
        check(auth.resolve() == auth and auth.is_file() and auth.stat().st_size <= 4096)
        lines = auth.read_bytes().splitlines()
        check(len(lines) == 2 and lines[0].startswith(b'username=') and lines[1].startswith(b'password='))
    target = ram / 'credentials'
    target.write_bytes(b'\n'.join(lines) + b'\n')
    target.chmod(0o600)
    point = ram / 'source'
    point.mkdir(mode=0o700)
    options = 'ro,nosuid,nodev,noexec,nodfs,seal,vers=3.1.1,nounix,cache=none,credentials=' + str(target)
    with mounted(point, 'cifs', source, options):
        row = mount_info(point, FLAGS | {'nodfs', 'seal', 'vers=3.1.1'})
        check(row['source'] == source and row['fstype'] == 'cifs')
        target.unlink()
        yield point / 'linux-production' / uid


######################################################################################################################################################
# stream 関数
# 復号した量と内容を毎回照合し、出力は指定した処理だけに渡す。
######################################################################################################################################################
def stream(gpg, password, path, record, destination=None):
    check(digest(path) == record['ciphertext_sha256'] and path.stat().st_size == record['ciphertext_bytes'])
    args = gpg + ['--pinentry-mode', 'loopback', '--passphrase-fd', '0', '--decrypt', str(path)]
    total = 0
    value = hashlib.sha256()
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            process.stdin.write(password)
            process.stdin.close()
            while chunk := process.stdout.read(1024 * 1024):
                total += len(chunk)
                check(total <= record['plaintext_bytes'])
                value.update(chunk)
                if destination is not None:
                    destination.write(chunk)
            check(process.wait(timeout=60) == 0)
            check(total > 0 and total == record['plaintext_bytes'] and value.hexdigest() == record['plaintext_sha256'])
            return dict(length=total, sha256=value.hexdigest(), expected_length=record['plaintext_bytes'], expected_sha256=record['plaintext_sha256'], exit_code=process.returncode)
        finally:
            if process.poll() is None:
                process.kill()


######################################################################################################################################################
# config 関数
# 現在の物理機に属するVMの有効な設定だけを取得する。
######################################################################################################################################################
def config(number):
    node = socket.gethostname().split('.')[0]
    return json.loads(call('pvesh', 'get', '/nodes/' + node + '/qemu/' + number + '/config', '--current', '1', '--output-format', 'json'))


######################################################################################################################################################
# ceph_json 関数
# 同じ形式でCephの検査結果を取得する。
######################################################################################################################################################
def ceph_json(*args):
    return json.loads(call('ceph', *args, '--format', 'json'))


######################################################################################################################################################
# pool_probe 関数
# 専用の一時namespaceで乱数を書いて読み戻し、作成物だけを消す。
######################################################################################################################################################
def pool_probe(pool):
    args = ['rados', '-p', pool, '--namespace', 'linux-recovery-' + uuid.uuid4().hex]
    value = os.urandom(32)
    call(*args, 'put', 'check', '-', data=value)
    try:
        check(call(*args, 'get', 'check', '-') == value)
    finally:
        call(*args, 'rm', 'check')


######################################################################################################################################################
# check_storage 関数
# 復旧に必要なRBDとCephFSの3つのpoolを検査する。
######################################################################################################################################################
def check_storage(info):
    fs = info['fs']
    reviewed = warnings(ceph_json('health', 'detail'), ceph_json('osd', 'dump'))
    if reviewed:
        check(input('表示したCeph警告を確認して続ける場合だけ CEPH: ') == 'CEPH')
    required = {info['pool']: (info['size'] * 5 + 3) // 4, fs + '_data': 1, fs + '_metadata': 1}
    check(len(required) == 3)
    pool_check(required, ceph_json, pool_probe, reviewed=reviewed)


######################################################################################################################################################
# inspect_target 関数
# 旧101の停止と所有、共有領域、別IDの空きを確認する。
######################################################################################################################################################
def inspect_target(info):
    node = socket.gethostname().split('.')[0]
    check(node in ('pve-01', 'pve-02', 'pve-03'))
    owner = (BASE.parent / 'cluster-owner').read_text().strip()
    check(str(uuid.UUID(owner)) == owner)
    check(re.search(rb'(?m)^Quorate:\s+Yes$', call('pvecm', 'status')))
    rows = json.loads(call('pvesh', 'get', '/cluster/resources', '--type', 'vm', '--output-format', 'json'))
    guests = [row for row in rows if row.get('vmid') in (101, 901)]
    check(len(guests) == 1 and guests[0]['vmid'] == 101 and guests[0]['type'] == 'qemu')
    check(guests[0]['status'] == 'stopped' and guests[0]['node'] == node)
    check(call('qm', 'status', '101').strip() == b'status: stopped')
    cfg = config('101')
    check(cfg['description'].strip() == 'linux-setup-' + owner and not cfg.get('lock') and not cfg.get('onboot'))
    check(cfg['name'] == 'ubuntu-101' and 'link_down=1' in cfg['net0'].split(','))
    check([key for key in cfg if re.fullmatch('net[0-9]+', key)] == ['net0'])
    check(not any(key.startswith(('hostpci', 'usb', 'virtiofs')) or key in ('args', 'hookscript', 'cicustom') for key in cfg))
    pool = info['pool']
    check(re.fullmatch('[a-z][a-z0-9_-]+', pool) and cfg['scsi0'].startswith(pool + ':vm-101-'))
    disk = cfg['scsi0'].split(',')[0].split(':', 1)[1]
    check(re.fullmatch(r'vm-101-disk-\d+', disk))
    check(json.loads(call('rbd', 'status', pool + '/' + disk, '--format', 'json'))['watchers'] == [])
    check_storage(info)
    check(not any(v.startswith('vm-901-') for v in json.loads(call('rbd', 'ls', '-p', pool, '--format', 'json'))))
    return cfg['digest']


######################################################################################################################################################
# stage 関数
# 承認後に901へ展開し、起動せず仮想NICを除去する。
######################################################################################################################################################
def stage(info, folder, gpg, password):
    before = inspect_target(info)
    print('復元元', info['uid'], info['run'], '停止した検査先901だけに展開します')
    check(input('別IDの停止VMへの展開を承認する場合は STAGE 901: ') == 'STAGE 901')
    check(inspect_target(info) == before)
    label = 'linux-recovery-' + info['run']
    args = [
        'qm', 'create', '901', '--archive', '-', '--storage', info['pool'], '--unique', '1', '--start', '0',
        '--onboot', '0', '--net0', 'virtio,link_down=1', '--description', label, '--name', 'linux-recovery-901'
    ]
    with subprocess.Popen(['zstd', '-dc'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as unzip:
        with subprocess.Popen(args, stdin=unzip.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as restore:
            unzip.stdout.close()
            try:
                stream(gpg, password, folder / 'vm-101.gpg', info['records']['vm-101'], unzip.stdin)
                unzip.stdin.close()
                check(unzip.wait(timeout=600) == 0 and restore.wait(timeout=600) == 0)
            finally:
                for child in (unzip, restore):
                    if child.poll() is None:
                        child.kill()
    cfg = config('901')
    check(cfg['description'].strip() == label and not cfg.get('onboot') and cfg['scsi0'].startswith(info['pool'] + ':vm-901-'))
    check(call('qm', 'status', '901').strip() == b'status: stopped')
    nics = [name for name in cfg if re.fullmatch('net[0-9]+', name)]
    if nics:
        call('qm', 'set', '901', '--digest', cfg['digest'], '--delete', ','.join(nics))
    final = config('901')
    check(not any(re.fullmatch('net[0-9]+', name) for name in final) and not final.get('onboot'))
    check(config('101')['digest'] == before)
    check(final['description'].strip() == label and call('qm', 'status', '901').strip() == b'status: stopped')


JOURNAL = BASE / 'operation.json'
WORKERS = {'201': 'pve-02', '301': 'pve-03'}


######################################################################################################################################################
# save 関数
# 割込み後も対象と段階が分かるよう置換と同期を行う。
######################################################################################################################################################
def save(job, phase=None):
    if phase:
        job['phase'] = phase
    with tempfile.NamedTemporaryFile(dir=BASE, delete=False) as stream:
        stream.write(json.dumps(job).encode())
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, JOURNAL)
    sync_directory()


######################################################################################################################################################
# sync_directory 関数
# 記録の置換を物理機のフォルダにも反映する。
######################################################################################################################################################
def sync_directory():
    fd = os.open(BASE, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


MARK_QUERY = b'''import os
if 'blocked' in os.listdir('/var/lib/linux-incident') or 'linux-recovery-blocked' in os.listdir('/run'):
    raise SystemExit(1)
print('clear')
'''


######################################################################################################################################################
# check_marks 関数
# 共有と各物理機の禁止印を確認し、読めない場合も拒否する。
######################################################################################################################################################
def check_marks(job):
    shared = '/etc/pve/priv'
    check(not any(name.startswith(('linux-incident-', 'linux-101-')) for name in os.listdir(shared)))
    check(re.search(rb'(?m)^Quorate:\s+Yes$', call('pvecm', 'status')))
    data = json.loads((BASE.parent / 'recovery.json').read_bytes())
    check(data['owner'] == job['owner'])
    local = socket.gethostname().split('.')[0]
    for node in ('pve-01', 'pve-02', 'pve-03'):
        args = []
        if local != node:
            args = pinned_ssh(BASE.parent, data['addresses'], node)
        check(call(*args, 'python3', '-I', '-', data=MARK_QUERY).strip() == b'clear')
    check(not any(name.startswith(('linux-incident-', 'linux-101-')) for name in os.listdir(shared)))


######################################################################################################################################################
# disconnect 関数
# 所有と最新の設定を読み直し、他の機器の失敗でも全台を試す。
######################################################################################################################################################
def disconnect(job):
    pending = []
    for number in (*WORKERS, '101'):
        for _ in range(3):
            try:
                if number == '101':
                    cfg = config(number)
                    check(identity(cfg, number, job['owner']) == job['identity'])
                else:
                    cfg = worker_config(job, number)
                if 'link_down=1' in cfg['net0'].split(',') and not cfg.get('onboot'):
                    break
                net = identity(cfg, number, job['owner'])[0]
                args = ('--digest', cfg['digest'], '--net0', net + ',link_down=1', '--onboot', '0')
                if number == '101':
                    call('qm', 'set', number, *args)
                else:
                    worker(number, 'set', 'config', *args)
            except Exception:
                continue
        else:
            pending.append(number)
    if pending:
        raise SystemExit('隔離未確認。物理機で緊急停止してください ' + '、'.join(pending))
    raise SystemExit('禁止印または照合不能のため全台を再隔離しました')


######################################################################################################################################################
# barrier 関数
# 起動や再接続より隔離を優先する。
######################################################################################################################################################
def barrier(job):
    try:
        check_marks(job)
    except Exception:
        disconnect(job)


######################################################################################################################################################
# guarded 関数
# 操作中の緊急停止を失敗時も検出する。
######################################################################################################################################################
def guarded(job, action, *args, **kwargs):
    barrier(job)
    try:
        return action(*args, **kwargs)
    finally:
        barrier(job)


######################################################################################################################################################
# transition 関数
# 緊急停止側の最終切断と起動・接続変更を所有機で直列化する。
######################################################################################################################################################
def transition(job, action, *args):
    import fcntl
    fd = os.open('/run/linux-restore-network.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return guarded(job, action, *args)
    finally:
        os.close(fd)


######################################################################################################################################################
# worker 関数
# 既知の所属先にいるworkerだけをクラスタ内で操作する。
######################################################################################################################################################
def worker(number, method, path, *args):
    endpoint = '/nodes/' + WORKERS[number] + '/qemu/' + number + '/' + path
    output = call('pvesh', method, endpoint, *args, '--output-format', 'json')
    return json.loads(output) if output.strip() else None


######################################################################################################################################################
# identity 関数
# 復旧中に所有・ディスク・MAC・接続先が変わっていないか調べる。
######################################################################################################################################################
def identity(cfg, number, owner):
    check(cfg['description'].strip() == 'linux-setup-' + owner and cfg['name'] == 'ubuntu-' + number)
    check(not cfg.get('lock') and 'cloudinit' in cfg['ide2'] and 'media=cdrom' in cfg['ide2'])
    check([k for k in cfg if re.fullmatch('net[0-9]+', k)] == ['net0'])
    check(not any(k.startswith(('hostpci', 'usb', 'virtiofs')) or k in ('args', 'hookscript', 'cicustom') for k in cfg))
    net = ','.join(v for v in cfg['net0'].split(',') if not v.startswith('link_down='))
    check(re.search(r'(?i)virtio=(?:[0-9a-f]{2}:){5}[0-9a-f]{2}', net) and 'bridge=vmbr0' in net.split(','))
    return [net, cfg['ipconfig0'], cfg['ide2'], cfg['description']]


######################################################################################################################################################
# worker_config 関数
# 移設や別VMへの置換があれば停止する。
######################################################################################################################################################
def worker_config(job, number):
    cfg = worker(number, 'get', 'config', '--current', '1')
    actual = identity(cfg, number, job['owner']) + [cfg['scsi0']]
    check(actual == job['workers'][number])
    return cfg


######################################################################################################################################################
# wait_worker 関数
# 物理機側の稼働状態で停止と起動を確認する。
######################################################################################################################################################
def wait_worker(number, status):
    for _ in range(100):
        if worker(number, 'get', 'status/current')['status'] == status:
            return
        time.sleep(2)
    raise TimeoutError()


WORKER = b''


######################################################################################################################################################
# agent 関数
# 対象VMのguest agentが処理を完了するまで終了値を待つ。
######################################################################################################################################################
def agent(number, *command):
    args = [value for item in command for value in ('--command', item)]
    task = worker(number, 'create', 'agent/exec', *args)
    for _ in range(300):
        result = worker(number, 'get', 'agent/exec-status', '--pid', str(task['pid']))
        if result.get('exited'):
            if result.get('exitcode') != 0:
                raise RuntimeError(result.get('exitcode'))
            return
        time.sleep(2)
    raise TimeoutError()


STOP_PHASES = {
    'block': '公開遮断', 'close': 'トンネル・proxy停止', 'game': 'ゲーム保存・停止',
    'database': 'DB終了・同期', 'shutdown': 'OS正常停止'
}


######################################################################################################################################################
# force_stop 関数
# 正常停止の時間切れと対象番号の明示承認を確認する。
######################################################################################################################################################
def force_stop(job, number, approval):
    failure = job['stop_failed']
    check(failure['number'] == approval == number and failure['phase'] == 'shutdown' and failure['expired'])
    cfg = worker_config(job, number)
    check(not cfg.get('onboot') and 'link_down=1' not in cfg['net0'].split(','))
    if worker(number, 'get', 'status/current')['status'] == 'stopped':
        return
    job.setdefault('forced', {})[number] = failure['phase']
    save(job)
    worker(number, 'create', 'status/stop')
    wait_worker(number, 'stopped')


######################################################################################################################################################
# stop_step 関数
# 同じ段階の再試行と、NICを残したOS停止を選べるようにする。
######################################################################################################################################################
def stop_step(job, number, slot):
    phase = slot
    while worker(number, 'get', 'status/current')['status'] != 'stopped':
        cfg = worker_config(job, number)
        check(not cfg.get('onboot') and 'link_down=1' not in cfg['net0'].split(','))
        failure = job.get('stop_failed')
        if failure:
            check(failure['number'] == number and failure['slot'] == slot)
            phase = failure['phase']
            print('ubuntu-' + number, STOP_PHASES[phase], '失敗', failure['reason'])
            prompt = '同じ段階は RETRY、残りの準備を省きNICを残してOSを正常停止する場合は SHUTDOWN'
            if failure['expired']:
                print('強制停止するとゲーム・DBなどの未書込みデータを失うおそれがあります。')
                prompt += '、強制停止は対象VM番号 ' + number
            choice = input(prompt + ': ')
            if failure['expired'] and choice == number:
                guarded(job, force_stop, job, number, choice)
                break
            check(choice in ('RETRY', 'SHUTDOWN'))
            if choice == 'SHUTDOWN':
                phase = 'shutdown'
        accepted = expired = False
        try:
            if phase == 'shutdown':
                guarded(job, worker, number, 'create', 'status/shutdown', '--timeout', '180', '--forceStop', '0')
                accepted = True
                wait_worker(number, 'stopped')
            else:
                check(WORKER)
                guarded(job, agent, number, '/usr/bin/python3', '-I', '-c', WORKER.decode(), number, phase)
            break
        except TimeoutError:
            expired = accepted
            reason = '時間切れ'
        except subprocess.TimeoutExpired:
            reason = '物理機への要求が時間切れ'
        except RuntimeError as error:
            reasons = {20: '時間切れ', 21: 'コマンド失敗', 22: '対象または終了状態が不一致'}
            code = error.args[0] if error.args else None
            reason = 'guest agent内の' + reasons.get(code, '処理が異常終了')
        except subprocess.SubprocessError:
            reason = '物理機からの要求または応答の取得に失敗'
        job['stop_failed'] = {
            'number': number, 'slot': slot, 'phase': phase, 'reason': reason,
            'expired': expired
        }
        save(job)
    if job.pop('stop_failed', None):
        save(job)


######################################################################################################################################################
# stop_writers 関数
# 両VMの停止を確認してからNICを切り離す。
######################################################################################################################################################
def stop_writers(job):
    for number in WORKERS:
        cfg = worker_config(job, number)
        if cfg.get('onboot'):
            worker(number, 'set', 'config', '--digest', cfg['digest'], '--onboot', '0')
    steps = [(phase, number) for phase in STOP_PHASES for number in WORKERS]
    failure = job.get('stop_failed')
    if failure:
        steps = steps[steps.index((failure['slot'], failure['number'])):]
    for phase, number in steps:
        guarded(job, stop_step, job, number, phase)
    for number in WORKERS:
        cfg = worker_config(job, number)
        check(worker(number, 'get', 'status/current')['status'] == 'stopped')
        if 'link_down=1' not in cfg['net0'].split(','):
            worker(number, 'set', 'config', '--digest', cfg['digest'], '--net0', job['workers'][number][0] + ',link_down=1')
    fenced(job)


######################################################################################################################################################
# fenced 関数
# 切替の直前にも書込み元の停止を再確認する。
######################################################################################################################################################
def fenced(job):
    for number in WORKERS:
        cfg = worker_config(job, number)
        check('link_down=1' in cfg['net0'].split(',') and not cfg.get('onboot'))
        check(worker(number, 'get', 'status/current')['status'] == 'stopped')


######################################################################################################################################################
# subvolumes 関数
# 専用のcsiグループ内の重複と不明な領域を拒否する。
######################################################################################################################################################
def subvolumes(fs):
    check(re.fullmatch('[a-zA-Z0-9_-]+', fs))
    names = [v['name'] for v in json.loads(call('ceph', 'fs', 'subvolume', 'ls', fs, '--group_name', 'csi', '-f', 'json'))]
    check(names and len(names) == len(set(names)))
    for name in names:
        check(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', name))
    return sorted(names)


######################################################################################################################################################
# snapshot 関数
# runごとの読取専用控えに限って作成と回収を行う。
######################################################################################################################################################
def snapshot(job, name, action):
    args = ['ceph', 'fs', 'subvolume', 'snapshot', action, job['info']['fs'], name]
    if action != 'ls':
        args.append(job['snapshot'])
    output = call(*args, '--group_name', 'csi', '-f', 'json')
    if action == 'ls':
        return job['snapshot'] in [v['name'] for v in json.loads(output)]
    if action == 'info':
        return json.loads(output)['created_at']


######################################################################################################################################################
# preserve 関数
# 作成前の記録と作成日時を用いて中断したsnapshot作成を再開する。
######################################################################################################################################################
def preserve(job):
    fenced(job)
    check(subvolumes(job['info']['fs']) == job['names'])
    for name in job['names']:
        if name not in job['copies']:
            check(not snapshot(job, name, 'ls'))
            job['copies'][name] = None
            save(job)
        if not snapshot(job, name, 'ls'):
            check(job['copies'][name] is None)
            snapshot(job, name, 'create')
        stamp = snapshot(job, name, 'info')
        check(stamp and job['copies'][name] in (None, stamp))
        job['copies'][name] = stamp
        save(job)


######################################################################################################################################################
# match 関数
# 音楽共有だけを除き、全PVと全PVCと実subvolumeを一対一で照合する。
######################################################################################################################################################
def match(job, actual, current):
    check(actual['uid'] == job['info']['uid'] and actual['canary'] == job['plan']['canary'])
    volumes = actual['volumes']
    claims = actual['claims']
    check(sorted(claims) == sorted(row[:4] for row in volumes))
    for index in (2, 3, 4, 6):
        check(len({row[index] for row in volumes}) == len(volumes))
    found = []
    pairs = []
    for ns, name, claim, pv, uid, driver, handle, cluster, fs, readonly in volumes:
        if driver == 'smb.csi.k8s.io':
            check([ns, name, pv, handle, readonly] == ['navidrome', 'navidrome-music-pvc', 'navidrome-music-pv', 'navidrome-music-smb', True])
            continue
        check(driver == 'rook-ceph.cephfs.csi.ceph.com' and cluster == 'rook-ceph-external' and fs == job['info']['fs'])
        found.append('csi-vol-' + str(uuid.UUID(handle[-36:])))
        pairs.append([ns, name, claim, uid, handle])
    check(current == job['names'] and len(current) == len(set(current)))
    check(set(found) <= set(current) and len(found) == len(set(found)))
    check(all(item in pairs for item in job['expected']))
    extras = sorted(set(current) - set(found))
    if 'extras' in job:
        check(extras == job['extras'])
    elif extras:
        check(job['phase'] == 'isolated')
        print('PVにない次の領域とそのsnapshotを保全して残します。')
        for extra in extras:
            print(extra)
        check(input('一覧を確認して続行する場合は KEEP EXTRA: ') == 'KEEP EXTRA')
        job['extras'] = extras


######################################################################################################################################################
# status 関数
# 所有機で見える実際の稼働状態だけを使う。
######################################################################################################################################################
def status(number):
    value = call('qm', 'status', number).decode().strip()
    check(value in ('status: running', 'status: stopped'))
    return value.split()[-1]


######################################################################################################################################################
# guest 関数
# 制御用の引数だけを渡し、認証情報を含まない判定結果を受け取る。
######################################################################################################################################################
def guest(number, action):
    for _ in range(90):
        try:
            call('qm', 'guest', 'cmd', number, 'ping')
            break
        except subprocess.CalledProcessError:
            time.sleep(2)
    job = json.loads(JOURNAL.read_bytes())
    output = call(
        'qm', 'guest', 'exec', number, '--timeout', '540', '--', '/usr/bin/python3', '-I', '-c',
        GUEST.decode(), action, job['snapshot'], json.dumps(job['plan'])
    )
    result = json.loads(output)
    check(result['exited'] and result['exitcode'] == 0 and not result.get('out-truncated'))
    return json.loads(result['out-data'])


######################################################################################################################################################
# disk_id 関数
# 再割当で名前が変わるRBDを内部IDで追跡する。
######################################################################################################################################################
def disk_id(job, disk):
    volume = disk.split(',')[0]
    pool = job['info']['pool']
    check(re.fullmatch(re.escape(pool) + r':vm-(101|901)-disk-\d+', volume))
    result = json.loads(call('rbd', 'info', volume.replace(':', '/'), '--format', 'json'))['id']
    check(result and re.fullmatch('[0-9a-f]+', result))
    return result


######################################################################################################################################################
# checked 関数
# 旧101と検査先以外の操作、意図しない追加disk、NICの復活を拒否する。
######################################################################################################################################################
def checked(job, number):
    cfg = config(number)
    expected = job.get('onboot', {}).get(number, 0) if number == '101' and job['phase'] in ('boot', 'tested', 'cleanup') else 0
    allowed = (0, expected) if job['phase'] == 'boot' else (expected,)
    check(not cfg.get('lock') and cfg.get('onboot', 0) in allowed)
    check(not any(re.fullmatch(r'(scsi|ide|sata|virtio|efidisk|tpmstate)\d+', key) and key not in ('scsi0', 'ide2') for key in cfg))
    if number == '101':
        check(identity(cfg, number, job['owner']) == job['identity'])
    else:
        check(cfg['description'].strip() == 'linux-recovery-' + job['info']['run'] and cfg['name'] == 'linux-recovery-901')
        check(not any(key.startswith(('net', 'hostpci', 'usb', 'virtiofs')) or key in ('args', 'hookscript', 'cicustom') for key in cfg))
        check(not any(key.startswith('unused') for key in cfg))
        if 'ide2' in cfg:
            check(cfg['ide2'].startswith(job['info']['pool'] + ':vm-901-cloudinit,'))
    return cfg


######################################################################################################################################################
# detached 関数
# 未使用diskの名前と内部IDが元の101のものだけか調べる。
######################################################################################################################################################
def detached(job, cfg):
    keys = [k for k in cfg if k.startswith('unused')]
    check(len(keys) == 1 and cfg[keys[0]].split(',')[0] == job['old'].split(',')[0])
    check(disk_id(job, cfg[keys[0]]) == job['old_id'])
    return keys[0]


######################################################################################################################################################
# swap_disk 関数
# 停止中の2台で同一RBDの移動を再開し、旧diskは削除しない。
######################################################################################################################################################
def swap_disk(job, undo=False):
    fenced(job)
    check(status('101') == status('901') == 'stopped')
    original = checked(job, '101')
    other = checked(job, '901')
    if 'scsi0' in original and disk_id(job, original['scsi0']) == job['old_id']:
        check(disk_id(job, other['scsi0']) == job['new_id'])
        if not undo:
            check('link_down=1' in original['net0'].split(','))
            call('qm', 'set', '101', '--digest', original['digest'], '--delete', 'scsi0')
            original = checked(job, '101')
    if not undo:
        detached(job, original)
        if 'scsi0' not in original:
            check(disk_id(job, other['scsi0']) == job['new_id'])
            call('qm', 'disk', 'move', '901', 'scsi0', '--target-vmid', '101', '--target-disk', 'scsi0', '--digest', other['digest'])
    elif 'scsi0' not in original or disk_id(job, original['scsi0']) != job['old_id']:
        detached(job, original)
        if 'scsi0' in original:
            check('scsi0' not in other and disk_id(job, original['scsi0']) == job['new_id'])
            call('qm', 'disk', 'move', '101', 'scsi0', '--target-vmid', '901', '--target-disk', 'scsi0', '--digest', original['digest'])
        check(disk_id(job, checked(job, '901')['scsi0']) == job['new_id'])
        call('qm', 'set', '101', '--digest', checked(job, '101')['digest'], '--scsi0', job['old'])
    net = job['identity'][0] + (',link_down=1' if undo else '')
    cfg = checked(job, '101')
    check(disk_id(job, cfg['scsi0']) == job['old_id' if undo else 'new_id'])
    transition(job, call, 'qm', 'set', '101', '--digest', cfg['digest'], '--boot', 'order=scsi0', '--net0', net)
    cfg = checked(job, '101')
    check(cfg['boot'] == 'order=scsi0' and ('link_down=1' in cfg['net0'].split(',')) == undo)
    if not undo:
        detached(job, cfg)
        check('scsi0' not in checked(job, '901'))


######################################################################################################################################################
# write_file 関数
# 検査diskの外へのリンクと別名のファイルを拒否する。
######################################################################################################################################################
def write_file(root, relative, data, owner=(0, 0)):
    path = root / relative
    check(path.resolve() == path and path.is_relative_to(root) and '..' not in path.parts)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.exists():
        check(path.is_file() and path.stat().st_nlink == 1)
    path.write_bytes(data)
    path.chmod(0o600)
    os.chown(path, *owner)


TIMERS = ('linux-operations-update.timer', 'linux-game-recovery.timer')


######################################################################################################################################################
# timer_states 関数
# 検査diskのマスク前にtimers.targetの有効化リンクを読む。
######################################################################################################################################################
def timer_states(folder):
    wants = folder / 'timers.target.wants'
    check(folder.resolve() == folder and not wants.is_symlink())
    states = {}
    for name in TIMERS:
        path = folder / name
        link = wants / name
        if path.is_symlink():
            check(os.readlink(path) == '/dev/null')
            states[name] = 'masked'
        elif link.is_symlink():
            check(path.is_file() and os.readlink(link) in ('../' + name, '/etc/systemd/system/' + name))
            states[name] = 'enabled'
        else:
            check(not link.exists())
            states[name] = 'disabled'
    return states


######################################################################################################################################################
# prepare_root 関数
# 検査diskへ制御面の資料を戻し、自動処理を起動前に止める。
######################################################################################################################################################
def prepare_root(root, job, files):
    check((root / 'etc/hostname').read_text().strip() == 'ubuntu-101')
    if 'timers' not in job:
        job['timers'] = timer_states(root / 'etc/systemd/system')
        save(job)
    job['plan']['timers'] = job['timers']
    for unit in ('kubelet.service', 'linux-backup-recover.service', *TIMERS):
        path = root / 'etc/systemd/system' / unit
        check(path.parent.resolve() == path.parent)
        if path.is_symlink():
            check(os.readlink(path) == '/dev/null')
            continue
        if path.exists():
            path.rename(path.with_suffix(path.suffix + '.held'))
        path.symlink_to('/dev/null')
    cloud = root / 'etc/cloud/cloud-init.disabled'
    check(cloud.resolve() == cloud and (not cloud.exists() or cloud.is_file()))
    if 'cloud_disabled' not in job:
        job['cloud_disabled'] = cloud.exists()
        save(job)
    job['plan']['cloud_disabled'] = job['cloud_disabled']
    if not job['cloud_disabled']:
        write_file(root, 'etc/cloud/cloud-init.disabled', b'')
    homes = [p for p in (root / 'home').iterdir() if (p / 'Linux/platforms/settings').is_dir()]
    check(len(homes) == 1 and homes[0].resolve() == homes[0])
    home = homes[0]
    owner = (home.stat().st_uid, home.stat().st_gid)
    state = home / '.local/state/linux-setup'
    check(state.resolve() == state and (state / 'cluster-uid').read_text().strip() == job['info']['uid'])
    for path in [state / 'operations-ready', state / 'published', state / 'production-published.json', state / 'game-checked.json', root / 'etc/linux-node-guard/production.json']:
        check(path.resolve() == path)
        if path.exists():
            path.rename(path.with_suffix('.held'))
    pending = state / 'backup-pending.json'
    if pending.exists():
        check(not pending.is_symlink() and json.loads(pending.read_bytes())['run'] == job['info']['full'])
        pending.rename(state / 'recovery-backup.held')
    check(not list(state.glob('*pending.json')))
    key = 'etc/kubernetes/linux-security/encryption.json'
    with tarfile.open(files['config-ubuntu-101']) as archive:
        for item in archive:
            name = item.name.removeprefix('./')
            if item.isfile() and (name.startswith('etc/kubernetes/') or name.startswith('etc/ssh/ssh_host_') or name.startswith('home/' + home.name + '/.ssh/')):
                content = archive.extractfile(item).read()
                if name == key:
                    check(files['encryption-config'].read_bytes() == content)
                write_file(root, name, content, owner if name.startswith('home/') else (0, 0))
    check(digest(root / key) == digest(files['encryption-config']))
    for dest in (home / 'Linux/platforms/settings/settings_secret.yml', state / 'current-settings.yml'):
        write_file(root, dest.relative_to(root), files['settings'].read_bytes(), owner)
    folder = root / 'root/linux-recovery' / job['snapshot']
    check(folder.resolve() == folder and not (folder / 'original').exists())
    write_file(root, (folder / 'etcd').relative_to(root), files['etcd'].read_bytes())


######################################################################################################################################################
# provision 関数
# 起動前の901のRBDだけを一時的に取り付ける。
######################################################################################################################################################
def provision(job, files, ram):
    cfg = checked(job, '901')
    check(status('901') == 'stopped' and disk_id(job, cfg['scsi0']) == job['new_id'])
    volume = cfg['scsi0'].split(',')[0].replace(':', '/')
    check(not json.loads(call('rbd', 'status', volume, '--format', 'json'))['watchers'])
    point = ram / 'system'
    point.mkdir()
    device = call('rbd', 'map', volume).decode().strip()
    check(re.fullmatch(r'/dev/rbd\d+', device))
    try:
        call('udevadm', 'settle')
        rows = json.loads(call('lsblk', '-J', '--tree', '-p', '-o', 'PATH,FSTYPE,LABEL', device))['blockdevices']
        roots = [r['path'] for r in rows[0]['children'] if r['fstype'] == 'ext4' and r['label'] == 'cloudimg-rootfs']
        check(len(roots) == 1 and re.fullmatch(device + r'p\d+', roots[0]))
        with mounted(point, 'ext4', roots[0], 'nodev,nosuid,noexec'):
            prepare_root(point, job, files)
    finally:
        call('rbd', 'unmap', device)


######################################################################################################################################################
# confirm_plan 関数
# 認証の変更有無が不明な期間と切替の対象をまとめて示す。
######################################################################################################################################################
def confirm_plan(job):
    info = job['info']
    print('照合合格　全PV・PVC、CephFS', len(job['names']), '件、Secret復号、設定hash')
    print('目録SHA256（制御面・VM）', *job['manifests'])
    print('VM', info['full'], '制御面', info['run'], '現用DB・PVCを継続')
    print('認証変更の最終完了（UTC）', job.get('credential_time', '記録なし'))
    print('退避後の制御面の変更は失われます。退避後の認証変更は記録だけでは確認できません。')
    check(input('以後の認証変更がなく、101の切替を承認する場合は SWITCH 101: ') == 'SWITCH 101')


######################################################################################################################################################
# shutdown 関数
# 自分の復旧対象だけを正常停止し、停止しなければ切り替えない。
######################################################################################################################################################
def shutdown(job, number):
    checked(job, number)
    if status(number) == 'running':
        call('qm', 'shutdown', number, '--timeout', '180')
    check(status(number) == 'stopped')


######################################################################################################################################################
# restart_workers 関数
# 旧公開の許可を消してからworkerを順次再接続する。
######################################################################################################################################################
def restart_workers(job):
    for number in WORKERS:
        cfg = worker_config(job, number)
        if worker(number, 'get', 'status/current')['status'] == 'stopped':
            check('link_down=1' in cfg['net0'].split(','))
            transition(job, worker, number, 'create', 'status/start')
            wait_worker(number, 'running')
        if 'link_down=1' in cfg['net0'].split(','):
            script = 'set -eu; rm -f /etc/linux-node-guard/production.json; nft flush set inet linux_node_guard game_open'
            for _ in range(90):
                try:
                    agent(number, '/bin/sh', '-c', script)
                    break
                except (RuntimeError, subprocess.CalledProcessError):
                    pass
                time.sleep(2)
            else:
                raise TimeoutError()
            transition(job, worker, number, 'set', 'config', '--digest', worker_config(job, number)['digest'], '--net0', job['workers'][number][0])
        check('link_down=1' not in worker_config(job, number)['net0'].split(','))


######################################################################################################################################################
# restore_boot 関数
# 3台確認後だけcloud-initと開始時の自動起動設定を戻す。
######################################################################################################################################################
def restore_boot(job):
    check(job['phase'] == 'boot' and status('901') == 'stopped' and status('101') == 'running')
    cfg = checked(job, '101')
    check(disk_id(job, cfg['scsi0']) == job['new_id'])
    check(guarded(job, guest, '101', 'cloud')['disabled'] == job['cloud_disabled'])
    for number in ('101', *WORKERS):
        expected = job['onboot'][number]
        args = ('--onboot', str(int(expected)))
        if number == '101':
            transition(job, call, 'qm', 'set', number, '--digest', cfg['digest'], *args)
            current = checked(job, number)
        else:
            check(worker(number, 'get', 'status/current')['status'] == 'running')
            cfg = worker_config(job, number)
            check('link_down=1' not in cfg['net0'].split(','))
            transition(job, worker, number, 'set', 'config', '--digest', cfg['digest'], *args)
            current = worker_config(job, number)
        check(current.get('onboot', 0) == expected)


######################################################################################################################################################
# isolated_record 関数
# 復旧元のPVCと隔離中に読み戻した対応を記録する。
######################################################################################################################################################
def isolated_record(job, actual):
    try:
        claims = [row[2] for row in job['expected']]
        observed = {row[2] for row in actual['claims']}
        values = dict(
            revision=actual.get('revision'), prior_max=job['plan']['revision'], api=actual.get('api'),
            secret=actual['canary'] == job['plan']['canary'], claims=claims,
            sealed=actual['fingerprints'] == job['sealed_fingerprints'] if job.get('sealed_fingerprints') and 'fingerprints' in actual else None,
            old_watches=actual.get('old_watches'), controllers=actual.get('controllers'), csi=actual.get('csi'),
            verified_claims=sorted(set(claims) & observed), mappings_missing=sorted(set(claims) - observed),
            differences=[row for row in claims if row not in observed], cephfs=bool(job['names'])
        )
        observation('R08-03', values, job['info']['uid'])
    except Exception:
        return


######################################################################################################################################################
# run_steps 関数
# 切替前・書込み前・書込み後の再開可能な境界を記録する。
######################################################################################################################################################
def run_steps(job, undo=False):
    if undo or job['phase'] == 'rollback':
        check(job['phase'] in ('switch', 'activate', 'rollback'))
        fenced(job)
        save(job, 'rollback')
        shutdown(job, '101')
        shutdown(job, '901')
        guarded(job, swap_disk, job, undo=True)
        save(job, 'reverted')
        print('元diskに戻しました。101を停止し、workerの隔離を維持します')
        return
    if job['phase'] in ('isolated', 'approved'):
        fenced(job)
        check(status('101') == 'stopped')
        cfg = checked(job, '901')
        check(disk_id(job, cfg['scsi0']) == job['new_id'])
        if job['phase'] == 'isolated':
            if status('901') == 'stopped':
                transition(job, call, 'qm', 'start', '901')
            actual = guest('901', 'check')
            match(job, actual, subvolumes(job['info']['fs']))
            isolated_record(job, actual)
            confirm_plan(job)
            save(job, 'approved')
        shutdown(job, '901')
        preserve(job)
        save(job, 'switch')
    if job['phase'] == 'switch':
        check_storage(job['info'])
        guarded(job, swap_disk, job)
        save(job, 'activate')
    if job['phase'] == 'activate':
        fenced(job)
        cfg = checked(job, '101')
        detached(job, cfg)
        check(disk_id(job, cfg['scsi0']) == job['new_id'] and status('901') == 'stopped')
        check(cfg['boot'] == 'order=scsi0' and 'link_down=1' not in cfg['net0'].split(','))
        if status('101') == 'stopped':
            transition(job, call, 'qm', 'start', '101')
        activated = guarded(job, guest, '101', 'activate')
        match(job, activated, subvolumes(job['info']['fs']))
        if isinstance(activated, dict):
            job['api_at'] = activated.get('api_at')
        save(job, 'workers')
    if job['phase'] == 'workers':
        check(status('101') == 'running' and status('901') == 'stopped')
        check(disk_id(job, checked(job, '101')['scsi0']) == job['new_id'])
        guarded(job, restart_workers, job)
        match(job, guarded(job, guest, '101', 'test'), subvolumes(job['info']['fs']))
        save(job, 'boot')
    if job['phase'] == 'boot':
        guarded(job, restore_boot, job)
        job['tested'] = time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
        save(job, 'tested')
        guarded(job, guest, '101', 'backup')
        print('3台の復旧確認が完了しました。通常full成功後に同じ入口で回収できます')


######################################################################################################################################################
# cleanup 関数
# 実機試験と新しいfullを確認し、承認された所有物だけを回収する。
######################################################################################################################################################
def cleanup(job, latest):
    check(job['phase'] in ('tested', 'cleanup') and latest['uid'] == job['info']['uid'])
    check(not latest['degraded'] and latest['full'].split('-')[0] > job['tested'])
    cfg = checked(job, '101')
    check(status('101') == 'running' and disk_id(job, cfg['scsi0']) == job['new_id'])
    evidence = guest('101', 'full')
    check(evidence['full'] == latest['full'] and evidence['manifest'] == latest['full_catalogue']['plaintext_sha256'])
    match(job, evidence, subvolumes(job['info']['fs']))
    if job['phase'] == 'tested':
        unused = detached(job, cfg)
        job['old_disk_deletes'] = int(disk_id(job, cfg[unused]) != job['old_id'])
        check(status('901') == 'stopped' and 'scsi0' not in checked(job, '901'))
        check(sorted(job['copies']) == job['names'])
        for name, stamp in job['copies'].items():
            check(stamp and snapshot(job, name, 'info') == stamp)
        check(input('旧disk、空の901、PV対応分のsnapshotを回収する場合は CLEAN 901: ') == 'CLEAN 901')
        save(job, 'cleanup')
    cfg = checked(job, '101')
    check(disk_id(job, cfg['scsi0']) == job['new_id'])
    if any(k.startswith('unused') for k in cfg):
        unused = detached(job, cfg)
        guarded(job, call, 'qm', 'set', '101', '--digest', cfg['digest'], '--delete', unused)
    check(not any(k.startswith('unused') for k in checked(job, '101')))
    rows = json.loads(call('pvesh', 'get', '/cluster/resources', '--type', 'vm', '--output-format', 'json'))
    if any(v['vmid'] == 901 for v in rows):
        check(status('901') == 'stopped' and 'scsi0' not in checked(job, '901'))
        guarded(job, call, 'qm', 'destroy', '901')
    for name, stamp in job['copies'].items():
        if name in job.get('extras', []):
            continue
        if snapshot(job, name, 'ls'):
            check(stamp and snapshot(job, name, 'info') == stamp)
            guarded(job, snapshot, job, name, 'rm')
        check(not snapshot(job, name, 'ls'))
    finished = guarded(job, guest, '101', 'finish')
    save(job, 'cleaned')
    try:
        values = dict(
            full=evidence['full'], timers=finished, preserved=len(job.get('extras', [])),
            db=evidence['database'] == job['database_hash'] if job.get('database_hash') and evidence.get('database') else None,
            permits=evidence.get('permits'), old_disk_deletes=job.get('old_disk_deletes'),
            disk=job['new_id'] == disk_id(job, cfg['scsi0']), onboot=cfg.get('onboot', 0),
            sources=len({(job['info']['uid'], job['info']['run']), tuple(job['verified_source'])}) if job.get('verified_source') else None, differences=[v[2] for v in job['expected'] if v[2] not in {r[2] for r in evidence['claims']}]
        )
        if job.get('api_at') and evidence.get('transitions'):
            stages = {'api': job['api_at']}
            for key, stamps in evidence['transitions'].items():
                current = [at for at in stamps if job['api_at'] <= at <= time.time()]
                if current:
                    stages[key] = max(current)
            if len(stages) == 5 and len(set(stages.values())) == 5:
                values.update(times=stages, order=sorted(stages, key=stages.get))
        observation('R08-04', values, latest['uid'])
    except Exception:
        pass
    JOURNAL.rename(BASE / (job['snapshot'] + '.json'))
    print('復旧用の資源を回収しました')


######################################################################################################################################################
# begin 関数
# 所有機と全VMの識別情報を変更前に保存する。
######################################################################################################################################################
def begin(info):
    owner = (BASE.parent / 'cluster-owner').read_text().strip()
    check(str(uuid.UUID(owner)) == owner and status('101') == 'stopped')
    cfg = config('101')
    check(cfg['boot'] == 'order=scsi0' and not any(k.startswith('unused') for k in cfg))
    check(not any(v['vmid'] == 901 for v in json.loads(call('pvesh', 'get', '/cluster/resources', '--type', 'vm', '--output-format', 'json'))))
    job = {
        'info': info, 'owner': owner, 'identity': identity(cfg, '101', owner), 'old': cfg['scsi0'],
        'onboot': {'101': cfg.get('onboot', 0)}, 'workers': {}, 'copies': {}, 'snapshot': 'recovery-' + info['run'].lower() + '-' + uuid.uuid4().hex[:8]
    }
    job['old_id'] = disk_id(job, job['old'])
    for number in WORKERS:
        current = worker(number, 'get', 'config', '--current', '1')
        job['onboot'][number] = current.get('onboot', 0)
        job['workers'][number] = identity(current, number, owner) + [current['scsi0']]
    check(all(value in (0, 1) for value in job['onboot'].values()))
    check(input('101停止を確認し、公開遮断・worker停止・保全を承認する場合は STOP WRITES: ') == 'STOP WRITES')
    save(job, 'stop')
    return job


######################################################################################################################################################
# credential_time 関数
# 設定は退避時の値で照合し、過去の認証変更は完了日時を示す。
######################################################################################################################################################
def credential_time(catalogue, path):
    check(digest(path) == catalogue['settings_sha256'] and not catalogue.get('credential_pending'))
    return catalogue.get('credential_time') or '記録なし'


######################################################################################################################################################
# open_logs 関数
# 復号中の改名に備えてログを開き、開始位置と直前の内容を残す。
######################################################################################################################################################
def open_logs(stack):
    import stat
    records = {}
    try:
        for path in LOGS.iterdir():
            if not path.name.endswith('.log'):
                continue
            before = path.lstat()
            if not stat.S_ISREG(before.st_mode):
                return None
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            stream = stack.enter_context(os.fdopen(fd, 'rb', buffering=0))
            info = os.fstat(fd)
            key = (info.st_dev, info.st_ino)
            if (
                not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022
                or key != (before.st_dev, before.st_ino) or info.st_nlink != 1
            ):
                return None
            stream.seek(max(0, info.st_size - 4096))
            anchor = stream.read(min(4096, info.st_size))
            if stream.tell() != info.st_size:
                return None
            records[key] = (path, stream, info.st_size, anchor)
        return records
    except OSError:
        return None


######################################################################################################################################################
# log_matches 関数
# 今回の復号に使った値をメモリ内で照合し、一致数だけを返す。
######################################################################################################################################################
def log_matches(since, password, files, offsets):
    import base64
    keys = json.loads(files['sealed-keys'].read_bytes())['items']
    values = {password.rstrip(b'\n')}
    for row in keys:
        values.add(row['data']['tls.key'].encode())
        values.add(base64.b64decode(row['data']['tls.key'], validate=True).strip())
    for resource in json.loads(files['encryption-config'].read_bytes())['resources']:
        for provider in resource['providers']:
            for spec in provider.values():
                for key in (spec or {}).get('keys', []):
                    values.add(key['secret'].encode())
                    values.add(base64.b64decode(key['secret'], validate=True))
    if not keys or not all(values):
        return None
    data = subprocess.run(['journalctl', '--since=@' + str(since), '--no-pager', '-o', 'cat'], capture_output=True, check=True, timeout=30).stdout
    if not data.strip() or offsets is None:
        return None
    count = sum(data.count(value) for value in values)
    overlap = max(map(len, values))
    with ExitStack() as stack:
        current = open_logs(stack)
        if current is None or current.keys() != offsets.keys() or any(current[key][0] != row[0] for key, row in offsets.items()):
            return None
    for path, stream, start, anchor in offsets.values():
        info = os.fstat(stream.fileno())
        if not info.st_nlink or info.st_size < start or info.st_uid != 0 or info.st_mode & 0o022:
            return None
        stream.seek(start - len(anchor))
        if stream.read(len(anchor)) != anchor:
            return None
        tail = b''
        while chunk := stream.read(1048576):
            body = tail + chunk
            count += sum(body.count(value) - tail.count(value) for value in values)
            tail = body[-overlap:]
        if stream.tell() < info.st_size:
            return None
    return count


######################################################################################################################################################
# recover 関数
# 全退避のVMと最新の制御面を別々の照合値で検査する。
######################################################################################################################################################
def recover(job, ram):
    info = job['info']
    since = int(time.time())
    runtime_warnings.simplefilter('error', getpass.GetPassWarning)
    with source_folder(info, ram, None) as root, ExitStack() as logs:
        offsets = open_logs(logs)
        mark = root / 'owner.json'
        check(mark.resolve() == mark and json.loads(mark.read_bytes()) == {'purpose': 'linux-production-backup', 'cluster_uid': info['uid']})
        for field in ('run', 'full'):
            check(re.fullmatch(r'\d{8}T\d{6}Z-[a-f0-9]{8}', info[field]))
        folder = root / (('degraded-' if info['degraded'] else '') + info['run'])
        keys = root / 'recovery'
        key = keys / 'recovery-key.gpg'
        check(digest(key) == info['key'] and digest(keys / 'recipient.gpg') == info['public'])
        ring = ram / 'ring'
        ring.mkdir(mode=0o700)
        gpg = ['gpg', '--no-options', '--homedir', str(ring), '--batch', '--no-tty']
        password = getpass.getpass('復旧パスフレーズ: ')
        check(len(password) >= 20)
        password = (password + '\n').encode()
        try:
            call(*gpg, '--pinentry-mode', 'loopback', '--passphrase-fd', '0', '--import', key, data=password)
            files = {}
            for name in ('catalogue', 'config-ubuntu-101', 'settings', 'etcd', 'encryption-config', 'sealed-keys'):
                files[name] = ram / name
                with files[name].open('xb') as output:
                    sample = stream(gpg, password, folder / (name + '.gpg'), info['records'][name], output)
                    if name == 'etcd':
                        unsealed = sample
                        try:
                            access = mount_info(root.parents[1], FLAGS)
                            unsealed['transport'] = 'smb' if access['fstype'] == 'cifs' else access['fstype']
                            unsealed['read_only'] = 'ro' in access['options'].split(',')
                            unsealed['swap'] = len(Path('/proc/swaps').read_text().splitlines()[1:])
                        except Exception:
                            print('復号時の接続と作業領域は未確認です')
            catalogue = json.loads(files['catalogue'].read_bytes())
            authenticate(password, catalogue, info['uid'], info['run'], info['degraded'])
            for name in files.keys() - {'catalogue'}:
                check(catalogue['records'][name] == info['records'][name])
            full = catalogue
            if info['run'] != info['full']:
                with (ram / 'full').open('xb') as output:
                    stream(gpg, password, root / info['full'] / 'catalogue.gpg', info['full_catalogue'], output)
                full = json.loads((ram / 'full').read_bytes())
                authenticate(password, full, info['uid'], info['full'], False)
            check(full['full'] and full['records']['vm-101'] == info['records']['vm-101'])
            hashes = [info['records']['catalogue']['plaintext_sha256'], info['full_catalogue']['plaintext_sha256']]
            check(job.setdefault('manifests', hashes) == hashes)
            save(job)
            job['credential_time'] = credential_time(catalogue, files['settings'])
            job['sealed_fingerprints'] = catalogue.get('sealed_fingerprints')
            database = catalogue.get('database', {})
            if database.get('catalogue') and database.get('accounts'):
                structure = {db: {key: table.get('schema_sha256') for key, table in rows.items()} for db, rows in database['catalogue'].items()}
                job['database_hash'] = hashlib.sha256(json.dumps([structure, database['accounts']], sort_keys=True).encode()).hexdigest()
            job['verified_source'] = [catalogue['cluster_uid'], catalogue['run']]
            etcd = catalogue['etcd']
            ip = dict(v.split('=', 1) for v in job['identity'][1].split(',') if '=' in v)['ip']
            job['plan'] = {
                'ip': str(ipaddress.IPv4Interface(ip).ip), 'canary': etcd['encryption']['check_sha256'],
                'uid': info['uid'], 'revision': etcd['snapshot']['revision'], 'etcd': etcd['image'], 'api': etcd['encryption']['image']
            }
            job['expected'] = [[v[k] for k in ('namespace', 'name', 'uid', 'pv_uid', 'handle')] for v in catalogue['volumes']]
            check(job['expected'])
            if job['phase'] == 'stage':
                vm = root / info['full']
                stream(gpg, password, vm / 'vm-101.gpg', info['records']['vm-101'])
                stage(info, vm, gpg, password)
                job['new_id'] = disk_id(job, checked(job, '901')['scsi0'])
                save(job, 'provision')
            provision(job, files, ram)
            save(job, 'isolated')
            try:
                unsealed['leaked'] = log_matches(since, password, files, offsets)
            except Exception:
                pass
            return unsealed
        finally:
            call('gpgconf', '--homedir', ring, '--kill', 'gpg-agent')


######################################################################################################################################################
# resume 関数
# 私有の一時領域を解除してから検査先を起動する。
######################################################################################################################################################
def resume(info):
    check(re.search(rb'(?m)^Quorate:\s+Yes$', call('pvecm', 'status')))
    check(not JOURNAL.is_symlink())
    job = json.loads(JOURNAL.read_bytes()) if JOURNAL.exists() else begin(info)
    check(job['owner'] == (BASE.parent / 'cluster-owner').read_text().strip() and job['info']['uid'] == info['uid'])
    barrier(job)
    check(job['info']['version'] == info['version'])
    check(job['phase'] in ('stop', 'preserve', 'stage', 'provision', 'isolated', 'approved', 'switch', 'activate', 'workers', 'boot', 'tested', 'cleanup', 'rollback', 'reverted', 'cleaned'))
    if job['phase'] not in ('tested', 'cleanup', 'cleaned'):
        check(job['info'] == info)
        if 'manifests' in job:
            check(job['manifests'] == [info['records']['catalogue']['plaintext_sha256'], info['full_catalogue']['plaintext_sha256']])
    if job['phase'] == 'cleaned':
        JOURNAL.rename(BASE / (job['snapshot'] + '.json'))
        return
    print('復旧段階', job['phase'])
    if job['phase'] in ('tested', 'cleanup'):
        if job['phase'] == 'tested' and info['full'].split('-')[0] <= job['tested']:
            guarded(job, guest, '101', 'backup')
            print('通常fullを予約しました。完了後に同じ入口で回収を承認してください')
            return
        guarded(job, cleanup, job, info)
        return
    if job['phase'] == 'reverted':
        raise SystemExit('元diskへ戻した後は隔離を維持し、4dで復元してください')
    if job['phase'] == 'stop':
        cfg = config('101')
        check(identity(cfg, '101', job['owner']) == job['identity'] and disk_id(job, cfg['scsi0']) == job['old_id'])
        check(status('101') == 'stopped')
        call('qm', 'set', '101', '--digest', cfg['digest'], '--onboot', '0', '--net0', job['identity'][0] + ',link_down=1')
        inspect_target(job['info'])
        guarded(job, stop_writers, job)
        job['names'] = subvolumes(info['fs'])
        save(job, 'preserve')
    if job['phase'] == 'preserve':
        preserve(job)
        save(job, 'stage')
    if job['phase'] in ('stage', 'provision'):
        fenced(job)
        with tempfile.TemporaryDirectory(dir='/run', prefix='recovery-') as name:
            path = Path(name)
            with mounted(path, 'tmpfs', 'tmpfs', 'noswap,nosuid,nodev,noexec,mode=0700,size=40%'):
                check(mount_info(path, {'noswap', 'nodev', 'nosuid', 'noexec'})['fstype'] == 'tmpfs')
                os.environ.update(HOME=name, TMPDIR=name)
                unsealed = recover(job, path)
        check(not path.exists())
        if unsealed:
            observation('R08-01', dict(unsealed, input='console', credentials_left=int(path.exists())), info['uid'])
        os.environ.update(HOME='/root', TMPDIR='/run')
    if job['phase'] in ('switch', 'activate'):
        choice = input('再開は RESUME、書込み前の切戻しは ROLLBACK: ')
        check(choice in ('RESUME', 'ROLLBACK'))
        run_steps(job, undo=choice == 'ROLLBACK')
    else:
        run_steps(job)


######################################################################################################################################################
# main 関数
# 物理機の専用空間でswapとダンプを禁止し、終了時に一時領域を外す。
######################################################################################################################################################
def main():
    import fcntl
    import resource
    check(os.geteuid() == 0 and len(sys.argv) == 1 and sys.stdin.isatty() and sys.flags.isolated)
    for event in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(event, signal.default_int_handler)
    os.umask(0o077)
    os.environ.clear()
    os.environ.update(PATH='/usr/sbin:/usr/bin:/sbin:/bin', LC_ALL='C')
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    check(len(Path('/proc/swaps').read_text().splitlines()) == 1)
    check(not Path('/sys/kernel/kexec_crash_loaded').exists() or Path('/sys/kernel/kexec_crash_loaded').read_text().strip() == '0')
    libc = ctypes.CDLL(None)
    check(libc.prctl(4, 0, 0, 0, 0) == 0 and libc.unshare(0x00020000) == 0)
    call('mount', '--make-rprivate', '/')
    check(BASE.resolve() == BASE and BASE.stat().st_uid == 0 and not BASE.stat().st_mode & 0o077)
    for file in (BASE / 'proof.json', BASE / 'reader.py'):
        check(file.is_file() and not file.is_symlink() and file.stat().st_uid == 0 and not file.stat().st_mode & 0o077)
    info = json.loads((BASE / 'proof.json').read_bytes())
    check(Path(__file__).resolve() == BASE / 'reader.py' and digest(BASE / 'reader.py') == info['version'])
    lock = os.open('/var/lib/linux-setup-baseline/operation.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    resume(info)


if __name__ == '__main__':
    try:
        main()
    except (Exception, KeyboardInterrupt):
        raise SystemExit('復旧を停止しました。隔離を維持し、同じ入口で再開してください。照合不一致や書込み後の障害は4dへ進んでください') from None
