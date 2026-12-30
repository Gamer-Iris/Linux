######################################################################################################################################################
# ファイル   : settings_lifecycle.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

from pathlib import Path
import sys
import argparse
import hashlib
import json

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

from apps import SETTINGS
from core.automation_runtime import load_settings; from core.automation_runtime import private_write; from core.automation_runtime import require_controller; from core.automation_runtime import require_no_maintenance
from core.operation_lock import acquire
from core.transient_settings import FIELDS; from core.transient_settings import consume
from security.ssh_keys import SetupError


######################################################################################################################################################
# restore 関数
# 標準入力で受け取った固定項目だけを、空になった原本と控えへ戻す。
######################################################################################################################################################
def restore(path, state, values):
    import yaml
    from security.credentials import leaves
    if not isinstance(values, dict) or set(values) != FIELDS or any(not isinstance(v, str) for v in values.values()):
        raise SetupError('復帰する構築用認証の項目が一致しません')
    for source in (path, state / 'current-settings.yml'):
        if source.exists():
            current = leaves(yaml.safe_load(source.read_bytes()))
            if any(current.get(key) not in ('', values[key]) for key in FIELDS):
                raise SetupError('残っている認証と控えが異なります。上書きしません')
    consume(path, state, replacements=values)
    (state / 'settings-finished.json').unlink(missing_ok=True)


######################################################################################################################################################
# finish 関数
# 現設定で本公開が成功した記録と、作業者の確認がある場合だけ回収する。
######################################################################################################################################################
def finish(path, state):
    proof = state / 'production-published.json'
    if not (state / 'published').is_file() or (state / 'publication-test.json').exists() or not proof.is_file() or proof.is_symlink():
        raise SetupError('時間指定なしの本公開の成功記録が必要です')
    finished = state / 'settings-finished.json'
    if finished.is_symlink():
        raise SetupError('回収の完了記録がsymlinkです')
    if finished.is_file():
        from core.transient_settings import remove
        if path.read_bytes() == remove(path.read_bytes(), FIELDS):
            return
        raise SetupError('回収の完了記録と設定が一致しません')
    published_hash = json.loads(proof.read_text())['settings_sha256']
    current_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    pending = state / 'transient-settings-pending.json'
    if pending.is_symlink():
        raise SetupError('認証回収の中断記録がsymlinkです')
    resumed_hash = json.loads(pending.read_text()).get('hashes', {}).get(published_hash) if pending.is_file() else None
    if published_hash != current_hash and resumed_hash != current_hash:
        raise SetupError('本公開後に設定が変わっています')
    if not sys.stdin.isatty() or input('PCの保護した設定の控えを確認し、構築用認証を消す場合は FINISH と入力してください: ') != 'FINISH':
        raise SetupError('認証回収の確認がありません')
    consume(path, state)
    private_write(state / 'settings-finished.json', json.dumps({'complete': True}))


######################################################################################################################################################
# main 関数
# 管理VMと排他を確認し、設定値を表示せず回収または復帰する。
######################################################################################################################################################
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('finish-settings', 'restore-settings'))
    args = parser.parse_args()
    settings = load_settings(SETTINGS)
    require_controller(settings)
    state = Path.home() / '.local/state/linux-setup'
    with (state / 'running.lock').open('a') as lock:
        acquire(lock)
        require_no_maintenance(state)
        if args.action == 'finish-settings':
            finish(SETTINGS, state)
        else:
            restore(SETTINGS, state, json.loads(sys.stdin.buffer.read(1048576)))
    print('構築用認証の処理が完了しました。値は表示しません')


if __name__ == '__main__':
    try:
        main()
    except SetupError as error:
        raise SystemExit(str(error))
    except Exception:
        raise SystemExit('構築用認証の処理を停止しました。原本と完了記録を確認してください')
