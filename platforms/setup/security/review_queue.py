######################################################################################################################################################
# ファイル   : review_queue.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開できる点検だけをmainの定期処理から受け付ける。"""
import calendar
from datetime import datetime, timezone, timedelta
import io
import json
from urllib.parse import quote
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from security.github_rules import CHECKS


HUMAN = 'linux-human-review'
LABEL = 'linux-review'
READY = 'linux-ai-ready'
DAILY = 1
WEEKLY = 3
RETURNS = 1
SHA = r'[0-9a-f]{40}'
TOPICS = (
    '外からの入口と認証', '画面とAPIの入力', 'コマンド・SQL・YAMLへの差し込み', '秘密の保管・ログ・履歴',
    '一時ファイルと権限', 'Kubernetesの権限と通信制限', 'GitHub Actionsと外部PR', '部品とimageの脆弱性',
    'バックアップの消失と復元', '通知と監視の停止'
)


######################################################################################################################################################
# parse 関数
# UTCで受け取り、時刻のない結果を拒否する。
######################################################################################################################################################
def parse(value):
    date = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if date.utcoffset() != timedelta():
        raise ValueError()
    return date


######################################################################################################################################################
# quarter 関数
# 月末は移動先の最終日へそろえる。
######################################################################################################################################################
def quarter(start):
    year, month = divmod(start.month + 2, 12)
    day = min(start.day, calendar.monthrange(start.year + year, month + 1)[1])
    return start.replace(year=start.year + year, month=month + 1, day=day)


######################################################################################################################################################
# owned 関数
# 第三者のPR・Issueやラベルだけが一致する投稿を除く。
######################################################################################################################################################
def owned(item):
    user = item.get('user', {})
    return (
        user.get('id') == 41898282 and user.get('login') == 'github-actions[bot]' and user.get('type') == 'Bot'
        and 'pull_request' not in item and LABEL in {x['name'] for x in item['labels']}
        and re.fullmatch(r'(Q1|E1|E2|N1|N2|N3) ' + SHA, item['title']) is not None
    )


######################################################################################################################################################
# select 関数
# 日付は日本時間、週は直近7日。未完了なら並行して割り当てない。
######################################################################################################################################################
def select(rows, now):
    zone = timezone(timedelta(hours=9))
    used = [row for row in rows if owned(row) and READY in {label['name'] for label in row['labels']}]
    times = [parse(row['updated_at']) for row in used]
    if any(row['state'] == 'open' for row in used):
        return None
    if sum(t.astimezone(zone).date() == now.astimezone(zone).date() for t in times) >= DAILY or sum(t > now - timedelta(days=7) for t in times) >= WEEKLY:
        return None
    order = ['E1', 'E2', 'Q1', 'N1', 'N2', 'N3']
    pending = [r for r in rows if owned(r) and r['state'] == 'open']
    return min(pending, key=lambda r: (order.index(r['title'][:2]), r['created_at']), default=None)


######################################################################################################################################################
# daily 関数
# 日次照合の欠測を失敗とし、公開票には自由文を使わない。
######################################################################################################################################################
def daily(result, now):
    if type(result['schema']) is not int or result['schema'] != 1 or result['status'] != 'complete' or result['errors'] != [] or result['unverified'] != []:
        raise ValueError()
    if not timedelta() <= now - parse(result['checked_at']) <= timedelta(hours=36):
        raise ValueError()
    accepted = result.get('accepted')
    if not isinstance(accepted, list) or not all(isinstance(item, str) and item.strip() for item in accepted):
        raise ValueError()
    findings = result['findings']
    if not isinstance(findings, list) or type(result['propose']) is not bool:
        raise ValueError()
    for row in findings:
        if not all(isinstance(row[key], str) and row[key] for key in ('id', 'name', 'version', 'ecosystem')):
            raise ValueError()
        if not isinstance(row['fixed'], list) or not all(isinstance(version, str) and version for version in row['fixed']):
            raise ValueError()
        if type(row['suppressed']) is not bool or row['severity'] not in ('critical', 'high', 'medium', 'low', 'unknown'):
            raise ValueError()
        if row['deadline'] is not None:
            parse(row['deadline'])
    active = [r for r in findings if not r['suppressed']]
    if result['propose'] != any(r['fixed'] for r in active):
        raise ValueError()
    return any(r['severity'] in ('critical', 'high', 'unknown') for r in active)


######################################################################################################################################################
# request 関数
# GitHub APIの応答をJSONとして読み取る。
######################################################################################################################################################
def request(path, payload=None, binary=False, *, method=None):
    cmd = ['gh', 'api', path]
    if method:
        cmd.extend(['--method', method])
    if payload is not None:
        cmd.extend(['--input', '-'])
    data = subprocess.run(cmd, input=json.dumps(payload).encode() if payload else None, capture_output=True, check=True, timeout=60).stdout
    return data if binary else json.loads(data)


######################################################################################################################################################
# audit 関数
# mainの予定実行に属する当日の結果だけを展開せず読む。
######################################################################################################################################################
def audit(api, now):
    runs = api('/actions/workflows/component-audit.yml/runs?event=schedule&branch=main&per_page=10')['workflow_runs']
    for run in runs:
        if run['status'] != 'completed':
            continue
        if run['event'] != 'schedule' or run['head_branch'] != 'main' or not re.fullmatch(SHA, run['head_sha']):
            raise ValueError()
        if not timedelta() <= now - parse(run['created_at']) <= timedelta(hours=36):
            break
        rows = api('/actions/runs/%d/artifacts?per_page=100' % run['id'])['artifacts']
        found = [r for r in rows if r['name'] == 'component-audit']
        if not found:
            raise ValueError()
        if len(found) != 1 or found[0]['expired'] or found[0]['size_in_bytes'] > 16000000:
            raise ValueError()
        data = api('/actions/artifacts/%d/zip' % found[0]['id'], binary=True)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if archive.namelist().count('result.json') != 1 or archive.getinfo('result.json').file_size > 16000000:
                raise ValueError()
            return daily(json.loads(archive.read('result.json')), now), run
    raise ValueError()


######################################################################################################################################################
# changes 関数
# 削除と移動元も含め、公開履歴だけを読む。
######################################################################################################################################################
def changes(before, after):
    cmd = ['git', 'diff', '--no-renames', '--name-only', '-z', before, after, '--']
    return subprocess.check_output(cmd, timeout=30).decode().split('\0')[:-1]


######################################################################################################################################################
# tickets 関数
# 開いた見直しを重ねず、重要な変更は3か月を待たない。
######################################################################################################################################################
def tickets(rows, sha, now, diff=changes):
    reviews = [r for r in rows if owned(r) and r['title'].startswith('Q1 ')]
    if any(r['state'] == 'open' for r in reviews):
        return {}
    prior = max(reviews, key=lambda r: r['created_at'], default=None)
    before = prior['title'][3:] if prior else sha
    files = diff(before, sha)
    important = re.compile(r'^(\.github/|platforms/(settings/|kubernetes/|setup/(security|network|bootstrap|roles|core)/))|auth|secret|permission|access|login|router|public|server[./]', re.I)
    if prior and now < quarter(parse(prior['closed_at'])) and not any(important.search(f) for f in files):
        return {}
    table = '\n'.join('| %02d | %s |' % (i, name) for i, name in enumerate(TOPICS, 1))
    body = '変更ファイルは比較画面で確認。期限の近い例外は非公開の記録で確認。\n'
    if prior:
        body += '[前回からの変更](https://github.com/' + os.environ['GITHUB_REPOSITORY'] + '/compare/' + before + '...' + sha + ')\n'
    return {'Q1 ' + sha: body + '\n| 番号 | 観点 |\n|---|---|\n' + table}


######################################################################################################################################################
# issues 関数
# 一覧の取りこぼしや同名ラベルによる重複発行を防ぐ。
######################################################################################################################################################
def issues(api):
    rows = []
    for page in range(1, 101):
        batch = api('/issues?state=all&creator=github-actions%5Bbot%5D&per_page=100&page=' + str(page))
        for row in batch:
            if owned(row):
                rows.append(row)
            elif row.get('title', '').startswith('Q1 '):
                raise ValueError()
        if len(batch) < 100:
            return rows
    raise ValueError()


######################################################################################################################################################
# submit 関数
# 作成応答が失われても次回は既存票を使う。
######################################################################################################################################################
def submit(api, rows, wanted):
    for title, body in wanted.items():
        if not title.startswith('Q1 ') and any(r['title'] == title or r['state'] == 'open' and r['title'][:2] == title[:2] for r in rows):
            continue
        created = api('/issues', {'title': title, 'body': body, 'labels': [LABEL]})
        if not owned(created):
            raise ValueError()
        rows.append(created)


######################################################################################################################################################
# proposal 関数
# 自分の版提案だけを対象にし、forkや外部投稿を除く。
######################################################################################################################################################
def proposal(api, repo):
    owner = repo.split('/')[0]
    pulls = api('/pulls?state=open&base=main&head=' + owner + ':automation/reviewed-versions')
    if len(pulls) != 1:
        return {}
    pr = pulls[0]
    head = pr['head']
    if pr['user']['login'] != owner or not head.get('repo') or head['repo']['full_name'] != repo or head['ref'] != 'automation/reviewed-versions':
        return {}
    sha = head['sha']
    if not re.fullmatch(SHA, sha):
        raise ValueError()
    runs = api('/actions/workflows/validate.yml/runs?event=pull_request&head_sha=' + sha + '&per_page=1')['workflow_runs']
    if not runs or runs[0]['head_sha'] != sha or runs[0]['actor']['login'] != owner:
        return {}
    rule = {'failure': 'E2', 'success': 'N1'}.get(runs[0]['conclusion'])
    return {rule + ' ' + sha: rule} if rule else {}


######################################################################################################################################################
# merged 関数
# 指定範囲のコミットがマージ済みPRに対応するかを調べる。
######################################################################################################################################################
def merged(api, repo, before, after):
    # 直接の変更とmergeをまとめたpushも検出する。
    offset = 0
    for page in range(1, 101):
        comparison = api(f"/compare/{before}...{after}?per_page=100&page={page}")
        if comparison["status"] != "ahead" or not comparison["commits"]:
            return False
        for commit in comparison["commits"]:
            sha = commit["sha"]
            if not re.fullmatch(SHA, sha):
                raise ValueError()
            pulls = pages(api, "/commits/" + sha + "/pulls")
            if not any(
                pr["merged_at"] and pr["base"]["ref"] == "main"
                and pr["base"]["repo"]["id"] == repo["id"]
                and (sha != after or pr["merge_commit_sha"] == after) for pr in pulls
            ):
                return False
            offset += 1
        if offset == comparison["total_commits"]:
            return sha == after
    return False


REVIEW_DAY = 12
REVIEW_WEEK = 40
REVIEW_5H = 6
GATES = tuple(zip(('test.yml', 'validate.yml'), CHECKS, strict=True))
DIRECT = '人の確認が必要'
APPS = 'platforms/kubernetes/apps/'
MONITOR = APPS + 'cloudflare/monitor/publication-monitor.json'
DEPLOY = APPS + 'cloudflare/cloudflare-deployment.yml'
GENERATED = {
    MONITOR, 'platforms/setup/maintenance/optional-baseline.json',
    *(APPS + 'homepage/homepage-' + key + '.yml' for key in ('assets', 'configuration', 'fonts', 'information')),
    *(APPS + key + '/' + key + '-netpol.yml' for key in ('homepage', 'navidrome', 'mariadb-phpmyadmin', 'minecraft', 'monitoring'))
}


######################################################################################################################################################
# alert 関数
# 通知要求の記録を先に残し、送達応答が失われても再送しない。
######################################################################################################################################################
def alert(api, repo, number, sha, path, marker, limited):
    from security.component_notice import notify
    if os.environ.get('GITHUB_EVENT_NAME') != 'schedule':
        return
    if not os.environ.get('LINUX_MONITOR_DISCORD'):
        print('::warning::AIレビューの通知先を確認してください')
        return
    record = api(path, {'body': marker})
    if not machine(record) or record['body'] != marker:
        raise ValueError()
    reason = LIMIT_NOTICE if limited else RESULT_NOTICE
    notify('AIレビュー待ちが2時間を過ぎました。%s #%d %s' % (reason, number, sha))


######################################################################################################################################################
# direct_weight 関数
# pushの前後を固定し、バイナリと生成物を除いた追加・削除行を数える。
######################################################################################################################################################
def direct_weight(api, before, after):
    output = git('diff', '--no-renames', '--numstat', '-z', before, after, '--')
    files = []
    for row in output.split(b'\0')[:-1]:
        added, deleted, path = row.split(b'\t', 2)
        if added != b'-' or deleted != b'-':
            files.append(dict(filename=os.fsdecode(path), additions=int(added), deletions=int(deleted)))
    return weight(files)


######################################################################################################################################################
# git 関数
# mainの履歴だけから固定の引数で差分とオブジェクトを取得する。
######################################################################################################################################################
def git(*args):
    return subprocess.check_output(['git', *args], timeout=30)


######################################################################################################################################################
# isolated_generation 関数
# 変更前の生成処理は認証やActionsの書込み先を引き継がない。
######################################################################################################################################################
def isolated_generation(before, after, repo):
    args = [sys.executable, '-I', '-B', str(Path(__file__).resolve()), '--generated']
    data = json.dumps([before, after, repo['owner']['login']]).encode()
    try:
        result = subprocess.run(
            args, input=data, env={'PATH': os.defpath}, capture_output=True, timeout=180
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout == b'1'


######################################################################################################################################################
# inspect_push 関数
# 直接変更を含む範囲に対し、既存の修正依頼とは別の票を1件だけ作る。
######################################################################################################################################################
def inspect_push(api, repo, data):
    before, after = data['before'], data['after']
    if not re.fullmatch(SHA, before) or not re.fullmatch(SHA, after):
        raise ValueError()
    if before == '0' * 40 or data['deleted']:
        return
    if not data['forced'] and (merged(api, repo, before, after) or isolated_generation(before, after, repo)):
        return
    title = 'main ' + after
    for row in pages(api, '/issues?state=all&creator=github-actions%5Bbot%5D'):
        if row['title'] == title and direct_range(row) == (before, after):
            return
    api('/issues', {'title': title, 'body': DIRECT + '\n' + before})


######################################################################################################################################################
# publication 関数
# 公開・停止はレプリカ数と監視記録の形式、時限公開の期限を照合する。
######################################################################################################################################################
def publication(files, closing):
    if not files or not files.keys() <= {DEPLOY, MONITOR}:
        return False
    if DEPLOY in files:
        prior, current = files[DEPLOY]
        expected, count = re.subn(rb'(?m)^  replicas: [01]$', b'  replicas: ' + (b'0' if closing else b'1'), prior)
        if count != 1 or expected != current:
            return False
    if MONITOR not in files:
        return closing
    raw = files[MONITOR][1]
    value = json.loads(raw)
    mode = value['mode']
    start, end = value['opened_at'], value['close_at']
    if closing:
        if (mode, start, end) != ('closed', None, None):
            return False
    elif mode == 'test':
        if (parse(end) - parse(start)).total_seconds() not in range(60, 3601, 60):
            return False
    elif mode != 'open' or end is not None or parse(start).isoformat() != start:
        return False
    record = dict(mode=mode, opened_at=start, close_at=end)
    return raw == (json.dumps(record, indent=2) + '\n').encode()


######################################################################################################################################################
# rendered 関数
# 公開された設定値だけを抽出し、変更前の生成処理で同じ内容を再現する。
######################################################################################################################################################
def rendered(files, repo):
    import ipaddress
    import shutil
    import tempfile
    import yaml
    from bootstrap import render_environment as render
    from network import homepage_network as network
    root = render.ROOT
    config = yaml.safe_load((root / 'platforms/settings/settings_secret_template.yml').read_bytes())
    config['github']['owner'] = repo['owner']['login']
    disabled = b'# Disabled by features in settings.\n'
    options = {
        'smb': 'namespaces/navidrome-namespace.yml', 'cloudflare': 'namespaces/cloudflare-namespace.yml',
        'discord': 'monitoring/rules/discord-alertmanager-config.yml'
    }

    ##################################################################################################################################################
    # output 関数
    # 出力先は変更前の管理下にある通常ファイルに限定する。
    ##################################################################################################################################################
    def output(name):
        return files[name][1] if name in files else (root / name).read_bytes()

    config['features'] = {key: output(APPS + name) != disabled for key, name in options.items()}
    for name in render.FILES:
        data = output(name).decode()
        keys = render.IP_FIELDS.get(Path(name).name, [])
        addresses = re.findall(r'(?m)^\s*loadBalancerIP:\s*"?(.*?)"?\s*$', data)
        for key, address in zip(keys, addresses):
            config['network']['service_ips'][key] = str(ipaddress.ip_address(address))
        if name.endswith('mariadb-deployment.yml'):
            address = re.search(r'clusterIP: "([0-9.]+)"', data)
            if address:
                config['network']['mariadb_cluster_ip'] = str(ipaddress.ip_address(address[1]))
        if name.endswith('metallb-config.yml'):
            pool = re.search(r'- "([0-9.]+)-([0-9.]+)"', data)
            if pool:
                config['network']['metallb_pool'] = '-'.join(str(ipaddress.ip_address(ip)) for ip in pool.groups())
        if name.endswith('cephfs-sc.yml'):
            for field, key in (('fsName', 'cephfs_name'), ('pool', 'cephfs_data_pool')):
                value = re.search(field + r': "([a-zA-Z0-9_.-]+)"', data)
                if value:
                    config['storage'][key] = value[1]
    rules = yaml.safe_load_all(output(APPS + 'monitoring/monitoring-netpol.yml'))
    for rule in rules:
        name = rule['metadata']['name']
        if name in ('allow-grafana-external', 'allow-control-plane-admission'):
            peers = rule['spec']['ingress'][0]['from']
            cidrs = [str(ipaddress.ip_network(row['ipBlock']['cidr'])) for row in peers if 'ipBlock' in row]
            if name == 'allow-grafana-external':
                config['security']['management_cidrs'] = cidrs
            else:
                config['kubernetes']['pod_network_cidr'] = cidrs[0]
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        folder = 'platforms/kubernetes'
        shutil.copytree(root / folder, stage / folder, symlinks=True)
        if any(p.is_symlink() for p in stage.rglob('*')):
            return False
        for name, (old, _) in files.items():
            target = stage / name
            if not target.resolve().is_relative_to(stage / folder) or not target.is_file():
                return False
            target.write_bytes(old)
        dns = stage / network.DNS_PATH
        original = dns.read_bytes()
        dns.write_bytes(output(network.DNS_PATH))
        devices = network.registered(stage)
        dns.write_bytes(original)
        config['nodes']['proxmox'] = []
        config['safety']['protected_hosts'] = []
        for name, group in network.MANAGEMENT:
            nodes = config['nodes' if group == 'proxmox' else 'safety'][group]
            nodes.append(dict(name=name, ip=devices[name + '.server.com']))
        from contextlib import redirect_stdout
        with redirect_stdout(io.StringIO()):
            render.render_files(stage, config)
        expected = {
            path.relative_to(stage).as_posix(): path.read_bytes()
            for path in (stage / folder).rglob('*.yml')
            if path.read_bytes() != (files[path.relative_to(stage).as_posix()][0] if path.relative_to(stage).as_posix() in files else (root / path.relative_to(stage)).read_bytes())
        }
        return expected == {name: pair[1] for name, pair in files.items()}


######################################################################################################################################################
# generated 関数
# 取り消された変更も検出するため、停止時の第2親を含む全履歴をたどる。
######################################################################################################################################################
def generated(before, after, repo, query=None):
    query = query or git
    if not re.fullmatch(SHA, before) or not re.fullmatch(SHA, after):
        return False
    if not re.fullmatch(r'[a-zA-Z0-9-]+', repo['owner']['login']):
        return False
    commits = query('rev-list', '--parents', before + '..' + after).decode().splitlines()
    if not commits or query('merge-base', before, after).strip().decode() != before:
        return False
    if len(commits) > 2:
        return False
    side = None
    for line in commits:
        sha, parent, *extra = line.split()
        if not all(re.fullmatch(SHA, oid) for oid in (sha, parent, *extra)):
            return False
        title = query('log', '-1', '--format=%s', sha).strip()
        closing = title == b'chore: close public access'
        if sha == after:
            if parent != before or bool(extra) != (len(commits) == 2):
                return False
            side = extra[0] if extra else None
        elif sha != side or extra or not closing or query('merge-base', parent, before).decode().strip() != parent:
            return False
        if len(extra) > 1:
            return False
        if not closing and (extra or title != b'chore(settings): render approved environment'):
            return False
        rows = query('diff-tree', '--no-renames', '--no-abbrev', '-r', '-z', parent, sha).split(b'\0')[:-1]
        files = {}
        for meta, path in zip(rows[::2], rows[1::2], strict=True):
            mode, new, old_id, new_id, kind = meta.split()
            if (mode, new, kind) != (b':100644', b'100644', b'M'):
                return False
            if not all(re.fullmatch(rb'[0-9a-f]{40}', oid) for oid in (old_id, new_id)):
                return False
            if not path.startswith(b'platforms/kubernetes/') or b'..' in path.split(b'/'):
                return False
            if not re.fullmatch(rb'platforms/kubernetes/(?:[\w.-]+/)*[\w.-]+\.yml', path) and path != MONITOR.encode():
                return False
            files[os.fsdecode(path)] = tuple(query('cat-file', 'blob', oid.decode()) for oid in (old_id, new_id))
        try:
            from orchestrate import destinations
            if not set(files) <= destinations() or any('..' in name for name in files):
                return False
            for name, pair in files.items():
                if name.startswith(APPS + 'secrets/') and pair[1] != b'# Disabled by features in settings.\n':
                    return False
            if not files and closing and len(extra) == 1:
                continue
            if publication(files, closing):
                continue
            if closing or parent != before or not files or not rendered(files, repo):
                return False
        except Exception:
            return False
    return True


LIMIT_NOTICE = '上限のため待機中（自動で再開）'
RESULT_NOTICE = 'AIレビューの結果が未着です。'
WAIT = 'AIレビュー待ち'
DONE = 'AIレビュー済み'
JST = timezone(timedelta(hours=9))
ORDER = re.compile(r'AI依頼 (' + SHA + r') ([12])')
PENDING = re.compile(r'AI待機 (' + SHA + ')')
RESULT = re.compile(r'AIレビュー (合格|要修正) (' + SHA + ')')


######################################################################################################################################################
# machine 関数
# GitHubが発行した未編集の記録だけを台帳として読む。
######################################################################################################################################################
def machine(row):
    user = row['user'] or {}
    return (
        user.get('id') == 41898282 and user['login'] == 'github-actions[bot]'
        and user['type'] == 'Bot' and row['created_at'] == row['updated_at']
    )


######################################################################################################################################################
# usage 関数
# 閉じた票や更新前の依頼も日本時間の当日、直近7日と直近5時間に加算する。
######################################################################################################################################################
def usage(api, now):
    since = (now - timedelta(days=7)).strftime('%Y-%m-%dT%H:%M:%SZ')
    today = week = recent = 0
    for row in pages(api, '/issues/comments?since=' + since):
        match = ORDER.fullmatch(row['body'] or '')
        if not match or not machine(row):
            continue
        stamp = parse(row['created_at'])
        if stamp > now - timedelta(days=7):
            week += int(match[2])
            if stamp > now - timedelta(hours=5):
                recent += int(match[2])
            if stamp.astimezone(JST).date() == now.astimezone(JST).date():
                today += int(match[2])
    return [today, week, recent]


######################################################################################################################################################
# weight 関数
# ファイル一覧の行数は追加と削除を合算し、バイナリの差分は0行とする。
######################################################################################################################################################
def weight(files):
    lines = 0
    for file in files:
        if file['filename'] in GENERATED and file.get('previous_filename', file['filename']) in GENERATED:
            continue
        for key in ('additions', 'deletions'):
            if type(file[key]) is not int or file[key] < 0:
                raise ValueError()
            lines += file[key]
    return 2 if lines > 3000 else 1


######################################################################################################################################################
# eligible 関数
# 同じリポジトリの所有者が作った未完了のPRだけを扱う。
######################################################################################################################################################
def eligible(pr, repo):
    return (
        pr['state'] == 'open' and pr['draft'] is False and (pr['user'] or {}).get('type') == 'User'
        and pr['user']['id'] == repo['owner']['id'] and pr['user']['login'] == repo['owner']['login']
        and pr['base']['ref'] == 'main' and pr['base']['repo']['id'] == repo['id']
        and (pr['head'].get('repo') or {}).get('id') == repo['id']
        and re.fullmatch(SHA, pr['head']['sha'])
    )


######################################################################################################################################################
# passed 関数
# 同名ジョブの偽装を避け、指定workflowの最新試行と対象PRを照合する。
######################################################################################################################################################
def passed(api, pr, repo):
    head = pr['head']
    for workflow, name in GATES:
        path = '/actions/workflows/' + workflow + '/runs?event=pull_request&head_sha=' + head['sha']
        runs = api(path + '&per_page=1')['workflow_runs']
        if not runs:
            return False
        run = runs[0]
        if (
            run['status'] != 'completed' or run['conclusion'] != 'success'
            or run['head_sha'] != head['sha'] or run['event'] != 'pull_request'
            or run['head_repository']['id'] != repo['id'] or run['head_branch'] != head['ref']
            or not any(link['number'] == pr['number'] for link in run['pull_requests'])
        ):
            return False
        path = '/actions/runs/%d/attempts/%d/jobs?per_page=100' % (run['id'], run['run_attempt'])
        jobs = api(path)
        if jobs['total_count'] != len(jobs['jobs']):
            raise ValueError()
        if [job['conclusion'] for job in jobs['jobs'] if job['name'] == name] != ['success']:
            return False
    return True


######################################################################################################################################################
# verdict 関数
# 依頼後に所有者が投稿した定型の1件だけを採用する。
######################################################################################################################################################
def verdict(rows, owner, sha, order):
    found = []
    for row in rows:
        match = RESULT.fullmatch(row['body'] or '')
        if (
            match and match[2] == sha and row['id'] > order['id']
            and (row['user'] or {}).get('id') == owner['id'] and row['user']['login'] == owner['login']
            and row['user']['type'] == 'User' and row['created_at'] == row['updated_at']
        ):
            found.append(match[1])
    return found[0] if len(found) == 1 else None


######################################################################################################################################################
# display 関数
# 人の確認印や同時に追加されたほかのラベルに触れない。
######################################################################################################################################################
def display(api, item, target):
    names = {label['name'] for label in item['labels']}
    path = '/issues/%d/labels' % item['number']
    for name in (WAIT, DONE):
        if name != target and name in names:
            api(path + '/' + quote(name), method='DELETE')
    if target and target not in names:
        labels = api(path, {'labels': [target]})
        if not any(label['name'] == target for label in labels):
            raise ValueError()


######################################################################################################################################################
# current 関数
# 書込み直前に作者、状態と対象commitを読み直す。
######################################################################################################################################################
def current(api, repo, item, sha, direct):
    if direct:
        row = api('/issues/%d' % item['number'])
        return row['state'] == 'open' and direct_range(row) == direct_range(item)
    pr = api('/pulls/%d' % item['number'])
    return eligible(pr, repo) and pr['head']['sha'] == sha


######################################################################################################################################################
# advance 関数
# ラベルを付ける前に消費を記録し、応答不明時の過剰な再発行を防ぐ。
######################################################################################################################################################
def advance(api, repo, item, now, used, direct=False):
    number = item['number']
    sha = direct_range(item)[1] if direct else item['head']['sha']
    path = '/issues/%d/comments' % number
    rows = list(pages(api, path))
    records = [r for r in rows if machine(r) and (ORDER.fullmatch(r['body']) or PENDING.fullmatch(r['body']))]
    last = max(records, key=lambda r: r['id'], default=None)
    same = last and last['body'].split()[1] == sha
    if not same or PENDING.fullmatch(last['body']):
        display(api, item, None)
    if not direct and not passed(api, item, repo):
        return
    if not current(api, repo, item, sha, direct):
        return
    if not same:
        last = api(path, {'body': 'AI待機 ' + sha})
        if not machine(last) or last['body'] != 'AI待機 ' + sha:
            raise ValueError()
    order = ORDER.fullmatch(last['body'])
    if order and verdict(rows, repo['owner'], sha, last):
        display(api, item, DONE)
        return
    if order and any(label['name'] == DONE for label in item['labels']):
        display(api, item, None)
        return
    marker = 'AI通知 %d' % last['id']
    overdue = now - parse(last['created_at']) >= timedelta(hours=2)
    warn = overdue and not any(machine(r) and r['body'] == marker for r in rows)
    if order and any(label['name'] == WAIT for label in item['labels']):
        if warn:
            alert(api, repo, number, sha, path, marker, limited=False)
        return
    if direct:
        cost = direct_weight(api, *direct_range(item))
    else:
        files = list(pages(api, '/pulls/%d/files' % number))
        if len(files) != item['changed_files']:
            raise ValueError()
        cost = weight(files)
    limits = (REVIEW_DAY, REVIEW_WEEK, REVIEW_5H)
    if any(count + cost > limit for count, limit in zip(used, limits, strict=True)):
        if warn:
            alert(api, repo, number, sha, path, marker, limited=True)
        return
    if not current(api, repo, item, sha, direct):
        return
    body = 'AI依頼 %s %d' % (sha, cost)
    record = api(path, {'body': body})
    if not machine(record) or record['body'] != body:
        raise ValueError()
    used[:] = [count + cost for count in used]
    display(api, dict(item, labels=[]), WAIT)


######################################################################################################################################################
# direct_range 関数
# 直接変更の票は発行者と固定の比較範囲を照合する。
######################################################################################################################################################
def direct_range(issue):
    match = re.fullmatch(r'main (' + SHA + ')', issue['title'])
    if not match or 'pull_request' in issue:
        return None
    user = issue['user']
    if user['id'] != 41898282 or user['login'] != 'github-actions[bot]' or user['type'] != 'Bot':
        return None
    before = re.fullmatch(re.escape(DIRECT) + r'\n(' + SHA + ')', issue['body'] or '')
    return (before[1], match[1]) if before else None


######################################################################################################################################################
# reconcile 関数
# 上限で残った変更と結果待ちの票を再び調べる。
######################################################################################################################################################
def reconcile(api, repo, now):
    if os.environ.get('REVIEW_ENABLED') != 'true':
        return
    used = usage(api, now)
    labels = {row['name'] for row in pages(api, '/labels')}
    for name in (WAIT, DONE):
        if name not in labels:
            api('/labels', {'name': name, 'color': '245B8E'})
    for pr in pages(api, '/pulls?state=open&base=main&sort=created&direction=asc'):
        if eligible(pr, repo):
            item = api('/pulls/%d' % pr['number'])
            if eligible(item, repo):
                advance(api, repo, item, now, used)
        elif any(t['name'] in (WAIT, DONE) for t in pr['labels']):
            display(api, pr, None)
    # 直接変更の比較はmainの履歴を取得した定期実行で行う。
    if os.environ.get('GITHUB_EVENT_NAME') != 'schedule':
        return
    for row in pages(api, '/issues?state=open&creator=github-actions%5Bbot%5D'):
        if direct_range(row):
            advance(api, repo, row, now, used, direct=True)


######################################################################################################################################################
# main 関数
# Issueを先に作り、連携条件がそろった場合だけ受付ラベルを付ける。
######################################################################################################################################################
def main():
    repo = os.environ['GITHUB_REPOSITORY']
    sha = os.environ['GITHUB_SHA']
    event = os.environ['GITHUB_EVENT_NAME']
    if os.environ['GITHUB_REF'] != 'refs/heads/main' or event not in ('schedule', 'push', 'workflow_run', 'workflow_dispatch') or not re.fullmatch(SHA, sha) or not re.fullmatch(r'[\w.-]+/Linux', repo):
        raise ValueError()

    ##################################################################################################################################################
    # api 関数
    # Linuxに限定する。
    ##################################################################################################################################################
    def api(path, *args, **kwargs):
        return request('/repos/' + repo + path, *args, **kwargs)

    now = datetime.now(timezone.utc)
    data = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_bytes())
    info = data['repository']
    if info['full_name'] != repo or info['default_branch'] != 'main':
        raise ValueError()
    if event == 'workflow_dispatch':
        return
    if event == 'push':
        inspect_push(api, info, data)
    if api('/commits/main')['sha'] != sha:
        raise ValueError()
    if event == 'schedule' and data['schedule'] != '45 21 * * *':
        mark_changes(api)
    else:
        review(api, event, repo, sha, now)
    if event != 'push' and os.environ.get('AI_ENABLED') == 'true':
        reconcile(api, info, now)


######################################################################################################################################################
# review 関数
# イベントの種類と発生元に応じて確認先を選ぶ。
######################################################################################################################################################
def review(api, event, repo, sha, now):
    labels = {row['name'] for row in api('/labels?per_page=100')}
    for name in ((HUMAN,) if event == 'workflow_run' else (LABEL, READY, HUMAN)):
        if name not in labels:
            try:
                api('/labels', {'name': name, 'color': '245B8E'})
            except subprocess.CalledProcessError:
                if not any(row['name'] == name for row in api('/labels?per_page=100')):
                    raise
    mark_changes(api)
    if event == 'workflow_run':
        return
    rows = issues(api)
    submit(api, rows, tickets(rows, sha, now))
    if event != 'schedule':
        return
    closed = [r for r in rows if r['state'] == 'closed']
    valid = set(tickets(closed, sha, now))
    wanted = proposal(api, repo)
    runs = api('/actions/workflows/validate.yml/runs?event=push&branch=main&per_page=1')['workflow_runs']
    if runs and runs[0]['head_sha'] == sha and runs[0]['conclusion'] == 'failure':
        wanted['E2 ' + sha] = 'E2'
    urgent, run = audit(api, now)
    if urgent:
        wanted['E1 ' + run['head_sha']] = 'E1'
    submit(api, rows, wanted)
    if run['conclusion'] != 'success':
        raise ValueError()
    if type(run['id']) is not int or run['id'] <= 0:
        raise ValueError()
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
        print('audit=' + str(run['id']), file=output)
    valid.update(wanted)
    if os.environ.get('AI_ENABLED') == 'true':
        receipt(api, rows, valid, now)
    else:
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
            print('receipt=disabled', file=output)


######################################################################################################################################################
# receipt 関数
# ラベルだけでは受付にせず、独立に再確認した規則とcommitを実行記録に結ぶ。
######################################################################################################################################################
def receipt(api, rows, valid, now):
    eligible = [r for r in rows if r['title'] in valid or any(t['name'] == READY for t in r['labels'])]
    assigned = [r for r in eligible if owned(r) and r['state'] == 'open' and any(t['name'] == READY for t in r['labels'])]
    if assigned:
        if len(assigned) != 1 or assigned[0]['title'] not in valid:
            raise ValueError()
        candidate = assigned[0]
    else:
        candidate = select(eligible, now)
        if candidate is None:
            return
        api('/issues/%d/labels' % candidate['number'], {'labels': [READY]})
    if type(candidate['number']) is not int or candidate['number'] <= 0:
        raise ValueError()
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as output:
        print('receipt=%d-%s' % (candidate['number'], candidate['title'].replace(' ', '-')), file=output)


######################################################################################################################################################
# pages 関数
# APIの一覧をページごとに取得する。
######################################################################################################################################################
def pages(api, path):
    for page in range(1, 101):
        batch = api(path + ('&' if '?' in path else '?') + 'per_page=100&page=' + str(page))
        if not isinstance(batch, list):
            raise ValueError()
        yield from batch
        if len(batch) < 100:
            return
    raise ValueError()


######################################################################################################################################################
# mark_changes 関数
# 移動元、削除、取得件数の不足も人の確認へ回す。
######################################################################################################################################################
def mark_changes(api):
    for pr in pages(api, '/pulls?state=open&base=main'):
        number = pr['number']
        if any(t['name'] == HUMAN for t in pr['labels']):
            continue
        detail = api('/pulls/%d' % number)
        files = list(pages(api, '/pulls/%d/files' % number))
        if len(files) != detail['changed_files'] or any((f.get(k) or '').startswith('.github/') for f in files for k in ('filename', 'previous_filename')):
            labels = api('/issues/%d/labels' % number, {'labels': [HUMAN]})
            if not any(t['name'] == HUMAN for t in labels):
                raise ValueError()


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['--generated']:
            before, after, owner = json.load(sys.stdin)
            if generated(before, after, {'owner': {'login': owner}}):
                sys.stdout.write('1')
        else:
            main()
    except Exception:
        sys.exit('点検記録を確認できません。次回に再試行します')
