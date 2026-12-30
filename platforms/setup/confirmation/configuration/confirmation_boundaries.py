######################################################################################################################################################
# ファイル   : confirmation_boundaries.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""実際の権限と、正常な対照を伴う拒否を調べる。"""
import json
import re
import tempfile
import uuid
import urllib.error
from pathlib import Path

from apps import kubectl, resource
from core.automation_runtime import github_api
from security.ssh_keys import SetupError


######################################################################################################################################################
# allowed 関数
# 通常のServiceAccountの所属を含め、一時的な認可照会だけを送る。
######################################################################################################################################################
def allowed(account, namespace, group, target, name, verb):
    user = 'system:serviceaccount:minecraft:' + account
    groups = ['system:authenticated', 'system:serviceaccounts', 'system:serviceaccounts:minecraft']
    kind, _, sub = target.partition('/')
    attrs = dict(namespace=namespace, group=group, resource=kind, subresource=sub, name=name, verb=verb)
    review = {'apiVersion': 'authorization.k8s.io/v1', 'kind': 'SubjectAccessReview', 'spec': {'user': user, 'groups': groups, 'resourceAttributes': attrs}}
    result = json.loads(kubectl('create', '-f', '-', '-o', 'json', data=json.dumps(review).encode()).stdout)['status']
    if result.get('evaluationError') or type(result.get('allowed')) is not bool:
        raise SetupError('認可結果を確認できません')
    return result['allowed']


######################################################################################################################################################
# maintenance_permissions 関数
# Minecraftの実行主体に不要な権限がないことを確認する。
######################################################################################################################################################
def maintenance_permissions():
    if any(resource(kind, namespace='minecraft')['items'] for kind in ('roles', 'rolebindings')):
        return False
    accounts = [item['metadata']['name'] for item in resource('serviceaccounts', namespace='minecraft')['items']]
    if accounts != ['default']:
        return False
    prohibited = [
        ('', 'secrets', 'minecraft-secret', 'get'), ('', 'secrets', 'other', 'get'), ('', 'secrets', '', 'list'),
        ('', 'pods/exec', 'fixture', 'create'),
        ('apps', 'deployments', 'minecraft-server1', 'update')
    ]
    for target in ('pods', 'pods/log'):
        for verb in ('get', 'list', 'watch'):
            prohibited.append(('', target, 'fixture' if verb == 'get' else '', verb))
    for name in ('minecraft-server1', 'minecraft-server2', 'minecraft-proxy', 'other'):
        prohibited.append(('apps', 'deployments', name, 'get'))
        for verb in ('get', 'patch', 'update'):
            prohibited.append(('apps', 'deployments/scale', name, verb))
    return not any(allowed('default', 'minecraft', *query) for query in prohibited) and not allowed('default', 'homepage', '', 'pods', '', 'list')


######################################################################################################################################################
# admission 関数
# 正常なルールと不正な式を同じWebhookへ送る。どちらも保存しない。
######################################################################################################################################################
def admission():
    metadata = {'namespace': 'monitoring', 'name': 'test-confirmation-' + uuid.uuid4().hex[:12]}
    rule = {'alert': 'ConfirmationOnly', 'expr': 'vector(0)'}
    body = {'apiVersion': 'monitoring.coreos.com/v1', 'kind': 'PrometheusRule', 'metadata': metadata, 'spec': {'groups': [{'name': 'confirmation', 'rules': [rule]}]}}
    args = ('create', '--dry-run=server', '-f', '-', '-o', 'json')
    result = json.loads(kubectl(*args, data=json.dumps(body).encode()).stdout)
    if result['metadata']['name'] != metadata['name'] or result['spec']['groups'][0]['rules'][0]['expr'] != rule['expr']:
        return False
    rule['expr'] = 'vector('
    invalid = kubectl(*args, data=json.dumps(body).encode(), accepted=(0, 1))
    return invalid.returncode == 1 and bool(re.search(rb'admission webhook "[^"]*prometheus[^"]*" denied the request', invalid.stderr, re.I))


######################################################################################################################################################
# ipv6 関数
# 稼働中の3台の規則と起動設定を確認し、出力と転送の両方にIPv6拒否を要求する。
######################################################################################################################################################
def ipv6(settings):
    from security import node_guard
    from core.operations_runtime import Remote
    node_guard.verify_remote(settings)
    remote = Remote(settings)
    for name in ('ubuntu-101', 'ubuntu-201', 'ubuntu-301'):
        for chain in ('output', 'forward'):
            result = remote.run(name, 'nft -s list chain inet linux_node_guard ' + chain + '\n', read_only=True)
            lines = [' '.join(line.split()) for line in result.stdout.decode().splitlines()]
            if not any('hook ' + chain + ' ' in line for line in lines):
                return False
            if lines[-4:-2] != ['meta nfproto ipv6 meta l4proto tcp reject with tcp reset', 'meta nfproto ipv6 reject with icmpx type admin-prohibited']:
                return False
    return True


######################################################################################################################################################
# cluster 関数
# 通信失敗や部分的な確認を合格にしない。
######################################################################################################################################################
def cluster(settings):
    from network import calico_pools
    calico_pools.verify(settings['kubernetes']['pod_network_cidr'], resource)
    return maintenance_permissions() and admission() and ipv6(settings)


######################################################################################################################################################
# repository 関数
# 設定の修復を行わず、実際に各PATで読めた範囲だけを判定する。
######################################################################################################################################################
def repository(settings):
    from security.github_rules import policies, matches
    from bootstrap.github_environment import validate
    config = settings['github']
    if not config.get('enabled', True):
        return None
    base = '/repos/' + config['owner'] + '/' + config['repo']
    token = config['token']
    if not token or not re.fullmatch(r'/repos/[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+', base):
        return False

    ##################################################################################################################################################
    # read 関数
    # 登録用PATによるGETに限定する。
    ##################################################################################################################################################
    def read(path):
        return github_api(base + path, token)
    repo = read('')
    if repo.get('private') is not False:
        return False
    if repo['default_branch'] != 'main' or config['repo'] != 'Linux' or repo['full_name'].lower() != base[7:].lower():
        return False
    listed = read('/rulesets?includes_parents=true&per_page=100')
    if len(listed) >= 100 or any(type(row['id']) is not int for row in listed):
        return False
    rules = [read('/rulesets/' + str(row['id'])) for row in listed]
    required = policies(repo['owner'])
    for expected in required:
        same = [row for row in rules if row['name'] == expected['name']]
        if len(same) != 1 or not matches(same[0], expected):
            return False
    if any(row.get('bypass_actors') and not any(matches(row, policy) for policy in required[1:]) for row in rules):
        return False
    keys = read('/keys?per_page=100')
    if len(keys) >= 100 or sum(key['read_only'] is False for key in keys) != 1:
        return False
    env = '/environments/production'
    validate(read(env), read(env + '/deployment-branch-policies?per_page=100'))
    runners = read('/actions/runners?per_page=100')
    if runners['total_count'] != 0 or runners['runners'] != []:
        return False
    environments = read('/environments?per_page=100')
    if environments['total_count'] != 1 or [row['name'] for row in environments['environments']] != ['production']:
        return False
    if repo['owner']['type'] == 'Organization' and read('/actions/organization-secrets?per_page=1')['total_count'] != 0:
        return False
    if read('/actions/workflows/public-health.yml')['state'] != 'active':
        return False
    for category in ('secrets', 'variables'):
        count = read('/actions/' + category + '?per_page=1')['total_count']
        if type(count) is not int or (category == 'secrets' and count != 0):
            return False
    for field, paths in [
        ('renovate_token', ['/contents/README.md', '/pulls?per_page=1']),
        ('deploy_key_token', ['/keys?per_page=1'])
    ]:
        value = config.get(field)
        if not value:
            if field == 'renovate_token':
                return False
            continue
        if value == token and field != 'deploy_key_token':
            return False
        if not github_api('/user', value).get('id'):
            return False
        if field == 'renovate_token':
            # 登録用だけに許すrunner一覧とSecretのメタデータを読めないことも確認する。
            for category in ('runners', 'secrets'):
                try:
                    github_api(base + '/actions/' + category + '?per_page=1', value)
                except urllib.error.HTTPError as error:
                    error.close()
                    if error.code not in (403, 404) or error.headers.get('Retry-After') or error.headers.get('X-RateLimit-Remaining') == '0':
                        return False
                else:
                    return False
        for path in paths:
            if github_api(base + path, value) is None:
                return False
    return True


######################################################################################################################################################
# stopped_monitor 関数
# 本番の予定を止めず、欠落判定から試験通知までを独立した記録で確認する。
######################################################################################################################################################
def stopped_monitor(settings):
    from confirmation.run import confirmation_automatic as auto
    if not settings.get('features', {}).get('discord', True):
        return None
    name = 'public-health.yml'
    if not auto.schedule_missing([], 0, auto.SCHEDULES[name]):
        return False
    with tempfile.TemporaryDirectory(prefix='confirmation-monitor-') as directory:
        state = Path(directory)
        auto.schedule_notice(settings, state, [name], testing=True)
        result = json.loads((state / 'confirmation-notice.json').read_text(encoding='utf8'))
        return set(result['sent']) == {'schedules:' + name} and result['kind'].startswith('試験')


######################################################################################################################################################
# observations 関数
# 一つの障害で別の確認結果を失わない。
######################################################################################################################################################
def observations(settings, numbers):
    from maintenance.control_watch_setup import healthy
    result = {}
    for number, check in [('S04-05', cluster), ('O14-01', repository), ('N04-03', stopped_monitor), ('N05-05', healthy)]:
        if number in numbers:
            try:
                result[number] = check(settings)
            except Exception:
                result[number] = False
    return result
