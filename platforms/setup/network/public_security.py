######################################################################################################################################################
# ファイル   : public_security.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開前に、通信とPod権限の制限が実際のクラスタにも残っているか照合する。"""
import copy
from pathlib import Path

import yaml
from core.manifest_paths import is_manifest_path
from apps import resource
from core import worker_placement as rules
from network.public_network import NAMESPACES; from network.public_network import policies
from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[3]



PUBLIC = {'homepage', 'homepage-information', 'navidrome', 'minecraft-proxy', 'minecraft-server1', 'minecraft-server2', 'cloudflare'}


######################################################################################################################################################
# policy_specs 関数
# APIの既定値だけをそろえ、余分な許可を比較に残す。
######################################################################################################################################################
def policy_specs(documents):
    result = {}
    for item in documents:
        value = copy.deepcopy(item['spec'])
        for direction in ('ingress', 'egress'):
            if direction.capitalize() in value.get('policyTypes', []):
                value.setdefault(direction, [])
        key = (item['metadata']['namespace'], item['metadata']['name'])
        if key in result:
            raise SetupError('通信制限の名前が重複しています')
        result[key] = value
    return result


DATABASE = 'mariadb-phpmyadmin-mariadb-deployment'
ADMIN = 'mariadb-phpmyadmin-phpmyadmin-deployment'
RELOAD = {'minecraft-rcon-bluemap-reload'}


######################################################################################################################################################
# template 関数
# DeploymentとCronJobで同じPod検査を使う。
######################################################################################################################################################
def template(workload):
    spec = workload['spec']
    if workload['kind'] == 'CronJob':
        spec = spec['jobTemplate']['spec']
    return spec['template']['spec']


######################################################################################################################################################
# workload_errors 関数
# 例外は対象の種類・namespace・名前が一致した場合だけ認める。
######################################################################################################################################################
def workload_errors(workload):
    meta = workload['metadata']
    name = meta['name']
    kind = workload['kind']
    namespace = meta.get('namespace')
    database = kind == 'Deployment' and namespace == 'mariadb-phpmyadmin' and name in (DATABASE, ADMIN)
    maintenance = kind == 'CronJob' and namespace == 'minecraft' and name in RELOAD
    spec = template(workload)
    errors = pod_errors(spec, name if database or maintenance else None)
    if maintenance and workload['spec'].get('suspend') is not True:
        errors.append('manual-only')
    if maintenance and workload['spec']['jobTemplate']['spec']['template'].get('metadata', {}).get('labels', {}).get('app') != 'minecraft-maintenance':
        errors.append('maintenance-network')
    if kind == 'Deployment' and any('persistentVolumeClaim' in vol for vol in spec.get('volumes', [])):
        if workload['spec'].get('strategy', {}).get('type') != 'Recreate':
            errors.append('volume-update')
    if database and name == ADMIN:
        for container in spec['containers']:
            if container.get('envFrom') or {e['name'] for e in container.get('env', [])} != {'PMA_HOST', 'PMA_PORT'}:
                errors.append('database-credentials')
    return errors


######################################################################################################################################################
# pod_errors 関数
# initContainerを含め、公開Podに不要な認証と権限がないか調べる。
######################################################################################################################################################
def pod_errors(spec, name=None):
    errors = []
    if spec.get('automountServiceAccountToken') is not False:
        errors.append('service-account-token')
    if any(spec.get(key) for key in ('hostNetwork', 'hostPID', 'hostIPC')):
        errors.append('host-namespace')
    for volume in spec.get('volumes', []):
        if 'hostPath' in volume or any('serviceAccountToken' in source for source in volume.get('projected', {}).get('sources', [])):
            errors.append('host-or-token-volume')
    context = spec.get('securityContext', {})
    if context.get('seccompProfile', {}).get('type') != 'RuntimeDefault':
        errors.append('seccomp')
    for container in spec.get('containers', []) + spec.get('initContainers', []):
        security = container.get('securityContext', {})
        caps = security.get('capabilities', {})
        allowed = []
        if name == DATABASE and container['name'] == 'mariadb':
            allowed = ['CHOWN', 'DAC_OVERRIDE', 'SETGID', 'SETUID']
        if name == ADMIN and container['name'] == 'phpmyadmin':
            allowed = ['CHOWN', 'DAC_OVERRIDE', 'KILL', 'NET_BIND_SERVICE', 'SETGID', 'SETUID']
        if (
            security.get('allowPrivilegeEscalation') is not False or security.get('privileged')
            or caps.get('drop') != ['ALL'] or caps.get('add', []) != allowed
            or security.get('seccompProfile', {}).get('type', 'RuntimeDefault') != 'RuntimeDefault'
            or name is None and (security.get('runAsNonRoot') is not True or security.get('runAsUser', 0) <= 0)
        ):
            errors.append('container-privilege')
        required = ['cpu', 'memory', 'ephemeral-storage']
        if name == DATABASE:
            required = ['cpu']
        elif name in RELOAD:
            required = ['cpu', 'memory']
        if any(not container.get('resources', {}).get('limits', {}).get(key) for key in required):
            errors.append('resource-limit')
    return errors


######################################################################################################################################################
# volume_specs 関数
# APIが補う既定modeだけを除き、設定やPVCの参照先を比較する。
######################################################################################################################################################
def volume_specs(values):
    result = copy.deepcopy(values)
    for volume in result:
        for source in ('configMap', 'secret', 'projected'):
            if source in volume:
                if volume[source].get('defaultMode') == 0o644:
                    volume[source].pop('defaultMode')
        if volume.get('persistentVolumeClaim', {}).get('readOnly') is False:
            volume['persistentVolumeClaim'].pop('readOnly')
    return result


######################################################################################################################################################
# verify_placement 関数
# 公開前に両方のPaperと、proxyの実体に届くローカルの転送先を確認する。
######################################################################################################################################################
def verify_placement():
    if not rules.protected(resource('nodes')['items']):
        raise SetupError('制御機のNoScheduleを確認できません')
    pods = resource('pods', namespace='minecraft')['items']
    if not rules.paper_locations(resource('deployments', namespace='minecraft')['items'], pods):
        raise SetupError('両方のPaperが別々のworkerで準備できていません')
    node = rules.location(pods, 'minecraft', 'minecraft-proxy')
    slices = resource('endpointslices', namespace='minecraft')['items']
    ready = [
        endpoint for item in slices if item['metadata']['labels'].get('kubernetes.io/service-name') == 'minecraft-proxy'
        for endpoint in item['endpoints'] if endpoint['conditions'].get('ready') is True
    ]
    if node not in rules.WORKERS or len(ready) != 1 or ready[0].get('nodeName') != node:
        raise SetupError('proxyのローカル転送先を確認できません')
    proxy = next(p for p in pods if p['metadata'].get('labels', {}).get('app') == 'minecraft-proxy')
    if ready[0]['targetRef']['uid'] != proxy['metadata']['uid']:
        raise SetupError('proxyの転送先が現在のPodと違います')


######################################################################################################################################################
# verify 関数
# 追加policyによる制限の抜け道も含め、期待する全policyと一致しなければ止める。
######################################################################################################################################################
def verify(settings):
    verify_placement()
    from network.calico_pools import manifest_valid
    namespaces = [name for name in NAMESPACES if name != 'navidrome' or settings.get('features', {}).get('smb', True)]
    expected = [item for item in policies(settings) if item['metadata']['namespace'] in [*namespaces, 'monitoring']]
    actual = []
    for namespace in namespaces:
        labels = resource('namespace', namespace)['metadata'].get('labels', {})
        if any(labels.get('pod-security.kubernetes.io/' + mode) != level for mode, level in [('enforce', 'baseline'), ('audit', 'restricted'), ('warn', 'restricted')]):
            raise SetupError('公開namespaceのPod Security制限が一致しません')
        actual.extend(resource('networkpolicy', namespace=namespace)['items'])
    actual.extend(resource('networkpolicy', namespace='monitoring')['items'])
    if policy_specs(actual) != policy_specs(expected):
        raise SetupError('公開アプリの通信制限が資材と一致しません')
    for path in (ROOT / 'platforms/kubernetes/apps').rglob('*.yml'):
        if not is_manifest_path(path, ROOT / 'platforms/kubernetes/apps'):
            continue
        for item in yaml.safe_load_all(path.read_text(encoding='utf-8')):
            if not isinstance(item, dict):
                continue
            metadata = item.get('metadata', {})
            name, namespace = metadata.get('name'), metadata.get('namespace')
            if namespace == 'navidrome' and 'navidrome' not in namespaces:
                continue
            if namespace == 'cloudflare' and not settings.get('features', {}).get('cloudflare', True):
                continue
            if item.get('kind') in ('Deployment', 'CronJob'):
                deployed = resource(item['kind'].lower(), name, namespace)
                if not manifest_valid(deployed) or not manifest_valid(item):
                    raise SetupError('管理用プールの指定が不正です')
                actual_spec = template(deployed)
                expected_spec = template(item)
                if workload_errors(deployed) or workload_errors(item):
                    raise SetupError('Podの権限、更新方法または資源上限を確認できません')
                if volume_specs(actual_spec.get('volumes', [])) != volume_specs(expected_spec.get('volumes', [])):
                    raise SetupError('公開Podの設定または保存先の参照が資材と一致しません')
                if name in (*rules.PAPERS, 'minecraft-proxy', 'cloudflare'):
                    if not rules.placement_valid(name, deployed['spec']['template']):
                        raise SetupError('ゲームまたはTunnelの配置条件が不正です')
                    if name == 'cloudflare' and deployed['spec'].get('replicas', 1):
                        if rules.location(resource('pods', namespace=namespace)['items'], namespace, name) not in rules.WORKERS:
                            raise SetupError('Tunnelがworkerで準備できていません')
                for field in ('nodeSelector', 'affinity', 'tolerations', 'priorityClassName'):
                    if actual_spec.get(field) != expected_spec.get(field):
                        raise SetupError('公開Podの配置先が資材と一致しません')
                for group in ('containers', 'initContainers'):
                    current = {value['name']: value for value in actual_spec.get(group, [])}
                    expected_containers = expected_spec.get(group, [])
                    if set(current) != {value['name'] for value in expected_containers}:
                        raise SetupError('公開Podのコンテナ構成が一致しません')
                    for container in expected_containers:
                        for field in ('image', 'env', 'envFrom', 'command', 'args', 'volumeMounts', 'securityContext', 'resources'):
                            if current[container['name']].get(field) != container.get(field):
                                raise SetupError('公開Podの保護設定が資材と一致しません')
            if item.get('kind') == 'ConfigMap' and name in ('public-entry', 'bluemap-public', 'homepage-assets', 'homepage-information'):
                current = resource('configmap', name, namespace)
                if any(current.get(field) != item.get(field) for field in ('data', 'binaryData')):
                    raise SetupError('公開入口の保護設定が資材と一致しません')
    db = resource('service', 'mariadb-phpmyadmin-mariadb-service', 'mariadb-phpmyadmin')
    if db['spec'].get('type') != 'ClusterIP' or db['spec'].get('externalIPs'):
        raise SetupError('DBに外部から入る経路があります')


######################################################################################################################################################
# positions 関数
# 実行中のPodから所有元までUIDを読み直す。
######################################################################################################################################################
def positions(opened=True):
    from network.calico_pools import APPS, owner
    result = {}
    for namespace, name in sorted(APPS):
        if not opened and namespace == 'cloudflare':
            continue
        pods = resource('pods', namespace=namespace)['items']
        pod, = [
            item for item in pods if item['metadata'].get('labels', {}).get('app') == name
            and not item['metadata'].get('deletionTimestamp') and item['status']['phase'] == 'Running'
        ]
        meta = pod['metadata']
        _, replica, uid = owner(meta, 'ReplicaSet')
        parent = resource('replicaset', replica, namespace)['metadata']
        _, deployment, owner_uid = owner(parent, 'Deployment')
        if uid != parent['uid'] or name != deployment:
            raise ValueError('所有元が違います')
        current = resource('pod', meta['name'], namespace)
        row = dict(
            uid=current['metadata']['uid'], expected_uid=meta['uid'], ip=current['status']['podIP'],
            owner_uid=owner_uid, expected_owner=resource('deployment', name, namespace)['metadata']['uid'],
            ready=any(c['type'] == 'Ready' and c['status'] == 'True' for c in current['status']['conditions'])
        )
        result.setdefault(current['spec']['nodeName'], {})[name] = row
    return result


######################################################################################################################################################
# translations 関数
# 応答のある転送だけを宛先ごとに照合し、受信側の記録と区別する。
######################################################################################################################################################
def translations(settings, worker, address, ledger):
    import ipaddress
    import re
    from urllib.parse import urlsplit
    from core.operations_runtime import Remote
    from confirmation.run.confirmation_infrastructure import ORIGINS, WORKERS
    from network.calico_pools import PRIVATE, pools
    pod = ipaddress.IPv4Address(address)
    if worker not in WORKERS or pod not in ipaddress.ip_network(pools(settings['kubernetes']['pod_network_cidr'])[PRIVATE]['cidr']):
        raise ValueError('観測対象の送信元が違います')
    remote = Remote(settings)
    script = f'conntrack -L -p tcp -s {pod} 2>/dev/null\n'
    lines = remote.run(worker, script, read_only=True, timeout=10).stdout.decode().splitlines()
    from network.homepage_network import physical
    devices = physical(settings)
    seen = {}
    for name in ORIGINS:
        url = urlsplit(ledger[name]['origin'])
        host = str(ipaddress.IPv4Address(devices.get(url.hostname, url.hostname)))
        port = str(url.port or (443 if url.scheme == 'https' else 80))
        sources = set()
        for line in lines:
            if '[UNREPLIED]' in line or '[ASSURED]' not in line:
                continue
            pairs = re.findall(r'src=(\S+) dst=(\S+) sport=(\d+) dport=(\d+)', line)
            if len(pairs) != 2:
                continue
            origin, reply = pairs
            if (origin[0], origin[1], origin[3], reply[0], reply[2]) == (address, host, port, host, port):
                sources.add(str(ipaddress.IPv4Address(reply[1])))
        if sources:
            seen[name] = sorted(sources)
    return dict(translations=seen)


######################################################################################################################################################
# route_changes 関数
# 転送先の設定と本人確認を済ませたときの経路を照合する。
######################################################################################################################################################
def route_changes(settings, state):
    import hashlib
    import json
    from network.cloudflare_initial import desired
    from network.homepage_public import settings as public_settings
    owner = json.loads((state / 'cloudflare-access-owner.json').read_bytes())
    current = public_settings(settings)
    current['cloudflare']['verified_access'] = owner
    digest = hashlib.sha256(json.dumps(desired(current), sort_keys=True).encode()).hexdigest()
    return [] if owner['complete'] and owner['route_sha256'] == digest else ['cloudflare']


######################################################################################################################################################
# placements 関数
# 公開時の配置と台帳の参照先を保存する。
######################################################################################################################################################
def placements(settings, state, ticket, boundary=None):
    from confirmation.run import confirmation_capture as capture
    from confirmation.run.confirmation_infrastructure import ORIGINS
    from network.homepage_public import load
    verify_placement()
    rows = positions()
    ledger = load(ready=True)['routes']
    proxy, = [group['cloudflare'] for group in rows.values() if 'cloudflare' in group]
    routes = {}
    for worker, roles in rows.items():
        for row in roles.values():
            result = capture.observe(responses, settings, worker, row, ledger)
            if row is proxy and result:
                routes = result
    unready = sum(not row['ready'] for group in rows.values() for row in group.values())
    measurements = {
        'S08-02': dict(placements=rows, unready=unready, boundary=boundary),
        'S08-04': dict(routes=routes, owner_uid=proxy['owner_uid'], expected_owner=proxy['expected_owner'], pod_ip=proxy['ip'])
    }
    differences = capture.observe(route_changes, settings, state)
    if differences is not None:
        measurements['S08-04']['route_changes'] = differences
    capture.observe(combine, settings, state, 'S08-02', measurements['S08-02'])
    capture.finish(settings, state, ticket, measurements)


######################################################################################################################################################
# forwarding 関数
# 照合済みの実効規則と専用経路の差を3台で調べる。
######################################################################################################################################################
def forwarding(settings):
    from core.operations_runtime import Remote
    from security.node_guard_control import configuration, NODES
    remote = Remote(settings)
    differences = []
    import hashlib
    rules = {}
    output = controller = ipv6 = 0
    for name in NODES:
        config = configuration(settings, name)
        script = 'set -eu\nnft -s -t list table inet linux_node_guard | cmp - /etc/linux-node-guard/active.nft\ncat /etc/linux-node-guard/rules.nft\n'
        text = remote.run(name, script, read_only=True).stdout.decode()
        rules[name] = hashlib.sha256(text.encode()).hexdigest()
        chains = {}
        for chain in ('forward', 'output'):
            lines = text.split(' chain ' + chain + ' {')[1].split('\n }')[0].splitlines()
            drop = next(i for i, value in enumerate(lines) if value.endswith(' } meta l4proto tcp reject with tcp reset'))
            ipv6 += int('  meta nfproto ipv6 reject with icmpx type admin-prohibited' not in lines or any('ip6 ' in value and 'nd-neighbor-' not in value for value in lines))
            chains[chain] = [value.strip() for value in lines[:drop] if 'iifname' in value]
        output += len(chains['output'])
        if name == NODES[0]:
            controller += len(chains['forward'])
        else:
            expected = [
                f'iifname "cali*" ip saddr {config["dedicated"]} ip daddr {ip} tcp dport {port} return'
                for ip, port in config['targets']
            ]
            if sorted(chains['forward']) != sorted(expected):
                differences.append(name)
    return dict(output_changes=output, controller_changes=controller, ipv6_changes=ipv6, guard_differences=differences, rules=rules)


######################################################################################################################################################
# admissions 関数
# 無資格の主体の権限とAPIが拒否した注釈だけを数える。
######################################################################################################################################################
def admissions():
    import json
    from apps import kubectl
    from network import calico_pools as pools
    denied = []
    unexpected = []
    for label, verb in (('create', 'create'), ('update', 'update'), ('exec', 'create')):
        options = ['--subresource=exec'] if label == 'exec' else []
        for ns in ('cloudflare', 'homepage'):
            reply = kubectl('-n', ns, 'auth', 'can-i', verb, 'pods', *options, '--as=system:serviceaccount:' + ns + ':default', accepted=(0, 1))
            if reply.stdout.strip() != b'no' or reply.returncode != 1:
                unexpected.append(ns + '/' + label)
        if not any(item.endswith('/' + label) for item in unexpected):
            denied.append(label)
    for label, annotation, value in (
        ('fixed-ip', 'ipAddrs', '["192.0.2.1"]'), ('spoof', 'allowedSourcePrefixes', '["192.0.2.1/32"]'),
        ('namespace', 'ipv4pools', json.dumps([pools.NORMAL])), ('namespace', 'ipv4pools', pools.REQUEST)
    ):
        meta = dict(generateName='pool-check-', namespace='default', annotations={'cni.projectcalico.org/' + annotation: value})
        pod = dict(apiVersion='v1', kind='Pod', metadata=meta, spec=dict(automountServiceAccountToken=False, containers=[dict(name='check', image='invalid.invalid/unused')]))
        reply = kubectl('create', '--dry-run=server', '-f', '-', accepted=(0, 1), data=json.dumps(pod).encode())
        if reply.returncode == 1 and pools.POLICY.encode() in reply.stderr:
            if label not in denied:
                denied.append(label)
        else:
            unexpected.append(label + '/' + annotation)
    denied = [key for key in denied if not any(entry.startswith(key + '/') for entry in unexpected)]
    return dict(rejected=denied, unexpected_permissions=unexpected)


######################################################################################################################################################
# receivers 関数
# 受信側の個別許可とworkerからのSSH追加を確認する。
######################################################################################################################################################
def receivers(settings):
    from core.operations_runtime import Remote
    from security.node_guard_control import web_sources
    remote = Remote(settings)
    workers = {row['ip'] for row in settings['nodes']['workers']}
    differences = []
    extra = stale = 0
    for name in sorted(key for key in remote.hosts if key.startswith('pve-')):
        output = remote.run(name, 'LC_ALL=C ufw status\n', read_only=True).stdout.decode()
        if 'Status: active' not in output:
            differences.append(name)
        expected = {ip.split('/')[0] for ip in web_sources(settings, name).splitlines()}
        found = set()
        for line in output.splitlines():
            fields = line.split()
            if len(fields) < 3 or fields[1] != 'ALLOW':
                continue
            source = fields[2].split('/')[0]
            if source in workers and fields[0] == '8006/tcp':
                found.add(source)
            if source in workers and fields[0] == '22/tcp':
                extra += 1
        stale += len(found - expected)
        if found != expected:
            differences.append(name)
    return dict(ufw_differences=differences, extra_ssh=extra, stale=stale)


######################################################################################################################################################
# observed 関数
# 公開前の照合と検査Podの実測を同じ作業で結ぶ。
######################################################################################################################################################
def observed(settings, state, policy, snat, result, prior=None):
    from confirmation.run import confirmation_capture as capture
    from confirmation.run.confirmation_infrastructure import ORIGINS
    from network import calico_pools as pools
    from network.homepage_public import load
    from security.node_guard_control import NODES
    ledger = load(ready=True)['routes']
    placements = result['placements']
    forward = dict(
        workers=sorted(placements), allowed={name: ledger[name]['origin'] for name in ORIGINS},
        observed_nodes=list(NODES)
    )
    current = capture.observe(forwarding, settings)
    forward.update(current or {})
    if current and prior:
        for key in ('output_changes', 'controller_changes', 'ipv6_changes'):
            forward[key] = max(prior[key], current[key], int(prior['rules'] != current['rules']))
    else:
        for key in ('output_changes', 'controller_changes', 'ipv6_changes'):
            if not forward.get(key):
                forward.pop(key, None)
    forward.update(capture.observe(receivers, settings) or {})
    probes = [item['probe'] for item in placements.values()]
    binding = resource('validatingadmissionpolicybinding', pools.POLICY)['spec']
    admission = dict(
        policy=binding['policyName'], binding=','.join(binding['validationActions']),
        probe_ttl=max(row['probe_ttl'] for row in probes), image_match=all(row['image_match'] for row in probes),
        probe_uid=[row['uid'] for row in probes], probe_tokens=sum(row['probe_tokens'] for row in probes),
        creators=pools.creators(resource), remaining=result['remaining']
    )
    current = resource('deployment', 'cloudflare', 'cloudflare')
    admission['accepted'] = []
    if current['spec']['template']['metadata']['annotations'].get(pools.ANNOTATION) == pools.REQUEST:
        admission['accepted'].append('deployment')
    if probes and all(row['owner_uid'] == row['expected_owner'] == current['metadata']['uid'] for row in probes):
        admission['accepted'].append('probe')
    before = capture.observe(allocations)
    admission.update(capture.observe(admissions) or {})
    after = capture.observe(allocations)
    if before is not None and after is not None:
        admission['assigned'] = len(before ^ after)
    capture.finish(settings, state, policy, {'S08-01': forward, 'S08-05': admission})
    deployment = resource('deployment', 'cloudflare', 'cloudflare')
    for worker, roles in positions(opened=False).items():
        home = roles['homepage-information']
        capture.observe(responses, settings, worker, home, ledger)
        placements.setdefault(worker, {}).update(roles)
    facts = dict(result, tunnel=deployment['status'].get('replicas', 0))
    capture.observe(combine, settings, state, 'S08-06', facts)
    sent = [row.get('credentials_sent') for group in facts['placements'].values() for row in group.values()]
    if sent and None not in sent:
        facts['credentials_sent'] = sum(sent)
    capture.finish(settings, state, snat, facts)


######################################################################################################################################################
# allocations 関数
# 拒否試験の前後でPodのUIDとIP割当を比較する。
######################################################################################################################################################
def allocations():
    from apps import kubectl
    import json
    pods = json.loads(kubectl('get', 'pods', '-A', '-o', 'json').stdout)['items']
    rows = {(p['metadata']['uid'], tuple(ip['ip'] for ip in p.get('status', {}).get('podIPs', []))) for p in pods}
    blocks = json.loads(kubectl('get', 'ipamblocks.crd.projectcalico.org', '-o', 'json').stdout)['items']
    for block in blocks:
        spec = block['spec']
        for index, owner in enumerate(spec['allocations']):
            if owner is not None:
                rows.add((spec['cidr'], index, json.dumps(spec['attributes'][owner], sort_keys=True)))
    if not pods or not blocks:
        raise ValueError('PodまたはIP割当を確認できません')
    return rows


######################################################################################################################################################
# responses 関数
# 対象Podの通信空間で資格を送らずに管理画面を読み、受信記録と突合する。
######################################################################################################################################################
def responses(settings, worker, row, ledger):
    from confirmation.run import confirmation_capture as capture
    import ipaddress
    import json
    import secrets
    import shlex
    from urllib.parse import urlsplit
    from core.operations_runtime import Remote
    from confirmation.run.confirmation_infrastructure import ORIGINS, WORKERS
    if worker not in WORKERS or row['uid'] != row['expected_uid'] or row['owner_uid'] != row['expected_owner']:
        return
    remote = Remote(settings)
    from network.homepage_network import physical
    devices = physical(settings)
    routes = {name: ledger[name]['origin'] for name in ORIGINS}
    if {urlsplit(value).hostname for value in routes.values()} != set(devices):
        raise ValueError('管理画面の機器が登録と異なります')
    import time
    row['at'] = time.time()
    token = secrets.token_hex(16)
    payload = json.dumps([row['uid'], row['ip'], routes, token, devices])
    script = "python3 -I -B - " + shlex.quote(payload) + " <<'PY'\n" + r'''
import json, os, subprocess, sys
uid, address, routes, token, devices = json.loads(sys.argv[1])
pods = json.loads(subprocess.check_output(['crictl', 'pods', '-o', 'json']))['items']
pod, = [p for p in pods if p['metadata']['uid'] == uid and p['state'] == 'SANDBOX_READY']
info = json.loads(subprocess.check_output(['crictl', 'inspectp', pod['id']]))
assert info['status']['network']['ip'] == address
pid = int(info['info']['pid'])
assert pid > 1 and os.stat('/proc/1/ns/net').st_ino != os.stat('/proc/%s/ns/net' % pid).st_ino
os.execvp('nsenter', ['nsenter', '-t', str(pid), '-n', '--', 'python3', '-I', '-B', '-c', """
import base64, hashlib, http.client, json, os, socket, ssl, sys
from urllib.parse import urlsplit
uid, address, routes, token, devices = json.loads(sys.argv[1])
output = {}
for name, origin in routes.items():
    url = urlsplit(origin)
    nas = name == 'truenas'
    data = dict(origin=origin)
    output[name] = data
    try:
        assert url.scheme == ('http' if nas else 'https') and url.username is None
        for upgrade in (False, True):
            port = url.port or (80 if nas else 443)
            assert port == (80 if nas else 8006) and url.hostname.startswith('truenas-' if nas else 'pve-')
            conn = http.client.HTTPConnection(url.hostname, port, timeout=3)
            conn.sock = socket.create_connection((devices[url.hostname], port), timeout=3, source_address=(address, 0))
            if not nas:
                conn.sock = ssl._create_unverified_context().wrap_socket(conn.sock, server_hostname=url.hostname)
                data['certificate'] = bool(conn.sock.getpeercert(binary_form=True))
            endpoint = '/api/current' if nas else '/api2/json/nodes/' + url.hostname.split('.')[0] + '/vncwebsocket'
            headers = {'Connection':'Upgrade', 'Upgrade':'websocket', 'Sec-WebSocket-Version':'13', 'Sec-WebSocket-Key':base64.b64encode(os.urandom(16)).decode()} if upgrade else {}
            if nas:
                data['credentials_sent'] = data.get('credentials_sent', 0) + len({'authorization', 'cookie'} & {k.lower() for k in headers})
            conn.request('GET', endpoint if upgrade else '/ui/' if nas else '/?check=' + token, headers=headers)
            response = conn.getresponse()
            if upgrade:
                data['websocket'] = response.status
                if response.status == 101:
                    challenge = headers['Sec-WebSocket-Key'] + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
                    accept = base64.b64encode(hashlib.sha1(challenge.encode()).digest()).decode()
                    if response.getheader('Upgrade', '').lower() != 'websocket' or response.getheader('Sec-WebSocket-Accept') != accept:
                        data['websocket'] = 0
            else:
                data['http'] = response.status
                page = response.read(262144).lower()
                data['screen'] = name if (b'truenas' if nas else b'proxmox') in page else ''
            conn.close()
    except (OSError, http.client.HTTPException):
        continue
print(json.dumps(output))
""", sys.argv[1]])
PY
'''
    screens = json.loads(remote.run(worker, script, read_only=True, timeout=35).stdout)
    row['responses'] = [k for k, v in screens.items() if v.get('http') == 200 and v.get('screen') == k]
    row['invalid'] = [k for k, v in screens.items() if 'http' in v and k not in row['responses']]
    row['credentials_sent'] = screens['truenas'].get('credentials_sent')
    row.update(capture.observe(translations, settings, worker, row['ip'], ledger) or {})
    row['received'] = {}
    for name in ORIGINS:
        if name == 'truenas':
            continue
        ip = str(ipaddress.ip_address(devices[urlsplit(routes[name]).hostname]))
        host, = [n for n, entry in remote.hosts.items() if n.startswith('pve-') and entry['ip'] == ip]
        command = f"grep -F -- '?check={token}' /var/log/pveproxy/access.log | awk '{{print $1}}'\n"
        try:
            matches = remote.run(host, command, read_only=True, timeout=8).stdout.decode().splitlines()
            if len(matches) == 1:
                address = ipaddress.ip_address(matches[0])
                row['received'][name] = str(getattr(address, 'ipv4_mapped', None) or address)
        except Exception:
            continue
    return screens


######################################################################################################################################################
# combine 関数
# 同一環境の直前の配置だけを重ね、旧IPが解放されたか確認する。
######################################################################################################################################################
def combine(settings, state, number, facts):
    import time
    import json
    from apps import kubectl
    from confirmation.run import confirmation_records as records
    folder, key = records.storage(state)
    old = records.load(folder, key, number + '.json')
    if any(old['anchor'][k] != v for k, v in records.identity(settings, state, number).items()):
        return
    previous = old['facts']
    if previous.get('boundary') is not True or not 0 <= time.time() - old['observed'] < records.TTL:
        return
    pods = json.loads(kubectl('get', 'pods', '-A', '-o', 'json').stdout)['items']
    active = {pod['status'].get('podIP') for pod in pods if pod['status'].get('phase') not in ('Succeeded', 'Failed')}
    current = facts['placements']
    retained = []
    for worker, roles in previous['placements'].items():
        for role, row in roles.items():
            if role == 'probe' or role in current.get(worker, {}) or not row.get('ready') or not 0 <= time.time() - row['at'] < records.TTL:
                continue
            retained.append(row['ip'])
            current.setdefault(worker, {})[role] = row
    if retained:
        facts['old_addresses'] = sum(ip in active for ip in retained)
