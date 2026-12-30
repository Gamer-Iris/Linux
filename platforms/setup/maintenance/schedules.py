######################################################################################################################################################
# ファイル   : schedules.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""定期処理の時刻と相互監視を共有する。"""
import json
import time
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
SLOTS = ((8, 35), (10, 10), (12, 20))
LIMIT = 95
BADGE = '/actions/workflows/confirmation-production.yml/runs?branch=main&status=completed&per_page=1'
WEEKLY_CALENDAR = '\nOnCalendar='.join(f'Thu *-*-* {h:02}:{m:02}:00 Asia/Tokyo' for h, m in SLOTS)
JOBS = (
    ('backup-daily', 'backup --scheduled', 'Mon..Sat *-*-* 04:00:00 Asia/Tokyo'),
    ('backup-minecraft', 'backup-minecraft --scheduled', '*-*-* 02,08,14,20:00:00 Asia/Tokyo'),
    ('backup-weekly', 'backup --full --scheduled', 'Sun *-*-* 04:00:00 Asia/Tokyo'),
    ('restore-monthly', 'restore-monthly --scheduled', '*-*-01 05:00:00 Asia/Tokyo'),
    ('operations-update', 'update --scheduled', 'Tue *-*-* 01:00:00 Asia/Tokyo'),
    ('confirmation', 'confirmation-weekly --scheduled', WEEKLY_CALENDAR),
    ('operations-health', 'health --scheduled', '*-*-* 00,06,12,18:00:00 Asia/Tokyo')
)


######################################################################################################################################################
# slots 関数
# 木曜の各回を日本時間で求め、週の境界を統一する。
######################################################################################################################################################
def slots(now):
    local = datetime.fromtimestamp(now, JST)
    day = local + timedelta(days=3 - local.weekday())
    return tuple(day.replace(hour=h, minute=m, second=0, microsecond=0).timestamp() for h, m in SLOTS)


######################################################################################################################################################
# due 関数
# 起動時の遅れによる予定外の試験を防ぐため定刻の分だけに限る。
######################################################################################################################################################
def due(now):
    return any(start <= now < start + 60 for start in slots(now))


######################################################################################################################################################
# deadline 関数
# 最終回の終了を欠測判定の起点にする。
######################################################################################################################################################
def deadline(now):
    return slots(now)[-1] + LIMIT * 60


######################################################################################################################################################
# same_week 関数
# 手動確認を含め同じ日本時間の週での成功を照合する。
######################################################################################################################################################
def same_week(stamp, now):
    if not isinstance(stamp, (float, int)) or not 0 < stamp <= now:
        return False
    return slots(stamp) == slots(now)


######################################################################################################################################################
# observe 関数
# 別の排他で動く相手の最終完了を調べ、送達済みの警告だけ抑止する。
######################################################################################################################################################
def observe(settings, state, peer):
    from core.automation_runtime import private_write
    from maintenance.health_operations import security_notify
    now = time.time()
    path = state / (peer + '-alert.json')
    ready = state / 'operations-ready'
    if not ready.is_file():
        return
    last = state / (peer + '-scheduled.json')
    try:
        stamp = json.loads(last.read_text())['at'] if last.exists() else ready.stat().st_mtime
        missing = not 0 <= now - stamp <= 7 * 3600
    except (ValueError, TypeError, KeyError, OSError):
        missing = True
    try:
        sent = json.loads(path.read_text())['at'] if path.exists() else None
        if missing and sent is not None and 0 <= now - sent < 86400:
            return
    except (ValueError, TypeError, KeyError, OSError):
        sent = 0
    if not missing and sent is None:
        return
    try:
        if not settings.get('features', {}).get('discord', True):
            raise ValueError()
        security_notify(settings, peer, 'WARNING' if missing else 'END', '最後の定期処理完了から7時間を超えました' if missing else '定期処理が復帰しました')
        if missing:
            private_write(path, json.dumps({'at': now}))
        else:
            path.unlink(missing_ok=True)
    except Exception:
        print('定期処理の監視通知が未完了です', flush=True)


######################################################################################################################################################
# completed 関数
# 正常終了した定期実行の時刻だけを残す。
######################################################################################################################################################
def completed(state, name):
    from core.automation_runtime import private_write
    private_write(state / (name + '-scheduled.json'), json.dumps({'at': time.time()}))


######################################################################################################################################################
# inspect_units 関数
# 実効タイマーと次回起動、見張りの所有と稼働を機器別に照合する。
######################################################################################################################################################
def inspect_units(settings, state):
    from maintenance.control_watch_setup import ACTIVE, OWNED, WORKERS, Remote
    remote = Remote(settings)
    expected = {label: calendar for label, _, calendar in JOBS}
    expected.update({'ssh-logins': 'OnUnitActiveSec=5min', 'bedrock-address': 'OnUnitInactiveSec=5min'})
    if (state / 'production-published.json').is_file():
        expected['game-recovery'] = 'OnUnitInactiveSec=30s'
    results = {}
    for label, calendar in expected.items():
        unit = 'linux-' + label + '.timer'
        next_time = 'NextElapseUSecMonotonic' if calendar.startswith('On') else 'NextElapseUSecRealtime'
        script = f'set -eu\nsystemctl is-enabled --quiet {unit}\nsystemctl is-active --quiet {unit}\nsystemctl show -p {next_time} --value {unit}\nsystemctl cat {unit}\n'
        try:
            first, *lines = remote.run('ubuntu-101', script, read_only=True, timeout=15).stdout.decode().splitlines()
            actual = [line.strip() for line in lines if line.strip().startswith(('OnCalendar=', 'OnBootSec=', 'OnUnitActiveSec=', 'OnUnitInactiveSec=', 'OnActiveSec='))]
            wanted = ['OnBootSec=' + calendar.split('=')[1], calendar] if calendar.startswith('On') else ('OnCalendar=' + calendar).splitlines()
            results[label] = first.strip() not in ('', '0', '0s', 'n/a', 'infinity') and actual == wanted
        except Exception:
            results[label] = False
    for worker in WORKERS:
        try:
            remote.run(worker, 'set -eu\n' + OWNED + ACTIVE, read_only=True, timeout=15)
            results[worker] = True
        except Exception:
            results[worker] = False
    return results


######################################################################################################################################################
# required_since 関数
# 直近で全ての再試行期限が過ぎた週の初日を求める。
######################################################################################################################################################
def required_since(now):
    end = deadline(now)
    week = now if now >= end else now - 7 * 86400
    local = datetime.fromtimestamp(week, JST)
    return (local - timedelta(days=local.weekday())).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
