######################################################################################################################################################
# ファイル   : weekly.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""週次の定期起動と結果への成功日時の照合を担当する。"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from maintenance import schedules
from core.automation_runtime import private_write
from security.ssh_keys import SetupError


######################################################################################################################################################
# publish 関数
# 結果のコミットに最後に完了した週次成功の日時だけを添える。
######################################################################################################################################################
def publish(settings, state, stamp):
    from confirmation.run import confirmation_results as results
    from confirmation.run.confirmation_automatic import read
    saved = read(state / 'confirmation-automatic.json')
    proof = saved['weekly_proof']
    if proof.get('music', True) is not settings.get('features', {}).get('smb', True) or proof['at'] != stamp or proof['catalog'] != saved['catalog']:
        raise SetupError('週次の完了世代が違います')
    return results.publish(None, None, results.git_client(settings), weekly=proof)


######################################################################################################################################################
# retry 関数
# 成功日時の送信が遅れたときも試験を繰り返さずに再送する。
######################################################################################################################################################
def retry(settings, state):
    from confirmation.run.confirmation_automatic import history
    saved = history(settings, state)
    identity = unsent(state, saved, time.time())
    if identity:
        raw = publish(settings, state, identity['at'])
        private_write(state / 'weekly-published.json', json.dumps(identity))
        return raw


######################################################################################################################################################
# unsent 関数
# 時刻だけの旧記録や別世代の送信済み印では再送を止めない。
######################################################################################################################################################
def unsent(state, saved, now):
    stamp = saved.get('last_weekly')
    proof = saved.get('weekly_proof')
    if not proof or type(stamp) is not int or not schedules.required_since(now) <= stamp <= now:
        return
    if proof['at'] != stamp or proof['catalog'] != saved.get('catalog'):
        raise SetupError('週次結果と送信対象が異なります')
    identity = {key: proof[key] for key in ('at', 'commit', 'catalog', 'csv')}
    if proof.get('music') is False:
        identity['music'] = False
    path = state / 'weekly-published.json'
    if path.is_symlink():
        raise SetupError('週次の送信記録がリンクです')
    try:
        if not path.exists() or json.loads(path.read_bytes()) != identity:
            return identity
    except ValueError:
        return identity


######################################################################################################################################################
# hold 関数
# 週次の保留理由を復旧処理と同じ台帳へ残す。
######################################################################################################################################################
def hold(state, reason):
    from maintenance import deferred
    print('週次確認の見送り ' + reason, flush=True)
    deferred.defer(state, deferred.WEEKLY, ('--scheduled',))
    with deferred.ledger(state) as rows:
        if deferred.WEEKLY in rows:
            rows[deferred.WEEKLY].update(reason=reason, skipped=int(time.time()))
    return 0


######################################################################################################################################################
# eligible 関数
# 通常配置が確認でき、復帰処理が全て済んだ後に限り再予約を許可する。
######################################################################################################################################################
def eligible(settings, state, now):
    from maintenance import deferred
    from core.automation_runtime import require_no_maintenance
    from datetime import datetime
    if not (state / deferred.LEDGER).is_file() or not (state / 'operations-ready').is_file():
        return False
    local = datetime.fromtimestamp(now, schedules.JST)
    if local.hour % 6 or local.minute >= 20 or (local.weekday() == 1 and local.hour == 0):
        return False
    if local.weekday() == 3 and now < schedules.deadline(now):
        return False
    with deferred.ledger(state) as rows:
        if set(rows) != {deferred.WEEKLY}:
            return False
        item = rows[deferred.WEEKLY]
        if item['status'] != 'waiting' or item['due'] > now:
            return False
    for name in ('game-trial-cleanup.json', 'confirmation-maintenance.json', 'reboot-vms-pending.json', 'publication-test.json'):
        if (state / name).exists() or (state / name).is_symlink():
            return False
    try:
        require_no_maintenance(state)
        return deferred.home(settings)
    except Exception:
        print('通常配置と復帰の完了を確認できないため週次確認を保留します', flush=True)
        return False


######################################################################################################################################################
# reschedule 関数
# 定期点検の排他を解放してから既存の時間制限付きサービスに再予約する。
######################################################################################################################################################
def reschedule(settings, state):
    from maintenance import deferred
    from core.automation_runtime import privileged
    from confirmation.run.confirmation_automatic import history
    now = time.time()
    if not eligible(settings, state, now):
        return
    if schedules.same_week(history(settings, state).get('last_weekly'), now):
        deferred.completed(state, deferred.WEEKLY, now)
        return
    privileged(settings, ['systemctl', 'start', '--no-block', 'linux-confirmation.service'], timeout=30)


######################################################################################################################################################
# scheduled 関数
# 排他の取得後にも開始窓と保守状態を確認する。
######################################################################################################################################################
def scheduled(settings, state):
    from bootstrap.automation_gate import decision
    from maintenance import deferred
    from confirmation.run import confirmation_automatic as auto
    from core.operation_lock import acquire
    path = state / 'running.lock'
    if path.is_symlink() or not (state / 'operations-ready').is_file():
        raise SetupError('定期確認の準備が整っていません')
    with path.open('a') as lock:
        try:
            acquire(lock, timeout=0)
        except SetupError:
            return hold(state, '排他取得不可') if schedules.due(time.time()) else 0
        now = time.time()
        maintenance = state / 'confirmation-maintenance.json'
        if not schedules.due(now) and not eligible(settings, state, now):
            print('開始時間外のため見送り')
            return 0
        try:
            if maintenance.is_symlink() or (maintenance.exists() and not decision(maintenance.read_text(), now)):
                return hold(state, '保守中')
        except (ValueError, OSError):
            hold(state, '保守期限または記録を確認できません')
            raise
        if Path('/var/lib/linux-recovery/recovery_guest.py').is_file():
            from maintenance.recovery_guest import maintenance as paused, displaced
            if paused() or displaced():
                return hold(state, '保守・隔離・移設中')
            try:
                deferred.scheduled(settings, state, deferred.WEEKLY)
                with deferred.ledger(state) as rows:
                    waiting = any(key != deferred.WEEKLY for key in rows)
                if waiting or not deferred.home(settings):
                    return hold(state, '通常配置と復帰処理の確認待ち')
            except Exception:
                hold(state, '通常配置を確認できません')
                raise
        if (state / 'game-trial-cleanup.json').exists():
            return hold(state, '隔離試験の回収待ち')
        for name in ('minecraft-backup', 'backup', 'monthly-restore', 'update', 'upgrade', 'containerd'):
            pending = state / (name + '-pending.json')
            if pending.exists() or pending.is_symlink():
                return hold(state, name + ' が未完了')
        previous = auto.history(settings, state).get('last_weekly')
        if schedules.same_week(previous, now):
            retry(settings, state)
            deferred.completed(state, deferred.WEEKLY, now)
            print('今週の確認は成功済みです')
            return 0
        values = auto.run(settings, state, locked=True)
        stamp = auto.history(settings, state).get('last_weekly')
        if values and all(value in ('OK', '対象なし') for value in values.values()) and schedules.same_week(stamp, time.time()) and stamp >= int(now):
            auto.dispatch_result(settings, state)
            deferred.completed(state, deferred.WEEKLY, now)
            return 0
        auto.dispatch_result(settings, state)
        return 1


######################################################################################################################################################
# main 関数
# 定期起動は制御機の専用入口だけで受け付ける。
######################################################################################################################################################
def main():
    from apps import SETTINGS
    from core.automation_runtime import load_settings, require_controller
    if sys.argv[1:] != ['confirmation-weekly', '--scheduled'] or os.environ.get('GITHUB_ACTIONS'):
        raise SetupError('定期確認の起動条件が違います')
    settings = load_settings(SETTINGS)
    require_controller(settings)
    state = Path.home() / '.local/state/linux-setup'
    os.environ['LINUX_CONFIRMATION'] = 'scheduled'
    try:
        return scheduled(settings, state)
    except Exception:
        from confirmation.run.confirmation_automatic import notice
        notice(settings, state, '定期確認の実行または結果登録に失敗しました')
        return 1


######################################################################################################################################################
# complete 関数
# 試験と回収の完了後に限り、同じ実行で得た週次全件のCSVと成功記録を一緒に確定する。
######################################################################################################################################################
def complete(settings, state, values, started, commit, catalog_hash):
    from confirmation.run import confirmation_automatic as auto, confirmation_results as results, confirmation_weekly_proof as evidence
    from confirmation.run.confirmation_suite import CATALOG, catalog
    music = settings.get('features', {}).get('smb', True)
    if type(music) is not bool or any((values.get(k) == '対象なし') == music for k in evidence.MUSIC):
        return False
    if set(values) != set(auto.WEEKLY) or any(v != 'OK' and (v != '対象なし' or k not in evidence.OPTIONAL) for k, v in values.items()):
        return False
    saved = auto.history(settings, state)
    if saved.get('started') != started or saved.get('action') != 'weekly' or saved['catalog'] != catalog_hash or auto.revision() != commit:
        raise SetupError('週次試験の対象が変わりました')
    items = catalog()
    rows = results.latest(state, items)
    stamp = int(time.time())
    from datetime import datetime, timezone
    for row in rows:
        key = row['id']
        if not music and key in evidence.MUSIC_ITEMS:
            row.update(at=datetime.fromtimestamp(stamp, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), commit=commit, result='対象なし')
            continue
        if key not in values:
            continue
        if values[key] != '対象なし':
            entry = saved['items'][key]
            if entry['commit'] != commit or entry['at'] != saved['last_completed'] or entry['action'] != 'weekly' or entry['status'] != values[key]:
                raise SetupError('別の試験の結果が含まれています')
        row.update(at=datetime.fromtimestamp(stamp, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), commit=commit, result=values[key])
    raw = results.csv_bytes(rows, items)
    proof = dict(music=music, at=stamp, commit=commit, catalog=catalog_hash, csv=evidence.digest(raw), content=raw.decode())
    if not evidence.verify(proof, raw, CATALOG.read_bytes()) or time.time() - started >= 85 * 60:
        raise SetupError('週次の結果または経過時間が不正です')
    saved.update(last_weekly=stamp, weekly_proof=proof)
    private_write(state / 'confirmation-publication.json', json.dumps({'at': stamp}))
    private_write(state / 'confirmation-automatic.json', json.dumps(saved, ensure_ascii=False))
    return True

if __name__ == '__main__':
    raise SystemExit(main())
