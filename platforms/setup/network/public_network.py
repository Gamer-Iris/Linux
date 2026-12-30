######################################################################################################################################################
# ファイル   : public_network.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開Podの通信先を、設定されたネットワークから限定する。"""
import ipaddress
from pathlib import Path

import yaml


######################################################################################################################################################
# PolicyDumperクラス
# 既存のYAMLと同じ字下げで許可一覧を出力する。
######################################################################################################################################################
class PolicyDumper(yaml.SafeDumper):
    ##################################################################################################################################################
    # increase_indentメソッド
    # 配列項目にも1段分の字下げを付ける。
    ##################################################################################################################################################
    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)


NAMESPACES = ('homepage', 'navidrome', 'mariadb-phpmyadmin', 'minecraft')


######################################################################################################################################################
# peer 関数
# namespaceと用途の両方が一致するPodだけを選ぶ。
######################################################################################################################################################
def peer(namespace, app):
    return {
        'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': namespace}},
        'podSelector': {'matchLabels': {'app': app}}
    }


######################################################################################################################################################
# ports 関数
# 明示したTCP portだけの許可を作る。
######################################################################################################################################################
def ports(*numbers):
    return [{'protocol': 'TCP', 'port': number} for number in numbers]


######################################################################################################################################################
# address_text 関数
# IPv4射影アドレスはPythonの版にかかわらず16進数で出力する。
######################################################################################################################################################
def address_text(address):
    if address.version == 6 and address.ipv4_mapped is not None:
        value = int(address.ipv4_mapped)
        return f'::ffff:{value >> 16:x}:{value & 65535:x}'
    return str(address)


######################################################################################################################################################
# internet 関数
# 私設網、機器情報、クラスタと管理LANをInternetの許可から除く。
######################################################################################################################################################
def internet(settings):
    denied = [
        '0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8',
        '169.254.0.0/16', '172.16.0.0/12', '192.168.0.0/16', '224.0.0.0/4', '240.0.0.0/4',
        '::/128', '::1/128', '::ffff:0:0/96', '64:ff9b::/96', '64:ff9b:1::/48',
        '100::/64', '2001::/32', '2002::/16', 'fc00::/7', 'fe80::/10', 'ff00::/8',
        settings['network']['lan_cidr'], settings['kubernetes']['pod_network_cidr'],
        settings['kubernetes']['service_network_cidr']
    ]
    networks = [ipaddress.ip_network(value, strict=False) for value in denied]
    return [
        {
            'ipBlock': {
                'cidr': cidr, 'except': [
                    f'{address_text(item.network_address)}/{item.prefixlen}' for item in ipaddress.collapse_addresses(
                        item for item in networks if item.version == version
                    )
                ]
            }
        } for version, cidr in ((4, '0.0.0.0/0'), (6, '::/0'))
    ]


######################################################################################################################################################
# policies 関数
# 既定拒否に加え、アプリ間の必要なportだけを双方向に許可する。
######################################################################################################################################################
def policies(settings, root=None, *, initial=False):
    result = []
    root = Path(root) if root else Path(__file__).resolve().parents[3]
    from network.homepage_network import destinations
    internal = destinations(None if initial else settings, root)

    ##################################################################################################################################################
    # policy 関数
    # 空の許可と、指定していない方向を区別してpolicyを組み立てる。
    ##################################################################################################################################################
    def policy(namespace, name, selector, ingress=None, egress=None):
        spec = {'podSelector': selector, 'policyTypes': []}
        for direction, rules in (('Ingress', ingress), ('Egress', egress)):
            if rules is not None:
                spec['policyTypes'].append(direction)
                spec[direction.lower()] = rules
        result.append(
            {
                'apiVersion': 'networking.k8s.io/v1', 'kind': 'NetworkPolicy',
                'metadata': {
                    'name': name, 'namespace': namespace,
                    'annotations': {'argocd.argoproj.io/sync-wave': '0'}
                }, 'spec': spec
            }
        )

    ##################################################################################################################################################
    # selected 関数
    # 通信を制限するアプリのPodを選ぶ。
    ##################################################################################################################################################
    def selected(app):
        return {'matchLabels': {'app': app}}

    dns = {'to': [peer('kube-system', 'kube-dns')], 'ports': ports(53) + [{'port': 53, 'protocol': 'UDP'}]}
    # CoreDNSではアプリ用のラベルに代えてk8s-appを使う。
    dns['to'][0]['podSelector'] = {'matchLabels': {'k8s-app': 'kube-dns'}}
    web = {'to': internet(settings), 'ports': ports(443)}
    management = [
        {'ipBlock': {'cidr': value}} for value in
        (settings.get('security', {}).get('management_cidrs') or [settings['network']['lan_cidr'], '100.64.0.0/10'])
    ]
    browser = peer('default', 'linux-confirmation-browser')
    database = peer('mariadb-phpmyadmin', 'mariadb')
    consumers = [peer('mariadb-phpmyadmin', 'phpmyadmin')]
    consumers += [peer('minecraft', 'minecraft-' + name) for name in ('proxy', 'server1', 'server2')]
    for namespace in NAMESPACES:
        policy(namespace, 'default-deny', {}, [], [])
        policy(namespace, 'allow-dns', {}, egress=[dns])
    for namespace, app, port in (
        ('homepage', 'homepage', 8081), ('navidrome', 'navidrome', 8081),
        ('mariadb-phpmyadmin', 'phpmyadmin', 80)
    ):
        incoming = [{'from': management + [browser], 'ports': ports(port)}]
        if namespace != 'mariadb-phpmyadmin':
            incoming.append({'from': [peer('cloudflare', 'cloudflare')], 'ports': ports(8082)})
        outgoing = [web]
        if app == 'homepage':
            outgoing = [{'to': [peer('homepage', 'homepage-information')], 'ports': ports(9000, 9001)}]
        if app == 'phpmyadmin':
            incoming.append({'from': [peer('cloudflare', 'cloudflare')], 'ports': ports(80)})
            outgoing.append({'to': [database], 'ports': ports(3306)})
        incoming.append({'from': [peer('homepage', 'homepage-information')], 'ports': ports(80 if app == 'phpmyadmin' else 8082)})
        policy(namespace, 'allow-' + app, selected(app), incoming, outgoing)
    policy(
        'homepage', 'allow-information', selected('homepage-information'),
        [
            {'from': [peer('homepage', 'homepage')], 'ports': ports(9000, 9001)},
            {'from': [peer('cloudflare', 'cloudflare')], 'ports': ports(9002)}
        ],
        [web, *internal, {'to': [peer('cloudflare', 'cloudflare')], 'ports': ports(2000)}]
    )
    policy(
        'mariadb-phpmyadmin', 'allow-database', selected('mariadb'),
        [{'from': consumers, 'ports': ports(3306)}]
    )
    for name in ('proxy', 'server1', 'server2'):
        app = 'minecraft-' + name
        incoming = []
        outgoing = [web, {'to': [database], 'ports': ports(3306)}]
        if name == 'proxy':
            incoming.append({'ports': ports(25565, 19132) + [{'port': 19132, 'protocol': 'UDP'}]})
            outgoing.append({'to': [peer('minecraft', 'minecraft-server1'), peer('minecraft', 'minecraft-server2')], 'ports': ports(25565)})
        else:
            incoming += [
                {'from': [peer('minecraft', 'minecraft-proxy')], 'ports': ports(25565)},
                {'from': [peer('cloudflare', 'cloudflare'), peer('homepage', 'homepage-information'), browser] + management, 'ports': ports(8100)},
                {'from': [peer('minecraft', 'minecraft-maintenance')], 'ports': ports(25575)}
            ]
        policy('minecraft', 'allow-' + app, selected(app), incoming, outgoing)
    policy(
        'minecraft', 'allow-maintenance-rcon', selected('minecraft-maintenance'),
        egress=[{'to': [peer('minecraft', 'minecraft-server1'), peer('minecraft', 'minecraft-server2')], 'ports': ports(25575)}]
    )
    policy('monitoring', 'default-deny-ingress', {}, [])
    policy('monitoring', 'allow-intra-namespace', {}, [{'from': [{'podSelector': {}}]}])
    for name, port in (('grafana', 3000), ('prometheus', 9090), ('alertmanager', 9093)):
        policy(
            'monitoring', 'allow-' + name + '-external', {'matchLabels': {'app.kubernetes.io/name': name}},
            [{'from': management + [browser, peer('cloudflare', 'cloudflare'), peer('homepage', 'homepage-information')], 'ports': ports(port)}]
        )
    policy(
        'monitoring', 'allow-control-plane-admission', {'matchLabels': {'app': 'kube-prometheus-stack-operator', 'release': 'monitoring'}},
        [{'from': [{'ipBlock': {'cidr': str(ipaddress.IPv4Network(settings['kubernetes']['pod_network_cidr']))}}], 'ports': ports(10250)}]
    )
    return result


######################################################################################################################################################
# write 関数
# 旧Minecraftの広い許可を置き換え、任意機能の選別より先に生成する。
######################################################################################################################################################
def write(root, settings, *, initial=False):
    documents = policies(settings, root, initial=initial)
    for namespace in (*NAMESPACES, 'monitoring'):
        name = namespace + '-netpol.yml'
        path = Path(root) / 'platforms/kubernetes/apps' / namespace / name
        header = '#' * 150 + '\n# ファイル   : ' + name + '\n#\n# ' + '-' * 148 + '\n'
        header += '# 【修正履歴】\n# V-001      : 2027/01/09                 Gamer-Iris   新規作成\n#\n' + '#' * 150 + '\n'
        if namespace == 'monitoring':
            header += '# Monitoring NetworkPolicy 設定\n'
        path.write_text(
            header + yaml.dump_all(
                [item for item in documents if item['metadata']['namespace'] == namespace],
                sort_keys=False, allow_unicode=True, Dumper=PolicyDumper
            ), encoding='utf-8', newline='\n'
        )
