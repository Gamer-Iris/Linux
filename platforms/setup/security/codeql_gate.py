######################################################################################################################################################
# ファイル   : codeql_gate.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開ログへ検出内容を転記せず、CodeQLのSARIFを判定する。"""
import json
import math
from pathlib import Path
import sys


######################################################################################################################################################
# high_count 関数
# 解析に成功した既知の形式だけで重大度を集計する。
######################################################################################################################################################
def high_count(run):
    driver = run['tool']['driver']
    if driver['name'] != 'CodeQL' or any(i['executionSuccessful'] is not True for i in run.get('invocations', [])):
        raise ValueError
    scores = {}
    for component in [driver, *run['tool'].get('extensions', [])]:
        for rule in component.get('rules', []):
            props = rule.get('properties', {})
            value = props.get('security-severity', 10 if 'security' in props.get('tags', []) else 0)
            if isinstance(value, bool) or not isinstance(rule['id'], str) or not rule['id']:
                raise ValueError
            score = float(value)
            if not math.isfinite(score) or not 0 <= score <= 10:
                raise ValueError
            scores[rule['id']] = max(score, scores.get(rule['id'], 0))
    if not scores or not isinstance(run['results'], list):
        raise ValueError
    return sum(scores[result['ruleId']] >= 7 for result in run['results'])


######################################################################################################################################################
# counts 関数
# 不正なファイル・解析の件数と、判定できた高以上の件数を分ける。
######################################################################################################################################################
def counts(folder):
    high = errors = 0
    paths = list(folder.rglob('*.sarif'))
    if not paths:
        return 0, 1
    for path in paths:
        try:
            runs = json.loads(path.read_text(encoding='utf-8'))['runs']
            if not isinstance(runs, list) or not runs:
                raise ValueError
        except Exception:
            errors += 1
            continue
        for run in runs:
            try:
                high += high_count(run)
            except Exception:
                errors += 1
    return high, errors


######################################################################################################################################################
# passes 関数
# 未出力、解析失敗、不明な規則、重大度7以上は通さない。
######################################################################################################################################################
def passes(folder):
    return counts(folder) == (0, 0)


if __name__ == '__main__':
    try:
        high, errors = counts(Path(sys.argv[1]))
    except Exception:
        high, errors = 0, 1
    if high:
        print(f'重大度7以上の検出あり: {high}件')
    if errors:
        print(f'解析の失敗・不明な形式: {errors}件')
    sys.exit(int(bool(high or errors)))
