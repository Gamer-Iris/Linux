######################################################################################################################################################
# ファイル   : weekly_monitor.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""週次の成功日時と公開結果の検査状況を外部から確認する。"""
from datetime import datetime, timezone
import csv
import json
import os
from pathlib import Path
import re
import subprocess
import time
import urllib.parse

from maintenance.schedules import deadline, required_since, BADGE
from network.external_monitor import notify


######################################################################################################################################################
# query 関数
# 実行中のリポジトリから必要なメタデータだけを取得する。
######################################################################################################################################################
def query(path, selector, *, paginate=True):
    options = ['--paginate'] if paginate else []
    result = subprocess.run(['gh', 'api', 'repos/{owner}/{repo}/' + path, *options, '--jq', selector], capture_output=True, check=True, timeout=60)
    return result.stdout.decode().splitlines()


######################################################################################################################################################
# succeeded 関数
# 通常の結果更新や再送の時刻は週次の成功として数えない。
######################################################################################################################################################
def succeeded(now, snapshot=None):
    import yaml
    from confirmation.run import confirmation_weekly_proof as evidence
    start = required_since(now) if snapshot is None else now - 8 * 86400
    since = urllib.parse.quote(datetime.fromtimestamp(start, timezone.utc).isoformat())
    if not query('git/matching-refs/heads/test-result', '.[] | select(.ref == "refs/heads/test-result") | .ref'):
        return False
    rows = query('commits?sha=test-result&per_page=100&since=' + since, '.[] | {sha,commit} | @json')
    for line in rows:
        try:
            row = json.loads(line)
            commit = row['commit']
            proof = evidence.parse(commit['message'])
            if not proof or not start <= proof['at'] <= now or not re.fullmatch('[a-f0-9]{40}', row['sha']):
                continue
            if not all(all(commit[key][name] == value for name, value in evidence.AUTHOR.items()) for key in ('author', 'committer')):
                continue
            target = proof['commit']
            if query('compare/' + target + '...main', '.merge_base_commit.sha', paginate=False) != [target]:
                continue
            body = content('docs/confirmation-test.yml', target)
            raw = content('confirmation-test-result.csv', row['sha'])
            if snapshot is not None:
                if proof['music'] or snapshot[1] != body:
                    continue
                items = yaml.safe_load(body)['items']
                projected = [row for row in evidence.csv_rows(snapshot[0], items) if row[0] in evidence.MUSIC_ITEMS]
                if not projected or projected != [row for row in evidence.csv_rows(raw, items) if row[0] in evidence.MUSIC_ITEMS]:
                    continue
            if evidence.verify(proof, raw, body):
                return True
        except (ValueError, TypeError, KeyError, AttributeError, csv.Error, yaml.YAMLError, OverflowError, OSError, subprocess.SubprocessError):
            continue
    return False


######################################################################################################################################################
# last_sent 関数
# 同じ手順の本番実行が残した通知印だけを使う。
######################################################################################################################################################
def last_sent(kind):
    rows = query('actions/artifacts?name=weekly-' + kind + '&per_page=100', '.artifacts[] | select(.expired == false and .workflow_run.head_branch == "main") | [.created_at,.workflow_run.id] | @json')
    for created, run in sorted(map(json.loads, rows), reverse=True):
        if type(run) is not int:
            continue
        source = query('actions/runs/' + str(run), 'select(.event == "schedule" or .event == "workflow_dispatch") | .path')
        if source == ['.github/workflows/public-health.yml']:
            return datetime.fromisoformat(created.replace('Z', '+00:00')).timestamp()
    return 0


######################################################################################################################################################
# event 関数
# 異常は一日一回までとし、復帰済みの通知を繰り返さない。
######################################################################################################################################################
def event(ok, now, warning, recovery):
    if ok:
        return 'recovery' if warning > recovery else None
    if recovery > warning or now - warning >= 86400:
        return 'warning'
    return None


######################################################################################################################################################
# deliver 関数
# 通知先が受理した結果だけを次の照合に使う。
######################################################################################################################################################
def deliver(now, message, changes):
    notify(os.environ['LINUX_MONITOR_DISCORD'], message)
    (Path(os.environ['RUNNER_TEMP']) / 'weekly-sent').write_text(str(int(now)))
    with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
        for key, value in changes.items():
            print(key + '=' + value, file=output)


######################################################################################################################################################
# main 関数
# 通知成功後に限って次回判定用の印を残す。
######################################################################################################################################################
def main():
    now = time.time()
    badge = os.environ.get('MONITOR_KIND') == 'badge'
    prefix = 'badge-' if badge else ''
    warning = last_sent(prefix + 'warning')
    recovery = last_sent(prefix + 'recovery')
    if badge:
        from bootstrap.automation_gate import decision
        if not decision(os.environ['AUTOMATION_STATE'], now):
            return
        rows = query(BADGE.lstrip('/'), '.workflow_runs[] | .conclusion', paginate=False)
        if not rows or rows[0] not in ('success', 'failure', 'cancelled', 'timed_out', 'action_required', 'startup_failure', 'stale'):
            return
        ok = rows[0] == 'success' and live_badge(now)
        message = '確認試験のbadgeが復帰しました' if ok else '確認試験のbadge更新に失敗しました。公開CSVと実行記録を確認してください'
    else:
        if now < deadline(now) and warning <= recovery:
            return
        ok = succeeded(now)
        message = '週次確認の成功日時を取得できました' if ok else '木曜最終期限までの週次成功記録がありません。保守・見送りの記録を確認してください'
    kind = event(ok, now, warning, recovery)
    if kind:
        deliver(now, message, {'kind': prefix + kind})


######################################################################################################################################################
# content 関数
# 枝の最新状態とは分け、該当commitの内容を直接読む。
######################################################################################################################################################
def content(name, sha):
    path = 'repos/{owner}/{repo}/contents/' + name + '?ref=' + sha
    return subprocess.run(['gh', 'api', path, '-H', 'Accept: application/vnd.github.raw+json'], capture_output=True, check=True, timeout=30).stdout


######################################################################################################################################################
# live_badge 関数
# 直近の実行後に失効した結果も現行の項目書で再確認する。
######################################################################################################################################################
def live_badge(now):
    import yaml
    from confirmation.run.confirmation_badge import check
    from confirmation.run.confirmation_suite import CATALOG
    items = yaml.safe_load(CATALOG.read_bytes())['items']
    try:
        return check(content('confirmation-test-result.csv', 'test-result'), datetime.fromtimestamp(now, timezone.utc), items, CATALOG.read_bytes())
    except (OSError, subprocess.SubprocessError):
        return False


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('週次成功日時またはbadgeの外部確認と通知が未完了です') from None
