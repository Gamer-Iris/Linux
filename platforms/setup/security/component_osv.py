######################################################################################################################################################
# ファイル   : component_osv.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開部品名と版を照会し、一部の失敗を他の結果から分離する。"""
from concurrent.futures import ThreadPoolExecutor
import json
import re
import time
import urllib.request


######################################################################################################################################################
# request 関数
# 一時的な障害だけ再試行し、応答本文はログに出さない。
######################################################################################################################################################
def request(path, body=None):
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request('https://api.osv.dev/v1/' + path, data, {'Content-Type': 'application/json'})
    for delay in (1, 3, 0):
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                return json.load(response)
        except (OSError, ValueError) as exc:
            if not delay or getattr(exc, 'code', None) in (400, 404):
                raise
            time.sleep(delay)


######################################################################################################################################################
# batch 関数
# ページが残った部品だけを再照会する。
######################################################################################################################################################
def batch(rows, fetch=request):
    hits = {row: set() for row in rows}
    todo = {row: None for row in rows}
    for _ in range(50):
        queries = []
        for (eco, name, version), token in todo.items():
            query = dict(package=dict(ecosystem=eco, name=name), version=version)
            if token:
                query['page_token'] = token
            queries.append(query)
        results = fetch('querybatch', dict(queries=queries))['results']
        if len(results) != len(todo):
            raise ValueError('missing response')
        more = {}
        for row, result in zip(todo, results):
            if not isinstance(result, dict) or 'error' in result:
                raise ValueError('invalid response')
            for entry in result.get('vulns', []):
                if not re.fullmatch(r'[A-Za-z0-9_.:+-]+', entry['id']):
                    raise ValueError('id')
                hits[row].add(entry['id'])
            if result.get('next_page_token'):
                more[row] = result['next_page_token']
        if not more:
            return hits
        todo = more
    raise ValueError('pagination')


######################################################################################################################################################
# lookup 関数
# 不正な座標を分離し、他の照会を続ける。
######################################################################################################################################################
def lookup(rows, errors, fetch=request):
    try:
        return batch(rows, fetch)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        if len(rows) > 1 and getattr(exc, 'code', None) == 400:
            split = len(rows) // 2
            return lookup(rows[:split], errors, fetch) | lookup(rows[split:], errors, fetch)
        errors.extend('OSV ' + ' '.join(row) for row in rows)
        return {}


######################################################################################################################################################
# query 関数
# 詳細の欠落を「一致なし」にしない。
######################################################################################################################################################
def query(rows, errors, fetch=request):
    rows = sorted(set(rows))
    hits, details = {}, {}
    for start in range(0, len(rows), 200):
        hits.update(lookup(rows[start:start + 200], errors, fetch))
    targets = {}
    for (eco, name, _), keys in hits.items():
        for key in keys:
            targets.setdefault(key, set()).add((eco, name))

    ##################################################################################################################################################
    # detail 関数
    # 同一告知の本文は一度だけ取得する。
    ##################################################################################################################################################
    def detail(key):
        try:
            value = fetch('vulns/' + key)
            if value['id'] != key:
                raise ValueError('id')
            # OS の告知には全系列の版一覧がある。照会した系列の判定材料だけを残す。
            result = {k: value[k] for k in ('id', 'published', 'withdrawn', 'severity', 'database_specific') if k in value}
            result['affected'] = [
                {k: item[k] for k in ('package', 'ranges', 'ecosystem_specific') if k in item}
                for item in value.get('affected', [])
                if (item.get('package', {}).get('ecosystem'), item.get('package', {}).get('name')) in targets[key]
            ]
            return key, result
        except (OSError, KeyError, TypeError, ValueError):
            errors.append('OSV ' + key)
            return key, {}

    with ThreadPoolExecutor(6) as pool:
        details.update(pool.map(detail, sorted(targets)))
    return hits, details
