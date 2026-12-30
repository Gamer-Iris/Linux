######################################################################################################################################################
# ファイル   : confirmation_java.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Javaの依存物を照合して一時Podへ渡し、接続前にdecoderを確かめる。"""
import concurrent.futures
import hashlib
import io
import ipaddress
import json
from pathlib import Path
import re
import tarfile
import time
import urllib.parse
import urllib.request
import uuid

from apps import kubectl
from security.ssh_keys import SetupError
from confirmation.recovery.confirmation_cleanup import remember; from confirmation.recovery.confirmation_cleanup import forget

ROOT = Path(__file__).resolve().parents[4]




HERE = Path(__file__).resolve().parents[1]


######################################################################################################################################################
# upload 関数
# 呼出元が用意した通常ファイルだけを一時領域へ渡す。
######################################################################################################################################################
def upload(namespace, pod, files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w') as archive:
        for name, raw in files.items():
            if not re.fullmatch(r'[A-Za-z0-9_./-]+', name) or name.startswith('/') or '..' in name.split('/'):
                raise SetupError('試験ファイルの名前が不正です')
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode = len(raw), 0o600
            archive.addfile(entry, io.BytesIO(raw))
    kubectl('-n', namespace, 'exec', '-i', pod, '--', 'tar', '-xf', '-', '-C', '/work', data=buffer.getvalue())


######################################################################################################################################################
# artifact 関数
# 公式配布元の固定jarをメモリ内で照合する。
######################################################################################################################################################
def artifact(item):
    parsed = urllib.parse.urlsplit(item['url'])
    if parsed.scheme != 'https' or parsed.hostname not in ('repo.maven.apache.org', 'repo.opencollab.dev', 'maven.lenni0451.net') or parsed.username or parsed.query:
        raise SetupError('Java依存物の配布元が違います')
    request = urllib.request.Request(item['url'], headers={'User-Agent': 'confirmation-metadata/1.0'})
    with urllib.request.urlopen(request, timeout=45) as response:
        raw = response.read(64 * 1024 * 1024 + 1)
    if len(raw) > 64 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != item['sha256']:
        raise SetupError('Java依存物の検証値が違います')
    return raw


######################################################################################################################################################
# pod 関数
# 接続プログラムをubuntu-101の保存しないPodへ限定する。
######################################################################################################################################################
def pod(namespace, lock, name='java-client'):
    return {
        'apiVersion': 'v1', 'kind': 'Pod', 'metadata': {'name': name, 'namespace': namespace},
        'spec': {
            'nodeSelector': {'kubernetes.io/hostname': 'ubuntu-101', 'kubernetes.io/arch': 'amd64'},
            'tolerations': [{'key': 'node-role.kubernetes.io/control-plane', 'operator': 'Exists', 'effect': 'NoSchedule'}],
            'automountServiceAccountToken': False, 'restartPolicy': 'Never', 'activeDeadlineSeconds': 1800,
            'volumes': [{'name': 'work', 'emptyDir': {'sizeLimit': '1Gi'}}],
            'containers': [
                {
                    'name': name, 'image': lock['java_image'], 'command': ['sleep', '1800'],
                    'workingDir': '/work', 'volumeMounts': [{'name': 'work', 'mountPath': '/work'}],
                    'securityContext': {'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}},
                    'resources': {'requests': {'cpu': '100m', 'memory': '256Mi'}, 'limits': {'cpu': '1', 'memory': '2Gi'}}
                }
            ]
        }
    }


######################################################################################################################################################
# prepare 関数
# 依存物をPodにだけ置き、20通りの読出しを先に検査する。
######################################################################################################################################################
def prepare(namespace, lock, name='java-client'):
    upload(namespace, name, {'ConfirmationClient.java': (ROOT / 'platforms/setup/confirmation/game/clients/ConfirmationClient.java').read_bytes()})
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        for index, raw in enumerate(executor.map(artifact, lock['java']['dependencies'])):
            upload(namespace, name, {'lib/dependency-' + str(index) + '.jar': raw})
    kubectl('-n', namespace, 'exec', '-i', name, '--', 'java', '--class-path', '/work/lib/*', '/work/ConfirmationClient.java', data=b'{"selftest":true}')


######################################################################################################################################################
# start 関数
# ダミーの名前と接続先を標準入力で渡す。
######################################################################################################################################################
def start(namespace, request, name='java-client'):
    upload(namespace, name, {'request.json': json.dumps(request).encode()})
    script = 'cd /work\nrm -f client-state.json client-command.json\nnohup java --class-path "/work/lib/*" /work/ConfirmationClient.java <request.json >client.log 2>&1 &\n'
    kubectl('-n', namespace, 'exec', '-i', name, '--', 'sh', '-s', data=script.encode())


######################################################################################################################################################
# observe 関数
# ゲームの本文や識別子を出さず、観測値だけを読む。
######################################################################################################################################################
def observe(namespace, name='java-client'):
    raw = kubectl('-n', namespace, 'exec', name, '--', 'cat', '/work/client-state.json', accepted=(0, 1))
    if raw.returncode:
        return {}
    result = json.loads(raw.stdout)
    if set(result) != {'alive', 'step', 'spawns', 'positions', 'mode', 'world', 'markers', 'refused'}:
        raise SetupError('Java接続の応答形式が違います')
    return result


######################################################################################################################################################
# negative 関数
# 本番へ未登録の接続を送り、サーバーの明示的な拒否だけを合格にする。
######################################################################################################################################################
def negative(settings, state):
    from confirmation.game.confirmation_game import client_lock
    lock = client_lock()
    target = str(ipaddress.IPv4Address(settings['network']['service_ips']['minecraft_proxy']))
    namespace = 'test-confirmation-' + uuid.uuid4().hex[:16]
    owner = uuid.uuid4().hex
    journal = state / 'confirmation-resources.json'
    network = {
        'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy',
        'metadata': {'name': 'client-only', 'namespace': namespace},
        'spec': {
            'podSelector': {}, 'policyTypes': ['Ingress', 'Egress'], 'ingress': [],
            'egress': [{'to': [{'ipBlock': {'cidr': target + '/32'}}], 'ports': [{'port': 25565, 'protocol': 'TCP'}]}]
        }
    }
    remember(journal, 'namespace', namespace, '', owner)
    try:
        kubectl('create', '-f', '-', data=json.dumps({'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': namespace, 'annotations': {'confirmation-owner': owner}}}).encode())
        kubectl('create', '-f', '-', data=json.dumps(network).encode())
        kubectl('create', '-f', '-', data=json.dumps(pod(namespace, lock)).encode())
        kubectl('-n', namespace, 'wait', '--for=condition=Ready', 'pod/java-client', '--timeout=180s')
        actual = json.loads(kubectl('-n', namespace, 'get', 'networkpolicy', 'client-only', '-o', 'json').stdout)
        if actual.get('spec') != network['spec']:
            raise SetupError('Java接続前の制限が違います')
        prepare(namespace, lock)
        start(namespace, {'host': target, 'name': 'test_' + uuid.uuid4().hex[:10], 'negative': True})
        for _ in range(90):
            value = observe(namespace)
            if value.get('refused') is True and value.get('spawns') == 0:
                return {'M05-04': True}
            if value and (value.get('spawns', 0) > 0 or value.get('alive') is False):
                return {'M05-04': False}
            time.sleep(1)
        return {'M05-04': False}
    finally:
        kubectl('delete', 'namespace', namespace, '--ignore-not-found=true', '--wait=true', '--timeout=180s')
        if kubectl('get', 'namespace', namespace, '--ignore-not-found=true', '-o', 'name').stdout.strip():
            raise SetupError('Java試験のnamespaceが残っています')
        forget(journal, namespace)
