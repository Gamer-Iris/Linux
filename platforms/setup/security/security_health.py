######################################################################################################################################################
# ファイル   : security_health.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""期限、退避の停止、一時的な変更の戻し忘れを値を表示せず検出する。"""
import datetime
import json
from pathlib import Path
import re
import time

from apps import resource
from core.automation_runtime import private_write
from security.ssh_keys import SetupError



DEADLINES = {'critical': 24 * 3600, 'high': 72 * 3600, 'medium': 14 * 86400, 'low': 30 * 86400}
INTENTIONALLY_SUSPENDED = {'minecraft-rcon-bluemap-reload'}


######################################################################################################################################################
# admin_issues 関数
# APIに接続せず、使用中と管理元の証明書だけを取り出して期限と一致を調べる。
######################################################################################################################################################
def admin_issues(settings, now):
    import base64
    import ssl
    from core.automation_runtime import command, privileged
    issues = {}
    certificates = []
    for name in ('kubeconfig', 'admin-conf'):
        args = ['kubectl', 'config', 'view', '--minify', '--raw']
        if name == 'admin-conf':
            args.extend(['--kubeconfig', '/etc/kubernetes/admin.conf'])
        args.extend(['-o', 'jsonpath={.users[0].user.client-certificate-data}'])
        try:
            data = command(args, timeout=15) if name == 'kubeconfig' else privileged(settings, args, timeout=15)
            cert = base64.b64decode(data.stdout, validate=True)
            end = command(['openssl', 'x509', '-noout', '-enddate'], data=cert, timeout=15).stdout.decode().strip()
            remaining = ssl.cert_time_to_seconds(end.removeprefix('notAfter=')) - now
            if remaining <= 30 * 86400:
                issues['credential-' + name] = 'high' if remaining <= 7 * 86400 else 'medium'
            certificates.append(cert)
        except Exception:
            issues['kubeconfig-unavailable'] = 'high'
    if len(set(certificates)) > 1:
        issues['kubeconfig-drift'] = 'high'
    return issues


######################################################################################################################################################
# local_issues 関数
# 期限不明を区別し、古い完了印や残った保守記録を警告へまとめる。
######################################################################################################################################################
def local_issues(settings, state, now):
    result = {}
    today = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).date()
    if settings.get('nodes', {}).get('control_plane'):
        result.update(admin_issues(settings, now))
    for key, value in (settings.get('security', {}).get('credential_expiry') or {}).items():
        if not value:
            continue
        remaining = (datetime.date.fromisoformat(value) - today).days
        if remaining <= 30:
            result['credential-' + key.replace('_', '-')] = 'high' if remaining <= 7 else 'medium'
    address = state / 'bedrock-address-scheduled.json'
    if address.is_file() and settings.get('applications', {}).get('minecraft', {}).get('public_ipv4', 'auto') == 'auto':
        status = json.loads(address.read_text())
        if status.get('last_failed', now) - status.get('failed_since', now) >= 3600:
            result['bedrock-ipv4'] = 'medium'
    if (state / 'operations-ready').exists():
        for label, names, limit in (
            ('backup-daily', ('latest-backup', 'latest-full-backup'), 36 * 3600),
            ('backup-weekly', ('latest-full-backup',), 8 * 86400),
            ('backup-minecraft', ('latest-minecraft-backup',), 8 * 3600),
            ('restore-monthly', ('monthly-restore-complete.json',) if (state / 'monthly-restore-complete.json').exists() else ('restore-verified.json',), 34 * 86400),
        ):
            times = [path.stat().st_mtime for name in names if (path := state / name).is_file() and not path.is_symlink()]
            if not times or now - max(times) > limit or max(times) > now + 300:
                result[label] = 'high'
    paths = list(state.glob('*-pending.json')) + list((state / 'minecraft').glob('*-pending.json'))
    paths += [state / name for name in ('cloudflare-close.json', 'minecraft-control.json') if (state / name).exists()]
    if paths:
        result['unfinished-maintenance'] = 'high'
    timed = state / 'publication-test.json'
    if timed.exists():
        result['temporary-publication'] = 'high'
    return result


######################################################################################################################################################
# cluster_issues 関数
# cordon、保守Pod、自動同期停止、予定外のCronJob停止を検出する。
######################################################################################################################################################
def cluster_issues():
    result = {}
    if any(node.get('spec', {}).get('unschedulable') for node in resource('nodes')['items']):
        result['node-cordoned'] = 'high'
    apps = resource('applications', namespace='argocd')['items']
    if any(app['metadata']['name'] != 'cloudflare' and not isinstance(app.get('spec', {}).get('syncPolicy', {}).get('automated'), dict) for app in apps):
        result['application-sync-paused'] = 'high'
    cronjobs = resource('cronjobs', namespace='minecraft')['items']
    if any(job['metadata']['name'] in INTENTIONALLY_SUSPENDED and job['spec'].get('suspend') is not True for job in cronjobs):
        result['manual-job-active'] = 'high'
    if any(job.get('spec', {}).get('suspend') and job['metadata']['name'] not in INTENTIONALLY_SUSPENDED for job in cronjobs):
        result['scheduled-work-paused'] = 'high'
    pods = resource('pods', namespace='minecraft')['items']
    if any(pod['metadata']['name'] == 'minecraft-pvc-emergency-maintenance' for pod in pods):
        result['writable-maintenance-pod'] = 'critical'
    return result


######################################################################################################################################################
# record 関数
# 初検出時刻を保ち、未送達なら次回、送信済みなら内容の変化か24時間後に知らせる。
######################################################################################################################################################
def record(settings, state, issues, now, *, first_seen=None):
    from maintenance.health_operations import security_notify as notify
    path = state / 'security-health.json'
    if path.is_symlink():
        raise SetupError('security healthの記録先がsymlinkです')
    previous = json.loads(path.read_text()) if path.exists() else {}
    active = {}
    for key, severity in issues.items():
        if not re.fullmatch('[a-z0-9-]+', key) or severity not in DEADLINES:
            raise SetupError('security healthの項目が正しくありません')
        old = previous.get('active', {}).get(key, {})
        first = min(now, old.get('first_seen', now), (first_seen or {}).get(key, now))
        active[key] = {'severity': severity, 'first_seen': first, 'deadline': first + DEADLINES[severity]}
    overdue = sorted(key for key, value in active.items() if value['deadline'] <= now)
    due = bool(active) and (active != previous.get('active') or overdue != previous.get('overdue') or now - previous.get('notified_at', 0) >= 86400 or previous.get('delivery') != 'sent')
    value = dict(previous, active=active, overdue=overdue, checked_at=now)
    if due:
        from maintenance.recovery_guest import displaced
        enabled = settings.get('features', {}).get('discord', True) or settings.get('appnotice', {}).get('enabled') and not displaced()
        value['delivery'] = 'pending' if enabled else 'disabled'
    private_write(path, json.dumps(value, sort_keys=True))
    if due and value['delivery'] == 'pending':
        try:
            message = '安全確認の記録を確認してください'
            if overdue:
                message = '安全確認の期限を過ぎました。非公開の記録を確認してください'
            if 'kubeconfig-drift' in active:
                message += '。kubeconfigの管理用の接続設定を手動で更新してください'
            notify(settings, 'security-health', 'WARNING', message)
            value.update(notified_at=time.time(), delivery='sent')
        except Exception:
            value['delivery'] = 'failed'
            private_write(path, json.dumps(value, sort_keys=True))
            raise
        private_write(path, json.dumps(value, sort_keys=True))
    if active:
        print('セキュリティの要確認項目: ' + ','.join(sorted(active)), flush=True)
    return value


######################################################################################################################################################
# check 関数
# クラスタの稼働確認に失敗しても期限を検査し、警告の発生履歴を残す。
######################################################################################################################################################
def check(settings, state):
    now = time.time()
    issues = local_issues(settings, state, now)
    try:
        issues.update(cluster_issues())
    except Exception:
        issues['cluster-state-unavailable'] = 'high'
    dates = {}
    path = state / 'security-findings.json'
    if path.exists():
        if path.is_symlink():
            raise SetupError('公式告知の記録先がsymlinkです')
        for key, value in json.loads(path.read_text()).items():
            if value.get('reason') and value.get('expires', 0) > now:
                if value['expires'] - now <= 7 * 86400:
                    issues['review-exception'] = 'medium'
                continue
            if value['resolved_at'] is None:
                issues[key] = value['severity']
                dates[key] = value['published_at']
    if (state / 'operations-ready').is_file():
        from security.review_checks import boundaries, evidence
        from network.calico_pools import creators
        try:
            private_write(state / 'management-pod-creators.json', json.dumps(creators(resource), sort_keys=True))
        except Exception:
            issues['management-rbac-unavailable'] = 'high'
        try:
            boundaries(settings)
        except Exception:
            issues['boundary-drift'] = 'critical'
        if settings['github'].get('enabled', True):
            from security.deploy_transport import placement
            try:
                placement(settings)
            except Exception:
                issues['deploy-key-location'] = 'high'
            try:
                checks, pending = evidence(settings, now)
                if pending:
                    issues['review-pending'] = 'medium'
                if now - (state / 'operations-ready').stat().st_mtime > 36 * 3600 and not all(checks.values()):
                    issues['review-stopped'] = 'high'
            except Exception:
                issues['review-unavailable'] = 'high'
    from security.node_guard_control import verify_remote
    try:
        verify_remote(settings)
    except Exception:
        issues['node-boundary-changed'] = 'critical'
    return record(settings, state, issues, now, first_seen=dates)
