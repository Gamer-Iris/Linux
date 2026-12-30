######################################################################################################################################################
# ファイル   : credential_apps.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Change passwords through supported local application interfaces."""
import base64
import json
import re

from apps import kubectl, forward, request_json
from core.automation_runtime import command
from core.operations_runtime import DATABASE
from security.ssh_keys import SetupError


######################################################################################################################################################
# navidrome 関数
# Navidromeへ新しい認証で先に試し、未変更なら既存の管理者IDを照合して更新する。
# @param  before             : 旧認証設定
# @param  after              : 新認証設定
# @return なし
# @note   別ユーザーや変更後のログイン失敗はSetupError。
######################################################################################################################################################
def navidrome(before, after):
    old, new = before['applications']['navidrome'], after['applications']['navidrome']
    with forward('navidrome', 'navidrome-service', 4533) as base:
        ##############################################################################################################################################
        # login 関数
        # Navidromeのログイン結果が指定ユーザーかつ管理者であることを確認する。
        # @param  password           : 試す認証値
        # @return 値                  : 管理者の認証結果、条件を満たさない場合はNone
        ##############################################################################################################################################
        def login(password):
            status, result = request_json(base, '/auth/login', {'username': new['admin_user'], 'password': password})
            return result if status == 200 and result.get('username') == new['admin_user'] and result.get('isAdmin') is True else None
        if login(new['admin_password']):
            return
        authenticated = login(old['admin_password'])
        if not authenticated or not re.fullmatch(r'[A-Za-z0-9_-]+', str(authenticated.get('id', ''))):
            raise SetupError('Navidromeの変更前の管理者を確認できません')
        path = '/api/user/' + authenticated['id']
        headers = {'X-ND-Authorization': 'Bearer ' + authenticated['token']}
        status, user = request_json(base, path, headers=headers)
        if status != 200 or user.get('userName') != new['admin_user'] or user.get('isAdmin') is not True:
            raise SetupError('Navidromeの変更対象が指定の管理者ではありません')
        user.update(password=new['admin_password'], currentPassword=old['admin_password'])
        status, _ = request_json(base, path, user, headers=headers, method='PUT')
        if status != 200 or not login(new['admin_password']):
            raise SetupError('Navidromeの新しいパスワードを確認できません')


######################################################################################################################################################
# grafana 関数
# Grafana管理者のIDと権限を確認してパスワードを更新し、新しい値でログインを試す。
# @param  before             : 旧認証設定
# @param  after              : 新認証設定
# @return なし
# @note   変更済みなら再更新しない。
######################################################################################################################################################
def grafana(before, after):
    old = before['app_secrets']['monitoring']['grafana_admin_password']
    new = after['app_secrets']['monitoring']['grafana_admin_password']
    with forward('monitoring', 'monitoring-grafana', 80) as base:
        ##############################################################################################################################################
        # login 関数
        # Grafanaのadminでログインできるか確認する。
        # @param  password           : 試す認証値
        # @return 値                  : HTTP 200ならTrue、それ以外はFalse
        ##############################################################################################################################################
        def login(password):
            status, _ = request_json(base, '/login', {'user': 'admin', 'password': password})
            return status == 200
        if login(new):
            return
        if not login(old):
            raise SetupError('Grafanaの変更前の管理者を確認できません')
        headers = {'Authorization': 'Basic ' + base64.b64encode(('admin:' + old).encode()).decode()}
        status, user = request_json(base, '/api/user', headers=headers)
        if status != 200 or user.get('login') != 'admin' or user.get('isGrafanaAdmin') is not True or type(user.get('id')) is not int:
            raise SetupError('Grafanaの変更対象が指定の管理者ではありません')
        status, _ = request_json(base, f"/api/admin/users/{user['id']}/password", {'password': new}, headers=headers, method='PUT')
        if status != 200 or not login(new):
            raise SetupError('Grafanaの新しいパスワードを確認できません')


######################################################################################################################################################
# argocd 関数
# Argo CDの専用変更処理へ、旧・新パスワードを標準入力で渡す。
# @param  before             : 旧認証設定
# @param  after              : 新認証と接続先の設定
# @return なし
# @note   専用処理の失敗を呼び出し元へ伝える。
######################################################################################################################################################
def argocd(before, after):
    from apps import ROOT
    data = {'initial': before['argocd']['admin_password'], 'desired': after['argocd']['admin_password'], 'server': after['network']['service_ips']['argocd']}
    command(['python3', str(ROOT / 'platforms/setup/lib/configure_argocd_password.py')], data=json.dumps(data).encode())


######################################################################################################################################################
# sql 関数
# DBユーザーと入力形式を検証し、パスワードを標準入力で渡してPod内のSQLを実行する。
# @param  password           : DB認証値
# @param  text               : SQL本文
# @param  user               : DBユーザー
# @param  accepted           : 許容する終了コード
# @return 値                  : kubectlの実行結果
######################################################################################################################################################
def sql(password, text, user='root', *, accepted=(0,)):
    if not re.fullmatch(r'[A-Za-z0-9_]+', user) or any(char in password for char in '\r\n\x00'):
        raise SetupError('DB認証の形式が正しくありません')
    script = 'IFS= read -r MYSQL_PWD; export MYSQL_PWD; exec mariadb --protocol=tcp --host=127.0.0.1 --user=' + user + ' --batch --skip-column-names'
    return kubectl(
        '-n', 'mariadb-phpmyadmin', 'exec', '-i', 'deployment/' + DATABASE, '--', 'sh', '-ec', script,
        data=(password + '\n' + text).encode(), accepted=accepted
    )


######################################################################################################################################################
# literal 関数
# 改行とNULを拒否し、SQL文字列リテラル内の引用符とバックスラッシュを逃がす。
# @param  value              : SQLに渡す認証値
# @return 値                  : 引用符で囲んだ文字列
######################################################################################################################################################
def literal(value):
    if any(char in value for char in '\r\n\x00'):
        raise SetupError('DBのパスワードに改行は使えません')
    return "'" + value.replace('\\', '\\\\').replace("'", "\\'") + "'"


######################################################################################################################################################
# database 関数
# 現在有効なroot認証を探し、既存ユーザーの接続元条件を維持したまま認証を変更する。
# @param  before             : 旧DB設定
# @param  after              : 新DB設定
# @return なし
# @note   最後に4つのアプリ用DBへ新認証で接続して確かめる。
######################################################################################################################################################
def database(before, after):
    root = None
    for candidate in (after['databases']['root_password'], before['databases']['root_password']):
        probe = sql(candidate, 'SELECT 1;\n', accepted=(0, 1))
        if probe.returncode == 0 and probe.stdout.strip() == b'1':
            root = candidate
            break
    if root is None:
        raise SetupError('DBの現在のroot認証を確認できません')
    users = {}
    for index in range(1, 4):
        item = after['databases']['database' + str(index)]
        if item['username'] == 'root' or (item['username'] in users and users[item['username']] != item['password']):
            raise SetupError('DBの利用者はroot以外とし、同じ利用者のパスワードは揃えてください')
        users[item['username']] = item['password']
    users['root'] = after['databases']['root_password']
    for user, password in users.items():
        if not re.fullmatch(r'[A-Za-z0-9_]+', user):
            raise SetupError('DBユーザー名が正しくありません')
        hosts = sql(root, f"SELECT Host FROM mysql.user WHERE User='{user}' ORDER BY Host;\n").stdout.decode().split()
        if not hosts or any(not re.fullmatch(r'[A-Za-z0-9_.:%-]+', host) for host in hosts):
            raise SetupError('DBユーザーの接続元条件を確認できません')
        statement = "SET SESSION sql_mode=REPLACE(@@sql_mode,'NO_BACKSLASH_ESCAPES','');\n"
        for host in hosts:
            statement += f"ALTER USER '{user}'@'{host}' IDENTIFIED BY {literal(password)};\n"
        sql(root, statement)
        if user == 'root':
            root = password
    for index in range(1, 4):
        item = after['databases']['database' + str(index)]
        if not re.fullmatch(r'[A-Za-z0-9_]+', item['databasename']):
            raise SetupError('DB名が正しくありません')
        result = sql(item['password'], f"USE `{item['databasename']}`; SELECT 1;\n", item['username'])
        if result.stdout.strip() != b'1':
            raise SetupError('DBユーザーの新しい認証と接続先を確認できません')
