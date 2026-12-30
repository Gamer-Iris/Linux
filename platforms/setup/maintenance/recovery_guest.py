######################################################################################################################################################
# ファイル   : recovery_guest.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""移設中の入口と再開できる処理を一か所で管理する。"""
import os
import json
import re
import time
from pathlib import Path
import socket
import subprocess
import sys

ROOT = Path('/var/lib/linux-recovery')
HOLD = ROOT / 'hold'
MAINT = ROOT / 'maintenance'
DEGRADED = Path(__file__).resolve().parents[1] / 'backup/degraded.py'
PRODUCT = Path('/sys/class/dmi/id/product_name')
# 一覧にない操作は、復帰確認まで全て保留する。
CONTINUE = {
    'backup': '縮退用の退避がある場合だけ継続',
    'health': '到達できる機器だけ点検',
    'ssh-login': '到達できる機器だけ監査',
    'backup-minecraft': '稼働中のゲームを保存',
    'recover-backup': '中断した読取り退避の後始末',
    'unpublish': '公開停止を継続'
}
DEFER = {
    'update': '同居機の再起動禁止', 'reboot-vms': '同居機の再起動禁止',
    'restore-monthly': '検査先が不在',
    'confirmation-weekly': '試験先が不在', 'publish': '再公開禁止',
    'recover-game': '再公開禁止', 'sync-repository': '全機同期不能',
    'upgrade': '版の更新禁止', 'update-containerd': '再起動禁止',
    'rotate-passwords': '全機変更不能', 'apply-settings': '全機変更不能',
    'teardown': '移設先を保護', 'all': '再構築禁止', 'operations': '全体退避不能'
}


######################################################################################################################################################
# displaced 関数
# 通信を戻す前の起動時も移設中と判定する。
######################################################################################################################################################
def displaced():
    return HOLD.exists() or PRODUCT.is_file() and PRODUCT.read_text().strip() == 'LinuxRecovery'


######################################################################################################################################################
# maintenance 関数
# 期限は通知抑止だけに使い、保守の解除には明示操作を求める。
######################################################################################################################################################
def maintenance():
    return MAINT.exists() or MAINT.is_symlink()


######################################################################################################################################################
# gate 関数
# 保留の理由は通知に失敗してもサービスの記録へ残す。
######################################################################################################################################################
def gate(action, options=()):
    if action == 'unpublish':
        return
    planned = maintenance()
    if not displaced() and not planned:
        return
    unavailable = action == 'backup' and not DEGRADED.is_file()
    active = not planned and action in CONTINUE and not unavailable and HOLD.is_file() and HOLD.read_text().strip() == 'active'
    if options and action != 'confirmation-weekly' and (not active or action == 'health'):
        from maintenance.deferred import defer
        defer(Path.home() / '.local/state/linux-setup', action, options)
    if active:
        return
    label = action if action in CONTINUE or action in DEFER else 'maintenance'
    reason = '101復旧中のため保留 ' + label + ' ' + DEFER.get(label, '復帰確認待ち')
    if unavailable:
        reason = '101移設中のためbackupを保留 縮退用の退避が未配布です'
    if action == 'confirmation-weekly' and '--scheduled' in options:
        from maintenance.weekly import hold
        hold(Path.home() / '.local/state/linux-setup', reason)
    print(reason, file=sys.stderr)
    try:
        from apps import SETTINGS
        from core.automation_runtime import load_settings, private_write
        from maintenance.health_operations import security_notify
        receipt = Path.home() / '.local/state/linux-setup/recovery-game-held'
        marker = MAINT if planned else HOLD
        if action == 'recover-game' and marker.is_file() and receipt.is_file() and receipt.stat().st_mtime_ns >= marker.stat().st_mtime_ns:
            raise SystemExit(75)
        settings = load_settings(SETTINGS)
        settings['appnotice'] = {'enabled': False}
        security_notify(settings, 'recovery', 'WARNING', reason)
        if action == 'recover-game' and marker.is_file():
            private_write(receipt, 'held')
    except Exception:
        print('保留の通知が未完了です', file=sys.stderr)
    raise SystemExit(75)


######################################################################################################################################################
# user_action 関数
# 管理ユーザーの権限で既存の設定と接続を照合する。
######################################################################################################################################################
def user_action(action):
    if os.geteuid() == 0:
        raise ValueError('controller account')
    state = Path.home() / '.local/state/linux-setup'
    if action == 'hold':
        for name in ('published', 'production-published.json', 'game-checked.json', 'game-retry.json'):
            (state / name).unlink(missing_ok=True)
        return
    sys.path.insert(0, str(Path.cwd()))
    from apps import SETTINGS, kubectl, resource, verify_cluster
    from core.automation_runtime import load_settings, require_no_maintenance
    from core.operations_runtime import Remote
    from maintenance.deferred import interrupted, return_checks
    if action == 'return-checks':
        if displaced() or maintenance():
            raise ValueError('recovery')
        return_checks(state)
        return
    if action == 'idle':
        import fcntl
        with (state / 'running.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            require_no_maintenance(state, allow=interrupted(state) if displaced() else ())
        return
    if action in ('check', 'check-pve-02', 'check-pve-03'):
        missing = action.removeprefix('check-')
        worker = {'pve-02': 'ubuntu-201', 'pve-03': 'ubuntu-301'}.get(missing)
        allowed = interrupted(state) if displaced() or maintenance() else ()
        if displaced():
            allowed += ('backup-pending.json', 'minecraft-backup-pending.json')
        require_no_maintenance(state, allow=allowed)
        if not (state / 'cluster-uid').is_file() or ('reboot-vms-pending.json' not in allowed and (state / 'reboot-vms-pending.json').exists()):
            raise ValueError('maintenance')
        settings = load_settings(SETTINGS)
        verify_cluster(settings, state, offline_worker=worker)
        kubectl('get', '--raw=/readyz')
        remote = Remote(settings)
        for name in ('pve-02', 'pve-03', 'ubuntu-201', 'ubuntu-301'):
            if name not in (missing, worker):
                remote.run(name, 'true\n', read_only=True, timeout=10)
        return
    if action != 'closed':
        raise ValueError('controller action')
    deployment = resource('deployment', 'cloudflare', 'cloudflare')
    app = resource('application', 'cloudflare', 'argocd')
    if deployment['spec']['replicas'] or deployment['status'].get('replicas', 0) or app['status']['sync']['status'] != 'Synced':
        raise ValueError('tunnel')


######################################################################################################################################################
# controller 関数
# 管理ユーザーの資材は必ず本人の権限で実行する。
######################################################################################################################################################
def controller(action):
    import pwd
    user = (ROOT / 'user').read_text().strip()
    account = pwd.getpwnam(user)
    if account.pw_uid == 0 or account.pw_dir != '/home/' + user:
        raise ValueError('controller account')
    home = Path(account.pw_dir)
    setup = home / 'Linux/platforms/setup'
    prefix = ['runuser', '-u', user, '--', 'env', 'HOME=' + str(home), 'PATH=' + str(home / '.local/bin') + ':/usr/local/bin:/usr/bin:/bin']
    if action in ('hold', 'check', 'check-pve-02', 'check-pve-03', 'closed', 'idle', 'return-checks'):
        argv = ['python3', str(ROOT / 'recovery_guest.py'), 'user', action]
    else:
        argv = ['bash', 'setup.sh', *action.split()]
    subprocess.run(prefix + argv, cwd=setup, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


######################################################################################################################################################
# mark 関数
# ゲストの印は管理者だけが更新し、再実行で期限を延長しない。
######################################################################################################################################################
def mark(action):
    if action == 'maintenance-end':
        MAINT.unlink(missing_ok=True)
        if MAINT.exists() or MAINT.is_symlink():
            raise ValueError('maintenance remains')
    else:
        match = re.fullmatch(r'maintain-([0-9a-f]{32})-([0-9]+)', action)
        if not match or not int(match[2]) <= int(time.time()) < int(match[2]) + 900:
            raise ValueError('maintenance time')
        start = int(match[2])
        body = json.dumps(dict(target='ubuntu-101', id=match[1], start=start, end=start + 900))
        temp = MAINT.with_suffix('.new')
        temp.write_text(body)
        temp.chmod(0o644)
        temp.replace(MAINT)
        if MAINT.read_text() != body:
            raise ValueError('maintenance write')
    os.sync()


######################################################################################################################################################
# operate 関数
# ゲストエージェント経由で遮断を永続化し、解除前に再検査する。
######################################################################################################################################################
def operate(action):
    name = socket.gethostname().split('.')[0]
    if os.geteuid() or name not in ('ubuntu-101', 'ubuntu-201', 'ubuntu-301'):
        raise ValueError('guest')
    if action == 'maintenance-end' or action.startswith('maintain-'):
        mark(action)
        return
    if action == 'backup' and name == 'ubuntu-101' and not displaced():
        controller('return-checks')
        controller('health')
        return
    if action in ('verify', 'verify-pve-02', 'verify-pve-03'):
        sync = subprocess.run(['timedatectl', 'show', '-p', 'NTPSynchronized', '--value'], check=True, capture_output=True, text=True)
        if sync.stdout.strip() != 'yes':
            raise ValueError('clock')
        controller(action.replace('verify', 'check'))
        return
    if action == 'hold':
        HOLD.write_text('blocked')
        HOLD.chmod(0o644)
        os.sync()
        subprocess.run(['python3', '/etc/linux-node-guard/runtime.py', 'revoke'], check=True)
        if name == 'ubuntu-101':
            controller('hold')
        else:
            block()
        return
    if action == 'release':
        if name != 'ubuntu-101':
            import publication_guard as guard
            guard.run(['nft', 'delete', 'table', 'inet', 'linux_recovery'], accepted=(0, 1))
            if guard.run(['nft', 'list', 'table', 'inet', 'linux_recovery'], accepted=(0, 1)).returncode == 0:
                raise ValueError('guard remains')
        HOLD.unlink(missing_ok=True)
        os.sync()
        return
    if name != 'ubuntu-101' or not HOLD.is_file():
        raise ValueError('missing hold')
    if action == 'activate':
        controller('check')
        HOLD.write_text('active')
        os.sync()
        controller('recover-backup --resume')
        controller('unpublish')
        controller('closed')
    elif action == 'finish':
        controller('idle')
        controller('check')
        controller('closed')
    else:
        raise ValueError('action')


######################################################################################################################################################
# block 関数
# 時限公開と独立した表で同じ遮断規則を再起動後にも適用する。
######################################################################################################################################################
def block():
    import publication_guard as guard
    guard.TABLE = 'linux_recovery'
    guard.FOLDER = ROOT
    (ROOT / 'block.nft').write_text(guard.rules())
    guard.block({'run': 'recovery'})
    guard.verify_block()


if __name__ == '__main__':
    if sys.argv[1] == 'user':
        user_action(sys.argv[2])
    elif sys.argv[1] == 'gate':
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        gate(sys.argv[2], sys.argv[3:])
    else:
        operate(sys.argv[1])
