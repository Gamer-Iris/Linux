######################################################################################################################################################
# ファイル   : confirmation_infrastructure.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import ipaddress
import json
import secrets
import time
from pathlib import Path

import yaml
from confirmation.run import confirmation_records as records
from confirmation.run.confirmation_records import HOSTS, WORKERS

ORIGINS = ('proxmox1', 'proxmox2', 'proxmox3', 'truenas')


######################################################################################################################################################
# addresses 関数
# 接続先の基準を登録情報から取り出す。
######################################################################################################################################################
def addresses(settings):
    from core.operations_runtime import Remote
    return {name: str(ipaddress.IPv4Address(row['ip'])) for name, row in Remote(settings).hosts.items()}


######################################################################################################################################################
# routes 関数
# 同じ検査PodのUIDと送信元を各workerで比較する。
######################################################################################################################################################
def routes(settings, number, facts):
    from network.homepage_public import load
    from network.calico_pools import pools, PRIVATE, POLICY
    ledger = load(ready=True)['routes']
    dedicated = ipaddress.ip_network(pools(settings['kubernetes']['pod_network_cidr'])[PRIVATE]['cidr'])
    hosts = addresses(settings)
    if number == 'S08-01':
        return facts['allowed'] == {name: ledger[name]['origin'] for name in ORIGINS} and sorted(facts['workers']) == sorted(WORKERS)
    if number == 'S08-05':
        return 0 < facts['probe_ttl'] <= 900 and facts['policy'] == POLICY and bool(facts['probe_uid']) and facts['image_match'] is True
    if number == 'S08-04':
        rows = facts['routes']
        if set(rows) - set(ORIGINS):
            return False
        if not facts['owner_uid'] or facts['owner_uid'] != facts['expected_owner'] or ipaddress.ip_address(facts['pod_ip']) not in dedicated:
            return False
        complete = set(rows) == set(ORIGINS)
        for name, row in rows.items():
            for key, expected in [('origin', ledger[name]['origin']), ('screen', name), ('http', 200)]:
                if row.get(key) is None:
                    complete = False
                elif row[key] != expected:
                    return False
            if row.get('websocket') is None:
                complete = False
            elif row['websocket'] not in ((101,) if name == 'truenas' else (401, 403)):
                return False
            if name != 'truenas':
                if row.get('certificate') is None:
                    complete = False
                elif not row['certificate']:
                    return False
        return True if complete else None
    roles = {'S02-06': ('probe',), 'S08-06': ('probe', 'homepage-information'), 'S08-02': ('cloudflare', 'homepage-information')}[number]
    seen = set()
    complete = True
    for worker in WORKERS:
        for role in roles:
            row = facts.get('placements', {}).get(worker, {}).get(role)
            if not row:
                complete = False
                continue
            if not row['uid'] or row['uid'] in seen or row['uid'] != row['expected_uid'] or not row['owner_uid'] or row['owner_uid'] != row['expected_owner'] or ipaddress.ip_address(row['ip']) not in dedicated:
                return False
            seen.add(row['uid'])
            if number == 'S02-06':
                denied = set(hosts) | {'proxy', 'server1', 'server2', 'database'}
                if len(ledger) != 14 or len(denied) != 13 or sorted(row['listening']) != sorted(denied):
                    complete = False
                from maintenance.optional_services import services
                if sorted(row['public']) != sorted(services(settings, ledger)) or sorted(row['denied']) != sorted(denied):
                    return False
            else:
                if any(values != [hosts[worker]] for values in row.get('translations', {}).values()):
                    return False
                if any(value != hosts[worker] for value in row.get('received', {}).values()):
                    return False
                if row.get('invalid') or row.get('credentials_sent') or row.get('ready') is False:
                    return False
                if set(row.get('received', {})) != set(ORIGINS) - {'truenas'} or any(set(row.get(field, {})) != set(ORIGINS) for field in ('translations', 'responses')):
                    complete = False
    return True if complete else None


######################################################################################################################################################
# compare 関数
# 許可の判定を件数だけで済ませず、設定と対象ごとの観測を照合する。
######################################################################################################################################################
def compare(settings, number, facts):
    if number.startswith('S'):
        return routes(settings, number, facts)
    if number.startswith('K06'):
        from network.calico_pools import check
        cidr = settings['kubernetes']['pod_network_cidr']
        try:
            check(cidr, facts['pools'])
        except ValueError:
            return False
        if number == 'K06-01':
            if specs(facts['initial']) != specs(facts['pools']):
                return False
        return cidr == facts['podSubnet'] == facts['clusterCIDR']
    address = addresses(settings)['ubuntu-101']
    for name in HOSTS:
        row = facts['hosts'][name]
        if row['addresses'] != [address] or type(row['entries']) is not int or row['entries'] != 1:
            return False
        if number == 'K07-01':
            initial = row.get('initial', {})
            if any(initial.get(key) is not None and initial[key] != value for key, value in [('entries', 1), ('addresses', [address]), ('reapplied', [address])]):
                return False
            if row['reapplied'] != [address]:
                return False
        elif row['https'] != [200, 200] or row['verified'] is not True:
            return False
    return number == 'K07-01' or facts['advertise'] == address


######################################################################################################################################################
# pool_sample 関数
# 週次は起動中の資材を直接再検査し、初回適用の結果を転用しない。
######################################################################################################################################################
def pool_sample(settings, state):
    from apps import resource, kubectl
    from network import calico_pools as calico
    observed = pool_config()
    opened = (state / 'published').is_file()
    valid = calico.inspect_live(settings, opened=opened)
    cidr = settings['kubernetes']['pod_network_cidr']
    normal = ipaddress.ip_network(calico.pools(cidr)[calico.NORMAL]['cidr'])
    outside, unexpected, missing = [], [], []
    pods = json.loads(kubectl('get', 'pods', '-A', '-o', 'json').stdout)['items']
    for pod in pods:
        meta, status = pod['metadata'], pod.get('status', {})
        if pod['spec'].get('hostNetwork') or status.get('phase') in ('Failed', 'Succeeded'):
            continue
        annotations = meta.get('annotations', {})
        if any('cni.projectcalico.org/' + key in annotations for key in calico.FORBIDDEN):
            unexpected.append(meta['uid'])
        if not status.get('podIP'):
            missing.append(meta['uid'])
            continue
        if (meta['namespace'], meta.get('labels', {}).get('app')) in calico.APPS:
            continue
        if ipaddress.ip_address(status['podIP']) not in normal:
            outside.append(meta['uid'])
    return dict(observed, allocation=valid if not missing else None, outside_normal=outside, unexpected=unexpected, missing=missing)


######################################################################################################################################################
# initial_pools 関数
# UID確定後に初回と再照合の範囲を結ぶ。
######################################################################################################################################################
def initial_pools(settings, state):
    from apps import resource
    from network import calico_pools as calico
    uid = (state / 'cluster-uid').read_text().strip()
    row = json.loads((state / 'calico-initial.json').read_text())
    if uid != row['uid']:
        raise ValueError('プールの作成元が異なります')
    ticket = records.begin(settings, state, 'K06-01', secrets.token_hex(16), uid)
    calico.verify(settings['kubernetes']['pod_network_cidr'], resource)
    for item in calico.admission():
        current = resource(item['kind'].lower(), calico.POLICY)['spec']
        if current.get('validations', current) != item['spec'].get('validations', item['spec']):
            raise ValueError('プールの受付が異なります')
    if row['events'][-1] == 'reapplied':
        installed(settings, state, ticket, row['initial'], row['events'])


######################################################################################################################################################
# host_samples 関数
# 初回と再起動後で3台分の起動識別子を区別する。
######################################################################################################################################################
def host_samples(settings, state, rebooted=None):
    from bootstrap import api_endpoint
    from confirmation.run import confirmation_capture as capture
    from core.operations_runtime import Remote
    remote = Remote(settings)
    address = addresses(settings)[HOSTS[0]]
    source = Path(api_endpoint.__file__).read_text().split("if __name__ ==")[0]
    ticket = None if rebooted else capture.start(settings, state, 'hosts')
    rows = {}
    for name in (rebooted,) if rebooted else HOSTS:
        script = "python3 - <<'HOSTS'\n" + source + f"\naddress = {address!r}\n" + '''
initial = json.loads(Path('/var/lib/linux-api-observation.json').read_text())
body = Path('/etc/hosts').read_text()
row = sample(address, body, body)
row['initial'] = initial
print(json.dumps(row))
HOSTS
'''
        rows[name] = json.loads(remote.run(name, script, read_only=True, timeout=20).stdout)
    if rebooted:
        row = rows[rebooted]
        if row['boot'] == row['initial']['boot'] or row['addresses'] != [address] or row['entries'] != 1:
            return None
        return row['dns_queries']
    facts = dict(hosts=rows)
    for key in ('conflict_writes', 'other_changes', 'dns_queries'):
        values = [sample.get(key) for row in rows.values() for sample in (row, row['initial'])]
        facts[key] = sum(value for value in values if value is not None) if any(values) or None not in values else None
    facts['initial_complete'] = all(all(row['initial'].get(key) is not None for key in ('entries', 'addresses', 'reapplied')) for row in rows.values())
    capture.finish(settings, state, ticket, {'K07-01': facts})


######################################################################################################################################################
# provisioned 関数
# 全員の参加後に初期設定と接続を個別に確認する。
######################################################################################################################################################
def provisioned(settings, state):
    from confirmation.run import confirmation_capture as capture
    capture.observe(initial_pools, settings, state)
    capture.observe(host_samples, settings, state)
    ticket = capture.start(settings, state, 'K07-02')
    capture.observe(joined, settings, state, ticket)


######################################################################################################################################################
# endpoint_sample 関数
# 管理者用の設定を配らず、各OSで構築時と同じ検証と両経路のTLS確認を行う。
######################################################################################################################################################
def endpoint_sample(settings, state, *, cold_required=True):
    from apps import resource
    from bootstrap import api_endpoint as api
    from core.operations_runtime import Remote
    remote = Remote(settings)
    address = addresses(settings)['ubuntu-101']
    source = Path(api.__file__).read_text().split("if __name__ ==")[0]
    rows = {}
    for name in HOSTS:
        script = "python3 - <<'ENDPOINT'\n" + source + f"\naddress = {address!r}\nverify(address, {name == HOSTS[0]})\n" + """
import http.client
import socket
codes = []
for host in (NAME, address):
    conn = http.client.HTTPSConnection(host, 6443, timeout=8, context=ssl.create_default_context(cafile='/etc/kubernetes/pki/ca.crt'))
    conn.request('GET', '/readyz')
    codes.append(conn.getresponse().status)
    conn.close()
entries = sum(line.partition('#')[0].lower().split()[1:].count(NAME) for line in Path('/etc/hosts').read_text().splitlines())
resolved = sorted({row[4][0] for row in socket.getaddrinfo(NAME, 6443, type=socket.SOCK_STREAM)})
print(json.dumps(dict(addresses=resolved, entries=entries, verified=True, https=codes)))
ENDPOINT
"""
        rows[name] = json.loads(remote.run(name, script, read_only=True, timeout=100).stdout)
    system = 'kube-system'
    config = yaml.safe_load(resource('configmap', 'kubeadm-config', system)['data']['ClusterConfiguration'])
    commands = resource('pod', 'kube-apiserver-ubuntu-101', system)['spec']['containers'][0]['command']
    advertise, = [arg.split('=', 1)[1] for arg in commands if arg.startswith('--advertise-address=')]
    nodes = resource('nodes')['items']
    ready = {row['metadata']['name'] for row in nodes if any(c['type'] == 'Ready' and c['status'] == 'True' for c in row['status']['conditions'])}
    queries = None
    if cold_required:
        folder, secret = records.storage(state)
        cold = records.load(folder, secret, 'cold-start.json')
        uid = (state / 'cluster-uid').read_text().strip()
        if cold['cluster'] != uid or cold['address'] != address or cold['hosts'] != sorted(HOSTS) or not time.time() - records.TTL <= cold['at'] <= time.time():
            return None
        queries = cold['queries']
    service = resource('service', 'kubernetes', 'default')['spec']['clusterIP']
    script = "curl -q --silent --noproxy '*' --cacert /etc/kubernetes/pki/ca.crt --max-time 10 -o /dev/null -w '%{http_code}' https://" + str(ipaddress.ip_address(service)) + "/readyz\n"
    status = remote.run(HOSTS[0], script, read_only=True, timeout=15).stdout.strip()
    return dict(hosts=rows, ready=len(ready) if ready == set(HOSTS) else 0, endpoint=config['controlPlaneEndpoint'], advertise=advertise, config_errors=[name for name, row in rows.items() if row['addresses'] != [address] or row['entries'] != 1], service_tls=status == b'200', cold_dns_queries=queries)


######################################################################################################################################################
# observations 関数
# 作業の実測と週次の再測定で同じ保存・判定処理を使う。
######################################################################################################################################################
def observations(settings, state, numbers, *, permitted):
    result = {}
    for number in numbers:
        try:
            if state is None or number not in permitted:
                result[number] = None
                continue
            probe = {'K06-03': pool_sample, 'K07-03': endpoint_sample}.get(number)
            ticket = None
            if probe:
                run = secrets.token_hex(16)
                ticket = records.begin(settings, state, number, run, (state / 'cluster-uid').read_text().strip())
                sample = probe(settings, state)
                if sample is None:
                    result[number] = None
                    continue
                records.finish(settings, state, ticket, sample)
            result[number] = records.read(settings, state, number, ticket)
            if number in ('K07-01', 'K07-02') and result[number] is True:
                from confirmation.run import confirmation_scenarios as cases
                if not (cases.HERE / 'bootstrap/api_endpoint.py').is_file():
                    result[number] = None
                else:
                    result[number] = cases.run([number], supplements=True)[number]['status'] == 'OK'
        except Exception:
            result[number] = None
    return result


######################################################################################################################################################
# cold_start 関数
# 初回の冷起動で外部DNSの問合せ数を記録し、同じクラスタだけで再利用する。
######################################################################################################################################################
def cold_start(settings, state, queries):
    address = addresses(settings)[HOSTS[0]]
    uid = (state / 'cluster-uid').read_text().strip()
    if set(queries) != set(HOSTS) or not uid or any(type(n) is not int or n < 0 for n in queries.values()):
        raise ValueError('冷起動時の記録が不足しています')
    folder, secret = records.storage(state, True)
    records.save(folder, secret, 'cold-start.json', dict(cluster=uid, address=address, hosts=sorted(queries), queries=sum(queries.values()), at=time.time()))


######################################################################################################################################################
# pool_config 関数
# プール定義と親範囲を同じAPIから再読する。
######################################################################################################################################################
def pool_config():
    from apps import resource
    from network import calico_pools as calico
    config = yaml.safe_load(resource('configmap', 'kubeadm-config', 'kube-system')['data']['ClusterConfiguration'])
    proxy = yaml.safe_load(resource('configmap', 'kube-proxy', 'kube-system')['data']['config.conf'])
    return dict(pools=resource(calico.RESOURCE)['items'], podSubnet=config['networking']['podSubnet'], clusterCIDR=proxy['clusterCIDR'])


######################################################################################################################################################
# specs 関数
# 初回と再適用の比較からAPIの管理情報を除く。
######################################################################################################################################################
def specs(items):
    if len(items) != 2:
        raise ValueError('Poolの対象数が違います')
    if not all(row['metadata'].get('uid') for row in items):
        raise ValueError('プールのUIDがありません')
    return {row['metadata']['name']: (row['metadata']['uid'], row['spec']) for row in items}


######################################################################################################################################################
# installed 関数
# 構築の処理からだけ呼び、初回のAPI再読と再適用後の差を残す。
######################################################################################################################################################
def installed(settings, state, ticket, initial, events):
    if ticket['item'] != 'K06-01':
        raise ValueError('プールの適用記録ではありません')
    observed = pool_config()
    observed.update(events=events, initial=initial, changed_on_reapply=int(specs(initial) != specs(observed['pools'])))
    records.finish(settings, state, ticket, observed)


######################################################################################################################################################
# joined 関数
# 参加処理の直後に三機の実効URLとTLSを再確認する。
######################################################################################################################################################
def joined(settings, state, ticket):
    if ticket['item'] != 'K07-02':
        raise ValueError('参加処理の記録ではありません')
    records.finish(settings, state, ticket, endpoint_sample(settings, state, cold_required=False))
