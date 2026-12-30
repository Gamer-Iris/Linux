######################################################################################################################################################
# ファイル   : confirmation_production.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""本番の固定された読取り試験だけを実行する。"""
from pathlib import Path
import sys
import json
import os

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

from security.ssh_keys import SetupError
from confirmation.run.confirmation_automatic import WEEKLY as PRODUCTION


######################################################################################################################################################
# execute 関数
# 定期実行の印を他の呼出しへ残さない。
######################################################################################################################################################
def execute():
    prior = os.environ.get('LINUX_CONFIRMATION')
    try:
        return local()
    finally:
        if prior is None:
            os.environ.pop('LINUX_CONFIRMATION', None)
        else:
            os.environ['LINUX_CONFIRMATION'] = prior


######################################################################################################################################################
# local 関数
# 管理VMの運用印・解体期限・排他を確認し、同じ週の成功後は見送る。
######################################################################################################################################################
def local():
    from apps import SETTINGS
    from core.automation_runtime import load_settings, require_controller
    from core.operation_lock import acquire
    from confirmation.run import confirmation_automatic as auto
    from bootstrap.automation_gate import decision
    import time
    options = sys.argv[1:]
    if os.environ.get('GITHUB_ACTIONS') or options not in (['confirmation-weekly'], ['confirmation-weekly', '--scheduled'], ['confirmation-weekly', '--report-only'], ['ai-review', 'enable'], ['ai-review', 'disable']):
        raise SetupError('起動条件が違います')
    state = Path.home() / '.local/state/linux-setup'
    settings = load_settings(SETTINGS)
    require_controller(settings)
    if options[0] == 'ai-review':
        from security.github_rules import switch
        switch(settings, options[1] == 'enable')
        return {}
    scheduled = '--scheduled' in options
    os.environ['LINUX_CONFIRMATION'] = 'scheduled' if scheduled else 'manual'
    if scheduled:
        from maintenance.weekly import scheduled as run_scheduled
        if run_scheduled(settings, state):
            raise SetupError('定期確認が完了しませんでした')
        return {}
    path = state / 'running.lock'
    if path.is_symlink():
        raise SetupError('排他の記録が不正です')
    with path.open('a') as lock:
        try:
            acquire(lock, timeout=0)
        except SetupError:
            raise
        try:
            maintenance = state / 'confirmation-maintenance.json'
            if maintenance.exists() and not decision(maintenance.read_text(), time.time()):
                print('解体中のため見送り')
                return {}
            if scheduled:
                from maintenance.deferred import scheduled as check_deferred
                check_deferred(settings, state, 'confirmation-weekly')
            if not (state / 'operations-ready').is_file():
                raise SetupError('運用開始前です')
            auto.history(settings, state)
            report = '--report-only' in options
            values = {} if report else auto.run(settings, state, locked=True)
            if report or values or (state / 'confirmation-publication.json').exists():
                auto.dispatch_result(settings, state)
            return values
        except Exception:
            auto.notice(settings, state, '確認試験の実行または結果登録に失敗しました')
            raise


######################################################################################################################################################
# main 関数
# 項目別の詳細や認証内容を表示しない。
######################################################################################################################################################
def main():
    try:
        result = execute()
    except Exception:
        print('確認試験または受付の設定に失敗しました')
        return 1
    counts = {key: sum(v == key for v in result.values()) for key in ('OK', 'NG', '未確認', '未実施', '対象なし')}
    if result:
        print(json.dumps(counts, ensure_ascii=False))
    return int(any(v not in ('OK', '対象なし', '未実施') for v in result.values()))


if __name__ == '__main__':
    raise SystemExit(main())
