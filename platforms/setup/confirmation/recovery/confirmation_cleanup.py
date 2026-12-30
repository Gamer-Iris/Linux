######################################################################################################################################################
# ファイル   : confirmation_cleanup.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""今回作る対象を先に記録し、中断後も対象を限定して削除する。"""
import json
from pathlib import Path
import re

from apps import kubectl
from core.automation_runtime import private_write
from security.ssh_keys import SetupError


######################################################################################################################################################
# read 関数
# 所有者限定の通常ファイルだけを読む。
######################################################################################################################################################
def read(path):
    if not path.exists():
        return []
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise SetupError('後片付け記録の権限が不正です')
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, list):
        raise SetupError('後片付け記録が不正です')
    for item in value:
        if not isinstance(item, dict) or set(item) != {'kind', 'name', 'namespace', 'owner'}:
            raise SetupError('後片付け記録が不正です')
        if item['kind'] not in ('pod', 'namespace', 'job') or not re.fullmatch(r'(?:linux-browser-|test-confirmation-)[a-f0-9]{16}', item['name']) or not re.fullmatch('[a-f0-9]{32}', item['owner']):
            raise SetupError('後片付け記録の対象が不正です')
        if item['kind'] == 'namespace' and item['namespace'] or item['kind'] in ('pod', 'job') and not re.fullmatch('[a-z0-9-]{1,63}', item['namespace']):
            raise SetupError('後片付け記録の配置先が不正です')
    return value


######################################################################################################################################################
# remember 関数
# 作成要求を出す前に一意な名前と識別子を保存する。
######################################################################################################################################################
def remember(path, kind, name, namespace, owner):
    if kind not in ('pod', 'namespace', 'job') or not re.fullmatch(r'(?:linux-browser-|test-confirmation-)[a-f0-9]{16}', name) or not re.fullmatch('[a-f0-9]{32}', owner):
        raise SetupError('後片付けの対象が不正です')
    values = read(path)
    entry = {'kind': kind, 'name': name, 'namespace': namespace, 'owner': owner}
    if entry not in values:
        values.append(entry)
    private_write(path, json.dumps(values))


######################################################################################################################################################
# forget 関数
# 不存在を確認した後だけ記録から外す。
######################################################################################################################################################
def forget(path, name):
    private_write(path, json.dumps([item for item in read(path) if item['name'] != name]))


######################################################################################################################################################
# cleanup 関数
# 所有識別子を読んで照合し、別の物を削除しない。
######################################################################################################################################################
def cleanup(path):
    failures = 0
    for item in read(path):
        try:
            prefix = ['-n', item['namespace']] if item['namespace'] else []
            raw = kubectl(*prefix, 'get', item['kind'], item['name'], '--ignore-not-found=true', '-o', 'json').stdout
            if raw.strip():
                value = json.loads(raw)
                if value['metadata'].get('annotations', {}).get('confirmation-owner') != item['owner']:
                    raise SetupError('後片付けの識別子が違います')
                kubectl(*prefix, 'delete', item['kind'], item['name'], '--wait=true', '--timeout=180s')
                if kubectl(*prefix, 'get', item['kind'], item['name'], '--ignore-not-found=true', '-o', 'name').stdout.strip():
                    raise SetupError('後片付けの対象が残っています')
            forget(path, item['name'])
        except Exception:
            failures += 1
    if failures:
        raise SetupError('後片付けできない対象があります。所有者限定の記録を保持しました')
    return True


######################################################################################################################################################
# clean 関数
# 証拠が残る対象を成功扱いにしない。
######################################################################################################################################################
def clean(state):
    if (state / 'game-trial-cleanup.json').exists():
        raise SetupError('隔離試験機の回収が残っています')
    cleanup(state / 'confirmation-resources.json')
    from confirmation.configuration.confirmation_homepage_isolated import finish
    finish(state)
    if (state / 'confirmation-pc-pending.json').exists():
        raise SetupError('PCの記録照合の後片付けが残っています')
    if any(state.glob('confirmation-compare-test-*.key.json')) or (state / 'confirmation-compare-smb.json').exists() or (state / 'confirmation-compare-pending.json').exists():
        raise SetupError('比較鍵または共有の一時接続の後片付けが残っています')
    if (state / 'confirmation-restore-cleanup.json').exists():
        raise SetupError('旧クラスタの隔離復元の後片付けが残っています')
    if (state / 'confirmation-archive-cleanup.json').exists():
        raise SetupError('作り直し前の記録の後片付けが残っています')
    if (state / 'confirmation-external-cleanup.json').exists():
        raise SetupError('外部試験のリポジトリの後片付けが残っています')
    return True
