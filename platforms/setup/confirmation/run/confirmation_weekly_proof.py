######################################################################################################################################################
# ファイル   : confirmation_weekly_proof.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""週次の観測時刻、対象版、項目書と公開したCSVを一組で照合する。"""
import hashlib
import re
from datetime import datetime, timedelta, timezone

from confirmation.run.confirmation_results import LIMIT, STATES, csv_rows

AUTHOR = {'name': 'Linux confirmation', 'email': 'confirmation@localhost'}
MUSIC = {'K02-03', 'W03-01'}
MUSIC_ITEMS = MUSIC | {'W03-02', 'W07-04', 'K04-03', 'O02-16'}
OPTIONAL = {'O06-01', 'O06-02', 'O07-01'} | MUSIC
PREFIX = 'chore: 確認試験の結果を更新'


######################################################################################################################################################
# digest 関数
# 受け取ったファイルそのものを照合する。
######################################################################################################################################################
def digest(raw):
    return hashlib.sha256(raw).hexdigest()


######################################################################################################################################################
# message 関数
# commit本文を定型の一つの記録に限定する。
######################################################################################################################################################
def message(proof):
    return PREFIX + '\n\nWeekly-Success: {at} {commit} {catalog} {csv}'.format(**proof) + (' music-off' if proof.get('music') is False else '')


######################################################################################################################################################
# parse 関数
# 規定外の形式や複数の宣言を拒否する。
######################################################################################################################################################
def parse(text):
    match = re.fullmatch(re.escape(PREFIX) + r'\n\nWeekly-Success: ([0-9]{10}) ([a-f0-9]{40}) ([a-f0-9]{64}) ([a-f0-9]{64})( music-off)?\n?', text)
    if match:
        stamp, commit, catalog, csv_hash, disabled = match.groups()
        return dict(at=int(stamp), commit=commit, catalog=catalog, csv=csv_hash, music=not disabled)


######################################################################################################################################################
# verify 関数
# その版の項目書から週次対象を再構成し、全行の番号・説明と週次全件の日時と結果を検証する。
######################################################################################################################################################
def verify(proof, raw, body):
    import yaml
    if not raw or len(raw) > LIMIT or digest(body) != proof['catalog'] or digest(raw) != proof['csv']:
        return False
    items = yaml.safe_load(body)['items']
    rows = csv_rows(raw, items)
    if not rows:
        return False
    expected = datetime.fromtimestamp(proof['at'], timezone(timedelta(hours=9))).strftime('%Y/%m/%d %H:%M')
    required = {i['id'] for i in items if i['execution_class'] == '自動（毎週）'}
    if not required:
        return False
    for item, row in zip(items, rows):
        key, _, _, result, stamp, sha = row
        if result not in STATES:
            return False
        if result == '未実施':
            if stamp or sha:
                return False
        elif not re.fullmatch('[a-f0-9]{40}', sha) or not valid_date(stamp):
            return False
        if key in MUSIC_ITEMS:
            if (result == '対象なし') != (proof.get('music', True) is False):
                return False
            if result == '対象なし' and (stamp != expected or sha != proof['commit']):
                return False
        if key in required:
            if stamp != expected or sha != proof['commit'] or not (result == 'OK' or key in OPTIONAL and result == '対象なし'):
                return False
    return True


######################################################################################################################################################
# valid_date 関数
# 日付を日本時間の分表記に限定する。
######################################################################################################################################################
def valid_date(stamp):
    try:
        return datetime.strptime(stamp, '%Y/%m/%d %H:%M').strftime('%Y/%m/%d %H:%M') == stamp
    except ValueError:
        return False


######################################################################################################################################################
# project 関数
# 週次の除外だけを公開用の行に移し、個別の結果と日時は保つ。
######################################################################################################################################################
def project(settings, saved, rows, items):
    from confirmation.run.confirmation_suite import CATALOG
    proof = saved.get('weekly_proof') or {}
    music = settings.get('features', {}).get('smb', True)
    current = set()
    if proof and proof.get('music', True) is music and proof['at'] == saved.get('last_weekly'):
        raw = proof['content'].encode()
        if verify(proof, raw, CATALOG.read_bytes()):
            current = {key for key, _, _, status, _, _ in csv_rows(raw, items) if key in OPTIONAL | MUSIC_ITEMS and status == '対象なし'}
    for row in rows:
        key = row['id']
        old = saved.get('items', {}).get(key, {})
        if key in current and (key in MUSIC_ITEMS or old.get('at', 0) < proof['at']):
            row.update(result='対象なし', at=datetime.fromtimestamp(proof['at'], timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), commit=proof['commit'])
        elif key in MUSIC_ITEMS and (music is not True or old.get('at', 0) <= saved.get('music_disabled_at', 0)):
            row.update(result='未実施', at='', commit='')
