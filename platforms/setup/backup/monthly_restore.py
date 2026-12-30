######################################################################################################################################################
# ファイル   : monthly_restore.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""明示した削除範囲への同意を条件に、新しい世代を月1回隔離して復元する。"""
import datetime
import json
from pathlib import Path
import re

from core.automation_runtime import private_write
from security.ssh_keys import SetupError



SCOPE = {'purpose': 'monthly-restore-check', 'vmids': [901, 902, 903], 'namespace_prefix': 'linux-restore-', 'production_data': False, 'backup_generations': False}


######################################################################################################################################################
# consent 関数
# 現在のクラスタと固定範囲が一致する対話承認だけを受け付ける。
######################################################################################################################################################
def consent(state, *, ask=False):
    uid = (state / 'cluster-uid').read_text().strip()
    if not re.fullmatch('[a-f0-9-]{36}', uid):
        raise SetupError('月次検査のクラスタを確認できません')
    expected = dict(SCOPE, cluster_uid=uid)
    path = state / 'monthly-restore-consent.json'
    if path.is_symlink():
        raise SetupError('月次検査の承認記録がsymlinkです')
    if path.exists():
        if json.loads(path.read_text()) != expected:
            raise SetupError('月次検査の承認範囲が現在のクラスタと違います')
        return expected
    if not ask:
        raise SetupError('月次検査用コピーの自動削除への確認がありません')
    from backup.backup_cleanup import confirm
    confirm('毎月、新しいfull世代を隔離して復元します。今回のクラスタが作った検査用VM 901・902・903と、世代が一致する検査namespace・PVCだけを各検査後に削除します。本番VM・本番データ・外部バックアップは削除しません。', 'ENABLE MONTHLY RESTORE CLEANUP')
    private_write(path, json.dumps(expected, sort_keys=True))
    return expected


######################################################################################################################################################
# cleanup_authorized 関数
# 今回の月次検査が記録した世代だけに、確認済みの削除範囲を適用する。
######################################################################################################################################################
def cleanup_authorized(state, run):
    consent(state)
    path = state / 'monthly-restore-pending.json'
    if not path.is_file() or path.is_symlink():
        raise SetupError('月次検査の処理中記録がありません')
    value = json.loads(path.read_text())
    if value.get('run') != run or value.get('cluster_uid') != (state / 'cluster-uid').read_text().strip():
        raise SetupError('自動削除する検査世代が処理中の記録と違います')


######################################################################################################################################################
# finish 関数
# 成功・失敗の検査コピーを片付け、成功した検査だけに完了日を記録する。
######################################################################################################################################################
def finish(settings, state):
    from backup.backup_cleanup import restore_check
    pending = state / 'monthly-restore-pending.json'
    value = json.loads(pending.read_text())
    cleanup_authorized(state, value['run'])
    restore_check(settings, state, value['run'], automatic=True)
    if value.get('verified'):
        private_write(state / 'monthly-restore-complete.json', json.dumps({'run': value['run'], 'verified_at': datetime.datetime.now(datetime.timezone.utc).isoformat()}))
    pending.unlink()


######################################################################################################################################################
# run 関数
# 共通の運用lock内で新しいfull世代を検査し、失敗も通知できる状態で保持する。
######################################################################################################################################################
def run(settings, state):
    from backup.backup_operations import run_backup; from backup.backup_operations import verify_restore; from backup.backup_operations import isolated_namespace
    approved = consent(state)
    pending = state / 'monthly-restore-pending.json'
    if pending.exists():
        previous = json.loads(pending.read_text())
        finish(settings, state)
        if previous.get('verified'):
            return
    if not (state / 'monthly-restore-complete.json').exists():
        evidence = json.loads((state / 'restore-verified.json').read_text())
        initial_run = evidence['run']
        cleanup = state / 'operations' / initial_run / 'cleanup-complete'
        if not cleanup.is_file():
            private_write(pending, json.dumps({'run': initial_run, 'cluster_uid': approved['cluster_uid'], 'verified': False, 'initial': True}))
            finish(settings, state)
    generation = run_backup(settings, state, full=True)
    private_write(pending, json.dumps({'run': generation, 'cluster_uid': approved['cluster_uid'], 'verified': False, 'phase': 'namespace'}))
    try:
        isolated_namespace(generation, approved['cluster_uid'])
        private_write(pending, json.dumps({'run': generation, 'cluster_uid': approved['cluster_uid'], 'verified': False, 'phase': 'restore'}))
        verify_restore(settings, state, generation)
    except Exception:
        try:
            finish(settings, state)
        except Exception:
            print('復元検査の後片付けも未完了です。元の失敗を保持します', flush=True)
        raise
    private_write(pending, json.dumps({'run': generation, 'cluster_uid': approved['cluster_uid'], 'verified': True}))
    finish(settings, state)
