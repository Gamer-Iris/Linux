######################################################################################################################################################
# ファイル   : component_maven.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Maven を起動せず、公開 POM の親、BOM、依存をたどる。"""
import re
import urllib.request
import xml.etree.ElementTree as ET
from collections import deque


######################################################################################################################################################
# parse 関数
# 名前空間だけを外し、外部の実体を参照しない。
######################################################################################################################################################
def parse(data):
    root = ET.fromstring(data.replace(b'&oslash;', b'&#248;'))
    for node in root.iter():
        node.tag = node.tag.split('}')[-1]
    if root.tag != 'project':
        raise ValueError('pom')
    return root


######################################################################################################################################################
# download 関数
# 配布元は固定し、POM 内の任意 URL には接続しない。
######################################################################################################################################################
def download(coord):
    group, artifact, version = coord
    if not all(re.fullmatch(r'[\w.+-]+', part) and '..' not in part for part in coord):
        raise ValueError('coordinate')
    path = '/'.join((group.replace('.', '/'), artifact, version, artifact + '-' + version + '.pom'))
    bases = ['https://repo.maven.apache.org/maven2/']
    if group.startswith(('io.papermc', 'com.mojang', 'net.md-5', 'org.bukkit', 'org.spigotmc', 'com.velocitypowered')):
        bases += ['https://repo.papermc.io/repository/maven-public/', 'https://artifactory.papermc.io/ui/api/v1/download/universe/']
    if group.startswith(('org.geysermc', 'org.cloudburstmc')):
        bases.append('https://repo.opencollab.dev/maven-releases/')
    for base in bases:
        try:
            with urllib.request.urlopen(base + path, timeout=20) as response:
                data = response.read(4194304)
            parse(data)
            return data
        except (OSError, ValueError, ET.ParseError):
            continue
    raise ValueError('pom')


######################################################################################################################################################
# resolve 関数
# 公開 POM の変数だけを展開する。
######################################################################################################################################################
def resolve(value, props):
    for _ in range(12):
        updated = re.sub(r'\$\{([^{}]+)\}', lambda m: props.get(m[1], m[0]), value)
        if updated == value:
            break
        value = updated
    return value.strip()


######################################################################################################################################################
# collect 関数
# 依存管理と親を統合し、競合版は調査用にどちらも残す。
######################################################################################################################################################
def collect(pom, getter=download):
    found, gaps, models, active = set(), set(), {}, set()

    ##################################################################################################################################################
    # coordinate 関数
    # プラグインは既定の groupId を補う。
    ##################################################################################################################################################
    def coordinate(node, props):
        default = 'org.apache.maven.plugins' if node.tag == 'plugin' else ''
        return tuple(resolve(node.findtext(field, default if field == 'groupId' else ''), props) for field in ('groupId', 'artifactId', 'version'))

    ##################################################################################################################################################
    # model 関数
    # 親のプロパティと依存を継承し、循環を拒む。
    ##################################################################################################################################################
    def model(key):
        if key in models:
            return models[key]
        if key in active or len(active) > 24:
            raise ValueError('cycle')
        active.add(key)
        try:
            tree = parse(getter(key))
            parent = tree.find('parent')
            props, managed, deps = {}, {}, []
            if parent is not None:
                parent_key = coordinate(parent, {})
                p, m, d = model(parent_key)
                props.update(p)
                managed.update(m)
                deps.extend(d)
                props.update({'project.parent.version': parent_key[2], 'parent.version': parent_key[2]})
            for prefix in ('project.', 'pom.', ''):
                props.update(dict(zip((prefix + n for n in ('groupId', 'artifactId', 'version')), key)))
            props.update({v.tag: v.text or '' for v in tree.findall('properties/*')})
            if tree.findtext('prerequisites/maven'):
                props['project.prerequisites.maven'] = tree.findtext('prerequisites/maven')
            inherited = {}
            for node in tree.findall('dependencyManagement/dependencies/dependency'):
                group, artifact, version = coordinate(node, props)
                if node.findtext('scope') == 'import':
                    inherited.update(model((group, artifact, version))[1])
                else:
                    managed[group, artifact] = version
            for entry, version in inherited.items():
                managed.setdefault(entry, version)
            for node in tree.findall('dependencies/dependency'):
                if node.findtext('scope', 'compile') in ('compile', 'runtime') and node.findtext('optional') != 'true':
                    group, artifact, version = coordinate(node, props)
                    deps.append((group, artifact, version or managed.get((group, artifact), '')))
            models[key] = props, managed, deps
        except (ValueError, OSError, ET.ParseError):
            gaps.add('POM ' + ':'.join(key))
            models[key] = {}, {}, []
        finally:
            active.remove(key)
        return models[key]

    root = parse(pom)
    queue = deque(coordinate(node, {}) for node in root.findall('.//dependency') + root.findall('build/plugins/plugin'))
    while queue:
        key = queue.popleft()
        if key in found:
            continue
        if not all(key) or any('$' in part for part in key):
            gaps.add('version ' + ':'.join(key))
            continue
        found.add(key)
        if len(found) > 3000:
            raise ValueError('dependency limit')
        queue.extend(model(key)[2])
    return {('Maven', g + ':' + a, v) for g, a, v in found}, gaps
