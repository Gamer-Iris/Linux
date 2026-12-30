######################################################################################################################################################
# ファイル   : confirmation_external_worker.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""外部実行環境で指定した窓口だけを検査し、宛先を記録しない。"""
import concurrent.futures
import errno
import json
import secrets
import socket
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit


######################################################################################################################################################
# NoRedirectクラス
# 本人確認への転送を辿って公開画面の成功と誤認しない。
######################################################################################################################################################
class NoRedirect(urllib.request.HTTPRedirectHandler):
    ##################################################################################################################################################
    # redirect_requestメソッド
    # 転送先の内容やCookieを取得しない。
    ##################################################################################################################################################
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


######################################################################################################################################################
# access_redirect 関数
# 本文を読まず、正しい本人確認先への転送だけを合格とする。
######################################################################################################################################################
def access_redirect(url, team, headers=None):
    try:
        request = urllib.request.Request(url, headers=headers or {})
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=3):
            return 'NG'
    except urllib.error.HTTPError as error:
        target = urlsplit(error.headers.get('Location', ''))
        error.close()
        return 'OK' if error.code in (302, 303, 307) and target.scheme == 'https' and target.hostname == team and not target.username and target.port in (None, 443) and target.path.startswith('/cdn-cgi/access/login') else 'NG'
    except Exception:
        return '未確認'


######################################################################################################################################################
# tcp 関数
# 接続の成否と経路がない状態を区別する。
######################################################################################################################################################
def tcp(host, port, family=socket.AF_INET):
    try:
        records = socket.getaddrinfo(host, port, family, socket.SOCK_STREAM)
        with socket.socket(family, socket.SOCK_STREAM) as stream:
            stream.settimeout(0.7)
            stream.connect(records[0][4])
        return 'open'
    except OSError as error:
        if family == socket.AF_INET6 and isinstance(error, TimeoutError):
            return 'unknown'
        return 'closed' if error.errno == errno.ECONNREFUSED or isinstance(error, TimeoutError) else 'unknown'


######################################################################################################################################################
# udp 関数
# 明示的なICMP拒否以外の無応答は未確認にする。
######################################################################################################################################################
def udp(host, port, family=socket.AF_INET):
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as stream:
            stream.settimeout(0.7)
            stream.connect((host, port))
            stream.send(b'test-confirmation')
            try:
                stream.recv(4096)
            except TimeoutError:
                return 'unknown' if family == socket.AF_INET6 else 'silent'
        return 'open'
    except ConnectionRefusedError:
        return 'closed'
    except OSError as error:
        return 'closed' if family == socket.AF_INET6 and error.errno == errno.EACCES else 'unknown'


######################################################################################################################################################
# http 関数
# 証明書を検証し、本文や例外の詳細を返さない。
######################################################################################################################################################
def http(url, headers=None):
    try:
        request = urllib.request.Request(url, headers=headers or {})
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=10) as response:
            return 'open' if response.status == 200 else 'unknown'
    except urllib.error.HTTPError as error:
        return 'closed' if error.code in (502, 503, 530) else 'unknown'
    except Exception:
        return 'unknown'


######################################################################################################################################################
# card_digest 関数
# 登録された表示カードの識別子と内容を外部の応答と同じ形式で検算する。
######################################################################################################################################################
def card_digest(raw):
    import hashlib
    links = json.loads(raw)['links']
    cards = [item for item in links if item['visible']]
    if len(cards) != 29 or len({item['id'] for item in cards}) != len(cards) or any(not isinstance(item['url'], str) for item in cards):
        raise ValueError('カードの登録に不足または重複があります')
    return hashlib.sha256(json.dumps(cards, sort_keys=True).encode()).hexdigest()


######################################################################################################################################################
# udp_control 関数
# NetherNetのICEポートへSTUNを送り、同じ照会への応答だけを採用する。
######################################################################################################################################################
def udp_control(host, family=socket.AF_INET):
    transaction = secrets.token_bytes(12)
    packet = struct.pack('>HHI', 1, 0, 0x2112A442) + transaction
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as stream:
            stream.settimeout(3)
            stream.connect((host, 19132))
            stream.send(packet)
            response = stream.recv(4096)
        if len(response) < 20:
            return False
        kind, length, cookie = struct.unpack('>HHI', response[:8])
        # 認証なしのBindingはエラー応答でもUDPの到達を示す。ゲーム入場の合格には使わない。
        return kind in (0x0101, 0x0111) and length % 4 == 0 and len(response) == length + 20 and cookie == 0x2112A442 and response[8:20] == transaction
    except OSError:
        return False


######################################################################################################################################################
# scan 関数
# 時間内の全ポートを検査し、未実施分を遮断成功に数えない。
######################################################################################################################################################
def scan(plan, host, probe, allowed, family=socket.AF_INET):
    ports = [port for port in range(1, 65536) if port not in allowed]
    with concurrent.futures.ThreadPoolExecutor(max_workers=128) as executor:
        states = set(executor.map(lambda port: probe(host, port, family) if time.time() < plan['deadline'] - 120 else 'unknown', ports))
    return 'NG' if 'open' in states else 'OK' if states and states <= {'closed', 'silent'} else '未確認'


######################################################################################################################################################
# route_checks 関数
# 同じ公開時間内に全経路の通常応答、別audの試験Cookie、直接接続を区別する。
######################################################################################################################################################
def route_checks(plan, checks):
    import base64

    ##################################################################################################################################################
    # segment 関数
    # 実認証の代用にはしない。
    ##################################################################################################################################################
    def segment(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip('=')
    now = int(time.time())
    claims = {'iss': 'https://' + plan['access_team'], 'sub': 'fixture', 'exp': now + 300, 'iat': now, 'aud': [secrets.token_hex(32)]}
    token = '.'.join([segment({'alg': 'RS256', 'kid': 'fixture'}), segment(claims), segment('fixture')])
    headers = {'Cookie': 'CF_Authorization=' + token}
    routes = list(plan['management'].values()) + list(plan['web'].values())
    count = 14 if plan.get('music', True) else 13
    if len(plan['management']) != 10 or len(routes) != count or len({urlsplit(url).hostname for url in routes}) != count:
        return 'NG'

    ##################################################################################################################################################
    # probe 関数
    # 公開4件ではAccessがなくてもWebだけが使えることを確認する。
    ##################################################################################################################################################
    def probe(url):
        if time.time() >= plan['deadline'] - 120:
            return '未確認'
        host = urlsplit(url).hostname
        if url in plan['management'].values():
            states = [access_redirect(url + path, plan['access_team']) for path in ('/', '/api/', '/api2/json/')]
            states.append(access_redirect(url + '/', plan['access_team'], headers))
        else:
            states = [checks[key] for key, target in plan['web'].items() if target == url]
            outcome = http(url, headers)
            states.append('OK' if outcome == 'open' else '未確認' if outcome == 'unknown' else 'NG')
        direct = tcp(host, 9002)
        states.append('NG' if direct == 'open' else 'OK' if direct == 'closed' else '未確認')
        return 'NG' if 'NG' in states else 'OK' if set(states) == {'OK'} else '未確認'
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        values = list(pool.map(probe, routes))
    return 'NG' if 'NG' in values else 'OK' if set(values) == {'OK'} else '未確認'


######################################################################################################################################################
# content 関数
# 公開画面と同じホストのアプリ固有の応答を取得する。
######################################################################################################################################################
def content(plan, number, url):
    try:
        suffix = {'W07-01': 'information/status', 'W07-02': 'settings.json', 'W07-03': 'settings.json', 'W07-04': ''}[number]
        with urllib.request.build_opener(NoRedirect()).open(url + suffix, timeout=10) as response:
            if response.status != 200:
                return 'closed'
            raw = response.read(1024 * 1024)
        if number == 'W07-01':
            required = {'bluemap1', 'bluemap2', 'navidrome'} if plan.get('music', True) else {'bluemap1', 'bluemap2'}
            valid = required <= {row['id'] for row in json.loads(raw)}
            with urllib.request.build_opener(NoRedirect()).open(url + 'information/config', timeout=10) as response:
                valid = valid and response.status == 200 and card_digest(response.read(1024 * 1024)) == plan['cards']
        elif number == 'W07-04':
            if b'navidrome' not in raw.lower():
                return 'closed'
            return rendered(url)
        else:
            expected = plan['maps'][number]
            valid = len(set(expected)) == 6 and set(expected) <= set(json.loads(raw)['maps'])
        return 'open' if valid else 'closed'
    except (KeyError, ValueError, TypeError):
        return 'closed'
    except OSError:
        return 'unknown'


######################################################################################################################################################
# run 関数
# 時間内にWeb、管理口、TCPとUDP、別経路を順に確かめる。
######################################################################################################################################################
def run(plan):
    checks = {}
    if time.time() >= plan['deadline']:
        raise ValueError('公開時間を過ぎています')
    for number, url in plan['web'].items():
        value = http(url)
        if plan['open'] and value == 'open' and number.startswith('W07-'):
            value = content(plan, number, url)
        checks[number] = '未確認' if value == 'unknown' else 'OK' if value == ('open' if plan['open'] else 'closed') else 'NG'
    control = tcp(plan['game'], 25565)
    signaling = tcp(plan['game'], 19132)
    responding = udp_control(plan['game'])
    if plan['open']:
        checks['W08-03'] = 'OK' if control == signaling == 'open' and responding else 'NG'
    if plan['open'] and plan.get('full', True):
        if 'management' in plan:
            checks['S02-12'] = route_checks(plan, checks)
        for number, port in plan['private_ports'].items():
            value = tcp(plan['game'], port)
            checks[number] = 'NG' if value == 'open' else 'OK' if value == 'closed' and control == 'open' else '未確認'
        checks.update({key: '未確認' for key in ('S03-01', 'S03-02', 'S03-03')})
        probes = []
        if control == 'open':
            probes.append(('S03-01', plan['game'], tcp, plan['allowed_tcp'], socket.AF_INET))
        # UDPの無応答は遮断の証拠にしない。明示拒否のみ採用する。
        if responding:
            probes.append(('S03-02', plan['game'], udp, {19132}, socket.AF_INET))
        ipv6 = plan.get('ipv6')
        if ipv6:
            if ipv6_control(plan):
                probes += [('S03-03', ipv6, tcp, set(), socket.AF_INET6), ('S03-03', ipv6, udp, set(), socket.AF_INET6)]
        # 四経路を同時に調べ、合計の接続数は512以内に抑える。
        states = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            pending = [(key, executor.submit(scan, plan, host, probe, allowed, family)) for key, host, probe, allowed, family in probes]
            for key, future in pending:
                states.setdefault(key, []).append(future.result())
        for key, values in states.items():
            checks[key] = 'NG' if 'NG' in values else 'OK' if all(value == 'OK' for value in values) else '未確認'
        if checks['S03-03'] == 'OK' and not ipv6_control(plan):
            checks['S03-03'] = '未確認'
        tcp_after = tcp(plan['game'], 25565) == 'open'
        udp_after = udp_control(plan['game'])
        for number in (*plan['private_ports'], 'S03-01', 'S02-12', 'S03-02'):
            positive = responding and udp_after if number == 'S03-02' else control == 'open' and tcp_after
            if checks.get(number) == 'OK' and not positive:
                checks[number] = '未確認'
    elif not plan['open']:
        checks['W09-02'] = 'NG' if 'NG' in checks.values() else '未確認' if '未確認' in checks.values() else 'OK'
        game_udp = 'open' if responding else udp(plan['game'], 19132)
        checks['W09-03'] = 'NG' if 'open' in (control, signaling, game_udp) else 'OK' if control == signaling == 'closed' and game_udp in ('closed', 'silent') else '未確認'
    return {'schema': 1, 'checks': checks, 'run': plan['run']}


######################################################################################################################################################
# ipv6_control 関数
# 同じ観測元から別の登録済み公開画面でIPv6とTLSの到達性を確認する。
######################################################################################################################################################
def ipv6_control(plan):
    import ssl
    try:
        name = urlsplit(plan['web']['W07-01']).hostname
        address = socket.getaddrinfo(name, 443, socket.AF_INET6, socket.SOCK_STREAM)[0][4]
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as stream:
            stream.settimeout(4)
            stream.connect(address)
            with ssl.create_default_context().wrap_socket(stream, server_hostname=name) as channel:
                return bool(channel.getpeercert())
    except (OSError, KeyError, IndexError, ValueError):
        return False


######################################################################################################################################################
# rendered 関数
# 外部実行機のブラウザで転送先と表示中のログイン欄を調べる。認証は行わない。
######################################################################################################################################################
def rendered(url):
    import os
    import subprocess
    import http.client
    driver = None
    try:
        with socket.socket() as local:
            local.bind(('127.0.0.1', 0))
            port = local.getsockname()[1]
        env = {k: os.environ[k] for k in ('HOME', 'PATH', 'LANG') if k in os.environ}
        driver = subprocess.Popen(['chromedriver', '--port=' + str(port)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        ##############################################################################################################################################
        # request 関数
        # ローカルのブラウザだけを操作し、応答本文は保存しない。
        ##############################################################################################################################################
        def request(path, data=None):
            connection = http.client.HTTPConnection('127.0.0.1', port, timeout=12)
            try:
                connection.request('POST' if data else 'DELETE', path, json.dumps(data) if data else None, {'Content-Type': 'application/json'})
                response = connection.getresponse()
                if response.status != 200:
                    raise ValueError('driver')
                return json.loads(response.read())['value']
            finally:
                connection.close()
        options = {'goog:chromeOptions': {'args': ['--headless=new', '--disable-background-networking']}, 'timeouts': {'pageLoad': 10000}}
        for attempt in range(20):
            time.sleep(.1)
            if driver.poll() is not None:
                return 'unknown'
            try:
                session = '/session/' + request('/session', {'capabilities': {'alwaysMatch': options}})['sessionId']
                break
            except ConnectionRefusedError:
                continue
        else:
            return 'unknown'
        try:
            request(session + '/url', {'url': url + '#/login'})
            script = """
return location.href.split('#')[0] === arguments[0] &&
    ['input[name=username]', 'input[name=password][type=password]', 'button[type=submit]'].every(selector => {
        const field = document.querySelector(selector)
        return field && field.checkVisibility({opacityProperty: true, visibilityProperty: true})
    })
"""
            for attempt in range(20):
                if request(session + '/execute/sync', {'script': script, 'args': [url]}) is True:
                    return 'open'
                time.sleep(.25)
            return 'closed'
        finally:
            request(session)
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return 'unknown'
    finally:
        if driver:
            driver.terminate()
            try:
                driver.wait(timeout=3)
            except subprocess.TimeoutExpired:
                driver.kill()
                driver.wait()
