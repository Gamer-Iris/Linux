######################################################################################################################################################
# ファイル   : version_proposal.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公式配布物の候補を公開lockへまとめ、提案と反映を分離する。"""
from pathlib import Path
import sys
import argparse
import copy
import hashlib
import json
import re

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

from versions import version_catalog as catalog
from versions import version_compatibility as compatibility
from versions import version_sources as sources
from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[3]


######################################################################################################################################################
# assign 関数
# 既にある台帳の値だけを更新し、新しい設定項目や任意のファイルを作らない。
######################################################################################################################################################
def assign(lock, pointer, value):
    destination = lock
    for key in pointer[:-1]:
        destination = destination[key]
    if pointer[-1] not in destination:
        raise SetupError('更新先が台帳にありません')
    destination[pointer[-1]] = int(value) if type(destination[pointer[-1]]) is int else value


######################################################################################################################################################
# fingerprint 関数
# 時刻と実行番号を除いた候補内容から、重複提案の識別子を作る。
######################################################################################################################################################
def fingerprint(lock):
    value = copy.deepcopy(lock)
    value.pop('proposal', None)
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


######################################################################################################################################################
# derive 関数
# 同じ版の表記違いと公開lockの写しを、候補の一括変更へ結び付ける。
######################################################################################################################################################
def derive(lock):
    kube = lock['kubernetes']
    kube['version_minor'] = '.'.join(kube['version'].split('.')[:2])
    kube['package_version'] = kube['version'] + '-1.1'
    extra = lock['extra']
    extra['kube-tag'] = 'v' + kube['version']
    extra['kube-minor-tag'] = 'v' + kube['version_minor']
    paper = lock['minecraft']['paper']
    extra['paper-build'] = paper['build']
    extra['mockbukkit-family'] = 'v' + paper['version']
    extra['paper-api'] = paper['version'] + '.build.' + str(paper['build']) + '-stable'
    extra['playwright-image-tag'] = 'v' + extra['python-playwright'] + '-noble'
    for name, image in lock['images'].items():
        image['pinned'] = image['pinned'].split('@')[0] + '@' + lock['image_digests'][name]
    lock['runtime_binaries']['version'] = lock['versions']['containerd']


######################################################################################################################################################
# install_candidate 関数
# 版と配布物のURL・hashを同時に採用し、実行時に取得する値を残さない。
######################################################################################################################################################
def install_candidate(lock, name, source, result):
    pointer = source['pointer']
    before = catalog.resolve(lock, pointer)
    selected = result.get('commit') if source.get('action') else result['version']
    if not source.get('action') and not selected.startswith('sha256:'):
        selected = ('v' if before.startswith('v') else '') + str(selected).removeprefix('v')
    assign(lock, pointer, selected)
    if source.get('tag_pointer'):
        assign(lock, source['tag_pointer'], result['version'])
    artifacts = lock.setdefault('upgrade_artifacts', {})
    if source['provider'] == 'github-image':
        image_name = pointer[-1]
        image = lock['images'][image_name]
        image.update(pinned='ghcr.io/gethomepage/homepage:' + result['tag'] + '@' + selected, selected_tag=result['tag'], url=result['url'])
        lock['extra']['homepage-tag'] = result['tag']
        lock['sources'][name]['url'] = result['url']
    elif name == 'extra/cloud-image-date':
        image = result['artifacts']['image']
        lock['extra']['cloud-image-url'], lock['extra']['cloud-image-file'] = image['url'].rsplit('/', 1)
        artifacts['cloud_image'] = image
    elif name == 'kubernetes/version':
        for image_name, prefix in (('bitnami/kubectl:latest', ''), ('registry.k8s.io/kubectl:v1.36.8', 'v')):
            image = lock['images'][image_name]
            url = image['url'].rsplit('/', 1)[0] + '/' + prefix + selected
            digest = sources.registry({'url': url})['digest']
            image.update(url=url, selected_tag=prefix + selected)
            lock['image_digests'][image_name] = digest
            lock['sources']['image_digests/' + image_name]['url'] = url
    elif name.startswith('minecraft/'):
        item = lock['minecraft'][name.split('/')[1]]
        for key in list(item):
            if key.startswith('compatible_with_'):
                item.pop(key)
        item.update({key: result['artifacts']['jar'][key] for key in ('url', 'sha256')})
        if 'build' in result:
            item['build'] = result['build']
    elif name in ('versions/calico', 'versions/helm'):
        if name.endswith('/calico'):
            artifacts['calico'] = sources.artifact('https://raw.githubusercontent.com/projectcalico/calico/' + selected + '/manifests/calico.yaml')[0]
        else:
            url = 'https://get.helm.sh/helm-' + selected + '-linux-amd64.tar.gz'
            checksum = sources.fetch(url + '.sha256sum', limit=4096).decode().split()[0]
            artifacts.setdefault('tools', {})['helm'] = dict(sources.artifact(url, checksum)[0], version=selected, member='linux-amd64/helm', version_args=['version', '--short'])
    elif name.startswith('versions/') and source['provider'] == 'helm':
        artifacts[name.split('/')[1]] = result['artifacts']['chart']
        if name == 'versions/rook_chart':
            checksums = {}
            for filename in lock['rook_scripts']['sha256']:
                url = 'https://raw.githubusercontent.com/rook/rook/v' + selected + '/deploy/examples/' + filename
                checksums[filename] = sources.artifact(url)[0]['sha256']
            lock['rook_scripts'].update(version=selected, sha256=checksums, reviewed_at='pending-review')
    elif name in ('versions/yq', 'versions/kubeseal', 'versions/actionlint', 'versions/kubeconform', 'versions/argocd_cli'):
        key = name.split('/')[1]
        tool = 'argocd' if key == 'argocd_cli' else key
        member = {'kubeseal': 'kubeseal', 'actionlint': 'actionlint', 'kubeconform': 'kubeconform'}.get(tool)
        args = {'helm': ['version', '--short'], 'argocd': ['version', '--client', '--short'], 'actionlint': ['-version'], 'kubeconform': ['-v']}.get(tool, ['--version'])
        artifacts.setdefault('tools', {})[tool] = dict(result['artifacts']['binary'], version=selected, member=member, version_args=args)
    elif name == 'versions/containerd':
        lock['runtime_binaries']['containerd'] = {key: result['artifacts']['binary'][key] for key in ('url', 'sha256')}
        lock['runtime_binaries']['service'] = {key: value for key, value in sources.artifact('https://raw.githubusercontent.com/containerd/containerd/v' + selected.removeprefix('v') + '/containerd.service')[0].items() if key in ('url', 'sha256')}
    elif name == 'runtime_binaries/runc_version':
        lock['runtime_binaries']['runc'] = {key: result['artifacts']['binary'][key] for key in ('url', 'sha256')}
    elif source['provider'] in ('pypi', 'galaxy'):
        artifacts.setdefault('packages', {})[name] = result['artifacts']
        if name in ('extra/python-playwright', 'extra/python-greenlet'):
            key = name.rsplit('-', 1)[1]
            wheels = [item for filename, item in result['artifacts'].items() if filename.endswith('.whl')]
            if len(wheels) != 1:
                raise SetupError('確認試験用のwheelを一意に取得できません')
            lock['extra'][key + '-wheel-sha256'] = 'sha256:' + wheels[0]['sha256']
            if key == 'playwright':
                image_url = 'https://mcr.microsoft.com/v2/playwright/python/manifests/v' + selected + '-noble'
                image = sources.registry({'url': image_url})
                lock['extra']['playwright-image-digest'] = image['digest']
                lock['sources']['extra/playwright-image-digest']['url'] = image_url
    derive(lock)


######################################################################################################################################################
# propose 関数
# 対応範囲外と取得失敗は元の値を保ち、不明な対応は人の確認待ちとして公開する。
######################################################################################################################################################
def propose(original):
    target = copy.deepcopy(original)
    reports = []
    for name, source in sorted(original['sources'].items()):
        row = {'component': name, 'source': original['catalog']['owners'][name]['source']}
        candidate = copy.deepcopy(target)
        phase = 'official-metadata-or-download'
        try:
            maximum = min((rule['maximum'] for rule in target['compatibility']['constraints'].values()), key=sources.release_key)
            result = sources.candidate(dict(source, minimum_version=catalog.resolve(target, source['pointer']), maximum_version=maximum))
            if source['provider'] == 'helm' and compatibility.chart_kubernetes(result.get('kubeVersion'), target['kubernetes']['version']) is False:
                raise SetupError('chartが公表するKubernetes対応範囲の外です')
            if name == 'minecraft/paper' and result['version'] != original['minecraft']['paper']['version']:
                grouped = copy.deepcopy(target)
                install_candidate(grouped, name, source, result)
                try:
                    compatibility.verify(original, grouped)
                except SetupError:
                    row['held_family'] = result['version']
                    result = sources.paper(dict(source, family=original['minecraft']['paper']['version']))
            old = catalog.resolve(target, source['pointer'])
            value = result.get('commit') if source.get('action') else result['version']
            if not source.get('action') and not str(value).startswith('sha256:'):
                newer = str(value) >= old if source['provider'] == 'cloud-image' else int(value) >= int(old) if source['provider'] == 'bungeecord' else sources.release_key(str(value)) >= sources.release_key(old)
                if not newer:
                    raise SetupError('配布元の候補が採用版より古いです')
            build_changed = name.startswith('minecraft/') and 'build' in result and result['build'] != target['minecraft'][name.split('/')[1]].get('build')
            if str(value).removeprefix('v') == old.removeprefix('v') and not build_changed:
                row['status'] = 'unchanged'
            else:
                install_candidate(candidate, name, source, result)
                if name.startswith('minecraft/luckperms-'):
                    sibling = 'minecraft/luckperms-bungee' if name.endswith('bukkit') else 'minecraft/luckperms-bukkit'
                    sibling_source = original['sources'][sibling]
                    sibling_result = sources.candidate(sibling_source)
                    if sibling_result['version'] != result['version']:
                        raise SetupError('LuckPermsの両platformの版が一致しません')
                    install_candidate(candidate, sibling, sibling_source, sibling_result)
                phase = 'compatibility'
                compatibility.verify_ranges(original, candidate)
                try:
                    compatibility.verify(original, candidate)
                    row['review'] = 'official-range'
                except SetupError:
                    row['review'] = '人の確認が必要'
                row.update(status='candidate', before=old, after=catalog.resolve(candidate, source['pointer']), release=result['release'])
                target = candidate
        except (SetupError, OSError, ValueError, KeyError, TypeError, sources.subprocess.SubprocessError):
            row['status'] = 'held-fetch-or-compatibility'
            row['phase'] = phase
        reports.append(row)
    for name, owner in sorted(original['catalog']['owners'].items()):
        if owner['method'] == 'reviewed-group' and name not in original['sources']:
            reports.append({'component': name, 'status': 'group-review-required', 'source': owner['source'], 'reason': owner.get('reason', '関連部品を含む公式の対応確認が必要')})
    pom_changed = any(original['extra'].get(key) != value for key, value in target['extra'].items() if key.startswith('maven-') or key in ('paper-api', 'mockbukkit-family', 'java'))
    if pom_changed:
        parts = list(sources.release_key(original['extra']['greetmate-version']))
        parts[-1] += 1
        target['extra']['greetmate-version'] = '.'.join(map(str, parts))
    target['proposal'] = {'fingerprint': fingerprint(target), 'changes': [row for row in reports if row['status'] == 'candidate']}
    return target, reports


######################################################################################################################################################
# main 関数
# 公開資材の同期結果と提案文を出力する。GitとGitHubへの書込みはworkflowだけが行う。
######################################################################################################################################################
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    catalog.synchronize(write=True, repair=True)
    path = catalog.ROOT / catalog.LOCK
    original = json.loads(path.read_text(encoding='utf-8'))
    target, reports = propose(original)
    target['template_sha256'] = hashlib.sha256((ROOT / 'platforms/settings/settings_secret_template.yml').read_bytes()).hexdigest()
    template_changed = target['template_sha256'] != original.get('template_sha256')
    if target['proposal']['changes'] or template_changed:
        path.write_text(json.dumps(target, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
        catalog.synchronize(write=True)
        target = json.loads(path.read_text(encoding='utf-8'))
        target['template_sha256'] = hashlib.sha256((ROOT / 'platforms/settings/settings_secret_template.yml').read_bytes()).hexdigest()
    target['proposal']['fingerprint'] = fingerprint(target)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / 'result.json').write_text(json.dumps({'fingerprint': target['proposal']['fingerprint'], 'components': reports}, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['公式配布元の版候補です。自動ではmerge・反映しません。', '', '| 部品 | 現在 | 候補 | 確認 | 配布元 |', '|---|---|---|---|---|']
    for row in reports:
        if row['status'] == 'candidate':
            lines.append('| ' + ' | '.join(str(row.get(key, '')) for key in ('component', 'before', 'after', 'review', 'release')) + ' |')
    lines += ['', '取得できない候補と、組合せの確認が必要な項目:']
    for row in reports:
        if row['status'].startswith('held') or row['status'] == 'group-review-required' or row.get('held_family'):
            lines.append('- ' + row['component'] + ': ' + row['status'] + '。確認先: ' + row['source'])
    lines += ['', '対応範囲が未確認の行は、公式資料と組合せを確認してlockのcompatibilityを更新してください。', '検査合格後にmainへmergeし、ubuntu-101で資材を更新して setup.sh upgrade を実行します。', '退避・復元確認・対話での承認が完了するまで本番のアプリは変わりません。', '', '提案識別子: ' + target['proposal']['fingerprint']]
    (args.output / 'body.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    if target['proposal']['changes'] or template_changed:
        path.write_text(json.dumps(target, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    print('候補 ' + str(len(target['proposal']['changes'])) + ' 件。取得と対応範囲の結果はresult.jsonを参照してください')


if __name__ == '__main__':
    try:
        main()
    except (SetupError, OSError, ValueError, KeyError):
        raise SystemExit('版の提案を作成できませんでした。公開資材と実行結果を確認してください')
