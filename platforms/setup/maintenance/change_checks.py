######################################################################################################################################################
# ファイル   : change_checks.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""操作の開始前に合格を取り消し、終了後の試験を操作から分離する。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from core.automation_runtime import private_write
from confirmation.run import confirmation_automatic as auto

ALIASES = {'restore-monthly': 'restore-verify', 'update-containerd': 'upgrade', 'update-reboots': 'update'}


######################################################################################################################################################
# begin 関数
# 操作の中断や電源断があっても旧結果を今回の成功として使わせない。
######################################################################################################################################################
def begin(settings, state, source, *, resume=False):
    action = ALIASES.get(source, source)
    if action not in auto.CHANGES:
        return None
    if resume and not (state / (source + '-pending.json')).exists():
        return None
    if source == 'update-reboots':
        waiting = state / 'update-reboots-waiting.json'
        if not waiting.exists() or not json.loads(waiting.read_text()).get('hosts'):
            return None
    keys = auto.POST.get(action, ())
    if keys:
        from confirmation.run.confirmation_results import save_latest
        values = {key: {'status': '未確認', 'reason': '確認が必要です。操作と変更後の試験が未完了です'} for key in keys}
        save_latest(settings, state, values, source)
        private_write(state / 'confirmation-publication.json', json.dumps({'at': time.time()}))
    if action == 'upgrade' and (state / 'upgrade-pending.json').exists():
        from versions.upgrade import resume_check
        try:
            context = resume_check(state)
        except Exception:
            context = {'started': time.time(), 'prepare_failed': True}
    else:
        context = auto.prepare(settings, state, action)
    if source == 'update-containerd' and (state / 'containerd-pending.json').exists():
        context['legacy_containerd'] = True
        context['legacy_run'] = json.loads((state / 'containerd-pending.json').read_text()).get('run')
    if source == 'restore-monthly':
        pending = state / 'monthly-restore-pending.json'
        if pending.is_file():
            context['monthly_run'] = json.loads(pending.read_text()).get('run')
    context['source_action'] = source
    return context


######################################################################################################################################################
# report 関数
# 試験の結果通知が失敗しても完了済みの操作は繰り返さない。
######################################################################################################################################################
def report(settings, state, source, ok):
    from maintenance.health_operations import security_notify
    try:
        security_notify(settings, 'confirmation', 'END' if ok else 'WARNING', source + (' の変更後試験が完了しました' if ok else ' の変更後試験は確認が必要です'))
    except Exception:
        try:
            private_write(state / 'confirmation-notification-pending.json', '{}')
        except OSError:
            pass
        print('変更後試験の通知が未完了です', flush=True)


######################################################################################################################################################
# finish 関数
# 操作が正常に終わった場合だけ試験を実行する。
######################################################################################################################################################
def finish(settings, state, context):
    source = context['source_action']
    action = ALIASES.get(source, source)
    if action in ('sync-repository', 'upgrade'):
        from maintenance.result_recovery import changed
        changed(state)
    from maintenance.recurring import observe
    observe(settings, state, source, started=context.get('started'))
    try:
        values = auto.after(settings, state, action, context)
        ok = bool(values) and all(value in ('OK', '対象なし') for value in values.values())
        ok = ok and set(auto.POST.get(action, ())).issubset(values)
    except Exception:
        ok = False
    report(settings, state, source, ok)


######################################################################################################################################################
# refreshed 関数
# 同期後は新しい資材から別プロセスを起動し、排他と比較記録を渡す。
######################################################################################################################################################
def refreshed(settings, state, context, lock, revision):
    try:
        subprocess.run(
            [sys.executable, '-B', '-m', 'maintenance.change_checks', str(lock.fileno()), revision],
            cwd=Path(__file__).resolve().parents[1], input=json.dumps(context).encode(),
            pass_fds=(lock.fileno(),), check=True, timeout=95 * 60
        )
    except (OSError, subprocess.SubprocessError):
        report(settings, state, 'sync-repository', False)


######################################################################################################################################################
# main 関数
# 引き継いだ排他と同期先の版を照合して読取り試験だけを行う。
######################################################################################################################################################
def main():
    from apps import SETTINGS
    from core.automation_runtime import load_settings, require_controller
    from core.operation_lock import acquire
    settings = load_settings(SETTINGS)
    require_controller(settings)
    state = Path.home() / '.local/state/linux-setup'
    context = json.load(sys.stdin)
    if context['source_action'] != 'sync-repository' or auto.revision() != sys.argv[2]:
        raise ValueError('同期後の資材が一致しません')
    with os.fdopen(int(sys.argv[1]), 'a') as lock:
        if not os.path.samestat(os.fstat(lock.fileno()), (state / 'running.lock').stat()):
            raise ValueError('同期の排他が一致しません')
        acquire(lock, timeout=0)
        finish(settings, state, context)


if __name__ == '__main__':
    main()
