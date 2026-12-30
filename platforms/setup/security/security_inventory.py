######################################################################################################################################################
# ファイル   : security_inventory.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""稼働image・chart・実行版・追加pluginを読み取り、公式告知の照合用に残す。"""
import hashlib
import json
from pathlib import Path
import re
import time

from apps import ROOT, kubectl
from core.automation_runtime import command; from core.automation_runtime import private_write
from core.operations_runtime import Remote
from security.ssh_keys import SetupError



REFERENCES = {
    'homepage': 'https://github.com/gethomepage/homepage/security/advisories',
    'containerd': 'https://github.com/containerd/containerd/security/advisories',
    'runc': 'https://github.com/opencontainers/runc/security/advisories',
    'kubernetes': 'https://kubernetes.io/docs/reference/issues-security/security/',
    'mariadb': 'https://mariadb.com/kb/en/security/',
    'navidrome': 'https://github.com/navidrome/navidrome/security/advisories',
    'ceph': 'https://docs.ceph.com/en/latest/security/',
    'ubuntu': 'https://ubuntu.com/security/notices',
    'debian': 'https://security-tracker.debian.org/tracker/',
}
EXECUTABLES = {
    'homepage-node': ('homepage', 'homepage', 'homepage', ['node', '--version']),
    'navidrome': ('navidrome', 'navidrome', 'navidrome', ['/app/navidrome', '--version']),
    'mariadb': ('mariadb-phpmyadmin', 'mariadb-phpmyadmin-mariadb-deployment', 'mariadb', ['mariadbd', '--version']),
}


######################################################################################################################################################
# version_text 関数
# 版の出力から数値の版だけを取り、任意の応答本文を記録しない。
######################################################################################################################################################
def version_text(raw):
    versions = re.findall(r'(?<![0-9])[0-9]+\.[0-9]+\.[0-9]+(?:[.+~-][A-Za-z0-9.+~-]+)?', raw.decode('utf-8', errors='replace'))
    return sorted(set(versions))


######################################################################################################################################################
# plugins 関数
# 配置済みJARを全件列挙し、未知の追加物も未照合として残す。
######################################################################################################################################################
def plugins(state):
    lock = json.loads((ROOT / 'platforms/kubernetes/apps/minecraft/settings/minecraft-jars.lock.json').read_text())
    hashes = {value['sha256']: {'component': name, 'version': value.get('version'), 'build': value.get('build'), 'source': value['url']} for name, value in lock.items()}
    greetmate = state / 'minecraft/artifacts/greetmate.jar'
    if greetmate.is_file() and not greetmate.is_symlink():
        hashes[hashlib.sha256(greetmate.read_bytes()).hexdigest()] = {'component': 'greetmate', 'source': 'registered repository release'}
    rows = []
    for name in ('minecraft-proxy', 'minecraft-server1', 'minecraft-server2'):
        folder = '/server' if name == 'minecraft-proxy' else '/data'
        script = '''set -eu
for file in FOLDER/plugins/*.jar; do
    [ -f "$file" ] || continue
    sha256sum -- "$file"
done
'''.replace('FOLDER', folder)
        output = kubectl('-n', 'minecraft', 'exec', '-i', 'deployment/' + name, '-c', name, '--', 'sh', '-s', data=script.encode()).stdout.decode()
        for line in output.splitlines():
            digest, separator, filename = line.partition('  ')
            if not separator or not re.fullmatch('[a-f0-9]{64}', digest) or not re.fullmatch(re.escape(folder) + r'/plugins/[A-Za-z0-9._-]+\.jar', filename):
                raise SetupError('plugin一覧の形式を確認できません')
            rows.append(dict(hashes.get(digest, {'component': 'unconfirmed'}), server=name, sha256=digest, match='locked' if digest in hashes else 'unconfirmed'))
    if not rows:
        raise SetupError('稼働pluginを確認できません')
    return rows


######################################################################################################################################################
# collect 関数
# 実機の版を固定値と分けて保存し、取得できない部品は未確認とする。
######################################################################################################################################################
def collect(settings, state):
    rows = []
    collected = {}
    for pod in json.loads(kubectl('get', 'pods', '--all-namespaces', '-o', 'json').stdout)['items']:
        wanted = {item['name']: item['image'] for group in ('containers', 'initContainers') for item in pod['spec'].get(group, [])}
        for group in ('containerStatuses', 'initContainerStatuses'):
            for item in pod.get('status', {}).get(group, []):
                image = item.get('imageID', '')
                if image and image not in collected:
                    try:
                        script = "if command -v dpkg-query >/dev/null; then dpkg-query -W -f='${binary:Package} ${Version}\\n'; elif command -v apk >/dev/null; then apk info -v; else exit 3; fi"
                        output = kubectl('-n', pod['metadata']['namespace'], 'exec', pod['metadata']['name'], '-c', item['name'], '--', 'sh', '-ec', script).stdout.decode()
                        if any(not re.fullmatch('[A-Za-z0-9.+~_: -]+', row) for row in output.splitlines()):
                            raise ValueError('package output')
                        collected[image] = output.splitlines() or 'unconfirmed'
                    except Exception:
                        collected[image] = 'unconfirmed'
                rows.append({'namespace': pod['metadata']['namespace'], 'container': item['name'], 'requested_image': wanted[item['name']], 'running_image': image, 'components': collected.get(image, 'unconfirmed')})
    result = {'checked_at': time.time(), 'images': rows, 'charts': json.loads(command(['helm', 'list', '--all-namespaces', '--all', '-o', 'json']).stdout), 'versions': {}, 'hosts': {}, 'official_advisories': REFERENCES, 'unconfirmed': []}
    for name, (namespace, deployment, container, args) in EXECUTABLES.items():
        if name == 'navidrome' and not settings.get('features', {}).get('smb', True):
            continue
        try:
            versions = version_text(kubectl('-n', namespace, 'exec', 'deployment/' + deployment, '-c', container, '--', *args).stdout)
            if not versions:
                raise ValueError('version missing')
            result['versions'][name] = versions
        except Exception:
            result['unconfirmed'].append(name)
    for name, action in [('minecraft-plugins', lambda: plugins(state))]:
        try:
            result[name] = action()
        except Exception:
            result['unconfirmed'].append(name)
    remote = Remote(settings)
    for name in sorted(remote.hosts):
        try:
            script = "dpkg-query -W -f='${binary:Package}\t${Version}\n'\n"
            rows = remote.run(name, script, read_only=True).stdout.decode().splitlines()
            packages = dict(row.split('\t', 1) for row in rows)
            result['hosts'][name] = {'packages': packages}
            if name.startswith('ubuntu-'):
                raw = remote.run(name, 'containerd --version\nrunc --version\nuname -r\n', read_only=True).stdout
                result['hosts'][name]['runtime_and_kernel'] = version_text(raw)
        except Exception:
            result['unconfirmed'].append(name)
    private_write(state / 'security-inventory.json', json.dumps(result, ensure_ascii=False, indent=2))
    print('稼働版の一覧を所有者限定で保存しました。image内の未照合部品と公式告知を確認してください', flush=True)
    return result
