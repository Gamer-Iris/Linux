######################################################################################################################################################
# ファイル   : homepage_resources.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import base64
import hashlib
import json
from pathlib import Path

import yaml
from maintenance.homepage_configuration import background
from network.public_network import PolicyDumper


######################################################################################################################################################
# validate_bundle 関数
# 重複する旧ファイルとArgo CDの合計上限に近い配布物を拒否する。
######################################################################################################################################################
def validate_bundle(root):
    folder = Path(root) / 'platforms/kubernetes/apps/homepage'
    manifests = sorted(path for path in folder.iterdir() if path.suffix in ('.yml', '.yaml', '.json'))
    expected = {'homepage-' + name + '.yml' for name in ('assets', 'configuration', 'deployment', 'fonts', 'information', 'netpol')}
    if {path.name for path in manifests} != expected:
        raise ValueError('Homepageの配布ファイルが6件の定義と違います')
    if sum(path.stat().st_size for path in manifests) > 9000000:
        raise ValueError('Homepageの配布ファイルの合計が9MBを超えています')


######################################################################################################################################################
# write 関数
# 公開する画像と取得処理を検証して写しを作り、変更時は配備も自動更新する。
######################################################################################################################################################
def write(root):
    root = Path(root)
    app = root / 'platforms/kubernetes/apps/homepage/site'
    output = root / 'platforms/kubernetes/apps/homepage'
    for name in ('starlit-lake', 'flame-warrior'):
        background(name, app / 'images/backgrounds')
    assets = {p.name: base64.b64encode(p.read_bytes()).decode() for p in sorted((app / 'images/backgrounds').glob('*.webp'))}
    assets.update({'logo-' + p.name: base64.b64encode(p.read_bytes().replace(b'\r\n', b'\n')).decode() for p in sorted((app / 'images/icons').glob('*.svg'))})
    code = {path.name: path.read_text(encoding='utf-8') for pattern in ('*.cjs', 'settings.js', 'image-transfer.js', 'settings.css', 'settings.html') for path in sorted((app / ('server' if pattern == '*.cjs' else 'web')).glob(pattern))}
    for suffix in ('js', 'css'):
        code['settings.' + suffix] = (app / ('web/appearance.' + suffix)).read_text(encoding='utf-8') + code['settings.' + suffix]
    from maintenance.homepage_settings import desired
    configuration = desired({}, root)
    runtime = json.loads(configuration[0][2]['runtime.json'])
    endpoints = [{'url': runtime['connector']}, *runtime['targets'], *runtime['routeTargets']]
    allowed = sorted({(item['url'], item.get('noTlsVerify', False)) for item in endpoints})
    targets = [json.dumps({'url': url, 'noTlsVerify': skip}) for url, skip in allowed]
    code['probe-targets.json'] = '[\n' + ',\n'.join(targets) + '\n]'
    rows = [('homepage-assets', 'binaryData', assets), ('homepage-information', 'data', code)]
    font_maps = []
    for family in ('noto', 'maru', 'game', 'story', 'dot'):
        fonts = {}
        number = 0
        for path in sorted((app / 'fonts').glob(family + '-*.woff2')):
            raw = base64.b64encode(path.read_bytes()).decode()
            if fonts and sum(len(value) for value in fonts.values()) + len(raw) > 800000:
                font_maps.append(('homepage-fonts-' + family + '-' + str(number), 'binaryData', fonts))
                fonts = {}
                number += 1
            fonts[path.name] = raw
        if fonts:
            font_maps.append(('homepage-fonts-' + family + '-' + str(number), 'binaryData', fonts))
    font_maps.append(('homepage-fonts-index', 'data', {'fonts.json': (app / 'fonts/fonts.json').read_text(encoding='utf-8')}))
    rows.extend(font_maps)
    rows.extend((name, 'data', values) for _, name, values in configuration)
    grouped = {}
    for name, field, values in rows:
        target = 'homepage-fonts' if name.startswith('homepage-fonts-') else 'homepage-configuration' if name == 'homepage-environment' else name
        document = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': name, 'namespace': 'homepage'}, field: values}
        if len(json.dumps(document).encode()) >= 900000:
            raise ValueError('HomepageのConfigMapが安全上限を超えています')
        grouped.setdefault(target, []).append(document)
    for name, documents in grouped.items():
        file = output / (name + '.yml')
        header = '#' * 150 + '\n# ファイル   : ' + file.name + '\n#\n# ' + '-' * 148 + '\n'
        header += '# 【修正履歴】\n# V-001      : 2027/01/09                 Gamer-Iris   新規作成\n#\n' + '#' * 150 + '\n'
        text = header + yaml.dump_all(documents, Dumper=PolicyDumper, sort_keys=False, allow_unicode=True, width=160)
        file.write_text(text, encoding='utf-8', newline='\n')
    file = output / 'homepage-deployment.yml'
    text = file.read_text(encoding='utf-8')
    header = text[:text.index('apiVersion:')]
    documents = list(yaml.safe_load_all(text))
    digest = hashlib.sha256(json.dumps([assets, code, configuration, font_maps], sort_keys=True).encode()).hexdigest()
    for deployment in (item for item in documents if item['kind'] == 'Deployment'):
        pod = deployment['spec']['template']['spec']
        if deployment['metadata']['name'] == 'homepage-information':
            deployment['spec']['strategy'] = {'type': 'Recreate'}
            container = pod['containers'][0]
            container['command'] = ['node', '/code/runtime.cjs']
            container['resources']['requests']['memory'] = '128Mi'
            container['resources']['limits']['memory'] = '384Mi'
            container['resources']['limits']['cpu'] = '1'
            container['volumeMounts'] = [
                {'name': name, 'mountPath': mount, 'readOnly': readonly}
                for name, mount, readonly in (
                    ('code', '/code', True), ('configuration', '/configuration', True),
                    ('credentials', '/credentials', True), ('access', '/access', True), ('assets', '/assets', True), ('data', '/data', False)
                )
            ]
            pod['volumes'] = [
                {'name': 'code', 'configMap': {'name': 'homepage-information'}},
                {'name': 'configuration', 'configMap': {'name': 'homepage-configuration', 'items': [{'key': 'runtime.json', 'path': 'runtime.json'}]}},
                {'name': 'credentials', 'secret': {'secretName': 'homepage-secret', 'defaultMode': 288}},
                {'name': 'access', 'configMap': {'name': 'homepage-access', 'optional': True}},
                {'name': 'assets', 'configMap': {'name': 'homepage-assets'}},
                {'name': 'data', 'persistentVolumeClaim': {'claimName': 'homepage-settings'}}
            ]
            container['volumeMounts'].append({'name': 'fonts', 'mountPath': '/fonts', 'readOnly': True})
            pod['volumes'].append({'name': 'fonts', 'projected': {'sources': [{'configMap': {'name': name}} for name, _, _ in font_maps]}})
        for volume in pod.get('volumes', []):
            if volume.get('secret', {}).get('secretName') == 'homepage-configuration':
                data = volume.pop('secret')
                volume['configMap'] = dict(data, name=data.pop('secretName'))
                volume['configMap'].pop('secretName', None)
        for container in pod['containers']:
            for source in container.get('envFrom', []):
                if source.get('secretRef', {}).get('name') == 'homepage-environment':
                    source['configMapRef'] = source.pop('secretRef')
        deployment['spec']['template']['metadata'].setdefault('annotations', {})['assets-checksum'] = digest
    for service in (item for item in documents if item['kind'] == 'Service' and item['metadata']['name'] == 'homepage-information'):
        service['spec']['ports'] = [{'name': name, 'port': port, 'targetPort': port} for name, port in (('information', 9000), ('public-data', 9001), ('settings', 9002))]
    if not any(item['kind'] == 'PersistentVolumeClaim' and item['metadata']['name'] == 'homepage-settings' for item in documents):
        documents.append(
            {
                'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim', 'metadata': {'name': 'homepage-settings', 'namespace': 'homepage'},
                'spec': {'accessModes': ['ReadWriteOnce'], 'storageClassName': 'cephfs-storage-class', 'resources': {'requests': {'storage': '1Gi'}}}
            }
        )
    file.write_text(header + yaml.dump_all(documents, Dumper=PolicyDumper, sort_keys=False, allow_unicode=True), encoding='utf-8', newline='\n')
    validate_bundle(root)


######################################################################################################################################################
# refresh_display_records 関数
# 表示の再生成に伴う固定値だけを更新し、コンテナなどの版の担当は保つ。
######################################################################################################################################################
def refresh_display_records(root):
    import copy
    import difflib
    from versions.version_catalog import LOCK; from versions.version_catalog import PIN; from versions.version_catalog import mask_structured
    root = Path(root)
    lockfile = root / LOCK
    if not lockfile.exists():
        return
    lock = json.loads(lockfile.read_text(encoding='utf-8'))
    catalog = lock['catalog']
    names = ['platforms/kubernetes/apps/homepage/settings/homepage.yml']
    names += [file.relative_to(root).as_posix() for file in (root / 'platforms/kubernetes/apps/homepage').glob('*.yml')]
    names += [file.relative_to(root).as_posix() for file in (root / 'platforms/kubernetes/apps/homepage/site/fonts').iterdir() if file.suffix in ('.json', '.txt')]
    baseline = root / 'platforms/setup/maintenance/optional-baseline.json'
    if baseline.exists():
        value = json.loads(baseline.read_text(encoding='utf-8'))
        for name in names:
            if name in value:
                value[name] = (root / name).read_text(encoding='utf-8')
        baseline.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
        names.append(baseline.relative_to(root).as_posix())
    for name in names:
        previous = catalog['bindings'].get(name, [])
        text = mask_structured((root / name).read_text(encoding='utf-8'), name, catalog.get('structured', []))
        tokens = PIN.findall(text)
        matched = {}
        for block in difflib.SequenceMatcher(a=[row['materialized'] for row in previous], b=tokens, autojunk=False).get_matching_blocks():
            for offset in range(block.size):
                matched[block.b + offset] = copy.deepcopy(previous[block.a + offset])
        retained = [row for row in matched.values() if row['owner'] not in ('homepage-assets', 'homepage-configuration')]
        expected = [row for row in previous if row['owner'] not in ('homepage-assets', 'homepage-configuration')]
        if retained != expected:
            raise ValueError('表示以外の版が変わっています。版の更新手順で照合してください')
        rows = []
        for index, token in enumerate(tokens):
            if index in matched:
                rows.append(matched[index])
            else:
                if token.startswith('sha256:') or len(token) == 40:
                    raise ValueError('表示の生成ではコンテナやActionsの版を追加できません')
                key = 'homepage-fixed-' + hashlib.sha256((name + '\0' + token).encode()).hexdigest()[:16]
                lock['extra'][key] = token
                owner = 'homepage-assets' if len(token) == 64 else 'homepage-configuration'
                rows.append({'pointer':['extra', key], 'owner':owner, 'materialized':token})
        if rows:
            catalog['bindings'][name] = rows
        else:
            catalog['bindings'].pop(name, None)
    # 表示資材の再生成で参照がなくなった固定値だけを外す。
    references = json.dumps(catalog)
    for key in list(lock['extra']):
        if key.startswith('homepage-fixed-') and json.dumps(key) not in references:
            del lock['extra'][key]
    lockfile.write_text(json.dumps(lock, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
