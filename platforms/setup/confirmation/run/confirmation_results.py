######################################################################################################################################################
# ファイル   : confirmation_results.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開結果の四項目だけを検査し、原本から六列のCSVを作る。"""
from pathlib import Path
import sys
import csv
import io
import json
import re
from datetime import datetime, timedelta, timezone

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

from security.ssh_keys import SetupError





FIELDS = ('id', 'result', 'at', 'commit')
HEADER = ('項目番号', '分類', '要求事項', '結果', '最終試験日時（日本時間）', '対象コミット')
STATES = ('OK', 'NG', '未確認', '未実施', '対象なし')
LIMIT = 1024 * 1024


######################################################################################################################################################
# csv_rows 関数
# 公開CSVの列、順序、重複と原本の先頭3列を照合する。
######################################################################################################################################################
def csv_rows(raw, items):
    if not raw or len(raw) > LIMIT:
        return []
    try:
        rows = list(csv.reader(io.StringIO(raw.decode('utf-8')), strict=True))
    except (csv.Error, UnicodeError):
        return []
    if not rows or tuple(rows[0]) != HEADER or len(rows) != len(items) + 1:
        return []
    if len({item['id'] for item in items}) != len(items):
        return []
    for item, row in zip(items, rows[1:]):
        if len(row) != len(HEADER) or row[:3] != [item['id'], item['category'], item['requirement']]:
            return []
    return rows[1:]


######################################################################################################################################################
# validate 関数
# 追加フィールド、重複、未知の番号、任意の本文を拒否する。
######################################################################################################################################################
def validate(rows, items):
    allowed = {item['id'] for item in items}
    seen = set()
    if not isinstance(rows, list) or len(rows) > len(items):
        raise SetupError('公開結果の件数が違います')
    for row in rows:
        if not isinstance(row, dict) or set(row) != set(FIELDS) or any(not isinstance(v, str) for v in row.values()):
            raise SetupError('公開結果の列が違います')
        if row['id'] not in allowed or row['id'] in seen or row['result'] not in STATES:
            raise SetupError('公開結果の番号または合否が違います')
        seen.add(row['id'])
        if row['result'] == '未実施':
            if row['at'] or row['commit']:
                raise SetupError('未実施に日時または資材が指定されています')
        else:
            if not re.fullmatch('[a-f0-9]{40}', row['commit']) or not re.fullmatch('[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', row['at']):
                raise SetupError('公開結果の日時または資材が違います')
            datetime.strptime(row['at'], '%Y-%m-%dT%H:%M:%SZ')
    return {row['id']: row for row in rows}


######################################################################################################################################################
# csv_bytes 関数
# 分類と要求事項は原本だけから写し、セルの式と複数行を拒否する。
######################################################################################################################################################
def csv_bytes(rows, items):
    values = validate(rows, items)
    output = io.StringIO(newline='')
    writer = csv.writer(output, lineterminator='\n')
    writer.writerow(HEADER)
    for item in items:
        row = values.get(item['id'], dict(id=item['id'], result='未実施', at='', commit=''))
        displayed_at = ''
        if row['at']:
            recorded_at = datetime.strptime(row['at'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
            displayed_at = recorded_at.astimezone(timezone(timedelta(hours=9))).strftime('%Y/%m/%d %H:%M')
        cells = [item['id'], item['category'], item['requirement'], row['result'], displayed_at, row['commit']]
        if any(not isinstance(v, str) or any(ord(c) < 32 for c in v) or v.lstrip().startswith(('=', '+', '-', '@')) for v in cells):
            raise SetupError('公開できないCSVの値があります')
        writer.writerow(cells)
    raw = output.getvalue().encode('utf-8')
    if len(raw) > LIMIT:
        raise SetupError('CSVが上限を超えています')
    if any(len(row) != 6 for row in csv.reader(io.StringIO(raw.decode('utf-8')))):
        raise SetupError('CSVの列数が違います')
    return raw


######################################################################################################################################################
# latest 関数
# 欠けた実行日時や資材を現在の値で補わず、未実施とする。
######################################################################################################################################################
def latest(state, items):
    from confirmation.recovery.confirmation_operations import private_json
    path = state / 'confirmation-automatic.json'
    from confirmation.run.confirmation_automatic import catalog_digest
    saved = private_json(path) if path.exists() else {}
    if saved.get('catalog') != catalog_digest():
        saved = {}
    import time
    from confirmation.run.confirmation_automatic import environment, revision
    from confirmation.run.confirmation_suite import SCREEN_RECORDS
    rows = []
    source = environment(state) if SCREEN_RECORDS.intersection(saved.get('items', {})) else {}
    current = revision() if source.get('uid') else None
    for item in items:
        value = saved.get('items', {}).get(item['id'], {})
        if item['id'] in SCREEN_RECORDS and value:
            if not current or value.get('action') != 'human-screen' or value.get('environment') != source or value.get('commit') != current:
                value = {}
            elif value.get('status') not in ('OK', 'NG', '未確認') or type(value.get('at')) not in (float, int) or not 0 < value['at'] <= time.time():
                value = {}
        commit = value.get('commit', '')
        if not re.fullmatch('[a-f0-9]{40}', commit) or not isinstance(value.get('at'), (int, float)):
            rows.append(dict(id=item['id'], result='未実施', at='', commit=''))
        else:
            rows.append(dict(id=item['id'], result=value['status'], at=datetime.fromtimestamp(value['at'], timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), commit=commit))
    validate(rows, items)
    return rows


######################################################################################################################################################
# publish 関数
# 結果ブランチの一ファイルだけを、強制更新せず履歴へ追加する。
######################################################################################################################################################
def publish(rows, items, api, *, weekly=None):
    import base64
    from confirmation.run import confirmation_weekly_proof as evidence
    message = evidence.PREFIX
    if weekly is None:
        raw = csv_bytes(rows, items)
    else:
        raw = weekly['content'].encode()
        message = evidence.message(weekly)
        if evidence.parse(message) is None or evidence.digest(raw) != weekly['csv'] or len(raw) > LIMIT:
            raise SetupError('週次結果の記録が一致しません')
    previous = api('GET', '/git/ref/heads/test-result', optional=True)
    parent = previous['object']['sha'] if previous else None
    if parent:
        old = api('GET', '/git/commits/' + parent)
        tree = api('GET', '/git/trees/' + old['tree']['sha'] + '?recursive=1')
        if tree.get('truncated') or any(row['path'] != 'confirmation-test-result.csv' or row['type'] != 'blob' for row in tree['tree']):
            raise SetupError('結果ブランチに別の資材があります')
    blob = api('POST', '/git/blobs', {'content': base64.b64encode(raw).decode(), 'encoding': 'base64'})['sha']
    tree = api('POST', '/git/trees', {'tree': [{'path': 'confirmation-test-result.csv', 'mode': '100644', 'type': 'blob', 'sha': blob}]})['sha']
    commit = api('POST', '/git/commits', {'message': message, 'tree': tree, 'parents': [parent] if parent else []})['sha']
    if parent:
        api('PATCH', '/git/refs/heads/test-result', {'sha': commit, 'force': False})
    else:
        api('POST', '/git/refs', {'ref': 'refs/heads/test-result', 'sha': commit})
    return raw


######################################################################################################################################################
# git_client 関数
# 管理VMのDeploy Keyで結果CSV一件だけを更新し、mainと作業ツリーには触れない。
######################################################################################################################################################
def git_client(settings):
    from core.automation_runtime import command
    from apps import ROOT
    from security.deploy_transport import transport, environment, destination
    destination(ROOT, command)
    config = settings['github']
    if config['repo'] != 'Linux' or not re.fullmatch('[A-Za-z0-9-]+', config['owner']):
        raise SetupError('結果の登録先が違います')
    url = 'git@github.com:' + config['owner'] + '/Linux.git'
    ref = 'refs/heads/test-result'
    filename = 'confirmation-test-result.csv'
    ssh, target = transport(settings, Path.home(), command)
    if target != url:
        raise SetupError('結果の送信先が一致しません')
    approved = {}

    ##################################################################################################################################################
    # git 関数
    # 共通の専用鍵とホスト照合を使う。
    ##################################################################################################################################################
    def git(*args, data=None):
        return command(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'core.sshCommand=' + ssh, *args], cwd=ROOT, data=data, timeout=90, env=environment()).stdout.decode().strip()

    # 同期直後は新しいcloneにpush用の設定がないため、専用鍵を毎回指定する。
    if git('remote', 'get-url', '--all', 'origin') != 'https://github.com/' + config['owner'] + '/Linux.git':
        raise SetupError('結果用の登録先または専用鍵が違います')

    ##################################################################################################################################################
    # api 関数
    # 既存のCSV検査と履歴検査をGitの操作へ対応させる。
    ##################################################################################################################################################
    def api(method, path, data=None, optional=False):
        import base64
        if method == 'GET' and path == '/git/ref/heads/test-result':
            found = git('ls-remote', '--refs', url, ref)
            approved.clear()
            if not found and optional:
                approved['parents'] = []
                return None
            sha, branch = found.split()
            if branch != ref or not re.fullmatch('[a-f0-9]{40}', sha):
                raise SetupError('結果の参照が不正です')
            approved['parents'] = [sha]
            git('fetch', '--no-tags', '--no-write-fetch-head', url, ref)
            return {'object': {'sha': sha}}
        if method == 'GET' and path.startswith('/git/commits/'):
            return {'tree': {'sha': git('rev-parse', path.split('/')[-1] + '^{tree}')}}
        if method == 'GET' and path.startswith('/git/trees/'):
            listing = git('ls-tree', path.split('/')[-1].split('?')[0])
            if not re.fullmatch('100644 blob [a-f0-9]{40}\\t' + re.escape(filename), listing):
                raise SetupError('結果以外のファイルがあります')
            return {'tree': [{'path': filename, 'type': 'blob'}]}
        if method == 'POST' and path == '/git/blobs':
            raw = base64.b64decode(data['content'], validate=True)
            approved['raw'] = raw
            approved['blob'] = git('hash-object', '-w', '--stdin', data=raw)
            return {'sha': approved['blob']}
        if method == 'POST' and path == '/git/trees':
            if data['tree'] != [dict(path=filename, mode='100644', type='blob', sha=approved['blob'])]:
                raise SetupError('結果ファイル以外は送信できません')
            approved['tree'] = git('mktree', data=('100644 blob ' + approved['blob'] + '\t' + filename + '\n').encode())
            return {'sha': approved['tree']}
        if method == 'POST' and path == '/git/commits':
            if data['parents'] != approved.get('parents') or data['tree'] != approved.get('tree'):
                raise SetupError('結果の親または内容が一致しません')
            from security.deploy_transport import result_record

            ##########################################################################################################################################
            # source 関数
            # 試験した版から項目書の原文を取り出す。
            ##########################################################################################################################################
            def source(*args):
                return command(['git', *args], cwd=ROOT, env=environment()).stdout

            result_record(data['message'], approved['raw'], source)
            approved['message'] = data['message']
            parents = ['-p', data['parents'][0]] if data['parents'] else []
            approved['revision'] = git('-c', 'user.name=Linux confirmation', '-c', 'user.email=confirmation@localhost', 'commit-tree', data['tree'], *parents, '-m', data['message'])
            return {'sha': approved['revision']}
        if (method, path) in [('PATCH', '/git/refs/heads/test-result'), ('POST', '/git/refs')] and not data.get('force') and re.fullmatch('[a-f0-9]{40}', data['sha']):
            if data.get('ref', ref if method == 'PATCH' else None) != ref or data['sha'] != approved.get('revision') or not re.fullmatch('[a-f0-9]{40}', approved.get('blob', '')):
                raise SetupError('結果の送信要求が違います')
            if git('log', '-1', '--format=%B', data['sha']) != approved['message'] or git('rev-list', '--parents', '-n1', data['sha']).split() != [data['sha'], *approved['parents']]:
                raise SetupError('結果の記録または親が違います')
            if git('ls-tree', data['sha']) != '100644 blob ' + approved['blob'] + '\t' + filename:
                raise SetupError('結果の送信内容が違います')
            destination(ROOT, command)
            if transport(settings, Path.home(), command) != (ssh, url):
                raise SetupError('結果の送信先が変わりました')
            git('push', '--no-follow-tags', '--recurse-submodules=no', url, data['sha'] + ':' + ref)
            return {}
        raise SetupError('結果以外の操作はできません')
    return api


######################################################################################################################################################
# save_latest 関数
# 実行した項目だけの最新値と理由を所有者限定で上書きする。
######################################################################################################################################################
def save_latest(settings, state, values, action, at=None):
    import time
    from core.automation_runtime import private_write
    from confirmation.run.confirmation_automatic import history; from confirmation.run.confirmation_automatic import revision; from confirmation.run.confirmation_automatic import status
    from confirmation.run.confirmation_suite import catalog
    from confirmation.run.confirmation_suite import SCREEN_RECORDS
    if action == 'human-screen':
        if not values or not set(values) <= SCREEN_RECORDS or any(v not in ('OK', 'NG') for v in values.values()):
            raise SetupError('画面の確認記録が不正です')
    elif SCREEN_RECORDS.intersection(values):
        raise SetupError('画面の確認記録の取込元が違います')
    allowed = {item['id'] for item in catalog()}
    if set(values) - allowed:
        raise SetupError('最新結果に未知の項目があります')
    saved = history(settings, state)
    rows = saved.setdefault('items', {})
    stamp = time.time() if at is None else at
    if settings.get('features', {}).get('smb') is False:
        saved['music_disabled_at'] = max(stamp, saved.get('music_disabled_at', 0))
    commit = revision()
    from confirmation.run.confirmation_automatic import environment
    source = environment(state)
    for key, value in values.items():
        result = status(value)
        if result == '対象なし':
            continue
        reason = value.get('reason', '') if isinstance(value, dict) else ''
        rows[key] = {'status': result, 'environment': source, 'at': stamp, 'commit': commit, 'action': action, 'reason': reason}
    from confirmation.run.confirmation_automatic import catalog_digest
    saved.update(schema=2, catalog=catalog_digest())
    private_write(state / 'confirmation-automatic.json', json.dumps(saved, ensure_ascii=False))
