######################################################################################################################################################
# ファイル   : control_watch.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

# [環境設定エリア]
######################################################################################################################################################
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import uuid

# [定数定義エリア]
HOME = Path('/etc/linux-control-watch')
STATE = Path('/var/lib/linux-control-watch/status.json')
ROUTES = ('ping', 'readyz')
REASONS = ('無応答', 'TLS異常', '名前解決失敗', '認証拒否', '準備未完了')
WINDOW = 900
JST = timezone(timedelta(hours=9))

# [処理内容エリア]


######################################################################################################################################################
# destination 関数
# 通知先を標準のWebhookだけに限る。
######################################################################################################################################################
def destination(url):
    if not re.fullmatch(r'https://(?:discord\.com|discordapp\.com)/api/webhooks/[0-9]+/(?!\.{1,2}$)[A-Za-z0-9._-]+', url):
        raise ValueError('通知先が不正です')
    return url


######################################################################################################################################################
# probe 関数
# 経路ごとの制限時間を守り、応答本文を記録しない。
######################################################################################################################################################
def probe(route, ip):
    if route == 'ping':
        args = ['/usr/bin/ping', '-4', '-n', '-c', '1', '-W', '5', ip]
    else:
        args = [
            '/usr/bin/curl', '-q', '-4', '--noproxy', '*', '--max-time', '5', '--silent',
            '--cacert', str(HOME / 'ca.crt'), '--capath', str(HOME / 'empty'),
            '-o', '/dev/null', '-w', '%{http_code}', f'https://{ip}:6443/readyz'
        ]
    try:
        result = subprocess.run(args, capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return '無応答'
    if route == 'ping':
        return '無応答' if result.returncode else ''
    if result.returncode:
        if result.returncode in (35, 51, 58, 60, 77, 90):
            return 'TLS異常'
        return '名前解決失敗' if result.returncode == 6 else '無応答'
    if result.stdout in (b'401', b'403'):
        return '認証拒否'
    return '' if result.stdout == b'200' else '準備未完了'


######################################################################################################################################################
# controller_plan 関数
# 保守の印を読めない時は抑止しない。期限後も解除までは警告対象とする。
######################################################################################################################################################
def controller_plan(now):
    path = Path('/var/lib/linux-recovery/maintenance')
    try:
        if path.is_symlink() or path.stat().st_uid != 0 or path.stat().st_mode & 0o022:
            return None
        plan = json.loads(path.read_bytes())
        start, end = plan['start'], plan['end']
        if plan['target'] == 'ubuntu-101' and re.fullmatch('[a-f0-9]{32}', plan['id']) and type(start) is int and type(end) is int and start <= now and end == start + WINDOW:
            return plan
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return None


######################################################################################################################################################
# held 関数
# 疎通が正常でも解除忘れを通知し、送達を確認するまで再試行する。
######################################################################################################################################################
def held(data, now, enabled):
    plan = controller_plan(now)
    if not plan:
        return False
    if now < plan['end']:
        return True
    if enabled and data.get('expired') != plan['id'] and now >= data.get('next_notice', 0):
        try:
            result = subprocess.run(
                [sys.executable, '-Es', __file__, 'send'], input='管理機の保守が15分を超えました。保守の終了と解除を確認してください。'.encode(),
                capture_output=True, timeout=10, check=True
            )
            if result.stdout.strip().isdigit():
                data['expired'] = plan['id']
        except (OSError, subprocess.SubprocessError):
            pass
        data['next_notice'] = now + 60
        save(data)
    return False


######################################################################################################################################################
# maintenance 関数
# 受け取れない予定や期限を超えた予定では通知を止めない。
######################################################################################################################################################
def maintenance(now):
    try:
        plan = json.loads((HOME / 'maintenance').read_bytes())
        start, end = plan['start'], plan['end']
        return (
            plan['target'] == 'ubuntu-101' and bool(re.fullmatch('[a-f0-9]{32}', plan['id']))
            and type(start) is int and type(end) is int and start <= now < end <= start + WINDOW
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


######################################################################################################################################################
# observe 関数
# 短い回復では同じ障害として扱い、送達待ちにも復帰を残す。
######################################################################################################################################################
def observe(row, reason, now, standby):
    row.update(checked=now, reason=reason)
    if reason:
        row['good'] = 0
        if not row.get('bad'):
            row['first'] = now
        row['bad'] = row.get('bad', 0) + 1
        if row['bad'] == 3 and not row.get('active'):
            row['active'] = dict(id=uuid.uuid4().hex, since=row['first'], detected=now, queued=False)
        active = row.get('active')
        if active:
            active.update(reason=reason, ready=not standby or now - active['detected'] >= 60)
    else:
        row['bad'] = 0
        row['good'] = row.get('good', 0) + 1
        if row['good'] >= 2 and row.get('active'):
            event = row.pop('active')
            event['recovered'] = now
            row['last'] = event
            if event['queued']:
                row['queue'].append(dict(event))


######################################################################################################################################################
# enqueue 関数
# 期限を過ぎた障害を次の定時検査まで待たせない。
######################################################################################################################################################
def enqueue(row, muted):
    event = row.get('active')
    alarm = row.get('alarm', {})
    if event and alarm.get('id') == event['id'] and row['checked'] - alarm['delivered'] >= 86400 and not row.get('queue'):
        event['queued'] = False
    if muted or not event or not event['ready'] or event['queued'] or not row['reason']:
        return False
    row.setdefault('queue', []).append(dict(event))
    event['queued'] = True
    return True


######################################################################################################################################################
# message 関数
# 接続先や応答を含めず、異常の始まりと参照する見出しを示す。
######################################################################################################################################################
def message(route, event):
    name = '管理機の疎通' if route == 'ping' else 'Kubernetes API'
    status = '復帰' if 'recovered' in event else event['reason']
    since = datetime.fromtimestamp(event['since'], JST).strftime('%m月%d日 %H:%M')
    return f'{name} {status}（{since}から） 運用手順「管理機の応答がないとき」'


######################################################################################################################################################
# send 関数
# 通知先を子プロセス内で読み、失敗の種類だけを返す。
######################################################################################################################################################
def send():
    import appNotice
    import requests
    import urllib3.util.connection
    urllib3.util.connection.HAS_IPV6 = False
    try:
        url = destination((Path(os.environ['CREDENTIALS_DIRECTORY']) / 'url').read_text().strip())
        with requests.Session() as client:
            client.trust_env = False
            return str(appNotice.post(url, sys.stdin.buffer.read().decode(), True, client=client, timeout=5))
    except requests.exceptions.SSLError:
        return 'TLS異常'
    except requests.exceptions.ConnectionError as error:
        cause = error
        while cause:
            if isinstance(cause, socket.gaierror):
                return '名前解決失敗'
            cause = cause.__cause__ or cause.__context__
        return '無応答'
    except Exception:
        return '送達未確認'


######################################################################################################################################################
# deliver 関数
# 名前解決や送信の停止に上限を設け、未送達なら順序を保って再試行する。
######################################################################################################################################################
def deliver(route, row, now):
    event = row['queue'][0]
    try:
        reply = subprocess.run(
            [sys.executable, '-Es', __file__, 'send'], input=message(route, event).encode(),
            capture_output=True, timeout=10, check=True
        ).stdout.decode().strip()
    except (OSError, ValueError, subprocess.SubprocessError):
        reply = '無応答'
    if not reply.isdigit():
        row['failure'] = reply if reply in ('無応答', '名前解決失敗', 'TLS異常') else '送達未確認'
        row['retry'] = now + 60
        return
    row.pop('failure', None)
    row.pop('retry', None)
    kind = 'recovery' if 'recovered' in event else 'alarm'
    row[kind] = dict(row['queue'].pop(0), receipt=reply, delivered=now)


######################################################################################################################################################
# save 関数
# 送信前と受領後に記録を丸ごと置き換える。
######################################################################################################################################################
def save(data):
    temporary = STATE.with_suffix('.new')
    with temporary.open('w') as stream:
        json.dump(data, stream)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(STATE)


######################################################################################################################################################
# timestamp 関数
# 通知の日時に使える範囲に限る。
######################################################################################################################################################
def timestamp(value):
    if type(value) is not int or value < 0:
        return False
    try:
        datetime.fromtimestamp(value, JST)
        return True
    except (OverflowError, OSError, ValueError):
        return False


######################################################################################################################################################
# check_event 関数
# 送信待ちと送達済みの障害に、再開時に必要な情報があるか調べる。
######################################################################################################################################################
def check_event(event, key):
    if not isinstance(event, dict) or not re.fullmatch('[a-f0-9]{32}', event['id']):
        raise ValueError
    if not timestamp(event['since']) or not timestamp(event['detected']) or event['reason'] not in REASONS:
        raise ValueError
    if type(event['ready']) is not bool or type(event['queued']) is not bool:
        raise ValueError
    if (key in ('last', 'recovery') or 'recovered' in event) and not timestamp(event['recovered']):
        raise ValueError
    if key in ('alarm', 'recovery') and (not timestamp(event['delivered']) or not str(event['receipt']).isdigit()):
        raise ValueError


######################################################################################################################################################
# decode 関数
# 再開に必要な回数、時刻、障害と送達待ちの記録を照合する。
######################################################################################################################################################
def decode(raw):
    data = json.loads(raw)
    if not isinstance(data, dict) or not timestamp(data.get('reset', 0)):
        raise ValueError
    if not timestamp(data.get('next_notice', 0)) or not re.fullmatch('[a-f0-9]{32}', data.get('expired', '0' * 32)):
        raise ValueError
    for route in ROUTES:
        row = data[route]
        if not isinstance(row, dict) or not timestamp(row['checked']) or row['reason'] not in REASONS + ('',):
            raise ValueError
        if any(type(row[key]) is not int or row[key] < 0 for key in ('good', 'bad')):
            raise ValueError
        if bool(row['reason']) != bool(row['bad']) or bool(row['good']) == bool(row['bad']):
            raise ValueError
        if (row['bad'] and not timestamp(row['first'])) or (row['bad'] >= 3 and 'active' not in row):
            raise ValueError
        queue = row.get('queue', [])
        if not isinstance(queue, list) or not timestamp(row.get('retry', 0)):
            raise ValueError
        for event in queue:
            check_event(event, 'queue')
        for key in ('active', 'last', 'alarm', 'recovery'):
            if key in row:
                check_event(row[key], key)
        if row.get('active', {}).get('queued') and 'queue' not in row:
            raise ValueError
    return data


######################################################################################################################################################
# load 関数
# 破損した記録を一世代だけ残し、両経路の検査をやり直す。
######################################################################################################################################################
def load():
    broken = STATE.with_suffix('.broken')
    try:
        return decode(STATE.read_bytes())
    except FileNotFoundError:
        if not broken.exists():
            return {route: {} for route in ROUTES}
    except (ValueError, KeyError, TypeError, RecursionError):
        STATE.replace(broken)
    print('見張りの検査記録が破損したため退避し、検査を再開します', file=sys.stderr, flush=True)
    return dict(ping={}, readyz={}, reset=int(time.time()))


######################################################################################################################################################
# watch 関数
# 両経路を同時に調べ、再起動後も各経路の未送達分を引き継ぐ。
######################################################################################################################################################
def watch():
    ip = str(ipaddress.IPv4Address(sys.argv[1]))
    worker = socket.gethostname().split('.')[0]
    if worker not in ('ubuntu-201', 'ubuntu-301'):
        raise ValueError('対象外の機器です')
    data = load()
    enabled = '--offline' not in sys.argv
    try:
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    except OSError:
        boot = None
    previous = data['ping'].get('checked', 0)
    next_check = time.monotonic() + max(0, min(60, previous + 60 - time.time()))
    with ThreadPoolExecutor(max_workers=2) as pool:
        while True:
            now = int(time.time())
            if time.monotonic() >= next_check:
                next_check = time.monotonic() + 60
                checks = {route: pool.submit(probe, route, ip) for route in ROUTES}
                for route, check in checks.items():
                    observe(data[route], check.result(), now, worker == 'ubuntu-301')
                history = data.setdefault('history', [])
                history.append(dict(at=now, boot=boot, muted=not enabled or maintenance(now), failures=[key for key in ROUTES if data[key]['reason']]))
                data['history'] = history[-60:]
                save(data)
            muted = held(data, now, enabled) or not enabled or maintenance(time.time())
            for route in ROUTES:
                row = data[route]
                if enqueue(row, muted):
                    save(data)
                if enabled and row.get('queue') and now >= row.get('retry', 0):
                    deliver(route, row, now)
                    save(data)
            time.sleep(max(0, min(1, next_check - time.monotonic())))


if __name__ == '__main__':
    if sys.argv[1:] == ['send']:
        print(send())
    else:
        watch()
