######################################################################################################################################################
# ファイル   : confirmation_archive.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""作り直し前の記録を保護する機器へ預け、同じ資材でだけ取り戻す。"""
import base64
import hashlib
import json
from pathlib import Path

from core.operations_runtime import Remote
from security.ssh_keys import SetupError


######################################################################################################################################################
# source_identity 関数
# 生成した認証値を除き、処理と固定版の全ファイルを照合する。
######################################################################################################################################################
def source_identity():
    root = Path(__file__).resolve().parents[3]
    selected = []
    for path in root.rglob('*'):
        if not path.is_file() or '__pycache__' in path.parts or path.suffix not in ('.py', '.sh', '.js', '.java', '.xml', '.json', '.j2', '.txt', '.yml', '.yaml'):
            continue
        if path.name in ('settings_secret.yml', 'settings_public.yml') or 'secrets' in path.parts:
            continue
        selected.append(path)
    digest = hashlib.sha256()
    for path in sorted(selected):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


######################################################################################################################################################
# transfer 関数
# 固定した所有者限定の試験記録だけを扱い、他の記録を削除しない。
######################################################################################################################################################
def transfer(settings, mode, value=None):
    if mode not in ('save', 'read', 'remove'):
        raise SetupError('試験記録の扱いが不正です')
    payload = base64.b64encode(json.dumps({'mode': mode, 'value': value}).encode()).decode()
    program = '''import base64,json,os,pathlib,stat,sys
request=json.loads(base64.b64decode("PAYLOAD"))
folder=pathlib.Path('/var/lib/linux-confirmation-test')
path=folder/'test-before.json'
if folder.is_symlink(): raise RuntimeError('folder')
if request['mode']=='remove' and not folder.exists(): sys.exit(0)
if request['mode']=='save' and not folder.exists(): folder.mkdir(mode=0o700)
if not folder.is_dir() or folder.stat().st_uid!=0 or folder.stat().st_mode & 0o077: raise RuntimeError('owner')
if path.is_symlink(): raise RuntimeError('link')
if request['mode']=='remove' and not path.exists() and not list(folder.iterdir()):
    folder.rmdir();sys.exit(0)
if request['mode']=='save':
    if path.exists():
        if json.loads(path.read_text())!=request['value']: raise RuntimeError('existing')
    else:
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as output: json.dump(request['value'],output)
if not path.is_file() or path.stat().st_uid!=0 or path.stat().st_mode & 0o077: raise RuntimeError('record')
saved=json.loads(path.read_text())
if saved.get('purpose')!='confirmation-before': raise RuntimeError('purpose')
if request['mode']=='remove':
    if saved!=request['value'] or set(p.name for p in folder.iterdir())!={'test-before.json'}: raise RuntimeError('changed')
    path.unlink();folder.rmdir()
    if folder.exists(): raise RuntimeError('remaining')
else: print(json.dumps(saved))
'''.replace('PAYLOAD', payload)
    response = Remote(settings).run('pve-04', "python3 - <<'PY'\n" + program + '\nPY\n')
    return json.loads(response.stdout) if mode != 'remove' else None


######################################################################################################################################################
# valid_results 関数
# 有効な項目の結果と実施時期を確認し、設定どおりの除外だけを許す。
######################################################################################################################################################
def valid_results(records, items, settings):
    from confirmation.run.confirmation_suite import inactive_screens
    skipped = inactive_screens(settings, items)
    phases = {item['id']: item['phase'] for item in items}
    for key, item in records.items():
        if key in skipped and item == skipped[key]:
            continue
        if item.get('status') not in ('OK', 'NG', '未確認') or item['status'] == 'OK' and item.get('phase') != phases[key]:
            return False
    return True


######################################################################################################################################################
# archive 関数
# 実行器の現在の記録から作り直し前の項目だけを選ぶ。
######################################################################################################################################################
def archive(record, current, items, settings=None):
    if record.get('schema') != 1 or record.get('identity') != current or record.get('cleanup') is not True:
        raise SetupError('現在の確認試験と後片付けの記録が必要です')
    numbers = {item['id'] for item in items if item['phase'] == '作り直し前'}
    selected = {number: record['items'][number] for number in numbers}
    if not valid_results(selected, items, settings):
        raise SetupError('作り直し前の結果が不正です')
    return {'purpose': 'confirmation-before', 'source': current, 'items': selected}


######################################################################################################################################################
# restore 関数
# 別の処理、版、項目一覧の結果を引き継がない。
######################################################################################################################################################
def restore(saved, current, items, settings=None):
    expected = {item['id'] for item in items if item['phase'] == '作り直し前'}
    source = saved.get('source', {})
    if saved.get('purpose') != 'confirmation-before' or source.get('code') != current['code'] or source.get('catalog') != current['catalog'] or set(saved.get('items', {})) != expected:
        raise SetupError('作り直し前後の資材か試験記録が違います')
    if not valid_results(saved['items'], items, settings):
        raise SetupError('引き継ぐ結果の時期が不正です')
    return saved['items']
