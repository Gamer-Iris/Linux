######################################################################################################################################################
# ファイル   : component_images.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Linux amd64 の層を展開先に書かず、配布物の版だけを取り出す。"""
import hashlib
import functools
import io
import json
from pathlib import Path
import re
import sqlite3
import struct
import tarfile
import urllib.parse
import urllib.request
import zipfile

ACCEPT = ', '.join(
    [
        'application/vnd.oci.image.index.v1+json', 'application/vnd.oci.image.manifest.v1+json',
        'application/vnd.docker.distribution.manifest.list.v2+json', 'application/vnd.docker.distribution.manifest.v2+json'
    ]
)


######################################################################################################################################################
# Redirectクラス
# 転送先へ registry の一時認可を引き継がない。
######################################################################################################################################################
class Redirect(urllib.request.HTTPRedirectHandler):
    ##################################################################################################################################################
    # redirect_requestメソッド
    # 公開配布物の HTTPS 転送だけを許す。
    ##################################################################################################################################################
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith('https://'):
            raise ValueError('redirect')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


######################################################################################################################################################
# CheckedStreamクラス
# 読み飛ばした内容も含め、圧縮したままのハッシュを照合する。
######################################################################################################################################################
class CheckedStream:
    ##################################################################################################################################################
    # __init__メソッド
    # 層ごとに独立して計算する。
    ##################################################################################################################################################
    def __init__(self, raw):
        self.raw = raw
        self.digest = hashlib.sha256()

    ##################################################################################################################################################
    # readメソッド
    # tarfile が要求する長さだけ読む。
    ##################################################################################################################################################
    def read(self, size):
        block = self.raw.read(size)
        self.digest.update(block)
        return block

    ##################################################################################################################################################
    # verifyメソッド
    # tar 末尾の余白まで含めて照合する。
    ##################################################################################################################################################
    def verify(self, expected):
        while self.read(1048576):
            pass
        if 'sha256:' + self.digest.hexdigest() != expected:
            raise ValueError('digest')


######################################################################################################################################################
# go_text 関数
# Go の inline build info の可変長整数と文字列を読む。
######################################################################################################################################################
def go_text(buf, pos):
    length = 0
    for shift in range(0, 35, 7):
        byte = buf[pos]
        pos += 1
        length |= (byte & 127) << shift
        if byte < 128 and pos + length <= len(buf):
            return buf[pos:pos + length].decode(errors='replace'), pos + length
    raise ValueError('build info')


######################################################################################################################################################
# go_modules 関数
# Go の主モジュールと置換後の依存を採る。
######################################################################################################################################################
def go_modules(stream):
    tail = b''
    while buf := stream.read(1048576):
        buf = tail + buf
        index = buf.find(b'\xff Go buildinf:')
        if index >= 0:
            buf += stream.read(1048576)
            if not buf[index + 15] & 2:
                raise ValueError('Go pointer')
            version, pos = go_text(buf, index + 32)
            info, _ = go_text(buf, pos)
            result = [('Go', 'stdlib', version.removeprefix('go'))]
            for row in info.splitlines():
                fields = row.split('\t')
                if len(fields) >= 3 and fields[0] in ('dep', 'mod', '=>'):
                    if fields[0] == '=>' and len(result) > 1:
                        result.pop()
                    result.append(('Go', fields[1], fields[2].removeprefix('v')))
            return result
        tail = buf[-16:]
    return []


######################################################################################################################################################
# jar_index 関数
# pom.properties のない JAR は公式配布物と照合したハッシュだけで識別する。
######################################################################################################################################################
@functools.cache
def jar_index():
    path = Path(__file__).resolve().parents[2] / 'settings/versions.lock.json'
    return json.loads(path.read_bytes())['audit']['jars']


######################################################################################################################################################
# java_packages 関数
# 内包 JAR の Maven 座標を含め、サイズに上限を置く。
######################################################################################################################################################
def java_packages(data, depth=0):
    rows = []
    with zipfile.ZipFile(io.BytesIO(data)) as jar:
        for entry in jar.infolist():
            if entry.filename == 'META-INF/libraries.list' and entry.file_size < 1048576:
                for line in jar.read(entry).decode().splitlines():
                    fields = line.split('\t')
                    if len(fields) == 3 and fields[1].count(':') == 2:
                        package, version = fields[1].rsplit(':', 1)
                        rows.append(('Maven', package, version))
            if entry.filename.endswith('/pom.properties') and entry.file_size < 65536:
                props = dict(re.findall(r'(?m)^(groupId|artifactId|version)=(.+)$', jar.read(entry).decode(errors='replace').replace('\r', '')))
                if len(props) == 3:
                    rows.append(('Maven', props['groupId'] + ':' + props['artifactId'], props['version']))
            if entry.filename.endswith('.jar') and depth < 2 and entry.file_size < 33554432:
                rows.extend(java_packages(jar.read(entry), depth + 1))
    if not rows:
        coord = jar_index().get(hashlib.sha256(data).hexdigest())
        if coord:
            rows.append(('Maven', *coord))
    return rows


######################################################################################################################################################
# rpm_packages 関数
# SQLite の RPM ヘッダーから名前と版だけを取り出す。
######################################################################################################################################################
def rpm_packages(data):
    if data[18:20] == b'\x02\x02':
        data = data[:18] + b'\x01\x01' + data[20:]
    db = sqlite3.connect(':memory:')
    rows = []
    try:
        db.deserialize(data)
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        if db.execute("SELECT type FROM sqlite_schema WHERE name='Packages'").fetchone() != ('table',):
            raise ValueError('rpm table')
        for raw, in db.execute('SELECT blob FROM Packages LIMIT 50000'):
            count, size = struct.unpack_from('>II', raw)
            if count > 16384 or 8 + count * 16 + size > len(raw):
                raise ValueError('rpm header')
            body = raw[8 + count * 16:]
            props = {}
            for index in range(count):
                tag, kind, start, _ = struct.unpack_from('>IIII', raw, 8 + index * 16)
                if tag in (1000, 1001, 1002, 1003):
                    props[tag] = body[start:].split(b'\0', 1)[0].decode() if kind == 6 else int.from_bytes(body[start:start + 4], 'big')
            rows.append(('rpm', props[1000], f'{props.get(1003, 0)}:{props[1001]}-{props[1002]}'))
    finally:
        db.close()
    return rows


######################################################################################################################################################
# redhat_libraries 関数
# RPM 一覧を省いた配布物では、ELF のデバッグファイル名から版を読む。
######################################################################################################################################################
def redhat_libraries(base, data):
    if not data.startswith(b'\x7fELF'):
        return []
    name = {'libc.so.6': 'glibc', 'libgcc_s.so.1': 'libgcc', 'libstdc++.so.6': 'libstdc++'}[base]
    match = re.search(rb'-(\d+(?:\.\d+)+-\d+\.el\d+(?:_\d+)?(?:\.\d+)*)\.x86_64\.debug\0', data)
    return [('rpm', name, '0:' + match[1].decode())] if match else []


######################################################################################################################################################
# redhat_streams 関数
# OSV の RHEL 系列は配布元とメジャー版、配布区分で決まる。
######################################################################################################################################################
def redhat_streams(version, package, value):
    prefix = 'Red Hat:enterprise_linux:' + version.split('.')[0] + '::'
    return {(prefix + stream, package, value) for stream in ('baseos', 'appstream')}


######################################################################################################################################################
# layer 関数
# ファイルごとに保存し、後の層での削除と上書きを反映する。
######################################################################################################################################################
def layer(raw, digest, files, gaps):
    checked = CheckedStream(raw)
    added = {}
    with tarfile.open(fileobj=checked, mode='r|*', bufsize=262144) as archive:
        for member in archive:
            name = member.name.removeprefix('./').lstrip('/')
            folder, _, base = name.rpartition('/')
            if base.startswith('.wh.'):
                target = (folder + '/' if folder else '') + base[4:]
                if base == '.wh..wh..opq':
                    target = folder
                for key in list(files):
                    if key == target or key.startswith(target + '/') or not target:
                        del files[key]
                continue
            files.pop(name, None)
            if not member.isfile() or not member.size:
                continue
            kind = name in ('etc/os-release', 'usr/lib/os-release', 'var/lib/dpkg/status', 'lib/apk/db/installed') or name.startswith('var/lib/dpkg/status.d/')
            composer = base == 'composer.lock' or name.endswith('/composer/installed.json')
            library = folder == 'lib64' and base in ('libc.so.6', 'libgcc_s.so.1', 'libstdc++.so.6')
            if not (kind or composer or library or base in ('rpmdb.sqlite', 'package.json') or base.endswith(('.jar', '.war')) or name.endswith('.dist-info/METADATA') or member.mode & 73):
                continue
            stream = archive.extractfile(member)
            try:
                rows = []
                if kind:
                    if member.size > 33554432:
                        raise ValueError('database')
                    text = stream.read().decode(errors='replace')
                    if base == 'os-release':
                        added[name] = dict(re.findall(r'(?m)^(\w+)="?([^"\n]+)', text))
                        continue
                    for item in text.split('\n\n'):
                        values = dict(re.findall(r'(?m)^([\w-]+): *(.+)', item))
                        if 'Package' in values and 'Version' in values and values.get('Status', 'ok installed').endswith(' installed'):
                            source = values.get('Source', values['Package']).split()
                            rows.append(('dpkg', source[0], source[1].strip('()') if len(source) > 1 else values['Version']))
                        if 'P' in values and 'V' in values:
                            rows.append(('apk', values.get('o', values['P']), values['V']))
                elif library:
                    rows = redhat_libraries(base, stream.read(8388608))
                elif composer:
                    if member.size > 8388608:
                        raise ValueError('composer size')
                    doc = json.load(stream)
                    packages = doc if isinstance(doc, list) else doc['packages']
                    for package in packages:
                        version = package['version'].removeprefix('v')
                        if not version or version.startswith('dev-'):
                            gaps.add('composer version ' + package['name'])
                            continue
                        rows.append(('Packagist', package['name'], version))
                elif base == 'rpmdb.sqlite':
                    if member.size > 100000000:
                        raise ValueError('rpm size')
                    rows = rpm_packages(stream.read())
                elif base == 'package.json' and member.size < 2097152:
                    pkg = json.load(stream)
                    if pkg.get('name') and pkg.get('version'):
                        rows = [('npm', pkg['name'], pkg['version'])]
                elif name.endswith('.dist-info/METADATA'):
                    vals = dict(re.findall(r'(?m)^(Name|Version): (.+)', stream.read(65536).decode(errors='replace')))
                    rows = [('PyPI', vals['Name'], vals['Version'])]
                elif base.endswith(('.jar', '.war')):
                    if member.size > 134217728:
                        raise ValueError('jar size')
                    rows = java_packages(stream.read())
                    if not rows:
                        gaps.add('jar metadata')
                elif member.size > 65536 and stream.read(4) == b'\x7fELF':
                    rows = go_modules(stream)
                if rows:
                    added[name] = rows
            except (KeyError, ValueError, IndexError, zipfile.BadZipFile, AttributeError, sqlite3.Error, struct.error):
                gaps.add('metadata ' + base[-16:])
    checked.verify(digest)
    files.update(added)


######################################################################################################################################################
# inspect_image 関数
# 公開 registry のみ匿名で読み、タグの場合も取得した digest を記録する。
######################################################################################################################################################
def inspect_image(ref, manifest_only=False):
    name, _, pin = ref.partition('@')
    repo, _, tag = name.partition(':')
    host, _, path = repo.partition('/')
    if '.' not in host:
        host, path = 'docker.io', repo if path else 'library/' + repo
    if host == 'docker.io':
        host = 'registry-1.docker.io'
    if host not in ('registry-1.docker.io', 'quay.io', 'ghcr.io', 'registry.k8s.io', 'mcr.microsoft.com', 'public.ecr.aws', 'ecr-public.aws.com'):
        raise ValueError('registry')
    if not re.fullmatch('[a-z0-9._/-]+', path) or '..' in path or not re.fullmatch(r'sha256:[0-9a-f]{64}|[\w.-]+', pin or tag):
        raise ValueError('image')
    opener = urllib.request.build_opener(Redirect())
    token = ''
    auth = {
        'registry-1.docker.io': ('auth.docker.io/token', 'registry.docker.io'),
        'ghcr.io': ('ghcr.io/token', 'ghcr.io'),
        'public.ecr.aws': ('public.ecr.aws/token/', 'public.ecr.aws'),
        'ecr-public.aws.com': ('ecr-public.aws.com/token/', 'ecr-public.aws.com')
    }
    if host in auth:
        endpoint, service = auth[host]
        query = urllib.parse.urlencode(dict(service=service, scope='repository:' + path + ':pull'))
        with opener.open('https://' + endpoint + '?' + query, timeout=40) as response:
            token = json.load(response)['token']

    ##################################################################################################################################################
    # fetch 関数
    # 一時認可は発行先と対になる registry にだけ渡す。
    ##################################################################################################################################################
    def fetch(kind, key):
        request = urllib.request.Request('https://' + host + '/v2/' + path + '/' + kind + '/' + key)
        if token:
            request.add_unredirected_header('Authorization', 'Bearer ' + token)
        if kind == 'manifests':
            request.add_header('Accept', ACCEPT)
        return opener.open(request, timeout=90)

    ##################################################################################################################################################
    # manifest 関数
    # index と対象 manifest の両方を照合する。
    ##################################################################################################################################################
    def manifest(key):
        with fetch('manifests', key) as response:
            data = response.read(8388608)
        actual = 'sha256:' + hashlib.sha256(data).hexdigest()
        if key.startswith('sha256:') and key != actual:
            raise ValueError('manifest digest')
        return json.loads(data), actual

    doc, digest = manifest(pin or tag)
    if manifest_only:
        return digest
    selected = digest
    if 'manifests' in doc:
        entry = next(m for m in doc['manifests'] if m.get('platform', {}).get('architecture') == 'amd64' and m['platform']['os'] == 'linux')
        doc, selected = manifest(entry['digest'])
    files = {}
    gaps = set()
    with fetch('blobs', doc['config']['digest']) as response:
        config = response.read(8388608)
        if 'sha256:' + hashlib.sha256(config).hexdigest() != doc['config']['digest']:
            raise ValueError('config')
        config = json.loads(config)
    if config['architecture'] != 'amd64' or config['os'] != 'linux':
        raise ValueError('platform')
    for item in doc['layers']:
        with fetch('blobs', item['digest']) as response:
            layer(response, item['digest'], files, gaps)
    os_info = files.pop('etc/os-release', None) or files.get('usr/lib/os-release', {})
    files.pop('usr/lib/os-release', None)
    system = os_info.get('ID', '')
    version = os_info.get('VERSION_ID', '')
    names = {'ubuntu': 'Ubuntu:' + version + ':LTS', 'debian': 'Debian:' + version.split('.')[0], 'alpine': 'Alpine:v' + '.'.join(version.split('.')[:2])}
    packages = set()
    for rows in files.values():
        for eco, package, value in rows:
            if eco in ('apk', 'dpkg'):
                eco = names.get(system, eco)
            if eco == 'rpm' and system == 'rocky':
                eco = 'Rocky Linux:' + version.split('.')[0]
            if eco == 'rpm' and system in ('rhel', 'centos'):
                packages.update(redhat_streams(version, package, str(value)))
                gaps.add('RHEL stream mapping')
                continue
            packages.add((eco, package, str(value)))
    for var in config.get('config', {}).get('Env', []) or []:
        if var.startswith(('NODE_VERSION=', 'NGINX_VERSION=', 'JAVA_VERSION=', 'MARIADB_VERSION=', 'PHP_VERSION=')):
            packages.add(('runtime', *var.split('=', 1)))
    label = (config.get('config', {}).get('Labels') or {}).get('org.opencontainers.image.version')
    if not packages:
        gaps.add('no package metadata')
    return dict(ref=ref, digest=digest, manifest=selected, layers=len(doc['layers']), os=system + ' ' + version, app=label, packages=sorted(packages), gaps=sorted(gaps))
