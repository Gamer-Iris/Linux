######################################################################################################################################################
# ファイル   : confirmation_readonly.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""現在の構成と、試験前に保存した読み取り結果を照合する。"""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import shlex
import ipaddress
from datetime import datetime, timezone

import yaml
from core.manifest_paths import is_manifest_path
from apps import kubectl, forward, request_json
from core.automation_runtime import command; from core.automation_runtime import private_write
from core.operations_runtime import Remote
from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[4]




HERE = Path(__file__).resolve().parents[2]
NAMESPACES = ('homepage', 'navidrome', 'minecraft', 'monitoring', 'mariadb-phpmyadmin', 'cloudflare')
WORKLOADS = ('Deployment', 'StatefulSet', 'DaemonSet', 'Job', 'CronJob')
DECLARATIONS = WORKLOADS + ('PersistentVolumeClaim', 'Prometheus', 'Alertmanager', 'CephConnection', 'Driver', 'OperatorConfig')


######################################################################################################################################################
# key 関数
# 秘密を含めず、対象の種類と配置場所で照合する。
######################################################################################################################################################
def key(resource):
    metadata = resource['metadata']
    return (resource['kind'], metadata.get('namespace', 'default'), metadata['name'])


######################################################################################################################################################
# planned_resources 関数
# 配置済みHelmの宣言と、生成済みアプリmanifestの宣言を読む。
######################################################################################################################################################
def planned_resources(settings=None):
    resources = {}
    root = HERE.parent / 'kubernetes/apps'
    for path in sorted(root.rglob('*.yml')):
        if not is_manifest_path(path, root):
            continue
        if 'secrets' in path.parts:
            continue
        for document in yaml.safe_load_all(path.read_text(encoding='utf-8')):
            if isinstance(document, dict) and document.get('kind') in DECLARATIONS:
                resources[key(document)] = document
    releases = json.loads(command(['helm', 'list', '--all-namespaces', '-o', 'json']).stdout)
    if not releases:
        raise SetupError('配置したHelmの宣言がありません')
    for release in releases:
        raw = command(['helm', 'get', 'manifest', release['name'], '-n', release['namespace']]).stdout
        for document in yaml.safe_load_all(raw):
            if isinstance(document, dict) and document.get('kind') in DECLARATIONS:
                document['metadata'].setdefault('namespace', release['namespace'])
                resources[key(document)] = document
    if settings is not None:
        resources.update(argo_manifests(settings))
    for kind, name, count in (('DaemonSet', 'calico-node', 1), ('Deployment', 'calico-kube-controllers', 1), ('DaemonSet', 'kube-proxy', 1), ('Deployment', 'coredns', 2)):
        value = {'kind': kind, 'metadata': {'name': name, 'namespace': 'kube-system'}, 'spec': {'replicas': count}}
        resources[key(value)] = value
    return expand_controllers(resources)


######################################################################################################################################################
# argo_manifests 関数
# Argo CDが生成した予定の宣言を読み、実際の一覧と混ぜない。
######################################################################################################################################################
def argo_manifests(settings):
    import urllib.request
    import urllib.parse
    from core.automation_runtime import NoRedirect
    result = {}
    apps = json.loads(kubectl('-n', 'argocd', 'get', 'applications', '-o', 'json').stdout)['items']
    declared = {}
    for path in sorted((HERE.parent / 'kubernetes').glob('argo-cd-apps-deployment*.yml')):
        for value in yaml.safe_load_all(path.read_text(encoding='utf-8')):
            if isinstance(value, dict) and value.get('kind') == 'Application':
                declared[value['metadata']['name']] = value['spec']
    if {value['metadata']['name'] for value in apps} != set(declared):
        raise SetupError('Applicationの過不足があります')
    for value in apps:
        expected = declared[value['metadata']['name']]
        if value['spec'].get('source') != expected.get('source') or value['spec'].get('destination') != expected.get('destination'):
            raise SetupError('予定と違う取得元や配置先のApplicationがあります')
    with forward('argocd', 'argocd-server', 80) as base:
        status, session = request_json(base, '/api/v1/session', {'username': 'admin', 'password': settings['argocd']['admin_password']})
        if status != 200 or not session.get('token'):
            raise SetupError('Argo CDの宣言を読み出せません')
        for app in apps:
            name = app['metadata']['name']
            if not re.fullmatch('[a-z0-9-]+', name):
                raise SetupError('アプリの名前が不正です')
            request = urllib.request.Request(base + '/api/v1/applications/' + name + '/manifests', headers={'Authorization': 'Bearer ' + session['token']})
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=30) as response:
                raw = response.read(32 * 1024 * 1024 + 1)
            if len(raw) > 32 * 1024 * 1024:
                raise SetupError('予定の宣言が想定サイズを超えました')
            manifests = json.loads(raw).get('manifests')
            if not isinstance(manifests, list):
                raise SetupError('予定の宣言の応答が違います')
            for manifest in manifests:
                document = yaml.safe_load(manifest)
                if isinstance(document, dict) and document.get('kind') in DECLARATIONS:
                    document['metadata'].setdefault('namespace', app['spec']['destination']['namespace'])
                    result[key(document)] = document
    return result


######################################################################################################################################################
# expand_controllers 関数
# 監視の宣言から作られるStatefulSetと保存領域を展開する。
######################################################################################################################################################
def expand_controllers(resources):
    resources = dict(resources)
    for identity, value in list(resources.items()):
        if identity[0] == 'Driver':
            defaults = [item.get('spec', {}).get('driverSpecDefaults', {}) for k, item in resources.items() if k[0] == 'OperatorConfig' and k[1] == identity[1]]
            if len(defaults) > 1:
                raise SetupError('CSIの既定設定が重複しています')
            default = defaults[0] if defaults else {}
            spec = value.get('spec', {})
            count = spec.get('controllerPlugin', {}).get('replicas', default.get('controllerPlugin', {}).get('replicas', 2))
            # 固定版ceph-csi-operatorの生成規則。3 nodeの構成を前提にする。
            generated = [('Deployment', 'ctrlplugin', count), ('DaemonSet', 'nodeplugin', 1)]
            if spec.get('deployCsiAddons', default.get('deployCsiAddons', False)) and any(kind in identity[2] for kind in ('.rbd.', '.cephfs.')):
                generated.append(('DaemonSet', 'nodeplugin-csi-addons', 1))
            for kind, suffix, replicas in generated:
                declared = {'kind': kind, 'metadata': {'name': identity[2] + '-' + suffix, 'namespace': identity[1]}, 'spec': {'replicas': replicas}}
                resources[key(declared)] = declared
            continue
        if identity[0] not in ('Prometheus', 'Alertmanager'):
            continue
        spec = value.get('spec', {})
        shards = spec.get('shards', 1) if identity[0] == 'Prometheus' else 1
        for shard in range(shards):
            name = identity[0].lower() + '-' + identity[2] + ('-shard-' + str(shard) if shard else '')
            declared = {'kind': 'StatefulSet', 'metadata': {'name': name, 'namespace': identity[1]}, 'spec': {'replicas': spec.get('replicas', 1)}}
            claim = spec.get('storage', {}).get('volumeClaimTemplate')
            if claim:
                claim = dict(claim, metadata=dict(claim.get('metadata', {}), name=identity[0].lower() + '-' + identity[2] + '-db'))
                declared['spec']['volumeClaimTemplates'] = [claim]
            resources[key(declared)] = declared
    return resources


######################################################################################################################################################
# workload_comparison 関数
# 予定した構成の欠落・余分・準備不足を別々に検出する。
######################################################################################################################################################
def workload_comparison(planned, actual, pods, pvcs, intermediates=()):
    expected = {k: v for k, v in planned.items() if k[0] in WORKLOADS}
    current = {key(item): item for item in actual}
    objects = {item['metadata'].get('uid'): item for item in list(actual) + list(intermediates) if item['metadata'].get('uid')}
    ready = bool(expected) and set(expected) == set(current)
    for identity, declaration in expected.items():
        item = current.get(identity, {})
        spec, status = item.get('spec', {}), item.get('status', {})
        if identity[0] in ('Deployment', 'StatefulSet'):
            count = declaration.get('spec', {}).get('replicas', 1)
            ready = ready and count == spec.get('replicas', 1) and status.get('readyReplicas', 0) == count
        if identity[0] == 'DaemonSet':
            ready = ready and status.get('desiredNumberScheduled', 0) > 0 and status.get('numberReady') == status.get('desiredNumberScheduled')
    for pod in pods:
        metadata, status = pod['metadata'], pod.get('status', {})
        owners = metadata.get('ownerReferences', [])
        if not owners or status.get('phase') not in ('Running', 'Succeeded'):
            ready = False
        ancestry = set()
        matched = False
        while len(owners) == 1 and owners[0].get('uid') in objects:
            uid = owners[0]['uid']
            if uid in ancestry:
                break
            ancestry.add(uid)
            parent = objects[uid]
            if parent['metadata'].get('namespace', 'default') != metadata.get('namespace', 'default'):
                break
            if key(parent) in expected:
                matched = True
                break
            owners = parent['metadata'].get('ownerReferences', [])
        ready = ready and matched
        if status.get('phase') == 'Running' and not any(c.get('type') == 'Ready' and c.get('status') == 'True' for c in status.get('conditions', [])):
            ready = False
    expected_claims = {k for k in planned if k[0] == 'PersistentVolumeClaim'}
    for identity, declaration in expected.items():
        if identity[0] == 'StatefulSet':
            for claim in declaration['spec'].get('volumeClaimTemplates', []):
                for ordinal in range(declaration['spec'].get('replicas', 1)):
                    expected_claims.add(('PersistentVolumeClaim', identity[1], claim['metadata']['name'] + '-' + identity[2] + '-' + str(ordinal)))
    claims = {key(item): item for item in pvcs}
    storage = bool(expected_claims) and expected_claims == set(claims) and all(item.get('status', {}).get('phase') == 'Bound' for item in claims.values())
    return {'K01-02': bool(ready and pods), 'K02-01': bool(storage)}


######################################################################################################################################################
# inventory 関数
# 定期Jobの子を除き、宣言したアプリと基盤の構成を照合する。
######################################################################################################################################################
def inventory(settings=None):
    planned = planned_resources(settings)
    raw = json.loads(kubectl('get', 'deployments,statefulsets,daemonsets,jobs,cronjobs', '-A', '-o', 'json').stdout)['items']
    actual = [item for item in raw if not (item['kind'] == 'Job' and any(owner['kind'] == 'CronJob' for owner in item['metadata'].get('ownerReferences', [])))]
    pods = json.loads(kubectl('get', 'pods', '-A', '-o', 'json').stdout)['items']
    pods = [item for item in pods if item['metadata']['namespace'] != 'kube-system' or 'kubernetes.io/config.mirror' not in item['metadata'].get('annotations', {})]
    pvcs = json.loads(kubectl('get', 'pvc', '-A', '-o', 'json').stdout)['items']
    intermediates = json.loads(kubectl('get', 'replicasets,jobs', '-A', '-o', 'json').stdout)['items']
    return workload_comparison(planned, actual, pods, pvcs, intermediates)


######################################################################################################################################################
# capacity 関数
# 実際の割当要求とnodeの利用可能量に10%以上の余裕があるか調べる。
######################################################################################################################################################
def capacity(nodes, pods):
    from validate.validate_capacity import quantity
    available = {node['metadata']['name']: [quantity(node['status']['allocatable']['cpu'], True), quantity(node['status']['allocatable']['memory'])] for node in nodes}
    used = {name: [0, 0] for name in available}
    for pod in pods:
        if pod.get('status', {}).get('phase') in ('Succeeded', 'Failed'):
            continue
        spec = pod['spec']
        if spec.get('nodeName') not in available:
            return False
        sums = [0, 0]
        for container in spec.get('containers', []):
            request = container.get('resources', {}).get('requests', {})
            sums[0] += quantity(request.get('cpu', 0), True)
            sums[1] += quantity(request.get('memory', 0))
        sidecars = [0, 0]
        initialization = [0, 0]
        for container in spec.get('initContainers', []):
            request = container.get('resources', {}).get('requests', {})
            values = [quantity(request.get('cpu', 0), True), quantity(request.get('memory', 0))]
            for index in (0, 1):
                if container.get('restartPolicy') == 'Always':
                    sidecars[index] += values[index]
                    initialization[index] = max(initialization[index], sidecars[index])
                else:
                    initialization[index] = max(initialization[index], sidecars[index] + values[index])
        overhead = spec.get('overhead', {})
        additions = [quantity(overhead.get('cpu', 0), True), quantity(overhead.get('memory', 0))]
        for index in (0, 1):
            used[spec['nodeName']][index] += max(sums[index] + sidecars[index], initialization[index]) + additions[index]
    return bool(available) and all(used[name][index] <= available[name][index] * 0.9 for name in available for index in (0, 1))


######################################################################################################################################################
# services 関数
# サービス名とLANの両方の窓口へ接続し、読み取り専用の共有も照合する。
######################################################################################################################################################
def services(settings):
    from maintenance.optional_services import enabled
    music = enabled(settings)['smb']
    from apps import resource
    from core.browser_runtime import run_browser
    namespace_targets = [
        ('homepage', 'homepage', 80),
        ('navidrome', 'navidrome', 4533),
        ('monitoring', 'grafana', 80),
        ('argocd', 'argocd', 443),
        ('monitoring', 'alertmanager', 9093),
        ('monitoring', 'prometheus', 9090),
        ('mariadb-phpmyadmin', 'phpmyadmin', 80),
        ('minecraft', 'minecraft_server1', 8100),
        ('minecraft', 'minecraft_server2', 8100)
    ]
    actual = json.loads(kubectl('get', 'services', '--all-namespaces', '-o', 'json').stdout)['items']
    targets = []
    for namespace, address, port in namespace_targets:
        if namespace == 'navidrome' and not music:
            continue
        matching = [item for item in actual if item['metadata']['namespace'] == namespace and item.get('spec', {}).get('loadBalancerIP') == settings['network']['service_ips'][address]]
        if len(matching) != 1:
            raise SetupError('予定したServiceの配置が一意ではありません')
        service = matching[0]['metadata']['name']
        targets.append(('K04-01', service + '.' + namespace + '.svc.cluster.local', port))
        targets.append(('K04-02', settings['network']['service_ips'][address], port))
    checks = {'K04-01': True, 'K04-02': True}
    external = [item for item in actual if item.get('spec', {}).get('type') == 'LoadBalancer']
    checks['K04-02'] = bool(external) and all(item['spec'].get('externalTrafficPolicy') == 'Local' for item in external)
    for node in ('ubuntu-101', 'ubuntu-201', 'ubuntu-301'):
        response = run_browser(
            (ROOT / 'platforms/setup/confirmation/external/confirmation_network_worker.py').read_text(encoding='utf-8'), {'targets': targets},
            journal=Path.home() / '.local/state/linux-setup/confirmation-resources.json', node=node
        )
        for key in checks:
            checks[key] = checks[key] and response.get('checks', {}).get(key) is True
    if not music:
        return checks
    deployment = resource('deployment', 'navidrome', 'navidrome')
    mounts = [mount for container in deployment['spec']['template']['spec']['containers'] for mount in container.get('volumeMounts', []) if mount.get('mountPath') == '/music']
    readonly = len(mounts) == 1 and mounts[0].get('readOnly') is True
    if readonly:
        content_digest('navidrome', 'navidrome', '/music')
    return dict(checks, **{'K02-03': readonly})


######################################################################################################################################################
# content_digest 関数
# ファイル名と内容の検証値だけを取得し、内容を保存しない。
######################################################################################################################################################
def content_digest(namespace, deployment, folder):
    if (namespace, deployment, folder) not in (('minecraft', 'minecraft-server1', '/data/plugins'), ('navidrome', 'navidrome', '/music')):
        raise SetupError('読み取り対象が予定外です')
    script = 'set -eu; cd ' + folder + '; find . -type f -print0 | sort -z | xargs -0 -r sha256sum | sha256sum'
    raw = kubectl('-n', namespace, 'exec', 'deployment/' + deployment, '--', 'bash', '-o', 'pipefail', '-c', script).stdout.decode().split()[0]
    if not re.fullmatch('[0-9a-f]{64}', raw):
        raise SetupError('共有の読み取り結果が不正です')
    return raw


######################################################################################################################################################
# receiver 関数
# 単一の準備済み受信PodとServiceの対応を得る。
######################################################################################################################################################
def receiver():
    slices = json.loads(kubectl('-n', 'navidrome', 'get', 'endpointslices', '-l', 'kubernetes.io/service-name=navidrome-service', '-o', 'json').stdout)
    ready = [row for item in slices['items'] for row in item['endpoints'] if row.get('conditions', {}).get('ready') is True and row['targetRef']['kind'] == 'Pod']
    if len(ready) != 1 or ready[0]['nodeName'] not in ('ubuntu-101', 'ubuntu-201', 'ubuntu-301') or not ready[0]['targetRef']['uid']:
        raise SetupError('移動を確認する受信Podが一意ではありません')
    return {'node': ready[0]['nodeName'], 'uid': ready[0]['targetRef']['uid']}


######################################################################################################################################################
# moved 関数
# 移動後に3台からService名とLAN窓口を調べ、途中の再移動も見逃さない。
######################################################################################################################################################
def moved(settings, before):
    current = receiver()
    if current['node'] == before['node'] or current['uid'] == before['uid']:
        return False
    checks = services(settings)
    return checks.get('K04-01') is True and checks.get('K04-02') is True and receiver() == current


######################################################################################################################################################
# snapshot 関数
# 再起動と共有の比較に必要な検証値を収集する。
######################################################################################################################################################
def snapshot(settings, *, samples=True, previous=None):
    from maintenance.optional_services import enabled
    remote = Remote(settings)
    from security.node_guard_control import verify_remote
    state = Path.home() / '.local/state/linux-setup'
    published = None
    if not (state / 'publication-test.json').exists():
        try:
            verify_remote(settings)
            marker = state / 'published'
            published = marker.read_text() if marker.is_file() else 'closed'
        except Exception:
            published = None
    boots = {}
    routes = {}
    for name in sorted(remote.hosts):
        if name.startswith('ubuntu-'):
            raw = remote.run(name, 'cat /proc/sys/kernel/random/boot_id\n').stdout.strip()
            boots[name] = hashlib.sha256(raw).hexdigest()
        if name.startswith('pve-'):
            raw = json.loads(remote.run(name, 'tailscale status --json\n').stdout)
            preferences = json.loads(remote.run(name, 'tailscale debug prefs\n').stdout)
            routes[name] = tailnet_state(raw, preferences)
            if routes[name]:
                addresses = [value for value in raw.get('Self', {}).get('TailscaleIPs', []) if ':' not in value]
                if len(addresses) != 1:
                    routes[name] = False
                    continue
                target = str(ipaddress.IPv4Address(addresses[0]))
                if ipaddress.IPv4Address(target) not in ipaddress.IPv4Network('100.64.0.0/10'):
                    routes[name] = False
                    continue
                jump = 'pve-05' if name == 'pve-04' else 'pve-04'
                relay = remote.base(jump)
                proxy = shlex.join(relay[:-1] + ['-W', target + ':22', relay[-1]])
                argv = remote.base(name)
                argv = argv[:-1] + ['-o', 'HostKeyAlias=' + remote.hosts[name]['ip'], '-o', 'ProxyCommand=' + proxy, remote.hosts[name]['user'] + '@' + target, 'hostname -s']
                routes[name] = command(argv, timeout=30).stdout.decode().strip() == name
    return {
        'schema': 1, 'published': published, 'boots': boots, 'routes': routes,
        'music': content_digest('navidrome', 'navidrome', '/music') if enabled(settings)['smb'] else None,
        'cephfs': pvc_samples(settings, previous) if samples else None
    }


######################################################################################################################################################
# tailnet_state 関数
# 登録切れと不要な経路広告を拒否する。
######################################################################################################################################################
def tailnet_state(status, preferences):
    own = status.get('Self', {})
    if status.get('BackendState') != 'Running' or own.get('Expired') or own.get('KeyExpired'):
        return False
    if preferences.get('AdvertiseRoutes') or preferences.get('AdvertiseExitNode') or preferences.get('RouteAll') or preferences.get('ExitNodeID'):
        return False
    expires = own.get('KeyExpiry')
    if expires and expires != '0001-01-01T00:00:00Z':
        try:
            if datetime.fromisoformat(expires.replace('Z', '+00:00')) <= datetime.now(timezone.utc):
                return False
        except (ValueError, TypeError):
            return False
    return True


######################################################################################################################################################
# compare 関数
# 正常再起動の完了記録と共有の一致を両方条件にする。
######################################################################################################################################################
def compare(before, after, completed, receivers=None):
    result = {}
    result['H04'] = len(after['routes']) == 6 and all(after['routes'].values())
    previous = before.get('published')
    same = bool(re.fullmatch('closed|[0-9a-f]{32}', previous or '')) and previous == after.get('published')
    for index, name in enumerate(('ubuntu-101', 'ubuntu-201', 'ubuntu-301'), 1):
        detail = (receivers or {}).get(name, {})
        initial = detail.get('before_boots', {})
        actual = detail.get('healthy_boots', {})
        valid = same and name in completed and name in before['boots'] and name in after['boots'] and before['boots'][name] != after['boots'][name]
        if valid:
            valid = initial.get(name) == before['boots'][name] and actual.get(name) == after['boots'][name]
            valid = valid and set(initial) == set(actual) == set(before['boots']) and all(actual[key] == initial[key] for key in initial if key != name)
        result['H05-' + str(index).zfill(2)] = reboot_result(detail, name, previous) if valid else False
    result['K02-02'] = same_samples(before.get('cephfs'), after.get('cephfs'))
    moves = [item['delivered'] for name, item in (receivers or {}).items() if name in completed and 'delivered' in item]
    result['K04-03'] = None if before['music'] is None else before['music'] == after['music'] and bool(moves) and all(value is True for value in moves)
    return result


######################################################################################################################################################
# capture 関数
# 事前記録の上書きと別設定での比較を拒否する。
######################################################################################################################################################
def capture(settings, state, identity, mode):
    destination = state / 'confirmation-before.json'
    if mode == 'before':
        current = snapshot(settings)
        if destination.exists() or destination.is_symlink():
            raise SetupError('比較前の記録が既にあります')
        private_write(destination, json.dumps({'identity': identity, 'snapshot': current}))
        return {}
    if not destination.is_file() or destination.is_symlink() or destination.stat().st_mode & 0o077:
        raise SetupError('比較前の記録がありません')
    before = json.loads(destination.read_text())
    if before['identity'] != identity:
        raise SetupError('比較前後で設定が変わっています')
    completed = json.loads((state / 'reboot-vms-complete.json').read_text())
    current = snapshot(settings, previous=before['snapshot'].get('cephfs'))
    return compare(before['snapshot'], current, completed['complete'], completed.get('hosts'))


######################################################################################################################################################
# old_key_rejected 関数
# 旧鍵だけでの認証拒否を、現行鍵での正常接続と対にして調べる。
######################################################################################################################################################
def old_key_rejected(settings, old_key, number):
    if not old_key.is_file() or old_key.is_symlink() or old_key.stat().st_mode & 0o077:
        raise SetupError('旧鍵の専用ファイルが必要です')
    remote = Remote(settings)
    result = {}
    for index, name in enumerate(sorted(remote.hosts), 1):
        key = 'H03-' + str(index).zfill(2)
        if key != number:
            continue
        positive = command(remote.base(name) + ['true']).returncode == 0
        argv = remote.base(name)
        argv[argv.index('-i') + 1] = str(old_key)
        attempt = subprocess.run(argv + ['true'], capture_output=True, timeout=20, check=False)
        # 到達不能やホスト鍵不一致を認証拒否に数えない。
        denied = attempt.returncode == 255 and b'Permission denied (publickey' in attempt.stderr
        result[key] = positive and denied
    if not result:
        raise SetupError('旧鍵と比較する機器を一台だけ指定してください')
    return result


######################################################################################################################################################
# single_node_constraints 関数
# 読み取った配置から一台ずつ除き、分離したPaperと単独制御の停止範囲を再現する。
######################################################################################################################################################
def single_node_constraints(nodes, deployments, pods):
    from core import worker_placement as rules
    if not rules.protected(nodes):
        return False
    targets = rules.paper_locations(deployments, pods)
    if not targets:
        return False
    for stopped in ('ubuntu-101', *rules.WORKERS):
        remaining = set(rules.WORKERS) - {stopped}
        running = {target for target in targets.values() if target != stopped}
        if running != remaining or len(running) != (2 if stopped == 'ubuntu-101' else 1):
            return False
    return True


######################################################################################################################################################
# pvc_samples 関数
# 全対象を読取り専用で開き、前回選定した相対パスと同じファイルだけを照合する。
######################################################################################################################################################
def pvc_samples(settings, previous=None):
    import uuid
    import base64
    from backup import backup_volumes as volumes
    result = {}
    run = 'test-' + uuid.uuid4().hex
    try:
        targets = volumes.inventory(settings)
        for item in targets:
            key, namespace = item['key'], item['namespace']
            selected = (previous or {}).get(key, {}).get('path', '')
            if selected and (not re.fullmatch('[A-Za-z0-9+/]+=*', selected) or len(selected) > 8192):
                return None
            volumes.check_identity(item)
            try:
                volumes.pod(namespace, item['name'], run, writable=False)
                script = r"""set -euo pipefail
cd /volume
if test -n "$1"; then
    file=$(printf '%s' "$1" | base64 -d)
else
    find . -xdev -type f -size +0c -size -8M -mmin +60 -printf '%T@ %p\0' | sort -zn > /tmp/samples
    IFS= read -r -d '' row < /tmp/samples || exit 0
    file=${row#* }
fi
test "$(realpath -e -- "$file")" = "/volume/${file#./}"
test -f "$file" && test -s "$file" || exit 0
printf '%s' "$file" | base64 -w0
printf ' '
sha256sum < "$file"
"""
                raw = volumes.kubectl('-n', namespace, 'exec', '-i', volumes.POD, '--', 'bash', '-s', '--', selected, data=script.encode()).stdout.split()
                if not raw:
                    return None
                name, sha, _ = [value.decode() for value in raw]
                if not base64.b64decode(name, validate=True).startswith(b'./') or not re.fullmatch('[0-9a-f]{64}', sha):
                    return None
                result[key] = dict(uid=item['uid'], handle=item['handle'], path=name, sha256=sha)
                volumes.check_identity(item)
            finally:
                volumes.release_readonly(namespace, run)
    except Exception:
        return None
    return result or None


######################################################################################################################################################
# same_samples 関数
# 検体の欠落や古い単一の検証値を一致とみなさない。
######################################################################################################################################################
def same_samples(before, after):
    for rows in (before, after):
        if not isinstance(rows, dict) or not rows:
            return None
        for row in rows.values():
            if not all(row.get(k) for k in ('uid', 'handle', 'path', 'sha256')) or not re.fullmatch('[a-f0-9]{64}', row['sha256']):
                return None
    return before == after


######################################################################################################################################################
# reboot_result 関数
# 対象機のhealthと監視時系列を確認し、閉鎖中や復帰判定前の公開を合格にしない。
######################################################################################################################################################
def reboot_result(detail, name, publication):
    evidence = detail.get('inspection')
    if not evidence or not detail.get('healthy_at') or not detail.get('started'):
        return None
    if not evidence.get('api') or evidence.get('onboot') != 1 or evidence.get('ready') != ['ubuntu-101', 'ubuntu-201', 'ubuntu-301'] or evidence.get('session') != publication:
        return False
    start, healthy = detail['started'], detail['healthy_at']
    if not 0 < start < healthy:
        return False
    for worker in ('ubuntu-201', 'ubuntu-301'):
        rows = evidence['watches'].get(worker, [])
        if not rows or not any(row['at'] <= start for row in rows) or rows[-1]['at'] <= start or rows[-1]['at'] < healthy - 90:
            return None
        if worker == name:
            boot = rows[-1].get('boot')
            if not boot:
                return None
            if hashlib.sha256(boot.encode()).hexdigest() != detail['healthy_boots'][worker]:
                return False
        if rows[-1]['failures'] or any(not row['muted'] and row['failures'] for row in rows if row['at'] >= start):
            return False
        if name == 'ubuntu-101' and not any(row['muted'] and row['at'] >= start for row in rows):
            return None
        opening = evidence['openings'].get(worker)
        if opening and opening['opened'] >= start and (opening['session'] != publication or opening['opened'] < healthy):
            return False
        if publication == 'closed':
            if opening and opening['opened'] >= start:
                return False
        elif worker == name:
            if not opening:
                return None
            if opening['session'] != publication or opening['opened'] < healthy or hashlib.sha256(opening['boot'].encode()).hexdigest() != detail['healthy_boots'][worker]:
                return False
    return True
