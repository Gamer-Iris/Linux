######################################################################################################################################################
# ファイル   : confirmation_evidence.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import hashlib
import time
from maintenance import control_watch_setup as watch

# 統合時に各処理の採取関数を登録する。手入力の判定を受け取らない。
GROUPS = {
    'pools': ('K06-01', 'K06-03', 'S02-06', 'S08-01', 'S08-02', 'S08-04', 'S08-05', 'S08-06'),
    'endpoint': ('K07-01', 'K07-02', 'K07-03'),
    'controller': ('H07-01', 'H07-03', 'H08-01', 'H08-03', 'H08-04', 'H08-05', 'R07-01', 'R09-01', 'R09-02', 'R09-03'),
    'recovery': ('B09-01', 'B09-02', 'R08-01', 'R08-03', 'R08-04', 'R04-03', 'R04-04')
}
from confirmation.run import confirmation_infrastructure
from functools import partial

READERS = {group: partial(confirmation_infrastructure.observations, permitted=frozenset(numbers)) for group, numbers in GROUPS.items()}
WATCH = ('N05-01', 'N05-02', 'N05-04', 'N05-06')


######################################################################################################################################################
# delivery 関数
# 同一の障害について停止と復帰の送達を照合する。
######################################################################################################################################################
def delivery(row, now):
    alarm = row.get('alarm')
    recovery = row.get('recovery')
    if not alarm or not recovery:
        return None
    return (
        bool(alarm.get('id')) and alarm['id'] == recovery.get('id')
        and all(str(event.get('receipt', '')).isdigit() for event in (alarm, recovery))
        and alarm['receipt'] != recovery['receipt']
        and now - 3600 <= alarm['since'] <= alarm['delivered'] <= recovery['recovered'] <= recovery['delivered'] <= now
    )


######################################################################################################################################################
# installed 関数
# 見張りの通知先を表示せず配布結果を検査する。
######################################################################################################################################################
def installed(settings):
    remote = watch.Remote(settings)
    url = watch.watch.destination(settings['discord']['url']) if settings.get('features', {}).get('discord', True) else ''
    expected = hashlib.sha256(url.encode()).hexdigest()
    script = watch.OWNED + watch.ACTIVE + f"""test ! -L {watch.HOME}/url
test "$(stat -c %u:%a {watch.HOME}/url)" = 0:600
grep -Fxq 'LoadCredential=url:{watch.HOME}/url' {watch.HOME}/{watch.UNIT}
grep -Fxq 'DynamicUser=yes' {watch.HOME}/{watch.UNIT}
pid=$(systemctl show -p MainPID --value {watch.UNIT})
test "$pid" -gt 0
test "$(stat -c %u /proc/$pid)" -gt 0
sha256sum {watch.HOME}/url
"""
    return all(remote.run(name, script, read_only=True, timeout=20).stdout.decode().split()[0] == expected for name in watch.WORKERS)


######################################################################################################################################################
# observations 関数
# 読み取れない記録を成功とせず、担当ごとに分けて返す。
######################################################################################################################################################
def observations(settings, state, numbers):
    result = {}
    for name, group in GROUPS.items():
        selected = set(group).intersection(numbers)
        if selected:
            reader = READERS.get(name)
            rows = reader(settings, state, selected) if reader else {}
            result.update({key: rows.get(key) for key in selected})
    if 'N05-01' in numbers:
        result['N05-01'] = watch_paths(settings)
    if 'N05-02' in numbers:
        result['N05-02'] = watch.healthy(settings)
    if 'N05-06' in numbers:
        result['N05-06'] = installed(settings)
    if 'N05-04' in numbers:
        remote = watch.Remote(settings)
        pairs = []
        intervals = []
        receipts = set()
        now = time.time()
        for name in watch.WORKERS:
            raw = remote.run(name, watch.OWNED + 'cat ' + str(watch.watch.STATE), read_only=True, timeout=20).stdout
            data = watch.watch.decode(raw)
            for route in watch.watch.ROUTES:
                row = data[route]
                pairs.append(delivery(row, now))
                if pairs[-1]:
                    intervals.append((row['alarm']['since'], row['recovery']['recovered']))
                    receipts.update(str(row[key]['receipt']) for key in ('alarm', 'recovery'))
        if False in pairs:
            result['N05-04'] = False
        elif len(intervals) != 4:
            result['N05-04'] = None
        else:
            result['N05-04'] = len(receipts) == 8 and max(begin for begin, _ in intervals) <= min(end for _, end in intervals)
    return result


######################################################################################################################################################
# watch_paths 関数
# 監視元の実効規則を照合し、登録された通知先のTLSと管理機への往復を調べる。
######################################################################################################################################################
def watch_paths(settings):
    from urllib.parse import urlsplit
    from ipaddress import IPv4Address
    from security.node_guard import verify_remote
    remote = watch.Remote(settings)
    host = urlsplit(watch.watch.destination(settings['discord']['url'])).hostname
    target = IPv4Address(remote.hosts['ubuntu-101']['ip'])
    verify_remote(settings)
    script = f'ping -4 -c 1 -W 3 {target} >/dev/null\ncurl -4 -sS --max-time 10 -o /dev/null https://{host}/\n'
    for name in watch.WORKERS:
        remote.run(name, script, timeout=20, read_only=True)
    return True
