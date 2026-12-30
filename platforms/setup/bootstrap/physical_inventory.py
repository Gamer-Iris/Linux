######################################################################################################################################################
# ファイル   : physical_inventory.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

from pathlib import Path
import sys
import argparse
import json
import os
import socket
import tempfile

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

import yaml
from security.ssh_keys import Connection; from security.ssh_keys import SetupError; from security.ssh_keys import check; from security.ssh_keys import load_hosts; from security.ssh_keys import with_values







INSPECT = r'''
set -eu
test "$(hostname -s)" = "$EXPECTED_HOST"
python3 - <<'PY'
import json, os, socket, subprocess
def read(args):
    return json.loads(subprocess.check_output(args, stderr=subprocess.PIPE, text=True, timeout=60))
print(json.dumps({
    'name': socket.gethostname().split('.')[0],
    'machine_id': open('/etc/machine-id').read().strip(),
    'disks': read(['lsblk', '--json', '--bytes', '--paths', '--output', 'PATH,TYPE,SERIAL,SIZE,MOUNTPOINTS,RO']),
    'vms': read(['pvesh', 'get', '/cluster/resources', '--type', 'vm', '--output-format', 'json']),
    'cluster': os.path.exists('/etc/pve/corosync.conf'),
    'root_free': os.statvfs('/').f_bavail * os.statvfs('/').f_frsize,
    'devices': {p: os.path.realpath('/dev/disk/by-id/' + p) for p in os.listdir('/dev/disk/by-id')}
}))
PY
'''


######################################################################################################################################################
# validate_inventory 関数
# 初回構築の対象機器・未使用ディスク・容量・既存VMを照合する。
# @param  records            : 3台の読み取り結果
# @param  config             : proxmoxの構築設定
# @return 値                  : 表示用の照合結果。対象違いはSetupError
######################################################################################################################################################
def validate_inventory(records, config):
    expected = ['pve-01', 'pve-02', 'pve-03']
    if [item.get('name') for item in records] != expected:
        raise SetupError('調査対象のサーバー名が一致しません')
    identities = [item.get('machine_id') for item in records]
    if any(not value for value in identities) or len(set(identities)) != 3:
        raise SetupError('機器の識別子が空または重複しています')
    if [node.get('name') for node in config.get('nodes', [])] != expected:
        raise SetupError('クラスタの構築対象が指定の3台ではありません')
    result = []
    for record, node in zip(records, config['nodes']):
        name = record['name']
        if record['cluster'] or record['vms']:
            raise SetupError(name + ': 既存のクラスタ・VM・CTがあります。構築を開始できません')
        path = node.get('osd_disk', '')
        if not path.startswith('/dev/disk/by-id/') or '/' in path[len('/dev/disk/by-id/'):]:
            raise SetupError(name + ': ディスクはby-idの全体パスを指定してください')
        device = record['devices'].get(Path(path).name)
        disks = [item for item in record['disks'].get('blockdevices', []) if item.get('path') == device]
        if len(disks) != 1:
            raise SetupError(name + ': 指定ディスクを一意に確認できません')
        disk = disks[0]
        if (
            disk.get('type') != 'disk' or disk.get('ro') not in (0, False)
            or not node.get('osd_serial') or str(disk.get('serial', '')).strip() != node['osd_serial']
            or disk.get('children') or any(disk.get('mountpoints') or [])
        ):
            raise SetupError(name + ': ディスクの製造番号または使用状態が一致しません')
        if int(record['root_free']) < 2 * 1024 ** 3 or int(disk.get('size', 0)) <= 0:
            raise SetupError(name + ': OS領域の空き容量または対象ディスクの容量が不足しています')
        result.append({'name': name, 'serial_match': True, 'root_free_mib': record['root_free'] // 1024 ** 2, 'disk_mib': disk['size'] // 1024 ** 2, 'vms': []})
    return result


######################################################################################################################################################
# main 関数
# 初回のroot認証で3台を読み取り、秘密を含まない照合結果だけを表示する。
# @return なし
######################################################################################################################################################
def main():
    parser = argparse.ArgumentParser(description='クラスタ構築前の読み取り調査')
    parser.add_argument('settings')
    args = parser.parse_args()
    if socket.gethostname().split('.')[0] != 'pve-01' or os.geteuid() != 0:
        raise SetupError('pve-01のrootで実行してください')
    path = Path(args.settings)
    if path.stat().st_mode & 0o077:
        raise SetupError('設定ファイルの権限を600にしてください')
    data = yaml.safe_load(path.read_text(encoding='utf-8'))
    hosts = {host['name']: host for host in load_hosts(data, ['proxmox'])}
    records = []
    with tempfile.TemporaryDirectory(prefix='linux-inventory-') as directory:
        connection = Connection(Path(directory))
        for name in ('pve-01', 'pve-02', 'pve-03'):
            host = hosts[name]
            script = with_values(INSPECT, EXPECTED_HOST=name)
            records.append(json.loads(check(connection.with_root_password(host, script), host, '構築前の読み取り調査')))
    for row in validate_inventory(records, data['proxmox']):
        print(f"{row['name']}: 製造番号一致、既存VMなし、OS空き {row['root_free_mib']} MiB、対象disk {row['disk_mib']} MiB")
    print('読み取り調査が完了しました。鍵・設定・disk・VMは変更していません')


if __name__ == '__main__':
    try:
        main()
    except (SetupError, OSError, ValueError, KeyError, TypeError, yaml.YAMLError):
        print('構築前の読み取り調査が失敗しました。構築を開始しないでください', file=sys.stderr)
        raise SystemExit(1)
