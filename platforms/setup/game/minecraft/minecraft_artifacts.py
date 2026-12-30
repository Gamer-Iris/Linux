######################################################################################################################################################
# ファイル   : minecraft_artifacts.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Fetch pinned upstream plugins and the release built from the approved plugin source."""
import hashlib
import json
from pathlib import Path
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

from core.automation_runtime import command; from core.automation_runtime import github_api; from core.automation_runtime import private_write
from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[4]


######################################################################################################################################################
# download 関数
# HTTPSの配布物をサイズ上限付きで取得し、HTTPS以外への転送を拒否する。
# @param  url                : 取得URL
# @param  limit              : 最大バイト数
# @return 値                  : 配布物のバイト列。超過時はSetupError
######################################################################################################################################################
def download(url, limit=100 * 1024 * 1024):
    if not url.startswith('https://'):
        raise SetupError('配布物の取得先はHTTPSに限定します')
    with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'Linux-initial-setup'}), timeout=90) as response:
        if not response.url.startswith('https://'):
            raise SetupError('配布物がHTTPS以外へ転送されました')
        content = response.read(limit + 1)
    if len(content) > limit:
        raise SetupError('配布物が想定サイズを超えました')
    return content


######################################################################################################################################################
# pinned_plugins 関数
# 固定lockの8つのpluginを取得または再利用し、どちらの場合もSHA-256を照合する。
# @param  folder             : 所有者限定でJARを保存する先
# @return 値 : plugin名から内容への辞書。未確定版・symlink・checksum違いは拒否する
######################################################################################################################################################
def pinned_plugins(folder):
    lock = json.loads((ROOT / 'platforms/kubernetes/apps/minecraft/settings/minecraft-jars.lock.json').read_text(encoding='utf-8'))
    result = {}
    for name in ('bluemap', 'luckperms-bukkit', 'luckperms-bungee', 'geyser', 'floodgate', 'viaversion', 'chunky', 'lunachat'):
        item = lock[name]
        if item.get('status') or not re.fullmatch(r'[a-f0-9]{64}', item['sha256']):
            raise SetupError('pluginの配布物はレビュー済みlockに限定します')
        path = folder / (name + '.jar')
        if path.is_symlink():
            raise SetupError('plugin保存先がsymlinkです')
        content = path.read_bytes() if path.exists() else download(item['url'])
        if hashlib.sha256(content).hexdigest() != item['sha256']:
            raise SetupError('pluginのchecksumがレビュー済みの値と一致しません')
        if not path.exists():
            private_write(path, content)
        result[name] = content
    return result


######################################################################################################################################################
# greetmate 関数
# pomと登録済みsourceに合うReleaseを取得し、未作成ならbuildを待つ。
# @param  settings           : GitHubの所有者とAPI認証
# @param  folder             : JARの保存先
# @param revision : 更新時に照合する承認済みcommit。指定時はbuildを起動しない。
# @return 値 : 検証済みJARのバイト列
# @note 版・source・checksum不一致時は既存releaseを上書きせず停止する。
######################################################################################################################################################
def greetmate(settings, folder, *, revision=None):
    relative = 'platforms/applications/minecraft/greetmate'
    if revision is not None and not re.fullmatch('[a-f0-9]{40}', revision):
        raise SetupError('GreetMateの承認commitが不正です')
    pom = ET.fromstring(command(['git', 'show', revision + ':' + relative + '/pom.xml'], cwd=ROOT).stdout) if revision else ET.parse(ROOT / 'platforms/applications/minecraft/greetmate/pom.xml').getroot()
    namespace = {'m': 'http://maven.apache.org/POM/4.0.0'}
    version = pom.findtext('m:version', namespaces=namespace)
    artifact = pom.findtext('m:artifactId', namespaces=namespace)
    if not re.fullmatch(r'\d+\.\d+\.\d+', version or '') or not re.fullmatch(r'[A-Za-z0-9_-]+', artifact or ''):
        raise SetupError('GreetMateのrelease名を確認できません')
    name = f'{artifact}-{version}.jar'
    github = settings['github']
    if not re.fullmatch(r'[A-Za-z0-9-]+', github['owner']) or github['repo'] != 'Linux':
        raise SetupError('GreetMateの取得元が正しくありません')
    base = f"/repos/{github['owner']}/Linux"
    local_tree = command(['git', 'rev-parse', (revision or 'HEAD') + ':' + relative], cwd=ROOT).stdout.decode().strip()
    head = command(['git', 'rev-parse', revision or 'HEAD'], cwd=ROOT).stdout.decode().strip()
    if not all(re.fullmatch(r'[0-9a-f]{40}', item) for item in (local_tree, head)):
        raise SetupError('GreetMateの登録済みsourceを確認できません')
    from bootstrap.automation_gate import deferred
    dispatched = False
    previous_failures = set()
    read_token = '' if revision else github.get('token', '')
    for attempt in range(160):
        release = None
        try:
            release = github_api(base + '/releases/tags/v' + version, read_token)
            if release.get('draft') or release.get('prerelease') or release.get('tag_name') != 'v' + version:
                raise SetupError('GreetMateのrelease状態が正しくありません')
            available = {asset['name'] for asset in release.get('assets', []) if asset.get('state', 'uploaded') == 'uploaded'}
            if {name, name + '.source.json'} <= available:
                break
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise SetupError('GreetMate Releaseの取得に失敗しました。通信とAPIの回数制限を確認してください') from None
        except urllib.error.URLError:
            raise SetupError('GreetMate Releaseを取得できません。通信を確認してください') from None
        if revision is not None:
            if release is None:
                raise SetupError('Linuxリポジトリが非公開か、取得先またはReleaseが見つかりません。公開範囲と承認commitのGreetMate Releaseの完成を確認してからupgradeを再実行してください')
            time.sleep(15)
            continue
        if not dispatched:
            token = github.get('token')
            if not token:
                raise SetupError('GreetMateの初回buildにはgithub.tokenのActions: Read and writeが必要です')
            runs = github_api(base + '/actions/workflows/build-release.yml/runs?head_sha=' + head + '&per_page=100', token)['workflow_runs']
            matching = [run for run in runs if run['head_sha'] == head and not deferred(run)]
            previous_failures = {(run['id'], run.get('run_attempt', 1)) for run in matching if run['status'] == 'completed' and run.get('conclusion') != 'success'}
            waiting = any(run['status'] != 'completed' or run.get('conclusion') == 'success' for run in matching)
            if not waiting and release is None:
                # 起動先はmainに固定し、途中で元の版が進んだ場合は拒否する。
                upstream = github_api(base + '/commits/main', token)['sha']
                if upstream != head:
                    raise SetupError('mainが変更されています。資材を合わせ直してから再実行してください')
                github_api(
                    base + '/actions/workflows/build-release.yml/dispatches', token, method='POST',
                    data={'ref': 'main', 'inputs': {'deploy_to_servers': 'false'}}
                )
            dispatched = True
        elif attempt % 4 == 0:
            runs = github_api(base + '/actions/workflows/build-release.yml/runs?head_sha=' + head + '&per_page=100', github['token'])['workflow_runs']
            matching = [run for run in runs if run['head_sha'] == head and not deferred(run) and (run['id'], run.get('run_attempt', 1)) not in previous_failures]
            if release is None and matching and all(run['status'] == 'completed' and run.get('conclusion') != 'success' for run in matching):
                raise SetupError('GreetMate buildが失敗しました。GitHub Actionsの結果を確認してください')
        time.sleep(15)
    else:
        raise SetupError('GreetMate Releaseの待機が時間切れになりました')
    if release.get('draft') or release.get('prerelease') or release.get('tag_name') != 'v' + version:
        raise SetupError('GreetMateのrelease状態が正しくありません')
    assets = {asset['name']: asset for asset in release['assets']}
    if name not in assets or name + '.source.json' not in assets:
        raise SetupError('GreetMateの既存releaseにsourceの確認資料がありません。上書きせず資材レビューで版を更新してください')
    provenance = json.loads(download(assets[name + '.source.json']['browser_download_url'], 65536))
    if provenance.get('source_tree') != local_tree or provenance.get('version') != version:
        raise SetupError('GreetMate Releaseが現在の登録済みsourceと一致しません')
    content = download(assets[name]['browser_download_url'])
    if hashlib.sha256(content).hexdigest() != provenance.get('sha256'):
        raise SetupError('GreetMate Releaseのchecksumが一致しません')
    verify_build(base, read_token, local_tree, provenance['sha256'], rebuild=revision is None)
    private_write(folder / 'greetmate.jar', content)
    return content


######################################################################################################################################################
# verify_build 関数
# Releaseの添付ファイルとは別に、mainのビルドが残したjob名で照合する。
######################################################################################################################################################
def verify_build(base, token, tree, digest, *, rebuild=False):
    expected = 'GreetMate-' + tree + '-' + digest
    for attempt in range(8):
        runs = github_api(base + '/actions/workflows/build-release.yml/runs?branch=main&per_page=100', token)['workflow_runs']
        waiting = False
        for row in runs:
            if row['event'] not in ('push', 'workflow_dispatch') or row['head_branch'] != 'main' or row['path'] != '.github/workflows/build-release.yml' or row['head_repository']['full_name'] != base[7:]:
                continue
            if row['status'] != 'completed':
                waiting = True
                continue
            if row['conclusion'] != 'success':
                continue
            sha = row['head_sha']
            if not re.fullmatch('[0-9a-f]{40}', sha):
                continue
            try:
                jobs = github_api(base + '/actions/runs/%d/jobs?per_page=100' % row['id'], token)['jobs']
            except urllib.error.HTTPError as error:
                if error.code not in (404, 410):
                    raise
                error.close()
                continue
            if any(job['name'] == expected and job['conclusion'] == 'success' for job in jobs):
                if github_api(base + '/compare/' + sha + '...main', token)['status'] in ('identical', 'ahead'):
                    return
        if not waiting:
            break
        time.sleep(15)
    if rebuild:
        if not token:
            raise SetupError('GreetMateの再ビルドには既存の構築用github.tokenが必要です')
        rebuild_proof(base, token, tree, expected)
        return
    raise SetupError('GreetMateのmainビルドとjarの照合ができません')


######################################################################################################################################################
# rebuild_proof 関数
# 初期設定で証拠が消えていれば、同じソースを一度だけ再ビルドして照合する。
######################################################################################################################################################
def rebuild_proof(base, token, tree, expected):
    head = github_api(base + '/commits/main', token)['sha']
    if not re.fullmatch('[a-f0-9]{40}', head):
        raise SetupError('GreetMateのmainを確認できません')
    entries = github_api(base + '/contents/platforms/applications/minecraft?ref=' + head, token)
    if [row['sha'] for row in entries if row['name'] == 'greetmate' and row['type'] == 'dir'] != [tree]:
        raise SetupError('GreetMateのmainのソースが異なります')
    result = github_api(
        base + '/actions/workflows/build-release.yml/dispatches', token, method='POST',
        data={'ref': 'main', 'inputs': {'deploy_to_servers': 'false', 'verify_only': 'true'}}
    )
    run_id = (result or {}).get('workflow_run_id')
    if type(run_id) is not int or run_id <= 0:
        raise SetupError('GreetMateの再ビルド番号を確認できません')
    path = base + '/actions/runs/' + str(run_id)
    for attempt in range(160):
        row = github_api(path, token)
        if (
            row['id'] != run_id or row['event'] != 'workflow_dispatch' or row['path'] != '.github/workflows/build-release.yml'
            or row['head_repository']['full_name'] != base[7:] or row['head_branch'] != 'main' or row['head_sha'] != head
        ):
            break
        if row['status'] != 'completed':
            time.sleep(15)
            continue
        if row['conclusion'] == 'success':
            jobs = github_api(path + '/jobs?per_page=100', token)['jobs']
            if any(job['name'] == expected and job['conclusion'] == 'success' for job in jobs):
                if github_api(base + '/compare/' + head + '...main', token)['status'] in ('identical', 'ahead'):
                    return
        break
    raise SetupError('GreetMateの再ビルドと既存jarの照合ができません')
