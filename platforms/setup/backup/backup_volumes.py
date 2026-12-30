######################################################################################################################################################
# ファイル   : backup_volumes.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Stream owned CephFS volumes; verify and exclude the read-only music share."""
import hashlib
import json
from pathlib import Path
import re
import time

import yaml
from apps import ROOT, kubectl, resource
from core.operations_runtime import NAMESPACES
from security.ssh_keys import SetupError




IMAGE = yaml.safe_load((ROOT / 'platforms/setup/tools/minecraft-maintenance-pod.yml').read_text(encoding='utf-8'))['spec']['containers'][0]['image']
POD = 'linux-backup-volume'
INVENTORY = r'''set -euo pipefail
cd /volume
{
    find . -xdev -printf '%y|%m|%U|%G|%P|%l\0' | LC_ALL=C sort -z
    find . -xdev -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum --zero
} | sha256sum | cut -d' ' -f1
'''


######################################################################################################################################################
# inventory 関数
# PVCとPVのUID・CephFS接続先を照合して退避対象を集め、指定の読取り専用SMB音楽共有だけを除外する。
# @param  settings           : 保存用CephFSと音楽共有の設定
# @return 値 : 必須アプリがそろったPVC記録の一覧。未知のdriverや未Boundは停止する
######################################################################################################################################################
def inventory(settings):
    result = []
    music_seen = False
    from maintenance.optional_services import services
    namespaces = services(settings, NAMESPACES)
    for namespace in namespaces:
        for claim in resource('pvc', namespace=namespace)['items']:
            name = claim['metadata']['name']
            if claim['status'].get('phase') != 'Bound':
                raise SetupError('保守対象namespaceにBoundでないPVCがあります')
            volume = resource('pv', claim['spec']['volumeName'])
            driver = volume['spec'].get('csi', {})
            ref = volume['spec']['claimRef']
            if ref.get('uid') != claim['metadata']['uid'] or ref.get('namespace') != namespace or ref.get('name') != name:
                raise SetupError('バックアップ対象PVCとPVの対応が違います')
            if driver.get('driver') == 'smb.csi.k8s.io':
                source = '//' + settings['smb']['ip'] + '/' + settings['smb']['share']
                if (
                    namespace != 'navidrome' or name != 'navidrome-music-pvc' or driver.get('readOnly') is not True
                    or driver.get('volumeAttributes', {}).get('source') != source
                ):
                    raise SetupError('音楽が設定した読み取り専用のSMB共有ではありません')
                music_seen = True
                continue
            else:
                storage = resource('storageclass', claim['spec']['storageClassName'])
                if (
                    driver.get('driver') != 'rook-ceph.cephfs.csi.ceph.com'
                    or storage.get('provisioner') != driver['driver']
                    or driver.get('volumeAttributes', {}).get('clusterID') != 'rook-ceph-external'
                    or storage.get('parameters', {}).get('clusterID') != 'rook-ceph-external'
                ):
                    raise SetupError('バックアップ対象PVCが専用CephFSと一致しません')
            key = 'pvc-' + namespace + '-' + name
            result.append(
                {
                    'namespace': namespace, 'name': name, 'uid': claim['metadata']['uid'], 'pv_uid': volume['metadata']['uid'],
                    'handle': driver['volumeHandle'], 'storage_class': claim['spec']['storageClassName'],
                    'size': claim['spec']['resources']['requests']['storage'], 'key': key
                }
            )
    if not music_seen and 'navidrome' in namespaces:
        raise SetupError('読み取り専用の音楽PVCがありません')
    required = {('minecraft', name + '-pvc') for name in ('minecraft-proxy', 'minecraft-server1', 'minecraft-server2')}
    required.add(('mariadb-phpmyadmin', 'mariadb-phpmyadmin-pvc'))
    if 'navidrome' in namespaces:
        required.add(('navidrome', 'navidrome-data-pvc'))
    if not required.issubset({(item['namespace'], item['name']) for item in result}):
        raise SetupError('必須アプリのPVCが揃っていません')
    return sorted(result, key=lambda item: item['key'])


######################################################################################################################################################
# check_identity 関数
# 記録したPVC・PVのUIDとvolumeHandleを再確認し、作り直されたボリュームを操作しない。
# @param  item               : 退避または復元対象の記録
# @return なし
# @note   不一致はSetupError。
######################################################################################################################################################
def check_identity(item):
    claim = resource('pvc', item['name'], item['namespace'])
    volume = resource('pv', claim['spec']['volumeName'])
    if (
        claim['metadata']['uid'] != item['uid'] or volume['metadata']['uid'] != item['pv_uid']
        or volume['spec'].get('csi', {}).get('volumeHandle') != item['handle']
    ):
        raise SetupError('バックアップ対象のPVCが記録後に変わっています')


######################################################################################################################################################
# check_pod_safety 関数
# 再利用するPodの権限と実行内容が作成時より広がっていないか照合する。
######################################################################################################################################################
def check_pod_safety(spec, expected):
    if (
        any(spec.get(key) for key in ('hostNetwork', 'hostPID', 'hostIPC', 'shareProcessNamespace', 'ephemeralContainers'))
        or spec.get('automountServiceAccountToken') is not False
        or spec.get('serviceAccountName', 'default') != 'default'
        or spec.get('securityContext', {}) != expected.get('securityContext', {})
    ):
        raise SetupError('復元・退避Podの権限が作成時と違います')
    for group in ('containers', 'initContainers'):
        actual, wanted = spec.get(group, []), expected.get(group, [])
        if len(actual) != len(wanted) or any(
            current.get(key) != original.get(key)
            for current, original in zip(actual, wanted)
            for key in ('name', 'image', 'command', 'args', 'env', 'envFrom', 'securityContext', 'volumeDevices')
        ):
            raise SetupError('復元・退避Podの実行内容が作成時と違います')


######################################################################################################################################################
# pod 関数
# 用途と世代の印を付けた作業Podを作るか、同じ構成の既存Podを再利用する。
# @param  namespace          : PVCを配置したnamespace
# @param  claim              : mountするPVCの名前
# @param  run                : 世代
# @param  writable           : 書込みを許すか
# @param  approved_item      : 本番への復元を承認した対象記録
# @param  owner              : 作業Podを記録する保守処理
# @return なし
# @note   本番への書込みは確認済みの同一PVCだけに限定する。
######################################################################################################################################################
def pod(namespace, claim, run, *, writable=False, approved_item=None, owner=None):
    if not all(re.fullmatch(r'[a-z0-9][a-z0-9.-]*', value) for value in (namespace, claim)):
        raise SetupError('作業Podの対象名が正しくありません')
    if writable and not namespace.startswith('linux-restore-'):
        if not approved_item or approved_item.get('namespace') != namespace or approved_item.get('name') != claim:
            raise SetupError('本番PVCへ書くには、確認済みの復元対象の記録が必要です')
        check_identity(approved_item)
    expected = {
        'apiVersion': 'v1', 'kind': 'Pod', 'metadata': {
            'name': POD, 'namespace': namespace,
            'annotations': {'linux-setup-purpose': 'backup-volume', 'linux-setup-run': run}
        },
        'spec': {
            'restartPolicy': 'Never', 'automountServiceAccountToken': False,
            'securityContext': {'seccompProfile': {'type': 'RuntimeDefault'}},
            'containers': [
                {
                    'name': 'volume', 'image': IMAGE, 'command': ['bash', '-ec', 'sleep infinity'],
                    'securityContext': {'runAsUser': 0, 'runAsGroup': 0, 'allowPrivilegeEscalation': False, 'readOnlyRootFilesystem': True},
                    'volumeMounts': [{'name': 'volume', 'mountPath': '/volume', 'readOnly': not writable}, {'name': 'tmp', 'mountPath': '/tmp'}]
                }
            ],
            'volumes': [{'name': 'volume', 'persistentVolumeClaim': {'claimName': claim, 'readOnly': not writable}}, {'name': 'tmp', 'emptyDir': {}}]
        }
    }
    old = kubectl('-n', namespace, 'get', 'pod', POD, '--ignore-not-found', '-o', 'json').stdout
    if old:
        current = json.loads(old)
        if owner is not None:
            owner.check_work_pod(current)
        if any(current['metadata'].get('annotations', {}).get(key) != value for key, value in expected['metadata']['annotations'].items()):
            raise SetupError('同名の別の作業Podがあります。変更しません')
        spec = current['spec']
        check_pod_safety(spec, expected['spec'])
        if (
            spec.get('hostNetwork') or spec.get('initContainers') or spec.get('volumes') != expected['spec']['volumes']
            or len(spec.get('containers', [])) != 1 or spec['containers'][0]['image'] != IMAGE
            or spec['containers'][0].get('volumeMounts') != expected['spec']['containers'][0]['volumeMounts']
        ):
            raise SetupError('作業Podのimageまたはmountが違います')
    elif owner is not None:
        owner.create_work_pod(expected)
    else:
        kubectl('create', '-f', '-', data=json.dumps(expected).encode())
    kubectl('-n', namespace, 'wait', '--for=condition=Ready', 'pod/' + POD, '--timeout=300s')


######################################################################################################################################################
# release 関数
# 世代の一致を確認して、この処理の作業Podを削除する。
# @param  namespace          : 対象namespace
# @param  run                : 世代
# @param  owner              : 作成時のUIDを記録した保守処理
# @return なし
# @note   別世代のPodは削除しない。
######################################################################################################################################################
def release(namespace, run, *, owner=None):
    if owner is not None:
        owner.release_work_pod()
        return
    current = resource('pod', POD, namespace)
    if current['metadata'].get('annotations', {}).get('linux-setup-run') != run:
        raise SetupError('削除対象の作業Podは別の保守のものです')
    kubectl('-n', namespace, 'delete', 'pod', POD, '--wait=true', '--timeout=180s')


######################################################################################################################################################
# release_readonly 関数
# 中断した退避用Podを用途・世代・読取り専用mountで照合し、UIDを条件に削除する。
# @param  namespace          : 許可されたアプリnamespace
# @param  run                : 中断世代
# @return なし
# @note   存在しなければ何もしない。書込みPodや別用途は拒否する。
######################################################################################################################################################
def release_readonly(namespace, run):
    if namespace not in NAMESPACES:
        raise SetupError('バックアップの作業Podを片付けるnamespaceが範囲外です')
    raw = kubectl('-n', namespace, 'get', 'pod', POD, '--ignore-not-found', '-o', 'json').stdout
    if not raw:
        return
    value = json.loads(raw)
    metadata, spec = value['metadata'], value['spec']
    annotation = metadata.get('annotations', {})
    claims = [v['persistentVolumeClaim'] for v in spec.get('volumes', []) if 'persistentVolumeClaim' in v]
    containers = spec.get('containers', [])
    if (
        annotation.get('linux-setup-purpose') != 'backup-volume' or annotation.get('linux-setup-run') != run
        or len(claims) != 1 or claims[0].get('readOnly') is not True or len(containers) != 1
        or containers[0].get('image') != IMAGE
        or not any(m.get('name') == 'volume' and m.get('readOnly') is True for m in containers[0].get('volumeMounts', []))
    ):
        raise SetupError('残っている作業Podがこの世代の読み取り専用Podではありません。削除しません')
    # APIの事前条件で同名の別資源の削除を防ぐ。
    uri = '/api/v1/namespaces/' + namespace + '/pods/' + POD
    options = {'apiVersion': 'v1', 'kind': 'DeleteOptions', 'preconditions': {'uid': metadata['uid']}}
    kubectl('delete', '--raw', uri, '-f', '-', data=json.dumps(options).encode())
    kubectl('-n', namespace, 'wait', '--for=delete', 'pod/' + POD, '--timeout=180s')


######################################################################################################################################################
# content_digest 関数
# 作業Podからボリュームのメタデータとファイル内容を集約したchecksumを得る。
# @param  namespace          : 作業Podがあるnamespace
# @param  script             : 照合範囲を指定する検算処理
# @return 値                  : SHA-256の文字列。不正な応答はSetupError
######################################################################################################################################################
def content_digest(namespace, script=INVENTORY):
    result = kubectl('-n', namespace, 'exec', '-i', POD, '--', 'bash', '-s', data=script.encode()).stdout.decode().strip()
    if not re.fullmatch(r'[a-f0-9]{64}', result):
        raise SetupError('PVCの内容の照合結果を確認できません')
    return result


######################################################################################################################################################
# export 関数
# 利用Podの不在と同一PVCを確認し、読取り専用で退避して前後の内容一致を確かめる。
# @param  store              : 保存先
# @param  run                : 世代
# @param  item               : PVC記録
# @param  save               : 記録を永続化する関数
# @return なし
# @note   itemへ復元容量と内容checksumを追記する。
######################################################################################################################################################
def export(store, run, item, save=lambda: None):
    check_identity(item)
    # 想定した処理を縮小できても、未知の書込み元があれば停止する。
    users = [
        p for p in resource('pods', namespace=item['namespace'])['items'] if p['metadata']['name'] != POD
        and any(v.get('persistentVolumeClaim', {}).get('claimName') == item['name'] for v in p['spec'].get('volumes', []))
    ]
    if users:
        raise SetupError('退避対象PVCを使用するPodが残っています')
    pod(item['namespace'], item['name'], run)
    size = kubectl('-n', item['namespace'], 'exec', POD, '--', 'sh', '-ec', 'du -sb /volume | cut -f1').stdout.strip()
    if not size.isdigit():
        raise SetupError('PVCの復元検査に必要な容量を確認できません')
    # 独立したCephFS試験用ボリュームの容量を実際の論理サイズから求める。
    # ファイルシステムの管理領域にも余裕を持たせる。
    item['source_bytes'] = int(size)
    item['restore_size'] = str((int(size) * 12 // 10 + 2 * 1024**3 - 1) // 1024**3) + 'Gi'
    current = content_digest(item['namespace'])
    if item.get('content_sha256', current) != current:
        raise SetupError('中断後に退避対象PVCの内容が変わっています')
    item['content_sha256'] = current
    save()
    store.export(run, item['key'], ['kubectl', '-n', item['namespace'], 'exec', POD, '--', 'tar', '--sparse', '--numeric-owner', '--acls', '--xattrs', '-cpf', '-', '-C', '/volume', '.'])
    if content_digest(item['namespace']) != item['content_sha256']:
        raise SetupError('退避中にPVCの内容が変更されました')
    release(item['namespace'], run)


######################################################################################################################################################
# restore_test 関数
# 所有印付きの独立PVCへ復元し、元の内容checksumと一致するか確認する。
# @param  store              : 復元元
# @param  run                : 世代
# @param  item               : 元PVCの記録
# @param  namespace          : 隔離した検査先
# @param  game               : 認証済みゲーム退避を初回展開して照合値を取る指定
# @return 値 : 検査用PVC名。既存データが不一致でも削除や上書きをせず停止する
######################################################################################################################################################
def restore_test(store, run, item, namespace, *, game=False):
    claim = 'check-' + hashlib.sha256(item['key'].encode()).hexdigest()[:16]
    expected = {
        'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim',
        'metadata': {'name': claim, 'namespace': namespace, 'annotations': {'linux-setup-run': run, 'linux-source-key': item['key']}},
        'spec': {'accessModes': ['ReadWriteMany'], 'storageClassName': 'cephfs-storage-class-retain', 'resources': {'requests': {'storage': item.get('restore_size', item['size'])}}}
    }
    old = kubectl('-n', namespace, 'get', 'pvc', claim, '--ignore-not-found', '-o', 'json').stdout
    if old:
        existing = json.loads(old)
        if any(existing['metadata'].get('annotations', {}).get(key) != value for key, value in expected['metadata']['annotations'].items()) or existing['spec']['storageClassName'] != 'cephfs-storage-class-retain':
            raise SetupError('復元検査用PVCが別の処理のものです')
    else:
        kubectl('create', '-f', '-', data=json.dumps(expected).encode())
    if game:
        uid = resource('pvc', claim, namespace)['metadata']['uid']
        if old and item.get('check_uid', uid) != uid:
            raise SetupError('検算済みのゲーム隔離先PVCが作り直されています')
        item['check_uid'] = uid
    pod(namespace, claim, run, writable=True)
    marker = kubectl('-n', namespace, 'exec', POD, '--', 'sh', '-ec', 'if [ -z "$(ls -A /volume)" ]; then echo empty; else echo present; fi').stdout.strip()
    if marker == b'empty':
        store.restore(run, item['key'], ['kubectl', '-n', namespace, 'exec', '-i', POD, '--', 'tar', '--numeric-owner', '--acls', '--xattrs', '-xpf', '-', '-C', '/volume'])
    digest = content_digest(namespace)
    if game and marker == b'empty' and 'content_sha256' not in item:
        item['content_sha256'] = digest
    if digest != item.get('content_sha256'):
        raise SetupError('復元検査用PVCの内容が一致しません。途中のデータは消さずに停止します')
    release(namespace, run)
    return claim
