######################################################################################################################################################
# ファイル   : component_notice.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""main の同じ照合処理が残した結果と比べ、通知後に既読を更新する。"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import urllib.request
import zipfile


######################################################################################################################################################
# github 関数
# 匿名の転送先へ GitHub の認可を引き継がない。
######################################################################################################################################################
def github(path):
    repo = os.environ['GITHUB_REPOSITORY']
    req = urllib.request.Request('https://api.github.com/repos/' + repo + '/actions/' + path)
    req.add_unredirected_header('Authorization', 'Bearer ' + os.environ['GITHUB_TOKEN'])
    with urllib.request.urlopen(req, timeout=30) as response:
        if path.endswith('/zip'):
            return response.read(33554432)
        return json.load(response)


######################################################################################################################################################
# previous 関数
# PR 由来の同名 artifact は取得しない。
######################################################################################################################################################
def previous():
    runs = github('workflows/component-audit.yml/runs?branch=main&event=schedule&per_page=30')['workflow_runs']
    for run in runs:
        if str(run['id']) == os.environ['GITHUB_RUN_ID'] or run['head_branch'] != 'main' or run['event'] != 'schedule':
            continue
        for item in github('runs/' + str(run['id']) + '/artifacts')['artifacts']:
            if item['name'] == 'component-audit' and not item['expired']:
                raw = github('artifacts/' + str(item['id']) + '/zip')
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    if 'state.json' not in archive.namelist():
                        continue
                    if archive.getinfo('state.json').file_size > 16777216:
                        raise ValueError('state')
                    return json.loads(archive.read('state.json'))
    return {}


######################################################################################################################################################
# changes 関数
# 通知の識別子に有効期限を含めず、期限切れは再通知する。
######################################################################################################################################################
def changes(result, old):
    seen = set(old.get('seen', []))
    fixes = set(old.get('fixes', []))
    new, active, candidates, muted = [], set(), set(), set()
    for row in result['findings']:
        key = hashlib.sha256(json.dumps([row[k] for k in ('id', 'ecosystem', 'name', 'version')]).encode()).hexdigest()
        if row['suppressed']:
            muted.add(key)
            continue
        active.add(key)
        if key not in seen:
            new.append(row)
        if row['fixed']:
            candidates.add(key + ':' + hashlib.sha256(json.dumps(row['fixed']).encode()).hexdigest())
    if result['status'] != 'complete':
        active.update(seen - muted)
        candidates.update(f for f in fixes if f.split(':')[0] not in muted)
    problems = hashlib.sha256(json.dumps([result['status'], result['errors'], result['unverified']]).encode()).hexdigest()
    state = dict(seen=sorted(active), fixes=sorted(candidates), problems=problems)
    return new, bool(candidates - fixes), problems != old.get('problems'), state


######################################################################################################################################################
# notify 関数
# Webhook へは件数と公開告知 ID だけを渡す。
######################################################################################################################################################
def notify(message):
    url = os.environ['LINUX_MONITOR_DISCORD']
    if not re.fullmatch(r'https://discord\.com/api/webhooks/[0-9]+/[A-Za-z0-9._-]+', url):
        raise ValueError('webhook')
    data = json.dumps(dict(content=message, allowed_mentions=dict(parse=[]))).encode()
    req = urllib.request.Request(url, data, {'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=20) as response:
        if response.status not in (200, 204):
            raise ValueError('discord')


######################################################################################################################################################
# publish 関数
# 取得失敗を新着扱いせず、通知できなかった回の既読を進めない。
######################################################################################################################################################
def publish(output):
    result = json.loads((output / 'result.json').read_bytes())
    old = previous()
    new, trigger, changed, state = changes(result, old)
    levels = ['critical', 'high', 'medium', 'low', 'unknown']
    fresh = sorted(new, key=lambda row: levels.index(row['severity']))
    ids = list(dict.fromkeys(row['id'] for row in fresh))
    messages = []
    if ids:
        messages.append('新しい告知 ' + str(len(ids)) + ' 件 ' + ' '.join(ids[:6]))
    if changed and result['status'] != 'complete':
        messages.append(f"照合 {result['status']} 取得失敗 {len(result['errors'])} 件、未確認 {len(result['unverified'])} 件")
    if messages:
        notify('部品点検 ' + '。'.join(messages) + '。Actions の component-audit を確認してください。')
    (output / 'state.json').write_text(json.dumps(state), encoding='utf-8')
    with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
        print('propose=' + str(trigger).lower(), file=stream)
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as stream:
        print(f"部品点検 {result['status']}。新着 {len(ids)} 件、取得失敗 {len(result['errors'])} 件、未確認 {len(result['unverified'])} 件、評価済み {len(result['accepted'])} 件。", file=stream)
        for row in fresh[:30]:
            print('-', row['severity'], row['id'], row['deadline'] or '期限要確認', file=stream)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    try:
        publish(parser.parse_args().output)
    except Exception:
        raise SystemExit('前回照合の取得または通知に失敗しました。既読は更新しません。')
