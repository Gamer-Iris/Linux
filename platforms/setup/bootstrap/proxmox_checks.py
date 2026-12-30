######################################################################################################################################################
# ファイル   : proxmox_checks.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Read-only disk checks, also sent to the selected host immediately before OSD creation."""
import json
import os
import subprocess
import sys


######################################################################################################################################################
# disk_state 関数
# 識別番号・使用状態・OSDの所属を照合し、対象diskを安全に分類する。
# @param  tree               : lsblkの対象diskと子デバイス
# @param  signatures         : wipefsの読み取り結果
# @param  volumes            : ceph-volumeのOSD情報
# @param  device             : by-idを解決したデバイスパス
# @param  serial             : 設定されたdiskの製造番号
# @param  fsid               : 操作対象のCephクラスタID
# @return 値                  : 同じクラスタのOSDならowned、未使用ならblank
# @error 別disk、使用中、識別不能、別クラスタ、既存データありの場合。
######################################################################################################################################################
def disk_state(tree, signatures, volumes, device, serial, fsid):
    disks = tree.get('blockdevices', [])
    if len(disks) != 1:
        raise ValueError('disk count')
    disk = disks[0]
    if disk.get('path') != device or disk.get('type') != 'disk' or disk.get('ro') not in (False, 0):
        raise ValueError('disk identity')
    if not serial or str(disk.get('serial', '')).strip() != serial:
        raise ValueError('serial mismatch')
    pending = [disk]
    while pending:
        item = pending.pop()
        if any(item.get('mountpoints') or []) or item.get('ro') not in (False, 0):
            raise ValueError('mounted or read only')
        pending.extend(item.get('children') or [])
    if not isinstance(volumes, dict):
        raise ValueError('invalid OSD report')
    if volumes:
        rows = [row for entries in volumes.values() for row in entries]
        if len(rows) != 1 or not fsid:
            raise ValueError('ambiguous OSD')
        row = rows[0]
        tags = row.get('tags') or {}
        if row.get('type') != 'block' or row.get('devices') != [device] or tags.get('ceph.cluster_fsid') != fsid:
            raise ValueError('foreign OSD')
        if not str(tags.get('ceph.osd_id', '')).isdigit() or not tags.get('ceph.osd_fsid'):
            raise ValueError('missing OSD identity')
        return 'owned'
    if disk.get('children') or signatures.get('signatures'):
        raise ValueError('used disk')
    return 'blank'


######################################################################################################################################################
# read_json 関数
# 読み取りコマンドを期限付きで実行し、JSON応答を読み込む。
# @param  args               : シェルを介さず実行する引数の一覧
# @return 値                  : 読み込んだJSON値。失敗と不正な応答は例外で返す
######################################################################################################################################################
def read_json(args):
    return json.loads(subprocess.check_output(args, text=True, stderr=subprocess.PIPE, timeout=60))


######################################################################################################################################################
# check_disk 関数
# 永続的なby-idパスを起点に、diskの現状を取得して分類する。
# @param  path               : /dev/disk/by-id/以下のシンボリックリンク
# @param  serial             : 設定された製造番号
# @return 値                  : disk_stateによるownedまたはblank
# @error 永続パスでない場合や、読み取り・照合に失敗した場合。
######################################################################################################################################################
def check_disk(path, serial):
    if not path.startswith('/dev/disk/by-id/') or not os.path.islink(path):
        raise ValueError('persistent disk path required')
    device = os.path.realpath(path)
    tree = read_json(['lsblk', '--json', '--paths', '--output', 'PATH,TYPE,MOUNTPOINTS,RO,SERIAL', device])
    signatures = read_json(['wipefs', '--json', '--no-act', device])
    if os.path.exists('/usr/sbin/ceph-volume'):
        volumes = read_json(['ceph-volume', 'lvm', 'list', device, '--format', 'json'])
    else:
        volumes = {}
    fsid = ''
    if volumes:
        fsid = subprocess.check_output(['ceph', 'fsid'], text=True, stderr=subprocess.PIPE, timeout=60).strip()
    return disk_state(tree, signatures, volumes, device, serial, fsid)


if __name__ == '__main__':
    try:
        print(check_disk(sys.argv[1], sys.argv[2]))
    except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError):
        print('NG diskの識別・未使用状態・OSDの所属を確認できません', file=sys.stderr)
        sys.exit(21)
