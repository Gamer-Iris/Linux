######################################################################################################################################################
# ファイル   : api_endpoint.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""3台のVMでAPIの共通名を解決し、構築後の接続先を確認する。"""
import ipaddress
import json
from pathlib import Path
import socket
import ssl
import subprocess
import sys

NAME = 'k8s-api.internal'
ENDPOINT = 'https://' + NAME + ':6443'


######################################################################################################################################################
# hosts 関数
# コメントと別名を残し、競合は書き込み前に拒否する。
######################################################################################################################################################
def hosts(text, address):
    address = str(ipaddress.IPv4Address(address))
    result, seen = [], False
    for line in text.splitlines(keepends=True):
        body, mark, comment = line.partition('#')
        fields = body.split()
        aliases = []
        changed = False
        for alias in fields[1:]:
            if alias.lower().rstrip('.') != NAME:
                aliases.append(alias)
            elif fields[0] != address:
                raise ValueError(NAME + ' が別のIPで登録されています')
            elif seen:
                changed = True
            else:
                seen = True
                aliases.append(NAME)
                changed = alias != NAME
        if changed:
            ending = '\n' if line.endswith('\n') else ''
            body = ' '.join([fields[0], *aliases]) if aliases else ''
            line = body + ((' ' if body else '') + mark + comment if mark else ending)
        result.append(line)
    if not seen:
        if text and not text.endswith('\n'):
            result.append('\n')
        result.append(address + ' ' + NAME + '\n')
    return ''.join(result)


######################################################################################################################################################
# boot_identifier 関数
# 同じ起動中に読み直した結果と区別する。
######################################################################################################################################################
def boot_identifier():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


######################################################################################################################################################
# transactions 関数
# 名前解決の前後でOSの問い合わせ累計を比較する。
######################################################################################################################################################
def transactions():
    try:
        raw = subprocess.check_output(['resolvectl', 'statistics'], timeout=3, text=True)
        return int(raw.split('Total Transactions:')[1].split()[0])
    except Exception:
        return None


######################################################################################################################################################
# sample 関数
# 再適用と競合の検査は読み戻した本文の上で行う。
######################################################################################################################################################
def sample(address, before, after):
    first = transactions()
    answers = resolve(address)
    last = transactions()
    entries = after.splitlines()
    conflict = '192.0.2.1' if address != '192.0.2.1' else '192.0.2.2'
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / 'hosts'
        content = conflict + ' ' + NAME
        path.write_text(content)
        try:
            prepare(address, path.parent, True)
        except ValueError:
            rejected = path.read_text() == content
        else:
            rejected = False
    others = []
    for body in (before, after):
        aliases = [
            (fields[0], alias) for line in body.splitlines() if (fields := line.partition('#')[0].split())
            for alias in fields[1:] if alias.lower().rstrip('.') != NAME
        ]
        others.append(aliases)
    return dict(
        entries=sum(line.partition('#')[0].lower().split()[1:].count(NAME) for line in entries),
        addresses=answers, reapplied=answers if hosts(after, address) == after else [],
        conflict_writes=int(not rejected), other_changes=int(others[0] != others[1]),
        dns_queries=last - first if first is not None and last is not None and last >= first else None,
        boot=boot_identifier()
    )


######################################################################################################################################################
# prepare 関数
# 再起動でhostsが再生成される場合も同じ名前を残す。
######################################################################################################################################################
def prepare(address, root, apply):
    changes = []
    for relative in ('hosts', 'cloud/templates/hosts.debian.tmpl', 'cloud/templates/hosts.tmpl'):
        path = root / relative
        if relative != 'hosts' and not path.exists():
            continue
        if path.is_symlink() and (relative == 'hosts' or path.resolve().parent != path.parent):
            raise ValueError('hostsの参照先を確認してください')
        text = path.read_text(encoding='utf-8')
        if relative == 'hosts':
            original = text
        updated = hosts(text, address)
        if text != updated:
            changes.append((path, updated))
    if apply:
        for path, content in changes:
            path.write_text(content, encoding='utf-8')
        resolve(address)
        if root == Path('/etc'):
            try:
                import os
                path = root / 'hosts'
                current = path.read_text()
                body = json.dumps(sample(address, original, current))
                record = Path('/var/lib/linux-api-observation.json')
                with os.fdopen(os.open(record, os.O_CREAT | os.O_NOFOLLOW | os.O_TRUNC | os.O_WRONLY, 0o600), 'w') as output:
                    output.write(body)
            except Exception:
                print('共通名の初回照合は未確認です', file=sys.stderr)
    return bool(changes)


######################################################################################################################################################
# resolve 関数
# DNSに異なる宛先が混ざっていないことを確認する。
######################################################################################################################################################
def resolve(address):
    addresses = {item[4][0] for item in socket.getaddrinfo(NAME, 6443, type=socket.SOCK_STREAM)}
    if addresses != {address}:
        raise ValueError(NAME + ' がubuntu-101の固定IPと一致しません')
    return sorted(addresses)


######################################################################################################################################################
# query 関数
# 認証情報は出力せず、接続先と配備情報だけを取得する。
######################################################################################################################################################
def query(config, *args):
    return subprocess.check_output(['kubectl', '--kubeconfig=/etc/kubernetes/' + config, *args], timeout=30, text=True).strip()


######################################################################################################################################################
# verify 関数
# ノードから共通名で接続し、APIの証明書と各クライアントの接続先を確認する。
######################################################################################################################################################
def verify(address, controller):
    resolve(address)
    context = ssl.create_default_context(cafile='/etc/kubernetes/pki/ca.crt')
    with socket.create_connection((NAME, 6443), timeout=10) as connection:
        with context.wrap_socket(connection, server_hostname=NAME) as tls:
            names = tls.getpeercert()['subjectAltName']
            if ('DNS', NAME) not in names or ('IP Address', address) not in names:
                raise ValueError('API証明書の名前またはIPが一致しません')
    for config in (['admin.conf', 'kubelet.conf'] if controller else ['kubelet.conf']):
        if query(config, 'config', 'view', '--minify', '-o', 'jsonpath={.clusters[0].cluster.server}') != ENDPOINT:
            raise ValueError(config + ' の接続先が共通名と一致しません')
    if controller:
        import yaml
        args = ('-n', 'kube-system', 'get')
        proxy = json.loads(query('admin.conf', *args, 'configmap', 'kube-proxy', '-o', 'json'))
        server = yaml.safe_load(proxy['data']['kubeconfig.conf'])['clusters'][0]['cluster']['server']
        host = query('admin.conf', *args, 'ds', 'kube-proxy', '-o', 'jsonpath={.spec.template.spec.hostNetwork}')
        if server != ENDPOINT or host != 'true':
            raise ValueError('kube-proxyの接続先またはネットワークが不正です')
        for kind, name in [('ds', 'calico-node'), ('deployment', 'calico-kube-controllers')]:
            spec = json.loads(query('admin.conf', *args, kind, name, '-o', 'json'))['spec']['template']['spec']
            if NAME in json.dumps(spec):
                raise ValueError('CalicoのPodにVM専用の名前を指定できません')


if __name__ == '__main__':
    action, ip = sys.argv[1:]
    if action in ('check', 'apply'):
        if prepare(ip, Path('/etc'), action == 'apply'):
            print('changed')
    elif action in ('controller', 'worker'):
        verify(ip, action == 'controller')
    else:
        raise ValueError('APIの確認方法が不正です')
