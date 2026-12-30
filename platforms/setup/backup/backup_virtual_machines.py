######################################################################################################################################################
# ファイル   : backup_virtual_machines.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Back up the three owned VMs and restore to unused, disconnected test VM IDs."""
import json
import re

from security.ssh_keys import SetupError; from security.ssh_keys import with_values




TARGETS = ((101, 'pve-01', 901), (201, 'pve-02', 902), (301, 'pve-03', 903))
GUARD = r'''
python3 - <<'PY'
import json, pathlib, re, subprocess
owner=pathlib.Path('/var/lib/linux-setup/cluster-owner').read_text().strip()
assert re.fullmatch(r'[a-f0-9-]{36}',owner)
node=NODE_VALUE
vmid=VMID_VALUE
pool=POOL_VALUE
rows=json.loads(subprocess.check_output(['pvesh','get','/cluster/resources','--type','vm','--output-format','json']))
matches=[r for r in rows if r['vmid']==vmid]
assert len(matches)==1 and matches[0]['node']==node and matches[0]['type']=='qemu'
c=json.loads(subprocess.check_output(['pvesh','get',f'/nodes/{node}/qemu/{vmid}/config','--output-format','json']))
assert c.get('description','').rstrip('\n')=='linux-setup-'+owner
assert c.get('name')=='ubuntu-'+str(vmid) and c.get('scsi0','').startswith(pool+':')
assert {k for k in c if re.fullmatch(r'(scsi|virtio|sata|ide|efidisk|tpmstate)\d+',k)}=={'scsi0','ide2'}
assert 'cloudinit' in c['ide2'] and 'media=cdrom' in c['ide2']
assert not any(k.startswith(('hostpci','usb','virtiofs')) or k in ('args','hookscript','cicustom') for k in c)
assert [k for k in c if k.startswith('net') and k[3:].isdigit()]==['net0']
PY
'''


######################################################################################################################################################
# guard 関数
# 許可したVMとホストだけに、所有印・構成を検査するスクリプトを組み立てる。
# @param  settings           : RBD pool設定
# @param  vmid               : 元VMの番号
# @param  node               : 配置ホスト
# @return 値 : 検査スクリプト。固定対象やpool名が不正ならSetupError
######################################################################################################################################################
def guard(settings, vmid, node):
    if (vmid, node) not in [(item[0], item[1]) for item in TARGETS]:
        raise SetupError('VMの退避対象は101・201・301だけです')
    pool = settings['storage']['rbd_pool']
    if not re.fullmatch(r'[A-Za-z0-9_-]+', pool):
        raise SetupError('VMの保存先の名前が正しくありません')
    return GUARD.replace('NODE_VALUE', repr(node)).replace('VMID_VALUE', repr(vmid)).replace('POOL_VALUE', repr(pool))


######################################################################################################################################################
# export 関数
# 所有する3台をsnapshot形式で外部へ暗号化転送し、復元に必要な仮想disk容量を記録する。
# @param  store              : 保存先
# @param  remote             : SSH窓口
# @param  run                : 世代
# @param  settings           : VMの保存先設定
# @return 値                  : 各VMの元番号・ホスト・復元検査番号・容量の一覧
######################################################################################################################################################
def export(store, remote, run, settings):
    records = []
    for vmid, node, target in TARGETS:
        script = guard(settings, vmid, node) + f'\nvzdump {vmid} --stdout 1 --mode snapshot --compress zstd --node {node}\n'
        argv, payload = remote.source(node, script)
        store.export(run, 'vm-' + str(vmid), argv, data=payload)
        size = json.loads(remote.run(node, f'pvesh get /nodes/{node}/qemu/{vmid}/status/current --output-format json\n', read_only=True).stdout).get('maxdisk')
        if type(size) is not int or size <= 0:
            raise SetupError('VMの仮想disk容量を確認できません')
        records.append({'vmid': vmid, 'node': node, 'restore_vmid': target, 'disk_bytes': size})
    return records


######################################################################################################################################################
# restore_test 関数
# 未使用の固定VMIDへ復元し、全NICを外した検査VMの起動とOSを確認する。
# @param  store              : 復元元
# @param  remote             : SSH窓口
# @param  run                : 世代
# @param  settings           : pool設定
# @param  record             : 元VMの記録
# @return 値                  : 復元検査VMID。失敗時も所有印を再確認して停止を試す
######################################################################################################################################################
def restore_test(store, remote, run, settings, record):
    vmid, node, target = record['vmid'], record['node'], record['restore_vmid']
    if (vmid, node, target) not in TARGETS:
        raise SetupError('VM復元検査の対象が固定の3組と違います')
    base = guard(settings, vmid, node)
    # 復元前にroot所有の記録で未使用の試験用IDを予約する。
    # 名前が一致しただけでは既存VMを試験用とみなさない。
    inspect = base + with_values(
        r'''
record="/var/lib/linux-setup/operations/$RUN/restore-$TARGET.json"
install -d -m 700 "$(dirname "$record")"
export RUN TARGET NODE record
python3 - <<'PY'
import json, os, pathlib, subprocess
run,node,target=os.environ['RUN'],os.environ['NODE'],int(os.environ['TARGET'])
path=pathlib.Path(os.environ['record'])
rows=json.loads(subprocess.check_output(['pvesh','get','/cluster/resources','--type','vm','--output-format','json']))
matches=[r for r in rows if r['vmid']==target]
if path.exists():
    assert not path.is_symlink()
    saved=json.loads(path.read_text()); assert saved=={'run':run,'node':node,'vmid':target}
else:
    assert not matches, 'The restore ID is occupied; no VM was changed.'
    with path.open('x') as stream: json.dump({'run':run,'node':node,'vmid':target},stream)
    path.chmod(0o600)
if matches:
    assert len(matches)==1 and matches[0]['node']==node and matches[0]['type']=='qemu'
    config=json.loads(subprocess.check_output(['pvesh','get',f'/nodes/{node}/qemu/{target}/config','--output-format','json']))
    assert config.get('description','').rstrip('\n')=='linux-restore-'+run
    print('present')
else: print('absent')
PY
''', RUN=run, TARGET=str(target), NODE=node
    )
    exists = remote.run(node, inspect).stdout.decode().strip()
    if exists == 'absent':
        pool = settings['storage']['rbd_pool']
        restore = f'''zstd -dc | qm create {target} --archive - --storage {pool} --unique 1 --start 0 --onboot 0 --net0 virtio,link_down=1 --description linux-restore-{run} --name linux-restore-{target}
'''
        # ストリームの読取り直前にIDを再確認する。
        restore = f'[ ! -e /etc/pve/qemu-server/{target}.conf ]\n' + restore
        argv, prefix = remote.consumer(node, run, 'restore-' + str(target), restore)
        store.restore(run, 'vm-' + str(vmid), argv, prefix=prefix)
    elif exists != 'present':
        raise SetupError('VM復元先の確認結果を判定できません')
    disconnect = with_values(
        r'''
export TARGET RUN NODE
python3 - <<'PY'
import json,os,subprocess
target,node,run=os.environ['TARGET'],os.environ['NODE'],os.environ['RUN']
c=json.loads(subprocess.check_output(['pvesh','get',f'/nodes/{node}/qemu/{target}/config','--output-format','json']))
assert c.get('description','').rstrip('\n')=='linux-restore-'+run
assert not any(k.startswith(('hostpci','usb','virtiofs')) or k in ('args','hookscript','cicustom') for k in c)
nics=[key for key in c if key.startswith('net') and key[3:].isdigit()]
status=json.loads(subprocess.check_output(['pvesh','get',f'/nodes/{node}/qemu/{target}/status/current','--output-format','json']))['status']
if status=='running':
    assert not nics and not c.get('onboot'), 'Refuse a running VM with any network interface'
    subprocess.run(['qm','shutdown',target,'--timeout','120'],check=True,stdout=subprocess.DEVNULL)
else: assert status=='stopped'
subprocess.run(['qm','set',target,'--onboot','0','--cores','1','--sockets','1','--memory','2048','--balloon','0']+(['--delete',','.join(nics)] if nics else []),check=True,stdout=subprocess.DEVNULL)
PY
python3 - <<'PY'
import pathlib
values=dict(line.split(':',1) for line in pathlib.Path('/proc/meminfo').read_text().splitlines())
available=int(values['MemAvailable'].split()[0])*1024
assert available >= 5*1024**3, 'Insufficient available RAM for the isolated test VM and host reserve'
PY
qm start "$TARGET" >/dev/null
''', TARGET=str(target), RUN=run, NODE=node
    )
    verify = with_values(
        r'''
for attempt in $(seq 1 90); do
    if qm agent "$TARGET" ping >/dev/null 2>&1; then break; fi
    [ "$attempt" -lt 90 ] || exit 23
    sleep 2
done
result=$(qm guest exec "$TARGET" --timeout 60 -- /bin/sh -ec "test \"\$(hostname -s)\" = ubuntu-$SOURCE && test -f /etc/os-release")
printf '%s' "$result" | python3 -c 'import json,sys; r=json.load(sys.stdin); assert r.get("exited") and r.get("exitcode")==0'
qm shutdown "$TARGET" --timeout 120 >/dev/null
''', TARGET=str(target), SOURCE=str(vmid)
    )
    try:
        remote.run(node, disconnect)
        remote.run(node, verify)
    finally:
        shutdown = with_values(
            r'''export TARGET RUN NODE
python3 - <<'PY'
import json,os,subprocess
target,node,run=os.environ['TARGET'],os.environ['NODE'],os.environ['RUN']
c=json.loads(subprocess.check_output(['pvesh','get',f'/nodes/{node}/qemu/{target}/config','--output-format','json']))
assert c.get('description','').rstrip('\n')=='linux-restore-'+run
assert not any(k.startswith('net') and k[3:].isdigit() for k in c)
status=json.loads(subprocess.check_output(['pvesh','get',f'/nodes/{node}/qemu/{target}/status/current','--output-format','json']))['status']
if status=='running': subprocess.run(['qm','shutdown',target,'--timeout','120'],check=True,stdout=subprocess.DEVNULL)
elif status!='stopped': raise RuntimeError('Unknown restore VM status')
PY
''', TARGET=str(target), RUN=run, NODE=node
        )
        remote.run(node, shutdown)
    return target


######################################################################################################################################################
# quantity_bytes 関数
# Kubernetes容量の10進・2進単位をバイト数へ変換する。
# @param  value              : 整数とK/M/G/TまたはKi/Mi/Gi/Tiの文字列
# @return 値                  : バイト数。不正な書式はSetupError
######################################################################################################################################################
def quantity_bytes(value):
    match = re.fullmatch(r'(\d+)([KMGT]i?|)', str(value))
    if not match:
        raise SetupError('復元検査の容量の書式を確認できません')
    units = {
        '': 1, 'K': 1000, 'M': 1000**2, 'G': 1000**3, 'T': 1000**4,
        'Ki': 1024, 'Mi': 1024**2, 'Gi': 1024**3, 'Ti': 1024**4
    }
    return int(match[1]) * units[match[2]]


######################################################################################################################################################
# capacity 関数
# PVC・DB・VMの復元容量に余裕を加え、Ceph各poolの空きを先に検査する。
# @param  settings           : pool設定
# @param  remote             : Ceph照会用SSH窓口
# @param  plan               : バックアップ台帳
# @param  vms                : VMの容量を含めるか
# @return 値                  : 要求する合計バイト数。不足時は資源作成前に停止する
######################################################################################################################################################
def capacity(settings, remote, plan, *, vms=True):
    size = sum(max(quantity_bytes(item['size']), quantity_bytes(item.get('restore_size', item['size']))) for item in plan['volumes'])
    size += quantity_bytes(plan['database']['size']) + 10 * 1024**3
    if plan.get('host'):
        size += 16 * 1024**3
    if vms:
        for item in plan['vms']:
            if type(item.get('disk_bytes')) is not int or item['disk_bytes'] <= 0:
                raise SetupError('復元検査VMの容量の記録がありません。新しいfullバックアップを取得してください')
            size += item['disk_bytes']
    # MAX AVAILはプールの複製と配置を既に反映している。
    # 共有プールごとに必要な合計容量を確保し、OSD数は掛けない。
    rows = json.loads(remote.run('pve-01', 'ceph df --format json\n', read_only=True).stdout)['pools']
    pools = {row['name']: row['stats']['max_avail'] for row in rows}
    required = size * 5 // 4
    for name in {settings['storage']['rbd_pool'], settings['storage']['cephfs_data_pool']}:
        available = pools.get(name)
        if not isinstance(available, (int, float)) or available < required:
            raise SetupError('復元検査用のCeph空き容量が不足しています。検査資源を作る前に停止しました')
    return required
