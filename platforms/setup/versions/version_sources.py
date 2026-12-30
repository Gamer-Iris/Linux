######################################################################################################################################################
# ファイル   : version_sources.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""台帳に指定した公式配布元から、安定版と検証済み配布物を取得する。"""
import hashlib
import io
import json
import os
import re
from pathlib import Path
import subprocess
import tarfile
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import yaml
from security.ssh_keys import SetupError




USER_AGENT = 'Linux-version-review/1.0 (https://github.com/Gamer-Iris/Linux)'
STABLE = re.compile(r'v?(\d+(?:\.\d+){1,3})(?:-stable)?')


######################################################################################################################################################
# PublicRedirectクラス
# 配布物のHTTPS転送は許し、別hostへの転送には認証ヘッダーを持ち出さない。
######################################################################################################################################################
class PublicRedirect(urllib.request.HTTPRedirectHandler):
    ##################################################################################################################################################
    # redirect_requestメソッド
    # 転送先を先に検査してから、必要な公開downloadだけを続ける。
    ##################################################################################################################################################
    def redirect_request(self, request, response, code, message, headers, new_url):
        if urllib.parse.urlsplit(new_url).scheme != 'https':
            raise SetupError('HTTPS以外へ転送しません')
        redirected = super().redirect_request(request, response, code, message, headers, new_url)
        if urllib.parse.urlsplit(request.full_url).netloc != urllib.parse.urlsplit(new_url).netloc:
            redirected.remove_header('Authorization')
        return redirected


######################################################################################################################################################
# release_key 関数
# 数字の安定版だけを比較し、alpha・beta・RCを候補に入れない。
######################################################################################################################################################
def release_key(value):
    match = STABLE.fullmatch(str(value))
    if not match:
        raise SetupError('安定版として比較できない版です')
    return tuple(int(part) for part in match[1].split('.'))


######################################################################################################################################################
# fetch 関数
# HTTPSだけを読み、転送後のschemeと取得サイズを検査する。
######################################################################################################################################################
def fetch(url, *, limit=256 * 1024 * 1024, headers=None):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != 'https' or parts.username or parts.password or not parts.hostname:
        raise SetupError('配布元は認証情報を含まないHTTPS URLにしてください')
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, **(headers or {})})
    with urllib.request.build_opener(PublicRedirect()).open(request, timeout=90) as response:
        if urllib.parse.urlsplit(response.url).scheme != 'https':
            raise SetupError('配布元がHTTPS以外へ転送されました')
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise SetupError('配布物のサイズが上限を超えました')
    return raw


######################################################################################################################################################
# json_document 関数
# 公開metadataを小さいサイズ上限で読む。
######################################################################################################################################################
def json_document(url):
    headers = {}
    if urllib.parse.urlsplit(url).hostname == 'api.github.com' and os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('GITHUB_TOKEN'):
        headers['Authorization'] = 'Bearer ' + os.environ['GITHUB_TOKEN']
    return json.loads(fetch(url, limit=8 * 1024 * 1024, headers=headers))


######################################################################################################################################################
# artifact 関数
# 実際の配布物からSHA256を計算し、公表checksumがある場合は必ず照合する。
######################################################################################################################################################
def artifact(url, expected=None):
    raw = fetch(url)
    digest = hashlib.sha256(raw).hexdigest()
    if expected is not None and (not re.fullmatch('[a-f0-9]{64}', expected.removeprefix('sha256:')) or digest != expected.removeprefix('sha256:')):
        raise SetupError('配布物のchecksumが一致しません')
    return {'url': url, 'sha256': digest, 'bytes': len(raw)}, raw


######################################################################################################################################################
# github 関数
# prereleaseを除いた公式Releaseと、名前が一意に一致する配布物を取得する。
######################################################################################################################################################
def github(source):
    repository = source['repository']
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository):
        raise SetupError('公式repository名が不正です')
    base = 'https://api.github.com/repos/' + repository
    release = json_document(base + '/releases/latest')
    if release.get('draft') or release.get('prerelease'):
        raise SetupError('公開済みの安定Releaseではありません')
    version = release['tag_name']
    release_key(version)
    result = {'version': version, 'release': release['html_url'], 'artifacts': {}}
    for name, pattern in source.get('assets', {}).items():
        matches = [item for item in release['assets'] if re.fullmatch(pattern, item['name'])]
        if len(matches) != 1:
            raise SetupError('公式Releaseの配布物を一意に取得できません')
        item = matches[0]
        result['artifacts'][name] = artifact(item['browser_download_url'], item.get('digest'))[0]
    if source.get('action'):
        ref = json_document(base + '/git/ref/tags/' + urllib.parse.quote(version, safe=''))['object']
        for _ in range(5):
            if ref['type'] == 'commit':
                break
            if ref['type'] != 'tag':
                raise SetupError('Actionのtagがcommitを参照していません')
            ref = json_document(base + '/git/tags/' + ref['sha'])['object']
        if ref['type'] != 'commit' or not re.fullmatch('[a-f0-9]{40}', ref['sha']):
            raise SetupError('Actionのcommitを確認できません')
        result['commit'] = ref['sha']
    return result


######################################################################################################################################################
# helm 関数
# 公式indexの安定chartをchecksumで照合し、内包するKubernetes要件も返す。
######################################################################################################################################################
def helm(source):
    index_url = source['index']
    index = yaml.safe_load(fetch(index_url, limit=32 * 1024 * 1024))
    candidates = [item for item in index['entries'][source['chart']] if STABLE.fullmatch(item['version'])]
    item = max(candidates, key=lambda row: release_key(row['version']))
    url = urllib.parse.urljoin(index_url, item['urls'][0])
    record, raw = artifact(url, item['digest'])
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as archive:
        path = source['chart'] + '/Chart.yaml'
        member = archive.getmember(path)
        if not member.isfile() or member.size > 1024 * 1024:
            raise SetupError('chartのmetadataが不正です')
        metadata = yaml.safe_load(archive.extractfile(member).read())
    if metadata['version'] != item['version']:
        raise SetupError('chartとindexの版が一致しません')
    return {'version': item['version'], 'release': index_url, 'artifacts': {'chart': record}, 'kubeVersion': metadata.get('kubeVersion')}


######################################################################################################################################################
# pypi 関数
# 安定版の公式metadataと配布物を、yankとchecksumを確認して取得する。
######################################################################################################################################################
def pypi(source):
    package = source['package']
    if not re.fullmatch('[A-Za-z0-9_.-]+', package):
        raise SetupError('Python package名が不正です')
    url = 'https://pypi.org/pypi/' + package + '/json'
    data = json_document(url)
    candidates = [version for version, rows in data['releases'].items() if STABLE.fullmatch(version) and any(not row.get('yanked') for row in rows)]
    version = max(candidates, key=release_key)
    records = {}
    for item in data['releases'][version]:
        if not item.get('yanked') and (item['packagetype'] == 'sdist' or re.fullmatch(source.get('wheel', r'.*-py3-none-any\.whl'), item['filename'])):
            records[item['filename']] = artifact(item['url'], item['digests']['sha256'])[0]
    if not records:
        raise SetupError('Python配布物を取得できません')
    return {'version': version, 'release': url, 'artifacts': records, 'requires_python': data['info'].get('requires_python')}


######################################################################################################################################################
# maven 関数
# 公式Maven repositoryの安定版から、pomと実jarを取得する。
######################################################################################################################################################
def maven(source):
    base = source['repository'].rstrip('/') + '/' + source['group'].replace('.', '/') + '/' + source['artifact'] + '/'
    metadata = ET.fromstring(fetch(base + 'maven-metadata.xml', limit=1024 * 1024))
    versions = [row.text for row in metadata.findall('./versioning/versions/version') if STABLE.fullmatch(row.text or '')]
    version = max(versions, key=release_key)
    prefix = base + version + '/' + source['artifact'] + '-' + version
    records = {suffix: artifact(prefix + '.' + suffix)[0] for suffix in ('pom', 'jar')}
    return {'version': version, 'release': base + 'maven-metadata.xml', 'artifacts': records}


######################################################################################################################################################
# paper 関数
# 公式download serviceの最新系列からSTABLEのbuildだけを選ぶ。
######################################################################################################################################################
def paper(source):
    base = 'https://fill.papermc.io/v3/projects/paper'
    project = json_document(base)
    versions = [version for group in project['versions'].values() for version in group if STABLE.fullmatch(version) and (not source.get('family') or version == source['family'])]
    for version in sorted(versions, key=release_key, reverse=True):
        builds = json_document(base + '/versions/' + version + '/builds')
        stable = [item for item in builds if item.get('channel') == 'STABLE']
        if stable:
            item = max(stable, key=lambda row: row['id'])
            download = item['downloads']['server:default']
            record = artifact(download['url'], download['checksums']['sha256'])[0]
            return {'version': version, 'build': item['id'], 'release': base + '/versions/' + version + '/builds/' + str(item['id']), 'artifacts': {'jar': record}}
    raise SetupError('STABLEのPaper配布物がありません')


######################################################################################################################################################
# registry 関数
# OCI manifestそのものをhashし、amd64の実行用manifestを確認する。
######################################################################################################################################################
def registry(source):
    url = source['url']
    parts = urllib.parse.urlsplit(url)
    headers = {'Accept': ', '.join(('application/vnd.oci.image.index.v1+json', 'application/vnd.docker.distribution.manifest.list.v2+json', 'application/vnd.oci.image.manifest.v1+json', 'application/vnd.docker.distribution.manifest.v2+json'))}
    if parts.hostname == 'registry-1.docker.io':
        repository = parts.path.split('/v2/', 1)[1].split('/manifests/', 1)[0]
        token = json_document('https://auth.docker.io/token?' + urllib.parse.urlencode({'service': 'registry.docker.io', 'scope': 'repository:' + repository + ':pull'}))['token']
        headers['Authorization'] = 'Bearer ' + token
    elif parts.hostname == 'ghcr.io':
        repository = parts.path.split('/v2/', 1)[1].split('/manifests/', 1)[0]
        token = json_document('https://ghcr.io/token?' + urllib.parse.urlencode({'service': 'ghcr.io', 'scope': 'repository:' + repository + ':pull'}))['token']
        headers['Authorization'] = 'Bearer ' + token
    raw = fetch(url, limit=8 * 1024 * 1024, headers=headers)
    document = json.loads(raw)
    if document.get('schemaVersion') != 2:
        raise SetupError('OCI manifestの形式が不正です')
    if 'manifests' in document:
        candidates = [item for item in document['manifests'] if item.get('platform', {}).get('os') == 'linux' and item['platform'].get('architecture') == 'amd64']
        if len(candidates) != 1:
            raise SetupError('実行対象のamd64 imageを一意に取得できません')
        child = candidates[0]['digest']
        payload = fetch(url.rsplit('/', 1)[0] + '/' + child, limit=8 * 1024 * 1024, headers=headers)
        if 'sha256:' + hashlib.sha256(payload).hexdigest() != child:
            raise SetupError('OCI子manifestのdigestが一致しません')
    digest = 'sha256:' + hashlib.sha256(raw).hexdigest()
    return {'version': digest, 'digest': digest, 'release': url, 'artifacts': {}}


######################################################################################################################################################
# geyser 関数
# 公式APIの安定版から配布対象のbuildとchecksumを取得する。
######################################################################################################################################################
def geyser(source):
    base = 'https://download.geysermc.org/v2/projects/' + source['project']
    version = max((v for v in json_document(base)['versions'] if STABLE.fullmatch(v)), key=release_key)
    item = json_document(base + '/versions/' + version + '/builds/latest')
    download = item['downloads'][source['platform']]
    url = base + '/versions/' + version + '/builds/' + str(item['build']) + '/downloads/' + source['platform']
    record = artifact(url, download['sha256'])[0]
    return {'version': version, 'build': item['build'], 'release': base, 'artifacts': {'jar': record}}


######################################################################################################################################################
# modrinth 関数
# 作者が指定した公開projectのreleaseだけを選び、jarのhashを照合する。
######################################################################################################################################################
def modrinth(source):
    base = 'https://api.modrinth.com/v2/project/' + source['project'] + '/version'
    releases = [item for item in json_document(base) if item['version_type'] == 'release' and STABLE.fullmatch(item['version_number']) and set(item['loaders']) & {'paper', 'spigot', 'bukkit'}]
    item = max(releases, key=lambda row: release_key(row['version_number']))
    jars = [row for row in item['files'] if row['primary'] and row['filename'].endswith('.jar')]
    if len(jars) != 1:
        raise SetupError('pluginの配布jarを一意に選べません')
    record, raw = artifact(jars[0]['url'])
    if hashlib.sha512(raw).hexdigest() != jars[0]['hashes']['sha512']:
        raise SetupError('pluginの公表checksumが一致しません')
    return {'version': item['version_number'], 'release': base, 'games': item['game_versions'], 'artifacts': {'jar': record}}


######################################################################################################################################################
# galaxy 関数
# 公開collectionの安定版metadataから配布物とSHA256を照合する。
######################################################################################################################################################
def galaxy(source):
    namespace, name = source['collection'].split('.')
    base = 'https://galaxy.ansible.com/api/v3/plugin/ansible/content/published/collections/index/' + namespace + '/' + name + '/'
    metadata = json_document(base)
    version = metadata['highest_version']['version']
    release_key(version)
    item = json_document(base + 'versions/' + version + '/')
    return {'version': version, 'release': base, 'artifacts': {'collection': artifact(item['download_url'], item['artifact']['sha256'])[0]}}


######################################################################################################################################################
# luckperms 関数
# 作者のdownload metadataで指定されたplatformのjarだけを取得する。
######################################################################################################################################################
def luckperms(source):
    url = 'https://metadata.luckperms.net/data/all'
    data = json_document(url)
    release_key(data['version'])
    download = data['downloads'][source['platform']]
    if not download.startswith('https://download.luckperms.net/'):
        raise SetupError('LuckPermsの公式配布先が不正です')
    return {'version': data['version'], 'release': 'https://luckperms.net/download', 'artifacts': {'jar': artifact(download)[0]}}


######################################################################################################################################################
# bungeecord 関数
# 公開済みReleaseのbuild番号とjarの公表digestを同時に取得する。
######################################################################################################################################################
def bungeecord(source):
    data = json_document('https://api.github.com/repos/SpigotMC/BungeeCord/releases/latest')
    match = re.fullmatch(r'build/b(\d+)', data['tag_name'])
    if not match or data['prerelease'] or data['draft']:
        raise SetupError('BungeeCordの公開安定buildを確認できません')
    assets = [item for item in data['assets'] if item['name'] == 'BungeeCord.jar']
    if len(assets) != 1 or not assets[0].get('digest'):
        raise SetupError('BungeeCordの配布物と公表digestが不足しています')
    item = assets[0]
    return {'version': match[1], 'build': int(match[1]), 'release': data['html_url'], 'artifacts': {'jar': artifact(item['browser_download_url'], item['digest'])[0]}}


######################################################################################################################################################
# cloud_image 関数
# released台帳のNoble amd64だけを選び、署名済みchecksumとimage本体を照合する。
######################################################################################################################################################
def cloud_image(source):
    from proxmox import UBUNTU_KEY
    base = 'https://cloud-images.ubuntu.com/'
    index = json_document(base + 'releases/streams/v1/com.ubuntu.cloud:released:download.json')
    products = [item for item in index['products'].values() if item.get('release') == 'noble' and item.get('arch') == 'amd64' and item.get('supported') is True]
    if len(products) != 1:
        raise SetupError('安定cloud imageの対象を一意に選べません')
    serial = max(products[0]['versions'])
    if not re.fullmatch(r'\d{8}(?:\.\d+)?', serial) or serial <= source.get('minimum_version', ''):
        raise SetupError('採用中より新しい安定cloud imageはありません')
    item = products[0]['versions'][serial]['items']['disk1.img']
    path = item['path']
    if not re.fullmatch(r'server/releases/noble/release-\d{8}(?:\.\d+)?/ubuntu-24\.04-server-cloudimg-amd64\.img', path):
        raise SetupError('cloud imageの配布pathが許可範囲外です')
    url = base + path.removeprefix('server/')
    folder = url.rsplit('/', 1)[0]
    sums = fetch(folder + '/SHA256SUMS', limit=1024 * 1024)
    signature = fetch(folder + '/SHA256SUMS.gpg', limit=65536)
    key = fetch('https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x' + UBUNTU_KEY, limit=1024 * 1024)
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary)
        (work / 'SHA256SUMS').write_bytes(sums)
        (work / 'SHA256SUMS.gpg').write_bytes(signature)
        subprocess.run(['gpg', '--homedir', str(work), '--batch', '--import'], input=key, capture_output=True, check=True, timeout=30)
        verified = subprocess.run(['gpg', '--homedir', str(work), '--batch', '--status-fd', '1', '--verify', str(work / 'SHA256SUMS.gpg'), str(work / 'SHA256SUMS')], capture_output=True, check=True, timeout=30)
        if not any(line.startswith('[GNUPG:] VALIDSIG ') and UBUNTU_KEY in line.split() for line in verified.stdout.decode().splitlines()):
            raise SetupError('Ubuntu公式の署名者と一致しません')
    filename = url.rsplit('/', 1)[1]
    rows = [line.split()[0] for line in sums.decode().splitlines() if len(line.split()) == 2 and line.split()[1].lstrip('*') == filename]
    if rows != [item['sha256']]:
        raise SetupError('配布台帳と署名済みchecksumが一致しません')
    raw = fetch(url, limit=1024 * 1024 * 1024)
    if hashlib.sha256(raw).hexdigest() != item['sha256'] or len(raw) != item['size']:
        raise SetupError('cloud image本体のchecksumまたはサイズが違います')
    return {'version': serial, 'release': folder, 'artifacts': {'image': {'url': url, 'sha256': item['sha256'], 'bytes': len(raw), 'signer': UBUNTU_KEY}}}


######################################################################################################################################################
# kubernetes 関数
# 対応表と1minor制約の内側で最新patchを選び、安定Releaseの公開状態を照合する。
######################################################################################################################################################
def kubernetes(source):
    current = release_key(source['minimum_version'])
    maximum = release_key(source['maximum_version'])
    minor = min(current[1] + 1, maximum[1])
    latest = fetch('https://dl.k8s.io/release/stable.txt', limit=128).decode().strip()
    key = release_key(latest)
    if key[0] != current[0] or key[1] > minor:
        latest = fetch('https://dl.k8s.io/release/stable-' + str(current[0]) + '.' + str(minor) + '.txt', limit=128).decode().strip()
        key = release_key(latest)
    if key[0] != current[0] or key[1] > minor:
        raise SetupError('Kubernetesの安定版が対応範囲外です')
    metadata = json_document('https://api.github.com/repos/kubernetes/kubernetes/releases/tags/' + latest)
    if metadata['draft'] or metadata['prerelease'] or metadata['tag_name'] != latest:
        raise SetupError('Kubernetesの公開済み安定版ではありません')
    return {'version': latest, 'release': metadata['html_url'], 'artifacts': {}}


######################################################################################################################################################
# candidate 関数
# 台帳の配布方式を選び、未対応の方式を成功として扱わない。
######################################################################################################################################################
def candidate(source):
    providers = {'github': github, 'helm': helm, 'pypi': pypi, 'maven': maven, 'paper': paper, 'registry': registry, 'github-image': github_image, 'geyser': geyser, 'modrinth': modrinth, 'galaxy': galaxy, 'luckperms': luckperms, 'bungeecord': bungeecord, 'cloud-image': cloud_image, 'kubernetes': kubernetes}
    if source.get('provider') not in providers:
        raise SetupError('配布元の方式を確認する必要があります')
    return providers[source['provider']](source)


######################################################################################################################################################
# github_image 関数
# 公式の安定Release名に対応するOCI配布物を照合し、tagとdigestを一緒に提案する。
######################################################################################################################################################
def github_image(source):
    release = json_document('https://api.github.com/repos/gethomepage/homepage/releases/latest')
    tag = release['tag_name']
    if release.get('draft') is not False or release.get('prerelease') is not False or not re.fullmatch(r'v[0-9]+[.][0-9]+[.][0-9]+', tag):
        raise SetupError('Homepageの公開安定版を確認できません')
    url = 'https://ghcr.io/v2/gethomepage/homepage/manifests/' + tag
    result = registry({'url': url})
    result.update(tag=tag, url=url, release=release['html_url'])
    return result
