######################################################################################################################################################
# ファイル   : security_review.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公式告知を照合した担当者が、修正版公開日と対応状況だけを記録する。"""
from pathlib import Path
import sys
import argparse
import datetime
import json
import re
import time

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

from core.automation_runtime import load_settings; from core.automation_runtime import private_write; from core.automation_runtime import require_controller
from security.security_health import DEADLINES
from security.ssh_keys import SetupError


######################################################################################################################################################
# record 関数
# 再登録で修正期限を後ろへ延ばさず、告知と期限付き例外を非公開で保存する。
######################################################################################################################################################
def record(state, advisory, severity, published_on, resolved=False, reason=None, until=None):
    if reason is not None or until is not None:
        if resolved or not reason or not reason.strip() or not until or len(reason) > 240:
            raise SetupError('例外の理由と期限が必要です')
        expires = datetime.datetime.combine(datetime.date.fromisoformat(until), datetime.time(), tzinfo=datetime.timezone.utc)
        if expires.timestamp() <= time.time():
            raise SetupError('例外の期限は将来のUTC日付で指定してください')
    if not re.fullmatch(r'(?:CVE-[0-9]{4}-[0-9]{4,}|GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4})', advisory) or severity not in DEADLINES:
        raise SetupError('公式の告知IDと重大度を指定してください')
    day = datetime.date.fromisoformat(published_on)
    if day.isoformat() != published_on or day > datetime.datetime.now(datetime.timezone.utc).date():
        raise SetupError('修正版の公開日が正しくありません')
    first = datetime.datetime.combine(day, datetime.time(), tzinfo=datetime.timezone.utc).timestamp()
    path = state / 'security-findings.json'
    if path.is_symlink():
        raise SetupError('公式告知の記録先がsymlinkです')
    values = json.loads(path.read_text()) if path.exists() else {}
    key = advisory.lower()
    previous = values.get(key)
    if previous:
        first = min(first, previous['published_at'])
    values[key] = {'severity': severity, 'published_at': first, 'resolved_at': time.time() if resolved else None}
    if reason:
        values[key].update(reason=reason.strip(), expires=expires.timestamp())
    private_write(path, json.dumps(values, sort_keys=True))


######################################################################################################################################################
# main 関数
# 管理VMの共通lock内で、照合済み告知の期限を登録する。
######################################################################################################################################################
def main():
    import fcntl
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--advisory', required=True)
    parser.add_argument('--severity', choices=sorted(DEADLINES), required=True)
    parser.add_argument('--published-on', required=True)
    parser.add_argument('--resolved', action='store_true')
    parser.add_argument('--until')
    parser.add_argument('--reason')
    args = parser.parse_args()
    settings = load_settings(Path(__file__).resolve().parents[2] / 'settings/settings_secret.yml')
    require_controller(settings)
    state = Path.home() / '.local/state/linux-setup'
    with (state / 'running.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        record(state, args.advisory, args.severity, args.published_on, args.resolved, args.reason, args.until)
    print('告知の修正期限と対応状況を記録しました。healthで通知を確認してください', flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('公式告知の記録を完了できませんでした')
