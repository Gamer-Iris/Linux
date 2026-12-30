######################################################################################################################################################
# ファイル   : apps.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Initialize applications through their supported interfaces, before publication."""
import base64
import argparse
import contextlib
import hashlib
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

from network.homepage_public import hostnames as public_hostnames
from core.automation_runtime import NoRedirect; from core.automation_runtime import command; from core.automation_runtime import configure_diagnostics; from core.automation_runtime import load_settings; from core.automation_runtime import private_write; from core.automation_runtime import require_controller
from security.ssh_keys import SetupError




HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SETTINGS = ROOT / 'platforms/settings/settings_secret.yml'


######################################################################################################################################################
# kubectl 関数
# kubectlの呼出しを共通の出力保護と終了コード検査へつなぐ。
# @param  args               : kubectl引数
# @param  data               : 標準入力
# @param  accepted           : 許容する終了コード
# @return 値                  : 共通commandの実行結果
######################################################################################################################################################
def kubectl(*args, data=None, accepted=(0,)):
    return command(['kubectl', *args], data=data, accepted=accepted)


######################################################################################################################################################
# resource 関数
# 単体または一覧のKubernetes資源をJSONとして取得する。
# @param  kind               : 資源種別
# @param  name               : 単体指定の名前
# @param  namespace          : 指定するnamespace
# @return 値                  : API結果を解析した辞書
######################################################################################################################################################
def resource(kind, name=None, namespace=None):
    args = ['get', kind]
    if name:
        args.append(name)
    if namespace:
        args += ['-n', namespace]
    return json.loads(kubectl(*args, '-o', 'json').stdout)


######################################################################################################################################################
# verify_cluster 関数
# 設定した3nodeとReady状態を確認し、kube-systemのUIDで同じクラスタを継続して操作する。
# @param  settings           : node設定
# @param  state              : UID記録先
# @param  require_workers    : 停止以外では制御機への配置禁止も照合する
# @param  offline_worker     : 停止を確認したworkerだけReadyの判定を除く
# @return なし
# @note   IP・台数・稼働・前回UIDの不一致は停止する。
######################################################################################################################################################
def verify_cluster(settings, state, *, require_workers=True, offline_worker=None):
    from core.worker_placement import protected
    expected = {node['ip'] for group in ('control_plane', 'workers') for node in settings['nodes'][group]}
    nodes = resource('nodes')['items']
    actual = {address['address'] for node in nodes for address in node['status']['addresses'] if address['type'] == 'InternalIP'}
    if len(nodes) != 3 or actual != expected:
        raise SetupError('操作先クラスタの3台が設定と一致しません')
    if offline_worker not in (None, 'ubuntu-201', 'ubuntu-301'):
        raise SetupError('確認対象外のworkerが不正です')
    if any(not any(c['type'] == 'Ready' and c['status'] == 'True' for c in node['status'].get('conditions', [])) for node in nodes if offline_worker is None or node['metadata']['name'] != offline_worker):
        raise SetupError('Readyでないnodeがあります')
    uid = resource('namespace', 'kube-system')['metadata']['uid']
    record = state / 'cluster-uid'
    if record.exists() and record.read_text().strip() != uid:
        raise SetupError('以前に確認したクラスタとUIDが違います')
    if require_workers and not protected(nodes):
        raise SetupError('制御機のNoScheduleまたはworkerのホスト名を確認できません')
    private_write(record, uid + '\n')


######################################################################################################################################################
# validate_app_settings 関数
# 管理者認証・Homepageの表示設定・Minecraftの入場者と管理者を初期設定前に検査する。
# @param  settings           : アプリの設定
# @return 値                  : 値を含まない不正項目名の一覧
######################################################################################################################################################
def validate_app_settings(settings):
    errors = []
    config = settings.get('applications') or {}
    from maintenance.optional_services import services
    for app in services(settings, ('navidrome',)):
        item = config.get(app) or {}
        if not re.fullmatch(r'[A-Za-z0-9_.-]{3,60}', str(item.get('admin_user', ''))):
            errors.append(f'applications.{app}.admin_user')
        password = str(item.get('admin_password', ''))
        if len(password) < 16 or any(c in password for c in '\r\n\x00') or '環境に合わせ' in password:
            errors.append(f'applications.{app}.admin_password')
    from maintenance.homepage_settings import desired as homepage_values
    try:
        homepage_values(settings)
    except (ValueError, KeyError, OSError):
        errors.append('platforms/kubernetes/apps/homepage/settings/homepage.yml')
    password = str((settings.get('app_secrets', {}).get('monitoring') or {}).get('grafana_admin_password', ''))
    if len(password) < 16 or any(c in password for c in '\r\n\x00') or '環境に合わせ' in password:
        errors.append('app_secrets.monitoring.grafana_admin_password')
    minecraft = config.get('minecraft') or {}
    if minecraft.get('public_ipv4', 'auto') != 'auto':
        import ipaddress
        try:
            if not ipaddress.IPv4Address(minecraft['public_ipv4']).is_global:
                raise ValueError()
        except (ValueError, TypeError):
            errors.append('applications.minecraft.public_ipv4')
    for key in ('operators', 'whitelist'):
        names = minecraft.get(key)
        if (
            not isinstance(names, list) or not names or any(not isinstance(name, str) or not re.fullmatch(r'(?:[A-Za-z0-9_]{3,16}|bedrock:[A-Za-z0-9 ]{1,16})', name) for name in names)
            or (all(isinstance(name, str) for name in names) and len(set(names)) != len(names))
        ):
            errors.append('applications.minecraft.' + key)
    if all(isinstance(minecraft.get(key), list) and all(isinstance(name, str) for name in minecraft[key]) for key in ('operators', 'whitelist')):
        if not set(minecraft['operators']).issubset(minecraft['whitelist']):
            errors.append('applications.minecraft.whitelist（operatorsを含める）')
    return errors


######################################################################################################################################################
# forward 関数
# サービスをloopbackの空きportへ転送し、開始確認後に接続URLを貸し出す。
# @param  namespace          : 接続先namespace
# @param  service            : 転送先Service
# @param  port               : 転送先port
# @return URL : context managerが貸し出すローカルHTTP URL
######################################################################################################################################################
@contextlib.contextmanager
def forward(namespace, service, port):
    # パスワードはAPIサーバーで認証したローカルトンネル内だけで渡す。
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        local = reservation.getsockname()[1]
    with tempfile.TemporaryDirectory() as folder:
        output = open(Path(folder) / 'forward.log', 'w+b')
        reader = open(Path(folder) / 'forward.log', 'rb')
        process = subprocess.Popen(
            [
                'kubectl', '-n', namespace, 'port-forward', '--address', '127.0.0.1',
                'service/' + service, f'{local}:{port}'
            ], stdout=output, stderr=output
        )
        try:
            for _ in range(100):
                if process.poll() is not None:
                    raise SetupError('アプリへのローカル接続を開始できません')
                reader.seek(0)
                if f'Forwarding from 127.0.0.1:{local}'.encode() in reader.read():
                    break
                time.sleep(0.1)
            else:
                raise SetupError('アプリへの接続待機が時間切れになりました')
            yield f'http://127.0.0.1:{local}'
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            output.close()
            reader.close()


######################################################################################################################################################
# request_json 関数
# loopback転送先だけへJSON要求を送り、外部への転送を禁止する。
# @param  base               : ローカルURL
# @param  path               : APIパス
# @param  data               : JSON本文
# @param  headers            : 認証などのヘッダー
# @param  method             : メソッド
# @return 値                  : HTTPコードとJSON辞書。HTTPエラー時は本文を返さない
######################################################################################################################################################
def request_json(base, path, data=None, headers=None, method=None):
    if urllib.parse.urlsplit(base).hostname != '127.0.0.1':
        raise SetupError('アプリの認証はローカル転送経由に限定します')
    request = urllib.request.Request(
        base + path, data=json.dumps(data).encode() if data is not None else None,
        headers={'Content-Type': 'application/json', **(headers or {})}, method=method
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=30) as response:
            body = response.read(2 * 1024 * 1024)
            return response.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as error:
        # 認証情報を含み得るヘッダーやエラー本文を返さない。
        return error.code, {}


######################################################################################################################################################
# homepage 関数
# 設定の反映を照合し、公開用の読取入口が応答することを確認する。
######################################################################################################################################################
def homepage(settings, *, verify_only=False):
    from maintenance.homepage_settings import verify
    verify(settings)
    kubectl('-n', 'homepage', 'rollout', 'status', 'deployment/homepage', '--timeout=300s')
    with forward('homepage', 'homepage-service', 8082) as base:
        host = public_hostnames()['homepage']
        from network.publication import http_status
        if http_status(base, 'homepage', hostname=host) != 200:
            raise SetupError('Homepageの表示を確認できません')


######################################################################################################################################################
# navidrome 関数
# 指定管理者でログインし、未初期化時だけ管理者を作ってユーザー名と権限を確かめる。
# @param  settings           : 管理者の設定
# @param  verify_only        : 管理者作成を許さず照合するか
# @return なし
# @note   既存管理者との不一致は上書きしない。
######################################################################################################################################################
def navidrome(settings, *, verify_only=False):
    from maintenance.optional_services import enabled
    if not enabled(settings)['smb']:
        return
    item = settings['applications']['navidrome']
    payload = {'username': item['admin_user'], 'password': item['admin_password']}
    kubectl('-n', 'navidrome', 'rollout', 'status', 'deployment/navidrome', '--timeout=300s')
    with forward('navidrome', 'navidrome-service', 4533) as base:
        code, result = request_json(base, '/auth/login', payload)
        if code == 401 and not verify_only:
            # ユーザーが一人でもいると配布元の処理がcreateAdminを拒否する。
            code, result = request_json(base, '/auth/createAdmin', payload)
        if code != 200 or result.get('username') != item['admin_user'] or result.get('isAdmin') is not True:
            raise SetupError('Navidromeの初期管理者を確認できません。既存ユーザーは変更していません')


######################################################################################################################################################
# grafana 関数
# 指定したGrafana管理者パスワードでログインできることを確かめる。
# @param  settings           : 認証設定
# @param  verify_only        : 共通検査入口の引数。この関数では常に照合だけを行う
# @return なし
# @note   HTTP 200以外はSetupError。
######################################################################################################################################################
def grafana(settings, *, verify_only=False):
    payload = {'user': 'admin', 'password': settings['app_secrets']['monitoring']['grafana_admin_password']}
    with forward('monitoring', 'monitoring-grafana', 80) as base:
        code, _ = request_json(base, '/login', payload)
        if code != 200:
            raise SetupError('Grafanaの管理者ログインに失敗しました。設定と既存のパスワードを確認してください')


######################################################################################################################################################
# sql 関数
# DB Podの環境変数にあるroot認証でSQLを実行し、行データだけを返す。
# @param  text               : 標準入力へ送るSQL
# @return 値                  : mariadbの標準出力の文字列
######################################################################################################################################################
def sql(text):
    return kubectl(
        '-n', 'mariadb-phpmyadmin', 'exec', '-i', 'deployment/mariadb-phpmyadmin-mariadb-deployment',
        '--', 'sh', '-ec', 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb --user=root --batch --skip-column-names', data=text.encode()
    ).stdout.decode()


######################################################################################################################################################
# database 関数
# Minecraft 2系統のGreetMateテーブルを必要時だけ作り、列・一意制約・role 0〜4を照合する。
# @param  settings           : 対象DB名の設定
# @return なし
# @note   既存構造や初期roleが違えば上書きせず停止する。
######################################################################################################################################################
def database(settings):
    folder = ROOT / 'platforms/applications/minecraft/greetmate/src/main/resources/sql'
    for key in ('database1', 'database2'):
        name = settings['databases'][key]['databasename']
        if not re.fullmatch(r'[A-Za-z0-9_]+', name):
            raise SetupError('DB名に使用できない文字があります')
        for table in ('ban_players', 'players', 'roles'):
            exists = sql(f"SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='{name}' AND table_name='{table}';\n").strip()
            if exists == '0':
                sql(f'USE `{name}`;\n' + (folder / f'create_{table}.sql').read_text(encoding='utf-8'))
            elif exists != '1':
                raise SetupError('GreetMateのテーブルの存在を確認できません')
            expected = {
                'players': [('id', 'int', 'NO'), ('player_name', 'varchar', 'NO'), ('role', 'int', 'NO'), ('uuid', 'varchar', 'NO'), ('update_time', 'datetime', 'NO')],
                'ban_players': [('id', 'int', 'NO'), ('player_name', 'varchar', 'NO'), ('role', 'int', 'YES'), ('uuid', 'varchar', 'NO'), ('reason', 'varchar', 'NO'), ('update_time', 'datetime', 'NO')],
                'roles': [('id', 'int', 'NO'), ('role', 'int', 'NO'), ('role_details', 'varchar', 'YES'), ('login_text', 'varchar', 'YES'), ('logout_text', 'varchar', 'YES'), ('kick_text', 'varchar', 'YES'), ('ban_text', 'varchar', 'YES'), ('update_time', 'datetime', 'NO')],
            }[table]
            actual = sql(f"SELECT COLUMN_NAME,DATA_TYPE,IS_NULLABLE FROM information_schema.columns WHERE table_schema='{name}' AND table_name='{table}' ORDER BY ORDINAL_POSITION;\n")
            if [tuple(line.split('\t')) for line in actual.splitlines()] != expected:
                raise SetupError('GreetMateの既存テーブル構造が想定と違います。変更しません')
            unique = 'role' if table == 'roles' else 'uuid'
            count = sql(f"SELECT COUNT(*) FROM information_schema.statistics WHERE table_schema='{name}' AND table_name='{table}' AND column_name='{unique}' AND non_unique=0;\n").strip()
            if count != '1':
                raise SetupError('GreetMateの一意制約が想定と違います。変更しません')
        roles = sql(f'SELECT role FROM `{name}`.roles ORDER BY role;\n').split()
        if not roles:
            sql(f'USE `{name}`;\n' + (folder / 'insert_roles.sql').read_text(encoding='utf-8'))
            roles = sql(f'SELECT role FROM `{name}`.roles ORDER BY role;\n').split()
        if roles != ['0', '1', '2', '3', '4']:
            raise SetupError('GreetMateの既存rolesが想定と違います。上書きしません')


######################################################################################################################################################
# publication_closed 関数
# Cloudflareが有効なら、希望replicasと現在のreplicasの両方が0であることを要求する。
# @param  settings           : 任意機能の設定
# @return なし
# @note   稼働中の公開接続があれば停止する。
######################################################################################################################################################
def publication_closed(settings):
    if settings.get('features', {}).get('cloudflare', True):
        deployment = resource('deployment', 'cloudflare', 'cloudflare')
        if deployment['spec'].get('replicas', 1) != 0 or deployment.get('status', {}).get('replicas', 0) != 0:
            raise SetupError('初期設定前はCloudflareのreplicasを0にしてください')


######################################################################################################################################################
# run 関数
# 公開を閉じた状態でDBから各アプリまで初期設定・検証を行い、全成功後に設定原本と証跡を保存する。
# @param  settings           : 初期設定内容
# @param  state              : 記録先
# @param  interactive        : Cloudflare置換の個別確認を許すか
# @return なし
# @note   設定済み原本との相違は専用の変更手順へ案内して停止する。
######################################################################################################################################################
def run(settings, state, *, interactive=False):
    from core.transient_settings import equivalent
    errors = validate_app_settings(settings)
    if errors:
        raise SetupError('設定が不足しています: ' + ', '.join(errors))
    baseline = state / 'current-settings.yml'
    if baseline.exists() and not equivalent(baseline.read_bytes(), SETTINGS.read_bytes()):
        raise SetupError('初期設定後に設定が変わっています。パスワード変更はsetup.sh rotate-passwordsを使ってください')
    verify_cluster(settings, state)
    from confirmation.run import confirmation_capture, confirmation_infrastructure
    confirmation_capture.observe(confirmation_infrastructure.provisioned, settings, state)
    publication_closed(settings)
    from security.application_secrets import apply as apply_credentials
    apply_credentials(settings)
    from game.minecraft.minecraft_initial import initialize as minecraft
    from network.cloudflare_initial import prepare as cloudflare
    for name, action in (('database', database), ('homepage', homepage), ('navidrome', navidrome), ('grafana', grafana), ('minecraft', minecraft), ('cloudflare', cloudflare)):
        if name == 'navidrome':
            from maintenance.optional_services import enabled
            if not enabled(settings)['smb']:
                continue
        print(f'{name}: 初期設定開始', flush=True)
        action(settings, interactive=interactive, state=state) if name == 'cloudflare' else action(settings)
        print(f'{name}: 初期設定と確認完了', flush=True)
    publication_closed(settings)
    from game.minecraft.bedrock_address import install_timer
    install_timer(settings)
    private_write(
        state / 'apps-ready', json.dumps(
            {
                'completed_at': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                'settings_sha256': hashlib.sha256(SETTINGS.read_bytes()).hexdigest()
            }
        )
    )
    private_write(state / 'current-settings.yml', SETTINGS.read_bytes())
    print('アプリ初期設定が完了しました。公開前の最終確認へ進んでください', flush=True)


######################################################################################################################################################
# main 関数
# 管理VMで保守の競合を検査し、対話確認または--yesを受けて初期設定を実行する。
# @return なし
# @note   排他と対象の検証に失敗した場合は変更しない。
######################################################################################################################################################
def main():
    import fcntl
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--yes', action='store_true')
    from game.minecraft.minecraft_configuration import COMPONENTS; from game.minecraft.minecraft_configuration import reapply
    parser.add_argument('--minecraft-config', choices=COMPONENTS)
    args = parser.parse_args()
    settings = load_settings(SETTINGS)
    require_controller(settings)
    state = Path.home() / '.local/state/linux-setup'
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    configure_diagnostics(settings, state / 'logs')
    with (state / 'running.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        from core.automation_runtime import require_no_maintenance
        require_no_maintenance(state, allow=('minecraft/configuration-pending.json',))
        if not args.yes and (not sys.stdin.isatty() or input('アプリを初期設定する場合は yes と入力してください: ') != 'yes'):
            raise SetupError('初期設定の確認がないため停止しました')
        if args.minecraft_config:
            from core.transient_settings import equivalent
            baseline = state / 'current-settings.yml'
            if not baseline.exists() or not equivalent(baseline.read_bytes(), SETTINGS.read_bytes()):
                raise SetupError('設定値の変更にはapply-settingsを使ってください')
            verify_cluster(settings, state)
            reapply(settings, args.minecraft_config)
        else:
            run(settings, state, interactive=not args.yes)
        from confirmation.run.confirmation_automatic import after
        after(settings, state, "apps", {"started": time.time()})


if __name__ == '__main__':
    try:
        main()
    except SetupError as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        print('アプリ初期設定を停止しました。秘密を含む詳細は表示しません', file=sys.stderr)
        raise SystemExit(1)
