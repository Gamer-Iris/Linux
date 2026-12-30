######################################################################################################################################################
# ファイル   : confirmation_machine.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""物理機、VM、ゲームの現在の構成を変更せず照合する。"""
import json
import re
import shlex

from core.operations_runtime import Remote
from confirmation.run.confirmation_readonly import tailnet_state


######################################################################################################################################################
# physical 関数
# 6台の共通設定とクラスタの参加先を読み取りで照合する。
######################################################################################################################################################
def physical(settings):
    remote = Remote(settings)
    common = True
    script = '''set -eu
test "$(timedatectl show -p Timezone --value)" = Asia/Tokyo
test "$(timedatectl show -p NTPSynchronized --value)" = yes
test -z "$(swapon --show --noheadings)"
LC_ALL=C ufw status | grep -qx 'Status: active'
for tool in git curl jq nc wget less python3 tailscale; do command -v "$tool" >/dev/null; done
python3 -c 'import yaml,requests'
'''
    for name in ('pve-01', 'pve-02', 'pve-03', 'pve-04', 'pve-05', 'pve-06'):
        try:
            remote.run(name, script)
            status = json.loads(remote.run(name, 'tailscale status --json\n').stdout)
            prefs = json.loads(remote.run(name, 'tailscale debug prefs\n').stdout)
            common = common and tailnet_state(status, prefs)
        except Exception:
            common = False
    results = {'H01-01': common}
    try:
        rows = json.loads(remote.run('pve-01', 'pvesh get /cluster/status --output-format json\n').stdout)
        nodes = {row['name'] for row in rows if row.get('type') == 'node' and row.get('online') == 1}
        cluster = [row for row in rows if row.get('type') == 'cluster']
        valid = nodes == {'pve-01', 'pve-02', 'pve-03'} and len(cluster) == 1 and cluster[0].get('quorate') == 1
        health = json.loads(remote.run('pve-01', 'ceph status --format json\n').stdout)
        pools = json.loads(remote.run('pve-01', 'ceph osd pool ls detail --format json\n').stdout)
        storage = settings['storage']
        required = {storage['rbd_pool'], storage['cephfs_data_pool'], storage['cephfs_name'] + '_metadata'}
        valid = valid and health.get('health', {}).get('status') == 'HEALTH_OK'
        votes = remote.run('pve-01', 'LC_ALL=C pvecm status\n', read_only=True).stdout.decode()
        valid = valid and len([row for row in rows if row.get('type') == 'node']) == 3
        valid = valid and all(re.search('(?m)^' + label + r':[ \t]+3[ \t]*$', votes) for label in ('Expected votes', 'Total votes'))
        monmap = health['monmap']
        members = monmap['num_mons'] if 'num_mons' in monmap else len(monmap['mons'])
        valid = valid and members == 3 and len(health['quorum_names']) == 3 and set(health['quorum_names']) == nodes
        valid = valid and len(required) == 3 and required <= {row.get('pool_name') for row in pools if row.get('size') == 3 and row.get('min_size') == 2}
        stats = json.loads(remote.run('pve-01', 'ceph pg dump pgs -f json\n', read_only=True).stdout)
        rows = stats if isinstance(stats, list) else stats.get('pg_map', stats)['pg_stats']
        clean = {row['pgid'] for row in rows if set(row['state'].split('+')) == {'active', 'clean'}}
        for pool in pools:
            if pool['pool_name'] in required:
                valid = valid and pool['pg_num'] > 0 and all(str(pool['pool']) + '.' + format(i, 'x') in clean for i in range(pool['pg_num']))
        fs = json.loads(remote.run('pve-01', 'ceph fs get ' + shlex.quote(storage['cephfs_name']) + ' -f json\n', read_only=True).stdout)
        valid = valid and any(m['state'] == 'up:active' and m['name'] in nodes for m in fs['mdsmap']['info'].values())
        filesystems = json.loads(remote.run('pve-01', 'ceph fs ls --format json\n').stdout)
        valid = valid and storage['cephfs_name'] in {row.get('name') for row in filesystems}
        results['H01-02'] = bool(valid)
    except Exception:
        results['H01-02'] = None
    try:
        rows = json.loads(remote.run('pve-01', 'pvesh get /cluster/resources --type vm --output-format json\n').stdout)
        config = json.loads(remote.run('pve-01', 'pvesh get /nodes/pve-01/qemu/101/config --output-format json\n', read_only=True).stdout)
        results['H01-03'] = config.get('onboot') == 1 and virtual_machines(settings['proxmox']['vms'], rows)
    except Exception:
        results['H01-03'] = False
    return results


######################################################################################################################################################
# virtual_machines 関数
# 予定したVMの配置、稼働、CPU、メモリー、ディスク容量を照合する。
######################################################################################################################################################
def virtual_machines(planned, actual):
    from backup.backup_virtual_machines import quantity_bytes
    selected = [row for row in actual if row.get('node') in ('pve-01', 'pve-02', 'pve-03')]
    if len(selected) != 3 or len(planned) != 3 or {row.get('vmid') for row in selected} != {row['vmid'] for row in planned}:
        return False
    by_id = {row['vmid']: row for row in selected}
    for target in planned:
        row = by_id[target['vmid']]
        if row.get('type') != 'qemu' or row.get('status') != 'running' or row.get('node') != target['node'] or row.get('name') != target['name']:
            return False
        if row.get('maxcpu') != target['cores'] or row.get('maxmem') != target['memory'] * 1024 ** 2 or row.get('maxdisk') != quantity_bytes(target['disk'] + 'i'):
            return False
    return True


######################################################################################################################################################
# minecraft 関数
# 実行中のpluginとワールドを読み、配布物の検証値も照合する。
######################################################################################################################################################
def minecraft():
    from game.minecraft.minecraft_initial import verify_runtime
    from confirmation.game.confirmation_isolated import bundle
    from confirmation.game.confirmation_game import versions
    checks = {}
    try:
        verify_runtime()
        checks['M01-02'] = True
    except Exception:
        checks['M01-02'] = False
    try:
        lock = versions()
        for role in ('proxy', 'server1', 'server2'):
            bundle(role, lock)
        checks['M01-01'] = checks['M01-02']
    except Exception:
        checks['M01-01'] = False
    return checks
