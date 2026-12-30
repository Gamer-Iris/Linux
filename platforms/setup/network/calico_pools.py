######################################################################################################################################################
# ファイル   : calico_pools.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Podの範囲を分け、Calicoの初回起動前に割当てを確定する。"""
import ipaddress
import json
import subprocess
import sys
import time

import yaml

RESOURCE = 'ippools.crd.projectcalico.org'
NORMAL = 'default-ipv4-ippool'
PRIVATE = 'management-ipv4-ippool'
ANNOTATION = 'cni.projectcalico.org/ipv4pools'
REQUEST = json.dumps([PRIVATE])
APPS = {('cloudflare', 'cloudflare'), ('homepage', 'homepage-information')}
PROBE = 'linux-public-boundary-check'
POLICY = 'linux-management-pool'
FORBIDDEN = ('ipAddrs', 'ipAddrsNoIpam', 'ipv6pools', 'allowedSourcePrefixes')


######################################################################################################################################################
# pools 関数
# 3台のNode用に /24 を3つ以上確保し、専用にはworkerごとに /29 を割り当てる。
######################################################################################################################################################
def pools(cidr):
    parent = ipaddress.IPv4Network(cidr)
    if parent.prefixlen > 22:
        raise ValueError('kubernetes.pod_network_cidrは /22 以上の広さが必要です')
    normal, reserve = parent.subnets()
    dedicated = next(reserve.subnets(new_prefix=28))
    common = dict(ipipMode='Never', vxlanMode='Always', natOutgoing=True, nodeSelector='all()', disabled=False)
    return {
        NORMAL: dict(common, cidr=str(normal), blockSize=26, assignmentMode='Automatic', allowedUses=['Workload', 'Tunnel']),
        PRIVATE: dict(common, cidr=str(dedicated), blockSize=29, assignmentMode='Manual', allowedUses=['Workload'])
    }


######################################################################################################################################################
# check 関数
# 順序と未指定時の既定値をそろえ、余分なプールや範囲の変更を拒否する。
######################################################################################################################################################
def check(cidr, items):
    expected = pools(cidr)
    if len(items) != len(expected) or {row['metadata']['name'] for row in items} != set(expected):
        raise ValueError('既存のCalico IPPoolが通常用と管理用の2件ではありません。自動移行は行いません')
    for row in items:
        name = row['metadata']['name']
        spec = dict(disabled=False)
        spec.update(row['spec'])
        spec['allowedUses'] = sorted(spec.get('allowedUses', []))
        target = expected[name].copy()
        target['allowedUses'] = sorted(target['allowedUses'])
        conditions = row.get('status', {}).get('conditions', [])
        invalid = any(c['type'] == 'Allocatable' and c['status'] != 'True' for c in conditions)
        if invalid or row['metadata'].get('deletionTimestamp') or spec.get('namespaceSelector') or spec.get('disableBGPExport'):
            raise ValueError('Calico IPPoolが利用できません: ' + name)
        for key, value in target.items():
            if spec.get(key) != value:
                raise ValueError('既存のCalico IPPoolと設定が異なります。変更しません: ' + name + '.' + key)


######################################################################################################################################################
# verify 関数
# kube-proxyは通常用と管理用を合わせた元のPod範囲で判定する。
######################################################################################################################################################
def verify(cidr, get):
    proxy = yaml.safe_load(get('configmap', 'kube-proxy', 'kube-system')['data']['config.conf'])
    if proxy.get('clusterCIDR') != cidr or proxy.get('detectLocalMode') not in (None, '', 'ClusterCIDR'):
        raise ValueError('kube-proxyのPod範囲または送信元の判定設定が異なります')
    check(cidr, get(RESOURCE)['items'])


######################################################################################################################################################
# install 関数
# 初回はIPPoolのCRDだけを先に作る。既存の割当ては変更しない。
######################################################################################################################################################
def install(cidr, manifest, run):
    expected = pools(cidr)
    if run('get', 'crd', RESOURCE, '--ignore-not-found', '-o', 'name').strip():
        items = json.loads(run('get', RESOURCE, '-o', 'json'))['items']
    else:
        items = []
    if items:
        check(cidr, items)
    else:
        if run('-n', 'kube-system', 'get', 'ds', 'calico-node', '--ignore-not-found', '-o', 'name').strip():
            raise ValueError('稼働中のCalicoにIPPoolがないため停止します')
        crd, = [
            doc for doc in yaml.safe_load_all(manifest)
            if doc and doc.get('kind') == 'CustomResourceDefinition' and doc['metadata']['name'] == RESOURCE
        ]
        run('apply', '-f', '-', data=json.dumps(crd).encode())
        run('wait', '--for=condition=Established', 'crd/' + RESOURCE, '--timeout=120s')
        for name, spec in expected.items():
            body = dict(apiVersion='crd.projectcalico.org/v1', kind='IPPool', metadata=dict(name=name), spec=spec)
            run('create', '-f', '-', data=json.dumps(body).encode())
    reread = json.loads(run('get', RESOURCE, '-o', 'json'))['items']
    check(cidr, reread)
    for item in admission():
        run('apply', '-f', '-', data=json.dumps(item).encode())
    result = run('apply', '-f', '-', data=manifest)
    if run is command:
        try:
            from pathlib import Path
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from core.automation_runtime import private_write
            uid = json.loads(run('get', 'namespace', 'kube-system', '-o', 'json'))['metadata']['uid']
            path = Path.home() / '.local/state/linux-setup/calico-initial.json'
            if not items:
                record = dict(uid=uid, initial=reread, events=['established', 'created', 'reread', 'calico'])
            else:
                record = json.loads(path.read_bytes())
                if record['uid'] != uid:
                    raise ValueError('以前の構築時の記録です')
                if record['events'][-1] == 'calico':
                    record['events'].append('reapplied')
            private_write(path, json.dumps(record))
        except Exception:
            print('プールの初回記録が未確認です', file=sys.stderr)
    return result


######################################################################################################################################################
# command 関数
# 構築時のkubectlの失敗は呼び出し元へ返す。
######################################################################################################################################################
def command(*args, data=None):
    return subprocess.run(['kubectl', *args], input=data, stdout=subprocess.PIPE, check=True, timeout=300).stdout


######################################################################################################################################################
# request_valid 関数
# IPの直接指定と送信元検査の例外を許さず、プール指定を対象のPodだけに限る。
######################################################################################################################################################
def request_valid(metadata, allowed):
    annotations = metadata.get('annotations', {})
    for key in FORBIDDEN:
        if 'cni.projectcalico.org/' + key in annotations:
            return False
    if allowed:
        return annotations.get(ANNOTATION) == REQUEST
    return ANNOTATION not in annotations


######################################################################################################################################################
# manifest_valid 関数
# 登録資材のPodテンプレートと名前空間を検査する。
######################################################################################################################################################
def manifest_valid(doc):
    meta = doc.get('metadata', {})
    identity = (meta.get('namespace'), meta.get('name'))
    wanted = doc.get('kind') == 'Deployment' and identity in APPS
    template = doc.get('spec', {}).get('template', {}) if wanted else {}
    target = template.get('metadata') if wanted else None
    if wanted and (not target or target.get('labels', {}).get('app') != identity[1]):
        return False
    pending = [doc]
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, dict):
            if 'annotations' in item and isinstance(item['annotations'], dict) and not request_valid(item, item is target):
                return False
            pending.extend(item.values())
    return not wanted or request_valid(target, True)


######################################################################################################################################################
# owner 関数
# 所有者の名前とUIDを照合し、同名の別Podを除外する。
######################################################################################################################################################
def owner(meta, kind):
    current, = [ref for ref in meta.get('ownerReferences', []) if ref.get('controller')]
    if current['kind'] != kind:
        raise ValueError('管理用Podの所有者が異なります')
    return meta['namespace'], current['name'], current['uid']


######################################################################################################################################################
# allocation 関数
# 実IPとPodの所有関係を両方向から確認し、ラベルだけの代用を拒否する。
######################################################################################################################################################
def allocation(cidr, deployments, replicas, pods, probe_uid=None, *, opened=False):
    pool = ipaddress.IPv4Network(pools(cidr)[PRIVATE]['cidr'])
    controllers, children, found = {}, {}, set()
    waiting = False
    assigned = set()
    for row in deployments:
        meta = row['metadata']
        key = (meta['namespace'], meta['name'])
        if key in APPS:
            if not manifest_valid(row) or row['spec']['replicas'] != int(opened or key[0] == 'homepage'):
                raise ValueError('管理用Deploymentが一致しません')
            controllers[(*key, meta['uid'])] = row['spec']['template']['spec']
    if len(controllers) != len(APPS):
        raise ValueError('管理用Deploymentが不足しています')
    for row in replicas:
        meta = row['metadata']
        if any(ref.get('kind') == 'Deployment' and ref.get('controller') for ref in meta.get('ownerReferences', [])):
            parent = owner(meta, 'Deployment')
            if parent in controllers:
                children[meta['namespace'], meta['name'], meta['uid']] = parent
    for pod in pods:
        meta, spec, status = pod['metadata'], pod['spec'], pod.get('status', {})
        ips = {item['ip'] for item in status.get('podIPs', [])}
        if status.get('podIP'):
            ips.add(status['podIP'])
        private = any(ipaddress.ip_address(ip) in pool for ip in ips)
        label = (meta['namespace'], meta.get('labels', {}).get('app'))
        if not private and label not in APPS and request_valid(meta, False):
            continue
        if not request_valid(meta, True) or label not in APPS or (ips and (not private or len(ips) != 1)):
            raise ValueError('専用プールの指定とPodの実IPが一致しません')
        if spec.get('hostNetwork') or (spec.get('nodeName') and spec['nodeName'] not in ('ubuntu-201', 'ubuntu-301')):
            raise ValueError('管理用Podの配置が不正です')
        if meta['name'] == PROBE and label[0] == 'cloudflare' and probe_uid and meta['uid'] == probe_uid:
            if meta['annotations'].get('linux-setup-purpose') != 'boundary-check':
                raise ValueError('検査Podの目的が一致しません')
            identity = PROBE
        else:
            parent = children.get(owner(meta, 'ReplicaSet'))
            if not parent or parent[:2] != label:
                raise ValueError('専用プールに未承認のPodがあります')
            for group in ('containers', 'initContainers'):
                actual = [(c['name'], c['image']) for c in spec.get(group, [])]
                if actual != [(c['name'], c['image']) for c in controllers[parent].get(group, [])]:
                    raise ValueError('管理用Podのコンテナが一致しません')
            identity = label[1]
        if status.get('phase') in ('Failed', 'Succeeded'):
            continue
        if assigned & ips:
            raise ValueError('稼働中の管理用PodのIPが重複しています')
        assigned.update(ips)
        ready = any(c['type'] == 'Ready' and c['status'] == 'True' for c in status.get('conditions', []))
        if meta.get('deletionTimestamp'):
            waiting = True
            continue
        if identity == 'cloudflare' and not opened:
            raise ValueError('停止中にTunnelのPodがあります')
        if not ready and status.get('phase') in (None, 'Pending', 'Running'):
            waiting = True
            continue
        if identity in found or not ready or not ips or not spec.get('nodeName'):
            raise ValueError('管理用Podの実配置が不正です')
        found.add(identity)
    expected = {'homepage-information'}
    if probe_uid:
        expected.add(PROBE)
    if opened:
        expected.add('cloudflare')
    return not waiting and found == expected


######################################################################################################################################################
# inspect_live 関数
# 全名前空間の抜け道とFelixの送信元偽装設定を確認する。
######################################################################################################################################################
def inspect_live(settings, probe_uid=None, *, opened=False):
    from apps import ROOT, kubectl, resource
    from network.public_security import policy_specs
    from network.homepage_network import destinations
    from security.ssh_keys import SetupError
    try:
        cidr = settings['kubernetes']['pod_network_cidr']
        verify(cidr, resource)
        for item in admission():
            current = resource(item['kind'].lower(), POLICY)['spec']
            if item['kind'] == 'ValidatingAdmissionPolicy':
                constraints = current['matchConstraints']
                if current.get('matchConditions') or constraints.get('excludeResourceRules') or constraints.get('namespaceSelector') or constraints.get('objectSelector'):
                    raise ValueError('管理用プールの受付に例外があります')
                if current['failurePolicy'] != 'Fail' or current['validations'] != item['spec']['validations'] or constraints['resourceRules'] != item['spec']['matchConstraints']['resourceRules']:
                    raise ValueError('管理用プールの受付条件が違います')
            elif current != item['spec']:
                raise ValueError('管理用プールの受付が有効ではありません')
        path = ROOT / 'platforms/kubernetes/apps/cloudflare/public-egress.yml'
        edge = yaml.safe_load(path.read_text(encoding='utf-8'))
        rules = edge['spec']['egress']
        if rules[2:-1] != destinations(settings, ROOT) or policy_specs(resource('networkpolicy', namespace='cloudflare')['items']) != policy_specs([edge]):
            raise ValueError('Tunnelの通信先が台帳と一致しません')
        for row in resource('felixconfigurations.crd.projectcalico.org')['items']:
            if row['spec'].get('workloadSourceSpoofing', 'Disabled') != 'Disabled':
                raise ValueError('送信元IPの偽装が許可されています')
        if not all(request_valid(row['metadata'], False) for row in resource('namespaces')['items']):
            raise ValueError('名前空間にIP指定があります')
        resources = [json.loads(kubectl('get', kind, '-A', '-o', 'json').stdout)['items'] for kind in ('deployments', 'replicasets', 'pods')]
        return allocation(cidr, *resources, probe_uid=probe_uid, opened=opened)
    except (KeyError, TypeError, ValueError, yaml.YAMLError) as error:
        raise SetupError('Calicoのプールと管理用Podの割当てを確認できません') from error


######################################################################################################################################################
# live 関数
# 配置の違反は直ちに止め、起動と終了の途中だけ再確認する。
######################################################################################################################################################
def live(settings, probe_uid=None, *, opened=False):
    from security.ssh_keys import SetupError
    deadline = time.monotonic() + 120
    while True:
        if inspect_live(settings, probe_uid, opened=opened):
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SetupError('管理用Podが120秒以内に準備できません')
        time.sleep(min(5, remaining))


######################################################################################################################################################
# creators 関数
# 両名前空間でPodを作れるRoleと集約済みClusterRoleの割当てを記録する。
######################################################################################################################################################
def creators(get):
    cluster = {row['metadata']['name']: row for row in get('clusterroles')['items']}
    bindings = get('clusterrolebindings')['items']
    result = {}
    for namespace, _ in sorted(APPS):
        roles = {row['metadata']['name']: row for row in get('roles', namespace=namespace)['items']}
        rows = []
        for binding in bindings + get('rolebindings', namespace=namespace)['items']:
            ref = binding['roleRef']
            role = (cluster if ref['kind'] == 'ClusterRole' else roles).get(ref['name'])
            if role is None:
                continue
            for rule in role.get('rules', []):
                if not set(rule.get('verbs', [])) & {'*', 'create'} or not set(rule.get('apiGroups', [])) & {'*', ''}:
                    continue
                if not set(rule.get('resources', [])) & {'*', 'pods'}:
                    continue
                for subject in binding.get('subjects', []):
                    rows.append(dict(subject=subject, role=ref, binding=binding['metadata']['name']))
                break
        result[namespace] = rows
    return result


######################################################################################################################################################
# admission 関数
# PodのIP直指定と名前空間の一括指定を防ぎ、専用指定を2つの名前空間に限る。
######################################################################################################################################################
def admission():
    api = 'admissionregistration.k8s.io/v1'
    rule = dict(apiGroups=[''], apiVersions=['v1'], operations=['CREATE', 'UPDATE'], resources=['pods', 'namespaces'], scope='*')
    excluded = ' && '.join(f"!('cni.projectcalico.org/{name}' in object.metadata.annotations)" for name in FORBIDDEN)
    expression = (
        f"!has(object.metadata.annotations) || ({excluded} && "
        f"(!('{ANNOTATION}' in object.metadata.annotations) || (request.resource.resource == 'pods' && "
        f"request.namespace in ['cloudflare', 'homepage'] && object.metadata.annotations['{ANNOTATION}'] == '{REQUEST}')))"
    )
    workloads = dict(apiGroups=['apps'], apiVersions=['v1'], operations=['CREATE', 'UPDATE'], resources=['replicasets', 'deployments'], scope='Namespaced')
    actor = 'request.userInfo.username'
    controller = 'system:serviceaccount:kube-system:'
    argo = 'system:serviceaccount:argocd:argocd-application-controller'
    admin = f"{actor} == 'kubernetes-admin' && 'kubeadm:cluster-admins' in request.userInfo.groups"
    check = (
        f"(request.namespace == 'cloudflare' && {admin} && object.metadata.name == '{PROBE}' && "
        "object.metadata.annotations['linux-setup-purpose'] == 'boundary-check' && "
        "object.spec.restartPolicy == 'Never' && object.spec.activeDeadlineSeconds > 0 && object.spec.activeDeadlineSeconds <= 900 && "
        "object.spec.automountServiceAccountToken == false && size(object.spec.containers) == 1 && "
        "!has(object.spec.initContainers) && object.spec.containers[0].name == 'check' && "
        "object.spec.containers[0].command == ['sh','-ec','sleep 900'] && !has(object.spec.containers[0].args) && "
        "object.spec.containers[0].image.matches('^alpine/k8s@sha256:[0-9a-f]{64}$'))"
    )
    # DeploymentからReplicaSet、Podへ至る各段階で作成主体を限定する。
    labels = " || ".join(f"(request.namespace == '{ns}' && META.labels['app'] == '{app}')" for ns, app in sorted(APPS))
    pod = (
        f"request.resource.resource != 'pods' || !has(object.metadata.annotations) || !('{ANNOTATION}' in object.metadata.annotations) || "
        f"(({labels.replace('META', 'object.metadata')}) && (!has(object.spec.hostNetwork) || !object.spec.hostNetwork) && ("
        f"({actor} == '{controller}replicaset-controller' && object.metadata.ownerReferences.exists(o, o.kind == 'ReplicaSet' && o.controller && o.name.startsWith(object.metadata.labels['app'] + '-'))) || "
        f"{check}))"
    )
    template = (
        "!(request.resource.resource in ['replicasets','deployments']) || !has(object.spec.template.metadata.annotations) || "
        f"!('{ANNOTATION}' in object.spec.template.metadata.annotations) || "
        f"(object.spec.template.metadata.annotations['{ANNOTATION}'] == '{REQUEST}' && "
        f"({labels.replace('META', 'object.spec.template.metadata')}) && ("
        f"(request.resource.resource == 'deployments' && object.metadata.name == object.spec.template.metadata.labels['app'] && ({actor} == '{argo}' || {admin} || "
        f"(request.operation == 'UPDATE' && {actor} == '{controller}deployment-controller' && object.spec == oldObject.spec))) || "
        f"(request.resource.resource == 'replicasets' && {actor} == '{controller}deployment-controller' && "
        "object.metadata.ownerReferences.exists(o, o.kind == 'Deployment' && o.controller && o.name == object.spec.template.metadata.labels['app']))))"
    )
    spec = {
        'failurePolicy': 'Fail', 'matchConstraints': {'resourceRules': [rule, workloads]},
        'validations': [
            dict(expression=expression, message='CalicoのIPまたはプール指定が許可されていません'),
            dict(expression=f"request.operation != 'UPDATE' || !has(oldObject.metadata.annotations) || !('{ANNOTATION}' in oldObject.metadata.annotations) || (has(object.metadata.annotations) && '{ANNOTATION}' in object.metadata.annotations)", message='専用プールの割当ては変更できません'),
            dict(expression=pod, message='管理用Podの作成元を確認してください'),
            dict(expression=template, message='管理用ワークロードの作成元を確認してください')
        ]
    }
    binding = dict(policyName=POLICY, validationActions=['Deny'])
    return [
        dict(apiVersion=api, kind='ValidatingAdmissionPolicy', metadata=dict(name=POLICY), spec=spec),
        dict(apiVersion=api, kind='ValidatingAdmissionPolicyBinding', metadata=dict(name=POLICY), spec=binding)
    ]


if __name__ == '__main__':
    sys.stdout.buffer.write(install(sys.argv[1], sys.stdin.buffer.read(), command))
