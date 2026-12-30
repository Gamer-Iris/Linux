#!/usr/bin/env python3
######################################################################################################################################################
# ファイル   : normalize_rook_secrets.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
"""Keep fixed StorageClass Secret names while retaining restricted Ceph identities."""
import argparse
import json
from pathlib import Path
import shlex
import subprocess
import sys


######################################################################################################################################################
# alias 関数
# 限定Ceph clientの認証情報を保ったまま、StorageClassが参照する名前のSecretを作る。
# @param  source             : 取得した元のSecret
# @param  name               : 参照先として使用するSecret名
# @param  namespace          : 元と先で一致する必要があるnamespace
# @return 値                  : 同じdataを持つ新しいSecret辞書
# @error Secret以外、別namespace、認証用のキーが不足する場合。
######################################################################################################################################################
def alias(source, name, namespace):
    if source.get('kind') != 'Secret' or source['metadata'].get('namespace') != namespace:
        raise ValueError('Unexpected source Secret')
    data = source.get('data', {})
    if not data or not any(k in data for k in ('userKey', 'adminKey')):
        raise ValueError('Missing Ceph credential data')
    return {
        'apiVersion': 'v1', 'kind': 'Secret',
        'metadata': {'name': name, 'namespace': namespace},
        'type': source.get('type', 'Opaque'), 'data': data
    }


######################################################################################################################################################
# main 関数
# Rookの出力からnode・provisionerのSecret名を読み、固定の参照名へ対応付ける。
# @return なし
# @note   元の限定clientの権限や秘密値は変更しない。
######################################################################################################################################################
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', required=True)
    parser.add_argument('--namespace', required=True)
    args = parser.parse_args()
    names = {}
    for line in Path(args.env_file).read_text().splitlines():
        for key in ('CSI_CEPHFS_NODE_SECRET_NAME', 'CSI_CEPHFS_PROVISIONER_SECRET_NAME'):
            if line.startswith('export ' + key + '='):
                names[key] = shlex.split(line)[1].split('=', 1)[1]
    for suffix, key in [
        ('node', 'CSI_CEPHFS_NODE_SECRET_NAME'),
        ('provisioner', 'CSI_CEPHFS_PROVISIONER_SECRET_NAME')
    ]:
        source_name = 'rook-' + names[key]
        target_name = 'rook-csi-cephfs-' + suffix
        source = json.loads(
            subprocess.check_output(
                ['kubectl', '-n', args.namespace, 'get', 'secret', source_name, '-o', 'json'],
                stderr=subprocess.PIPE
            )
        )
        document = alias(source, target_name, args.namespace)
        if source_name != target_name:
            subprocess.run(
                ['kubectl', 'apply', '-f', '-'], input=json.dumps(document).encode(),
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True
            )
    print('CephFS Secret references verified; restricted identities retained')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        sys.exit('CephFS Secret reference setup failed; private details suppressed')
