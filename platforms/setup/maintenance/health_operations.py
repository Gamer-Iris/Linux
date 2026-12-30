######################################################################################################################################################
# ファイル   : health_operations.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Unattended health checks through Kubernetes credentials and the fixed SSH mesh."""
import calendar
import hashlib
import json
import re
import shlex
import time

from apps import resource, verify_cluster
from core.automation_runtime import command, private_write, remaining
from core.operations_runtime import Remote
from security.ssh_keys import SetupError




DISK_THRESHOLD_PCT = 80

WARNING_QUERY = """python3 - <<'PY'
import hashlib,json,pathlib,socket
p=pathlib.Path('/var/lib/linux-setup-baseline')
f=p/'unmanaged.json'
v=json.loads(f.read_text()) if f.exists() else {}
pending=(p/'checkpoint-pending.json').exists()
result={'active':pending or any(v.values()),'fingerprint':hashlib.sha256(json.dumps([v,pending],sort_keys=True).encode()).hexdigest()}
if socket.gethostname().split('.')[0] in ('pve-01','pve-02','pve-03'):
    base=pathlib.Path('/var/lib/linux-setup/recovery')
    program,proof=base/'reader.py',base/'proof.json'
    try:
        for path in (base,program,proof):
            if path.resolve()!=path or path.stat().st_uid!=0 or path.stat().st_mode & 0o077:
                raise ValueError()
        if not program.is_file() or not proof.is_file():
            raise ValueError()
        data=proof.read_bytes()
        info=json.loads(data)
        result['reader']={
            'program':hashlib.sha256(program.read_bytes()).hexdigest(),'proof':hashlib.sha256(data).hexdigest(),
            'version':info['version'],'run':info['run'],'full':info['full'],'uid':info['uid']
        }
    except (OSError,ValueError,KeyError,TypeError):
        result['reader']=None
print(json.dumps(result))
PY
"""


######################################################################################################################################################
# reader_issue 関数
# 配布した実体・照合値・UIDと日次36時間、全退避8日の上限を調べる。
######################################################################################################################################################
def reader_issue(state, actual, *, check_age=True, check_version=True):
    from backup.backup_store import reader_program, RUN_PATTERN
    if not isinstance(actual, dict):
        return '配布なし・権限不正'
    try:
        version = hashlib.sha256(reader_program()).hexdigest()
        if check_version and (actual['program'] != version or actual['version'] != version):
            return '版不一致'
        target = json.loads((state / 'reader-target.json').read_text())
        if actual['uid'] != (state / 'cluster-uid').read_text().strip() or actual['proof'] != target['sha256']:
            return '照合値不一致'
        full = (state / 'latest-full-backup').read_text().strip()
        latest = max([full] + [p.read_text().strip() for p in (state / 'latest-backup', state / 'latest-degraded-backup') if p.is_file()])
        if actual['full'] != full or actual['run'] != latest or target['run'] != latest:
            return '最新世代未配布'
        for name, limit in (('run', 36 * 3600), ('full', 8 * 86400)):
            value = actual[name]
            if not re.fullmatch(RUN_PATTERN, value):
                return '世代不正'
            age = time.time() - calendar.timegm(time.strptime(value[:16], '%Y%m%dT%H%M%SZ'))
            if check_age and not -300 <= age <= limit:
                return '日次期限外' if name == 'run' else '全退避期限外'
    except (OSError, ValueError, KeyError, TypeError, SetupError):
        return '記録不明'
    return None


######################################################################################################################################################
# disk_usage 関数
# dfの各使用率を厳密に読み、どのファイルシステムも閾値未満であることを確認する。
# @param  raw                : LC_ALL=Cのdf --output=pcentのバイト列
# @return 値                  : 読み込んだ使用率の最大値
# @error 数値以外、応答不足、80%以上の使用率。
######################################################################################################################################################
def disk_usage(raw):
    rows = raw.decode('ascii').splitlines()
    if len(rows) < 2:
        raise SetupError('ディスク使用率の応答がありません')
    values = []
    for row in rows[1:]:
        if not re.fullmatch(r'\s*\d{1,3}%\s*', row):
            raise SetupError('ディスク使用率を数値として確認できません')
        value = int(row.strip().rstrip('%'))
        if not 0 <= value < DISK_THRESHOLD_PCT:
            raise SetupError('ディスク使用率が閾値以上です')
        values.append(value)
    return max(values)


######################################################################################################################################################
# degraded_issue 関数
# 移設中の退避が日次の期限に収まるかを確認する。
######################################################################################################################################################
def degraded_issue(state):
    from backup.backup_store import RUN_PATTERN
    path = state / 'latest-degraded-backup'
    try:
        if not path.is_file() or path.is_symlink():
            return '縮退退避の記録なし'
        value = path.read_text().strip()
        if not re.fullmatch(RUN_PATTERN, value):
            return '縮退退避の世代不正'
        age = time.time() - calendar.timegm(time.strptime(value[:16], '%Y%m%dT%H%M%SZ'))
        if age < -300:
            return '縮退退避の世代不正'
        if age > 36 * 3600:
            return '縮退退避が36時間を超過'
    except (OSError, ValueError, OverflowError):
        return '縮退退避の世代不正'
    return None


######################################################################################################################################################
# check 関数
# 対象クラスタの基盤、アプリ、OS、CephとMinecraftを一通り検査する。
# @param  settings           : 対象hostと管理用Serviceを含む設定
# @param  state              : 初期構築の所有記録の保存先
# @param  measurement        : 公開待ちの前の稼働確認時刻を返す記録先
# @return なし
# @note   稼働異常は例外にし、管理記録の警告は記録・通知して続行する。
######################################################################################################################################################
def check(settings, state, *, measurement=None):
    from network.cloudflare_access import monitor
    from maintenance.recovery_guest import displaced
    from maintenance.recovery_delivery import issues
    path = state / 'confirmation-emergency.json'
    if path.is_file() and not path.is_symlink():
        try:
            record = json.loads(path.read_bytes())
            if record.get('pending'):
                security_notify(settings, 'confirmation', 'FAILED', '公開の閉鎖に失敗した記録があります。未遮断なら物理機からincident_isolation.py incident-isolateを実行してください')
                if json.loads(path.read_bytes()) == record:
                    private_write(path, json.dumps(dict(record, pending=False)))
        except Exception:
            print('緊急遮断の通知が未達です。次のhealthで再送します。', flush=True)
    remote = Remote(settings)
    reduced = displaced()
    if reduced:
        settings = dict(settings, appnotice={})
        issue = degraded_issue(state)
        if issue:
            from backup.degraded import notice
            notice(settings, state, 'health', 'WARNING', issue)
    problems = issues(remote, reduced)
    if problems:
        security_notify(settings, 'recovery', 'WARNING', '、'.join(problems))
        print('、'.join(problems), flush=True)
    monitor(settings, state)
    verify_cluster(settings, state)
    releases = json.loads(command(['helm', 'list', '--all-namespaces', '--all', '-o', 'json']).stdout)
    if not releases or any(item.get('status') != 'deployed' for item in releases):
        raise SetupError('Helmのreleaseが正常ではありません')
    service = resource('service', 'argocd-server', 'argocd')
    addresses = {item.get('ip') for item in service.get('status', {}).get('loadBalancer', {}).get('ingress', [])}
    if settings['network']['service_ips']['argocd'] not in addresses:
        raise SetupError('Argo CDの管理用Serviceを確認できません')
    apps = resource('applications', namespace='argocd')['items']
    from maintenance.optional_services import services
    expected = set(services(settings, ('homepage', 'navidrome', 'minecraft', 'monitoring', 'mariadb-phpmyadmin')))
    if settings.get('features', {}).get('cloudflare', True):
        expected.add('cloudflare')
    if not expected <= {item['metadata']['name'] for item in apps}:
        raise SetupError('必要なApplicationが不足しています')
    if any(item.get('status', {}).get('sync', {}).get('status') != 'Synced' or item.get('status', {}).get('health', {}).get('status') != 'Healthy' for item in apps):
        raise SetupError('Applicationの同期または稼働状態が正常ではありません')
    warnings = {}
    for name in sorted(remote.hosts):
        if reduced and name == 'pve-01':
            continue
        if name.startswith('pve-'):
            status = json.loads(remote.run(name, WARNING_QUERY, read_only=True).stdout)
            if name in ('pve-01', 'pve-02', 'pve-03'):
                issue = reader_issue(state, status.get('reader'))
                if issue:
                    warnings[name + ' 復旧ツール' + issue] = issue
            if status['active']:
                warnings[name] = status['fingerprint']
        if name == 'pve-06':
            remote.run(name, 'test ! -e /etc/sudoers.d/linux-setup-key-registration && test ! -L /etc/sudoers.d/linux-setup-key-registration && test ! -e /run/linux-setup-key-registration\n', read_only=True)
        disk_usage(remote.run(name, 'LC_ALL=C df --output=pcent -x tmpfs -x devtmpfs\n', read_only=True).stdout)
        if name.startswith('ubuntu-'):
            result = remote.run(name, 'systemctl is-active kubelet\n', read_only=True).stdout.strip()
            if result != b'active':
                raise SetupError('kubeletが正常ではありません: ' + name)
    from maintenance.update_operations import ceph
    if not reduced:
        ceph(remote)
        for name in ('pve-02', 'pve-03'):
            try:
                remote.run(name, 'python3 -B /var/lib/linux-setup/incident_isolation.py sample\n', timeout=60)
            except Exception:
                notify(settings, 'health', 'WARNING', name + ' の移設先容量を未測定')
    from game.minecraft.minecraft_initial import verify_runtime
    verify_runtime()
    from security.node_guard_control import wait_production
    if reduced:
        if warnings:
            notify(settings, 'health', 'WARNING', '、'.join(sorted(warnings)))
        notify(settings, 'health', 'WARNING', '移設中のため01・全体Ceph・公開の照合を保留')
        return
    # 公開待ちが終わった時刻と基盤・アプリが正常になった時刻を区別する。
    if measurement is not None:
        measurement['healthy_at'] = time.time()
    wait_production(settings, state)
    record_warnings(settings, state, warnings)
    print('Helm、Argo CD、3 node、9台のディスク、kubelet、Ceph、Minecraftの検査が完了しました', flush=True)


######################################################################################################################################################
# notify 関数
# 登録済みhostのappNoticeへ、秘密を含まない処理名と状態だけを送る。
# @param  settings           : appnoticeの有効化と接続先を含む設定
# @param  action             : 英小文字とハイフンで表す処理名
# @param  status             : START、ENDなど許可された通知状態
# @param  details            : 秘密を含まない通知の補足
# @param  receipt            : 同じ通知の再取得結果を返すか
# @return なし
# @note   appNotice無効時もhealthと退避の失敗はDiscordの設定に従う。
# @error 通知形式や接続先が不正、または通知コマンドが失敗した場合。
######################################################################################################################################################
def notify(settings, action, status, details='', receipt=False):
    from maintenance.recovery_guest import displaced
    if displaced() and not receipt:
        if status != 'START':
            try:
                security_notify(dict(settings, appnotice={'enabled': False}), action, status if status in ('FAILED', 'END') else 'WARNING', details)
            except Exception:
                if action in ('security-health', 'ssh-login'):
                    raise
                print('移設中の通知が未完了です', flush=True)
        return
    if not settings.get('appnotice', {}).get('enabled', False):
        if (status == 'FAILED' and action in ('health', 'backup', 'backup-minecraft')) or (action == 'restore-monthly' and status in ('FAILED', 'END')):
            return security_notify(settings, action, status, details)
        return
    if not re.fullmatch(r'[a-z-]+', action) or status not in ('START', 'END', 'FAILED', 'WAITING', 'LOW_SPACE', 'RECOVERED', 'WARNING'):
        raise SetupError('通知の形式が正しくありません')
    remote = Remote(settings)
    configured = settings['appnotice']
    targets = [name for name, host in remote.hosts.items() if host['ip'] == configured['ip'] and host['user'] == configured['username']]
    if len(targets) != 1:
        raise SetupError('appNoticeの対象は設定済みの9台の管理ユーザーから選んでください')
    script = 'set -eu\n[ "$(hostname -s)" = ' + targets[0] + ' ]\ncd "$HOME/Linux/platforms/appnotice"\npython3 ./appNotice.py linux-' + action + ' ' + status + ' ' + shlex.quote(details) + (' --receipt' if receipt else '') + '\n'
    result = command(remote.base(targets[0]) + ['bash -s'], data=script.encode(), timeout=60)
    if receipt:
        value = json.loads(result.stdout)
        if not str(value.get('id', '')).isdigit() or value.get('program') != 'linux-' + action or value.get('status') != status:
            raise SetupError('通知の受信記録が一致しません')
        return value


######################################################################################################################################################
# security_notify 関数
# セキュリティ通知はappNoticeが任意無効でも既存のDiscordへ直接送る。
######################################################################################################################################################
def security_notify(settings, action, status, details=''):
    if settings.get('appnotice', {}).get('enabled', False):
        if action == 'confirmation' and status == 'FAILED':
            return notify(settings, action, status, details, receipt=True)
        return notify(settings, action, status, details)
    if not settings.get('features', {}).get('discord', True):
        if action == 'confirmation' and status == 'FAILED':
            raise SetupError('緊急遮断の通知先が無効です')
        return
    import urllib.request
    url = settings.get('discord', {}).get('url', '')
    if not re.fullmatch(r'https://(?:discord.com|discordapp.com)/api/webhooks/[^\s]+', url):
        raise SetupError('セキュリティ通知先を確認できません')
    if not re.fullmatch(r'[a-z-]+', action) or status not in ('START', 'END', 'FAILED', 'WARNING', 'RECOVERED'):
        raise SetupError('セキュリティ通知の形式が正しくありません')
    request = urllib.request.Request(url, data=json.dumps({'content': 'linux-' + action + ' ' + status + (' ' + details if details else '')}).encode(), headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=remaining(20)) as response:
        if response.status not in (200, 204):
            raise SetupError('セキュリティ通知に失敗しました')


######################################################################################################################################################
# record_warnings 関数
# 未送達の警告は次回に再送し、同じ内容の再通知は送信成功から24時間空ける。
######################################################################################################################################################
def record_warnings(settings, state, warnings):
    if warnings:
        print('管理外の物または未完了の管理記録があります: ' + '、'.join(sorted(warnings)), flush=True)
    try:
        path = state / 'health-warnings.json'
        previous = json.loads(path.read_text()) if path.exists() else {}
        now = time.time()
        due = bool(warnings) and (warnings != previous.get('warnings') or now - previous.get('notified_at', 0) >= 86400 or previous.get('delivery') != 'sent')
        result = dict(previous, checked_at=now, warnings=warnings)
        if due:
            result['delivery'] = 'pending' if settings.get('appnotice', {}).get('enabled') else 'disabled'
        private_write(path, json.dumps(result, sort_keys=True))
        if due and result['delivery'] == 'pending':
            try:
                notify(settings, 'health', 'WARNING', '管理記録の警告: ' + '、'.join(sorted(warnings)))
                result.update(notified_at=time.time(), notified_warnings=warnings, delivery='sent')
            except Exception:
                result['delivery'] = 'failed'
                print('管理記録の警告を通知できませんでした。運用は続行します', flush=True)
            private_write(path, json.dumps(result, sort_keys=True))
    except (OSError, ValueError, SetupError):
        print('管理記録の警告の保存に失敗しました。運用は続行します', flush=True)


######################################################################################################################################################
# wait_healthy 関数
# 再起動・更新後だけ、上限まで読取りの稼働確認を繰り返す。
######################################################################################################################################################
def wait_healthy(settings, state, timeout=900, interval=15):
    import signal
    deadline = time.monotonic() + timeout
    previous = None
    last = '最初の稼働確認の応答待ち'

    ##################################################################################################################################################
    # expired 関数
    # 応答しない外部処理も含めて、Linuxの待機期限で中断する。
    ##################################################################################################################################################
    def expired(signum, frame):
        raise TimeoutError('health deadline')

    if hasattr(signal, 'setitimer'):
        previous = signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        while True:
            try:
                measurement = {}
                check(settings, state, measurement=measurement)
                return measurement.get('healthy_at')
            except SetupError as error:
                last = str(error)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('health deadline') from error
                print('アプリと基盤の起動を待っています: ' + last, flush=True)
                time.sleep(min(interval, remaining))
    except TimeoutError as error:
        raise SetupError('起動待ちが15分を超えました。最後の確認: ' + last) from error
    finally:
        if previous is not None:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
