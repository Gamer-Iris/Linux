######################################################################################################################################################
# ファイル   : component_audit.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開 lock と配布物を照合し、稼働状態とは分けて保存する。"""
import argparse
import concurrent.futures
import datetime as dt
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from security import component_images as images
from security import component_maven as maven
from security import component_osv as osv

ROOT = Path(__file__).resolve().parents[3]
HOURS = dict(critical=24, high=72, medium=336, low=720)


######################################################################################################################################################
# coordinates 関数
# 固定版から公開パッケージの座標だけを組み立てる。
######################################################################################################################################################
def coordinates(lock, game, npm):
    rows = set()
    for key, source in lock['sources'].items():
        if source['provider'] == 'pypi':
            group, name = source['pointer']
            rows.add(('PyPI', source['package'], lock[group][name]))
        if source.get('action'):
            rows.add(('GitHub Actions', source['repository'], lock['extra'][source['pointer'][1]]))
            rows.add(('GitHub Actions', source['repository'], lock['extra'][source['tag_pointer'][1]].lstrip('v')))
    for key, name in lock['audit']['go'].items():
        rows.add(('Go', name, lock['versions'][key].lstrip('v')))
    rows.add(('Go', 'github.com/opencontainers/runc', lock['runtime_binaries']['runc_version']))
    rows.add(('Go', 'k8s.io/kubernetes', lock['kubernetes']['version']))
    for name in ('geyser', 'floodgate'):
        rows.add(('Maven', 'org.geysermc.' + name + ':core', lock['minecraft'][name]['version']))
    for key, value in npm['packages'].items():
        if key:
            rows.add(('npm', value.get('name', key.split('node_modules/')[-1]), value['version']))
    for item in game['java']['dependencies']:
        rows.add(('Maven', item['group'] + ':' + item['artifact'], item['version']))
    rows.add(('Maven', 'org.geysermc.mcprotocollib:protocol', game['java']['version']))
    return rows


######################################################################################################################################################
# references 関数
# chart の既定値と子 chart、operator の配布版を一組で照合する。
######################################################################################################################################################
def references(lock, game, gaps):
    refs = {item['pinned'] for item in lock['images'].values()}
    refs.update([game['java_image'], game['bedrock_image']])
    extra = lock['extra']
    refs.add('mcr.microsoft.com/playwright/python:' + extra['playwright-image-tag'] + '@' + extra['playwright-image-digest'])
    refs.add('busybox@' + extra['busybox-digest'])
    refs.add('grafana/grafana-image-renderer@' + extra['grafana-renderer-digest'])
    expected = {name for name in lock['versions'] if name.endswith('_chart')} | {'calico', 'kubernetes'}
    for key in sorted(expected):
        entry = lock['audit']['images'].get(key, {})
        current = lock['kubernetes']['version'] if key == 'kubernetes' else lock['versions'][key]
        if current != entry.get('version') or not entry.get('refs'):
            gaps.add('chart ' + key)
            continue
        refs.update(entry['refs'])
    return sorted(refs)


######################################################################################################################################################
# base_score 関数
# FIRST CVSS v3.1 の基本値。配布元が等級を示していないときだけ使う。
######################################################################################################################################################
def base_score(vector):
    fields = dict(pair.split(':') for pair in vector.split('/')[1:])
    changed = fields['S'] == 'C'
    if fields['S'] not in ('U', 'C'):
        raise ValueError('scope')
    effect = {'N': 0, 'L': .22, 'H': .56}
    iss = 1 - math.prod(1 - effect[fields[k]] for k in 'CIA')
    impact = 7.52 * (iss - .029) - 3.25 * (iss - .02) ** 15 if changed else 6.42 * iss
    attack = {'N': .85, 'A': .62, 'L': .55, 'P': .2}[fields['AV']]
    attack *= {'L': .77, 'H': .44}[fields['AC']]
    attack *= {'N': .85, 'L': .68 if changed else .62, 'H': .5 if changed else .27}[fields['PR']]
    attack *= {'N': .85, 'R': .62}[fields['UI']]
    total = 0 if impact <= 0 else min(10, (impact + 8.22 * attack) * (1.08 if changed else 1))
    return math.ceil(round(total * 100000) / 10000) / 10


######################################################################################################################################################
# severity 関数
# 告知の重大度を実際の到達性と区別する。
######################################################################################################################################################
def severity(data, affected):
    sources = [data.get('database_specific', {})] + [v.get('ecosystem_specific', {}) for v in affected]
    sources.extend(dict(severity=s['score']) for s in data.get('severity', []) if s.get('type') == 'Ubuntu')
    for source in sources:
        value = str(source.get('severity', source.get('urgency', ''))).lower()
        if value in HOURS:
            return value
        if value in ('moderate', 'important', 'negligible', 'unimportant'):
            return {'moderate': 'medium', 'important': 'high', 'negligible': 'low', 'unimportant': 'low'}[value]
    scores = []
    for item in data.get('severity', []):
        vector = str(item.get('score', ''))
        if vector.startswith('CVSS:3.1/'):
            try:
                scores.append(base_score(vector))
            except (KeyError, ValueError):
                continue
    peak = max(scores, default=0)
    for lower, level in ((9, 'critical'), (7, 'high'), (4, 'medium'), (.1, 'low')):
        if peak >= lower:
            return level
    return 'unknown'


######################################################################################################################################################
# finding 関数
# 一致した部品と配布系列に限定し、他部品の修正版を流用しない。
######################################################################################################################################################
def finding(row, key, data, exceptions, now, gaps):
    eco, name, version = row
    affected = [
        item for item in data.get('affected', [])
        if item.get('package', {}).get('name') == name and item['package'].get('ecosystem') == eco
    ]
    fixed = sorted({e['fixed'] for item in affected for r in item.get('ranges', []) if r.get('type') != 'GIT' for e in r['events'] if e.get('fixed')})
    level = severity(data, affected)
    if level == 'unknown':
        gaps.add('severity ' + key)
    deadline = None
    date = data.get('fix_published') or data.get('published')
    if level in HOURS and date:
        start = dt.datetime.fromisoformat(date.replace('Z', '+00:00'))
        deadline = (start + dt.timedelta(hours=HOURS[level])).isoformat()
    muted = any(
        (item['id'], item['ecosystem'], item['name'], item['version']) == (key, *row)
        and item['reason'].strip() and now.date() < dt.date.fromisoformat(item['expires'])
        for item in exceptions
    )
    return dict(id=key, ecosystem=eco, name=name, version=version, severity=level, fixed=fixed, suppressed=bool(muted), deadline=deadline, provisional=not data.get('fix_published'))


######################################################################################################################################################
# supplement 関数
# OSV への反映前に確認した告知も、対象版が残っている間は照合する。
######################################################################################################################################################
def supplement(catalog, rows, hits, details):
    for item in catalog['advisories']:
        row = (item['ecosystem'], item['name'], item['version'])
        if row in rows:
            hits.setdefault(row, set()).add(item['id'])
            package = dict(ecosystem=row[0], name=row[1])
            affected = dict(package=package, ranges=[dict(type='SEMVER', events=[dict(fixed=item['fixed'])])])
            if not details.get(item['id']):
                details[item['id']] = dict(published=item['published'], affected=[affected], database_specific=dict(severity=item['severity']))
            details[item['id']]['fix_published'] = item['fix_published']


######################################################################################################################################################
# official 関数
# OSV 未収録の新しい公式告知も、対象版の判定待ちとして残す。
######################################################################################################################################################
def official(catalog, errors, gaps):
    for repo, known in catalog['repositories'].items():
        if not re.fullmatch(r'[\w.-]+/[\w.-]+', repo):
            raise ValueError('repository')
        try:
            with urllib.request.urlopen('https://github.com/' + repo + '/security/advisories', timeout=25) as response:
                page = response.read(2097152).decode()
            ids = set(re.findall(r'/security/advisories/(GHSA-[\w-]+)', page))
            if 'advisories' not in page or known and not ids:
                raise ValueError('advisories')
            gaps.update(repo + ' ' + key for key in ids.difference(known))
        except (OSError, ValueError):
            errors.append('advisories ' + repo)


######################################################################################################################################################
# plugin 関数
# 公式配布元と SHA-256 を固定した JAR だけを静的に読む。
######################################################################################################################################################
def plugin(item):
    url = item['url']
    if not re.fullmatch(r'https://(?:github\.com|fill-data\.papermc\.io|download\.luckperms\.net|download\.geysermc\.org|cdn\.modrinth\.com)/[^?#]+', url):
        raise ValueError('jar')
    request = urllib.request.Request(url, headers={'User-Agent': 'Component-Audit/1 (read-only dependency inventory)'})
    with urllib.request.urlopen(request, timeout=90) as response:
        data = response.read(134217729)
    if hashlib.sha256(data).hexdigest() != item['sha256']:
        raise ValueError('jar')
    return images.java_packages(data)


######################################################################################################################################################
# cloud_packages 関数
# 固定した VM の初期配布版。稼働中の更新後の版は推定しない。
######################################################################################################################################################
def cloud_packages(lock, gaps):
    cloud = lock['audit']['cloud']
    extra = lock['extra']
    if (cloud['url'], cloud['file']) != (extra['cloud-image-url'], extra['cloud-image-file']):
        gaps.add('cloud manifest')
        return set()
    return {(cloud['ecosystem'], name, version) for name, version in cloud['sources'].items()}


######################################################################################################################################################
# inventory 関数
# 版が記録されない部品は他の版で代用しない。
######################################################################################################################################################
def inventory(errors, gaps, output):
    base = ROOT / 'platforms'
    clients = base / 'setup/confirmation/game'
    lock = json.loads((base / 'settings/versions.lock.json').read_bytes())
    game = json.loads((clients / 'confirmation-game-lock.json').read_bytes())
    npm = json.loads((clients / 'clients/package-lock.json').read_bytes())
    rows = coordinates(lock, game, npm)
    rows.update(cloud_packages(lock, gaps))
    deps, missing = maven.collect((base / 'applications/minecraft/greetmate/pom.xml').read_bytes())
    rows.update(deps)
    gaps.update(missing)
    for key, entry in lock['minecraft'].items():
        try:
            rows.update(plugin(entry))
        except Exception:
            errors.append('jar ' + key)
    records = []
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        jobs = {pool.submit(images.inspect_image, ref): ref for ref in references(lock, game, gaps)}
        for future in concurrent.futures.as_completed(jobs):
            ref = jobs[future]
            try:
                info = future.result()
                records.append(info)
                if ref.startswith('deluan/navidrome@') and info.get('app'):
                    rows.add(('Go', 'github.com/navidrome/navidrome', info['app'].lstrip('v')))
                if info['os'].split(' ')[0] in ('rocky', 'rhel', 'centos') and not any(r[0].startswith(('Rocky Linux:', 'Red Hat:')) for r in info['packages']):
                    gaps.add(ref + ' rpm metadata')
                gaps.update(ref + ' ' + gap for gap in info['gaps'])
                modules = lock['audit']['modules'].get(info['digest'], {})
                for eco, package, version in info['packages']:
                    if eco == 'Go' and version == '(devel)' and package in modules:
                        rows.add((eco, package, modules[package]))
                        gaps.add(ref + ' product version ' + package)
                        continue
                    if eco in ('runtime', 'apk', 'dpkg', 'rpm') or version in ('(devel)', '') or package.startswith('./'):
                        gaps.add(ref + ' ' + package)
                    else:
                        rows.add((eco, package, version))
            except Exception:
                errors.append('image ' + ref)
    (output / 'images.json').write_text(json.dumps(records), encoding='utf-8')
    return rows


######################################################################################################################################################
# review_groups 関数
# 等級は告知と対象版、内包部品は配布物と推定版をまとめて照合する。
######################################################################################################################################################
def review_groups(gaps, findings, records, modules):
    groups = {}
    versions = {}
    for item in findings:
        if item['severity'] == 'unknown':
            version = [item[k] for k in ('ecosystem', 'name', 'version', 'fixed')]
            versions.setdefault(item['id'], []).append(version)
    images_by_ref = {item['ref']: item for item in records}
    for gap in sorted(gaps):
        ref, _, name = gap.partition(' ')
        if ref == 'severity' and name in versions:
            group = 'severity ' + name.split('-')[0]
            evidence = sorted(versions[name])
        elif ref in images_by_ref:
            image = images_by_ref[ref]
            digest = image['digest']
            group = 'image ' + ref
            package = name.removeprefix('product version ')
            evidence = [digest, image['manifest'], modules.get(digest, {}).get(package)]
            evidence.extend(sorted(value for _, key, value in image['packages'] if key == package))
        else:
            continue
        groups.setdefault(group, {})[gap] = evidence
    return groups


######################################################################################################################################################
# reviewed 関数
# 一件でも追加・変更があれば、その組を再確認に戻す。
######################################################################################################################################################
def reviewed(groups, reviews, today, output):
    accepted, current = set(), {}
    start = dt.date.fromisoformat(reviews['reviewed'])
    end = dt.date.fromisoformat(reviews['expires'])
    for group, entries in groups.items():
        data = json.dumps(entries, sort_keys=True, separators=(',', ':')).encode()
        digest = hashlib.sha256(data).hexdigest()
        current[group] = dict(count=len(entries), sha256=digest)
        rule = reviews['groups'].get(group)
        if not rule or not rule['reason'].strip() or not start <= today < end or (end - start).days > 90:
            continue
        if rule['sha256'] == digest and rule['count'] == len(entries):
            accepted.update(entries)
    (output / 'review-groups.json').write_text(json.dumps(current, sort_keys=True), encoding='utf-8')
    return accepted


######################################################################################################################################################
# audit 関数
# 障害時も未確認を含む同じ形式で残す。
######################################################################################################################################################
def audit(output, now):
    output.mkdir(parents=True, exist_ok=True)
    gaps, errors, findings = set(), [], []
    accepted = set()
    status = 'failed'
    try:
        catalog = json.loads((ROOT / 'platforms/settings/versions.lock.json').read_bytes())['audit']
        exceptions = catalog['exceptions']
        official(catalog, errors, gaps)
        rows = inventory(errors, gaps, output)
        hits, details = osv.query(rows, errors)
        supplement(catalog, rows, hits, details)
        (output / 'packages.json').write_text(json.dumps(sorted(rows)), encoding='utf-8')
        for row, ids in hits.items():
            for key in sorted(ids):
                data = details.get(key, {})
                if not data.get('withdrawn'):
                    findings.append(finding(row, key, data, exceptions, now, gaps))
        records = json.loads((output / 'images.json').read_bytes())
        groups = review_groups(gaps, findings, records, catalog['modules'])
        accepted = reviewed(groups, catalog['reviews'], now.date(), output)
        gaps.difference_update(accepted)
        status = ('partial' if errors or gaps else 'complete') if hits else 'failed'
    except Exception as exc:
        errors.append('audit ' + type(exc).__name__)
    propose = any(item['fixed'] and not item['suppressed'] for item in findings)
    result = dict(schema=1, checked_at=now.isoformat(), status=status, findings=findings, errors=sorted(errors), unverified=sorted(gaps), accepted=sorted(accepted), propose=propose)
    (output / 'result.json').write_text(json.dumps(result, sort_keys=True), encoding='utf-8')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    result = audit(parser.parse_args().output, dt.datetime.now(dt.timezone.utc))
    print(result['status'], len(result['findings']), len(result['errors']), len(result['unverified']))
