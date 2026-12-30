######################################################################################################################################################
# ファイル   : confirmation_external_repository.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""専用リポジトリの境界を確認し、登録した試験資材だけを片付ける。"""
import base64
import json
import re
import time
import urllib.error
from urllib.parse import quote, unquote, urlsplit

from core.automation_runtime import github_api; from core.automation_runtime import private_write
from security.ssh_keys import SetupError




MARKER = '.confirmation-test.json'
MARKER_VALUE = {'schema': 1, 'purpose': 'confirmation-test'}
WORKFLOW = '.github/workflows/confirmation.yml'
PERMISSIONS = {'actions': 'write', 'contents': 'write', 'workflows': 'write', 'secrets': 'write', 'metadata': 'read'}
JOURNAL = 'confirmation-external-cleanup.json'


######################################################################################################################################################
# api 関数
# リポジトリの作成・削除を持たない固定API窓口。
######################################################################################################################################################
def api(path, token, method='GET', data=None):
    if method != 'GET' and (path == '/user/repos' or re.fullmatch(r'/repos/[^/]+/[^/]+', path)):
        raise SetupError('リポジトリ自体は操作しません')
    return github_api(path, token, method=method, data=data)


######################################################################################################################################################
# source_names 関数
# 設定中の取得元を値を表示せず名前へ変換する。
######################################################################################################################################################
def source_names(settings):
    names = {'linux', 'windows', 'minecraft'}

    ##################################################################################################################################################
    # visit 関数
    # 入れ子の取得元URLとリポジトリ名を調べる。
    ##################################################################################################################################################
    def visit(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if isinstance(child, str) and any(word in key.lower() for word in ('repo', 'source')):
                    names.add(child.rstrip('/').split('/')[-1].removesuffix('.git').lower())
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
        elif isinstance(value, str):
            value = value.strip()
            match = re.fullmatch(r'(?:[\w.-]+@)?github\.com:([^/]+/[^/]+)/?', value, re.IGNORECASE)
            if match:
                names.add(match[1].split('/')[-1].lower().removesuffix('.git'))
            elif re.match(r'(?i)(?:(?:https?|ssh|git|git\+ssh):)?//|(?:git@)?github\.com/', value):
                parsed = urlsplit(value if '://' in value or value.startswith('//') else 'https://' + value)
                if parsed.hostname and parsed.hostname.rstrip('.') == 'github.com':
                    path = unquote(parsed.path).strip('/').split('/')
                    if len(path) >= 2:
                        names.add(path[1].lower().removesuffix('.git'))
    visit(settings)
    return sorted(names)


######################################################################################################################################################
# validate_scope 関数
# キーの種類と発行時の選択記録を照合し、広い指定を拒否する。
######################################################################################################################################################
def validate_scope(access):
    if not re.fullmatch(r'github_pat_[A-Za-z0-9_]+', access.get('token', '')):
        raise SetupError('細分化した専用キーだけを使用できます')
    owner, name = access.get('owner', ''), access.get('repository', '')
    if not re.fullmatch(r'[A-Za-z0-9-]+', owner) or not re.fullmatch(r'[A-Za-z0-9_.-]+', name) or name in ('.', '..'):
        raise SetupError('専用リポジトリの指定が不正です')
    if name.lower().removesuffix('.git') in {'linux', 'windows', 'minecraft', *(value.lower().removesuffix('.git') for value in access.get('source_names', []))}:
        raise SetupError('資材の取得元を試験先にはできません')
    expected = {'repository_access': 'selected', 'repositories': [owner + '/' + name], 'permissions': PERMISSIONS, 'account_permissions': {}}
    if access.get('issuance') != expected:
        raise SetupError('発行時の対象と最小権限の記録が一致しません')
    return '/repos/' + owner + '/' + name


######################################################################################################################################################
# optional 関数
# 不存在だけをNoneとし、権限・通信の失敗は伝える。
######################################################################################################################################################
def optional(path, token):
    try:
        return api(path, token)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


######################################################################################################################################################
# identity 関数
# 所有者・名前・非公開・目印と必要なら不変のIDを照合する。
######################################################################################################################################################
def identity(access, saved=None):
    prefix = validate_scope(access)
    token = access['token']
    user = api('/user', token)
    current = api(prefix, token)
    if user.get('login', '').lower() != access['owner'].lower() or current.get('owner', {}).get('login', '').lower() != access['owner'].lower() or current.get('name', '').lower() != access['repository'].lower() or current.get('private') is not True or current.get('fork') is not False or type(current.get('id')) is not int:
        raise SetupError('専用リポジトリの所有者・名前・非公開が一致しません')
    branch = current.get('default_branch', '')
    if not isinstance(branch, str) or not branch or len(branch) > 200:
        raise SetupError('専用リポジトリの既定ブランチがありません')
    marker = api(prefix + '/contents/' + MARKER + '?ref=' + quote(branch, safe=''), token)
    if marker.get('type') != 'file' or json.loads(base64.b64decode(marker['content'], validate=False)) != MARKER_VALUE:
        raise SetupError('試験専用の目印が一致しません')
    result = {'prefix': prefix, 'id': current['id'], 'branch': branch, 'marker_sha': marker['sha']}
    if saved is not None and any(saved.get(key) != value for key, value in result.items()):
        raise SetupError('後片付けの対象が開始時と違います')
    return result


######################################################################################################################################################
# can_read_other_secrets 関数
# 別の公開先の管理権限を調べ、制限応答と通信失敗を区別する。
######################################################################################################################################################
def can_read_other_secrets(path, token):
    try:
        api(path, token)
        return True
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        if error.code == 403 and error.headers.get('X-RateLimit-Remaining') != '0' and not error.headers.get('Retry-After'):
            body = json.loads(error.read(4096))
            if body.get('message') == 'Resource not accessible by personal access token':
                return False
        raise


######################################################################################################################################################
# preflight 関数
# 公開前に取得元と他の内容を拒否し、見える範囲の過大な権限も拒否する。
######################################################################################################################################################
def preflight(access, state):
    validate_scope(access)
    if (state / JOURNAL).exists():
        raise SetupError('前回の外部試験の後片付けを先に行ってください')
    saved = identity(access)
    token, prefix = access['token'], saved['prefix']
    # 一覧は自己のPAT設定を保証するAPIではない。発行画面の記録も必須とする。
    seen = False
    for page in range(1, 101):
        repositories = api('/user/repos?per_page=100&page=' + str(page), token)
        if not isinstance(repositories, list):
            raise SetupError('キーの対象一覧を読めません')
        for item in repositories:
            if item.get('id') == saved['id']:
                seen = True
                continue
            full_name = item.get('full_name', '')
            if not re.fullmatch(r'[A-Za-z0-9-]+/[A-Za-z0-9_.-]+', full_name):
                raise SetupError('キーの対象一覧が不正です')
            # 公開資材の読取は細分化PATにも常に付く。secretのメタ情報を読めるなら範囲外。
            if item.get('private') is True or can_read_other_secrets('/repos/' + full_name + '/actions/secrets?per_page=1', token):
                raise SetupError('試験先以外へ権限が及ぶキーは使えません')
        if len(repositories) < 100:
            break
    else:
        raise SetupError('キーの対象一覧の上限を超えました')
    if not seen:
        raise SetupError('専用リポジトリがキーの対象一覧にありません')
    branches = api(prefix + '/branches?per_page=100', token)
    if not isinstance(branches, list) or [entry.get('name') for entry in branches] != [saved['branch']] or api(prefix + '/tags?per_page=1', token):
        raise SetupError('専用リポジトリに別のブランチかタグがあります')
    tree = api(prefix + '/git/trees/' + quote(saved['branch'], safe='') + '?recursive=1', token)
    if tree.get('truncated') is not False or [(entry.get('path'), entry.get('type'), entry.get('mode')) for entry in tree.get('tree', [])] != [(MARKER, 'blob', '100644')]:
        raise SetupError('専用の目印以外の内容があります')
    for suffix, field in (('/actions/secrets?per_page=1', 'secrets'), ('/actions/runs?per_page=1', 'workflow_runs')):
        listing = api(prefix + suffix, token)
        if listing.get('total_count') != 0 or listing.get(field) != []:
            raise SetupError('専用リポジトリに既存のsecretか実行記録があります')
    return saved


######################################################################################################################################################
# cleanup 関数
# 失敗した登録も回収し、消せない固定名と実行番号を表示して記録を保つ。
######################################################################################################################################################
def cleanup(access, state):
    journal = state / JOURNAL
    if not journal.exists():
        return
    saved = json.loads(journal.read_text(encoding='utf-8'))
    token = access['token']
    remaining = []
    try:
        identity(access, saved)
        if not re.fullmatch(r'confirmation:[a-f0-9]{32}', saved.get('run', '')):
            raise SetupError('試験の記録が不正です')
    except Exception:
        print('後片付け未完了: TEST_TARGETS, .github/workflows/confirmation.yml, result.json, workflow runs（対象照合失敗）')
        raise SetupError('専用リポジトリを照合できず、後片付けを中止しました') from None
    prefix = saved['prefix']
    workflow_path = prefix + '/contents/' + WORKFLOW
    runs = []
    try:
        file = optional(workflow_path, token)
        if file is not None:
            if file.get('sha') != saved.get('workflow_sha') and base64.b64decode(file.get('content', '')).decode() != saved['workflow']:
                raise SetupError('登録したworkflowと違います')
            api(prefix + '/actions/workflows/confirmation.yml/disable', token, 'PUT')
        # 無効化後に遅れて見える実行も、上限内で再取得する。
        for attempt in range(6):
            listing = api(prefix + '/actions/runs?per_page=100', token)
            runs = listing['workflow_runs']
            if listing['total_count'] != len(runs):
                raise SetupError('実行記録の数が上限を超えています')
            if not runs:
                if attempt == 0:
                    time.sleep(1)
                    continue
                break
            for run in runs:
                if type(run.get('id')) is not int or run.get('display_title') != saved['run'] or run.get('path') != WORKFLOW:
                    raise SetupError('登録した実行記録と違います')
                run_path = prefix + '/actions/runs/' + str(run['id'])
                if run.get('status') != 'completed':
                    api(run_path + '/cancel', token, 'POST')
                    continue
                api(run_path, token, 'DELETE')
                if optional(run_path, token) is not None:
                    remaining.append('workflow run ' + str(run['id']))
            time.sleep(1)
        else:
            raise SetupError('実行の停止か削除が時間内に終わりません')
    except Exception:
        remaining.append('workflow runs（一覧・停止・削除未完了）')
        remaining.extend('workflow run ' + str(run['id']) for run in runs if type(run.get('id')) is int)
    for path, name in ((prefix + '/actions/secrets/TEST_TARGETS', 'TEST_TARGETS'), (prefix + '/contents/result.json', 'result.json'), (workflow_path, WORKFLOW)):
        try:
            current = optional(path, token)
            if current is not None:
                data = None
                if '/contents/' in path:
                    content = base64.b64decode(current['content']).decode()
                    owned = content == saved['workflow'] if name == WORKFLOW else json.loads(content).get('run') == saved['run']
                    if not owned:
                        raise SetupError('登録したファイルと違います')
                    data = {'message': 'confirmation cleanup', 'sha': current['sha'], 'branch': saved['branch']}
                api(path, token, 'DELETE', data)
            if optional(path, token) is not None:
                raise SetupError('削除した項目が残っています')
        except Exception:
            remaining.append(name)
    # 404だけで成功にせず、同じ認証で目印とリポジトリを再照合する。
    try:
        identity(access, saved)
        secrets = api(prefix + '/actions/secrets?per_page=1', token)
        if secrets.get('total_count') != 0 or secrets.get('secrets') != []:
            remaining.append('TEST_TARGETS（secret一覧の残存）')
        listing = api(prefix + '/actions/runs?per_page=1', token)
        if listing.get('total_count') != 0 or listing.get('workflow_runs') != []:
            remaining.append('workflow runs（残存）')
    except Exception:
        remaining.append('TEST_TARGETS・workflow runs（不存在確認の権限または通信）')
    if remaining:
        saved['remaining'] = sorted(set(remaining))
        private_write(journal, json.dumps(saved))
        print('後片付け未完了: ' + ', '.join(saved['remaining']))
        raise SetupError('外部試験の登録物が残っています')
    print('提供元に残る履歴: workflowとresult.jsonの過去のcommit、Actionsの定義索引・監査履歴。専用リポジトリの削除は登録担当者が行います')
    journal.unlink()
