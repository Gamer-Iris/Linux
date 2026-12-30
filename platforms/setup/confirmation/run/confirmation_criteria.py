######################################################################################################################################################
# ファイル   : confirmation_criteria.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import re
from confirmation.run.confirmation_records import HOSTS, WORKERS, encoded

NODES = ['pve-01', 'pve-02', 'pve-03']
TARGETS = {
    'K06-01': 'calico', 'K06-03': 'allocation', 'K07-01': 'hosts', 'K07-02': 'join', 'K07-03': 'readyz',
    'S02-06': 'boundary', 'S08-01': 'forward', 'S08-02': 'placement', 'S08-04': 'proxy',
    'S08-05': 'admission', 'S08-06': 'snat',
    'H07-01': 'onboot', 'H07-03': 'start-once', 'H08-01': 'capacity', 'H08-03': 'transfer',
    'H08-04': 'power', 'H08-05': 'return', 'R07-01': 'exclusive', 'R09-01': 'isolate',
    'R09-02': 'reconnect', 'R09-03': 'emergency', 'B09-01': 'degraded', 'B09-02': 'six-hours',
    'R08-01': 'unseal', 'R08-03': 'isolated-os', 'R08-04': 'adopt', 'R04-03': 'rebuild', 'R04-04': 'import'
}

# ここに列挙する値は必須の観測値。省略された項目は一致とみなさない。
EXPECTED = {
    'H07-01': dict(onboot=1, starts=1, matched=1, start_units=[], allowed=[101, 201, 301]),
    'H07-03': dict(ready=3, onboot=1, retries=0),
    'H08-01': dict(swap=0),
    'H08-03': dict(ha=False, old_writers=0, moves=1, definitions=1, qemu=1, writers=1, addresses=1, ready=3, public=0, mismatches=[], api=200, etcd=True),
    'H08-04': dict(boot_changed=True, old_permits=0, duplicate_tasks=0, qemu=1, writers=1, old_definitions=0),
    'H08-05': dict(owners=['pve-01'], onboot=1, ready=3, api=200, health=0, degraded_timers=0, full=1, verified=1, audit=True, timers=True, public=0),
    'R07-01': dict(sequence_ok=True, success_updates=0, running904=0, auto_start=0),
    'R09-01': dict(link_down=[201, 301, 101], identity_errors=[], block_before=True, production=0, revoked=True, permits=0, retries=0, protected_changes=0),
    'R09-02': dict(reason='mistake', order=[101, 201, 301], nic_changes=[], onboot=1, ready=3, backup=True, data=True, game_open=0, tunnel=[0, 0, 0], permits=0),
    'R09-03': dict(ordinary_closures=2, on_time=True, guards=True, tunnel=True, external=True),
    'B09-01': dict(schedule='04:00 Asia/Tokyo', encrypted=True, artifacts=['database', 'pvc', 'etcd', 'encryption', 'settings', 'state', 'sealed', '101'], groups=['database', 'minecraft'], missing=['pve-01'], omitted=[], vms=[], verified=['database', 'pvc', 'etcd'], ordinary_markers=0, deleted=0, resumed=True, sync=True),
    'B09-02': dict(servers=['server1', 'server2'], readback=2, save_on=2, notice='delivered', missing=['pve-01'], overwritten=0, db_sources=0),
    'R08-01': dict(transport='smb', input='console', read_only=True, exit_code=0, swap=0, leaked=0, credentials_left=0),
    'R08-03': dict(differences=[], old_watches=0, api=200, secret=True, sealed=True, controllers=0, csi=0, cephfs=True, mappings_missing=[]),
    'R08-04': dict(db=True, sources=1, differences=[], order=['api', 'node-csi', 'database', 'apps', 'sync'], onboot=1, permits=0, old_disk_deletes=0),
    'R04-03': dict(replaced=[], missing=[], db_differences=[], pvc_differences=[], current_auth=True, old_auth=False, ready=3, backup=True, public=0, original_changes=0, foreign_deletes=0),
    'R04-04': dict(replaced=[], db_differences=[], pvc_differences=[], original_changes=0, residual=0, foreign_deletes=0),
    'S08-01': dict(output_changes=0, controller_changes=0, ipv6_changes=0, extra_ssh=0, stale=0, guard_differences=[], ufw_differences=[]),
    'S08-05': dict(accepted=['deployment', 'probe'], rejected=['create', 'update', 'exec', 'fixed-ip', 'spoof', 'namespace'], assigned=0, binding='Deny', unexpected_permissions=[], probe_tokens=0),
    'S08-02': dict(old_addresses=0, unready=0, boundary=True),
    'S08-06': dict(tunnel=0, remaining=0, boundary=True, credentials_sent=0, old_addresses=0),
    'S02-06': dict(remaining=0),
    'S08-04': dict(route_changes=[]),
    'K07-01': dict(conflict_writes=0, other_changes=0, dns_queries=0),
    'K07-02': dict(ready=3, endpoint='k8s-api.internal:6443', config_errors=[], service_tls=True),
    'K07-03': dict(ready=3, endpoint='k8s-api.internal:6443', config_errors=[], service_tls=True, cold_dns_queries=0),
    'K06-01': dict(changed_on_reapply=0, events=['established', 'created', 'reread', 'calico', 'reapplied']),
    'K06-03': dict(allocation=True, outside_normal=[], unexpected=[], missing=[])
}


######################################################################################################################################################
# capacity 関数
# 実測した余力で両候補を再計算し、未測定の候補は採用しない。
######################################################################################################################################################
def capacity(rows):
    scores = {}
    for name in NODES[1:]:
        row = rows.get(name)
        if not row:
            continue
        fields = ('total', 'worker', 'extra_ram', 'peak', 'free', 'extra', 'cores', 'busy', 'extra_cpu', 'read_ms', 'write_ms')
        if any(type(row[k]) not in (int, float) or row[k] < 0 for k in fields):
            return False
        memory = min(row['total'] * .9 - row['worker'] - row['extra_ram'] - row['peak'], row['free'] - row['extra_ram'] - row['extra'] - row['total'] * .1)
        cpu = row['cores'] * .9 - row['busy'] - row['extra_cpu']
        if min(memory, cpu) >= 0 and max(row['read_ms'], row['write_ms']) <= 5000:
            scores[name] = min(memory / row['total'], cpu / row['cores'])
    return max(scores, key=scores.get) if scores else None


######################################################################################################################################################
# ordered 関数
# 作業側から受け取る時刻は正の秒数で、同時刻や逆順を成功にしない。
######################################################################################################################################################
def ordered(row, fields):
    values = [row[key] for key in fields]
    return all(type(value) in (int, float) and value > 0 for value in values) and all(a < b for a, b in zip(values, values[1:]))


######################################################################################################################################################
# evaluate 関数
# 所有者・配置・順序・測定値を項目ごとに検証する。
######################################################################################################################################################
def evaluate(number, facts, settings):
    expected = EXPECTED[number]
    if number == 'S02-06' and facts.get('violation') is True:
        return False
    if number == 'K06-03' and facts.get('missing'):
        expected = {key: value for key, value in expected.items() if key != 'missing'}
    if any(facts.get(key) is not None and encoded(facts[key]) != encoded(value) for key, value in expected.items()):
        return False
    if number == 'R08-03' and facts.get('revision') is not None and facts.get('prior_max') is not None:
        if facts['revision'] - facts['prior_max'] < 1000000000:
            return False
    if number in ('H08-03', 'H08-04') and facts.get('owners') and len(facts['owners']) > 1:
        return False
    if number == 'R08-01':
        for key in ('length', 'sha256'):
            if facts.get(key) is not None and facts.get('expected_' + key) is not None and facts[key] != facts['expected_' + key]:
                return False
    if number.startswith('R04') and facts.get('source') and facts.get('verified_source') and facts['source'] != facts['verified_source']:
        return False
    if number == 'H07-03':
        for name, owner in zip(HOSTS, NODES):
            row = facts.get('hosts', {}).get(name, {})
            if row.get('owner', owner) != owner or row.get('qemu', 1) != 1 or len(row.get('tasks', [])) > 1:
                return False
    if number.startswith(('K', 'S')):
        from confirmation.run.confirmation_infrastructure import compare
        try:
            result = compare(settings, number, facts)
        except (KeyError, TypeError, IndexError):
            return None
        if number == 'K07-01' and result and facts.get('initial_complete') is False:
            return None
        if result is not True:
            return result
    if number == 'K06-03' and facts.get('missing'):
        return None
    if any(facts.get(key) is None for key in expected):
        return None
    if number == 'H07-03' and not all(name in facts.get('hosts', {}) for name in HOSTS):
        return None
    if number == 'H07-03':
        tasks = []
        notices = set()
        intervals = []
        for name, owner in zip(HOSTS, NODES):
            row = facts['hosts'][name]
            if row['owner'] != owner or row['qemu'] != 1 or len(row['tasks']) != 1 or not ordered(row, ('notice', 'start', 'recovered', 'healthy')):
                return False
            if not row['notice_id'] or row['notice_id'] in notices:
                return False
            intervals.append((row['notice'], row['healthy']))
            notices.add(row['notice_id'])
            tasks.extend(row['tasks'])
        intervals.sort()
        return len(set(tasks)) == 3 and all(tasks) and all(a[1] < b[0] for a, b in zip(intervals, intervals[1:]))
    if number == 'H08-01':
        if set(facts.get('candidates', {})) != set(NODES[1:]) or not facts.get('selected'):
            return None
        selected = capacity(facts['candidates'])
        return selected is not None and selected == facts['selected']
    if number in ('H08-03', 'H08-04'):
        if not facts.get('owners') or not facts.get('selected'):
            return None
        return facts['owners'] in (['pve-02'], ['pve-03']) and facts['owners'] == [facts['selected']]
    if number in ('R04-03', 'R04-04', 'B09-01', 'R08-03'):
        if facts.get('claims') is None or facts.get('verified_claims') is None:
            return None
        if not isinstance(facts['claims'], list) or not isinstance(facts['verified_claims'], list) or not all(isinstance(key, str) and key for key in facts['claims']) or not facts['claims'] or sorted(facts['claims']) != sorted(facts['verified_claims']) or len(set(facts['claims'])) != len(facts['claims']):
            return False
    if number.startswith('R04'):
        return bool(facts['old_uid']) and facts['old_uid'] != facts['new_uid'] and facts['source'] == facts['verified_source'] and bool(facts['source'])
    if number == 'R08-01':
        return type(facts['length']) is int and facts['length'] > 0 and facts['length'] == facts['expected_length'] and bool(re.fullmatch('[a-f0-9]{64}', facts['sha256'])) and facts['sha256'] == facts['expected_sha256']
    if number == 'R08-03':
        return facts['prior_max'] > 0 and facts['revision'] - facts['prior_max'] >= 1000000000
    return True
