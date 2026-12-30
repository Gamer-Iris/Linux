######################################################################################################################################################
# ファイル   : cloudflare_initial.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Prepare one dedicated tunnel and fourteen protected DNS records, with the connector stopped."""
import base64
import binascii
import copy
import json
import hashlib
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
import sys
from pathlib import Path

from core.automation_runtime import NoRedirect; from core.automation_runtime import private_write
from security.ssh_keys import SetupError
from maintenance.optional_services import services
from network.homepage_public import MANAGEMENT; from network.homepage_public import PUBLIC; from network.homepage_public import settings as public_settings
from network import cloudflare_access




ORIGINS = {
    'homepage': 'http://homepage-service.homepage.svc.cluster.local:8082',
    'bluemap1': 'http://minecraft-server1.minecraft.svc.cluster.local:8100',
    'bluemap2': 'http://minecraft-server2.minecraft.svc.cluster.local:8100',
    'navidrome': 'http://navidrome-service.navidrome.svc.cluster.local:8082',
}


######################################################################################################################################################
# validate 関数
# 公開先とconnector tokenの対象を確認し、任意機能が無効なら検査を省く。
# @param  settings           : 利用者の設定
# @return 値                  : 値を含まない不正項目名の一覧
######################################################################################################################################################
def validate(settings):
    if not settings.get('features', {}).get('cloudflare', True):
        return []
    settings = public_settings(settings)
    value = settings.get('cloudflare') or {}
    errors = []
    if not re.fullmatch(r'[A-Za-z0-9_-]{20,}', str(value.get('api_token', ''))):
        errors.append('cloudflare.api_token')
    try:
        decoded = json.loads(base64.b64decode(str(value.get('api_token', '')), validate=True))
        if isinstance(decoded, dict) and {'a', 't', 's'} <= set(decoded):
            errors.append('cloudflare.api_token（connector tokenを入れないでください）')
    except (ValueError, binascii.Error, UnicodeDecodeError):
        pass
    try:
        cloudflare_access.emails(settings)
    except SetupError:
        errors.append('cloudflare.access_emails')
    names = value.get('hostnames') or {}
    if set(names) != set(PUBLIC + MANAGEMENT):
        errors.append('cloudflare.hostnames（14件だけ）')
    for key in PUBLIC + MANAGEMENT:
        if not re.fullmatch(r'(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}', str(names.get(key, ''))):
            errors.append('cloudflare.hostnames.' + key)
    if len(set(str(name) for name in names.values())) != len(PUBLIC + MANAGEMENT):
        errors.append('cloudflare.hostnames（重複）')
    try:
        token = json.loads(base64.b64decode(settings['app_secrets']['cloudflare']['token'], validate=True))
        if not re.fullmatch('[a-f0-9]{32}', token.get('a', '')) or str(uuid.UUID(token.get('t', ''))) != token.get('t') or not token.get('s') or token.get('e'):
            raise ValueError()
        if any(value.get(key, expected) != expected for key, expected in (('account_id',token['a']),('tunnel_id',token['t']))):
            raise ValueError()
    except (ValueError, KeyError, TypeError, AttributeError, binascii.Error):
        errors.append('app_secrets.cloudflare.token（指定Tunnelのconnector token）')
    return errors


######################################################################################################################################################
# api 関数
# 固定のCloudflare APIへ転送禁止で要求し、成功フラグとエラー一覧を確認する。
# @param  settings           : API認証設定
# @param  path               : API内のパス
# @param  method             : HTTPメソッド
# @param  data               : JSONの送信内容
# @param  timeout            : 応答を待つ秒数
# @return 値 : APIのresult。失敗時は秘密を含み得る応答本文を表示しない
######################################################################################################################################################
def api(settings, path, *, method='GET', data=None, timeout=60):
    if not path.startswith('/') or path.startswith('//'):
        raise SetupError('Cloudflare APIのパスが正しくありません')
    request = urllib.request.Request(
        'https://api.cloudflare.com/client/v4' + path,
        data=json.dumps(data).encode() if data is not None else None,
        headers={
            'Authorization': 'Bearer ' + settings['cloudflare']['api_token'],
            'Content-Type': 'application/json'
        }, method=method
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            content = response.read(4 * 1024 * 1024)
        value = json.loads(content)
    except (urllib.error.URLError, ValueError):
        raise SetupError('Cloudflare APIに接続できません。設定した鍵の権限と対象を確認してください') from None
    if value.get('success') is not True or value.get('errors'):
        raise SetupError('Cloudflare APIが処理を拒否しました。値は表示しません')
    return value['result']


######################################################################################################################################################
# desired 関数
# 有効なWeb経路と、それ以外を拒否する404終端のTunnel設定を作る。
# @param  settings           : 公開名の設定
# @return 値                  : ingress設定の辞書
######################################################################################################################################################
def desired(settings):
    item = settings['cloudflare']
    access = item.get('verified_access')
    if not access:
        raise SetupError('Accessの確認前には管理経路を作成できません')
    routes = []
    for key in services(settings, PUBLIC + MANAGEMENT):
        origin = item['origins'][key]
        row = {'hostname': item['hostnames'][key], 'service': origin['origin']}
        if key in MANAGEMENT:
            row['originRequest'] = {'access': {'required': True, 'teamName': access['team_domain'].split('.')[0], 'audTag': [access['aud']]}}
            if origin['no_tls_verify']:
                row['originRequest']['noTLSVerify'] = True
        routes.append(row)
    return {'ingress': routes + [{'service': 'http_status:404'}]}


######################################################################################################################################################
# canonical 関数
# 意味を持たない空の既定値だけを除き、実際の追加経路やorigin設定を比較に残す。
# @param  config             : APIから受け取ったTunnel設定
# @return 値                  : 元の辞書を変えない正規化済みのコピー
######################################################################################################################################################
def canonical(config):
    value = copy.deepcopy(config)
    if value.get('warp-routing') == {'enabled': False}:
        value.pop('warp-routing')
    if value.get('originRequest') == {}:
        value.pop('originRequest')
    for rule in value.get('ingress', []):
        for key, empty in (('originRequest', {}), ('path', ''), ('hostname', '')):
            if rule.get(key) == empty:
                rule.pop(key)
    return value


######################################################################################################################################################
# resolve 関数
# connector tokenからアカウントとTunnelを得て、有効な公開名が属する有効zoneを一意に求める。
# @param  settings           : 利用者の設定
# @return 値 : IDを補完した設定のコピー。候補の重複・別zone・別アカウントは拒否する
######################################################################################################################################################
def resolve(settings):
    settings = public_settings(settings)
    token=json.loads(base64.b64decode(settings['app_secrets']['cloudflare']['token'],validate=True))
    item=settings['cloudflare'];item.update(account_id=token['a'],tunnel_id=token['t'])
    matches={}
    for key in services(settings, item['hostnames']):
        name = item['hostnames'][key]
        candidates={}
        labels=name.split('.')
        for start in range(len(labels)-1):
            query=urllib.parse.urlencode({'name':'.'.join(labels[start:]),'per_page':50})
            zones=api(settings,'/zones?'+query)
            if not isinstance(zones,list) or len(zones)>=50:raise SetupError('zone候補が多すぎます')
            for zone in zones:
                if zone.get('name')!='.'.join(labels[start:]):raise SetupError('zone検索結果が一致しません')
                if not re.fullmatch('[a-f0-9]{32}',zone.get('id','')):raise SetupError('zoneの識別子を確認できません')
                candidates[zone['id']]=zone
        if len(candidates)!=1:raise SetupError('公開名に一致するzoneが一意ではありません')
        matches.update(candidates)
    if len(matches)!=1:raise SetupError('有効な公開名は同じzoneにしてください')
    zone=next(iter(matches.values()))
    if zone.get('account',{}).get('id')!=item['account_id'] or zone.get('status')!='active':raise SetupError('zoneのアカウントまたは状態が違います')
    item['zone_id']=zone['id']
    return settings


######################################################################################################################################################
# prepare 関数
# 停止中の専用Tunnelと有効なDNSを照合し、必要な変更だけを確認・退避後に適用する。
# @param  settings           : 公開設定
# @param  verify_only        : 読取り検査だけ行うか
# @param  interactive        : 既存資材の置換確認を許すか
# @param  state              : 退避先
# @return なし
# @note   別所有物・接続中・確認拒否・途中の変更を検出したら停止する。
# @note   DNSのA/AAAA/CNAME以外は残し、NS委任との共存は拒否する。
######################################################################################################################################################
def prepare(settings, *, verify_only=False, interactive=False, state=None):
    if not settings.get('features', {}).get('cloudflare', True):
        return
    from apps import publication_closed, resource
    if not verify_only:
        publication_closed(settings)
    settings = public_settings(settings)
    errors = validate(settings)
    if errors:
        raise SetupError('設定が不足しています: ' + ', '.join(errors))
    settings=resolve(settings)
    item = settings['cloudflare']
    secret = resource('secret', 'cloudflare-secret', 'cloudflare')
    if base64.b64decode(secret.get('data', {}).get('CLOUDFLARE_TOKEN', ''), validate=True).decode() != settings['app_secrets']['cloudflare']['token']:
        raise SetupError('クラスタのconnector tokenが設定と一致しません')
    prefix = f"/accounts/{item['account_id']}/cfd_tunnel/{item['tunnel_id']}"
    tunnel = api(settings, prefix)
    if tunnel.get('id') != item['tunnel_id'] or tunnel.get('config_src') != 'cloudflare' or tunnel.get('deleted_at'):
        raise SetupError('指定Tunnelが専用のremote管理Tunnelではありません')
    # 二つ目のコネクターがあるとKubernetesの停止中にも設定が公開され得る。
    if not verify_only and api(settings, prefix + '/connections'):
        raise SetupError('指定Tunnelに別の接続が残っています。設定を変更しません')
    zone = api(settings, '/zones/' + item['zone_id'])
    if zone.get('account', {}).get('id') != item['account_id'] or zone.get('status') != 'active':
        raise SetupError('指定DNS zoneのアカウントまたは状態が違います')
    zone_name = zone.get('name', '')
    if not zone_name or any(item['hostnames'][key] != zone_name and not item['hostnames'][key].endswith('.' + zone_name) for key in services(settings, item['hostnames'])):
        raise SetupError('公開名は指定zone内の別々の名前にしてください')
    folder = state or Path.home() / '.local/state/linux-setup'

    ##################################################################################################################################################
    # no_connections 関数
    # Access変更の直前にも全connectorが停止していることを確認する。
    ##################################################################################################################################################
    def no_connections():
        if api(settings, prefix + '/connections'):
            raise SetupError('connectorが接続しているためAccessを変更しません')
    owner = cloudflare_access.prepare(settings, api, folder, no_connections, verify_only=verify_only)
    item['verified_access'] = owner
    original = api(settings, prefix + '/configurations').get('config') or {}
    config = canonical(original)
    target = desired(settings)
    # 置換には別途対話での承認と永続的なバックアップを求める。
    empty = not config or config == {'ingress': [{'service': 'http_status:404'}]}
    conflicts = config != target and not empty
    pending = []
    previous = {}
    retained = {}
    routes = services(settings, PUBLIC + MANAGEMENT)
    for key in routes:
        name = item['hostnames'][key]
        record = {'type': 'CNAME', 'name': name, 'content': item['tunnel_id'] + '.cfargotunnel.com', 'proxied': True, 'ttl': 1}
        existing = api(settings, '/zones/' + item['zone_id'] + '/dns_records?' + urllib.parse.urlencode({'name': name, 'per_page': 100}))
        if len(existing)>=100 or any(r.get('name')!=name or not re.fullmatch('[a-f0-9]{32}',r.get('id','')) for r in existing):
            # 正しい既存記録は置き換えず、管理外の結果を削除しない。
            if existing and not (len(existing)==1 and all(existing[0].get(f)==record[f] for f in ('type','name','content','proxied'))):
                raise SetupError('DNSの対象または件数を確認できません')
        previous[key]=existing
        if any(r.get('type') == 'NS' for r in existing):
            raise SetupError('NSの委任とCNAMEは共存できません。変更せず停止します')
        retained[key] = [r for r in existing if r.get('type') not in ('A', 'AAAA', 'CNAME')]
        existing = [r for r in existing if r.get('type') in ('A', 'AAAA', 'CNAME')]
        if existing:
            if len(existing) != 1 or any(existing[0].get(field) != record[field] for field in ('type', 'name', 'content', 'proxied')):
                conflicts=True
                pending.append(record)
        else:
            pending.append(record)
    if conflicts:
        if verify_only or not interactive or not sys.stdin.isatty():raise SetupError('既存の経路またはDNSを置き換えるには対話での確認が必要です。--yesでは変更しません')
        print(f'指定Tunnel: 現在の経路 → 指定{len(routes)}サービスと404終端（値は非表示）')
        removed = sum(bool(r.get('hostname')) and r['hostname'] not in {item['hostnames'][key] for key in routes} for r in config.get('ingress', []))
        print(f'指定{len(routes)}件以外の経路は{removed}件です。この経路は使えなくなることを確認してください')
        for rule in config.get('ingress', []):
            label=next((key for key,name in item['hostnames'].items() if name==rule.get('hostname')), 'その他の公開名' if rule.get('hostname') else '終端')
            origin=next((key for key,service in ORIGINS.items() if service==rule.get('service')), '404' if rule.get('service')=='http_status:404' else 'その他の接続先')
            print(f'  現在: {label} → {origin}、個別設定={bool(set(rule)-{"hostname","service"})}')
        print('  変更後: ' + ' / '.join(routes) + ' → 各登録先、終端404')
        for key,records in previous.items():
            print(key + ': A/AAAA/CNAME以外のDNSは残す（' + str(len(retained[key])) + '件）')
            records = [r for r in records if r.get('type') in ('A', 'AAAA', 'CNAME')]
            types=','.join(r.get('type','不明') if r.get('type') in {'A','AAAA','CNAME','TXT','MX','NS','CAA','SRV','HTTPS','SVCB'} else 'その他' for r in records) or 'なし'
            print(key+': 現在のDNS '+types+' → 専用Tunnelのproxied CNAME 1件')
        if input('対象だけを退避して置き換える場合は REPLACE と入力してください: ')!='REPLACE':raise SetupError('置き換えを中止しました')
        folder=state or Path.home()/'.local/state/linux-setup'
        snapshot={'account':item['account_id'],'zone':item['zone_id'],'tunnel':item['tunnel_id'],'config':original,'dns':previous}
        content=json.dumps(snapshot,sort_keys=True)
        identity=hashlib.sha256(content.encode()).hexdigest()[:16]
        backup=folder/('cloudflare-before-'+item['tunnel_id']+'-'+identity+'.json')
        if backup.is_symlink():raise SetupError('退避先がsymlinkです')
        if backup.exists():
            if json.loads(backup.read_text(encoding='utf-8'))!=snapshot:raise SetupError('退避済みの内容が違います')
        else:private_write(backup,content)
        if api(settings,prefix+'/connections'):raise SetupError('接続中のconnectorがあるため停止しました')
    if verify_only:
        if config != target or pending:
            raise SetupError('公開準備の設定が一致しません。appsを再実行してください')
        return
    # 書込み前に承認済みの状態を、変更のたびに接続を再確認する。
    if canonical(api(settings,prefix+'/configurations').get('config') or {})!=config:
        raise SetupError('確認中にTunnelの設定が変わりました。再実行してください')
    for key in routes:
        name = item['hostnames'][key]
        fresh=api(settings,'/zones/'+item['zone_id']+'/dns_records?'+urllib.parse.urlencode({'name':name,'per_page':100}))
        if fresh!=previous[key]:raise SetupError('確認中にDNSが変わりました。再実行してください')

    ##################################################################################################################################################
    # disconnected 関数
    # 書込み直前にconnectorが接続していないことを再確認する。
    # @return なし
    # @note   接続があればSetupError。
    ##################################################################################################################################################
    def disconnected():
        no_connections()
        cloudflare_access.verify(settings, api, owner, owner['protected'])
    if config != target:
        disconnected()
        api(settings, prefix + '/configurations', method='PUT', data={'config': target})
    for record in pending:
        key=next(k for k,n in item['hostnames'].items() if n==record['name'])
        old = [r for r in previous[key] if r.get('type') in ('A', 'AAAA', 'CNAME')]
        endpoint = '/zones/' + item['zone_id'] + '/dns_records'
        disconnected()
        if len(old) == 1:
            api(settings, endpoint + '/' + old[0]['id'], method='PUT', data=record)
        elif old:
            # AやAAAAとCNAMEは共存できないため、一つのトランザクションで変更する。
            api(
                settings, endpoint + '/batch', method='POST', data={
                    'deletes': [{'id': r['id']} for r in old[1:]],
                    'puts': [dict(record, id=old[0]['id'])]
                }
            )
        else:
            api(settings, endpoint, method='POST', data=record)
    cloudflare_access.finish(settings, api, folder, owner, target, disconnected)
    prepare(settings, verify_only=True, state=folder)
    publication_closed(settings)
