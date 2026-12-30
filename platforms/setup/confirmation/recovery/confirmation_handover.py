######################################################################################################################################################
# ファイル   : confirmation_handover.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################


"""引継ぎ中だけ保持する旧作業鍵で拒否を確認し、最新結果を管理VMへ渡す。"""
import json
import os
from pathlib import Path

from security.ssh_keys import SetupError; from security.ssh_keys import Connection


######################################################################################################################################################
# record_script 関数
# 確認結果を保存し、通知を手配するスクリプトを作る。
######################################################################################################################################################
def record_script(values, action):
    from confirmation.run.confirmation_suite import catalog, SCREEN_RECORDS
    if SCREEN_RECORDS.intersection(values):
        raise SetupError('画面の確認記録の取込元が違います')
    if set(values)-{row['id'] for row in catalog()} or any(value not in ('OK','NG','未確認','対象なし') for value in values.values()):
        raise SetupError('引継ぎ結果の形式が違います')
    if action not in ('proxmox','collect-keys','rebuild'):
        raise SetupError('引継ぎ結果の操作が違います')
    payload=json.dumps({'values':values,'action':action})
    import base64
    data=base64.b64encode(payload.encode()).decode()
    return 'set -eu\ncd "$HOME/Linux/platforms/setup"\npython3 - <<\'CONFIRMATION_RESULT\'\nimport base64,json\nfrom pathlib import Path\nfrom core.automation_runtime import load_settings\nfrom apps import SETTINGS\nfrom confirmation.run.confirmation_results import save_latest\nfrom confirmation.run.confirmation_automatic import dispatch_result\nrequest=json.loads(base64.b64decode(\''+data+"'))\nsettings=load_settings(SETTINGS)\nstate=Path.home()/'.local/state/linux-setup'\nsave_latest(settings,state,request['values'],request['action'])\ntry: dispatch_result(settings,state)\nexcept Exception:\n from core.automation_runtime import private_write\n private_write(state/'confirmation-notification-pending.json','{}')\nCONFIRMATION_RESULT\n"


######################################################################################################################################################
# verify 関数
# 認証の応答と記録の所属を照合し、秘密を残さない。
######################################################################################################################################################
def verify(connection, hosts, controller):
    from core.automation_runtime import private_write
    numbers={name:'H03-'+str(i).zfill(2) for i,name in enumerate([*(f'pve-0{n}' for n in range(1,7)),'ubuntu-101','ubuntu-201','ubuntu-301'],1)}
    values={number:'未確認' for number in numbers.values()}
    descriptor=None
    try:
        if {host['name'] for host in hosts}!=set(numbers):
            raise SetupError('鍵の照合対象は九台です')
        if connection.setup_key.is_symlink() or not connection.setup_key.is_file():
            raise SetupError('引継ぎ前の作業鍵がありません')
        descriptor=os.memfd_create('confirmation-old-key',flags=0)
        os.fchmod(descriptor,0o600)
        os.write(descriptor,connection.setup_key.read_bytes())
        os.lseek(descriptor,0,os.SEEK_SET)
        key=Path('/proc')/str(os.getpid())/'fd'/str(descriptor)
        strict=Connection(connection.state,strict=True)
        strict.known_hosts=connection.known_hosts
        controller_key=connection.state/'login-keys'/controller['name']/'id_ed25519'
        current=strict.with_key(controller,'cat "$HOME/.ssh/id_ed25519.pub"\n',key=controller_key)
        if current.returncode:
            raise SetupError('新しい自動構築鍵を読めません')
        public=current.stdout.strip()
        for host in hosts:
            number=numbers[host['name']]
            try:
                login=connection.state/'login-keys'/host['name']/'id_ed25519'
                positive=strict.with_key(host,'cat "$HOME/.ssh/authorized_keys"\n',key=login)
                expected={public,login.with_suffix('.pub').read_text(encoding='utf8').strip()}
                accepted=positive.returncode==0 and set(positive.stdout.splitlines())==expected
                negative=strict.with_key(host,'true\n',key=key)
                denied=negative.returncode==255 and 'Permission denied (publickey' in negative.stderr
                values[number]='OK' if accepted and denied else 'NG'
            except Exception:
                values[number]='未確認'
    except Exception:
        pass
    finally:
        if descriptor is not None:
            os.close(descriptor)
    # 結果だけを保存し、古い秘密鍵はディスクに書き込まない。
    try:
        private_write(connection.state/'confirmation-handover.json',json.dumps({'items':values}))
        key=connection.state/'login-keys'/controller['name']/'id_ed25519'
        result=connection.with_key(controller,record_script(values,'proxmox'),key=key)
        if result.returncode:
            raise SetupError('確認結果を管理VMへ渡せません')
    except Exception:
        print('鍵の引継ぎ後の確認結果が未送信です。構築の記録は保持します')
    return values
