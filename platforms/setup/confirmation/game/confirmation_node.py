######################################################################################################################################################
# ファイル   : confirmation_node.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""固定したNodeの一時Podへ依存物を渡し、外部取得なしで動かす。"""
import base64
import concurrent.futures
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import urllib.parse
import urllib.request
import uuid

from apps import kubectl
from confirmation.recovery.confirmation_cleanup import remember; from confirmation.recovery.confirmation_cleanup import forget
from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[4]




HERE = Path(__file__).resolve().parents[1]


######################################################################################################################################################
# packages 関数
# 全依存物の配布元とintegrityを確認する。
######################################################################################################################################################
def packages():
    lock = json.loads((ROOT / 'platforms/setup/confirmation/game/clients/package-lock.json').read_text())
    result = {}
    for name, package in lock['packages'].items():
        if not name:
            continue
        url = package.get('resolved', '')
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != 'https' or parsed.hostname not in ('registry.npmjs.org', 'codeload.github.com') or parsed.username or parsed.password or parsed.query:
            raise SetupError('ゲームの依存物の配布元が不正です')
        if parsed.hostname == 'codeload.github.com' and not re.fullmatch('/PrismarineJS/prismarine-xbox-services/tar.gz/[a-f0-9]{40}', parsed.path):
            raise SetupError('ゲームの依存物のcommitが未固定です')
        integrity = package.get('integrity', '')
        if not re.fullmatch(r'sha512-[A-Za-z0-9+/]{86}==', integrity):
            raise SetupError('ゲームの依存物の検証値がありません')
        result[url] = integrity
    if not result:
        raise SetupError('ゲームの依存物がありません')
    return result


######################################################################################################################################################
# download 関数
# 公開配布物をメモリ内で照合し、実行元へ導入しない。
######################################################################################################################################################
def download(item):
    url, integrity = item
    with urllib.request.urlopen(url, timeout=30) as response:
        raw = response.read(64 * 1024 * 1024 + 1)
    if len(raw) > 64 * 1024 * 1024 or 'sha512-' + base64.b64encode(hashlib.sha512(raw).digest()).decode() != integrity:
        raise SetupError('ゲームの依存物の検証値が違います')
    return raw


######################################################################################################################################################
# policy 関数
# ゲーム口以外への通信と外部からの入場を閉じる。
######################################################################################################################################################
def policy(namespace, target):
    address = str(ipaddress.IPv4Address(target))
    return {
        'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy',
        'metadata': {'name': 'client-only', 'namespace': namespace},
        'spec': {
            'podSelector': {}, 'policyTypes': ['Ingress', 'Egress'], 'ingress': [],
            'egress': [{'to': [{'ipBlock': {'cidr': address + '/32'}}], 'ports': [{'port': 19132, 'protocol': 'TCP'}, {'port': 19132, 'protocol': 'UDP'}]}]
        }
    }


######################################################################################################################################################
# prepare 関数
# 同じ固定lockを使い、一時Podの中だけへ依存物を置く。
######################################################################################################################################################
def prepare(namespace, name='client'):
    sources = list(packages().items())

    ##################################################################################################################################################
    # node 関数
    # ファイルと依存物を標準入力で渡す。
    ##################################################################################################################################################
    def node(source, data=b''):
        return kubectl('-n', namespace, 'exec', '-i', name, '--', 'node', '-e', source, data=data)
    files = {filename: ((ROOT / {'package.json': 'platforms/setup/confirmation/game/clients/package.json', 'package-lock.json': 'platforms/setup/confirmation/game/clients/package-lock.json', 'worker.js': 'platforms/setup/confirmation/game/clients/worker.js'}[filename])).read_text(encoding='utf-8') for filename in ('package.json', 'package-lock.json', 'worker.js')}
    node("let b='';process.stdin.on('data',x=>b+=x);process.stdin.on('end',()=>{const fs=require('fs');fs.mkdirSync('/work/cache',{recursive:true});for(const [n,v] of Object.entries(JSON.parse(b)))fs.writeFileSync('/work/'+n,v)})", json.dumps(files).encode())
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        for raw in executor.map(download, sources):
            code = "let a=[];process.stdin.on('data',x=>a.push(x));process.stdin.on('end',()=>{const fs=require('fs'),p='/work/package.tgz';fs.writeFileSync(p,Buffer.concat(a));require('child_process').execFileSync('npm',['cache','add',p,'--cache','/work/cache','--ignore-scripts','--offline'],{stdio:'ignore'});fs.unlinkSync(p)})"
            node(code, raw)
    node("require('child_process').execFileSync('npm',['ci','--offline','--ignore-scripts','--no-audit','--no-fund','--cache','/work/cache'],{cwd:'/work',stdio:'ignore'})")


######################################################################################################################################################
# run 関数
# 依存物の導入先を一時Podに限定し、例外時もnamespaceを削除する。
######################################################################################################################################################
def run(payload, state):
    locks = json.loads((ROOT / 'platforms/setup/confirmation/game/confirmation-game-lock.json').read_text(encoding='utf-8'))
    image = locks.get('bedrock_image', '')
    if not re.fullmatch(r'node:[^\s]+@sha256:[a-f0-9]{64}', image) or locks['bedrock'].get('dependencies_verified') is not True:
        raise SetupError('統合版の実行環境が固定されていません')
    sources = list(packages().items())
    namespace = 'test-confirmation-' + uuid.uuid4().hex[:16]
    owner = uuid.uuid4().hex
    journal = state / 'confirmation-resources.json'
    network = policy(namespace, payload['host'])
    pod = {
        'apiVersion': 'v1', 'kind': 'Pod', 'metadata': {'name': 'client', 'namespace': namespace},
        'spec': {
            'nodeSelector': {'kubernetes.io/hostname': 'ubuntu-101', 'kubernetes.io/arch': 'amd64'},
            'tolerations': [{'key': 'node-role.kubernetes.io/control-plane', 'operator': 'Exists', 'effect': 'NoSchedule'}],
            'automountServiceAccountToken': False, 'restartPolicy': 'Never', 'activeDeadlineSeconds': 900,
            'volumes': [{'name': 'work', 'emptyDir': {'sizeLimit': '3Gi'}}],
            'containers': [
                {
                    'name': 'client', 'image': image, 'command': ['sleep', '900'],
                    'workingDir': '/work', 'volumeMounts': [{'name': 'work', 'mountPath': '/work'}],
                    'securityContext': {'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}},
                    'resources': {'requests': {'cpu': '100m', 'memory': '256Mi'}, 'limits': {'cpu': '1', 'memory': '2Gi'}}
                }
            ]
        }
    }
    remember(journal, 'namespace', namespace, '', owner)
    try:
        kubectl('create', '-f', '-', data=json.dumps({'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': namespace, 'annotations': {'confirmation-owner': owner}}}).encode())
        kubectl('create', '-f', '-', data=json.dumps(network).encode())
        kubectl('create', '-f', '-', data=json.dumps(pod).encode())
        kubectl('-n', namespace, 'wait', '--for=condition=Ready', 'pod/client', '--timeout=180s')
        actual = json.loads(kubectl('-n', namespace, 'get', 'networkpolicy', 'client-only', '-o', 'json').stdout)
        if actual.get('spec') != network['spec']:
            raise SetupError('接続前の通信制限が一致しません')
        prepare(namespace)
        result = kubectl('-n', namespace, 'exec', '-i', 'client', '--', 'node', '/work/worker.js', data=json.dumps(payload).encode())
        answer = json.loads(result.stdout)
        if answer.get('status') != 'ok' or set(answer.get('checks', {})) != {'M05-05'}:
            raise SetupError('統合版の確認結果が不正です')
        return {number: value for number, value in answer['checks'].items() if type(value) is bool}
    finally:
        kubectl('delete', 'namespace', namespace, '--ignore-not-found=true', '--wait=true', '--timeout=180s')
        if kubectl('get', 'namespace', namespace, '--ignore-not-found=true', '-o', 'name').stdout.strip():
            raise SetupError('統合版の一時namespaceが残っています')
        forget(journal, namespace)
