######################################################################################################################################################
# ファイル   : github_rules.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""専用Deploy Keyの確認後にmainのPR検査と履歴保護を設定する。"""
import re
import hashlib
import json
import urllib.error
import uuid


CHECKS = ('PR Java', 'PR infrastructure')


######################################################################################################################################################
# policies 関数
# PR検査の例外と、例外を持たない履歴保護を別のrulesetにする。
######################################################################################################################################################
def policies(owner):
    # 取り込みを許す人にも独立したPR検査と履歴保護を適用する。
    if owner.get('type') == 'User' and type(owner.get('id')) is int and owner['id'] > 0:
        merger = dict(actor_type='User', actor_id=owner['id'], bypass_mode='pull_request')
    elif owner.get('type') == 'Organization':
        merger = dict(actor_type='OrganizationAdmin', actor_id=None, bypass_mode='pull_request')
    else:
        raise ValueError('所有者を確認できません')
    common = {'target': 'branch', 'enforcement': 'active', 'conditions': {'ref_name': {'include': ['refs/heads/main'], 'exclude': []}}}
    return [
        dict(common, name='linux-main-history', bypass_actors=[], rules=[{'type': 'deletion'}, {'type': 'non_fast_forward'}]),
        dict(
            common, name='linux-main-pr', bypass_actors=[{'actor_type': 'DeployKey', 'actor_id': None, 'bypass_mode': 'always'}],
            rules=[
                {'type': 'pull_request', 'parameters': {'required_approving_review_count': 0, 'dismiss_stale_reviews_on_push': True, 'require_code_owner_review': False, 'require_last_push_approval': False, 'required_review_thread_resolution': True}},
                {'type': 'required_status_checks', 'parameters': {'strict_required_status_checks_policy': True, 'do_not_enforce_on_create': False, 'required_status_checks': [{'context': name, 'integration_id': 15368} for name in CHECKS]}}
            ]
        ),
        dict(
            common, name='linux-results', conditions={'ref_name': {'include': ['refs/heads/test-result'], 'exclude': []}},
            bypass_actors=[{'actor_type': 'DeployKey', 'actor_id': None, 'bypass_mode': 'always'}],
            rules=[{'type': kind} for kind in ('creation', 'update', 'deletion', 'non_fast_forward')]
        ),
        dict(
            common, name='linux-main-merge', rules=[dict(type='update')],
            bypass_actors=[dict(actor_type='DeployKey', actor_id=None, bypass_mode='always'), merger]
        )
    ]


######################################################################################################################################################
# matches 関数
# APIが補う既定項目は許し、指定した制限と例外の集合を照合する。
######################################################################################################################################################
def matches(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and matches(actual[key], value) for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(any(matches(item, wanted) for item in actual) for wanted in expected)
    return actual == expected


######################################################################################################################################################
# require_public 関数
# 認証なしで版の照合と更新ができる公開先だけを使う。
######################################################################################################################################################
def require_public(repo):
    from security.ssh_keys import SetupError
    if repo.get('private') is not False:
        raise SetupError('Linuxリポジトリが非公開か、公開を確認できません。公開リポジトリだけを使えます')


######################################################################################################################################################
# ensure 関数
# 書込み鍵を限定し、同名ルールだけを再利用・修復して読戻しで確認する。
######################################################################################################################################################
def ensure(settings, public, api):
    config = settings['github']
    if not all(re.fullmatch('[A-Za-z0-9_.-]+', config[key]) for key in ('owner', 'repo')):
        raise ValueError('GitHubの対象が正しくありません')
    base = '/repos/' + config['owner'] + '/' + config['repo']
    token = config['token']
    keys = []
    rules = []
    for endpoint, output in (('/keys', keys), ('/rulesets?includes_parents=false', rules)):
        for page in range(1, 101):
            separator = '&' if '?' in endpoint else '?'
            items = api(base + endpoint + separator + 'per_page=100&page=' + str(page), token)
            output.extend(items)
            if len(items) < 100:
                break
        else:
            raise ValueError('GitHubの保護一覧が上限を超えました')
    writers = [key for key in keys if key.get('read_only') is False]
    if len(writers) != 1 or ' '.join(writers[0]['key'].split()[:2]) != public:
        raise ValueError('専用Deploy Key以外の書込み鍵があります。保護を変更しません')
    repo = api(base, token)
    require_public(repo)
    if config['repo'] != 'Linux':
        raise ValueError('自動削除の設定先が違います')
    if repo.get('delete_branch_on_merge') is not True:
        result = api(base, token, method='PATCH', data={'delete_branch_on_merge': True})
        if result.get('delete_branch_on_merge') is not True:
            raise ValueError('合流したブランチの自動削除を確認できません')
    for policy in policies(repo['owner']):
        found = [rule for rule in rules if rule['name'] == policy['name']]
        if len(found) > 1:
            raise ValueError('同名の保護が重複しています')
        if found:
            identifier = found[0]['id']
            if type(identifier) is not int or identifier <= 0:
                raise ValueError('保護の識別子が不正です')
            path = base + '/rulesets/' + str(identifier)
            current = api(path, token)
            if not matches(current, policy):
                api(path, token, method='PUT', data=policy)
        else:
            created = api(base + '/rulesets', token, method='POST', data=policy)
            identifier = created['id']
            if type(identifier) is not int or identifier <= 0:
                raise ValueError('保護の識別子が不正です')
            path = base + '/rulesets/' + str(identifier)
        current = api(path, token)
        if not matches(current, policy):
            raise ValueError('mainの保護の読戻しが一致しません')


######################################################################################################################################################
# active_workflows 関数
# mainの保護と週次・公開の確認に必要なworkflowの無効化を検出する。
######################################################################################################################################################
def active_workflows(api):
    records = api('/actions/workflows?per_page=100')
    names = ('test', 'validate', 'build-release', 'confirmation-production', 'security-review', 'production-guard', 'public-health', 'version-proposal', 'local-tools-check', 'component-audit')
    active = {row['path'] for row in records['workflows'] if row['state'] == 'active'}
    if records['total_count'] != len(records['workflows']) or any('.github/workflows/' + name + '.yml' not in active for name in names):
        raise ValueError('必須のworkflowを確認できません')


######################################################################################################################################################
# verify_operations 関数
# 移行先とmain制限を読み戻してから、同名の旧Secretだけを取り除く。
######################################################################################################################################################
def verify_operations(settings, api=None):
    from bootstrap.github_environment import validate
    from core.automation_runtime import github_api
    api = api or github_api
    config = settings['github']
    token = config['token']
    if config['repo'] != 'Linux' or not re.fullmatch('[A-Za-z0-9-]+', config['owner']):
        raise ValueError('運用先がLinuxではありません')
    base = '/repos/' + config['owner'] + '/Linux'
    repo = api(base, token)
    require_public(repo)
    if repo['default_branch'] != 'main' or repo['full_name'].lower() != base[7:].lower():
        raise ValueError('運用先が一致しません')
    if not repo['has_issues']:
        if not api(base, token, method='PATCH', data={'has_issues': True})['has_issues']:
            raise ValueError('Issueを有効にできません')
    env = base + '/environments/production'
    validate(api(env, token), api(env + '/deployment-branch-policies?per_page=100', token))
    managed = {'RENOVATE_TOKEN'}
    if all(settings.get('features', {}).get(name, True) for name in ('cloudflare', 'discord')):
        managed.update(['LINUX_PUBLIC_URLS', 'LINUX_MONITOR_DISCORD'])
    found = api(env + '/secrets?per_page=100', token)
    if found['total_count'] != len(managed) or {r['name'] for r in found['secrets']} != managed:
        raise ValueError('productionのSecret一覧が一致しません')
    old = base + '/actions/secrets'
    existing = api(old + '?per_page=100', token)
    if existing['total_count'] != len(existing['secrets']) or any(row['name'] not in managed for row in existing['secrets']):
        raise ValueError('管理外のrepository Secretがあります')
    for row in existing['secrets']:
        api(old + '/' + row['name'], token, method='DELETE')
    if api(old + '?per_page=1', token)['total_count']:
        raise ValueError('repository Secretが残っています')
    environments = api(base + '/environments?per_page=100', token)
    if environments['total_count'] != 1 or [e['name'] for e in environments['environments']] != ['production']:
        raise ValueError('管理外の環境があります')
    if repo['owner']['type'] == 'Organization' and api(base + '/actions/organization-secrets?per_page=1', token)['total_count']:
        raise ValueError('共有のSecretがあります')
    if not config.get('enabled', True):
        raise ValueError('GitHubの保護を有効にしてください')
    listed = api(base + '/rulesets?includes_parents=true&per_page=100', token)
    if len(listed) >= 100:
        raise ValueError('保護の一覧を確認できません')
    rules = [api(base + '/rulesets/%d' % r['id'], token) for r in listed]
    required = policies(repo['owner'])
    if any(sum(matches(row, policy) for row in rules) != 1 for policy in required):
        raise ValueError('mainの保護が一致しません')
    if any(row.get('bypass_actors') and not any(matches(row, policy) for policy in required[1:]) for row in rules):
        raise ValueError('管理外の例外があります')
    active_workflows(lambda path: api(base + path, token))
    runners = api(base + '/actions/runners?per_page=1', token)
    if runners['total_count'] != 0 or runners['runners']:
        raise ValueError('本番への実行経路が残っています')
    keys = api(base + '/keys?per_page=100', token)
    if len(keys) >= 100 or sum(k['read_only'] is False for k in keys) != 1:
        raise ValueError('書込み鍵が専用の1件ではありません')
    path = base + '/actions/permissions/workflow'
    expected = dict(default_workflow_permissions='read', can_approve_pull_request_reviews=False)
    if not matches(api(path, token), expected):
        api(path, token, method='PUT', data=expected)
        if not matches(api(path, token), expected):
            raise ValueError('Actionsの既定権限が違います')
    print('保護を確認しました。AI接続へ進めます')


######################################################################################################################################################
# switch 関数
# 構築用の既存認証で受付だけを変更し、読戻しで確認する。
######################################################################################################################################################
def switch(settings, enabled, api=None):
    from core.automation_runtime import github_api
    from urllib.error import HTTPError
    import getpass
    config = settings['github']
    if type(enabled) is not bool or config['repo'] != 'Linux' or not re.fullmatch('[A-Za-z0-9-]+', config['owner']):
        raise ValueError()
    token = config.get('token') or getpass.getpass('既存の構築用PATを入力してください ')
    if not token:
        raise ValueError()
    api = api or github_api
    if enabled:
        verify_operations(dict(settings, github=dict(config, token=token)), api)
    name = 'LINUX_AI_ENABLED'
    base = '/repos/' + config['owner'] + '/Linux/actions/variables'
    path = base + '/' + name
    value = str(enabled).lower()
    try:
        api(path, token)
    except HTTPError as error:
        if error.code != 404:
            raise
        api(base, token, method='POST', data={'name': name, 'value': value})
    else:
        api(path, token, method='PATCH', data={'name': name, 'value': value})
    # 公開側の停止状態を直ちに更新し、非公開側に認証を追加しない。
    api('/repos/' + config['owner'] + '/Linux/actions/workflows/security-review.yml/dispatches', token, method='POST', data={'ref': 'main'})
    if api(path, token)['value'] != value:
        raise ValueError()
    print('AI受付を有効にしました' if enabled else 'AI受付を無効にしました')


######################################################################################################################################################
# fingerprint 関数
# 公開鍵の種類と本体を照合し、任意の末尾コメントを除く。
######################################################################################################################################################
def fingerprint(public):
    import base64
    kind, body = public.split()[:2]
    if kind != 'ssh-ed25519':
        raise ValueError('登録鍵の形式が違います')
    return hashlib.sha256(base64.b64decode(body, validate=True)).hexdigest()


######################################################################################################################################################
# deployment 関数
# 構築時と解体時で同じ物理機の組合せを識別する。
######################################################################################################################################################
def deployment(settings, baselines=None):
    from core.operations_runtime import Remote
    remote = None if baselines else Remote(settings)
    machines = []
    for index in range(1, 7):
        name = 'pve-0' + str(index)
        value = baselines[name]['machine_id'] if baselines else remote.run(name, 'cat /etc/machine-id\n', read_only=True, timeout=20).stdout.decode().strip()
        if not re.fullmatch('[0-9a-f]{32}', value) or value in machines:
            raise ValueError('解体対象の物理機が一致しません')
        machines.append(value)
    return hashlib.sha256(' '.join(machines).encode()).hexdigest()


######################################################################################################################################################
# key_scope 関数
# 鍵の登録応答を保存するリポジトリと権限を限定する。
######################################################################################################################################################
def key_scope(config):
    if config['repo'] != 'Linux' or not re.fullmatch('[A-Za-z0-9-]+', config['owner']) or not config.get('token'):
        raise ValueError('鍵の所有記録の登録権限がありません')
    return '/repos/' + config['owner'] + '/Linux', config.get('deploy_key_token') or config['token']


######################################################################################################################################################
# receipt 関数
# 仮想機の作り直し後も読める専用の登録記録を取得する。
######################################################################################################################################################
def receipt(config, api):
    base, _ = key_scope(config)
    try:
        return json.loads(api(base + '/actions/variables/LINUX_DEPLOY_RECEIPT', config['token'])['value'])
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        return None


######################################################################################################################################################
# save_receipt 関数
# 登録要求と応答の両方を同じ所有記録へ保存して読み返す。
######################################################################################################################################################
def save_receipt(config, api, previous, record):
    base, token = key_scope(config)[0], config['token']
    if receipt(config, api) != previous:
        raise ValueError('鍵の登録記録が変更されました')
    name = 'LINUX_DEPLOY_RECEIPT'
    path = base + '/actions/variables' + ('/' + name if previous is not None else '')
    api(path, token, method='PATCH' if previous is not None else 'POST', data={'name': name, 'value': json.dumps(record)})
    if receipt(config, api) != record:
        raise ValueError('鍵の所有記録を確認できません')


######################################################################################################################################################
# matches_key 関数
# 書込み権限と登録前に決めた固有名と指紋の一致を確認する。
######################################################################################################################################################
def matches_key(item, record):
    return (
        type(item.get('id')) is int and item['id'] > 0 and item.get('read_only') is False
        and re.fullmatch('ubuntu-101-linux-setup-[0-9a-f]{32}', record['title'])
        and item.get('title') == record['title'] and fingerprint(item['key']) == record['fingerprint']
    )


######################################################################################################################################################
# verify_site 関数
# 別の機器や移管されたリポジトリで登録中の鍵を引き継がない。
######################################################################################################################################################
def verify_site(record, site, repo):
    if not record or record['site'] != site or record['repository'] != repo:
        raise ValueError('この環境の登録記録がありません')


######################################################################################################################################################
# retire 関数
# 解体の再開時も保存済みの対象を変更しない。
######################################################################################################################################################
def retire(config, api, site, record):
    base, token = key_scope(config)
    verify_site(record, site, api(base, config['token'])['id'])
    if receipt(config, api) != record:
        raise ValueError('登録記録が変更されました')
    if record.get('status') == 'registering':
        keys = api(base + '/keys?per_page=100', token)
        if len(keys) >= 100:
            raise ValueError('登録中の鍵を特定できません')
        if any(key.get('title') == record['title'] and key['read_only'] is not False for key in keys):
            raise ValueError('登録予定の鍵の権限が違います')
        writers = [key for key in keys if key['read_only'] is False]
        if not writers:
            return
        if len(writers) != 1 or not matches_key(writers[0], record):
            raise ValueError('登録予定と違う鍵は外しません')
        identifier = writers[0]['id']
    else:
        identifier = record['id']
    if type(identifier) is not int or identifier <= 0:
        raise ValueError('鍵の登録記録が不正です')
    path = base + '/keys/' + str(identifier)
    try:
        item = api(path, token)
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        keys = api(base + '/keys?per_page=100', token)
        if len(keys) >= 100 or any(key['id'] == identifier for key in keys):
            raise ValueError('鍵の解除を確認できません')
        return
    if item['id'] != identifier or not matches_key(item, record) or receipt(config, api) != record:
        raise ValueError('登録時と違う鍵は外しません')
    api(path, token, method='DELETE')


######################################################################################################################################################
# register 関数
# 登録途中の再開では以前の要求と一致する書込み鍵に限って所有を確定する。
######################################################################################################################################################
def register(settings, public, writers, api, *, existing=False, readonly=()):
    config = settings['github']
    base, token = key_scope(config)
    old = receipt(config, api)
    pending = old is not None and old.get('status') == 'registering'
    if existing and not pending:
        if len(writers) != 1:
            raise ValueError('書込み鍵が専用の1件ではありません')
        if old is None:
            return
        if old['id'] != writers[0]['id'] or not matches_key(writers[0], old):
            raise ValueError('所有記録と登録済みの鍵が一致しません')
        verify_site(old, deployment(settings), api(base, config['token'])['id'])
        return
    site = deployment(settings)
    repo = api(base, config['token'])['id']
    if old is not None:
        verify_site(old, site, repo)
    digest = fingerprint(public)
    if pending and not writers and old['fingerprint'] != digest:
        if any(item.get('title') == old['title'] or (item['key'].startswith('ssh-ed25519 ') and fingerprint(item['key']) == old['fingerprint']) for item in readonly):
            raise ValueError('登録中の鍵の権限が違います')
        pending = False
    if pending:
        if old['fingerprint'] != digest or not re.fullmatch('ubuntu-101-linux-setup-[0-9a-f]{32}', old['title']):
            raise ValueError('登録予定の公開鍵または固有名が違います')
        if any(item.get('title') == old['title'] for item in readonly):
            raise ValueError('登録予定の鍵が読取り専用です')
        plan = old
    else:
        if writers:
            if not old or len(writers) != 1 or writers[0]['id'] != old['id'] or not matches_key(writers[0], old):
                raise ValueError('所有を確認できない書込み鍵があります')
            retire(config, api, site, old)
        plan = dict(site=site, repository=repo, fingerprint=digest, title='ubuntu-101-linux-setup-' + uuid.uuid4().hex, status='registering')
        save_receipt(config, api, old, plan)
    if pending and writers:
        if len(writers) != 1 or not matches_key(writers[0], plan):
            raise ValueError('登録中の書込み鍵を特定できません')
        item = api(base + '/keys/' + str(writers[0]['id']), token)
        if item['id'] != writers[0]['id']:
            raise ValueError('鍵の識別子が変わりました')
    else:
        item = api(base + '/keys', token, method='POST', data={'title': plan['title'], 'key': public, 'read_only': False})
    if not matches_key(item, plan):
        raise ValueError('書込み鍵の登録結果が一致しません')
    record = dict(plan, id=item['id'])
    del record['status']
    save_receipt(config, api, plan, record)
