######################################################################################################################################################
# ファイル   : trial_media.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開の固定部品と試験向けの明示した項目だけで読取り専用媒体を組み立てる。"""
import concurrent.futures
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile

import yaml

from confirmation.game import confirmation_java as java
from confirmation.game import confirmation_node as node
from confirmation.game import trial_guest as guest
from security.ssh_keys import SetupError

HERE = Path(__file__).parent
ROOT = HERE.parents[3]


######################################################################################################################################################
# fixed 関数
# 公開元とSHAを版管理の台帳に限定する。
######################################################################################################################################################
def fixed():
    data = json.loads((ROOT / 'platforms/settings/versions.lock.json').read_text(encoding='utf-8'))
    cloud, runtime = data['audit']['cloud'], data['runtime_binaries']
    candidate = data.get('upgrade_artifacts', {}).get('cloud_image')
    if candidate:
        url, name = candidate['url'].rsplit('/', 1)
        cloud = {'url': url, 'file': name, 'sha256': candidate['sha256']}
    if (cloud['url'], cloud['file']) != (data['extra']['cloud-image-url'], data['extra']['cloud-image-file']):
        raise SetupError('OSの新しい版と検証値を同じ提案で確定してください')
    if not re.fullmatch(r'https://cloud-images\.ubuntu\.com/(noble/\d{8}|releases/noble/release-\d{8}(?:\.\d+)?)', cloud['url']) or cloud['file'] not in ('noble-server-cloudimg-amd64.img', 'ubuntu-24.04-server-cloudimg-amd64.img'):
        raise SetupError('試験OSの配布版が固定されていません')
    for item in (cloud, runtime['containerd'], runtime['runc']):
        if not re.fullmatch('[a-f0-9]{64}', item['sha256']):
            raise SetupError('試験用の照合値がありません')
    return {key: cloud[key] for key in ('url', 'file', 'sha256')}, runtime, data['images']


######################################################################################################################################################
# binaries 関数
# 認証を持ち出さず公式の実行部品だけをコピーする。
######################################################################################################################################################
def binaries(folder, runtime):
    for name, repo, version in [('containerd', 'containerd/containerd', runtime['version']), ('runc', 'opencontainers/runc', runtime['runc_version'])]:
        item = runtime[name]
        if not item['url'].startswith(f'https://github.com/{repo}/releases/download/v{version}/'):
            raise SetupError('OCI実行部の版が一致しません')
        with urllib.request.urlopen(item['url'], timeout=60) as response, (folder / name).open('wb') as out:
            shutil.copyfileobj(response, out)
        with (folder / name).open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != item['sha256']:
                raise SetupError('OCI実行部の照合に失敗しました')


######################################################################################################################################################
# source 関数
# 匿名の読取り権限で固定したDocker Hubの部品だけを開く。
######################################################################################################################################################
def source(repository, kind, digest):
    if not re.fullmatch(r'sha256:[a-f0-9]{64}', digest) or kind not in ('blobs', 'manifests'):
        raise SetupError('OCI部品の照合値が不正です')
    query = urllib.parse.urlencode({'service': 'registry.docker.io', 'scope': 'repository:' + repository + ':pull'})
    with urllib.request.urlopen('https://auth.docker.io/token?' + query, timeout=20) as response:
        token = json.load(response)['token']
    request = urllib.request.Request('https://registry-1.docker.io/v2/' + repository + '/' + kind + '/' + digest)
    request.add_unredirected_header('Authorization', 'Bearer ' + token)
    if kind == 'manifests':
        request.add_header('Accept', ', '.join(['application/vnd.oci.image.index.v1+json', 'application/vnd.docker.distribution.manifest.list.v2+json', 'application/vnd.oci.image.manifest.v1+json', 'application/vnd.docker.distribution.manifest.v2+json']))
    return urllib.request.urlopen(request, timeout=60)


######################################################################################################################################################
# manifest 関数
# 検証前のmanifestに書かれた依存先は使わない。
######################################################################################################################################################
def manifest(repository, digest):
    with source(repository, 'manifests', digest) as response:
        raw = response.read(8 << 20)
    if 'sha256:' + hashlib.sha256(raw).hexdigest() != digest:
        raise SetupError('OCI manifestのdigestが一致しません')
    data = json.loads(raw)
    if data['schemaVersion'] != 2:
        raise SetupError('OCI manifestの形式が違います')
    return raw, data


######################################################################################################################################################
# member 関数
# 媒体には通常ファイルだけを書き込む。
######################################################################################################################################################
def member(archive, key, raw):
    entry = tarfile.TarInfo(key)
    entry.size = len(raw)
    archive.addfile(entry, io.BytesIO(raw))


######################################################################################################################################################
# images 関数
# 101の本番用キャッシュを使わず、固定版のamd64層だけを照合する。
######################################################################################################################################################
def images(folder, refs):
    index = {'schemaVersion': 2, 'manifests': []}
    seen = set()
    aliases = {}
    with tarfile.open(folder / 'images.tar', 'w') as archive:
        member(archive, 'oci-layout', b'{"imageLayoutVersion":"1.0.0"}')
        for ref in sorted(set(refs.values())):
            match = re.fullmatch(r'docker.io/((?:library|itzg)/[\w.-]+)(?::[\w.-]+)?@(sha256:[a-f0-9]{64})', ref)
            if not match:
                raise SetupError('試験imageの固定値に誤りがあります')
            repository, digest = match.groups()
            raw, data = manifest(repository, digest)
            if 'manifests' in data:
                child, = [item for item in data['manifests'] if item.get('platform', {}).get('os') == 'linux' and item['platform'].get('architecture') == 'amd64']
                digest = child['digest']
                raw, data = manifest(repository, digest)
            alias = 'docker.io/' + repository + ':trial-' + digest[7:]
            aliases[ref] = alias
            descriptor = {
                'digest': digest, 'size': len(raw), 'mediaType': data['mediaType'],
                'annotations': {'io.containerd.image.name': alias, 'org.opencontainers.image.ref.name': alias.split(':')[-1]}
            }
            index['manifests'].append(descriptor)
            member(archive, 'blobs/sha256/' + digest[7:], raw)
            for layer in [data['config'], *data['layers']]:
                key = layer['digest']
                if key in seen:
                    continue
                size = layer['size']
                if not 0 < size <= 2 << 30 or archive.offset + size > 5 << 30:
                    raise SetupError('試験用imageの合計が媒体の上限を超えます')
                entry = tarfile.TarInfo('blobs/sha256/' + key[7:])
                entry.size = size
                with source(repository, 'blobs', key) as stream, tempfile.TemporaryFile(dir=folder) as temporary:
                    remaining = size
                    check = hashlib.sha256()
                    while remaining:
                        block = stream.read(min(remaining, 1 << 20))
                        if not block:
                            raise SetupError('試験用imageが途中で切れました')
                        check.update(block)
                        temporary.write(block)
                        remaining -= len(block)
                    if stream.read(1) or 'sha256:' + check.hexdigest() != key:
                        raise SetupError('試験用imageの層が一致しません')
                    temporary.seek(0)
                    archive.addfile(entry, temporary)
                seen.add(key)
        member(archive, 'index.json', json.dumps(index).encode())
    return {name: aliases[ref] for name, ref in refs.items()}


######################################################################################################################################################
# clients 関数
# 公式の接続部品を照合し、依存先を媒体内のファイルに固定する。
######################################################################################################################################################
def clients(folder, lock):
    source = HERE / 'clients'
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        for role in guest.JAVA:
            (folder / role / 'lib').mkdir()
            shutil.copyfile(source / 'ConfirmationClient.java', folder / role / 'ConfirmationClient.java')
        for index, raw in enumerate(executor.map(java.artifact, lock['java']['dependencies'])):
            for role in guest.JAVA:
                (folder / role / 'lib' / f'dependency-{index}.jar').write_bytes(raw)
        destination = folder / 'bedrock-client'
        packages = list(node.packages().items())
        paths = {}
        for index, raw in enumerate(executor.map(node.download, packages)):
            target = destination / f'dependency-{index}.tgz'
            target.write_bytes(raw)
            paths[packages[index][0]] = 'file:' + target.name
        manifests = json.loads((source / 'package-lock.json').read_text())
        for key, item in manifests['packages'].items():
            if key:
                item['resolved'] = paths[item['resolved']]
        (destination / 'package-lock.json').write_text(json.dumps(manifests))
        for name in ('isolated.js', 'package.json'):
            shutil.copyfile(source / name, destination / name)


######################################################################################################################################################
# jars 関数
# 主jarと照合済みplugin以外は固定したPaperの元ファイルだけを認める。
######################################################################################################################################################
def jars(files, main):
    allowed = {name: raw for name, raw in files.items() if name == main or re.fullmatch(r'plugins/[\w.-]+\.jar', name)}
    with zipfile.ZipFile(io.BytesIO(files[main])) as archive:
        if 'META-INF/download-context' in archive.namelist():
            digest, url, filename = archive.read('META-INF/download-context').decode().strip().split('\t')
            if not re.fullmatch(r'[\w.-]+\.jar', filename) or not url.startswith('https://'):
                raise SetupError('Paperの初期化ファイルが不正です')
            path = 'cache/' + filename
            raw = files[path]
            if hashlib.sha256(raw).hexdigest().lower() != digest.lower():
                raise SetupError('Paperの元ファイルが一致しません')
            allowed[path] = raw
    return allowed


######################################################################################################################################################
# stage 関数
# 固定版と試験の所有印を起動ごとの照合に使う。
######################################################################################################################################################
def stage(folder, record, lock, context):
    from confirmation.game import confirmation_isolated as game
    cloud, runtime, catalog = fixed()
    refs = {}
    for role in guest.ROLES:
        (folder / role).mkdir()
        if role in guest.GAMES:
            key = 'itzg/bungeecord:latest' if role == 'proxy' else 'itzg/minecraft-server:java25'
            if game.deployment(role) != catalog[key]['pinned']:
                raise SetupError('ゲームの固定imageが一致しません')
            ref = catalog[key]['pinned']
        elif role == 'database':
            ref = catalog['mariadb:latest']['pinned']
            manifest = ROOT / 'platforms/kubernetes/apps/mariadb-phpmyadmin/mariadb-phpmyadmin-mariadb-deployment.yml'
            db = next(row for row in yaml.safe_load_all(manifest.read_text(encoding='utf-8')) if row and row.get('kind') == 'Deployment')
            if db['spec']['template']['spec']['containers'][0]['image'] != ref:
                raise SetupError('DBの固定imageが一致しません')
        else:
            ref = lock['java_image' if role in guest.JAVA else 'bedrock_image']
        refs[role] = 'docker.io/' + ('' if '/' in ref else 'library/') + ref
    plan = {'images': refs, 'runtime': {name: runtime[name]['sha256'] for name in ('containerd', 'runc')}, 'main': {}}
    versions = game.versions()
    for role in guest.GAMES:
        files, main = game.bundle(role, versions)
        plan['main'][role] = main
        selected = jars(files, main)
        selected.update(game.configure(role, guest.ADDRESSES, context['name'], context['observers']))
        for path, raw in selected.items():
            target = folder / role / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        del selected, files
    clients(folder, lock)
    binaries(folder, runtime)
    plan['mounted'] = images(folder, refs)
    shutil.copyfile(HERE / 'trial_guest.py', folder / 'guest.py')
    plan['version'] = hashlib.sha256(json.dumps([cloud, runtime, versions, lock], sort_keys=True).encode()).hexdigest()
    (folder / 'meta-data').write_text('instance-id: trial-' + record['run'] + '\n')
    (folder / 'user-data').write_text("#cloud-config\nusers: []\nssh_pwauth: false\nruncmd:\n  - [mkdir, -p, /mnt/trial]\n  - [mount, -o, ro, /dev/sr0, /mnt/trial]\n  - [python3, /mnt/trial/guest.py]\n")
    plan['identity'] = [record['vmid'], record['run'], guest.fingerprint(folder, plan)]
    (folder / 'plan.json').write_text(json.dumps(plan))
    return plan, cloud
