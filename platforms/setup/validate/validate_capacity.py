######################################################################################################################################################
# ファイル   : validate_capacity.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Conservative requests budget for two workers; no API or secret settings access."""
from decimal import Decimal
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import yaml
from core.manifest_paths import is_manifest_path
from core import worker_placement as rules

ROOT = Path(__file__).resolve().parents[3]


######################################################################################################################################################
# quantity 関数
# Kubernetesの資源量をCPUのmillicoreまたはメモリMiBへそろえる。
# @param  value              : 資源量
# @param  cpu                : CPUとして読む場合True
# @return 値                  : 換算後の数値
######################################################################################################################################################
def quantity(value, cpu=False):
    text = str(value)
    if cpu:
        return float(Decimal(text[:-1]) if text.endswith('m') else Decimal(text) * 1000)
    for suffix, multiplier in [('Gi', 1024), ('Mi', 1), ('Ki', 1 / 1024), ('G', 1e9 / 2**20), ('M', 1e6 / 2**20)]:
        if text.endswith(suffix):
            return float(Decimal(text[:-len(suffix)])) * multiplier
    return float(Decimal(text)) / 2**20


######################################################################################################################################################
# request 関数
# CPUとメモリの両方に正のrequestsがあることを確認する。
# @param  resources          : コンテナのresources設定
# @return 値 : CPU millicoreとメモリMiBの組。欠落・非正数はValueError
######################################################################################################################################################
def request(resources):
    values = resources.get('requests', {})
    cpu, memory = quantity(values.get('cpu', 0), True), quantity(values.get('memory', 0))
    if cpu <= 0 or memory <= 0:
        raise ValueError('CPU/memory requests must both be positive')
    return cpu, memory


######################################################################################################################################################
# pod_requests 関数
# 通常コンテナの合計と逐次initContainerの最大値からPod要求を求める。
# @param  spec               : Pod仕様
# @return 値                  : CPUとメモリの要求量の一覧
######################################################################################################################################################
def pod_requests(spec):
    total = [0, 0]
    for container in spec['containers']:
        values = request(container.get('resources', {}))
        total = [a + b for a, b in zip(total, values)]
    for container in spec.get('initContainers', []):
        values = request(container.get('resources', {}))
        total = [max(a, b) for a, b in zip(total, values)]
    return total


######################################################################################################################################################
# calculate 関数
# 公開予定のconnectorや定期Jobも含め、アプリと基盤の要求量を計上する。
# @param  root               : リポジトリのルート
# @return 値                  : 名前・個数・要求量・固定nodeの集計行
######################################################################################################################################################
def calculate(root=ROOT):
    k = root / 'platforms/kubernetes'
    rows = []

    ##################################################################################################################################################
    # add 関数
    # 同種コンポーネントの個数を掛けて集計行へ加える。
    # @param  label              : 識別名
    # @param  values             : CPUとメモリ
    # @param  count              : 個数
    # @return なし
    # @note   （rowsへ追加）
    ##################################################################################################################################################
    def add(label, values, count=1):
        rows.append({'name': label, 'count': count, 'cpu_m': values[0] * count, 'memory_Mi': values[1] * count})

    ##################################################################################################################################################
    # load 関数
    # Kubernetes資材内の単一YAMLを値として読む。
    # @param  path               : 資材内の相対パス
    # @return 値                  : YAMLの値
    ##################################################################################################################################################
    def load(path):
        return yaml.safe_load((k / path).read_text(encoding='utf-8'))
    for path in sorted((k / 'apps').rglob('*.yml')):
        if not is_manifest_path(path, k / 'apps'):
            continue
        for doc in yaml.safe_load_all(path.read_text(encoding='utf-8')):
            if not isinstance(doc, dict): continue
            kind = doc.get('kind')
            if kind in ('Deployment', 'StatefulSet', 'DaemonSet', 'CronJob', 'Job'):
                spec = doc['spec']
                if kind == 'CronJob': spec = spec['jobTemplate']['spec']
                count = 2 if kind == 'DaemonSet' else spec.get('replicas', 1)
                # 将来使う公開コネクターと全CronJobを同時に計上する。
                if doc['metadata']['name'] == 'cloudflare': count = 1
                add(doc['metadata']['name'], pod_requests(spec['template']['spec']), count)
                name = doc['metadata']['name']
                if name in (*rules.PAPERS, 'minecraft-proxy', 'cloudflare'):
                    if not rules.placement_valid(name, spec['template']):
                        raise ValueError('Invalid scheduling policy: ' + name)
                    if name in rules.PAPERS:
                        rows[-1]['priority'] = spec['template']['spec']['priorityClassName']
                rows[-1]['node'] = spec['template']['spec'].get('nodeSelector', {}).get('kubernetes.io/hostname')
    argo = load('apps/argo-cd/argo-cd-custom.yml')
    for key in ('controller', 'server', 'redis', 'applicationSet', 'notifications', 'redisSecretInit'):
        add('argocd/' + key, request(argo[key]['resources']))
    for key, init in [('repoServer', 'copyutil'), ('dex', 'initImage')]:
        add('argocd/' + key, [max(a, b) for a, b in zip(request(argo[key]['resources']), request(argo[key][init]['resources']))])
    mon = load('apps/monitoring/values.yml')
    for key, sub in [('prometheus', 'prometheusSpec'), ('alertmanager', 'alertmanagerSpec')]:
        add(key, request(mon[key][sub]['resources']))
    for key in ('grafana', 'prometheusOperator', 'kube-state-metrics'):
        add(key, request(mon[key]['resources']))
    add('grafana/sidecars', request(mon['grafana']['sidecar']['resources']), 2)
    add('node-exporter', request(mon['prometheus-node-exporter']['resources']), 2)
    add('config-reloader', request(mon['prometheusOperator']['prometheusConfigReloader']['resources']), 2)
    add('admission-jobs', request(mon['prometheusOperator']['admissionWebhooks']['patch']['resources']), 2)
    metal = load('apps/metallb/helm/metallb-custom.yml')
    add('metallb/controller', request(metal['controller']['resources']))
    add('metallb/speaker', request(metal['speaker']['resources']), 2)
    frr = metal['frr-k8s']['frrk8s']
    values = request(frr['resources'])
    for key in ('frr', 'reloader', 'frrMetrics', 'frrStatus'):
        values = [a + b for a, b in zip(values, request(frr[key]['resources']))]
    for child in frr['initContainers'].values():
        values = [max(a, b) for a, b in zip(values, request(child['resources']))]
    add('frr-k8s', values, 2)
    csi = load('apps/rook-ceph/ceph-csi-custom.yml')['spec']['driverSpecDefaults']
    # 任意のサイドカー、CephFSとRBD、ワーカー二台と制御用レプリカ二つを全て含める。
    for group, count in [('nodePlugin', 4), ('controllerPlugin', 4)]:
        values = [0, 0]
        for resource in csi[group]['resources'].values():
            values = [a + b for a, b in zip(values, request(resource))]
        add('ceph-csi/' + group, values, count)
    applications = list(yaml.safe_load_all((k / 'argo-cd-apps-deployment2.yml').read_text(encoding='utf-8')))
    sealed = next(d for d in applications if d['metadata']['name'] == 'sealed-secrets')
    add('sealed-secrets', request(yaml.safe_load(sealed['spec']['source']['helm']['values'])['resources']))
    # 固定チャートの既定値としてRook、CSIオペレーター、SMBの制御用とワーカー二台分のPodを計上する。
    add('rook-and-smb-chart-defaults', (310, 392))
    for name, count in [('calico-node', 2), ('calico-kube-controllers', 1), ('kube-proxy', 2)]:
        add(name, pod_requests(load('apps/' + ('kube-proxy' if name == 'kube-proxy' else 'calico') + '/' + name + '-resources.yml')['spec']['template']['spec']), count)
    add('coredns', (100, 70), 2)
    return rows


######################################################################################################################################################
# placement 関数
# OS予約とeviction分を引き、Paperの分離と常駐処理を含むnode別の余裕を調べる。
# @param  rows               : 集計行
# @param  settings           : VM設定
# @param  reverse            : 2台の割当順を逆にするか
# @return 値 : nodeごとの割当可能量・requests・配置名。不足時はValueError
######################################################################################################################################################
def placement(rows, settings, *, reverse=False):
    config = yaml.safe_load((ROOT / 'platforms/setup/roles/control_plane/templates/kubeadm_config.yaml.j2').read_text(encoding='utf-8').rsplit('---', 1)[1])
    reserved_cpu = sum(quantity(config[k]['cpu'], True) for k in ('systemReserved', 'kubeReserved'))
    reserved_memory = sum(quantity(config[k]['memory']) for k in ('systemReserved', 'kubeReserved')) + quantity(config['evictionHard']['memory.available'])
    vms = {v['name']: v for v in settings['proxmox']['vms']}
    nodes = {}
    for name in ('ubuntu-101', 'ubuntu-201', 'ubuntu-301'):
        vm = vms[name]
        nodes[name] = {
            'allocatable': [vm['cores'] * 1000 - reserved_cpu, vm['memory'] - reserved_memory],
            'requests': [0, 0], 'pods': []
        }

    ##################################################################################################################################################
    # put 関数
    # 指定nodeへ要求を加え、余裕が不足したらその場で止める。
    # @param  name               : node名
    # @param  label              : 識別名
    # @param  cpu                : CPU要求
    # @param  memory             : メモリ要求
    # @return なし
    # @note   （nodesを更新）
    ##################################################################################################################################################
    def put(name, label, cpu, memory):
        node = nodes[name]
        node['requests'][0] += cpu
        node['requests'][1] += memory
        node['pods'].append(label)
        if any(used > available * .9 for used, available in zip(node['requests'], node['allocatable'])):
            raise ValueError('Node requests leave less than 10 percent headroom: ' + name)
    daemonsets = {'node-exporter', 'metallb/speaker', 'frr-k8s', 'ceph-csi/nodePlugin', 'calico-node', 'kube-proxy'}
    fixed = [row for row in rows if row.get('name') in daemonsets]
    put(
        'ubuntu-101', 'daemonsets-and-control-plane', 650 + 30 + sum(x['cpu_m']/2 for x in fixed),
        2048 + 60 + sum(x['memory_Mi']/2 for x in fixed)
    )
    workers = rules.WORKERS[::-1] if reverse else rules.WORKERS
    papers = [row['name'] for row in rows if row.get('name') in rules.PAPERS]
    if sorted(papers) != list(rules.PAPERS):
        raise ValueError('Both Paper deployments are required')
    movable = []
    for row in rows:
        label = row.get('name', 'unknown')
        cpu, memory = row['cpu_m'], row['memory_Mi']
        if label in daemonsets:
            for name in ('ubuntu-201', 'ubuntu-301'): put(name, label, cpu / 2, memory / 2)
        elif label in rules.PAPERS:
            if row.get('node') or row.get('count') != 1 or row.get('priority') != rules.PRIORITY:
                raise ValueError('Paper must be movable with preemption')
            put(workers[rules.PAPERS.index(label)], label, cpu, memory)
        elif row.get('node'):
            if row['node'] not in nodes: raise ValueError('Unknown fixed node')
            put(row['node'], label, cpu, memory)
        elif label == 'rook-and-smb-chart-defaults':
            for name in ('ubuntu-201', 'ubuntu-301'): put(name, 'smb-node', 30, 60)
            movable.append((label, cpu - 60, memory - 120))
        else:
            # サイドカーとレプリカにも余裕を持たせ、集計単位を分割しない。
            movable.append((label, cpu, memory))
    # 常駐分とPaperに、移動可能な全Podが先に集まった場合の要求量を加える。
    for name in workers:
        nodes[name]['concentrated'] = [
            used + sum(item[index] for item in movable)
            for index, used in enumerate(nodes[name]['requests'], 1)
        ]
    for label, cpu, memory in sorted(movable, key=lambda x: (-x[1], -x[2], x[0])):
        candidates = [
            name for name in ('ubuntu-201', 'ubuntu-301')
            if all(u + v <= a * .9 for u, v, a in zip(nodes[name]['requests'], (cpu, memory), nodes[name]['allocatable']))
        ]
        if not candidates: raise ValueError('No node placement with 10 percent headroom')
        name = min(candidates, key=lambda n: (nodes[n]['requests'][0], nodes[n]['requests'][1], n))
        put(name, label, cpu, memory)
    return nodes


######################################################################################################################################################
# verify 関数
# node別に配置できることを確認して全体の合計を返す。
# @param  rows               : 集計行
# @param  settings           : VM設定
# @return 値                  : CPU millicoreとメモリMiBの全体合計
######################################################################################################################################################
def verify(rows, settings):
    placement(rows, settings)
    placement(rows, settings, reverse=True)
    return {'cpu_m': sum(row['cpu_m'] for row in rows), 'memory_Mi': sum(row['memory_Mi'] for row in rows)}


######################################################################################################################################################
# main 関数
# 雛形で容量を検査し、全体・内訳・node別の結果をJSONで出力する。
# @param  -
# @return なし
# @note   容量不足や読み込み不正は例外で停止。
######################################################################################################################################################
def main():
    rows = calculate()
    settings = yaml.safe_load((ROOT / 'platforms/settings/settings_secret_template.yml').read_text(encoding='utf-8'))
    print(json.dumps({'total': verify(rows, settings), 'rows': rows, 'nodes': placement(rows, settings)}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
