######################################################################################################################################################
# ファイル   : worker_placement.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""ゲームの配置条件と、APIから読み取った実際の配置を照合する。"""

CONTROL = 'node-role.kubernetes.io/control-plane'
HOST = 'kubernetes.io/hostname'
WORKERS = ('ubuntu-201', 'ubuntu-301')
PAPERS = ('minecraft-server1', 'minecraft-server2')
PRIORITY = 'linux-minecraft-paper'
VALUE = 1000


######################################################################################################################################################
# protected 関数
# 制御機の遮断と、異なるホストとして識別できるworkerを確認する。
######################################################################################################################################################
def protected(nodes):
    by_name = {node['metadata']['name']: node for node in nodes}
    if len(nodes) != 3 or set(by_name) != {'ubuntu-101', *WORKERS}:
        return False
    labels = {name: node['metadata'].get('labels', {}) for name, node in by_name.items()}
    taints = by_name['ubuntu-101'].get('spec', {}).get('taints', [])
    return (
        {name for name in labels if CONTROL in labels[name]} == {'ubuntu-101'}
        and all(labels[name].get(HOST) for name in WORKERS)
        and len({labels[name][HOST] for name in WORKERS}) == 2
        and any(t.get('key') == CONTROL and t.get('effect') == 'NoSchedule' for t in taints)
    )


######################################################################################################################################################
# separation 関数
# 同じ名前空間の相手だけを同居禁止にする。
######################################################################################################################################################
def separation(key, peer):
    return {
        'podAntiAffinity': {
            'requiredDuringSchedulingIgnoredDuringExecution': [
                {'labelSelector': {'matchLabels': {key: peer}}, 'topologyKey': HOST}
            ]
        }
    }


######################################################################################################################################################
# placement_valid 関数
# 制御機への例外や固定配置を拒否し、両方のPaperに同じ優先度を求める。
######################################################################################################################################################
def placement_valid(name, template):
    spec = template['spec']
    if any(spec.get(field) for field in ('nodeSelector', 'nodeName', 'tolerations')):
        return False
    if template['metadata']['labels'].get('app') != name:
        return False
    if name not in PAPERS:
        return not spec.get('affinity')
    peer = PAPERS[1 - PAPERS.index(name)]
    return spec.get('priorityClassName') == PRIORITY and spec.get('affinity') == separation('app', peer)


######################################################################################################################################################
# location 関数
# 終了中や準備未完了のPodを配置済みとして数えない。
######################################################################################################################################################
def location(pods, namespace, name):
    matches = [
        pod for pod in pods if pod['metadata'].get('namespace') == namespace
        and pod['metadata'].get('labels', {}).get('app') == name
    ]
    if len(matches) != 1 or matches[0]['metadata'].get('deletionTimestamp'):
        return None
    pod = matches[0]
    if not any(c['type'] == 'Ready' and c['status'] == 'True' for c in pod.get('status', {}).get('conditions', [])):
        return None
    return pod['spec'].get('nodeName')


######################################################################################################################################################
# paper_locations 関数
# 配備した両方の設定と準備済みPodを突き合わせる。
######################################################################################################################################################
def paper_locations(deployments, pods):
    targets = {}
    for item in deployments:
        meta = item['metadata']
        name = meta['name']
        if meta.get('namespace') != 'minecraft' or name not in PAPERS:
            continue
        spec = item['spec']
        if spec.get('replicas', 1) != 1 or not placement_valid(name, spec['template']):
            return {}
        targets[name] = location(pods, 'minecraft', name)
    return targets if set(targets.values()) == set(WORKERS) else {}
