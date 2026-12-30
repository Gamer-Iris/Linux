######################################################################################################################################################
# ファイル   : encryption_backup.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""暗号化したSecretと同世代の鍵を退避し、隔離APIで復号を確かめる。"""
import base64
import hashlib
import json
import re
import secrets
import time

from apps import kubectl, resource
from core.automation_runtime import command
from security.control_plane_security import validate
from security.ssh_keys import SetupError




CANARY = 'linux-encryption-check'
KEY = '/etc/kubernetes/linux-security/encryption.json'
READER = 'alpine/k8s@sha256:b8b23ddaa464e75889d71fcd8581d19bcad4d0b84d42ee7532afe2806031c034'


######################################################################################################################################################
# export 関数
# 検査用Secretの保存形式を確認し、鍵とAPIの実行digestを同じ世代へ残す。
######################################################################################################################################################
def export(store, remote, run):
    from backup.backup_etcd import LIVE; from backup.backup_etcd import TLS
    raw = kubectl('-n', 'kube-system', 'get', 'secret', CANARY, '--ignore-not-found', '-o', 'json').stdout
    if not raw:
        value = {
            'apiVersion': 'v1', 'kind': 'Secret',
            'metadata': {'name': CANARY, 'namespace': 'kube-system', 'annotations': {'linux-setup-purpose': 'encryption-check'}},
            'type': 'Opaque', 'data': {'check': base64.b64encode(secrets.token_bytes(32)).decode()}
        }
        kubectl('create', '-f', '-', data=json.dumps(value).encode())
    else:
        value = json.loads(raw)
    if value['metadata'].get('annotations', {}).get('linux-setup-purpose') != 'encryption-check':
        raise SetupError('同名の暗号化検査Secretは別のものです')
    expected = base64.b64decode(value['data']['check'], validate=True)
    if len(expected) != 32:
        raise SetupError('暗号化検査Secretの形式が違います')
    raw = kubectl('-n', 'kube-system', 'exec', LIVE, '--', 'etcdctl', *TLS, 'get', '/registry/secrets/kube-system/' + CANARY, '--write-out=json').stdout
    encrypted = json.loads(raw)
    if encrypted.get('count') != 1 or not base64.b64decode(encrypted['kvs'][0]['value']).startswith(b'k8s:enc:aescbc:v1:initial:'):
        raise SetupError('Secretの保存時暗号化を確認できません')
    source = 'test -f ' + KEY + ' && test ! -L ' + KEY + '\ncat ' + KEY + '\n'
    configuration = remote.run('ubuntu-101', source, read_only=True).stdout
    validate(json.loads(configuration))
    store.export(run, 'encryption-config', ['cat'], data=configuration)
    api = resource('pod', 'kube-apiserver-ubuntu-101', 'kube-system')
    if api['spec']['nodeName'] != 'ubuntu-101' or api['metadata'].get('labels', {}).get('component') != 'kube-apiserver':
        raise SetupError('暗号化の検査対象APIが違います')
    image = api['status']['containerStatuses'][0]['imageID'].removeprefix('docker-pullable://')
    if re.fullmatch('sha256:[a-f0-9]{64}', image):
        inspected = json.loads(remote.run('ubuntu-101', 'crictl inspecti ' + image + '\n', read_only=True).stdout)
        candidates = [entry for entry in inspected['status'].get('repoDigests', []) if re.fullmatch(r'registry\.k8s\.io/kube-apiserver@sha256:[a-f0-9]{64}', entry)]
        if len(candidates) != 1:
            raise SetupError('復号検査用APIのdigestを確認できません')
        image = candidates[0]
    if not re.fullmatch(r'registry\.k8s\.io/kube-apiserver@sha256:[a-f0-9]{64}', image):
        raise SetupError('復号検査用APIは公式imageのdigest固定が必要です')
    return {'image': image, 'check_sha256': hashlib.sha256(expected).hexdigest()}


######################################################################################################################################################
# prepare 関数
# 専用PVCへ退避鍵と試験専用署名鍵を置く。本番の署名鍵は使わない。
######################################################################################################################################################
def prepare(store, run, namespace):
    from backup.backup_volumes import POD
    store.restore(run, 'encryption-config', ['kubectl', '-n', namespace, 'exec', '-i', POD, '--', 'sh', '-ec', 'umask 077; cat > /volume/encryption.json'])
    key = command(['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048']).stdout
    kubectl('-n', namespace, 'exec', '-i', POD, '--', 'sh', '-ec', 'umask 077; cat > /volume/test-signing.key', data=key)


######################################################################################################################################################
# containers 関数
# 匿名読取りを許す試験APIはPodのloopbackだけで待ち受け、外へ公開しない。
######################################################################################################################################################
def containers(record):
    if not re.fullmatch(r'registry\.k8s\.io/kube-apiserver@sha256:[a-f0-9]{64}', record['image']):
        raise SetupError('復号検査のAPI imageが固定されていません')
    args = [
        'kube-apiserver', '--bind-address=127.0.0.1', '--advertise-address=127.0.0.1', '--secure-port=6443',
        '--etcd-servers=http://127.0.0.1:2379', '--service-cluster-ip-range=10.250.0.0/24',
        '--authorization-mode=AlwaysAllow', '--anonymous-auth=true', '--disable-admission-plugins=ServiceAccount',
        '--service-account-issuer=https://restore.invalid', '--service-account-key-file=/volume/test-signing.key',
        '--service-account-signing-key-file=/volume/test-signing.key', '--encryption-provider-config=/volume/encryption.json',
        '--cert-dir=/tmp/certs', '--profiling=false'
    ]
    return [
        {
            'name': 'decrypt-api', 'image': record['image'], 'command': args,
            'volumeMounts': [{'name': 'data', 'mountPath': '/volume', 'readOnly': True}, {'name': 'api-tmp', 'mountPath': '/tmp'}],
            'resources': {'requests': {'cpu': '200m', 'memory': '512Mi'}, 'limits': {'cpu': '1', 'memory': '1Gi', 'ephemeral-storage': '256Mi'}}
        },
        {
            'name': 'reader', 'image': READER, 'command': ['sh', '-ec', 'sleep infinity'],
            'resources': {'requests': {'cpu': '10m', 'memory': '32Mi'}, 'limits': {'cpu': '100m', 'memory': '128Mi', 'ephemeral-storage': '64Mi'}}
        }
    ]


######################################################################################################################################################
# verify 関数
# 復元etcdのSecretを復元鍵で読めることを確かめ、値は表示しない。
######################################################################################################################################################
def verify(namespace, name, record):
    if not namespace.startswith('linux-restore-') or name != 'etcd-check':
        raise SetupError('復号検査の対象が違います')
    for attempt in range(60):
        answer = kubectl(
            '-n', namespace, 'exec', name, '-c', 'reader', '--', 'kubectl', '--kubeconfig=/dev/null',
            '--server=https://127.0.0.1:6443', '--insecure-skip-tls-verify=true', '--request-timeout=5s',
            '-n', 'kube-system', 'get', 'secret', CANARY, '-o', 'json', accepted=(0, 1)
        )
        if answer.returncode == 0:
            value = base64.b64decode(json.loads(answer.stdout)['data']['check'], validate=True)
            if hashlib.sha256(value).hexdigest() != record['check_sha256']:
                raise SetupError('退避した鍵で復号したSecretが一致しません')
            return
        if attempt != 59:
            time.sleep(5)
    raise SetupError('退避した鍵でSecretを復号できません')
