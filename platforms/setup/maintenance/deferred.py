######################################################################################################################################################
# ファイル   : deferred.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""移設中に保留した定期処理を通常配置に戻ってから順に再開する。"""
from contextlib import contextmanager
import json
import sys
import time
from types import SimpleNamespace

from core.automation_runtime import private_write
from security.ssh_keys import SetupError

LEDGER = 'recovery-deferred.json'
RESUME = {'update': 'update-pending.json', 'reboot-vms': 'reboot-vms-pending.json'}
WEEKLY = 'confirmation-weekly'
REPEATABLE = {'restore-monthly', 'backup', 'backup-minecraft', 'health', 'restore-verify'}
ALLOWED = REPEATABLE | set(RESUME) | {WEEKLY}
DELAYS = (3600, 10800, 21600)


######################################################################################################################################################
# ledger 関数
# 見送りの記録と実行権の確定を直列化する。
######################################################################################################################################################
@contextmanager
def ledger(state):
    import fcntl
    path = state / LEDGER
    with (state / 'recovery-deferred.lock').open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        if path.is_symlink():
            raise SetupError('見送りの記録が不正です')
        rows = json.loads(path.read_bytes()) if path.exists() else {}
        if not isinstance(rows, dict) or not set(rows) <= ALLOWED:
            raise SetupError('見送りの対象が不正です')
        for action, item in rows.items():
            expected = 'confirmation-automatic.json' if action == WEEKLY else RESUME.get(action)
            if not isinstance(item, dict) or type(item.get('due')) is not int or item.get('status') not in ('waiting', 'claimed'):
                raise SetupError('見送りの状態が不正です')
            if any(type(item.get(key, 0)) is not int or item.get(key, 0) < 0 for key in ('attempts', 'retry_at')):
                raise SetupError('見送りの再試行記録が不正です')
            if 'reference' not in item or item['reference'] != expected and not (action == 'update' and item['reference'] is None):
                raise SetupError('見送りの参照先が不正です')
        yield rows
        private_write(path, json.dumps(rows, sort_keys=True))


######################################################################################################################################################
# defer 関数
# 同じ処理は1件にまとめ、再起動と週次は既存記録を参照する。
######################################################################################################################################################
def defer(state, action, options):
    resume = action in RESUME and '--resume' in options
    if action not in ALLOWED or action == 'restore-verify' or not (resume or '--scheduled' in options and action != 'reboot-vms'):
        return
    if resume and not (state / RESUME[action]).is_file():
        return
    reference = 'confirmation-automatic.json' if action == WEEKLY else RESUME.get(action) if resume else None
    with ledger(state) as rows:
        item = rows.setdefault(action, dict(due=int(time.time()), reference=reference, status='waiting'))
        if resume:
            item.update(reference=reference, status='waiting')


######################################################################################################################################################
# interrupted 関数
# 再起動の進捗は既存の記録を参照し、復帰後に同じ処理を再開する。
######################################################################################################################################################
def interrupted(state):
    pending = []
    for action, name in RESUME.items():
        if (state / name).is_file():
            defer(state, action, ('--resume',))
            pending.append(name)
    return tuple(pending)


######################################################################################################################################################
# return_checks 関数
# 復帰時の全退避と復元検査を定期処理と同じ排他で一度ずつ行う。
######################################################################################################################################################
def return_checks(state):
    with ledger(state) as rows:
        for action in ('backup', 'restore-verify'):
            rows.setdefault(action, dict(due=int(time.time()), reference=None, status='waiting'))


######################################################################################################################################################
# home 関数
# VM内の印と物理機側の定義・稼働・所有を再確認する。
######################################################################################################################################################
def home(settings):
    from core.operations_runtime import Remote
    from maintenance.recovery_guest import displaced, maintenance
    if displaced() or maintenance():
        return False
    remote = Remote(settings)
    result = remote.run('pve-01', 'python3 -B /var/lib/linux-setup/incident_isolation.py placement\n', read_only=True, timeout=30)
    return json.loads(result.stdout) == 'running'


######################################################################################################################################################
# reclaim 関数
# running.lockの取得後に前回の実行権を回収し、通知前に上限到達を確定する。
######################################################################################################################################################
def reclaim(settings, state):
    exhausted = []
    with ledger(state) as rows:
        for action in REPEATABLE.intersection(rows):
            item = rows[action]
            if item['status'] != 'claimed':
                continue
            attempts = item.get('attempts', 1)
            item.update(status='waiting', attempts=attempts)
            if attempts > len(DELAYS):
                if action != 'restore-monthly' or not (state / 'monthly-restore-pending.json').exists():
                    del rows[action]
                exhausted.append(action)
    for action in exhausted:
        from maintenance.health_operations import security_notify
        message = '見送り分の再試行が上限に達しました。次の定期処理で確認します。'
        print(action, message, file=sys.stderr)
        try:
            security_notify(settings, action, 'WARNING', message)
        except Exception:
            print(action, '再試行上限の通知が未完了です', file=sys.stderr)


######################################################################################################################################################
# finish_monthly 関数
# 見送り分の月次検査だけを対象に、承認済みの後始末で退避を再開する。
######################################################################################################################################################
def finish_monthly(settings, state):
    from backup.monthly_restore import finish
    pending = state / 'monthly-restore-pending.json'
    if not (state / LEDGER).is_file() or not home(settings):
        raise SetupError('月次検査の再開には通常配置の確認が必要です')
    with ledger(state) as rows:
        item = rows.get('restore-monthly')
        if not item:
            raise SetupError('中断した月次検査を先に再開してください')
    if pending.is_symlink() or not pending.is_file():
        raise SetupError('月次検査の処理中記録が不正です')
    verified = json.loads(pending.read_bytes()).get('verified') is True
    finish(settings, state)
    if verified or item.get('attempts', 0) > len(DELAYS):
        completed(state, 'restore-monthly', item['due'])


######################################################################################################################################################
# resuming 関数
# 実行を始めた更新と再起動は元の進捗からだけ再開する。
######################################################################################################################################################
def resuming(state, action, item):
    if action not in RESUME:
        return False
    pending = state / RESUME[action]
    if pending.is_file() and not pending.is_symlink():
        return True
    if pending.is_symlink() or item['status'] == 'claimed' or item['reference']:
        raise SetupError('見送り処理と進捗記録が一致しません。完了を確認してください: ' + action)
    return False


######################################################################################################################################################
# scheduled 関数
# 元のタイマーが先に動いた場合も、保留した処理には同じ復帰条件を適用する。
######################################################################################################################################################
def scheduled(settings, state, action):
    if not (state / LEDGER).is_file():
        return
    if action in REPEATABLE:
        reclaim(settings, state)
    with ledger(state) as rows:
        item = rows.get(action)
    if not item:
        return
    from maintenance.recovery_guest import displaced
    if action in ('backup', 'backup-minecraft') and displaced():
        return
    if item['due'] > time.time() or not home(settings):
        raise SetupError('通常配置での復帰確認待ちです')
    return resuming(state, action, item)


######################################################################################################################################################
# completed 関数
# 実際に完了した定期処理は、後の再実行候補から外す。
######################################################################################################################################################
def completed(state, action, started):
    if not (state / LEDGER).exists():
        return
    with ledger(state) as rows:
        if action in rows and rows[action]['due'] <= started:
            del rows[action]


######################################################################################################################################################
# drain 関数
# 運用の排他内で回数と再試行時刻を先に保存し、保留分を一つずつ実行する。
######################################################################################################################################################
def drain(settings, state, execute, *, resume_only=False):
    if not (state / LEDGER).is_file():
        return
    reclaim(settings, state)
    while True:
        with ledger(state) as rows:
            candidates = []
            for action, item in rows.items():
                if action == WEEKLY or item.get('attempts', 0) > len(DELAYS):
                    continue
                if max(item['due'], item.get('retry_at', 0)) > time.time():
                    continue
                if resume_only and (action not in RESUME or not (state / RESUME[action]).is_file()):
                    continue
                if action == 'restore-verify' and 'backup' in rows:
                    continue
                resume = resuming(state, action, item)
                priority = 0 if resume else {'backup': 1, 'restore-verify': 2}.get(action, 3)
                candidates.append((priority, item['due'], action))
            if not candidates:
                return
            priority, due, action = min(candidates)
            resume = priority == 0
            item = rows[action]
            if not home(settings):
                return
            trial = state / 'game-trial-cleanup.json'
            if action in ('restore-monthly', 'restore-verify', 'update', 'reboot-vms') and (trial.exists() or trial.is_symlink()):
                return
            from core.automation_runtime import require_no_maintenance
            allowed = ('backup-pending.json', 'minecraft-backup-pending.json')
            if resume:
                allowed += (RESUME[action],)
            if action == 'restore-monthly':
                allowed += ('monthly-restore-pending.json',)
            require_no_maintenance(state, allow=allowed)
            if action != 'reboot-vms' and (state / RESUME['reboot-vms']).exists():
                return
            item['status'] = 'claimed'
            if action in REPEATABLE:
                attempt = item.get('attempts', 0) + 1
                item['attempts'] = attempt
                if attempt <= len(DELAYS):
                    item['retry_at'] = int(time.time()) + DELAYS[attempt - 1]
        args = SimpleNamespace(action=action, full=action == 'backup', scheduled=not resume, resume=resume, run=None, source_cluster=None)
        try:
            if execute(args, settings, state) is False:
                return False
        except Exception as error:
            error.operation_action = action
            if action in REPEATABLE:
                reclaim(settings, state)
            raise
        completed(state, action, due)
