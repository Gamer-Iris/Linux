######################################################################################################################################################
# ファイル   : review_checks.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開前の制限と運用開始後の実行記録を読取りだけで確認する。"""
import re
from datetime import datetime, timezone, timedelta
import json
import yaml

from apps import kubectl, resource
from network import public_security
from security.review_queue import issues, parse, quarter
from versions.version_health import github


######################################################################################################################################################
# access 関数
# Roleの追加、権限拡大、別の権限への結び直しを検出する。
######################################################################################################################################################
def access(settings):
    for namespace in public_security.NAMESPACES:
        if namespace == 'navidrome' and not settings.get('features', {}).get('smb', True):
            continue
        for kind in ('role', 'rolebinding'):
            if resource(kind, namespace=namespace)['items']:
                raise ValueError('公開アプリに追加の権限があります')
    accounts = resource('serviceaccount', namespace='minecraft')['items']
    if [item['metadata']['name'] for item in accounts] != ['default']:
        raise ValueError('Minecraftの実行主体が違います')


######################################################################################################################################################
# entrances 関数
# 外部IPとポートを資材に合わせ、追加された公開先を拒否する。
######################################################################################################################################################
def entrances(settings, services):
    planned = {}
    for file in (public_security.ROOT / 'platforms/kubernetes/apps').glob('*/*.yml'):
        if file.parent.name not in public_security.NAMESPACES or 'secret' in file.name:
            continue
        raw = file.read_text(encoding='utf-8')
        if 'LoadBalancer' not in raw:
            continue
        for item in yaml.safe_load_all(raw):
            if not item or item.get('kind') != 'Service' or item['spec'].get('type') != 'LoadBalancer':
                continue
            if file.parent.name == 'navidrome' and not settings.get('features', {}).get('smb', True):
                continue
            spec = item['spec']
            planned[spec['loadBalancerIP']] = (item['metadata']['namespace'], item['metadata']['name'], spec['ports'])
    for key, namespace, ports in [('grafana', 'monitoring', [80]), ('argocd', 'argocd', [80, 443]), ('alertmanager', 'monitoring', [9093]), ('prometheus', 'monitoring', [9090])]:
        planned[settings['network']['service_ips'][key]] = (namespace, None, [{'port': p} for p in ports])
    for item in services:
        spec = item['spec']
        if spec.get('externalIPs') or spec.get('type') == 'NodePort':
            raise ValueError()
        if spec.get('type') != 'LoadBalancer':
            continue
        ip = spec['loadBalancerIP']
        namespace, name, ports = planned.pop(ip)
        if item['metadata']['namespace'] != namespace or name and item['metadata']['name'] != name or spec.get('externalTrafficPolicy') != 'Local':
            raise ValueError()
        if [i.get('ip') for i in item['status']['loadBalancer']['ingress']] != [ip]:
            raise ValueError()
        expected = {(p['port'], p.get('protocol', 'TCP')) for p in ports}
        actual = {(p['port'], p.get('protocol', 'TCP')) for p in spec['ports']}
        if expected != actual:
            raise ValueError()
    if planned:
        raise ValueError()


######################################################################################################################################################
# boundaries 関数
# 通信制限、Pod Security、公開入口と権限を照合する。
######################################################################################################################################################
def boundaries(settings):
    public_security.verify(settings)
    access(settings)
    entrances(settings, json.loads(kubectl('get', 'services', '-A', '-o', 'json').stdout)['items'])
    if json.loads(kubectl('get', 'ingress', '-A', '-o', 'json').stdout)['items']:
        raise ValueError()
    return True


######################################################################################################################################################
# evidence 関数
# mainの予定実行と実在する見直し票を区別し、古い成功を流用しない。
######################################################################################################################################################
def evidence(settings, timestamp, *, first=False):
    now = datetime.fromtimestamp(timestamp, timezone.utc)

    ##################################################################################################################################################
    # api 関数
    # 既存の読取り経路だけを使う。
    ##################################################################################################################################################
    def api(path):
        return github(settings, path)

    ##################################################################################################################################################
    # latest 関数
    # 見送りや手動実行を成功としない。
    ##################################################################################################################################################
    def latest(workflow, before=None):
        runs = api('/actions/workflows/' + workflow + '.yml/runs?event=schedule&branch=main&status=completed&per_page=100')['workflow_runs']
        for run in runs:
            if workflow == 'security-review' and run.get('display_title') in ('AI review on', 'AI review off'):
                continue
            if before and parse(run['created_at']) > before and run['conclusion'] == 'success':
                continue
            if run['event'] == 'schedule' and run['head_branch'] == 'main' and run['conclusion'] == 'success' and timedelta() <= now - parse(run['created_at']) <= timedelta(hours=36):
                return run
            break
        return None

    reviews = [row for row in issues(api) if row['title'].startswith('Q1 ')]
    pending = sum(r['state'] == 'open' for r in reviews)
    current = pending == 1 or pending == 0 and any(quarter(parse(r['closed_at'])) > now for r in reviews)
    valid = False
    scheduled = None
    try:
        from security.github_rules import active_workflows
        active_workflows(api)
        recent = latest('security-review')
        if recent:
            jobs = api('/actions/runs/%d/jobs?per_page=100' % recent['id'])
            # 定期実行では変更時専用のジョブだけが見送りになる。
            rows = jobs['jobs']
            skipped = [job for job in rows if job['name'] == 'changes' and job['conclusion'] == 'skipped']
            names = {job['name'] for job in rows if job['conclusion'] == 'success'}
            complete = jobs['total_count'] == len(rows) == 2 + len(skipped) and len(skipped) <= 1
            if complete and len(names) == 2 and 'review' in names and any(name.startswith('review-') for name in names):
                scheduled = recent
        audit = latest('component-audit', parse(scheduled['created_at'])) if scheduled else None
        if scheduled and audit:
            artifacts = api('/actions/runs/%d/artifacts?per_page=100' % audit['id'])['artifacts']
            steps = [step for job in jobs['jobs'] if job['name'].startswith('review-') for step in job.get('steps', [])]
            matched = any(step['name'] == 'audit-%d' % audit['id'] and step['conclusion'] == 'success' for step in steps)
            valid = matched and sum(a['name'] == 'component-audit' and not a['expired'] and a['size_in_bytes'] > 0 for a in artifacts) == 1
    except Exception:
        valid = False
    review = bool(scheduled and current)
    if first:
        states = []
        for windows in (False, True):
            try:
                states.append(connection(settings, windows))
            except Exception:
                states.append(None)
        review = False if False in states else None if None in states else True
    return {'S07-01': valid, 'S07-02': review}, pending


######################################################################################################################################################
# probe 関数
# 一つの照会失敗で別の検査を打ち切らない。
######################################################################################################################################################
def probe(settings, *, first=False):
    try:
        values, _ = evidence(settings, datetime.now(timezone.utc).timestamp(), first=first)
    except Exception:
        values = {'S07-01': None, 'S07-02': None}
    try:
        values['S07-03'] = boundaries(settings)
    except Exception:
        values['S07-03'] = False
    return values


######################################################################################################################################################
# windows_result 関数
# Windowsの現行版に対する検査と実行結果を照合する。
######################################################################################################################################################
def windows_result(settings):
    try:
        sha = github(settings, '/commits/main', windows=True)['sha']
        if not re.fullmatch('[a-f0-9]{40}', sha):
            return None
        path = '/actions/workflows/validate.yml/runs?event=push&branch=main&head_sha=' + sha + '&per_page=1'
        row = github(settings, path, windows=True)['workflow_runs'][0]
        if row['head_sha'] != sha or row['head_branch'] != 'main' or row['event'] != 'push' or row['status'] != 'completed':
            return None
        if row['conclusion'] == 'failure':
            return False
        jobs = github(settings, '/actions/runs/%d/jobs' % row['id'], windows=True)
        if row['conclusion'] == 'success' and jobs['total_count'] == len(jobs['jobs']) == 1:
            job = jobs['jobs'][0]
            if job['head_sha'] == sha and job['name'] == 'validate' and job['conclusion'] == 'success':
                return True
    except Exception:
        return None


######################################################################################################################################################
# connection 関数
# 直近の依頼と対象版、本人の返信と実行履歴を初回だけ照合する。
######################################################################################################################################################
def connection(settings, windows):
    from security.review_queue import machine, ORDER, RESULT, direct_range, verdict
    from functools import partial
    api = partial(github, settings, windows=windows)
    workflow = 'review' if windows else 'security-review'
    runs = api('/actions/workflows/' + workflow + '.yml/runs?per_page=100')['workflow_runs']
    comments = api('/issues/comments?sort=created&direction=desc&per_page=100')
    orders = [row for row in comments if machine(row) and ORDER.fullmatch(row['body'])]
    if not orders:
        return None
    owner = api('')['owner']
    seen = set()
    for order in orders:
        number = int(order['issue_url'].split('/')[-1])
        if number in seen:
            continue
        seen.add(number)
        issue = api('/issues/%d' % number)
        sha = api('/pulls/%d' % number)['head']['sha'] if 'pull_request' in issue else direct_range(issue)[1]
        rows = api('/issues/%d/comments?per_page=100' % number)
        if len(rows) != issue['comments']:
            return None
        requests = [row for row in rows if machine(row) and (match := ORDER.fullmatch(row['body'])) and match[1] == sha]
        if not requests:
            return None
        if len(requests) != 1:
            return False
        replies = [row for row in rows if (match := RESULT.fullmatch(row['body'] or '')) and match[2] == sha]
        if not replies or not any(run['conclusion'] == 'success' and run['head_branch'] == 'main' and run['created_at'] <= requests[0]['created_at'] <= run['updated_at'] for run in runs):
            return None
        if not verdict(rows, owner, sha, requests[0]):
            return False
    return True
