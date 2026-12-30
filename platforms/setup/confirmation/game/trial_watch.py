######################################################################################################################################################
# ファイル   : trial_watch.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""試験機から独立して本番の負荷を測り、実行ごとの最大値を残す。"""
import contextlib
import json
import math
import os
import queue
import signal
import shlex
import subprocess
import threading
import time

from confirmation.game.confirmation_game_status import java_status
from security.ssh_keys import SetupError

# 週次85分から従来の上限58分を控除。暫定の遅延上限は10秒周期の1/5、1/10、1/100。
# 作成時の短い遅れを許し、欠測は遅延より早く止める。
LIMIT = {
    'seconds': 27 * 60, 'period': 10, 'timeout': 8, 'slow': 3, 'missing': 2,
    'api_ms': 2000, 'game_ms': 1000, 'osd_ms': 100, 'free_pct': 10
}
VM = ('ubuntu-101', 'ubuntu-201', 'ubuntu-301')
HOST = 'pve-01'
READ = """
import json,socket
from pathlib import Path
mem = {line.split(':')[0]: int(line.split()[1]) for line in Path('/proc/meminfo').read_text().splitlines()}
oom = next(int(line.split()[1]) for line in Path('/proc/vmstat').read_text().splitlines() if line.startswith('oom_kill '))
cpu = float(Path('/proc/pressure/cpu').read_text().split()[1].split('=')[1])
print(json.dumps([socket.gethostname().split('.')[0], mem['MemTotal'], mem['MemAvailable'], oom, cpu]))
"""
PVE = """
python3 - <<'METRICS'
""" + READ + """
import subprocess
for args in (['health'], ['osd', 'perf']):
    try:
        result = subprocess.run(['ceph', *args, '-f', 'json'], stdout=subprocess.PIPE, timeout=3, check=True)
        print(json.dumps(json.loads(result.stdout)))
    except (OSError, ValueError, subprocess.SubprocessError):
        print('{}')
METRICS
"""


######################################################################################################################################################
# machine 関数
# 3台と物理機の空き、CPU待ち、起動以降のOOM回数を読む。
######################################################################################################################################################
def machine(remote, name):
    start = time.monotonic()
    if name == HOST:
        lines = remote.run(HOST, PVE, read_only=True, timeout=LIMIT['timeout']).stdout.splitlines()
    else:
        args = ['python3', '-c', READ] if name == VM[0] else remote.base(name) + ['python3 -c ' + shlex.quote(READ)]
        lines = subprocess.run(args, capture_output=True, check=True, timeout=LIMIT['timeout']).stdout.splitlines()
    actual, total, free, oom, pressure = json.loads(lines[0])
    if actual != name or not 0 <= free <= total or not total or type(oom) is not int or oom < 0 or not 0 <= pressure <= 100:
        raise ValueError('machine')
    result = {
        name + '.cpu_wait_pct': pressure, name + '.memory_pct': 100 * (total - free) / total,
        name + '.probe_ms': (time.monotonic() - start) * 1000, name + '.oom': oom
    }
    if name == HOST:
        if free * 100 < total * LIMIT['free_pct']:
            result['fatal'] = f"pve-01の空きメモリが{LIMIT['free_pct']}%未満"
        try:
            status = json.loads(lines[1])['status']
            if status not in ('HEALTH_OK', 'HEALTH_WARN', 'HEALTH_ERR'):
                raise ValueError('health')
            if status != 'HEALTH_OK':
                result['fatal'] = 'Ceph異常'
            rows = json.loads(lines[2])['osd_perf_infos']
            values = [row['perf_stats'][key] for row in rows for key in ('apply_latency_ms', 'commit_latency_ms')]
            if values and all(math.isfinite(v) and v >= 0 for v in values):
                result['osd_ms'] = max(values)
        except (ValueError, TypeError, IndexError, KeyError):
            result.pop('osd_ms', None)
    return result


######################################################################################################################################################
# request 関数
# 有効な応答だけを遅延として計上する。
######################################################################################################################################################
def request(settings, name):
    start = time.monotonic()
    if name == 'api_ms':
        result = subprocess.run(['kubectl', 'get', '--raw=/readyz'], capture_output=True, timeout=LIMIT['timeout'], check=True)
        valid = result.stdout.strip() == b'ok'
    else:
        valid = java_status(settings['network']['service_ips']['minecraft_proxy'], 25565, 777, timeout=LIMIT['timeout'])
    if not valid:
        raise ValueError('probe')
    return {name: (time.monotonic() - start) * 1000}


######################################################################################################################################################
# probe 関数
# 個別の失敗で他の監視結果を失わない。
######################################################################################################################################################
def probe(output, name, settings, remote):
    try:
        result = request(settings, name) if name in ('api_ms', 'game_ms') else machine(remote, name)
    except Exception:
        result = {}
    output.put(result)


######################################################################################################################################################
# sample 関数
# 同じ周期で取得し、遅れた応答を次の測定に混ぜない。
######################################################################################################################################################
def sample(settings, remote, previous):
    output = queue.Queue()
    deadline = time.monotonic() + LIMIT['timeout']
    names = (HOST, *VM, 'api_ms', 'game_ms')
    for name in names:
        threading.Thread(target=probe, args=(output, name, settings, remote), daemon=True).start()
    values = {}
    for _ in names:
        try:
            part = output.get(timeout=max(0, deadline - time.monotonic()))
            values.update(part)
            if 'fatal' in part or any(key.endswith('.oom') and value > previous.get(key, value) for key, value in part.items()):
                break
        except queue.Empty:
            break
    return values


######################################################################################################################################################
# Monitorクラス
# 指標別の連続超過と全体の連続欠測を分けて数える。
######################################################################################################################################################
class Monitor:
    ##################################################################################################################################################
    # __init__メソッド
    # 試験開始前の強制終了は数えない。
    ##################################################################################################################################################
    def __init__(self, peaks):
        self.peaks = peaks
        self.previous = {}
        self.samples = []
        self.missing = 0
        self.slow = {name: 0 for name in ('api_ms', 'game_ms', 'osd_ms')}

    ##################################################################################################################################################
    # updateメソッド
    # 危険な値を欠測より先に扱い、中断した回の最大値も残す。
    ##################################################################################################################################################
    def update(self, values):
        fatal = values.get('fatal')
        for key, value in values.items():
            if key == 'fatal':
                continue
            if key.endswith('.oom'):
                old = self.previous.get(key, value)
                self.previous[key] = value
                if value > old:
                    fatal = key.split('.')[0] + 'でOOMを検出'
                value = max(0, value - old)
            self.peaks[key] = max(self.peaks.get(key, 0), round(value, 3))
        if fatal:
            return fatal
        self.samples.append({key: value for key, value in values.items() if not key.endswith('.oom')})
        missing = any(name + '.oom' not in values for name in (*VM, HOST))
        for key in self.slow:
            if key not in values:
                missing = True
            self.slow[key] = self.slow[key] + 1 if values.get(key, 0) > LIMIT[key] else 0
            if self.slow[key] >= LIMIT['slow']:
                return key + 'の連続超過'
        self.missing = self.missing + 1 if missing else 0
        if self.missing >= LIMIT['missing']:
            return '監視不能'
        return None


######################################################################################################################################################
# guard 関数
# 監視開始前に基準を取り、処理中の中断は主スレッドへ伝える。
######################################################################################################################################################
@contextlib.contextmanager
def guard(settings, remote, peaks):
    monitor = Monitor(peaks)
    started = time.monotonic()
    deadline = started + LIMIT['seconds']
    reason = monitor.update(sample(settings, remote, monitor.previous))
    if monitor.missing and not reason:
        time.sleep(max(0, started + LIMIT['period'] - time.monotonic()))
        started = time.monotonic()
        reason = monitor.update(sample(settings, remote, monitor.previous))
    if reason:
        raise SetupError('隔離試験の中断 ' + reason)
    baseline = list(monitor.samples[-1:])
    for index in range(1, 6):
        time.sleep(max(0, started + index * LIMIT['period'] - time.monotonic()))
        reason = monitor.update(sample(settings, remote, monitor.previous))
        if reason:
            raise SetupError('隔離前の測定中断 ' + reason)
        baseline.append(monitor.samples[-1])
    monitor.samples.clear()
    started = time.monotonic()
    done = threading.Event()

    ##################################################################################################################################################
    # interrupt 関数
    # シリアルやSSHの応答待ちも中断する。
    ##################################################################################################################################################
    def interrupt(number, frame):
        raise SetupError('隔離試験の中断 ' + reason)

    ##################################################################################################################################################
    # watch 関数
    # 測定時間を周期に含め、期限を超えて試験を継続しない。
    ##################################################################################################################################################
    def watch():
        nonlocal reason
        tick = started + LIMIT['period']
        try:
            while not done.wait(max(0, min(deadline, tick) - time.monotonic())):
                if time.monotonic() >= deadline:
                    reason = '期限超過'
                    break
                reason = monitor.update(sample(settings, remote, monitor.previous))
                if reason:
                    break
                tick += LIMIT['period']
        except Exception:
            reason = '監視処理の異常'
        if reason and not done.is_set():
            os.kill(os.getpid(), signal.SIGUSR1)
    previous = signal.signal(signal.SIGUSR1, interrupt)
    worker = threading.Thread(target=watch, daemon=True)
    try:
        worker.start()
        yield
    finally:
        done.set()
        worker.join()
        peaks['p95'] = percentiles(baseline, monitor.samples)
        signal.signal(signal.SIGUSR1, previous)
    if reason or time.monotonic() >= deadline:
        raise SetupError('隔離試験の中断 ' + (reason or '期限超過'))


######################################################################################################################################################
# percentiles 関数
# 直前1分と実行中の1分窓で95パーセンタイルを比較し、上限と比を残す。
######################################################################################################################################################
def percentiles(baseline, samples):
    keys = ['api_ms', 'game_ms', 'osd_ms'] + [host + suffix for host in (*VM, HOST) for suffix in ('.cpu_wait_pct', '.memory_pct', '.probe_ms')]
    if len(baseline) != 6 or len(samples) < 6:
        return None
    result = {}
    for key in keys:
        values = [row.get(key) for row in baseline + samples]
        if any(type(v) not in (float, int) or not math.isfinite(v) or v < 0 for v in values):
            return None
        reference = sorted(values[:6])[math.ceil(6 * .95) - 1]
        series = values[6:]
        windows = [sorted(series[i:i+6])[math.ceil(6 * .95) - 1] for i in range(len(series)-5)]
        result[key] = dict(baseline=reference, peak=max(windows), ratio=max(windows)/reference if reference else None, windows=len(windows))
    return result
