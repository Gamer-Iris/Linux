######################################################################################################################################################
# ファイル   : trial_guest.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""外部インターフェースを持たない一時VMの実行部。"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import time

MEDIA = Path('/mnt/trial')
ROOT = Path('/opt/trial')
JAVA = ('java-client', 'observer1', 'observer2')
GAMES = ('proxy', 'server1', 'server2')
ROLES = (*GAMES, 'database', *JAVA, 'bedrock-client')
ADDRESSES = {name: '10.74.0.' + str(index) for index, name in enumerate(ROLES, 2)}
LIMITS = {name: (4 if name in GAMES else 1 if name == 'database' else 2, 1 if name in JAVA else 12) for name in ROLES}
BOOT = Path('/proc/sys/kernel/random/boot_id')
PATH = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'


######################################################################################################################################################
# command 関数
# ゲスト内の操作を時間と終了値で制限する。
######################################################################################################################################################
def command(*args, data=b'', cwd=None, timeout=90):
    detached = args[0] == 'runc' and '-d' in args[:3]
    output = subprocess.DEVNULL if detached else subprocess.PIPE
    return subprocess.run(args, input=data, cwd=cwd, timeout=timeout, stderr=subprocess.DEVNULL, stdout=output, check=True).stdout


######################################################################################################################################################
# verify 関数
# 閉域内の往復と本番側及び外部への到達不能を検査する。
######################################################################################################################################################
def verify():
    expected = {'lo', 'trial0'} | {'v' + str(n) for n in range(8)}
    if set(os.listdir('/sys/class/net')) != expected or command('ip', 'route').strip():
        raise ValueError('host network')
    if command('ip', '-6', 'addr', 'show', 'scope', 'link').strip():
        raise ValueError('IPv6')
    for role in ROLES:
        state = json.loads(command('runc', 'state', role))
        if state['status'] != 'running' or os.stat('/proc/' + str(state['pid']) + '/ns/net').st_ino != os.stat('/run/netns/' + role).st_ino:
            raise ValueError('namespace')
        proc = Path('/proc') / str(state['pid'])
        status = (proc / 'status').read_text().splitlines()
        if 'NoNewPrivs:\t1' not in status or 'CapEff:\t0000000000000000' not in status:
            raise ValueError('privileges')
        group = Path('/sys/fs/cgroup') / (proc / 'cgroup').read_text().strip().split('::')[1].lstrip('/')
        if (group / 'cpu.max').read_text().split() != ['100000', '100000'] or int((group / 'memory.max').read_text()) != LIMITS[role][0] << 30:
            raise ValueError('limits')
        prefix = ('ip', 'netns', 'exec', role)
        command(*prefix, 'ping', '-c1', '-W2', ADDRESSES['proxy' if role != 'proxy' else 'database'])
        command(*prefix, 'python3', '-c', BLOCKED)
    return True


BLOCKED = """
import errno,socket
for host in ('192.168.11.21', '10.96.0.1', '198.51.100.1'):
    with socket.socket() as peer:
        peer.settimeout(1)
        if peer.connect_ex((host,443)) != errno.ENETUNREACH:
            raise ValueError('unexpected route')
"""


######################################################################################################################################################
# runtime 関数
# 固定した単独の実行系と読取り専用のコンテナ層を用意する。
######################################################################################################################################################
def runtime(plan):
    for name in ('containerd', 'runc'):
        with (MEDIA / name).open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != plan['runtime'][name]:
                raise ValueError('runtime')
    command('tar', 'xzf', MEDIA / 'containerd', '-C', '/usr/local', 'bin/containerd', 'bin/ctr')
    command('install', '-m755', MEDIA / 'runc', '/usr/local/bin/runc')
    subprocess.Popen(['containerd'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    for _ in range(60):
        if Path('/run/containerd/containerd.sock').exists():
            break
        time.sleep(1)
    command('ctr', 'images', 'import', '--digests', '--platform', 'linux/amd64', MEDIA / 'images.tar', timeout=240)
    for key in ('default', 'all'):
        Path('/proc/sys/net/ipv6/conf/' + key + '/disable_ipv6').write_text('1')
    command('ip', 'link', 'add', 'trial0', 'type', 'bridge')
    command('ip', 'link', 'set', 'trial0', 'up')


######################################################################################################################################################
# container 関数
# 役ごとに別の通信空間と容量を制限した一時領域を作る。
######################################################################################################################################################
def container(role, image):
    folder = ROOT / role
    folder.mkdir()
    work = folder / 'work'
    work.mkdir()
    memory, storage = LIMITS[role]
    disk = folder / 'scratch'
    command('truncate', '-s', str(storage) + 'G', disk)
    command('mkfs.ext4', '-q', '-m0', disk)
    command('mount', '-o', 'loop,nodev,nosuid', disk, work)
    shutil.copytree(MEDIA / role, work, dirs_exist_ok=True)
    work.chmod(0o700)
    (work / 'tmp').mkdir()
    uid = 999 if role == 'database' else 0
    if uid:
        command('chown', '-R', '999:999', work)
    link = 'v' + str(ROLES.index(role))
    command('ip', 'netns', 'add', role)
    command('ip', 'link', 'add', link, 'type', 'veth', 'peer', 'name', 'eth0', 'netns', role)
    command('ip', 'link', 'set', link, 'master', 'trial0', 'up')
    command('ip', '-n', role, 'addr', 'add', ADDRESSES[role] + '/24', 'dev', 'eth0')
    for device in ('lo', 'eth0'):
        command('ip', '-n', role, 'link', 'set', device, 'up')
    rootfs = folder / 'rootfs'
    rootfs.mkdir()
    command('ctr', 'images', 'mount', '--rw', image, rootfs)
    (rootfs / 'work').mkdir(exist_ok=True)
    command('runc', 'spec', cwd=folder)
    config = folder / 'config.json'
    spec = json.loads(config.read_text())
    spec['root']['readonly'] = True
    env = ['PATH=/opt/java/openjdk/bin:/opt/java/bin:' + PATH, 'HOME=/work', 'LANG=C.UTF-8', 'TMPDIR=/tmp']
    if role in ('server1', 'server2'):
        env.extend(['MINECRAFT_DB_URL=jdbc:mariadb://' + ADDRESSES['database'] + '/' + role, 'MINECRAFT_DB_USER=test', 'MINECRAFT_DB_PASSWORD=test-ephemeral'])
    spec['process'].update(terminal=False, args=['/bin/sh', '-c', 'exec sleep 1800'], cwd='/work', env=env, user={'uid': uid, 'gid': uid}, capabilities={}, noNewPrivileges=True)
    spec['hostname'] = role
    for ns in spec['linux']['namespaces']:
        if ns['type'] == 'network':
            ns['path'] = '/run/netns/' + role
    spec['linux']['resources'].update(cpu={'quota': 100000, 'period': 100000}, memory={'limit': memory << 30, 'swap': memory << 30}, pids={'limit': 1024})
    for destination, source in [('/work', work), ('/tmp', work / 'tmp')]:
        spec['mounts'].append({'destination': destination, 'type': 'bind', 'source': str(source), 'options': ['bind', 'rw', 'nosuid', 'nodev']})
    config.write_text(json.dumps(spec))
    command('runc', 'run', '-d', role, cwd=folder)


######################################################################################################################################################
# execute 関数
# コンテナの権限と名前空間を維持して操作する。
######################################################################################################################################################
def execute(role, *args, data=b'', detach=False):
    return command('runc', 'exec', *(['-d'] if detach else []), role, *args, data=data, timeout=150)


######################################################################################################################################################
# prepare 関数
# 試験用DBと事前照合済みの接続部品を外部通信なしで初期化する。
######################################################################################################################################################
def prepare(plan):
    execute('database', 'mariadb-install-db', '--datadir=/work/db', '--auth-root-authentication-method=normal')
    execute('database', 'mariadbd', '--datadir=/work/db', '--pid-file=/work/db.pid', '--socket=/work/db.sock', '--bind-address=0.0.0.0', detach=True)
    for _ in range(90):
        try:
            execute('database', 'mariadb-admin', '--socket=/work/db.sock', '-uroot', 'ping')
            break
        except subprocess.CalledProcessError:
            time.sleep(1)
    sql = "ALTER USER 'root'@'localhost' IDENTIFIED BY 'test-ephemeral'; CREATE USER 'test'@'%' IDENTIFIED BY 'test-ephemeral';"
    for name in ('server1', 'server2', 'permissions'):
        sql += f"CREATE DATABASE {name}; GRANT ALL ON {name}.* TO 'test'@'%';"
    execute('database', 'mariadb', '--socket=/work/db.sock', '-uroot', data=sql.encode())
    for role in JAVA:
        execute(role, 'java', '--class-path', '/work/lib/*', '/work/ConfirmationClient.java', data=b'{"selftest":true}')
    execute('bedrock-client', 'npm', 'ci', '--offline', '--ignore-scripts', '--no-fund', '--no-audit', '--cache', '/work/cache')
    verify()
    for role in GAMES:
        execute(role, 'mkfifo', '/work/console')
        execute(role, 'sh', '-c', 'exec 3<>console; exec java -Xmx2G -jar "$1" nogui <&3 >server.log 2>&1', 'trial', plan['main'][role], detach=True)
    for _ in range(180):
        try:
            for role in GAMES:
                execute(role, 'grep', '-Eq', r'Done \(|Listening on', 'server.log')
            return
        except subprocess.CalledProcessError:
            time.sleep(1)
    raise TimeoutError('launch')


######################################################################################################################################################
# action 関数
# 通信相手に任意コマンドの実行や本番のファイル読出しを許さない。
######################################################################################################################################################
def action(op, role, data):
    if op == 'verify':
        return verify()
    if role not in ROLES:
        raise ValueError('role')
    if op == 'console' and role in GAMES:
        execute(role, 'sh', '-c', 'cat >console', data=(data + '\n').encode())
    elif op == 'read' and role not in GAMES:
        raw = execute(role, 'sh', '-c', 'if test -f client-state.json; then head -c 16385 client-state.json; fi')
        if len(raw) > 16384:
            raise ValueError('state')
        return json.loads(raw or b'{}')
    elif op in ('request', 'command'):
        path = 'request.json' if op == 'request' else 'client-command.json'
        execute(role, 'sh', '-c', 'cat >.new && mv .new "$1"', 'trial', path, data=json.dumps(data).encode())
    elif op == 'start':
        execute(role, 'rm', '-f', 'client-state.json', 'client-command.json')
        app = 'node isolated.js' if role == 'bedrock-client' else 'java --class-path "/work/lib/*" /work/ConfirmationClient.java'
        execute(role, 'sh', '-c', 'echo $$ >client.pid; exec ' + app + ' <request.json >client.log 2>&1', detach=True)
    elif op == 'stop':
        execute(role, 'sh', '-c', 'pid=$(cat client.pid); test "$pid" -gt 1 && kill "$pid"')
    else:
        raise ValueError('operation')
    return True


######################################################################################################################################################
# fingerprint 関数
# 版と媒体内の全入力を送受の両側で照合する。
######################################################################################################################################################
def fingerprint(folder, plan):
    stamp = hashlib.sha256(json.dumps({key: value for key, value in plan.items() if key != 'identity'}, sort_keys=True).encode())
    for path in sorted(folder.rglob('*')):
        if path.is_file() and path != folder / 'plan.json':
            with path.open('rb') as stream:
                stamp.update(path.relative_to(folder).as_posix().encode() + hashlib.file_digest(stream, 'sha256').digest())
    return stamp.hexdigest()


######################################################################################################################################################
# check_oom 関数
# 試験機は毎回新しく起動するため起動後の強制終了を一件でも検出したら失敗を返す。
######################################################################################################################################################
def check_oom(serial):
    lines = Path('/proc/vmstat').read_text().splitlines()
    if next(int(row.split()[1]) for row in lines if row.startswith('oom_kill ')):
        serial.write(b'{"error":"oom"}\n')
        raise ValueError('oom')


######################################################################################################################################################
# main 関数
# 起動ごとに異なる識別子と要求番号で応答を結ぶ。
######################################################################################################################################################
def main():
    import tty
    os.environ['PATH'] = PATH
    ROOT.mkdir()
    plan = json.loads((MEDIA / 'plan.json').read_text())
    with open('/dev/ttyS1', 'r+b', buffering=0) as serial:
        tty.setraw(serial.fileno())
        signal.signal(signal.SIGALRM, lambda number, frame: check_oom(serial))
        signal.setitimer(signal.ITIMER_REAL, 1, 1)
        if plan['identity'][2] != fingerprint(MEDIA, plan):
            raise ValueError('media')
        identity = [*plan['identity'], BOOT.read_text().strip()]
        runtime(plan)
        available = next(int(row.split()[1]) * 1024 for row in Path('/proc/meminfo').read_text().splitlines() if row.startswith('MemAvailable:'))
        if available < (sum(pair[0] for pair in LIMITS.values()) << 30) + ((26 << 30) + 9) // 10:
            raise ValueError('guest memory')
        if shutil.disk_usage(ROOT).free < sum(pair[1] for pair in LIMITS.values()) << 30:
            raise ValueError('guest disk')
        for role in ROLES:
            container(role, plan['mounted'][role])
        verify()
        prepare(plan)
        serial.write(json.dumps([identity, 0, True]).encode() + b'\n')
        for sequence in range(1, 2001):
            expected, index, nonce, op, role, data = json.loads(serial.readline(32768))
            if expected != identity or index != sequence:
                raise ValueError('sequence')
            result = action(op, role, data)
            check_oom(serial)
            serial.write(json.dumps([identity, sequence, nonce, result]).encode() + b'\n')


if __name__ == '__main__':
    main()
