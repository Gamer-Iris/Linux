######################################################################################################################################################
# ファイル   : confirmation_capture.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""作業の観測に失敗しても復旧や停止を妨げない。"""
import json
import secrets
import time

from confirmation.run import confirmation_records as records
from maintenance import recurring


######################################################################################################################################################
# start 関数
# 作業開始時に対象と世代を固定する。
######################################################################################################################################################
def start(settings, state, event, generation=None, run=None):
    try:
        run = run or secrets.token_hex(16)
        generation = generation or (state / 'cluster-uid').read_text().strip()
        if event in recurring.EVENTS:
            return recurring.begin(settings, state, event, run, generation)
        return records.begin(settings, state, event, run, generation)
    except Exception:
        return None


######################################################################################################################################################
# observe 関数
# 実測の失敗を操作の成否と分ける。
######################################################################################################################################################
def observe(function, *args):
    try:
        return function(*args)
    except Exception:
        print('作業の実測値を取得できません。確認試験では未確認です', flush=True)
        return None


######################################################################################################################################################
# finish 関数
# 開始記録のない結果や別の操作の値を採用しない。
######################################################################################################################################################
def finish(settings, state, ticket, facts):
    if ticket:
        save = recurring.finish if 'anchors' in ticket else records.finish
        return observe(save, settings, state, ticket, facts)


######################################################################################################################################################
# ingest 関数
# 所有機で保護された最新の記録だけを一度取り込む。
######################################################################################################################################################
def ingest(settings, state, node, rows):
    from confirmation.run.confirmation_criteria import NODES
    permitted = {
        'H07-03': NODES[:1], 'H08-01': NODES[1:2], 'H08-03': NODES[1:2], 'H08-04': NODES[:1], 'H08-05': NODES[1:2],
        'R07-01': NODES, 'R08-01': NODES[:1], 'R08-03': NODES[:1], 'R08-04': NODES[:1], 'R09-01': NODES, 'R09-02': NODES[1:2]
    }
    folder, key = records.storage(state, True)
    uid = (state / 'cluster-uid').read_text().strip()
    for row in rows:
        number = row['number']
        if number == 'R07-01' and not row['facts'].get('marked_at'):
            continue
        if node not in permitted.get(number, ()) or row['machine'] != node or row.get('uid') not in ('', uid):
            continue
        if number.startswith('R08-') and row['uid'] != uid:
            continue
        stamp = row['at']
        if not time.time() - records.TTL <= stamp <= time.time():
            continue
        name = number + '.receipt'
        if (folder / name).exists() and records.load(folder, key, name)['at'] >= stamp:
            continue
        ticket = start(settings, state, number, row['sequence'], row['sequence'])
        if ticket:
            facts = dict(row['facts'], measured_at=stamp, machine=node)
            if number in ('H08-03', 'R09-02') and (facts.get('moved_at') or facts.get('reconnect_at')):
                from apps import resource, kubectl
                from confirmation.recovery.confirmation_operations import web_closure
                from confirmation.run.confirmation_collect import game_closed
                nodes = observe(resource, 'nodes')
                if nodes:
                    facts['ready'] = sum(any(c['type'] == 'Ready' and c['status'] == 'True' for c in row['status']['conditions']) for row in nodes['items'])
                web = observe(web_closure, state)
                game = observe(game_closed, settings)
                if number == 'R09-02':
                    if web:
                        facts['permits'] = int(not web['permit'])
                        facts['tunnel'] = [int(not web[k]) for k in ('git', 'argo', 'tunnel')]
                    if game is not None:
                        facts['game_open'] = int(not game)
                else:
                    if web and game is not None:
                        facts['public'] = int(not game) + sum(not ok for ok in web.values())
                    response = observe(kubectl, 'get', '--raw=/readyz?verbose')
                    if response and response.stdout:
                        facts['api'] = 200 if response.returncode == 0 else None
                        if b']etcd ' in response.stdout:
                            facts['etcd'] = b'[+]etcd ok' in response.stdout
            if number == 'H08-03' and facts.get('task_id'):
                facts['addresses'] = observe(neighbours, settings)
            records.finish(settings, state, ticket, facts)
            records.save(folder, key, name, dict(at=stamp, sequence=row['sequence']))


######################################################################################################################################################
# boot_policy 関数
# 3台の起動設定と復旧用の登録サービスを読み戻す。
######################################################################################################################################################
def boot_policy(settings, state, remote, event='onboot'):
    ticket = start(settings, state, event)
    script = '''python3 -I -B - <<'PY'
import json
from pathlib import Path
import subprocess
plan = json.loads(Path('/var/lib/linux-setup/recovery.json').read_text())
rows = []
for line in subprocess.check_output(['systemctl', 'list-unit-files', '--no-legend'], text=True).splitlines():
    unit = line.split()[0]
    if unit.startswith('linux-') and unit.endswith('.service'):
        text = subprocess.check_output(['systemctl', 'cat', unit], text=True)
        if 'controller-start' in text or 'qm start 101' in text:
            rows.append(unit)
report = dict(units=rows, allowed=sorted(map(int, plan['vms'])))
try:
    import sys
    import time
    sys.path.insert(0, '/var/lib/linux-setup')
    import controller_recovery as control
    if control.LOCAL == 'pve-01':
        tasks = control.history(control.LOCAL)
        starts = [row for row in tasks if row['type'] == 'qmstart' and str(row['id']) == '101' and time.time() - 86400 <= row['starttime'] <= time.time()]
        if starts:
            report['starts'] = len(starts)
        if len(starts) == 1:
            task = starts[0]
            approved = False
            for path in control.incident.STATE.glob('start-*'):
                row = json.loads(path.read_bytes())
                if row['owner'] == plan['owner'] and row.get('upid') == task['upid'] and row['node'] == control.LOCAL:
                    approved = row.get('approved') in ('START', 'RETRY') and row.get('stage') == 'started'
            log = subprocess.check_output(['journalctl', '-b', '-u', 'pve-guests.service', '-o', 'json', '--no-pager'])
            boot = any('Starting VM 101' in row['MESSAGE'] and abs(int(row['__REALTIME_TIMESTAMP']) / 1000000 - task['starttime']) <= 10 for row in map(json.loads, log.splitlines()))
            if approved or boot or task.get('status') != 'OK':
                report['matched'] = int(task.get('status') == 'OK' and (approved or boot))
except (ImportError, OSError, ValueError, KeyError, subprocess.SubprocessError):
    pass
print(json.dumps(report))
PY
'''
    units = []
    allowed = []
    history = {}
    for name in ('pve-01', 'pve-02', 'pve-03'):
        row = json.loads(remote.run(name, script, read_only=True, timeout=20).stdout)
        if name == 'pve-01':
            history = {key: row[key] for key in ('starts', 'matched') if key in row}
        units.extend(row['units'])
        allowed.append(row['allowed'])
    current = remote.run('pve-01', 'pvesh get /nodes/pve-01/qemu/101/config --output-format json\n', read_only=True)
    facts = dict(history, onboot=json.loads(current.stdout).get('onboot'), start_units=units, allowed=allowed[0] if allowed.count(allowed[0]) == 3 else [])
    finish(settings, state, ticket, {'H07-01': facts})
    return facts['onboot']


######################################################################################################################################################
# home_sample 関数
# 帰還後に取った全退避と同じ世代の復元検査を照合する。
######################################################################################################################################################
def home_sample(settings, state, healthy_at=None):
    from apps import resource
    from core.operations_runtime import Remote
    from confirmation.recovery.confirmation_operations import web_closure
    from confirmation.run.confirmation_criteria import TARGETS
    from maintenance.schedules import inspect_units
    number = 'H08-05'
    folder, key = records.storage(state)
    if not (folder / (number + '.receipt')).exists():
        return
    row = records.load(folder, key, number + '.json')
    anchor, facts = row['anchor'], row['facts']
    if facts['measured_at'] < time.time() - records.TTL or anchor['target'] != TARGETS[number] or records.read(settings, state, number, anchor) is True:
        return
    full = state / 'latest-full-backup'
    proof = state / 'restore-verified.json'
    if not full.is_file() or not proof.is_file() or not facts['measured_at'] < full.stat().st_mtime <= proof.stat().st_mtime:
        return
    remote = Remote(settings)
    audit = json.loads((state / 'security-health.json').read_text())
    if not proof.stat().st_mtime <= audit['checked_at'] <= time.time():
        return
    units = remote.run('ubuntu-101', 'systemctl list-timers --all --no-legend --plain linux-*.timer\n', read_only=True)
    address = 'https://k8s-api.internal:6443/readyz'
    script = "curl -q --silent --noproxy '*' --cacert /etc/kubernetes/pki/ca.crt --max-time 10 -o /dev/null -w '%{http_code}' " + address + '\n'
    response = remote.run('ubuntu-101', script, read_only=True, timeout=15)
    onboot = boot_policy(settings, state, remote, 'home')
    nodes = resource('nodes')['items']
    ready = [item for item in nodes if any(c['type'] == 'Ready' and c['status'] == 'True' for c in item['status']['conditions'])]
    run = full.read_text().strip()
    result = json.loads(proof.read_text())
    timers = inspect_units(settings, state)
    closures = web_closure(state)
    facts.update(
        onboot=onboot, ready=len(ready), full=int(bool(run)), timers=bool(timers) and all(timers.values()),
        health=0 if healthy_at and facts['measured_at'] < healthy_at <= time.time() else None,
        healthy_at=healthy_at, api=int(response.stdout.strip()), audit=not audit['active'],
        degraded_timers=sum(b'degraded' in line for line in units.stdout.splitlines()),
        verified=int(run == result['run'] and result['checked']['cluster_uid'] == anchor['cluster']),
        public=sum(value is not True for value in closures.values())
    )
    records.finish(settings, state, anchor, facts)


######################################################################################################################################################
# collect 関数
# 物理機に残った記録を固定した接続先から読み戻す。
######################################################################################################################################################
def collect(settings, state, reduced=False):
    from core.operations_runtime import Remote
    from maintenance.recovery_guest import displaced
    reduced = reduced or displaced()
    remote = Remote(settings)
    script = """python3 -I -B - <<'PY'
import json
from pathlib import Path
import socket
base = Path('/var/lib/linux-incident')
assert not base.is_symlink() and base.stat().st_uid == 0 and not base.stat().st_mode & 0o077
owner = Path('/var/lib/linux-setup/cluster-owner').read_text().strip()
rows = []
for path in base.glob('observation-*.json'):
    if path.is_symlink() or path.stat().st_uid or path.stat().st_mode & 0o077 or path.stat().st_size > 65536:
        continue
    row = json.loads(path.read_bytes())
    if owner and row.pop('owner') == owner and row['machine'] == socket.gethostname().split('.')[0]:
        rows.append(row)
print(json.dumps(rows))
PY
"""
    rows = []
    for node in ('pve-02', 'pve-03') if reduced else ('pve-01', 'pve-02', 'pve-03'):
        try:
            result = remote.run(node, script, read_only=True, timeout=20)
            rows.extend((node, row) for row in json.loads(result.stdout))
        except Exception:
            continue
    boot = state / 'confirmation-evidence/H07-01.json'
    if not reduced and (not boot.exists() or time.time() - boot.stat().st_mtime >= records.TTL):
        observe(boot_policy, settings, state, remote)
    if not reduced:
        observe(isolation, settings, state, remote, rows)
    for node, row in sorted(rows, key=lambda pair: pair[1]['at']):
        observe(ingest, settings, state, node, [row])


######################################################################################################################################################
# neighbours 関数
# 移設後の両機の近隣表と101の定義を照合する。
######################################################################################################################################################
def neighbours(settings):
    from core.operations_runtime import Remote
    remote = Remote(settings)
    script = '''python3 -I -B - <<'PY'
import json
from pathlib import Path
import subprocess
plan = json.loads(Path('/var/lib/linux-setup/recovery.json').read_text())
rows = json.loads(subprocess.check_output(['ip', '-j', 'neigh', 'show', 'to', plan['ip']]))
expected = plan['vms']['101']['net0'].split(',')[0].split('=')[1].lower()
values = {r['lladdr'].lower() for r in rows if r.get('lladdr') and r['dst'] == plan['ip']}
print(json.dumps(sorted(values) == [expected] if values else None))
PY
'''
    answers = [json.loads(remote.run(name, script, read_only=True, timeout=15).stdout) for name in ('pve-02', 'pve-03')]
    return 2 if False in answers else None if None in answers else 1


######################################################################################################################################################
# isolation 関数
# 稼働確認で取得した直前の状態と遮断後の状態を同じ実行に結び付ける。
######################################################################################################################################################
def isolation(settings, state, remote, rows):
    from confirmation.run.confirmation_records import HOSTS
    folder, key = records.storage(state, True)
    script = '''python3 -I -B - <<'PY'
import hashlib
import json
from pathlib import Path
nodes = Path('/etc/pve/nodes')
checks = []
for vm in (401, 501):
    path, = nodes.glob('*/qemu-server/' + str(vm) + '.conf')
    checks.append(hashlib.sha256(path.read_bytes()).hexdigest())
print(json.dumps(dict(checks=checks, trial=len(list(nodes.glob('*/qemu-server/904.conf'))))))
PY
'''
    sample = json.loads(remote.run('pve-01', script, read_only=True, timeout=15).stdout)
    command = "test -d /etc/linux-node-guard || exit 1\nif test -e /etc/linux-node-guard/production.json; then echo 1; else echo 0; fi\n"
    sample['permits'] = [int(remote.run(name, command, read_only=True, timeout=10).stdout) for name in HOSTS]
    automatic = state / 'confirmation-automatic.json'
    sample['weekly'] = json.loads(automatic.read_bytes()).get('last_weekly') if automatic.is_file() else None
    sample['at'] = time.time()
    sample['cluster'] = (state / 'cluster-uid').read_text().strip()
    name = 'isolation.json'
    previous = records.load(folder, key, name) if (folder / name).is_file() else None
    records.save(folder, key, name, sample)
    for node, row in list(rows):
        if row['number'] != 'R09-01' or not previous or previous['cluster'] != sample['cluster']:
            continue
        facts = row['facts']
        if not sample['at'] - records.TTL <= previous['at'] <= facts['marked_at'] <= row['at'] <= sample['at']:
            continue
        facts.update(permits=sum(sample['permits']), permits_before=previous['permits'], protected_changes=int(previous['checks'] != sample['checks']))
        if facts.get('partial'):
            facts['permits'] = None if not facts['permits'] else facts['permits']
        order = [facts.get(k) for k in ('marked_at', 'first_cut', 'final_cut')]
        updates = int(previous['weekly'] != sample['weekly']) if previous['weekly'] and sample['weekly'] else None
        trial = previous['trial'] == 1
        if not trial and (folder / 'R07-01.json').is_file():
            proof = records.load(folder, key, 'R07-01.json')
            anchor = proof['anchor']
            if anchor == records.load(folder, key, 'R07-01.current') and all(anchor[k] == v for k, v in records.identity(settings, state, 'R07-01').items()):
                if previous['at'] <= anchor['started'] <= facts['marked_at'] <= proof['observed'] <= sample['at']:
                    trial = proof['facts'].get('reclaimed') is True and proof['facts'].get('pending') is False
        result = dict(
            marked_at=facts['marked_at'], success_updates=updates, auto_start=facts['auto_start'],
            sequence_ok=order[0] < order[1] < order[2] and facts['block_before'] if all(order) and not facts.get('partial') else None,
            running904=sample['trial'] + int((state / 'game-trial-cleanup.json').exists()) if trial or sample['trial'] else None
        )
        rows.append((node, dict(row, number='R07-01', facts=result)))


######################################################################################################################################################
# starts 関数
# 停止通知の後の機器別タスクと復帰を、各回の正常時刻で区切る。
######################################################################################################################################################
def starts(settings, state, healthy):
    from core.operations_runtime import Remote
    from confirmation.run.confirmation_criteria import NODES
    from maintenance import control_watch
    remote = Remote(settings)
    folder, key = records.storage(state)
    number = 'H07-03'
    saved = records.load(folder, key, number + '.json')
    anchor, facts = saved['anchor'], saved['facts']
    if not facts.get('task_id') or not anchor['started'] <= healthy <= anchor['started'] + records.TTL:
        return
    if any(records.identity(settings, state, number)[k] != anchor[k] for k in ('cluster', 'settings', 'catalog')):
        return
    hosts = facts.setdefault('hosts', {})
    for name, owner in zip(records.HOSTS, NODES):
        try:
            if name == records.HOSTS[0]:
                raw = remote.run(records.WORKERS[0], 'cat /var/lib/linux-control-watch/status.json\n', read_only=True, timeout=10).stdout
                watch = control_watch.decode(raw)['ping']
                alarm = watch['alarm']
                if not alarm['receipt'] or alarm['id'] != watch['recovery']['id']:
                    continue
                notice = alarm['delivered']
            else:
                alarm = records.load(folder, key, name + '.notice')
                if alarm['uid'] != anchor['cluster']:
                    continue
                notice = alarm['at']
            if not healthy - records.TTL <= notice < healthy:
                continue
            vm = name.split('-')[1]
            script = f'pvesh get /nodes/{owner}/tasks --source archive --vmid {vm} --limit 500 --output-format json\n'
            script += 'pvesh get /cluster/resources --type vm --output-format json\n'
            rows, machines = map(json.loads, remote.run(owner, script, read_only=True, timeout=15).stdout.splitlines())
            running = [r['node'] for r in machines if r['type'] == 'qemu' and str(r['vmid']) == vm and r['status'] == 'running']
            if name != records.HOSTS[0]:
                earlier = [r for r in rows if str(r['id']) == vm and r['type'] in ('qmstop', 'qmshutdown', 'qmstart') and r['starttime'] <= notice]
                stopped = max(earlier, key=lambda r: r['starttime'], default=None)
                if not stopped or stopped['type'] == 'qmstart' or stopped['status'] != 'OK' or not anchor['started'] <= stopped['endtime'] <= notice:
                    continue
            tasks = [r for r in rows if str(r['id']) == vm and r['type'] == 'qmstart' and notice < r['starttime'] <= healthy]
            if not tasks:
                continue
            task = min(tasks, key=lambda row: row['starttime'])
            if name == records.HOSTS[0] and (task['upid'] != facts['task_id'] or facts['approved_at'] < notice):
                facts['retries'] = 1
            current = hosts.get(name, {})
            if current.get('notice') == notice and len(tasks) == 1 and running == [owner]:
                continue
            hosts[name] = dict(
                owner=owner, qemu=int(task['status'] == 'OK' and running == [owner]), tasks=[row['upid'] for row in tasks],
                notice_id=name + '-' + str(notice), notice=notice, start=task['starttime'], recovered=task['endtime'], healthy=healthy
            )
        except Exception:
            continue
    if hosts:
        from apps import resource
        nodes = resource('nodes')['items']
        facts['ready'] = sum(any(c['type'] == 'Ready' and c['status'] == 'True' for c in node['status']['conditions']) for node in nodes)
        records.finish(settings, state, anchor, facts)
