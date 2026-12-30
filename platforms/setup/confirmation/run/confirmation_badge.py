######################################################################################################################################################
# ファイル   : confirmation_badge.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""管理VMの試験とは独立して、公開CSVの欠測と期限超過を検出する。"""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from bootstrap.automation_gate import decision
from confirmation.run.confirmation_results import csv_rows


######################################################################################################################################################
# check 関数
# 古い成功を持ち越さない。
######################################################################################################################################################
def check(content, now, items, body=None):
    from confirmation.run.confirmation_weekly_proof import MUSIC_ITEMS
    from network.weekly_monitor import succeeded
    rows = csv_rows(content, items)
    if not rows:
        return False
    required = {'S07-01', 'S07-02', 'S07-03'} | {item['id'] for item in items if item.get('execution_class') == '自動（毎週）'}
    weekly = set()
    disabled = {key for key, _, _, status, _, _ in rows if key in MUSIC_ITEMS and status == '対象なし'}
    if disabled and (disabled != MUSIC_ITEMS or not body or not succeeded(now.timestamp(), (content, body))):
        return False
    for key, _, _, status, stamp, sha in rows:
        if status not in ('OK', '未確認', '未実施', '対象なし'):
            return False
        if status == '未確認':
            return False
        if key in required:
            try:
                date = datetime.strptime(stamp, '%Y/%m/%d %H:%M').replace(tzinfo=timezone(timedelta(hours=9)))
            except ValueError:
                return False
            allowed = status == 'OK' or status == '対象なし' and key in (disabled | {'O06-01', 'O06-02', 'O07-01'})
            if not allowed or not re.fullmatch('[0-9a-f]{40}', sha) or not timedelta() <= now - date <= timedelta(days=8):
                return False
            weekly.add(key)
    return weekly == required


######################################################################################################################################################
# main 関数
# 値やCSVをログに出さない。
######################################################################################################################################################
def main():
    if not decision(os.environ['AUTOMATION_STATE'], time.time()):
        print('解体中のため見送り')
        return
    result = subprocess.run(['gh', 'api', 'repos/{owner}/{repo}/contents/confirmation-test-result.csv?ref=test-result', '-H', 'Accept: application/vnd.github.raw+json'], capture_output=True, timeout=30)
    items = yaml.safe_load(Path('docs/confirmation-test.yml').read_text(encoding='utf-8'))['items']
    if result.returncode or not check(result.stdout, datetime.now(timezone(timedelta(hours=9))), items, Path('docs/confirmation-test.yml').read_bytes()):
        raise ValueError()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        sys.exit('確認試験の公開結果を確認してください')
