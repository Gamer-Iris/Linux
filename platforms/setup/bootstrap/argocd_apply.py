######################################################################################################################################################
# ファイル   : argocd_apply.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""登録済みmainのcommitとアプリごとの配備先を固定して適用する。"""
from pathlib import Path
import sys
import argparse
import json
import copy
import re

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

import yaml
from core.automation_runtime import command
from core import worker_placement as placement
from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[3]




SERVER = 'https://kubernetes.default.svc'
CHARTS = {'rook-release': 'rook_chart', 'csi-driver-smb': 'smb_csi_chart', 'monitoring': 'monitoring_chart', 'sealed-secrets': 'sealed_secrets_chart'}
DESTINATIONS = {
    'namespaces': ['namespaces'], 'csi-driver-smb': ['kube-system'],
    'storages': ['storages'], 'sealed-secrets': ['sealed-secrets'],
    'rook-release': ['rook-ceph'], 'cloudflare': ['cloudflare'],
    'coredns': ['kube-system'], 'mariadb-phpmyadmin': ['mariadb-phpmyadmin'],
    'metallb': ['metallb-system'], 'minecraft': ['minecraft'],
    'monitoring': ['monitoring', 'kube-system'], 'monitoring-rules': ['monitoring'],
    'navidrome': ['navidrome'], 'homepage': ['homepage'],
}
RBAC = [('rbac.authorization.k8s.io', 'ClusterRole'), ('rbac.authorization.k8s.io', 'ClusterRoleBinding')]
CRD = [('apiextensions.k8s.io', 'CustomResourceDefinition')]
CLUSTER_KINDS = {
    'namespaces': [('', 'Namespace')],
    'storages': [('', 'PersistentVolume'), ('storage.k8s.io', 'StorageClass')],
    'csi-driver-smb': RBAC + [('storage.k8s.io', 'CSIDriver')],
    'sealed-secrets': RBAC + CRD,
    'rook-release': RBAC + CRD,
    'monitoring': RBAC + CRD + [
        ('admissionregistration.k8s.io', 'MutatingWebhookConfiguration'),
        ('admissionregistration.k8s.io', 'ValidatingWebhookConfiguration'),
    ],
}


######################################################################################################################################################
# approved_revision 関数
# 未登録変更、別branch、取得済みmainと異なるcommitを拒否する。
######################################################################################################################################################
def approved_revision():
    ##################################################################################################################################################
    # git 関数
    # リポジトリの識別情報だけを読み取る。
    ##################################################################################################################################################
    def git(*args):
        return command(['git', *args], cwd=ROOT).stdout.decode().strip()
    revision = git('rev-parse', 'HEAD')
    if (
        not re.fullmatch('[a-f0-9]{40}', revision) or git('branch', '--show-current') != 'main'
        or git('rev-parse', 'origin/main') != revision
        or git('status', '--porcelain', '--untracked-files=normal')
    ):
        raise SetupError('配備には未登録変更のない取得済みmainのcommitが必要です')
    return revision


######################################################################################################################################################
# prepare 関数
# ApplicationのGit参照を固定し、専用Projectの許可範囲を作る。
######################################################################################################################################################
def prepare(application, revision):
    app = copy.deepcopy(application)
    name = app['metadata']['name']
    spec = app['spec']
    if (
        app.get('kind') != 'Application' or name not in DESTINATIONS
        or app['metadata'].get('namespace') != 'argocd'
        or spec['destination'] != {'server': SERVER, 'namespace': DESTINATIONS[name][0]}
        or not re.fullmatch('[a-f0-9]{40}', revision)
    ):
        raise SetupError('Applicationの配備先が許可範囲と違います')
    sources = spec.get('sources', [spec.get('source')])
    repositories = []
    for source in sources:
        if not isinstance(source, dict) or not str(source.get('repoURL', '')).startswith('https://'):
            raise SetupError('Applicationの取得元が正しくありません')
        repositories.append(source['repoURL'])
        if 'chart' not in source:
            if not re.fullmatch(r'https://github\.com/[A-Za-z0-9_.-]+/Linux\.git', source['repoURL']):
                raise SetupError('Gitの取得元がLinuxリポジトリではありません')
            source['targetRevision'] = revision
    project_name = 'linux-' + name
    spec['project'] = project_name
    project = {
        'apiVersion': 'argoproj.io/v1alpha1', 'kind': 'AppProject',
        'metadata': {'name': project_name, 'namespace': 'argocd'},
        'spec': {
            'sourceRepos': sorted(set(repositories)),
            'destinations': [{'server': SERVER, 'namespace': ns} for ns in DESTINATIONS[name]],
            'clusterResourceWhitelist': [{'group': group, 'kind': kind} for group, kind in CLUSTER_KINDS.get(name, [])],
            'namespaceResourceBlacklist': [
                {'group': 'argoproj.io', 'kind': 'Application'},
                {'group': 'argoproj.io', 'kind': 'ApplicationSet'},
                {'group': 'argoproj.io', 'kind': 'AppProject'},
            ],
        },
    }
    return project, app


######################################################################################################################################################
# prepare_workers 関数
# 配備前に制御機のtaintを読み、Paper専用の優先度を作成して照合する。
######################################################################################################################################################
def prepare_workers():
    nodes = json.loads(command(['kubectl', 'get', 'nodes', '-o', 'json']).stdout)['items']
    if not placement.protected(nodes):
        raise SetupError('制御機のNoScheduleまたはworkerのホスト名を確認できません')
    get = ['kubectl', 'get', 'priorityclass', placement.PRIORITY, '-o', 'json']
    raw = command([*get, '--ignore-not-found']).stdout
    if not raw.strip():
        value = {
            'apiVersion': 'scheduling.k8s.io/v1', 'kind': 'PriorityClass',
            'metadata': {'name': placement.PRIORITY}, 'value': placement.VALUE,
            'globalDefault': False, 'preemptionPolicy': 'PreemptLowerPriority',
        }
        command(['kubectl', 'create', '-f', '-'], data=json.dumps(value).encode())
        raw = command(get).stdout
    current = json.loads(raw)
    if (
        current['metadata']['name'] != placement.PRIORITY or current.get('value') != placement.VALUE
        or current.get('globalDefault') or current.get('preemptionPolicy') != 'PreemptLowerPriority'
    ):
        raise SetupError('Paperの優先度が一致しません')


######################################################################################################################################################
# verify_chart 関数
# 自動同期が始まる前に索引と配布物を台帳に照らす。
######################################################################################################################################################
def verify_chart(app, lock):
    from urllib.parse import urljoin
    from versions import version_sources as sources
    key = CHARTS[app['metadata']['name']]
    origin = lock['sources']['versions/' + key]
    version = lock['versions'][key]
    spec = app['spec']
    chart, = [item for item in spec.get('sources', [spec.get('source')]) if 'chart' in item]
    if (
        chart['repoURL'].rstrip('/') + '/index.yaml' != origin['index']
        or chart['chart'] != origin['chart'] or chart['targetRevision'] != version
    ):
        raise SetupError('chartの取得先または版が台帳と違います')
    record = lock['upgrade_artifacts'].get(key)
    audit = lock['audit']['images'][key]
    if not record and audit['version'] != version:
        raise SetupError('chartの固定版の検証値がありません')
    expected = (record or audit)['sha256']
    url = record.get('url') if record else None
    index = yaml.safe_load(sources.fetch(origin['index'], limit=32 * 1024 * 1024))
    row, = [item for item in index['entries'][origin['chart']] if item['version'] == version]
    current = urljoin(origin['index'], row['urls'][0])
    if (url and current != url) or not isinstance(row.get('digest'), str) or row['digest'].removeprefix('sha256:') != expected:
        raise SetupError('chartの配布先または検証値が変わりました')
    sources.artifact(current, expected)


######################################################################################################################################################
# main 関数
# 所定のmanifestだけを読み、Projectが成功した後にApplicationを適用する。
######################################################################################################################################################
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=('1', '2', '3'))
    parser.add_argument('--only', choices=sorted(DESTINATIONS))
    args = parser.parse_args(argv)
    revision = approved_revision()
    path = ROOT / 'platforms/kubernetes' / f'argo-cd-apps-deployment{args.stage}.yml'
    if path.is_symlink():
        raise SetupError('配備するmanifestがsymlinkです')
    documents = [doc for doc in yaml.safe_load_all(path.read_text(encoding='utf-8')) if doc]
    if args.only:
        documents = [doc for doc in documents if doc.get('metadata', {}).get('name') == args.only]
    if not documents:
        raise SetupError('配備対象のApplicationがありません')
    prepared = [prepare(doc, revision) for doc in documents]
    if any(app['metadata']['name'] in ('minecraft', 'cloudflare') for _, app in prepared):
        prepare_workers()
    for _, app in prepared:
        if app['metadata']['name'] in CHARTS:
            verify_chart(app, json.loads((ROOT / 'platforms/settings/versions.lock.json').read_bytes()))
    for index in (0, 1):
        body = yaml.safe_dump_all([pair[index] for pair in prepared], sort_keys=False).encode()
        command(['kubectl', 'apply', '-f', '-'], data=body)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('配備先、commitまたはchartの検証値を確認できませんでした')
