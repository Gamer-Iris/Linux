######################################################################################################################################################
# ファイル   : confirmation_credentials.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""変更後の認証成功と変更前の認証拒否を対にして確かめる。"""
import base64
import json
import shlex
import socket
import struct
import subprocess

from apps import forward, kubectl, request_json
from security.credential_apps import sql
from core.operations_runtime import Remote
from confirmation.game.confirmation_game_status import read_exact


######################################################################################################################################################
# pair 関数
# 同じ値、通信失敗、拒否理由不明を合格にしない。
######################################################################################################################################################
def pair(check, old, new):
    if not old or not new or old == new:
        return False
    return check(new) is True and check(old) is False


######################################################################################################################################################
# sudo_pair 関数
# 表示言語を固定し、パスワード不要の場合は認証を証明しない。
######################################################################################################################################################
def sudo_pair(remote, name, old, new):
    prefix = 'test "$(hostname -s)" = ' + shlex.quote(name) + ' || exit 41; '

    ##################################################################################################################################################
    # execute 関数
    # 日本語の機器でも同じ認証拒否だけを読む。
    ##################################################################################################################################################
    def execute(options, data=b''):
        return subprocess.run(remote.base(name) + ['bash -c ' + shlex.quote(prefix + 'LC_ALL=C sudo ' + options + ' true')], input=data, capture_output=True, timeout=25, check=False)
    if execute('-k -n').returncode == 0:
        return None
    if not old or not new or old == new:
        return None
    statuses = []
    for value in (new, old):
        answer = execute('-k -S -p ""', (value + '\n').encode())
        statuses.append(True if answer.returncode == 0 else False if answer.returncode == 1 and b'incorrect password' in answer.stderr else None)
        if len(statuses) == 1 and statuses[0] is not True:
            return statuses[0]
    return None if None in statuses else statuses == [True, False]


######################################################################################################################################################
# database 関数
# 認証失敗の応答と通常の通信失敗を区別する。
######################################################################################################################################################
def database(password, user):
    answer = sql(password, 'SELECT 1;\n', user, accepted=(0, 1))
    if answer.returncode == 0 and answer.stdout.strip() == b'1':
        return True
    if answer.returncode == 1 and b'Access denied for user' in answer.stderr:
        return False
    return None


######################################################################################################################################################
# rcon 関数
# RCON認証応答の識別子だけを確認する。
######################################################################################################################################################
def rcon(host, password, port=25575):
    body = struct.pack('<ii', 1, 3) + password.encode() + b'\0\0'
    with socket.create_connection((host, port), timeout=10) as stream:
        stream.sendall(struct.pack('<i', len(body)) + body)
        for _ in range(2):
            size = struct.unpack('<i', read_exact(stream, 4))[0]
            packet = read_exact(stream, size)
            identifier, kind = struct.unpack('<ii', packet[:8])
            if kind == 2:
                return True if identifier == 1 else False if identifier == -1 else None
    return None


######################################################################################################################################################
# application 関数
# 製品の認証APIで成功と認証拒否を区別する。
######################################################################################################################################################
def application(app, user, password):
    targets = {'navidrome': ('navidrome', 'navidrome-service', 4533), 'grafana': ('monitoring', 'monitoring-grafana', 80), 'argocd': ('argocd', 'argocd-server', 80)}
    path = {'navidrome': '/auth/login', 'grafana': '/login', 'argocd': '/api/v1/session'}[app]
    field = 'user' if app == 'grafana' else 'username'
    with forward(*targets[app]) as base:
        status, value = request_json(base, path, {field: user, 'password': password})
    if status == 200:
        if app in ('argocd', 'navidrome'):
            return bool(value.get('token'))
        return True
    return False if status in (401, 403) else None


######################################################################################################################################################
# accounts 関数
# 音楽共有の使用設定に合わせて復元と認証試験で照合する管理者を返す。
######################################################################################################################################################
def accounts(settings):
    from maintenance.optional_services import enabled
    result = {'grafana': ('admin', settings['app_secrets']['monitoring']['grafana_admin_password'])}
    if enabled(settings)['smb']:
        music = settings['applications']['navidrome']
        result['navidrome'] = (music['admin_user'], music['admin_password'])
    return result


######################################################################################################################################################
# probe 関数
# 9台とアプリの新旧認証を照合し、値を結果へ残さない。
######################################################################################################################################################
def probe(before, after):
    previous, current = Remote(before), Remote(after)
    checks = {}
    for index, name in enumerate(sorted(current.hosts), 1):
        ##############################################################################################################################################
        # sudo 関数
        # 秘密を標準入力だけで渡してsudoの認証を試す。
        ##############################################################################################################################################
        def sudo(password):
            script = 'test "$(hostname -s)" = ' + shlex.quote(name) + ' || exit 41; LC_ALL=C sudo -k -S -p "" true'
            result = subprocess.run(current.base(name) + ['bash -c ' + shlex.quote(script)], input=(password + '\n').encode(), capture_output=True, timeout=25, check=False)
            return True if result.returncode == 0 else False if result.returncode == 1 and b'incorrect password' in result.stderr else None
        try:
            checks['O02-' + str(index).zfill(2)] = sudo_pair(current, name, previous.hosts[name]['password'], current.hosts[name]['password'])
        except Exception:
            checks['O02-' + str(index).zfill(2)] = False
    actions = [('O02-10', lambda value: database(value, 'root'), before['databases']['root_password'], after['databases']['root_password'])]
    for index in range(1, 4):
        old, new = before['databases']['database' + str(index)], after['databases']['database' + str(index)]
        actions.append(('O02-' + str(index + 10), lambda value, user=new['username']: database(value, user), old['password'], new['password']))
    previous = accounts(before)
    for app, (user, new) in accounts(after).items():
        number = 'O02-16' if app == 'navidrome' else 'O02-17'
        actions.append((number, lambda value, app=app, user=user: application(app, user, value), previous[app][1], new))
    actions.append(('O02-18', lambda value: application('argocd', 'admin', value), before['argocd']['admin_password'], after['argocd']['admin_password']))
    for number, check, old, new in actions:
        try:
            checks[number] = pair(check, old, new)
        except Exception:
            checks[number] = False
    for index in (1, 2):
        name = 'rcon_password_server' + str(index)
        from urllib.parse import urlsplit
        try:
            with forward('minecraft', 'minecraft-server' + str(index), 25575) as local:
                port = urlsplit(local).port
                checks['O02-' + str(index + 18)] = pair(lambda value: rcon('127.0.0.1', value, port), before['app_secrets']['minecraft'][name], after['app_secrets']['minecraft'][name])
        except Exception:
            checks['O02-' + str(index + 18)] = False
    return checks
