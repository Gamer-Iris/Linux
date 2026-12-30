######################################################################################################################################################
# ファイル   : confirmation_comparison.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""共通の前後比較を、対象ごとの確認結果に結び付ける。"""
import json
from pathlib import Path

from core.automation_runtime import private_write
from security.ssh_keys import SetupError
from confirmation.recovery import confirmation_compare as compare
from confirmation.run import confirmation_collect as collect
from confirmation.recovery.confirmation_operations import private_json


######################################################################################################################################################
# directory 関数
# 既存の所有者限定フォルダだけを、引継ぎ先として受け入れる。
######################################################################################################################################################
def directory(path):
    import os
    if not path.is_absolute() or not path.is_dir() or path.is_symlink() or path.resolve() != path or path.stat().st_mode & 0o077 or path.stat().st_uid != os.getuid():
        raise SetupError('比較記録は所有者限定のフォルダを指定してください')
    return path


######################################################################################################################################################
# changed_targets 関数
# 本体の完了記録と実ファイルを照合し、実際に変えた認証だけを特定する。
######################################################################################################################################################
def changed_targets(settings, temporary, state, run, temporary_path):
    import hashlib
    from datetime import datetime
    from apps import SETTINGS
    from security.credentials import changes
    if temporary is None or temporary_path is None:
        return set()
    path = Path.home() / '.local/state/linux-setup/credentials-complete.json'
    record = private_json(path)
    snapshot = private_json(state / ('confirmation-compare-' + run + '-configuration.before.json'))
    if path.stat().st_mtime < datetime.fromisoformat(snapshot['time']).timestamp():
        raise SetupError('認証変更の記録が今回の試験より古いです')
    current_hash = hashlib.sha256(SETTINGS.read_bytes()).hexdigest()
    temporary_hash = hashlib.sha256(temporary_path.read_bytes()).hexdigest()
    if record['settings_sha256'] != current_hash or record['before_sha256'] != temporary_hash or not {'resume', 'distribute'} <= set(record['complete']):
        raise SetupError('認証の復旧記録と比較用の設定が違います')
    fields = changes(temporary, settings)
    targets = set()
    from maintenance.optional_services import enabled
    music = enabled(settings)['smb']
    if ('smb.password' if music else 'backup.smb_password') in fields:
        if 'configuration' not in record['complete'] or not music and 'backup-authentication' not in record['complete']:
            raise SetupError('共有の認証復旧が未完了です')
        targets.add('O13-08')
    from core.operations_runtime import Remote
    previous, current = Remote(temporary), Remote(settings)
    for index, name in enumerate(('pve-04', 'pve-05', 'pve-06'), 1):
        if previous.hosts[name]['password'] != current.hosts[name]['password']:
            if 'password-' + name not in record['complete'] or not fields:
                raise SetupError('機器の認証復旧が未完了です')
            targets.add('O13-0' + str(index))
    return targets


######################################################################################################################################################
# authentication 関数
# 否認を試す前に記録し、中断や再実行で同じ値を再試行しない。
######################################################################################################################################################
def authentication(settings, temporary, state, run, temporary_path=None):
    path = state / ('confirmation-compare-' + run + '.auth.json')
    if path.exists() or path.is_symlink():
        value = private_json(path)
        if value.get('run') != run:
            raise SetupError('認証確認の所属が違います')
        return value['results']
    results = {'O13-' + str(number).zfill(2): None for number in range(1, 9)}
    private_write(path, json.dumps({'run': run, 'results': results}))
    try:
        changed = changed_targets(settings, temporary, state, run, temporary_path)
    except Exception:
        changed = set()
    for number in results:
        try:
            operation = collect.physical_auth if number in ('O13-01', 'O13-02', 'O13-03') else collect.service_auth
            if operation is collect.physical_auth:
                results[number] = operation(settings, temporary, [number])[number] if number in changed else None
            else:
                results[number] = operation(settings, temporary if number in changed else None, state, [number])[number]
        except Exception:
            results[number] = None
        private_write(path, json.dumps({'run': run, 'results': results}))
    return results


######################################################################################################################################################
# exercise 関数
# 対象ごとに設定・状態・認証を比較し、欠落を合格へ変換しない。
######################################################################################################################################################
def exercise(settings, state, run, domain, mode, commit, temporary=None, temporary_path=None, *, history_state=None):
    changing = ()
    invalid = []
    operation = {'configuration': collect.configuration, 'protected': collect.protected, 'repository': collect.repository}[domain]

    ##################################################################################################################################################
    # tasks 関数
    # 取得元は全機器のcommit・URL・未変更状態もその場で検査する。
    ##################################################################################################################################################
    def tasks():
        values = operation(settings)
        if domain != 'repository':
            return values
        hosts = {'pve-0' + str(index) for index in range(1, 7)} | {'ubuntu-101', 'ubuntu-201', 'ubuntu-301'}
        if set(values) != hosts | {'pods'}:
            raise SetupError('九台とPodの比較対象が揃っていません')
        wrapped = {}
        for name, read in values.items():
            ##########################################################################################################################################
            # checked 関数
            # 読めた不一致は読取り失敗と分け、項目名だけを残す。
            ##########################################################################################################################################
            def checked(name=name, read=read):
                value = read()
                if name != 'pods':
                    if value['dirty']:
                        invalid.append(name + '/dirty')
                    if value['commit'] != commit:
                        invalid.append(name + '/commit')
                    if value['origin'] != 'https://github.com/' + settings['github']['owner'] + '/' + settings['github']['repo'] + '.git':
                        invalid.append(name + '/origin')
                return value
            wrapped[name] = checked
        return wrapped
    if domain == 'repository':
        changing = tuple(name + '/' + field for name in sorted({'pve-0' + str(index) for index in range(1, 7)} | {'ubuntu-101', 'ubuntu-201', 'ubuntu-301'}) for field in ('commit', 'origin'))
    observed = compare.capture(state, run, domain, mode, commit, tasks, changing, invalid)
    if invalid:
        observed['differences'] = sorted(set(observed['differences'] + invalid))
        observed['status'] = 'NG'
    status = observed['status']
    reason = '、'.join(observed['differences'] + observed['unreadable'])
    if mode == 'before':
        return {'status': status, 'reason': reason or '比較前の記録を保存しました'}
    if domain == 'configuration':
        authenticated = authentication(settings, temporary, state, run, temporary_path)
        return {number: {'status': 'NG' if passed is False or status == 'NG' else '未確認' if passed is None or status == '未確認' else 'OK', 'reason': reason or ('パスワード不要、通信失敗、または今回の認証復旧の記録不足' if passed is None and number in ('O13-01','O13-02','O13-03') else 'ゲームの外部通信の遮断を確認できません' if number == 'O13-06' and passed is not True else '現在の認証を確認できません' if passed is not True else '')} for number, passed in authenticated.items()}
    if domain == 'repository' and status != 'NG':
        from datetime import datetime, timezone
        from confirmation.run import confirmation_automatic as auto
        local = history_state or state
        receipt = auto.history(settings, local).get('items', {}).get('R05-01', {})
        source = auto.environment(local)
        before = private_json(state / ('confirmation-compare-' + run + '-repository.before.json'))
        current = receipt.get('action') == 'sync-repository' and receipt.get('commit') == commit
        current = current and source.get('uid') and receipt.get('environment') == source
        if not current or not datetime.fromisoformat(before['time']).timestamp() <= receipt.get('at', 0) <= datetime.now(timezone.utc).timestamp():
            status, reason = '未確認', '今回の同期の完了案内を確認できません'
        elif receipt['status'] != 'OK':
            status, reason = receipt['status'], '同期先と完了案内の照合が成立しません'
    return {('H02-01' if domain == 'protected' else 'R05-01'): {'status': status, 'reason': reason}}
