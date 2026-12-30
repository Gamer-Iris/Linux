######################################################################################################################################################
# ファイル   : confirmation_homepage_isolated.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""本番の部品を隔離し、保存と再作成を実際のコンテナで確認する。"""
import copy
import json
from pathlib import Path
import uuid

import yaml
from apps import kubectl
from security.ssh_keys import SetupError
from confirmation.recovery.confirmation_cleanup import remember; from confirmation.recovery.confirmation_cleanup import cleanup
from core.automation_runtime import private_write

ROOT = Path(__file__).resolve().parents[4]


######################################################################################################################################################
# finish 関数
# 中断後も専用名前空間と動的PVの不存在を確認してから回収記録を消す。
######################################################################################################################################################
def finish(state):
    from confirmation.recovery.confirmation_operations import private_json
    import re
    import time
    path = state / 'confirmation-homepage-cleanup.json'
    if not path.exists():
        return
    saved = private_json(path)
    namespace = saved['namespace']
    if not re.fullmatch('test-confirmation-[a-f0-9]{16}', namespace):
        raise SetupError('一時資源の識別子が不正です')
    if kubectl('get', 'namespace', namespace, '--ignore-not-found=true', '-o', 'name').stdout.strip():
        raise SetupError('一時名前空間が残っています')
    for attempt in range(61):
        volumes = json.loads(kubectl('get', 'pv', '-o', 'json').stdout)['items']
        if not any(row.get('spec', {}).get('claimRef', {}).get('namespace') == namespace for row in volumes):
            path.unlink()
            return
        if attempt == 60:
            raise SetupError('一時ボリュームの回収が完了していません')
        time.sleep(3)


######################################################################################################################################################
# objects 関数
# 登録済みの公開部品と保護設定だけを写し、秘密と本番ボリュームを使わない。
######################################################################################################################################################
def objects(namespace, owner):
    root = Path(__file__).resolve().parents[4]
    rows = [row for path in (root / 'platforms/kubernetes/apps/homepage').glob('*.yml') for row in yaml.safe_load_all(path.read_text(encoding='utf8')) if row]
    deployment = next(row for row in rows if row['kind'] == 'Deployment' and row['metadata']['name'] == 'homepage-information')
    original = deployment['spec']['template']['spec']
    metadata = {'namespace': namespace, 'annotations': {'confirmation-owner': owner}}
    result = []
    for name in ('homepage-information', 'homepage-configuration'):
        source = next(row for row in rows if row['kind'] == 'ConfigMap' and row['metadata']['name'] == name)
        data = source['data'] if name == 'homepage-information' else {'runtime.json': source['data']['runtime.json']}
        result.append({'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': dict(metadata, name=name), 'data': data})
    result.append({'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': dict(metadata, name='worker'), 'data': {'worker.cjs': (ROOT / 'platforms/setup/confirmation/configuration/confirmation_homepage_worker.cjs').read_text(encoding='utf8')}})
    result.append({'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy', 'metadata': dict(metadata, name='deny-all'), 'spec': {'podSelector': {}, 'policyTypes': ['Ingress', 'Egress'], 'ingress': [], 'egress': []}})
    result.append({'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim', 'metadata': dict(metadata, name='data'), 'spec': {'accessModes': ['ReadWriteOnce'], 'storageClassName': 'cephfs-storage-class', 'resources': {'requests': {'storage': '1Gi'}}}})
    container = copy.deepcopy(original['containers'][0])
    container.pop('readinessProbe', None)
    container['command'] = ['sleep', '900']
    container['volumeMounts'] = [{'name': name, 'mountPath': mount, 'readOnly': name != 'data'} for name, mount in [('code', '/code'), ('configuration', '/configuration'), ('worker', '/worker'), ('data', '/data')]]
    volumes = [{'name': name, 'configMap': {'name': source}} for name, source in [('code', 'homepage-information'), ('configuration', 'homepage-configuration'), ('worker', 'worker')]]
    volumes.append({'name': 'data', 'persistentVolumeClaim': {'claimName': 'data'}})
    pod = {'apiVersion': 'v1', 'kind': 'Pod', 'metadata': dict(metadata, name='worker'), 'spec': {'securityContext': copy.deepcopy(original['securityContext']), 'automountServiceAccountToken': False, 'restartPolicy': 'Never', 'activeDeadlineSeconds': 900, 'containers': [container], 'volumes': volumes}}
    return result, pod


######################################################################################################################################################
# owned_delete 関数
# 再作成するPodの所有印を照合し、削除完了まで待つ。
######################################################################################################################################################
def owned_delete(namespace, owner):
    actual = json.loads(kubectl('-n', namespace, 'get', 'pod', 'worker', '-o', 'json').stdout)
    if actual['metadata'].get('annotations', {}).get('confirmation-owner') != owner:
        raise SetupError('一時Podの所有印が違います')
    kubectl('-n', namespace, 'delete', 'pod', 'worker', '--wait=true', '--timeout=180s')
    if kubectl('-n', namespace, 'get', 'pod', 'worker', '--ignore-not-found=true', '-o', 'name').stdout.strip():
        raise SetupError('再作成前のPodが残っています')


######################################################################################################################################################
# run 関数
# 同じPVCへ新しいPodを接続し、全ての判定と所有物の回収が済むまで合格にしない。
######################################################################################################################################################
def run(state):
    finish(state)
    owner = uuid.uuid4().hex
    namespace = 'test-confirmation-' + owner[:16]
    journal = state / 'confirmation-resources.json'
    storage = json.loads(kubectl('get', 'storageclass', 'cephfs-storage-class', '-o', 'json').stdout)
    if storage.get('reclaimPolicy') != 'Delete' or storage.get('provisioner') != 'rook-ceph.cephfs.csi.ceph.com':
        raise SetupError('一時ボリュームを自動削除できる保存先ではありません')
    resources, pod = objects(namespace, owner)
    remember(journal, 'namespace', namespace, '', owner)
    private_write(state / 'confirmation-homepage-cleanup.json', json.dumps({'namespace': namespace}))
    passed = True
    try:
        root = Path(__file__).resolve().parents[4]
        production_namespace = yaml.safe_load((root / 'platforms/kubernetes/apps/namespaces/homepage-namespace.yml').read_text(encoding='utf8'))
        version = production_namespace['metadata']['labels']['pod-security.kubernetes.io/enforce-version']
        ns = {'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': namespace, 'annotations': {'confirmation-owner': owner}, 'labels': {'pod-security.kubernetes.io/enforce': 'restricted', 'pod-security.kubernetes.io/enforce-version': version}}}
        kubectl('create', '-f', '-', data=json.dumps(ns).encode())
        for item in resources:
            kubectl('create', '-f', '-', data=json.dumps(item).encode())
        for phase in ('save', 'reopen'):
            kubectl('create', '-f', '-', data=json.dumps(pod).encode())
            kubectl('-n', namespace, 'wait', '--for=condition=Ready', 'pod/worker', '--timeout=300s')
            raw = kubectl('-n', namespace, 'exec', 'worker', '--', 'node', '/worker/worker.cjs', phase, owner).stdout
            answer = json.loads(raw)
            expected = {'save', 'images', 'password', 'signature', 'decode', 'boundaries', 'audience'} if phase == 'save' else {'persisted'}
            passed = passed and answer.get('run') == owner and answer.get('phase') == phase and set(answer.get('checks', {})) == expected and all(value is True for value in answer['checks'].values())
            owned_delete(namespace, owner)
    finally:
        cleanup(journal)
        finish(state)
    return {'W01-18': passed}
