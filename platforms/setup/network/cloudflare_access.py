######################################################################################################################################################
# ファイル   : cloudflare_access.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""停止中に本人確認を整え、公開後はAPI tokenなしで保護の欠落を検出する。"""
import hashlib
import json
from pathlib import Path
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

from core.automation_runtime import NoRedirect; from core.automation_runtime import private_write
from network.homepage_public import MANAGEMENT
from security.ssh_keys import SetupError


######################################################################################################################################################
# ProbeUnavailableクラス
# 内容や転送先を確認できない通信障害を、保護の欠落と区別する。
######################################################################################################################################################
class ProbeUnavailable(SetupError):
    pass


######################################################################################################################################################
# AccessRedirectクラス
# 転送先へ接続せず、本人確認のLocationを検査側へ返す。
######################################################################################################################################################
class AccessRedirect(urllib.request.HTTPRedirectHandler):
    ##################################################################################################################################################
    # redirect_requestメソッド
    # HTTPErrorに応答を残し、自動転送を抑止する。
    ##################################################################################################################################################
    def redirect_request(self, request, response, code, message, headers, newurl):
        return None

PERMISSIONS = (
    'Cloudflare Tunnel Write', 'Access: Apps and Policies Write',
    'Access: Organizations, Identity Providers, and Groups Write', 'DNS Write', 'Zone Read'
)


######################################################################################################################################################
# permissions 関数
# tokenの有効性と対象の読取り権限を確認し、書込みは最初の失敗で止める。
######################################################################################################################################################
def permissions(settings, api):
    token = api(settings, '/user/tokens/verify')
    if token.get('status') != 'active' or not re.fullmatch('[a-f0-9]{32}', token.get('id', '')):
        raise SetupError('cloudflare.api_tokenが有効ではありません')
    cf = settings['cloudflare']
    account = '/accounts/' + cf['account_id']
    for path in (
        account + '/access/organizations', account + '/access/apps', account + '/access/identity_providers',
        account + '/cfd_tunnel/' + cf['tunnel_id'], '/zones/' + cf['zone_id'], '/zones/' + cf['zone_id'] + '/dns_records?per_page=1'
    ):
        api(settings, path)


######################################################################################################################################################
# emails 関数
# Allowに個別のメールアドレスだけを使い、値をエラーへ含めない。
######################################################################################################################################################
def emails(settings):
    values = settings.get('cloudflare', {}).get('access_emails')
    if not isinstance(values, list) or not 1 <= len(values) <= 50:
        raise SetupError('cloudflare.access_emailsを1件以上指定してください')
    if any(not isinstance(value, str) or not re.fullmatch(r'[^\s@*]+@[^\s@*]+\.[^\s@*]+', value) for value in values):
        raise SetupError('cloudflare.access_emailsには個別のメールアドレスだけを指定してください')
    if len(set(value.lower() for value in values)) != len(values):
        raise SetupError('cloudflare.access_emailsが重複しています')
    return sorted(value.lower() for value in values)


######################################################################################################################################################
# listing 関数
# 件数の上限で切れた一覧を全件の確認として扱わない。
######################################################################################################################################################
def listing(settings, api, path):
    result = api(settings, path + '?per_page=1000')
    if not isinstance(result, list) or len(result) >= 1000:
        raise SetupError('Cloudflare Accessの全件を確認できません')
    return result


######################################################################################################################################################
# policy_target 関数
# 全員・迂回・Service Authを含まない単独のAllowを作る。
######################################################################################################################################################
def policy_target(settings):
    return {
        'name': 'linux-setup-allow', 'decision': 'allow', 'precedence': 1,
        'include': [{'email': {'email': value}} for value in emails(settings)],
        'exclude': [], 'require': [], 'session_duration': settings['cloudflare']['access_session']
    }


######################################################################################################################################################
# domains 関数
# 経路の上書きやpath付きのAccessを、全域保護と誤認しない。
######################################################################################################################################################
def domains(app):
    destinations = app.get('destinations', [])
    if not destinations or any(set(row) != {'type', 'uri'} or row['type'] != 'public' or not re.fullmatch(r'[a-z0-9.-]+', row['uri']) for row in destinations):
        raise SetupError('Accessの保護対象が完全な公開名ではありません')
    result = [row['uri'] for row in destinations]
    if len(result) != len(set(result)):
        raise SetupError('Accessの保護対象が重複しています')
    return set(result)


######################################################################################################################################################
# verify 関数
# 書込み結果を別のGETで読み直し、アプリと全ポリシーを完全に照合する。
######################################################################################################################################################
def verify(settings, api, owner, expected):
    prefix = '/accounts/' + settings['cloudflare']['account_id'] + '/access/apps/' + owner['app_id']
    app = api(settings, prefix)
    target = policy_target(settings)
    policies = listing(settings, api, prefix + '/policies')
    if app.get('id') != owner['app_id'] or app.get('type') != 'self_hosted' or domains(app) != set(expected):
        raise SetupError('Accessの管理経路の保護を確認できません')
    if app.get('name') != owner['name'] or app.get('allowed_idps') != [owner['idp_id']]:
        raise SetupError('Accessの所有またはOne-time PINの指定が違います')
    if app.get('session_duration') != settings['cloudflare']['access_session'] or app.get('allow_authenticate_via_warp') or app.get('options_preflight_bypass'):
        raise SetupError('Accessの有効期間または迂回条件が違います')
    if len(policies) != 1 or any(policies[0].get(key) != value for key, value in target.items()):
        raise SetupError('Accessは指定メールアドレスだけのAllow 1件にしてください')
    if not re.fullmatch('[a-f0-9]{64}', app.get('aud', '')):
        raise SetupError('AccessのAUDを確認できません')
    return app['aud']


######################################################################################################################################################
# prepare 関数
# 所有記録と退避を先に残し、旧公開名も保護したまま管理経路を追加する。
######################################################################################################################################################
def prepare(settings, api, state, disconnected, *, verify_only=False):
    cf = settings['cloudflare']
    folder = Path(state)
    path = folder / 'cloudflare-access-owner.json'
    prefix = '/accounts/' + cf['account_id']
    requested = {cf['hostnames'][key] for key in MANAGEMENT}
    target_policy = policy_target(settings)
    if not verify_only:
        permissions(settings, api)
    organization = api(settings, prefix + '/access/organizations')
    team_domain = organization.get('auth_domain', '')
    if not re.fullmatch(r'[a-z0-9-]+\.cloudflareaccess\.com', team_domain):
        raise SetupError('既存のZero Trust組織を確認できません')
    providers = listing(settings, api, prefix + '/access/identity_providers')
    otp = [row for row in providers if row.get('type') == 'onetimepin']
    if len(otp) > 1:
        raise SetupError('One-time PINが複数あるため変更しません')
    applications = listing(settings, api, prefix + '/access/apps')
    owner = json.loads(path.read_text(encoding='utf-8')) if path.is_file() and not path.is_symlink() else None
    base_name = 'linux-setup-' + cf['tunnel_id']
    name = owner['name'] if owner else base_name + '-' + secrets.token_hex(8)
    if owner and not re.fullmatch(re.escape(base_name) + r'(?:-[a-f0-9]{16})?', name):
        raise SetupError('Accessの所有名が別の対象です')
    if owner and any(owner.get(key) != value for key, value in (('account_id', cf['account_id']), ('tunnel_id', cf['tunnel_id']), ('name', name))):
        raise SetupError('Accessの所有記録が別の対象です')
    for app in applications:
        if owner and app.get('id') == owner.get('app_id'):
            continue
        if owner and owner.get('creating') and app.get('name') == name:
            saved = owner.get('creation_target', {})
            if any(app.get(key) != value for key, value in saved.items()):
                raise SetupError('再開対象のAccessが作成前の記録と違います')
            if owner.get('app_id'):
                raise SetupError('再開対象のAccessが複数あります')
            owner['app_id'] = app['id']
            private_write(path, json.dumps(owner))
            continue
        existing = {row.get('uri', '').split('/')[0] for row in app.get('destinations', [])}
        existing.update(app.get('self_hosted_domains', []))
        existing.add(app.get('domain', '').split('/')[0])
        if app.get('name') == name or requested & existing or any('*' in entry for entry in existing):
            raise SetupError('所有を確認できないAccess設定が重なるため変更しません。所有記録を復元してください')
    if verify_only:
        if not owner or not otp or owner['idp_id'] != otp[0]['id'] or owner['team_domain'] != team_domain:
            raise SetupError('Accessの完了記録または本人確認の設定がありません')
        aud = verify(settings, api, owner, requested)
        return dict(owner, aud=aud)
    if not otp:
        disconnected()
        otp = [api(settings, prefix + '/access/identity_providers', method='POST', data={'name': 'One-time PIN', 'type': 'onetimepin', 'config': {}})]
    target = {
        'name': name, 'type': 'self_hosted', 'allowed_idps': [otp[0]['id']],
        'session_duration': cf['access_session'], 'auto_redirect_to_identity': True,
        'allow_authenticate_via_warp': False, 'options_preflight_bypass': False,
        'http_only_cookie_attribute': True, 'same_site_cookie_attribute': 'lax', 'app_launcher_visible': False
    }
    old = None
    expected = set(requested)
    if owner and owner.get('app_id'):
        old = api(settings, prefix + '/access/apps/' + owner['app_id'])
        if old.get('name') != name:
            raise SetupError('Accessの所有対象が変わっています')
        expected |= domains(old)
        previous = {'application': old, 'policies': listing(settings, api, prefix + '/access/apps/' + owner['app_id'] + '/policies')}
        backup = folder / ('cloudflare-access-before-' + hashlib.sha256(json.dumps(previous, sort_keys=True).encode()).hexdigest() + '.json')
        if not backup.exists():
            private_write(backup, json.dumps(previous))
    target['destinations'] = [{'type': 'public', 'uri': value} for value in sorted(expected)]
    disconnected()
    if owner and owner.get('app_id'):
        api(settings, prefix + '/access/apps/' + owner['app_id'], method='PUT', data=target)
    else:
        if owner and owner.get('creation_target') != target:
            raise SetupError('作成途中のAccessの設定を変えずに再実行してください')
        owner = {
            'account_id': cf['account_id'], 'tunnel_id': cf['tunnel_id'], 'name': name,
            'creating': True, 'creation_target': target, 'app_id': None
        }
        private_write(path, json.dumps(owner))
        app = api(settings, prefix + '/access/apps', method='POST', data=target)
        owner['app_id'] = app['id']
    owner.update(idp_id=otp[0]['id'], team_domain=team_domain)
    private_write(path, json.dumps(owner))
    policy_prefix = prefix + '/access/apps/' + owner['app_id'] + '/policies'
    policies = listing(settings, api, policy_prefix)
    if len(policies) > 1 or (policies and policies[0].get('name') != target_policy['name']):
        raise SetupError('所有アプリに予定外のポリシーがあります。変更しません')
    disconnected()
    if policies:
        api(settings, policy_prefix + '/' + policies[0]['id'], method='PUT', data=target_policy)
    else:
        api(settings, policy_prefix, method='POST', data=target_policy)
    aud = verify(settings, api, owner, expected)
    owner.update(aud=aud, protected=sorted(expected))
    owner.pop('creating', None)
    owner.pop('creation_target', None)
    private_write(path, json.dumps(owner))
    return owner


######################################################################################################################################################
# finish 関数
# Tunnelから旧経路が消えたことを読み直した後だけ、旧公開名の保護を外す。
######################################################################################################################################################
def finish(settings, api, state, owner, target, disconnected):
    cf = settings['cloudflare']
    tunnel = '/accounts/' + cf['account_id'] + '/cfd_tunnel/' + cf['tunnel_id'] + '/configurations'
    from network.cloudflare_initial import canonical
    if canonical(api(settings, tunnel).get('config') or {}) != target:
        raise SetupError('経路の照合に失敗したため、旧公開名のAccessを保持します')
    names = {cf['hostnames'][key] for key in MANAGEMENT}
    prefix = '/accounts/' + cf['account_id'] + '/access/apps/' + owner['app_id']
    app = api(settings, prefix)
    if domains(app) != names:
        disconnected()
        allowed = ('name', 'type', 'allowed_idps', 'session_duration', 'auto_redirect_to_identity', 'allow_authenticate_via_warp', 'options_preflight_bypass', 'http_only_cookie_attribute', 'same_site_cookie_attribute', 'app_launcher_visible')
        data = {key: app[key] for key in allowed if key in app}
        data['destinations'] = [{'type': 'public', 'uri': value} for value in sorted(names)]
        api(settings, prefix, method='PUT', data=data)
    aud = verify(settings, api, owner, names)
    publish_metadata(dict(owner, aud=aud))
    owner.update(
        protected=sorted(names), aud=aud, complete=True,
        route_sha256=hashlib.sha256(json.dumps(target, sort_keys=True).encode()).hexdigest()
    )
    private_write(Path(state) / 'cloudflare-access-owner.json', json.dumps(owner))


######################################################################################################################################################
# publish_metadata 関数
# 設定画面のJWT照合へ公開情報だけを渡し、API tokenと許可メールを渡さない。
######################################################################################################################################################
def publish_metadata(owner):
    from apps import kubectl, resource
    data = {'access.json': json.dumps({'teamDomain': owner['team_domain'], 'audience': owner['aud']}, sort_keys=True)}
    value = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': 'homepage-access', 'namespace': 'homepage'}, 'data': data}
    kubectl('apply', '-f', '-', data=json.dumps(value).encode())
    if resource('configmap', 'homepage-access', 'homepage').get('data') != data:
        raise SetupError('設定画面のAccess照合情報を反映できません')


######################################################################################################################################################
# probe 関数
# CookieもAPI tokenも送らず、画面とAPIが本人確認の入口へ移ることを確認する。
######################################################################################################################################################
def probe(hostname, team_domain, path='/'):
    request = urllib.request.Request('https://' + hostname + path, headers={'Cache-Control': 'no-cache'})
    try:
        with urllib.request.build_opener(AccessRedirect()).open(request, timeout=20) as response:
            headers = response.headers
            status, location = response.status, response.headers.get('Location', '')
    except urllib.error.HTTPError as error:
        headers = error.headers
        status, location = error.code, error.headers.get('Location', '')
        error.close()
    except (OSError, urllib.error.URLError):
        raise ProbeUnavailable('管理経路から応答がありません') from None
    if 500 <= status <= 599 and headers.get('cf-error-type') and headers.get('cf-error-origin'):
        raise ProbeUnavailable('管理経路が一時的に応答できません')
    redirect = urllib.parse.urlsplit(location)
    if status not in (302, 303, 307) or redirect.scheme != 'https' or redirect.hostname != team_domain or redirect.username or not redirect.path.startswith('/cdn-cgi/access/login'):
        raise SetupError('本人確認なしの応答を確認できない管理経路があります')


######################################################################################################################################################
# monitor 関数
# 保護の欠落は閉鎖し、通信障害は間隔を空けて確認して通知する。
######################################################################################################################################################
def monitor(settings, state):
    from apps import resource
    if not settings.get('features', {}).get('cloudflare', True):
        return
    try:
        for attempt in range(3):
            try:
                try:
                    replicas = resource('deployment', 'cloudflare', 'cloudflare')['spec']['replicas']
                except (SetupError, OSError, ValueError, KeyError, TypeError) as error:
                    raise ProbeUnavailable('公開状態を照会できません') from error
                if replicas == 0:
                    return
                before_open(settings, state)
                return
            except ProbeUnavailable:
                if attempt < 2:
                    time.sleep(10)
                else:
                    from maintenance.health_operations import security_notify
                    try:
                        security_notify(settings, 'access', 'FAILED')
                    finally:
                        raise ProbeUnavailable('通信障害が続いています。通知の結果も確認してください') from None
    except ProbeUnavailable:
        raise
    except (SetupError, OSError, ValueError, KeyError, urllib.error.URLError):
        from network.publication import close, notify_failure, request_stop, tunnel_owner
        from core.automation_runtime import time_limit
        from maintenance.health_operations import security_notify
        deadline = time.monotonic() + 90
        try:
            request_stop(state)
            with time_limit(lambda: 10):
                tunnel_owner(state)
            close(settings, Path.home(), deadline=deadline)
        except (Exception, KeyboardInterrupt):
            notify_failure(settings, state, 'Access異常時')
            raise
        finally:
            security_notify(settings, 'access', 'FAILED')
        raise SetupError('Accessの保護を確認できず、Tunnelを停止しました') from None


######################################################################################################################################################
# before_open 関数
# 再開前にもtokenなしの本人確認経路を検査し、保護不明のconnectorを起動しない。
######################################################################################################################################################
def before_open(settings, state=None):
    from network.homepage_public import settings as public_settings
    if not settings.get('features', {}).get('cloudflare', True):
        return
    folder = Path(state) if state is not None else Path.home() / '.local/state/linux-setup'
    try:
        current = public_settings(settings)
        owner = json.loads((folder / 'cloudflare-access-owner.json').read_text(encoding='utf-8'))
        names = [current['cloudflare']['hostnames'][key] for key in MANAGEMENT]
        if not owner.get('complete') or set(owner.get('protected', [])) != set(names):
            raise SetupError('現在の公開名とAccessの完了記録が一致しません')
        from network.cloudflare_initial import desired
        current['cloudflare']['verified_access'] = owner
        digest = hashlib.sha256(json.dumps(desired(current), sort_keys=True).encode()).hexdigest()
        if owner.get('route_sha256') != digest:
            raise SetupError('現在の経路とAccessの完了記録が一致しません')
        unavailable = False
        for hostname in names:
            for path in ('/', '/api/', '/api2/json/'):
                try:
                    probe(hostname, owner['team_domain'], path)
                except ProbeUnavailable:
                    unavailable = True
        if unavailable:
            raise ProbeUnavailable('応答のない経路があります')
    except FileNotFoundError:
        raise SetupError('Accessの保護記録がありません') from None
    except OSError:
        raise ProbeUnavailable('Accessの保護記録を読み取れません') from None
    except (ValueError, KeyError, TypeError, AttributeError):
        raise SetupError('Accessを確認できないため公開を開始しません') from None
