######################################################################################################################################################
# ファイル   : version_health.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""既存の通知設定で、版のずれと週次提案の結果を重複せず知らせる。"""
import base64
import hashlib
import json
import re
import time
import urllib.request

import apps
from versions.version_sources import PublicRedirect
from core.automation_runtime import command; from core.automation_runtime import private_write
from security.ssh_keys import SetupError


######################################################################################################################################################
# github 関数
# 公開のLinuxリポジトリから認証なしで読み、別の取得先への転送を拒否する。
######################################################################################################################################################
def github(settings, path, *, windows=False):
    owner, repo = settings['github']['owner'], settings['github']['repo']
    if not re.fullmatch('[A-Za-z0-9_.-]+', owner) or repo != 'Linux' or (path and not path.startswith('/')):
        raise SetupError('版の確認先が設定済みrepositoryではありません')
    if windows:
        if not path.startswith(('/commits/', '/actions/', '/issues/', '/pulls/')) and path:
            raise SetupError('確認試験の照会先が違います')
        repo = 'Windows'
    url = 'https://api.github.com/repos/' + owner + '/' + repo + path
    headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'Linux-version-health'}
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.build_opener(PublicRedirect()).open(request, timeout=30) as response:
        if response.url != url:
            raise SetupError('repository APIが別の場所へ転送されました')
        raw = response.read(8 * 1024 * 1024 + 1)
    if len(raw) > 8 * 1024 * 1024:
        raise SetupError('版の応答が大きすぎます')
    return json.loads(raw)


######################################################################################################################################################
# actual 関数
# node、chart、稼働imageとApplicationの参照から、固定版との差を求める。
######################################################################################################################################################
def actual(lock, revision, *, allow_equivalent=False, settings=None):
    issues = []
    nodes = apps.resource('nodes')['items']
    if {node['metadata']['name'] for node in nodes} != {'ubuntu-101', 'ubuntu-201', 'ubuntu-301'}:
        raise SetupError('稼働版を確認するnodeの集合が違います')
    for node in nodes:
        info = node['status']['nodeInfo']
        if info['kubeletVersion'] != 'v' + lock['kubernetes']['version'] or info['containerRuntimeVersion'] != 'containerd://' + lock['versions']['containerd']:
            issues.append('node-version')
    chart_keys = {'rook-release': 'rook_chart', 'sealed-secrets': 'sealed_secrets_chart', 'csi-driver-smb': 'smb_csi_chart', 'monitoring': 'monitoring_chart'}
    checked = {}
    for app in apps.resource('applications', namespace='argocd')['items']:
        spec = app['spec']
        for source in spec.get('sources', [spec.get('source', {})]):
            if ('path' in source or 'ref' in source) and source.get('targetRevision') != revision:
                candidate = source.get('targetRevision', '')
                if not allow_equivalent or not equivalent_revision(lock, candidate, checked, settings=settings, main_revision=revision):
                    issues.append('application-commit')
            if 'chart' in source and source.get('targetRevision') != lock['versions'][chart_keys[app['metadata']['name']]]:
                issues.append('chart-version')
    releases = json.loads(command(['helm', 'list', '--all-namespaces', '-o', 'json']).stdout)
    for name, key, chart in (('argocd', 'argocd_chart', 'argo-cd'), ('metallb', 'metallb_chart', 'metallb')):
        matches = [row for row in releases if row['name'] == name]
        if len(matches) != 1 or matches[0]['chart'] != chart + '-' + lock['versions'][key]:
            issues.append('chart-version')
    expected = {image['pinned'].split('@')[0].split(':')[0]: image['pinned'].split('@')[1] for image in lock['images'].values()}
    for name, key in (('grafana/grafana-image-renderer', 'grafana-renderer-digest'), ('busybox', 'busybox-digest'), ('mcr.microsoft.com/playwright/python', 'playwright-image-digest')):
        if key in lock.get('extra', {}):
            expected[name] = lock['extra'][key]
    resources = json.loads(apps.kubectl('get', 'pods,deployments,statefulsets,daemonsets', '--all-namespaces', '-o', 'json').stdout)['items']
    for item in resources:
        spec = item['spec'] if item['kind'] == 'Pod' else item['spec']['template']['spec']
        for container in spec.get('containers', []) + spec.get('initContainers', []):
            name = container['image'].split('@')[0].split(':')[0]
            if name in expected and container['image'].split('@')[-1] != expected[name]:
                issues.append('image-digest')
    return sorted(set(issues))


######################################################################################################################################################
# equivalent_revision 関数
# 設定の反映でcommitが分かれた場合も、mainの履歴内で採用版が同じ参照だけを認める。
######################################################################################################################################################
def equivalent_revision(lock, revision, checked, *, settings=None, main_revision=None):
    if revision not in checked:
        checked[revision] = False
        if re.fullmatch('[a-f0-9]{40}', revision):
            if settings is None:
                from versions.upgrade import release_at
                result = command(['git', 'merge-base', '--is-ancestor', revision, 'origin/main'], cwd=apps.ROOT, accepted=(0, 1))
                ancestor = result.returncode == 0
            else:
                if not re.fullmatch('[a-f0-9]{40}', main_revision or ''):
                    raise SetupError('照合するmainのcommitが固定されていません')
                comparison = github(settings, '/compare/' + revision + '...' + main_revision + '?per_page=1')
                ancestor = comparison['status'] in ('ahead', 'identical') and comparison['merge_base_commit']['sha'] == revision
            if ancestor:
                other = release_at(revision) if settings is None else remote_lock(settings, revision)
                keys = ('kubernetes', 'versions', 'images', 'runtime_binaries', 'minecraft', 'extra')
                checked[revision] = all(lock.get(key) == other.get(key) for key in keys)
    return checked[revision]


######################################################################################################################################################
# remote_lock 関数
# 手元の履歴に依存せず固定commitの採用版を読み、Minecraft台帳の不足を補う。
######################################################################################################################################################
def remote_lock(settings, revision):
    if not re.fullmatch('[a-f0-9]{40}', revision):
        raise SetupError('採用版を読むcommitが固定されていません')
    content = github(settings, '/contents/platforms/settings/versions.lock.json?ref=' + revision)
    lock = json.loads(base64.b64decode(content['content']))
    if 'minecraft' not in lock:
        content = github(settings, '/contents/platforms/kubernetes/apps/minecraft/settings/minecraft-jars.lock.json?ref=' + revision)
        lock['minecraft'] = json.loads(base64.b64decode(content['content']))
    return lock


######################################################################################################################################################
# check 関数
# 通知成功時だけ既読にし、APIや保存の失敗は稼働検査の結果と分けて知らせる。
######################################################################################################################################################
def check(settings, state):
    from maintenance.health_operations import security_notify
    try:
        branch = github(settings, '/commits/main')
        revision = branch['sha']
        if not re.fullmatch('[a-f0-9]{40}', revision):
            raise SetupError('mainのcommitを確認できません')
        lock = remote_lock(settings, revision)
        issues = actual(lock, revision, allow_equivalent=True, settings=settings)
        runs = github(settings, '/actions/workflows/version-proposal.yml/runs?status=completed&per_page=1')['workflow_runs']
        prs = github(settings, '/pulls?state=open&head=' + settings['github']['owner'] + ':automation/reviewed-versions')
        from bootstrap.automation_gate import deferred
        if runs and deferred(runs[0]):
            runs[0] = dict(runs[0], conclusion='skipped')
        result = {'revision': revision, 'drift': issues, 'run': runs[0]['id'] if runs else None, 'conclusion': runs[0]['conclusion'] if runs else None, 'pulls': [row['number'] for row in prs]}
        stamp = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
        path = state / 'version-health.json'
        previous = json.loads(path.read_text()) if path.exists() else {}
        if previous.get('fingerprint') != stamp:
            if issues:
                security_notify(settings, 'version-drift', 'WARNING', '稼働版とmainにずれがあります。更新PRとupgradeの結果を確認してください')
            if runs and (runs[0]['id'] != previous.get('run') or result['pulls'] != previous.get('pulls')):
                failed = result['conclusion'] != 'success'
                message = '版の提案処理が失敗しました' if failed else '版の更新PRがあります' if prs else '版の更新PRはありません。保留候補は実行結果で確認してください'
                security_notify(settings, 'version-proposal', 'FAILED' if failed else 'END', message)
            private_write(path, json.dumps(dict(result, fingerprint=stamp)))
    except Exception:
        print('版の照合または提案の通知が未完了です。稼働確認の結果とは別です。Linuxが公開されているか確認してください', flush=True)
        try:
            failure = state / 'version-health-failure.json'
            previous = json.loads(failure.read_text()) if failure.is_file() and not failure.is_symlink() else {}
            if time.time() - previous.get('notified_at', 0) >= 3600:
                security_notify(settings, 'version-proposal', 'FAILED', '版の提案結果を読めません。Linuxの公開範囲、通信、APIの回数制限と実行結果を確認してください')
                private_write(failure, json.dumps({'notified_at': time.time()}))
        except Exception:
            print('版の確認失敗の通知も未完了です', flush=True)
