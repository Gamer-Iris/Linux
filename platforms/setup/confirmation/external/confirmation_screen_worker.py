######################################################################################################################################################
# ファイル   : confirmation_screen_worker.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""画面の操作、拒否、描画と再生を確認する。"""
import json
import secrets
import re
import time


######################################################################################################################################################
# homepage_information 関数
# 実際に取得した情報の新しさ、表示値、時計の進みとカレンダーを照合する。
######################################################################################################################################################
def homepage_information(page, target, *, music=True):
    information = {}
    for name in ('weather', 'news'):
        response = page.request.get(target['url'] + '/information/' + name)
        if response.status != 200:
            return False
        information[name] = response.json()
    if not all(value.get('stale') is False and type(value.get('at')) in (int, float) and 0 <= time.time() * 1000 - value['at'] <= 2100000 and value.get('value') for value in information.values()):
        return False
    page.locator('.news-item').first.wait_for(state='visible')
    page.locator('.weather-graphic').first.wait_for(state='visible')
    before = page.locator('.digital').inner_text()
    page.wait_for_function('(before) => document.querySelector(".digital").textContent !== before', arg=before, timeout=3000)
    script = '''data => {
        const text = selector => document.querySelector(selector)?.textContent;
        const zone = window.homepageDisplay?.timezone || 'Asia/Tokyo';
        const now = new Date();
        const day = new Intl.DateTimeFormat('ja-JP', {timeZone:zone,year:'numeric',month:'long',day:'numeric',weekday:'short'}).format(now);
        const links = [...document.querySelectorAll('.service a[href]')];
        const configured = window.homepageDisplay?.links?.filter(link => link.visible);
        if (!configured || configured.length !== 29 || document.querySelectorAll('.service').length !== 29) return false;
        const empty = data.music === false && configured.some(link => link.id === 'navidrome' && link.url === '');
        if (links.length !== (empty ? 28 : 29) || links.some(a => !/^https?:$/.test(new URL(a.href).protocol) || a.target !== '_blank' || !a.rel.includes('noopener'))) return false;
        if (!configured.every(link => {
            const card = document.getElementById(link.id);
            if (empty && link.id === 'navidrome') return card && !card.querySelector('a[href]');
            return card?.querySelector('a[href]')?.href === new URL(link.url).href;
        })) return false;
        const local = new Intl.DateTimeFormat('sv-SE', {timeZone:zone}).format(now).split('-').map(Number);
        const cells = 7 + Math.ceil((new Date(Date.UTC(local[0],local[1]-1,1)).getUTCDay()+new Date(Date.UTC(local[0],local[1],0)).getUTCDate())/7)*7;
        if (text('.current') !== day || document.querySelectorAll('.days .today').length !== 1 || document.querySelectorAll('.days span').length !== cells) return false;
        const current = data.weather.value.current;
        if (text('.temperature') !== String(current.temperature_2m)+'°C') return false;
        const news = [...document.querySelectorAll('.news-headline a')];
        if (news.length !== data.news.value.length || !news.every((a,i) => a.textContent === data.news.value[i].title && a.href === new URL(data.news.value[i].url).href)) return false;
        const highs = [...document.querySelectorAll('.forecast .high')];
        const lows = [...document.querySelectorAll('.forecast .low')];
        return highs.length === 7 && lows.length === 7 && highs.every((e,i) => e.textContent === data.weather.value.daily[i].temperature_2m_max.toFixed(1)+'°C' && lows[i].textContent === data.weather.value.daily[i].temperature_2m_min.toFixed(1)+'°C');
    }'''
    return page.evaluate(script, dict(information, music=music)) is True


######################################################################################################################################################
# cards 関数
# 共有した巡回結果と各カードの色、空リンクの操作可否を照合する。
######################################################################################################################################################
def cards(page, target):
    response = page.request.get(target['url'] + '/information/status', max_redirects=0)
    if response.status != 200:
        return None
    script = '''rows => {
        const colors = {up:'rgb(34, 197, 94)', down:'rgb(239, 68, 68)', unknown:'rgb(156, 163, 175)'};
        const states = new Map(rows.map(row => [row.id, row.state]));
        const links = window.homepageDisplay?.links?.filter(link => link.visible);
        return links?.length === 29 && new Set(links.map(link => link.id)).size === 29 && document.querySelectorAll('.service').length === 29 &&
            !document.querySelector('input[type=password]') && states.size === rows.length && links.every(link => {
                const card = document.getElementById(link.id);
                const dot = card?.querySelector('.link-state');
                const state = states.get(link.id);
                if (!dot || !dot.getClientRects().length || dot.dataset.state !== state || getComputedStyle(dot).backgroundColor !== colors[state]) return false;
                return link.url ? card.querySelector('a[href]')?.href === new URL(link.url).href :
                    !card.querySelector('a[href],button,[onclick]') && !!card.querySelector('[aria-disabled=true]');
            });
    }'''
    return page.evaluate(script, response.json()) is True


######################################################################################################################################################
# empty_error 関数
# 標準のエラー表示以外の本文と転送を拒否する。
######################################################################################################################################################
def empty_error(response):
    if response.status != 404:
        return False
    body = response.body().strip()
    template = rb'<html> <head><title>404 Not Found</title></head> <body> <center><h1>404 Not Found</h1></center> <hr><center>nginx(?:/[\d.]+)?</center> </body> </html>'
    return not body or re.fullmatch(template, b' '.join(body.split())) is not None


######################################################################################################################################################
# read_database 関数
# 担当DBの構造表示と担当外の明示的な拒否を区別する。
######################################################################################################################################################
def read_database(page, target, denied=False):
    from urllib.parse import quote
    name = 'mysql' if denied else target['database']
    response = page.goto(target['url'] + '/index.php?route=/database/structure&db=' + quote(name, safe=''))
    if not response or response.status not in (200, 403):
        return None
    error = page.locator('#page_content .alert-danger, #page_content .error').all_text_contents()
    tables = page.locator('#tablesForm, #structureTable, #page_content [data-table]').count()
    if denied:
        if tables:
            return False
        return True if any(re.search(r'\b1044\b|access denied|アクセス拒否|アクセスが拒否|権限がありません', s, re.I) and name in s for s in error) else None
    return not error and tables > 0 and page.locator('#serverinfo, #page_nav_icons').get_by_text(name, exact=True).is_visible()


######################################################################################################################################################
# points 関数
# 各表示欄の応答から指定期間内の有限な測定値だけを数える。
######################################################################################################################################################
def points(results, start, end):
    import math
    if not results:
        return False
    for result in results.values():
        if result.get('error') or result.get('status', 200) != 200:
            return False
        found = False
        for frame in result.get('frames', []):
            fields = frame['schema']['fields']
            columns = frame['data']['values']
            times = next(columns[i] for i, field in enumerate(fields) if field['type'] == 'time')
            for i, field in enumerate(fields):
                if field['type'] == 'number' and any(start <= t <= end and type(v) in (int, float) and math.isfinite(v) for t, v in zip(times, columns[i])):
                    found = True
        if not found:
            return False
    return True


######################################################################################################################################################
# dashboard 関数
# 配備済みの画面台帳と各パネルの表示、同じ照会の測定点を照合する。
######################################################################################################################################################
def dashboard(page, target):
    ledger = target.get('dashboard')
    if not ledger or not ledger['panels']:
        return None
    end = int(time.time() * 1000)
    start = end - 3600000
    responses = []
    page.on('response', lambda response: responses.append(response) if '/api/ds/query' in response.url else None)
    page.goto(target['url'] + '/d/' + ledger['uid'] + '/cluster?from=' + str(start) + '&to=' + str(end))
    for panel, title in ledger['panels'].items():
        field = page.get_by_text(title, exact=True)
        if field.count() != 1:
            return False
        field.scroll_into_view_if_needed()
        if not field.is_visible():
            return False
    page.wait_for_load_state('networkidle', timeout=15000)
    if '/d/' + ledger['uid'] + '/' not in page.url or page.get_by_text('No data', exact=True).count():
        return False
    found = set()
    for response in responses:
        request = response.request
        panel = request.headers.get('x-panel-id')
        if not panel and request.method == 'POST':
            panel = str(request.post_data_json.get('panelId', ''))
        if panel not in ledger['panels']:
            continue
        if response.status != 200 or not points(response.json()['results'], start, end):
            return False
        found.add(panel)
    return True if found == set(ledger['panels']) else None


######################################################################################################################################################
# homepage_status 関数
# 五分のキャッシュ更新を待ち、今回の操作より新しい状態と丸の色を確かめる。
######################################################################################################################################################
def homepage_status(page, request):
    from datetime import datetime
    deadline = time.monotonic() + 390
    while time.monotonic() < deadline:
        page.goto(request['url'], wait_until='domcontentloaded')
        response = page.request.get(request['url'] + '/information/status')
        if response.status != 200:
            return False
        rows = response.json()
        matching = set()
        for name in ('bluemap1', 'bluemap2'):
            found = [row for row in rows if row.get('id') == name]
            if len(found) != 1 or not found[0].get('checkedAt'):
                continue
            stamp = datetime.fromisoformat(found[0]['checkedAt'].replace('Z', '+00:00')).timestamp()
            badge = page.locator('#' + name + ' .link-state')
            badge.wait_for(state='visible')
            if request['since'] <= stamp <= time.time() + 5 and found[0]['state'] == request['expected'] and badge.get_attribute('data-state') == request['expected']:
                color = badge.evaluate('(node) => getComputedStyle(node).backgroundColor')
                import re
                rgb = [int(n) for n in re.findall(r'\d+', color)[:3]]
                if len(rgb) == 3 and (rgb[1] > rgb[0] and rgb[1] > rgb[2] if request['expected'] == 'up' else rgb[0] > rgb[1] and rgb[0] > rgb[2]):
                    matching.add(name)
        if len(matching) == 2:
            return True
        page.wait_for_timeout(10000)
    return False


######################################################################################################################################################
# login 関数
# 画面からログインし、専用画面の表示まで待つ。
######################################################################################################################################################
def login(page, app, target, wrong=False):
    paths = {'navidrome': '/app/#/login', 'grafana': '/login', 'phpmyadmin': '/', 'argocd': '/login'}
    selectors = {
        'navidrome': ('input[name="username"]', 'input[name="password"]', 'button[type="submit"]', '[href*="/song"]'),
        'grafana': ('input[name="user"]', 'input[name="password"]', 'button[type="submit"]', '[aria-label="Profile"]'),
        'phpmyadmin': ('#input_username', '#input_password', '#input_go', '#pma_navigation'),
        'argocd': ('input[name="username"]', 'input[name="password"]', 'button[type="submit"]', '.applications-list')
    }
    user, password, submit, protected = selectors[app]
    page.goto(target['url'] + paths[app], wait_until='domcontentloaded')
    page.locator(user).fill('test-invalid-' + secrets.token_hex(12) if wrong else target['user'])
    page.locator(password).fill(secrets.token_urlsafe(32) if wrong else target['password'])
    page.locator(submit).click()
    if wrong:
        failures = {'navidrome': '[role="alert"]', 'grafana': '[role="alert"]', 'phpmyadmin': '.alert-danger', 'argocd': '.argo-form-row__error, .login__error'}
        page.locator(failures[app]).first.wait_for(state='visible')
        page.locator(password).wait_for(state='visible')
        return page.locator(protected).count() == 0
    page.locator(protected).wait_for(state='visible')
    return True


######################################################################################################################################################
# logout 関数
# ログアウト後に保護画面を再取得し、認証画面への遷移を確かめる。
######################################################################################################################################################
def logout(page, app, target):
    if app == 'grafana':
        page.goto(target['url'] + '/logout')
        page.goto(target['url'] + '/')
        page.locator('input[name="password"]').wait_for(state='visible')
    elif app == 'phpmyadmin':
        page.locator('a[href*="logout"]').first.click()
        page.reload()
        page.locator('#input_password').wait_for(state='visible')
    else:
        page.get_by_role('button', name='Logout', exact=False).click()
        page.reload()
        page.locator('input[name="password"]').wait_for(state='visible')
    return True


######################################################################################################################################################
# maps 関数
# 予定した六つの地図ごとに描画完了とタイル取得を確かめる。
######################################################################################################################################################
def maps(page, target, offset):
    result = {}
    names = target['maps']
    for index, name in enumerate(names, offset + 1):
        loaded = []

        ##############################################################################################################################################
        # response_seen 関数
        # 選択した地図のタイルだけを数える。
        ##############################################################################################################################################
        def response_seen(response):
            from urllib.parse import unquote
            if '/maps/' + name + '/tiles/' in unquote(response.url):
                loaded.append(response.status)
        page.on('response', response_seen)
        try:
            page.goto(target['url'] + '/#' + name + ':0:0:0:1500:0:0:0:0:perspective')
            page.locator('canvas').first.wait_for(state='visible')
            page.wait_for_function("document.querySelector('canvas').width > 0")
            page.wait_for_timeout(5000)
            result['M06-' + str(index).zfill(2)] = bool(loaded) and all(code == 200 for code in loaded)
        finally:
            page.remove_listener('response', response_seen)
    return result


######################################################################################################################################################
# run 関数
# アプリごとの失敗を分け、ブラウザーを必ず終了する。
######################################################################################################################################################
def run(request):
    from playwright.sync_api import sync_playwright
    checks = {key: False for key in ('W01-01', 'W01-02', 'W01-03', 'W04-01', 'W04-02', 'W04-03', 'W05-01', 'W05-02', 'W06-01', 'W06-02', 'W06-03')}
    if 'navidrome' in request.get('targets', {}):
        checks.update({'W03-01': False, 'W03-02': False})
    checks['W05-02'] = None
    checks['W01-10'] = False
    checks.update({'M06-' + str(index).zfill(2): False for index in range(1, 13)})
    cleanup = True
    applications = {}
    ids = {'navidrome': ('W03-01', None, None), 'grafana': ('W04-01', 'W04-03', None), 'phpmyadmin': ('W05-01', None, None), 'argocd': ('W06-01', 'W06-03', None)}
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True)
        try:
            if request.get('status_only'):
                context = browser.new_context(ignore_https_errors=False, accept_downloads=False)
                try:
                    page = context.new_page()
                    page.set_default_timeout(30000)
                    return {'status': 'ok', 'checks': {'W01-11': homepage_status(page, request)}, 'cleanup': True}
                finally:
                    context.close()
            for app, target in request['targets'].items():
                context = browser.new_context(ignore_https_errors=False, accept_downloads=False)
                page = context.new_page()
                page.set_default_timeout(30000)
                try:
                    if app == 'homepage':
                        page.goto(target['url'], wait_until='domcontentloaded')
                        page.locator('#homepage-information').wait_for(state='visible')
                        page.wait_for_load_state('networkidle')
                        checks['W01-01'] = cards(page, target)
                        try:
                            checks['W01-10'] = homepage_information(page, target, music='navidrome' in request['targets'])
                        except Exception:
                            checks['W01-10'] = False
                        paths = ('/api/revalidate', '/api/services/proxy', '/api/mcp', '/api/auth/session')
                        checks['W01-02'] = all(empty_error(page.request.get(target['url'] + path, max_redirects=0)) for path in paths)
                        blocked = set()
                        page.route('**/information/{weather,news}', lambda route: blocked.add(route.request.url.split('/')[-1]) or route.abort())
                        page.reload(wait_until='domcontentloaded')
                        page.locator('#homepage-information').wait_for(state='visible')
                        before = page.locator('.digital').inner_text()
                        page.wait_for_function('value => document.querySelector(".digital").textContent !== value', arg=before, timeout=3000)
                        checks['W01-03'] = blocked == {'weather', 'news'} and page.locator('.service').count() == 29 and page.locator('.days .today').is_visible()
                        continue
                    if app.startswith('map'):
                        checks.update(maps(page, target, 0 if app == 'map1' else 6))
                        continue
                    positive, negative, ended = ids[app]
                    rejected = login(page, app, target, wrong=True)
                    if negative:
                        checks[negative] = rejected
                    if app == 'argocd':
                        responses = []
                        page.on('response', lambda row: responses.append(row) if row.url.split('?')[0].endswith('/api/v1/applications') else None)
                    checks[positive] = login(page, app, target) and rejected
                    if app == 'navidrome' and not request.get('readonly'):
                        page.get_by_role('button', name='Play', exact=False).first.click()
                        page.wait_for_function("document.querySelector('audio') && !document.querySelector('audio').paused && document.querySelector('audio').currentTime > 1")
                        checks['W03-02'] = True
                        page.evaluate("document.querySelector('audio').pause()")
                    elif app == 'grafana':
                        checks['W04-02'] = dashboard(page, target)
                    elif app == 'argocd':
                        page.locator('.applications-list').get_by_text('homepage', exact=True).first.wait_for(state='visible')
                        rows = responses[-1].json()['items'] if responses and responses[-1].status == 200 else []
                        for row in rows:
                            name = row['metadata']['name']
                            sync = row['status']['sync']
                            entry = page.locator('.applications-list').get_by_text(name, exact=True)
                            if entry.count() == 1 and entry.is_visible() and sync.get('revision') and sync.get('status'):
                                applications[name] = [sync['status'], sync['revision']]
                        checks['W06-02'] = checks[positive] and len(applications) == len(rows) > 0
                    elif app == 'phpmyadmin':
                        first = read_database(page, target)
                        checks[positive] = checks[positive] and first
                        if checks[positive]:
                            denied = read_database(page, target, True)
                            if denied is False:
                                checks['W05-02'] = False
                            last = read_database(page, target)
                            checks['W05-02'] = False if False in (denied, last) else denied and last
                    closed = logout(page, app, target)
                    if ended:
                        checks[ended] = closed
                    else:
                        checks[positive] = checks[positive] and closed
                except Exception:
                    if app == 'phpmyadmin':
                        checks['W05-01'] = None if checks['W05-01'] is not False else False
                        continue
                    for key in ids.get(app, ()):
                        if key:
                            checks[key] = False
                finally:
                    context.close()
        finally:
            browser.close()
    return {'status': 'ok', 'checks': checks, 'cleanup': cleanup, 'applications': applications}


if 'payload' in globals():
    try:
        print(json.dumps(run(payload)))
    except Exception:
        print(json.dumps({'status': 'failed', 'cleanup': False}))
        raise SystemExit(1)
