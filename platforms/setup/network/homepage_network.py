######################################################################################################################################################
# ファイル   : homepage_network.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開と監視の通信先を、固定経路と確認済みの機器だけに限定する。"""
import ipaddress
import re
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from network.homepage_public import load
from maintenance.optional_services import services
from network.public_network import address_text; from network.public_network import peer; from network.public_network import ports; from network.public_network import PolicyDumper




PODS = {
    'homepage': ('homepage', {'app': 'homepage'}, 8082),
    'homepage_settings': ('homepage', {'app': 'homepage-information'}, 9002),
    'bluemap1': ('minecraft', {'app': 'minecraft-server1'}, 8100),
    'bluemap2': ('minecraft', {'app': 'minecraft-server2'}, 8100),
    'navidrome': ('navidrome', {'app': 'navidrome'}, 8082),
    'phpmyadmin': ('mariadb-phpmyadmin', {'app': 'phpmyadmin'}, 80),
    'argocd': ('argocd', {'app.kubernetes.io/name': 'argocd-server'}, 8080),
    'grafana': ('monitoring', {'app.kubernetes.io/name': 'grafana', 'app.kubernetes.io/instance': 'monitoring'}, 3000),
    'prometheus': ('monitoring', {'app.kubernetes.io/name': 'prometheus'}, 9090),
    'alertmanager': ('monitoring', {'app.kubernetes.io/name': 'alertmanager'}, 9093),
}

# Accessの公開署名鍵をHTTPSで取得する。Cloudflare公表の配信網だけを許可する。
ACCESS_NETWORKS = (
    '103.21.244.0/22', '103.22.200.0/22', '103.31.4.0/22', '104.16.0.0/13',
    '104.24.0.0/14', '108.162.192.0/18', '131.0.72.0/22', '141.101.64.0/18',
    '162.158.0.0/15', '172.64.0.0/13', '173.245.48.0/20', '188.114.96.0/20',
    '190.93.240.0/20', '197.234.240.0/22', '198.41.128.0/17',
    '2400:cb00::/32', '2606:4700::/32', '2803:f800::/32', '2405:b500::/32',
    '2405:8100::/32', '2a06:98c0::/29', '2c0f:f248::/32'
)


MANAGEMENT = (('pve-01', 'proxmox'), ('pve-04', 'proxmox'), ('pve-05', 'proxmox'), ('truenas-401', 'protected_hosts'))
DNS_PATH = 'platforms/kubernetes/apps/coredns/coredns-configmap.yml'


######################################################################################################################################################
# physical 関数
# 管理対象名とIPを既存のinventoryから取得し、重複や欠落で停止する。
######################################################################################################################################################
def physical(settings):
    result = {}
    for name, group in MANAGEMENT:
        nodes = settings['nodes'][group] if group == 'proxmox' else settings['safety'][group]
        matches = [node for node in nodes if node.get('name', '').lower() == name]
        if len(matches) != 1:
            raise ValueError('管理経路のnodeを一意に確認できません: ' + name)
        result[name + '.server.com'] = address_text(ipaddress.ip_address(matches[0]['ip']))
    if len(set(result.values())) != len(result):
        raise ValueError('管理経路の機器IPが重複しています')
    return result


######################################################################################################################################################
# registered 関数
# 管理用DNS zoneから4台を読み、欠落・重複・不正なIPを拒否する。
######################################################################################################################################################
def registered(root):
    core = yaml.safe_load((Path(root) / DNS_PATH).read_text(encoding='utf-8'))['data']['Corefile']
    blocks = re.findall(r'(?m)^server\.com:53 server1\.com:53 server2\.com:53 \{\s*errors\s*hosts /dev/null \{([^{}]*)\}', core)
    if len(blocks) != 1:
        raise ValueError('管理用DNS zoneを一意に確認できません')
    expected = [name + '.server.com' for name, _ in MANAGEMENT]
    values, seen = {}, set()
    for line in blocks[0].splitlines():
        fields = line.split('#', 1)[0].split()
        if not fields or fields == ['no_reverse'] or fields == ['ttl', '30']:
            continue
        if len(fields) != 2 or fields[1] in seen:
            raise ValueError('管理用DNSの登録が不正または重複しています')
        address, name = fields
        seen.add(name)
        try:
            address = address_text(ipaddress.ip_address(address))
        except ValueError:
            raise ValueError('管理用DNSのIP形式が不正です') from None
        if name in expected:
            values[name] = address
        elif not re.fullmatch(r'(?:gamer-iris\.server\.com|navidrome\.server\.com|minecraft\.server[12]\.com)', name):
            raise ValueError('管理用DNSに未知の機器があります')
    if set(values) != set(expected) or len(set(values.values())) != len(expected):
        raise ValueError('管理機器の登録が不足しているかIPが重複しています')
    return {name: values[name] for name in expected}


######################################################################################################################################################
# destinations 関数
# Podの宛先と物理機器の宛先を混ぜず、portごとに許可を作る。
######################################################################################################################################################
def destinations(settings, root):
    config = load(root)
    devices = physical(settings) if settings is not None else registered(root)
    result = []
    for key in services(settings or {}, config['routes']):
        route = config['routes'][key]
        if key in PODS:
            namespace, labels, port = PODS[key]
            target = {'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': namespace}}, 'podSelector': {'matchLabels': labels}}
        else:
            url = urlsplit(route['origin'])
            if url.hostname not in devices or (url.port or (443 if url.scheme == 'https' else 80)) not in (80, 8006):
                raise ValueError('管理経路の物理接続先が許可した機器と違います')
            port = url.port or (443 if url.scheme == 'https' else 80)
            if port != (8006 if url.hostname.startswith('pve-') else 80):
                raise ValueError('管理経路のportが機器と一致しません')
            address = ipaddress.ip_address(devices[url.hostname])
            target = {'ipBlock': {'cidr': address_text(address) + ('/32' if address.version == 4 else '/128')}}
        result.append({'to': [target], 'ports': ports(port)})
    return result


######################################################################################################################################################
# write 関数
# 公開Podの通信先とDNSを生成し、一般のPodに管理LANの許可を足さない。
######################################################################################################################################################
def write(root, settings):
    root = Path(root)
    config = load(root)
    file = root / DNS_PATH
    text = file.read_text(encoding='utf-8')
    previous = registered(root)
    devices = physical(settings) if settings is not None else previous
    for hostname in devices:
        if previous[hostname] != devices[hostname]:
            print('管理機器のIP変更: ' + hostname + ' ' + previous[hostname] + ' -> ' + devices[hostname])
    for hostname in devices:
        text = re.sub(r'(?m)^\s+[0-9a-fA-F:.]+\s+' + re.escape(hostname) + r'\s*\n', '', text)
    marker = '            no_reverse'
    if text.count(marker) != 1:
        raise ValueError('管理用DNS zoneの位置を確認できません')
    text = text.replace(marker, ''.join('            ' + address + ' ' + hostname + '\n' for hostname, address in devices.items()) + marker)
    file.write_text(text, encoding='utf-8', newline='\n')
    rules = destinations(settings, root)
    helper = peer('homepage', 'homepage-information')
    file = root / 'platforms/kubernetes/apps/cloudflare/public-egress.yml'
    text = file.read_text(encoding='utf-8')
    document = yaml.safe_load(text)
    original = document['spec']['egress']
    if len(original) < 2 or not any(port.get('port') == 7844 for port in original[1].get('ports', [])):
        raise ValueError('Cloudflare edgeの既存許可を確認できません')
    certificates = {'to': [{'ipBlock': {'cidr': cidr}} for cidr in ACCESS_NETWORKS], 'ports': ports(443)}
    document['spec']['egress'] = original[:2] + rules + [certificates]
    document['spec']['ingress'] = [{'from': [helper], 'ports': ports(2000)}]
    file.write_text(text[:text.index('apiVersion:')] + yaml.dump(document, Dumper=PolicyDumper, sort_keys=False), encoding='utf-8', newline='\n')
    file = root / 'platforms/kubernetes/apps/cloudflare/cloudflare-deployment.yml'
    text = file.read_text(encoding='utf-8')
    documents = list(yaml.safe_load_all(text))
    deployment = next(item for item in documents if item['kind'] == 'Deployment')
    pod = deployment['spec']['template']['spec']
    pod['containers'][0]['args'] = ['tunnel', '--no-autoupdate', '--metrics', '0.0.0.0:2000', 'run']
    hosts = sorted({urlsplit(config['routes'][key]['origin']).hostname for key in services(settings or {}, config['routes'])})
    pod['initContainers'][0]['name'] = 'verify-origin-dns'
    pod['initContainers'][0]['command'] = ['/bin/sh', '-ec', 'set -eu\nfor name in ' + ' '.join(hosts) + '; do nslookup "$name" >/dev/null 2>&1; done\n']
    documents = [item for item in documents if item['kind'] != 'Service' or item['metadata']['name'] != 'cloudflare-status']
    service = {
        'apiVersion': 'v1', 'kind': 'Service', 'metadata': {'name': 'cloudflare-status', 'namespace': 'cloudflare'},
        'spec': {'selector': {'app': 'cloudflare'}, 'ports': [{'name': 'readiness', 'port': 2000, 'targetPort': 2000}], 'type': 'ClusterIP'}
    }
    header = text[:text.index('apiVersion:')].replace('cloudflare-deployment.yml', 'cloudflare-status.yml')
    (file.parent / 'cloudflare-status.yml').write_text(header + yaml.dump(service, Dumper=PolicyDumper, sort_keys=False), encoding='utf-8', newline='\n')
    file.write_text(text[:text.index('apiVersion:')] + yaml.dump_all(documents, Dumper=PolicyDumper, sort_keys=False), encoding='utf-8', newline='\n')


######################################################################################################################################################
# management_targets 関数
# NetworkPolicyと同じ台帳から物理機の宛先とportだけを取り出す。
######################################################################################################################################################
def management_targets(settings):
    targets = {
        (str(ipaddress.IPv4Interface(rule['to'][0]['ipBlock']['cidr']).ip), rule['ports'][0]['port'])
        for rule in destinations(settings, Path(__file__).resolve().parents[3]) if 'ipBlock' in rule['to'][0]
    }
    return sorted(targets)
