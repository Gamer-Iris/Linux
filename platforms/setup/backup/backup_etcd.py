######################################################################################################################################################
# ファイル   : backup_etcd.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Snapshot the controller's etcd and recover into a network-isolated test Pod."""
import json
import re

from backup import encryption_backup
from network import calico_pools
from apps import kubectl, resource
from security.ssh_keys import SetupError
from backup.backup_volumes import pod; from backup.backup_volumes import release; from backup.backup_volumes import POD




LIVE = 'etcd-ubuntu-101'
TLS = [
    '--endpoints=https://127.0.0.1:2379', '--cacert=/etc/kubernetes/pki/etcd/ca.crt',
    '--cert=/etc/kubernetes/pki/etcd/healthcheck-client.crt', '--key=/etc/kubernetes/pki/etcd/healthcheck-client.key'
]


######################################################################################################################################################
# export 関数
# 稼働中etcdのsnapshotを取得・検査し、同じ世代の暗号化保存へ転送する。
# @param  store              : 世代を管理する暗号化バックアップ保存先
# @param  remote             : 既知nodeだけへ接続する実行器
# @param  run                : 退避世代の識別子
# @param  settings           : Podの割当て範囲を含む構築設定
# @return dict               : 復元に使うimage digestとsnapshotの状態
# @error 対象Pod・image・snapshotの内容を確認できなければ停止する。
######################################################################################################################################################
def export(store, remote, run, settings):
    current = resource('pod', LIVE, 'kube-system')
    if current['spec']['nodeName'] != 'ubuntu-101' or current['metadata'].get('labels', {}).get('component') != 'etcd':
        raise SetupError('etcdの対象がubuntu-101のstatic Podではありません')
    statuses = current['status']['containerStatuses']
    if len(statuses) != 1:
        raise SetupError('etcdの実行imageを確認できません')
    image = statuses[0]['imageID'].removeprefix('docker-pullable://')
    if re.fullmatch(r'sha256:[a-f0-9]{64}', image):
        inspected = json.loads(remote.run('ubuntu-101', 'crictl inspecti ' + image + '\n', read_only=True).stdout)
        digests = [value for value in inspected['status'].get('repoDigests', []) if re.fullmatch(r'registry\.k8s\.io/etcd@sha256:[a-f0-9]{64}', value)]
        if len(digests) != 1:
            raise SetupError('etcdの実行imageの配布元digestを確認できません')
        image = digests[0]
    if not re.fullmatch(r'registry\.k8s\.io/etcd@sha256:[a-f0-9]{64}', image):
        raise SetupError('etcdのimageIDが固定digestではありません')
    cidr = settings['kubernetes']['pod_network_cidr']
    encryption = encryption_backup.export(store, remote, run)
    path = '/var/lib/etcd/linux-backups/' + run + '.db'
    remote.run('ubuntu-101', 'install -d -m 700 /var/lib/etcd/linux-backups\n')
    exists = remote.run('ubuntu-101', f'if [ -f {path} ]; then echo present; else echo absent; fi\n', read_only=True).stdout.strip()
    if exists == b'absent':
        kubectl('-n', 'kube-system', 'exec', LIVE, '--', 'etcdctl', *TLS, 'snapshot', 'save', path)
    status = json.loads(kubectl('-n', 'kube-system', 'exec', LIVE, '--', 'etcdutl', 'snapshot', 'status', path, '--write-out=json').stdout)
    if type(status.get('revision')) is not int or status.get('totalKey', 0) < 1:
        raise SetupError('etcd snapshotの内容を確認できません')
    argv, data = remote.source('ubuntu-101', f'[ ! -L {path} ]\ncat -- {path}\n', read_only=True)
    store.export(run, 'etcd', argv, data=data)
    return {'image': image, 'snapshot': status, 'pod_cidr': cidr, 'encryption': encryption}


######################################################################################################################################################
# restore_test 関数
# snapshotを検査専用PVCへ復元し、隔離したetcdの起動と内容を確かめる。
# @param  store              : 暗号化した世代を読み出す保存先
# @param  run                : 検査する退避世代
# @param  etcd               : 退避時に記録したimageとsnapshotの状態
# @param  namespace          : linux-restore-で始まる検査専用namespace
# @param  evidence           : 対象別の実測を保存する辞書。省略時は照合だけ行う。
# @return str                : 起動して検査したetcd Pod名
# @error 既存検査資源の所有者違い、起動失敗、復元内容やrevisionの不一致で停止する。
######################################################################################################################################################
def restore_test(store, run, etcd, namespace, *, evidence=None):
    if not namespace.startswith('linux-restore-'):
        raise SetupError('etcdの復元検査先が専用namespaceではありません')
    if not re.fullmatch(r'registry\.k8s\.io/etcd@sha256:[a-f0-9]{64}', etcd.get('image', '')):
        raise SetupError('復元用etcdのimageIDが固定digestではありません')
    name = 'etcd-check'
    annotation = {'linux-setup-run': run, 'linux-setup-purpose': 'etcd-restore'}
    claim = {
        'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim', 'metadata': {'name': name, 'namespace': namespace, 'annotations': annotation},
        'spec': {'accessModes': ['ReadWriteOnce'], 'storageClassName': 'cephfs-storage-class-retain', 'resources': {'requests': {'storage': '16Gi'}}}
    }
    old = kubectl('-n', namespace, 'get', 'pvc', name, '--ignore-not-found', '-o', 'json').stdout
    if old:
        value = json.loads(old)
        if any(value['metadata'].get('annotations', {}).get(key) != item for key, item in annotation.items()):
            raise SetupError('同名のetcd復元PVCは別の処理のものです')
    else:
        kubectl('create', '-f', '-', data=json.dumps(claim).encode())
    peer = 'http://127.0.0.1:2380'
    init = [
        'etcdutl', 'snapshot', 'restore', '/volume/snapshot.db', '--data-dir=/volume/restored', '--name=restore',
        '--initial-cluster=restore=' + peer, '--initial-advertise-peer-urls=' + peer, '--initial-cluster-token=' + run,
        '--bump-revision=1000000000', '--mark-compacted'
    ]
    main = [
        'etcd', '--data-dir=/volume/restored', '--name=restore', '--listen-client-urls=http://127.0.0.1:2379',
        '--advertise-client-urls=http://127.0.0.1:2379', '--listen-peer-urls=' + peer, '--initial-advertise-peer-urls=' + peer,
        '--initial-cluster=restore=' + peer, '--initial-cluster-token=' + run
    ]
    value = {
        'apiVersion': 'v1', 'kind': 'Pod', 'metadata': {'name': name, 'namespace': namespace, 'annotations': annotation},
        'spec': {
            'restartPolicy': 'Never', 'automountServiceAccountToken': False,
            'initContainers': [{'name': 'restore', 'image': etcd['image'], 'command': init, 'volumeMounts': [{'name': 'data', 'mountPath': '/volume'}]}],
            'containers': [{'name': 'etcd', 'image': etcd['image'], 'command': main, 'volumeMounts': [{'name': 'data', 'mountPath': '/volume'}]}] + encryption_backup.containers(etcd['encryption']),
            'volumes': [{'name': 'data', 'persistentVolumeClaim': {'claimName': name}}, {'name': 'api-tmp', 'emptyDir': {'sizeLimit': '256Mi'}}]
        }
    }
    existing = kubectl('-n', namespace, 'get', 'pod', name, '--ignore-not-found', '-o', 'json').stdout
    if not existing:
        pod(namespace, name, run, writable=True)
        exists = kubectl('-n', namespace, 'exec', POD, '--', 'sh', '-ec', 'if [ -e /volume/snapshot.db ]; then echo present; else echo absent; fi').stdout.strip()
        if exists == b'absent':
            store.restore(run, 'etcd', ['kubectl', '-n', namespace, 'exec', '-i', POD, '--', 'sh', '-ec', 'umask 077; set -C; cat > /volume/snapshot.db'])
        encryption_backup.prepare(store, run, namespace)
        release(namespace, run)
        kubectl('create', '-f', '-', data=json.dumps(value).encode())
    else:
        actual = json.loads(existing)
        spec = actual['spec']
        from backup.backup_volumes import check_pod_safety
        check_pod_safety(spec, value['spec'])
        if (
            any(actual['metadata'].get('annotations', {}).get(key) != item for key, item in annotation.items())
            or spec.get('hostNetwork') or spec.get('automountServiceAccountToken') is not False
            or spec.get('volumes') != value['spec']['volumes']
            or any(
                len(spec.get(key, [])) != len(value['spec'][key]) or any(
                    actual_container.get(field) != expected_container.get(field)
                    for actual_container, expected_container in zip(spec[key], value['spec'][key])
                    for field in ('name', 'image', 'command', 'volumeMounts', 'resources')
                ) for key in ('containers', 'initContainers')
            )
        ):
            raise SetupError('etcd復元検査Podの対象が違います')
    kubectl('-n', namespace, 'wait', '--for=condition=Ready', 'pod/' + name, '--timeout=300s')
    kubectl('-n', namespace, 'exec', name, '-c', 'etcd', '--', 'etcdctl', '--endpoints=http://127.0.0.1:2379', 'endpoint', 'health')
    raw = kubectl('-n', namespace, 'exec', name, '-c', 'etcd', '--', 'etcdctl', '--endpoints=http://127.0.0.1:2379', 'get', '/registry/namespaces/kube-system', '--write-out=json').stdout
    result = json.loads(raw)
    if result.get('count') != 1 or result['header']['revision'] < etcd['snapshot']['revision'] + 1000000000:
        raise SetupError('etcdの復元後の内容またはrevisionを確認できません')
    encryption_backup.verify(namespace, name, etcd['encryption'])
    verify_pools(namespace, name, etcd['pod_cidr'])
    if evidence is not None:
        evidence['revision'] = result['header']['revision']
        evidence['isolated_api'] = dict(pool_count=2, pools_match=True, secret_decrypted=True)
    return name


######################################################################################################################################################
# verify_pools 関数
# 検査用PodのAPIで通常用と管理用の割当てを確認する。
######################################################################################################################################################
def verify_pools(namespace, name, cidr):
    if not namespace.startswith('linux-restore-') or name != 'etcd-check':
        raise SetupError('IPPoolの復元検査先が違います')

    ##################################################################################################################################################
    # restored 関数
    # 復元したAPIだけを使い、退避時のPod範囲と照合する。
    ##################################################################################################################################################
    def restored(kind, name_arg=None, namespace_arg=None):
        path = '/apis/crd.projectcalico.org/v1/ippools'
        if kind == 'configmap':
            path = '/api/v1/namespaces/' + namespace_arg + '/configmaps/' + name_arg
        result = kubectl(
            '-n', namespace, 'exec', name, '-c', 'reader', '--', 'kubectl', '--kubeconfig=/dev/null',
            '--server=https://127.0.0.1:6443', '--insecure-skip-tls-verify=true', '--request-timeout=10s', 'get', '--raw', path
        )
        return json.loads(result.stdout)
    calico_pools.verify(cidr, restored)
