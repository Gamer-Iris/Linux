######################################################################################################################################################
# ファイル   : publication.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Check the public boundary and publish only after the final local confirmation."""
from contextlib import ExitStack
from pathlib import Path
import sys
import argparse
import datetime
import difflib
import hashlib
import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

from network.public_security import verify as verify_security
from network import calico_pools
from security.node_guard_control import verify_remote as verify_node_boundary
from maintenance.optional_services import services as active_services
from network.homepage_public import hostnames as public_hostnames
from apps import SETTINGS, ROOT, kubectl, resource, verify_cluster, homepage, navidrome, grafana, forward
from core.automation_runtime import parallel_failures, remaining, stop_message, time_limit
from core.automation_runtime import command; from core.automation_runtime import configure_diagnostics; from core.automation_runtime import load_settings; from core.automation_runtime import private_write; from core.automation_runtime import require_controller
from network.cloudflare_initial import prepare
from security.ssh_keys import SetupError
from security.node_guard_control import game_access, stopping






POD = calico_pools.PROBE
MANIFEST = ROOT / 'platforms/kubernetes/apps/cloudflare/cloudflare-deployment.yml'
HTTP_CHECKS = {'homepage': ('/', 200), 'bluemap1': ('/', 200), 'bluemap2': ('/', 200), 'navidrome': ('/app/', 200)}


######################################################################################################################################################
# KeepRedirectStatusクラス
# HTTPの転送を追わず、元のサービスが返したステータスを検査に使うハンドラー。
######################################################################################################################################################
class KeepRedirectStatus(urllib.request.HTTPRedirectHandler):
    ##################################################################################################################################################
    # redirect_requestメソッド
    # 転送先への要求を作らず、302などの応答を呼び出し側へ残す。
    # @param  self               : self
    # @param  req                : 転送元のHTTP要求
    # @param  fp                 : 応答のストリーム
    # @param  code               : 転送応答の状態コード
    # @param  msg                : 転送応答の説明
    # @param  headers            : 転送応答のヘッダー
    # @param  newurl             : 転送先のURL
    # @return なし
    # @note   自動転送を行わない。
    ##################################################################################################################################################
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


######################################################################################################################################################
# http_status 関数
# サービスごとの確認用パスへ接続し、応答コードだけを返す。
# @param  base               : 接続先の基点URL
# @param  name               : サービス名
# @param  hostname           : 内部検査で使うHostヘッダー
# @return 値 : HTTP状態コード、接続できない場合はCONNECT_FAILED
######################################################################################################################################################
def http_status(base, name, hostname=None):
    path, _ = HTTP_CHECKS[name]
    headers = {'User-Agent': 'Linux-production-readiness/1.0', 'Accept': 'text/html'}
    if hostname:
        headers.update(Host=hostname, **{'X-Forwarded-Proto': 'https'})
    try:
        request = urllib.request.Request(base + path, headers=headers)
        with urllib.request.build_opener(KeepRedirectStatus()).open(request, timeout=15) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except (OSError, urllib.error.URLError):
        return 'CONNECT_FAILED'


######################################################################################################################################################
# wait_public_http 関数
# 有効な公開URLが期待するHTTP応答になるまで、失敗したものだけを再検査する。
# @param  settings           : 公開先の設定
# @param  timeout            : 待機の上限秒数
# @return なし
# @note   時間内にそろわなければSetupError。
# @note   表示するのはサービス名と応答状態だけで、公開先の値をログへ出さない。
######################################################################################################################################################
def wait_public_http(settings, timeout=600):
    pending = set(active_services(settings, HTTP_CHECKS))
    deadline = time.monotonic() + timeout
    while pending:
        for name in sorted(pending):
            status = http_status('https://' + public_hostnames()[name], name)
            if status == HTTP_CHECKS[name][1]:
                pending.remove(name)
            else:
                print(f'{name}: HTTP確認待ち（応答 {status}）', flush=True)
        if not pending:
            return
        if time.monotonic() >= deadline:
            raise SetupError('公開先のHTTP確認が時間切れになりました: ' + ', '.join(sorted(pending)))
        time.sleep(min(5, max(0, deadline - time.monotonic())))


######################################################################################################################################################
# internal_http 関数
# クラスタ内の各Webサービスをport-forward経由で確認し、公開前に応答不良を検出する。
# @param  settings           : Hostヘッダーに用いる公開設定
# @return なし
# @note   期待するHTTP応答でなければSetupError。
######################################################################################################################################################
def internal_http(settings):
    services = {
        'homepage': ('homepage', 'homepage-service', 8082), 'bluemap1': ('minecraft', 'minecraft-server1', 8100),
        'bluemap2': ('minecraft', 'minecraft-server2', 8100), 'navidrome': ('navidrome', 'navidrome-service', 4533)
    }
    for name in active_services(settings, services):
        with forward(*services[name]) as base:
            status = http_status(base, name, public_hostnames()[name])
            if status != HTTP_CHECKS[name][1]:
                raise SetupError(f'{name}: クラスタ内のHTTP確認が失敗しました（応答 {status}）')


######################################################################################################################################################
# boundary 関数
# 検査Podから承認した経路だけに到達でき、SSHやDBなどへ到達できないことを確認する。
# @param  settings           : 検査対象のサービスIP設定
# @return なし
# @note   不正なimage・応答しないサービス・境界違反ではSetupError。
# @note   同名Podは用途の注釈を確認してから交換し、作ったPodは検査後に削除する。
######################################################################################################################################################
def boundary(settings):
    deployment = resource('deployment', 'cloudflare', 'cloudflare')
    image = deployment['spec']['template']['spec']['initContainers'][0]['image']
    if not re.fullmatch(r'alpine/k8s@sha256:[a-f0-9]{64}', image):
        raise SetupError('公開境界の検査imageが固定資材と一致しません')
    ips = settings['network']['service_ips']
    from network.homepage_public import load
    routes = load(ready=True)['routes']
    routes = {name: routes[name] for name in active_services(settings, routes)}
    origins = [urllib.parse.urlsplit(route['origin']) for route in routes.values()]
    public = [(url.hostname, url.port or (443 if url.scheme == 'https' else 80)) for url in origins]
    private = [
        (ips[key], port) for key, port in [
            ('minecraft_proxy', 25565), ('minecraft_server1', 25575), ('minecraft_server2', 25575)
        ]
    ]
    private += [(node['ip'], 22) for group in ('control_plane', 'workers', 'proxmox') for node in settings['nodes'].get(group, [])]
    private.append((settings['network']['mariadb_cluster_ip'], 3306))
    # 停止したサービスを通信拒否と誤認しないよう、API経由で待ち受けを確認する。
    for target in boundary_services(settings):
        with forward(*target) as base:
            address = urllib.parse.urlsplit(base)
            try:
                with socket.create_connection((address.hostname, address.port), timeout=5):
                    pass
            except OSError:
                raise SetupError('公開境界の検査対象に応答しないサービスがあります。公開しません') from None
    import ipaddress
    for host, _ in private:
        ipaddress.IPv4Address(host)
    for host, _ in public:
        if not re.fullmatch(r'[a-z0-9.-]+', host or ''):
            raise SetupError('公開経路の接続先名を確認できません')
    old = kubectl('-n', 'cloudflare', 'get', 'pod', POD, '--ignore-not-found', '-o', 'json').stdout
    if old:
        metadata = json.loads(old)['metadata']
        if metadata.get('annotations', {}).get('linux-setup-purpose') != 'boundary-check':
            raise SetupError('同名の別の検査Podがあります。変更しません')
        kubectl('-n', 'cloudflare', 'delete', 'pod', POD, '--wait=true', '--timeout=120s')
    pod = {
        'apiVersion': 'v1', 'kind': 'Pod', 'metadata': {
            'name': POD, 'namespace': 'cloudflare', 'labels': {'app': 'cloudflare'},
            'annotations': {'linux-setup-purpose': 'boundary-check', calico_pools.ANNOTATION: calico_pools.REQUEST}
        },
        'spec': {
            'restartPolicy': 'Never', 'automountServiceAccountToken': False, 'activeDeadlineSeconds': 900,
            'containers': [
                {
                    'name': 'check', 'image': image, 'command': ['sh', '-ec', 'sleep 900'],
                    'securityContext': {'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}}
                }
            ]
        }
    }
    from confirmation.run.confirmation_records import WORKERS
    names = ['proxy', 'server1', 'server2']
    names.extend(node['name'] for group in ('control_plane', 'workers', 'proxmox') for node in settings['nodes'].get(group, []))
    names.append('database')
    listening = names[:3]
    for key, address in zip(names[3:], private[3:]):
        try:
            with socket.create_connection(address, timeout=3):
                listening.append(key)
        except OSError:
            continue
    placements = {}
    for worker in WORKERS:
        pod['spec']['nodeSelector'] = {'kubernetes.io/hostname': worker}
        owner = resource('deployment', 'cloudflare', 'cloudflare')['metadata']['uid']
        pod['metadata']['ownerReferences'] = [dict(apiVersion='apps/v1', kind='Deployment', name='cloudflare', uid=owner)]
        created = kubectl('create', '-f', '-', '-o', 'json', data=json.dumps(pod).encode())
        try:
            kubectl('-n', 'cloudflare', 'wait', '--for=condition=Ready', 'pod/' + POD, '--timeout=180s')
            expected = json.loads(created.stdout)['metadata']['uid']
            calico_pools.live(settings, expected, opened=deployment['spec']['replicas'] == 1)
            current = resource('pod', POD, 'cloudflare')
            meta, spec = current['metadata'], current['spec']
            if meta['uid'] != expected or spec['nodeName'] != worker or meta.get('ownerReferences') != pod['metadata']['ownerReferences']:
                raise SetupError('公開境界の検査先が変わりました')
            script = 'set -eu\n'
            for host, port in public:
                script += f'nc -z -w 3 {host} {port} >/dev/null 2>&1 || exit 31\n'
            for host, port in private:
                script += f'if nc -z -w 3 {host} {port} >/dev/null 2>&1; then exit 32; fi\n'
            response = kubectl('-n', 'cloudflare', 'exec', '-i', POD, '--', 'sh', '-s', data=script.encode(), accepted=(0, 31, 32))
            if response.returncode in (31, 32):
                error = SetupError('公開境界の通信が不一致です')
                error.boundary_exit = response.returncode
                raise error
            if resource('pod', POD, 'cloudflare')['metadata']['uid'] != expected:
                raise SetupError('検査中にPodが変わりました')
            probe = dict(
                uid=meta['uid'], expected_uid=expected, ip=current['status']['podIP'],
                owner_uid=meta['ownerReferences'][0]['uid'], expected_owner=deployment['metadata']['uid'],
                public=sorted(routes), denied=names, listening=listening,
                probe_ttl=spec['activeDeadlineSeconds'], image_match=spec['containers'][0]['image'] == image,
                probe_tokens=int(spec.get('automountServiceAccountToken') is not False)
            )
            from confirmation.run import confirmation_capture as capture
            from network.public_security import responses
            capture.observe(responses, settings, worker, probe, routes)
            placements[worker] = {'probe': probe}
        finally:
            kubectl('-n', 'cloudflare', 'delete', 'pod', POD, '--wait=true', '--timeout=120s')
    rest = kubectl('-n', 'cloudflare', 'get', 'pod', POD, '--ignore-not-found', '-o', 'json').stdout
    return dict(placements=placements, remaining=int(bool(rest)))


######################################################################################################################################################
# boundary_services 関数
# chart由来のService名を推測せず、namespace・実IP・portの一致で1件に絞る。
######################################################################################################################################################
def boundary_services(settings):
    expected = [
        ('homepage', 'homepage', 8082), ('minecraft', 'minecraft_server1', 8100),
        ('minecraft', 'minecraft_server2', 8100), ('navidrome', 'navidrome', 8082),
        ('argocd', 'argocd', 443), ('monitoring', 'alertmanager', 9093), ('monitoring', 'grafana', 80),
        ('monitoring', 'prometheus', 9090), ('mariadb-phpmyadmin', 'phpmyadmin', 80),
        ('minecraft', 'minecraft_proxy', 25565), ('minecraft', 'minecraft_server1', 25575), ('minecraft', 'minecraft_server2', 25575)
    ]
    namespaces = active_services(settings, {row[0] for row in expected})
    expected = [row for row in expected if row[0] in namespaces]
    services = {namespace: resource('service', namespace=namespace)['items'] for namespace in namespaces}
    result = []
    for namespace, key, port in expected:
        address = settings['network']['service_ips'][key]
        matches = [
            item['metadata']['name'] for item in services[namespace]
            if address in {entry.get('ip') for entry in item.get('status', {}).get('loadBalancer', {}).get('ingress', [])}
            and any(entry['port'] == port and entry.get('protocol', 'TCP') == 'TCP' for entry in item['spec']['ports'])
        ]
        if len(matches) != 1:
            raise SetupError('公開境界のServiceを一意に確認できません')
        result.append((namespace, matches[0], port))
    return result


######################################################################################################################################################
# evidence 関数
# アプリ初期設定と復元検査の両記録が、現在の設定ファイルに対応するか照合する。
# @param  settings           : 公開設定の受渡し用引数（照合には設定原本を使用）
# @param  state              : 証跡の保存先
# @return なし
# @note   記録がない、または設定が変わっていればSetupError。
######################################################################################################################################################
def evidence(settings, state):
    checksum = hashlib.sha256(SETTINGS.read_bytes()).hexdigest()
    for name in ('apps-ready', 'restore-verified.json'):
        path = state / name
        if not path.is_file() or json.loads(path.read_text())['settings_sha256'] != checksum:
            raise SetupError('現在の設定でアプリ初期設定とバックアップ復元の検査を完了してください')


######################################################################################################################################################
# set_replicas 関数
# 公開Deploymentのreplicasを1か所だけ書き換え、想定外の資材なら停止する。
# @param  count              : 呼び出し側で指定する0または1
# @return なし
# @note   置換対象が1件でなければSetupError。
######################################################################################################################################################
def set_replicas(count):
    text = replica_text(MANIFEST.read_text(encoding='utf-8'), count)
    from orchestrate import write_generated
    write_generated({MANIFEST: text.encode('utf-8')})


######################################################################################################################################################
# replica_text 関数
# 対象のDeploymentの台数だけを置き換える。
######################################################################################################################################################
def replica_text(text, count):
    text, matches = re.subn(r'(?m)^  replicas: [01]$', f'  replicas: {count}', text)
    if matches != 1:
        raise SetupError('公開用Deploymentのreplicasを確認できません')
    return text


######################################################################################################################################################
# register_stop 関数
# 配布済みの版とmainに停止だけを重ね、作業ツリーの差分を持ち込まない。
######################################################################################################################################################
def register_stop(settings, home, pinned):
    import os
    import tempfile
    from network.external_monitor import STATE, intent_text
    from orchestrate import deploy_key, push_settings
    import hashlib
    plans = {}

    ##################################################################################################################################################
    # git 関数
    # 出力を表示せずに処理する。
    ##################################################################################################################################################
    def git(*args, **options):
        return command(['git', *args], cwd=ROOT, timeout=remaining(3600), **options).stdout.decode()

    git('-c', 'credential.helper=', 'fetch', 'origin', 'main')
    upstream = git('rev-parse', 'FETCH_HEAD').strip()
    if not re.fullmatch('[a-f0-9]{40}', pinned or ''):
        raise SetupError('稼働中の固定commitを確認できません')
    git('merge-base', '--is-ancestor', pinned, upstream)
    email = settings['github']['owner'] + '@users.noreply.github.com'
    with tempfile.TemporaryDirectory() as folder:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(folder) / 'index'), GIT_AUTHOR_NAME='Linux Setup', GIT_COMMITTER_NAME='Linux Setup', GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_EMAIL=email)

        ##############################################################################################################################################
        # stopped 関数
        # 配布用の停止commitはmainからも到達できるようにする。
        ##############################################################################################################################################
        def stopped(parent, extra=None):
            approved = {}
            git('read-tree', parent, env=env)
            for file in (MANIFEST, STATE):
                path = file.relative_to(ROOT).as_posix()
                if not git('ls-tree', parent, '--', path).startswith('100644 blob '):
                    raise SetupError('公開停止の記録先を確認できません')
                text = replica_text(git('show', parent + ':' + path), 0) if file == MANIFEST else intent_text('closed')
                if text != git('show', parent + ':' + path):
                    approved[path] = hashlib.sha256(text.encode()).hexdigest()
                blob = git('hash-object', '-w', '--stdin', data=text.encode()).strip()
                git('update-index', '--cacheinfo', '100644', blob, path, env=env)
            tree = git('write-tree', env=env).strip()
            if not extra and tree == git('rev-parse', parent + '^{tree}').strip():
                return parent
            parents = ['-p', parent] + (['-p', extra] if extra else [])
            result = git('commit-tree', tree, *parents, '-m', 'chore: close public access', env=env).strip()
            plans[result] = ([parent] + ([extra] if extra else []), approved)
            return result

        revision = stopped(pinned)
        target = revision if pinned == upstream else stopped(upstream, revision if revision != pinned else None)
    if target != upstream:
        deploy_key(settings, home)
        push_settings(settings, home, target, plans)
        if git('rev-parse', 'HEAD').strip() == upstream and not git('status', '--porcelain'):
            git('merge', '--ff-only', target)
    return revision


######################################################################################################################################################
# request_stop 関数
# 停止要求ごとに印を替え、遮断前は復旧の排他を待たずに公開許可を失効させる。
######################################################################################################################################################
def request_stop(state, *, wait=False):
    import fcntl
    import uuid
    try:
        with (state / 'game-recovery.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
            request = uuid.uuid4().hex
            private_write(state / 'game-stopping', request)
            return request
    finally:
        (state / 'published').unlink(missing_ok=True)


######################################################################################################################################################
# tunnel_owner 関数
# 停止先を保存済みのクラスタに限る。
######################################################################################################################################################
def tunnel_owner(state):
    uid = state / 'cluster-uid'
    expected = uid.read_text().strip() if not uid.is_symlink() and uid.is_file() else ''
    actual = resource('namespace', 'kube-system')['metadata']['uid'] if expected else None
    if not isinstance(actual, str) or not actual.strip():
        raise SetupError('緊急遮断のクラスタを確認できません')
    if expected != actual:
        raise TunnelStopError('停止先のクラスタのUIDが違います')


######################################################################################################################################################
# TunnelStopErrorクラス
# 閉鎖の確認に失敗した理由を固定文だけで呼出し元へ返す。
######################################################################################################################################################
class TunnelStopError(SetupError):
    pass


######################################################################################################################################################
# stop_routes 関数
# 先行指示が失敗したらゲームと並行してクラスタを再照合し、残り時間で再指示する。
######################################################################################################################################################
def stop_routes(settings, state, deadline, *, ordinary=False, guards=None):
    ##################################################################################################################################################
    # scale 関数
    # 先行指示は10秒、最初の再指示は20秒、その後は閉鎖期限まで待てる。
    ##################################################################################################################################################
    def scale(first=False):
        nonlocal deadline
        limit = 10 if first else 90
        cap = 20
        while time.monotonic() < deadline:
            try:
                with time_limit(lambda: min(limit, deadline - time.monotonic()), per_command=cap):
                    if not first or guards is not None:
                        tunnel_owner(state)
                    kubectl('-n', 'cloudflare', 'scale', 'deployment/cloudflare', '--replicas=0')
            except TunnelStopError:
                raise
            except (Exception, KeyboardInterrupt):
                if first:
                    return False
                cap = None
                time.sleep(max(0, min(3, deadline - time.monotonic())))
                continue
            if ordinary:
                deadline += 600 - 90
            return True
        raise TunnelStopError('Tunnelの停止指示が期限を過ぎました')

    ##################################################################################################################################################
    # game 関数
    # 各通信の上限は10秒とし、停止確認に30秒を残す。
    ##################################################################################################################################################
    def game():
        nonlocal game_end
        try:
            with time_limit(lambda: min(10, deadline - 30 - time.monotonic())):
                game_access(settings, 'close')
                remaining(1)
        finally:
            game_end = time.time()

    game_end = None
    actions = {'game': game}
    failed = []
    try:
        if not scale(first=True):
            actions['tunnel'] = scale
    except TunnelStopError:
        failed.append('tunnel')
    actions.update(guards or {})
    try:
        with time_limit(lambda: min(40, deadline - 30 - time.monotonic())):
            failed.extend(parallel_failures(actions))
    except (Exception, KeyboardInterrupt):
        failed.extend(actions)
    return deadline, failed, game_end or time.time()


######################################################################################################################################################
# close 関数
# 実際の接続とGit資材を閉じ、停止途中からの再実行でも最初の自動同期設定へ戻す。
# @param  settings           : Git反映に使う設定
# @param  home               : 状態記録を置くホーム
# @param  ordinary           : 手動停止と未完了の再試行では真
# @param  deadline           : 停止の事前確認から数えた期限
# @return なし
# @note   別のApplicationへ置き換わっていれば停止する。
######################################################################################################################################################
def close(settings, home, *, ordinary=False, deadline=None):
    began = time.time()
    if deadline is None:
        deadline = time.monotonic() + 90
    failures = []
    state = home / '.local/state/linux-setup'
    deadline, failed, game_end = stop_routes(settings, state, deadline, ordinary=ordinary)
    if 'game' in failed:
        failures.append('ゲームの閉鎖に失敗しました')
    with time_limit(lambda: deadline - time.monotonic()):
        try:
            if 'tunnel' in failed:
                raise TunnelStopError('Tunnelの停止指示を確認できません')
            close_tunnel(settings, home, deadline)
        except TunnelStopError as error:
            failures.append(str(error))
        except Exception:
            failures.append('Tunnelの停止または停止状態の保存に失敗しました')
        tunnel_end = time.time()
        if failures:
            save_closure(settings, home, began, game_end, tunnel_end, failures)
            raise SetupError('\n'.join(failures) + '\nunpublishを再実行してください')
        from network.timed_publication import finish
        from confirmation.run.confirmation_capture import observe
        from orchestrate import recover_generated
        timer = state / 'publication-test.json'
        run = observe(lambda: json.loads(timer.read_bytes())['run']) if timer.is_file() else None
        finish(settings, state)
        recover_generated()
        remaining(1)
        for name in ('published', 'cloudflare-close.json'):
            (state / name).unlink(missing_ok=True)
        save_closure(settings, home, began, game_end, tunnel_end, failures, run)


######################################################################################################################################################
# save_closure 関数
# 閉鎖操作の終了時刻を外からの遮断確認と分けて記録する。
######################################################################################################################################################
def save_closure(settings, home, began, game_end, tunnel_end, failures, run=None):
    from confirmation.run import confirmation_capture as capture
    folder = home / '.local/state/linux-setup'
    sample = capture.start(settings, folder, 'R09-03', run=run)
    values = dict(ordinary_closures=2 - len(failures), requested=began, game_end=game_end, tunnel_end=tunnel_end)
    capture.finish(settings, folder, sample, values)


######################################################################################################################################################
# tunnel_empty 関数
# 終了中のPodも数え、登録したTunnelの接続一覧を確認する。
######################################################################################################################################################
def tunnel_empty(settings):
    import base64
    from network import cloudflare_initial as cloud
    pods = command(['kubectl', 'get', 'pods', '-n', 'cloudflare', '-l', 'app=cloudflare', '-o', 'json'], timeout=remaining(4))
    items = json.loads(pods.stdout)['items']
    if not isinstance(items, list) or not settings.get('features', {}).get('cloudflare', True) or cloud.validate(settings):
        raise ValueError('Tunnelの対象を確認できません')
    token = json.loads(base64.b64decode(settings['app_secrets']['cloudflare']['token'], validate=True))
    rows = cloud.api(settings, f"/accounts/{token['a']}/cfd_tunnel/{token['t']}/connections", timeout=remaining(4))
    if not isinstance(rows, list):
        raise ValueError('接続一覧がありません')
    return not items and not rows


######################################################################################################################################################
# wait_tunnel 関数
# 停止の登録と並行し、期限内にPodと接続が共に消えた場合だけ完了を知らせる。
######################################################################################################################################################
def wait_tunnel(settings, limit, done):
    while time.monotonic() < limit:
        try:
            with time_limit(lambda: limit - time.monotonic()):
                if tunnel_empty(settings) and time.monotonic() < limit:
                    done.set()
                    return
        except Exception:
            pass
        time.sleep(max(0, min(1, limit - time.monotonic())))


######################################################################################################################################################
# notify_failure 関数
# 元の失敗を残し、緊急停止と通知を試みる。
######################################################################################################################################################
def notify_failure(settings, state, subject='公開失敗時'):
    try:
        from confirmation.external.confirmation_external import emergency
        emergency(settings, state, subject=subject)
    except Exception:
        stop_message('緊急停止と通知を確認できません。unpublishを再実行してください', file=sys.stderr)


######################################################################################################################################################
# close_tunnel 関数
# ゲームの成否とは独立してTunnelの停止と停止状態の保存を行う。
######################################################################################################################################################
def close_tunnel(settings, home, deadline=None, *, emergency=False):
    import threading
    if deadline is None:
        deadline = time.monotonic() + 90
    # Gitの停止反映より先に接続を止め、反映が済むまで自動同期も保留する。
    from game.minecraft.minecraft_initial import patch_resource
    record = home / '.local/state/linux-setup/cloudflare-close.json'
    if emergency:
        import base64
        from network import cloudflare_initial as cloud
        tunnel_owner(record.parent)
    app = resource('application', 'cloudflare', 'argocd')
    if record.is_symlink():
        raise SetupError('停止の記録がリンクです')
    if not record.exists():
        private_write(record, json.dumps({'uid': app['metadata']['uid'], 'automated': app['spec'].get('syncPolicy', {}).get('automated')}))
    saved = json.loads(record.read_text())
    if not saved['uid'] or saved['uid'] != app['metadata']['uid']:
        raise SetupError('停止対象のCloudflare Applicationが前回と違います')
    try:
        patch_resource('application', 'cloudflare', 'argocd', {'metadata': {'uid': saved['uid']}, 'spec': {'syncPolicy': {'automated': None}}})
    finally:
        kubectl('-n', 'cloudflare', 'scale', 'deployment/cloudflare', '--replicas=0')
    if emergency:
        if not settings.get('features', {}).get('cloudflare', True) or cloud.validate(settings):
            raise SetupError('緊急遮断のTunnelの設定を確認できません')
        token = json.loads(base64.b64decode(settings['app_secrets']['cloudflare']['token'], validate=True))
        item = cloud.api(settings, f"/accounts/{token['a']}/cfd_tunnel/{token['t']}", timeout=remaining(4))
        if item.get('id') != token['t'] or item.get('config_src') != 'cloudflare' or item.get('deleted_at'):
            raise SetupError('緊急遮断のTunnelの登録が違います')
        done = threading.Event()
        wait_tunnel(settings, deadline, done)
        if not done.is_set():
            raise SetupError('緊急遮断後のTunnelの停止を確認できません')
        return
    done = threading.Event()
    observer = threading.Thread(target=wait_tunnel, args=(settings, deadline, done), daemon=True)
    try:
        observer.start()
    except RuntimeError:
        observer = None
    pinned = app['spec'].get('source', {}).get('targetRevision')
    if pinned in (None, 'main', 'HEAD'):
        pinned = app.get('status', {}).get('sync', {}).get('revision')
    failures = []
    try:
        with time_limit(lambda: deadline - time.monotonic()):
            revision = register_stop(settings, home, pinned)
            sync_revision(timeout=remaining(600), revision=revision)
    except Exception:
        failures.append('停止の登録または同期に失敗しました')
    if observer:
        observer.join(max(0, deadline - time.monotonic()))
    if not done.is_set():
        failures.append('TunnelのPodと接続の消滅を期限内に確認できません')
    if failures or time.monotonic() >= deadline:
        raise TunnelStopError('、'.join(failures) or 'Tunnelの閉鎖期限を過ぎました')
    patch_resource('application', 'cloudflare', 'argocd', {'metadata': {'uid': saved['uid']}, 'spec': {'syncPolicy': {'automated': saved['automated']}}})
    current = resource('application', 'cloudflare', 'argocd')
    sync = current['status']['sync']
    deployment = resource('deployment', 'cloudflare', 'cloudflare')
    counts = [deployment['spec']['replicas']]
    counts.extend(deployment['status'].get(key, 0) for key in ('replicas', 'readyReplicas', 'availableReplicas', 'updatedReplicas', 'terminatingReplicas'))
    if (
        current['metadata']['uid'] != saved['uid'] or current['spec']['source']['targetRevision'] != revision
        or sync['revision'] != revision or sync['status'] != 'Synced' or current.get('operation')
        or any(type(count) is not int or count != 0 for count in counts)
        or not tunnel_empty(settings) or time.monotonic() >= deadline
    ):
        raise SetupError('自動同期を戻した後のTunnelの停止を確認できません')


######################################################################################################################################################
# sync_revision 関数
# Cloudflare Applicationを指定したcommitへ同期し、その版の完了だけを成功とする。
# @param  timeout            : 同期待機の上限秒数
# @param  revision           : 停止用commit。省略時は現在のHEAD
# @return 値 : 同期できたcommit ID。別の同期・失敗・時間切れはSetupError
######################################################################################################################################################
def sync_revision(timeout=600, *, revision=None):
    from game.minecraft.minecraft_initial import patch_resource
    deadline = time.monotonic() + timeout
    revision = revision or command(['git', 'rev-parse', 'HEAD'], cwd=ROOT).stdout.decode().strip()
    if not re.fullmatch(r'[a-f0-9]{40}', revision):
        raise SetupError('公開資材のcommitを確認できません')
    app = resource('application', 'cloudflare', 'argocd')
    operation = app.get('operation')
    if operation and operation.get('sync', {}).get('revision') != revision:
        raise SetupError('Cloudflare Applicationで別の同期が進行中です')
    patch_resource('application', 'cloudflare', 'argocd', {'spec': {'source': {'targetRevision': revision}}})
    if not operation:
        patch_resource('application', 'cloudflare', 'argocd', {'operation': {'sync': {'revision': revision, 'prune': False}}})
    while time.monotonic() < deadline:
        status = resource('application', 'cloudflare', 'argocd').get('status', {})
        operation = status.get('operationState', {})
        if operation.get('syncResult', {}).get('revision') == revision and operation.get('phase') in ('Failed', 'Error'):
            raise SetupError('Cloudflare Applicationの指定commitの同期に失敗しました')
        sync = status.get('sync', {})
        if sync.get('status') == 'Synced' and sync.get('revision') == revision and operation.get('phase') != 'Running':
            return revision
        time.sleep(max(0, min(3, deadline - time.monotonic())))
    raise SetupError('Cloudflare Applicationの指定commitの同期が時間切れになりました')


######################################################################################################################################################
# preflight 関数
# 現在の証跡、アプリ、Minecraft、Tunnel、ネットワーク境界、内部HTTPを順に検査する。
# @param  settings           : 検査対象の設定
# @param  state              : 初期設定と復元の記録先
# @return なし
# @note   どれか1つでも失敗したら後続へ進まない。
######################################################################################################################################################
def preflight(settings, state):
    from confirmation.run import confirmation_capture as capture
    from network import public_security
    policy = capture.start(settings, state, 'policy')
    prior = capture.observe(public_security.forwarding, settings) if policy else None
    ticket = capture.start(settings, state, 'S02-06')
    snat = capture.start(settings, state, 'S08-06')
    verify_node_boundary(settings)
    verify_security(settings)
    from game.minecraft.minecraft_initial import verify_runtime
    game_access(settings, 'closed')
    evidence(settings, state)
    verify_cluster(settings, state)
    for check in (homepage, navidrome, grafana):
        check(settings, verify_only=True)
    verify_runtime()
    prepare(settings, verify_only=True, state=state)
    try:
        result = boundary(settings)
    except SetupError as error:
        if getattr(error, 'boundary_exit', None) in (31, 32):
            capture.finish(settings, state, ticket, dict(violation=True, exit_code=error.boundary_exit))
        raise
    capture.finish(settings, state, ticket, result)
    if isinstance(result, dict) and any(set(row['probe']['listening']) != set(row['probe']['denied']) for row in result['placements'].values()):
        raise SetupError('公開境界の待受を確認できません')
    internal_http(settings)
    if policy and isinstance(result, dict):
        from confirmation.run.confirmation_criteria import evaluate
        result['boundary'] = capture.observe(evaluate, 'S02-06', result, settings)
        capture.observe(public_security.observed, settings, state, policy, snat, result, prior)
        return result['boundary']


######################################################################################################################################################
# rehearsal_identity 関数
# 練習対象を設定ファイルと公開manifestの内容で識別する。
# @return 値                  : 両ファイルのSHA-256を持つ辞書
######################################################################################################################################################
def rehearsal_identity():
    return {
        'settings_sha256': hashlib.sha256(SETTINGS.read_bytes()).hexdigest(),
        'manifest_sha256': hashlib.sha256(MANIFEST.read_bytes()).hexdigest()
    }


######################################################################################################################################################
# require_rehearsal 関数
# 現在と同じ設定・公開manifestで練習済みであることを要求する。
# @param  state              : 練習記録の保存先
# @return なし
# @note   記録の欠落または内容の変更時はSetupError。
######################################################################################################################################################
def require_rehearsal(state):
    record = state / 'publish-rehearsed.json'
    if not record.is_file() or json.loads(record.read_text(encoding='utf-8')) != rehearsal_identity():
        raise SetupError('現在の設定と公開資材で公開前の練習を完了してください')


######################################################################################################################################################
# require_confirmation 関数
# 現在の設定で自動確認を完了した記録だけを、公開前の合格として扱う。
######################################################################################################################################################
def require_confirmation(state, settings, *, timed=False):
    import os
    approval = os.environ.get('LINUX_EXTERNAL_APPROVAL') if timed else None
    record = state / 'confirmation-ready.json'
    if approval is not None:
        if not re.fullmatch('[0-9a-f]{32}', approval):
            raise SetupError('外部試験の承認記録を確認できません')
        record = state / ('confirmation-external-' + approval + '.json')
    if not record.is_file() or record.is_symlink() or record.stat().st_mode & 0o077:
        raise SetupError('現在の設定で確認試験を完了してください')
    from confirmation.run.confirmation_suite import identity; from confirmation.run.confirmation_suite import permit
    saved = json.loads(record.read_text(encoding='utf-8'))
    permit(saved, identity(), saved.get('approved_unknown', []), timed=timed, settings=settings)


######################################################################################################################################################
# rehearse 関数
# 公開を閉じたまま事前検査を行い、replicas変更の差分と練習済みの記録だけを保存する。
# @param  settings           : 検査対象の設定
# @param  state              : 所有者限定で記録する保存先
# @return なし
# @note   失敗時に古い練習済み記録を使わせない。
######################################################################################################################################################
def rehearse(settings, state):
    from apps import publication_closed
    from core.private_output import check_public_values
    (state / 'publish-rehearsed.json').unlink(missing_ok=True)
    publication_closed(settings)
    preflight(settings, state)
    before = MANIFEST.read_text(encoding='utf-8')
    after, matches = re.subn(r'(?m)^  replicas: 0$', '  replicas: 1', before)
    if matches != 1:
        raise SetupError('公開前のreplicasが0ではありません')
    check_public_values(after.encode(), settings)
    name = MANIFEST.relative_to(ROOT).as_posix()
    patch = ''.join(difflib.unified_diff(before.splitlines(True), after.splitlines(True), fromfile='a/' + name, tofile='b/' + name))
    private_write(state / 'publish-preview.patch', patch)
    publication_closed(settings)
    private_write(state / 'publish-rehearsed.json', json.dumps(rehearsal_identity()))
    print('公開前の練習が完了しました。差分は所有者限定で保存し、Gitと外部公開は変更していません', flush=True)


######################################################################################################################################################
# publish 関数
# 全事前条件と対話確認がそろった場合に公開し、公開後の同期とHTTP応答を検証する。
# @param  settings           : 公開対象の設定
# @param  state              : 完了記録の保存先
# @param  minutes            : 試験公開の上限分数。Noneなら時間を制限しない
# @param  external_access    : 承認された外部試験用の設定ファイル
# @return なし
# @note   拒否・検査失敗でSetupError、公開後の失敗では閉鎖を試みる。
######################################################################################################################################################
def publish(settings, state, minutes=None, *, external_access=None):
    from orchestrate import publish_generated, require_current, generated_changes
    from apps import publication_closed
    if stopping(state):
        raise SetupError('前の停止が未完了です。unpublishを再実行してください')
    require_current()
    publication_closed(settings)
    boundary_ok = preflight(settings, state)
    require_rehearsal(state)
    require_confirmation(state, settings, timed=minutes is not None)
    if external_access is not None:
        from confirmation.external.confirmation_external import validate_access, hosted_run
        from confirmation.external.confirmation_external_repository import preflight as check_repository, source_names
        from game.minecraft.bedrock_address import addresses
        access = load_settings(external_access)
        access['source_names'] = source_names(settings)
        validate_access(access)
        check_repository(access, state)
        game = addresses(settings)[1].split(':')[0]
    print('作業者が確認試験と鍵の保存の記録を照合した後、公開開始を承認してください。', flush=True)
    if not sys.stdin.isatty() or input('公開Web 4件・本人確認付き管理10件とMinecraftを公開する場合は OPEN と入力してください: ') != 'OPEN':
        raise SetupError('公開開始の最終確認がないため停止しました')
    try:
        if minutes is not None:
            from network.timed_publication import arm
            deadline = arm(settings, state, minutes)
        from network.cloudflare_access import before_open
        before_open(settings, state)
        with generated_changes():
            set_replicas(1)
            from network.external_monitor import write_intent
            write_intent('open', minutes)
            publish_generated(settings, Path.home())
        sync_revision()
        kubectl('-n', 'cloudflare', 'rollout', 'status', 'deployment/cloudflare', '--timeout=300s')
        from confirmation.run import confirmation_capture as capture
        ticket = capture.start(settings, state, 'placement')
        calico_pools.live(settings, opened=True)
        wait_public_http(settings)
        from network.cloudflare_access import monitor
        monitor(settings, state)
        if minutes is None:
            production = game_access(settings, 'open')
        else:
            game_access(settings, 'open', deadline)
        if external_access is not None:
            plan = {'game': game, 'web': {}, 'deadline': time.time() + 300, 'open': True, 'full': False}
            try:
                reached = hosted_run(access, plan, state)['W08-03']
            except Exception as error:
                raise SetupError('外部試験が完了しません。試験先の後片付けと転送3件を確認してください') from error
            if reached != 'OK':
                raise SetupError('ゲームが外から応答しません。転送3件と転送先IPを確認してください')
            game_access(settings, 'opened')
        if minutes is None:
            production['settings_sha256'] = hashlib.sha256(SETTINGS.read_bytes()).hexdigest()
            private_write(state / 'production-published.json', json.dumps(production))
            private_write(state / 'published', production['session'])
        else:
            private_write(state / 'published', datetime.datetime.now(datetime.timezone.utc).isoformat())
    except (Exception, KeyboardInterrupt):
        try:
            close(settings, Path.home())
        except (Exception, KeyboardInterrupt):
            notify_failure(settings, state)
            stop_message('公開後の停止も完了できませんでした。unpublishでゲームとTunnelの閉鎖を確認してください', file=sys.stderr)
        raise
    if ticket:
        from network import public_security
        capture.observe(public_security.placements, settings, state, ticket, boundary_ok)
    if external_access is not None:
        print('外部回線からゲームのTCP2件とUDP1件の応答を確認しました', flush=True)
    else:
        print('公開設定を反映しました。ゲームの外部到達は未確認です。別回線で確認し、失敗時は停止して転送3件を確認してください', flush=True)


######################################################################################################################################################
# main 関数
# 管理ノードで運用ロックを取り、保守中でないことを確かめて指定の公開操作を実行する。
# @return なし
# @note   対象違い・同時実行・検査失敗は例外で停止する。
######################################################################################################################################################
def main():
    import fcntl
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('publish', 'publish-rehearsal', 'unpublish', 'boundary-check', 'recover-game', 'refresh-gateway'))
    parser.add_argument('--gateway-mac')
    parser.add_argument('--test-minutes', type=int, choices=range(1, 61), metavar='1..60')
    parser.add_argument('--external-access', type=Path)
    parser.add_argument('--approved-external', action='store_true')
    args = parser.parse_args()
    if (args.action == 'refresh-gateway') != bool(args.gateway_mac):
        parser.error('refresh-gatewayには--gateway-macを指定してください')
    if args.external_access or args.approved_external:
        if args.action != 'publish' or args.test_minutes is not None or not (args.external_access and args.approved_external):
            parser.error('本公開の外部確認には--external-accessと--approved-externalの両方が必要です')
    if args.test_minutes is not None and args.action != 'publish':
        parser.error('--test-minutesはpublishだけに指定できます')
    settings = load_settings(SETTINGS)
    require_controller(settings)
    state = Path.home() / '.local/state/linux-setup'
    configure_diagnostics(settings, state / 'logs')
    from maintenance.recovery_guest import gate
    gate(args.action)
    if args.action == 'recover-game':
        from security.node_guard_control import retry
        retry(settings, state)
        return
    import os
    external = args.action == 'unpublish' and os.environ.get('LINUX_EXTERNAL_STOP') == '1'
    temporary = args.test_minutes is not None or (state / 'publication-test.json').is_file() or external
    automatic = os.environ.get('LINUX_TIMED_STOP') == '1' and not stopping(state)
    deadline = time.monotonic() + 90
    with ExitStack() as stack:
        try:
            if args.action == 'unpublish':
                request = request_stop(state)
            lock = stack.enter_context((state / 'running.lock').open('a'))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.action == 'unpublish':
                with time_limit(lambda: min(10, deadline - time.monotonic())):
                    verify_cluster(settings, state, require_workers=False)
            else:
                from core.automation_runtime import require_no_maintenance
                require_no_maintenance(state)
                if (state / 'publication-test.json').exists():
                    raise SetupError('前の時限公開をunpublishで閉じてから再実行してください')
                verify_cluster(settings, state, require_workers=True)
        except (Exception, KeyboardInterrupt) as error:
            if args.action == 'unpublish':
                notify_failure(settings, state, '時限公開' if temporary else '通常公開')
                raise SetupError('停止前の排他、記録またはクラスタの確認に失敗しました。unpublishを再実行してください') from error
            raise
        started = datetime.datetime.now(datetime.timezone.utc).timestamp()
        if args.action == 'refresh-gateway':
            game_access(settings, 'refresh', mac=args.gateway_mac.lower())
        elif args.action == 'publish':
            publish(settings, state, args.test_minutes, external_access=args.external_access)
        elif args.action == 'publish-rehearsal':
            rehearse(settings, state)
        elif args.action == 'unpublish':
            try:
                close(settings, Path.home(), ordinary=not external and not automatic, deadline=deadline)
                # 遮断と結果保存の後で復旧を待ち、後発の停止要求は残す。
                with (state / 'game-recovery.lock').open('a') as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    pending = state / 'game-stopping'
                    if pending.is_symlink() or not pending.is_file():
                        raise SetupError('停止の印を確認できません')
                    if pending.read_text() == request:
                        pending.unlink()
            except (Exception, KeyboardInterrupt):
                notify_failure(settings, state, '時限公開' if temporary else '通常公開')
                raise
        else:
            boundary(settings)
        if args.action == 'refresh-gateway' or (args.action == 'publish' and args.test_minutes is None):
            from maintenance.recurring import observe
            observe(settings, state, args.action, started=started)
        if args.action in ("publish", "unpublish") and not temporary:
            from confirmation.run.confirmation_automatic import after
            after(settings, state, args.action, {"started": datetime.datetime.now(datetime.timezone.utc).timestamp()})


if __name__ == '__main__':
    try:
        main()
    except SetupError as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
    except KeyboardInterrupt:
        print('公開処理を中断しました。公開を始めていた場合は閉鎖の結果を確認してください', file=sys.stderr)
        raise SystemExit(130)
    except Exception:
        print('公開処理を停止しました。秘密を含む詳細は表示しません', file=sys.stderr)
        raise SystemExit(1)
