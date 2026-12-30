######################################################################################################################################################
# ファイル   : notification_probe.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import datetime
import ipaddress
import json
import math
import re
import time
import urllib.request
import uuid

from security.ssh_keys import SetupError


######################################################################################################################################################
# request 関数
# Alertmanagerの固定したLAN宛先へ、秘密を含まない試験警報を送る。
######################################################################################################################################################
def request(base, path, data=None):
    value = json.dumps(data).encode() if data is not None else None
    query = urllib.request.Request(base + path, data=value, headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(query, timeout=20) as response:
        if response.status != 200 or response.geturl() != base + path:
            raise SetupError('試験警報の応答が不正です')
        body = response.read().decode()
        return body if path == '/metrics' else json.loads(body) if body.strip() else None


######################################################################################################################################################
# counters 関数
# Discord向けの試行数・失敗数と、計測プロセスの同一性を取り出す。
######################################################################################################################################################
def counters(text):
    names = ('alertmanager_notifications_total', 'alertmanager_notifications_failed_total', 'alertmanager_notification_requests_failed_total', 'alertmanager_notification_latency_seconds_count')
    values = {name: [] for name in names}
    started = None
    for line in text.splitlines():
        if line.startswith('process_start_time_seconds '):
            started = float(line.split()[1])
        match = re.fullmatch(r'([a-z_]+)\{([^}]+)\}\s+([0-9.eE+-]+)(?:\s+\d+)?', line)
        if match and match[1] in values and re.search(r'(?:^|,)integration="discord"(?:,|$)', match[2]):
            values[match[1]].append(float(match[3]))
    if values['alertmanager_notifications_total'] and sum(values['alertmanager_notifications_total']) == 0 and not values['alertmanager_notification_latency_seconds_count']:
        values['alertmanager_notification_latency_seconds_count'] = [0.0]
    if started is None or not math.isfinite(started) or any(not rows or any(not math.isfinite(value) or value < 0 for value in rows) for rows in values.values()):
        raise SetupError('通知の計測値が不足しています')
    return dict(started=started, **{key: sum(rows) for key, rows in values.items()})


######################################################################################################################################################
# own_alerts 関数
# 同時に別のDiscord警報があれば、試験通知の成功と混同せず停止する。
######################################################################################################################################################
def own_alerts(alerts, identifier):
    found = False
    for alert in alerts:
        discord = any('discord' in receiver.get('name', '') for receiver in alert.get('receivers', []))
        if not discord:
            continue
        if alert.get('labels', {}).get('alertname') != identifier:
            raise SetupError('別の通知があるため、試験通知だけの結果を判定できません')
        if alert.get('status', {}).get('state') != 'active':
            raise SetupError('試験通知が抑止されています')
        found = True
    return found


######################################################################################################################################################
# probe 関数
# 試験警報の配送試行と失敗0件を照合し、最後にその警報だけを解決する。
######################################################################################################################################################
def probe(settings):
    address = str(ipaddress.IPv4Address(settings['network']['service_ips']['alertmanager']))
    base = 'http://' + address + ':9093'
    identifier = 'test-linux-' + uuid.uuid4().hex
    path = '/api/v2/alerts'
    own_alerts(request(base, path), identifier)
    before = counters(request(base, '/metrics'))
    now = datetime.datetime.now(datetime.timezone.utc)
    alert = {'labels': {'alertname': identifier, 'namespace': 'monitoring', 'severity': 'critical'}, 'annotations': {'summary': '確認試験の通知', 'description': '自動確認用の一時警報'}, 'startsAt': now.isoformat(), 'endsAt': (now + datetime.timedelta(minutes=10)).isoformat()}
    try:
        request(base, path, [alert])
        deadline = time.monotonic() + 420
        while time.monotonic() < deadline:
            routed = own_alerts(request(base, path), identifier)
            after = counters(request(base, '/metrics'))
            if after['started'] != before['started'] or any(after[key] < value for key, value in before.items()):
                raise SetupError('通知の計測値が試験中にリセットされました')
            if any(after[key] != before[key] for key in ('alertmanager_notifications_failed_total', 'alertmanager_notification_requests_failed_total')):
                raise SetupError('試験中に通知の送信失敗がありました')
            if routed and all(after[key] > before[key] for key in ('alertmanager_notifications_total', 'alertmanager_notification_latency_seconds_count')):
                return {'status': 'ok', 'test_alert': identifier, 'delivery_failures': 0, 'discord_display': 'not-observed'}
            time.sleep(3)
        raise SetupError('試験通知の送信完了を確認できませんでした')
    finally:
        alert['endsAt'] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        request(base, path, [alert])
        for _ in range(10):
            alerts = request(base, path)
            if isinstance(alerts, list) and all(item['labels']['alertname'] != identifier for item in alerts):
                break
            time.sleep(1)
        else:
            raise SetupError('試験警報の解消を確認できません')
