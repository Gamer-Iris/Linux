######################################################################################################################################################
# ファイル   : homepage_public.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Gitで管理する表示と経路の設定を読み、認証情報の混入を拒否する。"""
import copy
import ipaddress
from pathlib import Path
import re
from urllib.parse import parse_qsl, unquote, urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[3]


PUBLIC = ('homepage', 'bluemap1', 'bluemap2', 'navidrome')
MANAGEMENT = ('proxmox1', 'proxmox2', 'proxmox3', 'argocd', 'truenas', 'phpmyadmin', 'grafana', 'prometheus', 'alertmanager', 'homepage_settings')
HOST = re.compile(r'(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}')
PRIVATE = re.compile(r'password|passwd|secret|token|api[_-]?key|authorization|credential', re.I)


######################################################################################################################################################
# safe_url 関数
# URLの資格情報と秘密を含むqueryを拒否し、指定先以外への解釈を防ぐ。
######################################################################################################################################################
def safe_url(value):
    if not isinstance(value, str) or len(value) > 2048 or re.search(r'[\\\x00-\x20\x7f]', value):
        raise ValueError('homepage.ymlのURLの形式が正しくありません')
    if not value:
        return value
    parsed = urlsplit(value)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError('homepage.ymlには認証情報のないHTTP/HTTPS URLを指定してください')
    if any(PRIVATE.search(key) for key, _ in parse_qsl(parsed.query)) or re.search(r'eyJ[A-Za-z0-9_-]{15,}', unquote(value)):
        raise ValueError('homepage.ymlのURLに秘密の値を入れないでください')
    parsed.port
    return value


######################################################################################################################################################
# load 関数
# 許可した項目だけを読み、空欄と完成した公開設定を区別する。
######################################################################################################################################################
def load(root=ROOT, *, ready=False):
    from maintenance.homepage_configuration import NAMES; from maintenance.homepage_configuration import background
    value = yaml.safe_load((Path(root) / 'platforms/kubernetes/apps/homepage/settings/homepage.yml').read_text(encoding='utf-8'))
    required = {'title', 'subtitle', 'background', 'location', 'listener', 'access_session', 'routes', 'links', 'timezone', 'refresh_minutes', 'news_feed', 'font'}
    if not isinstance(value, dict) or set(value) != required:
        raise ValueError('homepage.ymlの項目が不足しているか、許可していない項目があります')
    if type(value['refresh_minutes']) is not int or not 0 <= value['refresh_minutes'] <= 1440:
        raise ValueError('自動更新の間隔は0から1440分で指定してください')
    from zoneinfo import ZoneInfo
    ZoneInfo(value['timezone'])
    if value['news_feed'] not in ('both', '4gamer', 'gihyo'):
        raise ValueError('承認したRSSだけを選んでください')
    for key in ('title', 'subtitle'):
        if not isinstance(value[key], str) or not 1 <= len(value[key]) <= 100 or re.search(r'[<>\x00-\x1f]', value[key]):
            raise ValueError('homepage.ymlの表題は100文字以内の文字列にしてください')
    if value['font'] not in ('noto', 'maru', 'game', 'story', 'dot', 'system'):
        raise ValueError('書体の名前が正しくありません')
    background(value['background'], Path(root) / 'platforms/kubernetes/apps/homepage/site/images/backgrounds')
    location = value['location']
    if set(location) != {'name', 'latitude', 'longitude'} or not isinstance(location['name'], str) or not 1 <= len(location['name']) <= 30:
        raise ValueError('homepage.ymlの地域名を指定してください')
    for key, limit in (('latitude', 90), ('longitude', 180)):
        if type(location[key]) not in (int, float) or not -limit <= location[key] <= limit:
            raise ValueError('homepage.ymlの緯度・経度が正しくありません')
    listener = value['listener']
    if set(listener) != {'address', 'pod_cidr'}:
        raise ValueError('homepage.ymlの入口の設定が正しくありません')
    ipaddress.ip_address(listener['address'])
    ipaddress.ip_network(listener['pod_cidr'])
    if value['access_session'] not in ('15m', '30m', '1h', '6h', '12h', '24h', '168h', '720h'):
        raise ValueError('homepage.ymlのAccess有効期間は15分から30日で指定してください')
    routes = value['routes']
    if set(routes) != set(PUBLIC + MANAGEMENT):
        raise ValueError('homepage.ymlの経路は公開4件と管理10件にしてください')
    names = []
    for key, route in routes.items():
        if set(route) != {'hostname', 'origin', 'no_tls_verify'} or type(route['no_tls_verify']) is not bool:
            raise ValueError('homepage.ymlの経路の項目が正しくありません')
        host = route['hostname']
        if not isinstance(host, str) or (host and not HOST.fullmatch(host)) or (ready and not host):
            raise ValueError('homepage.ymlのroutes.' + key + '.hostnameを記入してください')
        if host:
            names.append(host)
        origin = safe_url(route['origin'])
        parsed = urlsplit(origin)
        if not origin or parsed.query or parsed.fragment or parsed.path not in ('', '/'):
            raise ValueError('homepage.ymlの接続先はHTTP/HTTPSの待受け先にしてください')
        if route['no_tls_verify'] and (key not in MANAGEMENT or parsed.scheme != 'https'):
            raise ValueError('証明書の例外はHTTPSの管理経路ごとに指定してください')
    if len(names) != len(set(names)):
        raise ValueError('homepage.ymlの公開名が重複しています')
    if set(value['links']) != set(NAMES):
        raise ValueError('homepage.ymlのリンクは29件にしてください')
    for item in value['links'].values():
        if set(item) == {'url'}:
            safe_url(item['url'])
        elif set(item) == {'route', 'path'} and item['route'] in routes:
            path = item['path']
            if not isinstance(path, str) or (path and (not path.startswith('/') or path.startswith('//'))):
                raise ValueError('homepage.ymlのリンクのpathが正しくありません')
            safe_url('https://example.invalid' + path)
        else:
            raise ValueError('homepage.ymlのリンクはurlかrouteとpathで指定してください')
    return value


######################################################################################################################################################
# settings 関数
# 公開名を同じ原本から補完し、秘密設定内の古い二重指定は拒否する。
######################################################################################################################################################
def settings(source, root=ROOT, *, ready=True):
    public = load(root, ready=ready)
    result = copy.deepcopy(source)
    result.setdefault('cloudflare', {})['hostnames'] = {key: row['hostname'] for key, row in public['routes'].items()}
    result['cloudflare']['origins'] = copy.deepcopy(public['routes'])
    result['cloudflare']['access_session'] = public['access_session']
    return result


######################################################################################################################################################
# hostnames 関数
# 全ての呼び出し元がGitの同じ公開名を参照する。
######################################################################################################################################################
def hostnames(root=ROOT):
    return {key: route['hostname'] for key, route in load(root, ready=True)['routes'].items()}
