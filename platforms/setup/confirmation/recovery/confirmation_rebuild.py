######################################################################################################################################################
# ファイル   : confirmation_rebuild.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""PCの解体と鍵回収を結び、旧鍵をサーバーへ送らず再構築を照合する。"""
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

from core.automation_runtime import private_write
from security.ssh_client import private_file
from security.ssh_keys import SetupError
from confirmation.run import confirmation_receipts as receipts



MARKER = 'confirmation-rebuild.json'


######################################################################################################################################################
# script 関数
# 操作を三種類へ固定し、秘密を含まない照合用記録だけを標準入力で渡す。
######################################################################################################################################################
def script(mode, value=None):
    if mode not in ('export', 'inspect', 'restore'):
        raise SetupError('引継ぎの操作が違います')
    data = base64.b64encode(json.dumps({'mode':mode, 'value':value}).encode()).decode()
    return 'set -eu\ncd "$HOME/Linux/platforms/setup"\npython3 - <<\'REBUILD_CHECK\'\nimport base64,json\nfrom pathlib import Path\nfrom core.automation_runtime import load_settings\nfrom apps import SETTINGS\nfrom confirmation.recovery.confirmation_rebuild import server\nrequest=json.loads(base64.b64decode("' + data + '"))\nprint(json.dumps(server(load_settings(SETTINGS),Path.home()/".local/state/linux-setup",request["mode"],request["value"])))\nREBUILD_CHECK\n'


######################################################################################################################################################
# before 関数
# 解体開始前に記録だけをPCへ回収し、再開時は最初の記録を保持する。
######################################################################################################################################################
def before(folder, keys, send):
    path = folder/MARKER
    if path.exists():
        private_file(path)
        saved = json.loads(path.read_text(encoding='utf8'))
        if saved.get('purpose') != 'confirmation-rebuild' or saved.get('consumed') or saved.get('keys') != str(keys.resolve()):
            raise SetupError('別の作り直しの記録があります')
        return
    saved = {'purpose':'confirmation-rebuild', 'keys':str(keys.resolve()), 'source':None, 'complete':False}
    try:
        saved['source'] = json.loads(send(script('export')))
    finally:
        private_write(path, json.dumps(saved))


######################################################################################################################################################
# completed 関数
# 解体の実完了記録を検証してから、鍵回収で照合できる状態にする。
######################################################################################################################################################
def completed(folder, receipt):
    path = folder/MARKER
    private_file(path)
    private_file(receipt)
    saved = json.loads(path.read_text(encoding='utf8'))
    value = json.loads(receipt.read_text(encoding='utf8'))
    receipts.validate(value, 'teardown', value['run'])
    if saved.get('purpose') != 'confirmation-rebuild' or saved.get('consumed'):
        raise SetupError('作り直し記録の所属が違います')
    saved.update(receipt=value, complete=True)
    private_write(path, json.dumps(saved))


######################################################################################################################################################
# old_keys_denied 関数
# PCに既に保管した旧鍵を一回ずつ使い、新しい接続先記録で拒否を確認する。
######################################################################################################################################################
def old_keys_denied(binary, hosts, keys, known, expected):
    keygen = Path(binary).with_name('ssh-keygen.exe' if os.name == 'nt' else 'ssh-keygen')
    if not keygen.is_file():
        available = shutil.which('ssh-keygen')
        if not available:
            raise SetupError('既存の公開鍵確認の道具がありません')
        keygen = Path(available)
    if {host['name'] for host in hosts} != set(receipts.HOSTS):
        raise SetupError('旧鍵の照合対象が違います')
    answer = True
    for host in hosts:
        key = keys/host['name']/'id_ed25519'
        private_file(key)
        derived = subprocess.run([str(keygen), '-y', '-P', '', '-f', str(key)], capture_output=True, timeout=20, check=True).stdout.split()
        if len(derived) < 2 or derived[0] != b'ssh-ed25519':
            raise SetupError('旧鍵の形式が違います')
        fingerprint = 'SHA256:' + base64.b64encode(hashlib.sha256(base64.b64decode(derived[1], validate=True)).digest()).decode().rstrip('=')
        if fingerprint != expected[host['name']]:
            raise SetupError('解体した旧鍵と記録が違います')
        from tools.collect_keys import known_option
        command = [binary, '-F', 'none', '-T', '-i', str(key), '-o', 'IdentityAgent=none', '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes', '-o', 'PreferredAuthentications=publickey', '-o', 'ConnectTimeout=15', '-o', 'StrictHostKeyChecking=yes', '-o', 'GlobalKnownHostsFile=/dev/null', '-o', known_option(known), host['user']+'@'+host['ip'], 'true']
        result = subprocess.run(command, capture_output=True, timeout=30, env=dict(os.environ, LC_ALL='C'))
        answer = result.returncode == 255 and b'Permission denied (publickey' in result.stderr and answer
    return answer


######################################################################################################################################################
# before_replace 関数
# 差し替え前に解体時の鍵の拒否を確認し、新しい鍵と接続先の検証値に結び付ける。
######################################################################################################################################################
def before_replace(folder, keys, state, binary, hosts, hashes):
    path = folder / MARKER
    private_file(path)
    saved = json.loads(path.read_text(encoding='utf8'))
    if saved.get('purpose') != 'confirmation-rebuild' or saved.get('complete') is not True or saved.get('keys') != str(keys.resolve()):
        raise SetupError('解体を完了したときの鍵の保存先と記録を指定してください')
    receipt = receipts.validate(saved['receipt'], 'teardown', saved['receipt']['run'])
    proof = state / 'rebuild-verified.json'
    verified = {'run': receipt['run'], 'hashes': hashes}
    if proof.exists():
        private_file(proof)
        if json.loads(proof.read_text(encoding='utf8')) == verified:
            return
    if not old_keys_denied(binary, hosts, keys, state / 'next-known-hosts', receipt['fingerprints']):
        raise SetupError('以前の鍵が拒否されたことを確認できません。差し替えを中止します')
    private_write(proof, json.dumps(verified))


######################################################################################################################################################
# after 関数
# 新しい鍵の回収時に照合し、応答を確認した後だけPCの一時的な引継ぎ内容を消す。
######################################################################################################################################################
def after(folder, current_keys, binary, hosts, send):
    path = folder/MARKER
    private_file(path)
    saved = json.loads(path.read_text(encoding='utf8'))
    if saved.get('purpose') != 'confirmation-rebuild' or saved.get('complete') is not True:
        raise SetupError('解体の完了記録がありません')
    if saved.get('consumed'):
        return saved['results']
    value = receipts.validate(saved['receipt'], 'teardown', saved['receipt']['run'])
    keys = Path(saved['keys'])
    from tools.collect_keys import key_state, verify_files
    state = key_state(current_keys)
    if keys.resolve() == current_keys.resolve():
        proof = state / 'rebuild-verified.json'
        private_file(proof)
        verified = json.loads(proof.read_text(encoding='utf8'))
        if verified['run'] != value['run']:
            raise SetupError('旧鍵の拒否を確認した解体記録と違います')
        verify_files(current_keys, state / 'known_hosts', verified['hashes'])
        denied = True
    else:
        try:
            denied = old_keys_denied(binary, hosts, keys, state / 'known_hosts', value['fingerprints'])
        except Exception:
            denied = None
    request = {'source':saved['source'], 'receipt':value, 'denied':denied}
    result = json.loads(send(script('restore', request)))
    if set(result) != {'O12-04','R02-01','R02-02'} or any(status not in ('OK','NG','未確認') for status in result.values()):
        raise SetupError('再構築の照合結果が不正です')
    if any(status != 'OK' for status in result.values()):
        saved['results'] = result
        private_write(path, json.dumps(saved))
        return result
    private_write(path, json.dumps({'purpose':'confirmation-rebuild','complete':True,'consumed':True,'run':value['run'],'results':result}))
    return result


######################################################################################################################################################
# server 関数
# 実際の状態と記録を照合して最新結果を保存し、解体前の日時を変更せず引き継ぐ。
######################################################################################################################################################
def server(settings, state, mode, value=None):
    from confirmation.run.confirmation_suite import catalog; from confirmation.run.confirmation_suite import identity
    from confirmation.recovery.confirmation_archive import archive; from confirmation.recovery.confirmation_archive import restore
    from confirmation.run.confirmation_results import latest; from confirmation.run.confirmation_results import validate; from confirmation.run.confirmation_results import save_latest
    from confirmation.recovery.confirmation_operations import private_json
    from confirmation.run.confirmation_automatic import history; from confirmation.run.confirmation_automatic import revision; from confirmation.run.confirmation_automatic import dispatch_result
    items, current = catalog(), identity()
    path = state/'confirmation-items.json'
    if mode == 'export':
        import time
        marker = state / 'confirmation-maintenance.json'
        if not marker.exists():
            private_write(marker, json.dumps({'maintenance_until': int(time.time()) + 86400}))
        from apps import kubectl
        from confirmation.recovery.confirmation_cleanup import clean
        record = private_json(path)
        from confirmation.run.confirmation_suite import merge_observations
        merge_observations(state, record, items)
        record['cleanup'] = clean(state)
        cluster_uid = json.loads(kubectl('get','namespace','kube-system','-o','json').stdout)['metadata']['uid']
        reasons = {number:row.get('reason','') for number,row in history(settings,state).get('items',{}).items()}
        return {'archive':archive(record, current, items, settings), 'latest':latest(state, items), 'cluster_uid':cluster_uid, 'reasons':reasons}
    if mode != 'restore' or not isinstance(value, dict) or set(value) != {'source','receipt','denied'} or (value['denied'] is not None and type(value['denied']) is not bool):
        raise SetupError('再構築の照合要求が不正です')
    receipt = receipts.validate(value['receipt'], 'teardown', value['receipt']['run'])
    result = dict.fromkeys(('O12-04','R02-01','R02-02'), '未確認')
    try:
        observed = receipts.observe(settings)
        protected = next(row for row in latest(state,items) if row['id']=='H02-01')
        stamp = datetime.fromisoformat(protected['at'].replace('Z','+00:00')) if protected['at'] else None
        checked = protected['result']=='OK' and protected['commit']==revision() and stamp is not None and datetime.fromisoformat(receipt['completed_at']) <= stamp <= datetime.now(timezone.utc)
        statuses = receipts.rebuild_statuses(receipt, observed, checked, value['denied'])
        result.update({number:'OK' if status else 'NG' for number,status in zip(('R02-01','R02-02'),statuses)})
        if value['denied'] is None:
            result['R02-02'] = '未確認'
    except Exception:
        pass
    try:
        source = value['source']
        if source['cluster_uid'] != receipt['cluster_uid']:
            raise SetupError('解体前の記録とクラスタが違います')
        recovered = restore(source['archive'], current, items, settings)
        previous = validate(source['latest'], items)
        reasons = source.get('reasons', {})
        if not isinstance(reasons,dict) or set(reasons)-{item['id'] for item in items} or any(not isinstance(reason,str) for reason in reasons.values()):
            raise SetupError('引継ぎ理由の形式が違います')
        record = private_json(path) if path.exists() else {'schema':1,'identity':current,'cleanup':True,'items':{row['id']:{'status':'未確認','reason':'未実施','phase':''} for row in items}}
        if record['identity'] != current or any(record['items'][number]['status']!='未確認' and record['items'][number]!=row for number,row in recovered.items()):
            raise SetupError('別の実行記録を上書きできません')
        record['items'].update(recovered)
        record['archived_source'] = source['archive']['source']
        record['items']['O12-04'] = {'status':'OK','reason':'PCに退避した記録の出所と内容を照合','phase':'作り直し後'}
        private_write(path,json.dumps(record))
        from confirmation.run.confirmation_automatic import catalog_digest
        saved = history(settings,state)
        saved.update(schema=2, catalog=catalog_digest())
        for number,row in previous.items():
            if row['result'] in ('未実施','対象なし'):
                continue
            stamp = datetime.fromisoformat(row['at'].replace('Z','+00:00')).timestamp()
            if stamp > saved.setdefault('items',{}).get(number,{}).get('at',-1):
                saved['items'][number] = {'status':row['result'],'at':stamp,'commit':row['commit'],'reason':reasons.get(number,''),'action':'rebuild-inherited'}
        private_write(state/'confirmation-automatic.json',json.dumps(saved))
        result['O12-04'] = 'OK'
    except SetupError:
        result['O12-04'] = 'NG'
    except Exception:
        pass
    save_latest(settings,state,result,'rebuild')
    try:
        dispatch_result(settings,state)
    except Exception:
        private_write(state/'confirmation-notification-pending.json','{}')
    return result
