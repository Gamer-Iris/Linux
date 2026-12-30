######################################################################################################################################################
# ファイル   : teardown_rules.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import re
import uuid

CLUSTER_NODES = ('pve-01', 'pve-02', 'pve-03')
VM_IDS = (101, 201, 301)


######################################################################################################################################################
# check_guests 関数
# VM番号だけでなく、配置先・名前・所有印・全ディスクの所属を照合する。
# @param  guests             : 現在の全VMとCT
# @param  configurations     : VMごとの設定
# @param  plan               : 構築時に固定した計画
# @param  owner              : 構築時の所有識別子
# @return なし
######################################################################################################################################################
def check_guests(guests, configurations, plan, owner):
    uuid.UUID(owner)
    expected = {item['vmid']: item for item in plan['proxmox']['vms']}
    if set(expected) != set(VM_IDS):
        raise ValueError('VM plan scope')
    for guest in guests:
        identifier = guest.get('vmid')
        if identifier not in expected or guest.get('type') != 'qemu':
            raise ValueError('foreign guest')
        selected = expected[identifier]
        if guest.get('node') != selected['node'] or selected['node'] not in CLUSTER_NODES:
            raise ValueError('guest node mismatch')
        config = configurations[str(identifier)]
        if config.get('name') != selected['name'] or config.get('description', '').rstrip('\n') != 'linux-setup-' + owner:
            raise ValueError('guest owner mismatch')
        disks = [value for key, value in config.items() if re.fullmatch(r'(?:scsi|ide|sata|virtio|unused|efidisk|tpmstate)\d+', key)]
        if not disks or any(not value.startswith(plan['storage']['rbd_pool'] + ':vm-' + str(identifier) + '-') for value in disks):
            raise ValueError('foreign guest disk')


######################################################################################################################################################
# check_storage 関数
# 専用Cephの識別子・pool・OSD・RBD・CephFSだけを解体対象として受け付ける。
# @param  snapshot           : 現在のCephとボリュームの一覧
# @param  plan               : 構築時の計画
# @param  fsid               : 初期化時に保存したCephの識別子
# @param  volume_ids         : 現在のKubernetes PVで確認したUUID
# @return なし
######################################################################################################################################################
def check_storage(snapshot, plan, fsid, volume_ids):
    uuid.UUID(fsid)
    if snapshot['fsid'] != fsid:
        raise ValueError('Ceph identity mismatch')
    storage = plan['storage']
    allowed = {storage['rbd_pool'], storage['cephfs_name'] + '_data', storage['cephfs_name'] + '_metadata', '.mgr'}
    if set(snapshot['pools']) - allowed:
        raise ValueError('foreign Ceph pool')
    if any(item['name'] != storage['cephfs_name'] for item in snapshot['filesystems']):
        raise ValueError('foreign Ceph filesystem')
    nodes = [item['hostname'] for item in snapshot['osds']]
    if len(nodes) != len(set(nodes)) or set(nodes) - set(CLUSTER_NODES):
        raise ValueError('foreign Ceph OSD')
    for name in snapshot['images']:
        if re.fullmatch(r'vm-(?:101|201|301)-(?:disk-\d+|cloudinit)', name):
            continue
        if name.startswith('csi-vol-') and name[8:] in volume_ids:
            continue
        raise ValueError('unidentified RBD image')
    if set(snapshot['subvolume_groups']) - {'csi'}:
        raise ValueError('foreign CephFS group')
    if any(not name.startswith('csi-vol-') or name[8:] not in volume_ids for name in snapshot['subvolumes']):
        raise ValueError('unidentified CephFS subvolume')


######################################################################################################################################################
# volume_identifiers 関数
# Ceph CSIのPVから、filesystemまたはimageと照合するUUIDを取り出す。
# @param  resources          : Kubernetes PVの一覧
# @return 値                  : 照合可能なUUIDの集合
######################################################################################################################################################
def volume_identifiers(resources):
    identifiers = set()
    for item in resources:
        csi = item.get('spec', {}).get('csi')
        if not csi:
            continue
        if (
            item.get('metadata', {}).get('name') == 'navidrome-music-pv'
            and csi.get('driver') == 'smb.csi.k8s.io' and csi.get('readOnly') is True
            and csi.get('volumeHandle') == 'navidrome-music-smb'
            and item['spec'].get('persistentVolumeReclaimPolicy') == 'Retain'
        ):
            continue
        if csi.get('driver') not in ('rook-ceph.rbd.csi.ceph.com', 'rook-ceph.cephfs.csi.ceph.com'):
            raise ValueError('unrecognized CSI driver')
        handle = csi.get('volumeHandle', '')
        identifier = handle[-36:]
        if str(uuid.UUID(identifier)) != identifier:
            raise ValueError('unrecognized CSI volume identity')
        identifiers.add(identifier)
    return identifiers
