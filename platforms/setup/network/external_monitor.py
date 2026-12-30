######################################################################################################################################################
# ファイル   : external_monitor.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""GitHub側で公開Webの応答を調べ、宛先を表示せず異常と復帰を通知する。"""
from pathlib import Path
import sys
import datetime
import hashlib
import re
import uuid
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))


ROOT = Path(__file__).resolve().parents[3]




STATE = (ROOT / 'platforms/kubernetes/apps/cloudflare/monitor/publication-monitor.json')


######################################################################################################################################################
# NoRedirectクラス
# 設定した公開先以外への転送で正常と判定しない。
######################################################################################################################################################
class NoRedirect(urllib.request.HTTPRedirectHandler):
    ##################################################################################################################################################
    # redirect_requestメソッド
    # 転送先へ接続せずHTTPErrorとして呼出し元へ返す。
    ##################################################################################################################################################
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


######################################################################################################################################################
# probe 関数
# HTTPSの証明書と応答を検査し、本文は保存しない。
######################################################################################################################################################
def probe(url):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise ValueError('monitor URL')
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    request = urllib.request.Request(url, headers={'User-Agent': 'Linux-public-health/1'})
    try:
        with opener.open(request, timeout=20) as response:
            response.read(1)
            return response.status == 200
    except urllib.error.HTTPError as error:
        return False
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


######################################################################################################################################################
# expectations 関数
# 未公開・意図した停止を除き、時限終了後は閉鎖失敗を監視する。
######################################################################################################################################################
def expectations(record, now):
    if set(record) != {'mode', 'opened_at', 'close_at'} or record['mode'] not in ('closed', 'open', 'test'):
        raise ValueError('monitor state')
    if record['mode'] == 'closed':
        return None
    opened = datetime.datetime.fromisoformat(record['opened_at']).timestamp()
    if record['mode'] == 'test':
        deadline = datetime.datetime.fromisoformat(record['close_at']).timestamp()
        if now >= deadline + 120:
            return False
    if now < opened + 600:
        return None
    return True


######################################################################################################################################################
# check 関数
# 監視対象を個別に再検査し、応答不足または期限後の応答を失敗とする。
######################################################################################################################################################
def check(record, urls, now=None):
    expected = expectations(record, time.time() if now is None else now)
    if expected is None:
        return []
    if isinstance(urls, dict) and set(urls) == {'homepage', 'bluemap1', 'bluemap2'}:
        urls = [urls[name] for name in ('homepage', 'bluemap1', 'bluemap2')]
    elif not isinstance(urls, list) or len(urls) != 4:
        raise ValueError('monitor targets')
    if len(set(urls)) != len(urls):
        raise ValueError('monitor targets')
    failures = []
    for index, url in enumerate(urls, 1):
        if probe(url) is not expected:
            time.sleep(5)
            if probe(url) is not expected:
                failures.append(index)
    return failures


######################################################################################################################################################
# notify 関数
# Discordへ公開できる名前と監視結果を送信する。
######################################################################################################################################################
def notify(webhook, details, *, receipt=False):
    parsed = urllib.parse.urlsplit(webhook)
    if parsed.scheme != 'https' or parsed.hostname not in ('discord.com', 'discordapp.com') or not parsed.path.startswith('/api/webhooks/') or parsed.query or parsed.fragment or parsed.username:
        raise ValueError('monitor notification')
    if receipt:
        webhook += '?wait=true'
    request = urllib.request.Request(webhook, data=json.dumps({'content': '公開Webの外部監視: ' + details}).encode(), headers={'Content-Type': 'application/json'}, method='POST')
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=20) as response:
        if receipt and (response.status != 200 or not str(json.load(response).get('id', '')).isdigit()):
            raise ValueError('monitor delivery')
        if response.status not in (200, 204):
            raise ValueError('monitor notification response')


######################################################################################################################################################
# write_intent 関数
# 公開操作と同じGit登録へ、秘密を含まない監視の状態を含める。
######################################################################################################################################################
def write_intent(mode, minutes=None):
    if STATE.is_symlink():
        raise ValueError('monitor state link')
    from orchestrate import write_generated
    write_generated({STATE: intent_text(mode, minutes).encode('utf-8')})


######################################################################################################################################################
# intent_text 関数
# 作業ツリーと停止用の登録一覧に共通の監視記録を返す。
######################################################################################################################################################
def intent_text(mode, minutes=None):
    if mode not in ('open', 'closed'):
        raise ValueError('monitor publication mode')
    now = datetime.datetime.now(datetime.timezone.utc)
    record = {'mode': 'test' if minutes is not None and mode == 'open' else mode, 'opened_at': now.isoformat() if mode == 'open' else None, 'close_at': (now + datetime.timedelta(minutes=minutes)).isoformat() if minutes is not None and mode == 'open' else None}
    return json.dumps(record, indent=2) + '\n'


######################################################################################################################################################
# rotate 関数
# 通知先変更時に既存の登録権限で更新し、権限消去後は運用設定に引き継ぐ。
######################################################################################################################################################
def rotate(settings, state):
    from core.automation_runtime import private_write
    if not settings.get('features', {}).get('discord', True):
        return
    rotation = state / 'monitor-rotation.json'
    if not rotation.exists():
        private_write(rotation, '{}')
    if settings['github'].get('token'):
        install(settings, state)
    else:
        print('productionの通知先更新は設定変更後のoperationsで完了します', flush=True)


######################################################################################################################################################
# verify_delivery 関数
# 更新したSecretを利用する実行の送達応答まで確認する。
######################################################################################################################################################
def verify_delivery(settings, rotation, api):
    from core.automation_runtime import private_write
    from security.ssh_keys import SetupError
    token = settings['github']['token']
    workflow = '/repos/' + settings['github']['owner'] + '/Linux/actions/workflows/public-health.yml'
    saved = json.loads(rotation.read_text())
    request = saved.get('request')
    if not request or request[32:] != hashlib.sha256((request[:32] + settings['discord']['url']).encode()).hexdigest():
        nonce = uuid.uuid4().hex
        request = nonce + hashlib.sha256((nonce + settings['discord']['url']).encode()).hexdigest()
        api(workflow + '/dispatches', token, method='POST', data={'ref': 'main', 'inputs': {'delivery': request}})
        private_write(rotation, json.dumps({'request': request}))
    for _ in range(30):
        runs = api(workflow + '/runs?event=workflow_dispatch&branch=main&per_page=100', token)['workflow_runs']
        for run in runs:
            if run['display_title'] == 'Monitor delivery ' + request and run['status'] == 'completed':
                if run['conclusion'] == 'success':
                    return
                private_write(rotation, '{}')
                raise SetupError('productionの通知先に送達できませんでした')
        time.sleep(10)
    raise SetupError('productionの送達確認は未完了です')


######################################################################################################################################################
# delivery 関数
# 新しい通知先と一致した場合だけDiscordの受信番号を確認する。
######################################################################################################################################################
def delivery(request, url):
    if not re.fullmatch('[0-9a-f]{96}', request) or hashlib.sha256((request[:32] + url).encode()).hexdigest() != request[32:]:
        raise ValueError('monitor destination')
    notify(url, '通知先の変更を確認しました', receipt=True)


######################################################################################################################################################
# install 関数
# 構築用tokenを使える間に、有効な宛先と通知先をGitHub Secretへ登録する。
######################################################################################################################################################
def install(settings, state):
    rotation = state / 'monitor-rotation.json'
    if not settings.get('features', {}).get('discord', True):
        return
    from core.automation_runtime import command; from core.automation_runtime import github_api; from core.automation_runtime import private_write
    from network.homepage_public import hostnames as public_hostnames
    import base64
    from network.publication import HTTP_CHECKS
    from maintenance.optional_services import services
    prefix = '/repos/' + settings['github']['owner'] + '/Linux/environments/production/secrets/'
    token = settings['github']['token']
    public = github_api(prefix + 'public-key', token)
    script = '''import base64,json,sys
from nacl.public import PublicKey,SealedBox
data=json.load(sys.stdin)
print(base64.b64encode(SealedBox(PublicKey(base64.b64decode(data['key'],validate=True))).encrypt(data['value'].encode())).decode())
'''
    values = {'LINUX_MONITOR_DISCORD': settings['discord']['url']}
    if not rotation.exists() and settings.get('features', {}).get('cloudflare', True):
        names = services(settings, HTTP_CHECKS)
        urls = ['https://' + public_hostnames()[name] + HTTP_CHECKS[name][0] for name in names]
        if 'navidrome' not in names:
            urls = dict(zip(names, urls, strict=True))
        values['LINUX_PUBLIC_URLS'] = json.dumps(urls)
    for name, value in values.items():
        encrypted = command(['/usr/bin/python3', '-c', script], data=json.dumps({'key': public['key'], 'value': value}).encode()).stdout.decode().strip()
        if len(base64.b64decode(encrypted, validate=True)) != len(value.encode()) + 48:
            raise ValueError('monitor secret encryption')
        github_api(prefix + name, token, method='PUT', data={'encrypted_value': encrypted, 'key_id': public['key_id']})
    if rotation.exists():
        verify_delivery(settings, rotation, github_api)
        rotation.unlink()
    private_write(state / 'external-monitor-ready', 'GitHub scheduled monitor configured\n')


######################################################################################################################################################
# main 関数
# 監視そのものの失敗も、通知を試してから非正常終了にする。
######################################################################################################################################################
def main():
    try:
        if os.environ.get('MONITOR_DELIVERY'):
            delivery(os.environ['MONITOR_DELIVERY'], os.environ['LINUX_MONITOR_DISCORD'])
            return 0
        record = json.loads(STATE.read_text())
        if expectations(record, time.time()) is None:
            print('公開の監視は停止中です')
            return 0
        from network import weekly_monitor as monitor
        now = time.time()
        urls = json.loads(os.environ['LINUX_PUBLIC_URLS'])
        failures = check(record, urls, now)
        changes = {}
        messages = []
        for index, name in enumerate(('Homepage', 'BlueMap 1', 'BlueMap 2', 'Navidrome'), 1):
            if isinstance(urls, dict) and index > len(urls):
                break
            key = 'web' + str(index)
            kind = monitor.event(index not in failures, now, monitor.last_sent(key + '-warning'), monitor.last_sent(key + '-recovery'))
            if kind:
                changes[key] = kind
                messages.append(f'項目 {index}（{name}）' + ('が復帰しました' if kind == 'recovery' else 'が予定した公開状態と違います'))
        if changes:
            monitor.deliver(now, '、'.join(messages), changes)
        if failures:
            print('外部監視で異常を検出しました')
            return 1
        return 0
    except Exception:
        if os.environ.get('MONITOR_DELIVERY'):
            print('変更後の送達確認が未完了です')
            return 1
        message = '監視処理を完了できませんでした'
    try:
        notify(os.environ['LINUX_MONITOR_DISCORD'], message)
    except Exception:
        print('外部監視の通知にも失敗しました')
    print('外部監視で異常を検出しました')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
