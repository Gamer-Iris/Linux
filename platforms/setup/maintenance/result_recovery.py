######################################################################################################################################################
# ファイル   : result_recovery.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""未取得のCIと公開結果の更新失敗を既存の定期点検から回収する。"""
import json
import time

from core.automation_runtime import private_write
from maintenance.schedules import BADGE
from confirmation.run import confirmation_automatic as auto

CI = 'confirmation-ci-pending.json'
OUTBOX = 'confirmation-publication.json'


######################################################################################################################################################
# reserve 関数
# 通信障害や実行中の応答でも初めて待ち始めた時刻を失わない。
######################################################################################################################################################
def reserve(state, commit):
    path = state / CI
    if path.is_symlink():
        raise ValueError('CIの記録がリンクです')
    try:
        saved = json.loads(path.read_text()) if path.exists() else {}
        if saved.get('commit') == commit and 0 < saved['since'] <= time.time():
            return saved
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    saved = dict(commit=commit, since=time.time())
    private_write(path, json.dumps(saved))
    return saved


######################################################################################################################################################
# changed 関数
# 変更直後の確認が起動できない場合にも新しい版の照会を予約する。
######################################################################################################################################################
def changed(state):
    try:
        reserve(state, auto.revision())
    except Exception:
        print('CIの照会を次の定期点検で再試行します', flush=True)


######################################################################################################################################################
# current 関数
# 同じ版の全てのPR項目を取り込めたか確認する。
######################################################################################################################################################
def current(settings, state, commit):
    from confirmation.run.confirmation_suite import catalog
    rows = auto.history(settings, state).get('items', {})
    required = [item['id'] for item in catalog() if item['execution_class'] == '自動（PR）']
    return bool(required) and all(rows.get(key, {}).get('commit') == commit and rows[key].get('action') == 'PR' and rows[key].get('status') != '未確認' for key in required)


######################################################################################################################################################
# ci 関数
# 既存の項目判定を通し、未完了なら同じ予約を維持する。
######################################################################################################################################################
def ci(settings, state):
    commit = auto.revision()
    pending = state / CI
    if not pending.exists() and current(settings, state, commit):
        return
    saved = reserve(state, commit)
    try:
        auto.pr_results(settings, state)
        if not pending.exists() and current(settings, state, commit):
            private_write(state / OUTBOX, json.dumps({'at': time.time()}))
            return
    except Exception:
        print('同じ版のCI結果を再取得できませんでした', flush=True)
    private_write(pending, json.dumps(saved))
    if time.time() - saved['since'] >= 21600:
        auto.notice(settings, state, '同じ版のCI結果を6時間以上取得できていません', identity='CI:' + commit)


######################################################################################################################################################
# badge 関数
# 失敗時は最新の結果を再送対象にし、同じ障害での不要な連続送信を防ぐ。
######################################################################################################################################################
def badge(settings, state):
    from versions.version_health import github
    rows = github(settings, BADGE)['workflow_runs']
    if not rows:
        return rows
    row = rows[0]
    if row.get('head_branch') != 'main' or row.get('status') != 'completed':
        return rows
    path = state / 'confirmation-badge-retry.json'
    if row.get('conclusion') == 'success':
        path.unlink(missing_ok=True)
        return rows
    if row.get('conclusion') not in ('failure', 'cancelled', 'timed_out', 'action_required', 'startup_failure', 'stale'):
        return rows
    if path.is_file() and 0 <= time.time() - json.loads(path.read_text())['at'] < 86400:
        return rows
    if not (state / 'confirmation-automatic.json').is_file():
        return rows
    if not (state / OUTBOX).exists():
        private_write(state / OUTBOX, json.dumps({'at': time.time()}))
    private_write(path, json.dumps({'at': time.time(), 'run': row['id']}))
    return rows


######################################################################################################################################################
# recover 関数
# 片方のAPIが応答しなくても他方の点検と既存の再送を続ける。
######################################################################################################################################################
def recover(settings, state):
    try:
        ci(settings, state)
    except Exception:
        print('確認結果の再取得が未完了です', flush=True)
    try:
        return badge(settings, state)
    except Exception:
        print('確認結果の再送予約が未完了です', flush=True)
        return False
