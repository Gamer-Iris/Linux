######################################################################################################################################################
# ファイル   : ceph_safety.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""起動と復元で同じプール、旗、完全な写しを照合する。"""
import re
import sys

UNSAFE = {
    'MON_DISK_LOW', 'MON_DISK_CRIT', 'MON_NETSPLIT', 'OSD_UNREACHABLE', 'OSD_FULL', 'OSD_BACKFILLFULL',
    'OSD_NEARFULL', 'OSD_OUT_OF_ORDER_FULL', 'POOL_FULL', 'POOL_NEAR_FULL',
    'PG_AVAILABILITY', 'PG_DAMAGED', 'PG_RECOVERY_FULL', 'PG_BACKFILL_FULL', 'OBJECT_UNFOUND',
    'OSD_SCRUB_ERRORS', 'OSD_TOO_MANY_REPAIRS', 'SLOW_OPS', 'BLUEFS_LOW_SPACE', 'BLUESTORE_SLOW_OP_ALERT',
    'BLUESTORE_SPURIOUS_READ_ERRORS', 'BLOCK_DEVICE_STALLED_READ_ALERT', 'DB_DEVICE_STALLED_READ_ALERT',
    'WAL_DEVICE_STALLED_READ_ALERT', 'MDS_SLOW_REQUEST', 'MDS_SLOW_METADATA_IO', 'MDS_DAMAGE', 'MDS_ALL_DOWN',
    'MDS_HEALTH_READ_ONLY', 'FS_DEGRADED', 'FS_WITH_FAILED_MDS', 'FS_WITH_DAMAGED_MDS', 'FS_WITHOUT_ACTIVE_MDS'
}
REVIEW = {'noout', 'noscrub', 'nodeep-scrub'}
NORMAL = {'sortbitwise', 'recovery_deletes', 'purged_snapdirs', 'pglog_hardlimit'}
OSD = {'exists', 'up', 'autoout', 'new', 'destroyed'}


######################################################################################################################################################
# require 関数
# 読めない値や不一致を安全と判定しない。
######################################################################################################################################################
def require(ok, reason):
    if not ok:
        raise ValueError('Ceph ' + reason)


######################################################################################################################################################
# flags 関数
# 旗の表記をそろえ、未対応の操作を拒否する。
######################################################################################################################################################
def flags(text, normal):
    require(isinstance(text, str), 'unsafe flags')
    values = set(re.split(r'[,\s]+', text.strip())) if text.strip() else set()
    require(values <= normal | REVIEW, 'unsafe flags')
    return values - normal


######################################################################################################################################################
# warnings 関数
# 全体と個別の旗を承認対象に加え、個別の警告は対象ごとに読む。
######################################################################################################################################################
def warnings(health, dump):
    checks = health['checks']
    require(isinstance(checks, dict) and all(isinstance(v, dict) for v in checks.values()), 'checks')
    names = set(checks)
    require(health['status'] == ('HEALTH_WARN' if names else 'HEALTH_OK'), 'health')
    require(not names & UNSAFE and all(v.get('severity', 'HEALTH_WARN') == 'HEALTH_WARN' for v in checks.values()), 'unsafe warning')
    current = flags(dump.get('flags'), NORMAL)
    if 'OSDMAP_FLAGS' in checks:
        require(current, 'unsafe map flags')
        summary = checks['OSDMAP_FLAGS'].get('summary', {}).get('message')
        if summary:
            require(flags(summary.removesuffix(' flag(s) set'), set()) == current, 'unsafe map flags')
    names.update('map:' + flag for flag in current)
    for osd in dump['osds']:
        state = osd.get('state')
        require(isinstance(state, list) and state and all(isinstance(v, str) for v in state), 'unsafe OSD flags')
        names.update('osd.' + str(osd['osd']) + ':' + flag for flag in flags(','.join(state), OSD))
    if 'OSD_FLAGS' in checks:
        details = checks['OSD_FLAGS'].get('detail')
        require(isinstance(details, list) and details, 'unsafe OSD flags')
        count = checks['OSD_FLAGS'].get('summary', {}).get('count', len(details))
        require(count == len(details), 'unsafe OSD flag count')
        for row in details:
            target, sep, value = row['message'].partition(' has flags ')
            found = flags(value.strip('{}[] '), set())
            require(target and sep and found, 'unsafe OSD flags')
            names.update(target + ':' + flag for flag in found)
    if names:
        print('Ceph ' + ', '.join(sorted(names)), file=sys.stderr)
    return frozenset(names)


######################################################################################################################################################
# complete_osds 関数
# 移動途中のPGは最新の更新まで書込みが終わった写しだけを数える。
######################################################################################################################################################
def complete_osds(row, query):
    states = set(row['state'].split('+'))
    safe = {'active', 'clean', 'undersized', 'degraded', 'scrubbing', 'deep', 'remapped', 'recovering', 'backfilling', 'recovery_wait', 'backfill_wait'}
    require('active' in states and states <= safe, 'PG state')
    stats = row['stat_sum']
    require(not stats['num_objects_unfound'] and not stats['num_objects_missing_on_primary'], 'PG unavailable')
    require(stats['num_objects_degraded'] <= stats['num_objects'], 'PG degraded')
    acting = set(row['acting'])
    if 'clean' in states and 'degraded' not in states and not stats['num_objects_degraded']:
        return acting
    detail = query('pg', row['pgid'], 'query')
    require(detail['acting'] == row['acting'] and states == set(detail['state'].split('+')), 'PG changed')
    primary = detail['info']
    copies = [(row['acting'][0], primary)] + [(int(v['peer']), v) for v in detail['peer_info']]
    return {
        osd for osd, copy in copies
        if osd in acting and copy['last_complete'] == copy['last_update'] == primary['last_update']
        and copy.get('last_backfill') == 'MAX' and not copy.get('incomplete')
    }


######################################################################################################################################################
# pool_check 関数
# 全PGで別の物理機に完全な写しが2つ以上あることを確認して読書きを試す。
######################################################################################################################################################
def pool_check(required, query, probe, *, expected=None, reviewed=frozenset()):
    dump = query('osd', 'dump')
    names = warnings(query('health', 'detail'), dump)
    require(reviewed is None or names <= reviewed, 'warnings changed')
    live = {row['osd'] for row in dump['osds'] if row['up'] == 1}
    hosts = {}
    tree = query('osd', 'tree')['nodes']
    live &= {row['id'] for row in tree if row['type'] == 'osd' and row['status'] == 'up'}
    for node in tree:
        if node['type'] == 'host':
            for osd in node['children']:
                require(osd not in hosts, 'duplicate OSD')
                hosts[osd] = node['name']
    require(set(hosts.values()) == {'pve-01', 'pve-02', 'pve-03'}, 'OSD hosts')
    require(len({hosts[i] for i in live}) >= 2, 'OSD')
    pools = {item['pool_name']: item for item in dump['pools']}
    require(len(pools) == len(dump['pools']) and len({pools[name]['pool'] for name in required}) == len(required), 'duplicate pool')
    free = {item['name']: item['stats']['max_avail'] for item in query('df')['pools']}
    stats = query('pg', 'dump', 'pgs')
    rows = stats if isinstance(stats, list) else stats.get('pg_map', stats)['pg_stats']
    require(required, 'empty pool list')
    for name, minimum in required.items():
        pool = pools[name]
        require(pool['type'] == 1 and pool['size'] == 3 and pool['min_size'] == 2 and free[name] >= minimum > 0, 'pool')
        target = {str(pool['pool']) + '.' + format(i, 'x') for i in range(pool['pg_num'])}
        selected = [row for row in rows if row['pgid'].partition('.')[0] == str(pool['pool'])]
        require(target and len(selected) == len(target) and {row['pgid'] for row in selected} == target, 'PG count')
        for row in selected:
            copies = complete_osds(row, query) & live
            require(len({hosts[i] for i in copies if expected is None or hosts[i] in expected}) >= 2, 'PG replicas')
    for name in required:
        probe(name)
