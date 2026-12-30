######################################################################################################################################################
# ファイル   : browser_runtime.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import json
from pathlib import Path
import uuid

from apps import kubectl
from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[3]




IMAGE = 'mcr.microsoft.com/playwright/python:v1.66.1-noble@sha256:1d5f6a9023d01cfbde83df74ac04bd7993bdde2ca3533ae78d1d06db8a2bc9f2'
HERE = Path(__file__).resolve().parents[1]


######################################################################################################################################################
# run_browser 関数
# 一時Podでブラウザーを動かし、秘密は標準入力だけで渡してPodを削除する。
# @param  source             : 実行する登録済みPython本文
# @param  payload            : ブラウザーへ渡す設定
# @param  journal            : 中断後の削除に使う任意の所有記録
# @param  boundary           : 公開用namespaceの通信制限だけを調べるか
# @param  node               : 確認用Podを配置するKubernetesノード
# @return 値                  : 秘密を含まないJSON応答
######################################################################################################################################################
def run_browser(source, payload, journal=None, boundary=False, node='ubuntu-101'):
    if node not in ('ubuntu-101', 'ubuntu-201', 'ubuntu-301'):
        raise SetupError('確認用Podの配置先が予定外です')
    name = 'linux-browser-' + uuid.uuid4().hex[:16]
    namespace = 'cloudflare' if boundary else 'default'
    spec = {
        'apiVersion': 'v1', 'kind': 'Pod',
        'metadata': {'name': name, 'namespace': namespace, 'labels': {'app': 'cloudflare' if boundary else 'linux-confirmation-browser'}},
        'spec': {
            'nodeSelector': {'kubernetes.io/hostname': node, 'kubernetes.io/arch': 'amd64'},
            'tolerations': [{'key': 'node-role.kubernetes.io/control-plane', 'operator': 'Exists', 'effect': 'NoSchedule'}],
            'automountServiceAccountToken': False, 'restartPolicy': 'Never', 'activeDeadlineSeconds': 900,
            'volumes': [{'name': 'browser-memory', 'emptyDir': {'medium': 'Memory', 'sizeLimit': '256Mi'}}],
            'containers': [
                {
                    'name': 'browser', 'image': IMAGE, 'command': ['sleep', '900'],
                    'env': [{'name': 'TMPDIR', 'value': '/tmp/browser-memory'}],
                    'volumeMounts': [{'name': 'browser-memory', 'mountPath': '/tmp/browser-memory'}],
                    'resources': {'requests': {'cpu': '100m', 'memory': '256Mi'}, 'limits': {'cpu': '1', 'memory': '1Gi'}}
                }
            ]
        }
    }
    if journal is not None:
        from confirmation.recovery.confirmation_cleanup import remember
        owner = uuid.uuid4().hex
        spec['metadata']['annotations'] = {'confirmation-owner': owner}
        remember(journal, 'pod', name, namespace, owner)
    attempted = False
    try:
        attempted = True
        kubectl('create', '-f', '-', data=json.dumps(spec).encode())
        kubectl('-n', namespace, 'wait', '--for=condition=Ready', 'pod/' + name, '--timeout=300s')
        install = (
            'import subprocess,sys,tempfile; '
            'f=tempfile.NamedTemporaryFile(mode="w",suffix=".txt"); '
            'f.write(sys.stdin.read()); f.flush(); '
            'subprocess.run([sys.executable,"-m","pip","install","--disable-pip-version-check",'
            '"--require-hashes","--only-binary=:all:","-r",f.name],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)'
        )
        if not boundary:
            kubectl('-n', namespace, 'exec', '-i', name, '--', 'python3', '-c', install, data=(ROOT / 'platforms/setup/core/browser-requirements.txt').read_bytes())
        bootstrap = 'import json,sys; request=json.load(sys.stdin); exec(compile(request["source"],"browser-worker","exec"),{"payload":request["payload"]})'
        result = kubectl(
            '-n', namespace, 'exec', '-i', name, '--', 'python3', '-c', bootstrap,
            data=json.dumps({'source': source, 'payload': payload}).encode()
        )
        answer = json.loads(result.stdout)
        if not isinstance(answer, dict) or answer.get('status') != 'ok':
            raise SetupError('ブラウザーの自動操作を確認できませんでした')
        return answer
    finally:
        if attempted:
            kubectl('-n', namespace, 'delete', 'pod', name, '--ignore-not-found=true', '--wait=true', '--timeout=60s')
            remaining = kubectl('-n', namespace, 'get', 'pod', name, '--ignore-not-found=true', '-o', 'name')
            if remaining.stdout.strip():
                raise SetupError('ブラウザーの一時Podが残っています')
            if journal is not None:
                from confirmation.recovery.confirmation_cleanup import forget
                forget(journal, name)
