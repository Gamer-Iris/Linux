######################################################################################################################################################
# ファイル   : confirmation_compare.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""実行ごとの鍵で項目を記録し、値を出さずに前後を比較する。"""
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
import re
import secrets

from core.automation_runtime import private_write
from confirmation.recovery.confirmation_operations import private_json
from security.ssh_keys import SetupError


######################################################################################################################################################
# flatten 関数
# 空の入れ物と値の型も含め、全項目を一意なJSONパスへ分ける。
######################################################################################################################################################
def flatten(value, prefix=''):
    if isinstance(value, dict) and value:
        return {path: item for key, child in value.items() for path, item in flatten(child, prefix + '/' + str(key).replace('~', '~0').replace('/', '~1')).items()}
    if isinstance(value, list) and value:
        return {path: item for index, child in enumerate(value) for path, item in flatten(child, prefix + '/' + str(index)).items()}
    return {prefix or '/': value}


######################################################################################################################################################
# encoded 関数
# 値を保存せず、実行専用鍵によるHMACだけを返す。
######################################################################################################################################################
def encoded(value, key):
    return {path: hmac.new(key, json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode(), hashlib.sha256).hexdigest() for path, item in flatten(value).items()}


######################################################################################################################################################
# capture 関数
# 読めない記録を合格にせず、変更を許した項目も実際の更新を要求する。
######################################################################################################################################################
def capture(state, run, domain, mode, commit, collect, changing=(), invalid=()):
    if not re.fullmatch('test-[a-f0-9]{32}', run) or domain not in ('configuration', 'protected', 'repository') or mode not in ('before', 'after') or not re.fullmatch('[a-f0-9]{40}', commit):
        raise SetupError('比較の識別子が不正です')
    stem = state / ('confirmation-compare-' + run + '-' + domain)
    key_path = stem.with_suffix('.key.json')
    before = stem.with_suffix('.before.json')
    after = stem.with_suffix('.after.json')
    destination = before if mode == 'before' else after
    if destination.exists() or destination.is_symlink():
        raise SetupError('比較記録を上書きしません')
    if mode == 'before':
        if key_path.exists() or key_path.is_symlink():
            raise SetupError('前回の比較鍵を片付けてください')
        descriptor = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf8') as stream:
            json.dump({'run': run, 'domain': domain, 'key': secrets.token_hex(32)}, stream)
    saved_key = private_json(key_path)
    if saved_key['run'] != run or saved_key['domain'] != domain:
        raise SetupError('比較鍵の所属が違います')
    key = bytes.fromhex(saved_key['key'])
    if len(key) != 32:
        raise SetupError('比較鍵が不正です')
    values, unreadable = {}, []
    try:
        tasks = collect()
        if not tasks:
            raise SetupError('比較対象がありません')
        for name, operation in tasks.items():
            try:
                values[name] = encoded(operation(), key)
            except Exception:
                unreadable.append(name)
        record = {'run': run, 'domain': domain, 'commit': commit, 'time': datetime.now(timezone.utc).isoformat(), 'values': values, 'unreadable': unreadable, 'invalid': list(invalid)}
        private_write(destination, json.dumps(record, ensure_ascii=False))
    except Exception:
        if mode == 'before':
            key_path.unlink(missing_ok=True)
        raise
    if mode == 'before':
        return {'status': 'NG' if invalid else '未確認', 'differences': list(invalid), 'unreadable': unreadable}
    old = private_json(before)
    if old.get('run') != run or old.get('domain') != domain:
        raise SetupError('比較前の記録が違います')
    differences = list(old.get('invalid', [])) + list(invalid) + [field for field in changing if not any(field == name + path for name, entries in values.items() for path in entries)]
    missing = sorted(set(old['unreadable'] + unreadable))
    differences = [field for field in differences if field.split('/', 1)[0] not in missing]
    for name in sorted(old['values'].keys() | values.keys()):
        if name in missing:
            continue
        left, right = old['values'].get(name, {}), values.get(name, {})
        for path in sorted(left.keys() | right.keys()):
            full = name + path
            if full in changing:
                if path not in left or path not in right or left[path] == right[path]:
                    differences.append(full)
            elif left.get(path) != right.get(path):
                differences.append(full)
    return {'status': 'NG' if differences else '未確認' if missing else 'OK', 'differences': sorted(set(differences)), 'unreadable': missing}


######################################################################################################################################################
# cleanup 関数
# この道具の所属記録と一致する比較鍵だけを削除する。
######################################################################################################################################################
def cleanup(state):
    for path in state.glob('confirmation-compare-test-*.key.json'):
        value = private_json(path)
        if not re.fullmatch('test-[a-f0-9]{32}', value.get('run', '')) or value.get('domain') not in ('configuration', 'protected', 'repository') or path.name != 'confirmation-compare-' + value['run'] + '-' + value['domain'] + '.key.json':
            raise SetupError('比較鍵の削除対象が違います')
        path.unlink()
        if path.exists():
            raise SetupError('比較鍵が残っています')
