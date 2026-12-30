######################################################################################################################################################
# ファイル   : confirmation_build.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################


"""構築中の保護対象を同じ記録で比較し、管理VMへ結果だけを引き継ぐ。"""
import json
from types import SimpleNamespace

from core.automation_runtime import private_write
from confirmation.recovery.confirmation_operations import private_json
from confirmation.recovery.confirmation_compare import capture
from confirmation.run.confirmation_collect import protected
from security.ssh_keys import SetupError


######################################################################################################################################################
# BuilderRemoteクラス
# 構築用の接続を確認試験の読取りに使える形にする。
######################################################################################################################################################
class BuilderRemote:
    ##################################################################################################################################################
    # __init__メソッド
    # 構築用の接続とホスト情報を保持する。
    ##################################################################################################################################################
    def __init__(self,connection,hosts):
        self.connection=connection
        self.hosts={host['name']:host for host in hosts}

    ##################################################################################################################################################
    # runメソッド
    # 対象ホストでスクリプトを実行し、標準出力を返す。
    ##################################################################################################################################################
    def run(self,name,script):
        response=self.connection.with_sudo(self.hosts[name],script)
        if response.returncode:
            raise SetupError('保護対象を読めません')
        value=response.stdout.encode() if isinstance(response.stdout,str) else response.stdout
        return SimpleNamespace(stdout=value)


######################################################################################################################################################
# observe 関数
# 構築前後の記録を照合し、値を公開せず結果だけを引き継ぐ。
######################################################################################################################################################
def observe(connection,hosts,settings,commit,mode):
    import uuid
    destination=connection.state/'confirmation-protected'
    values={'H02-01':'未確認'}
    try:
        if destination.is_symlink():
            raise SetupError('保護対象の比較先がリンクです')
        destination.mkdir(mode=0o700,exist_ok=True)
        marker=destination/'run.json'
        if mode=='before' and marker.exists():
            return private_json(marker)
        run='test-'+uuid.uuid4().hex if mode=='before' else private_json(marker)['run']
        remote=BuilderRemote(connection,hosts)
        result=capture(destination,run,'protected',mode,commit,lambda:protected(settings,remote=remote))
        if mode=='before':
            private_write(marker,json.dumps({'run':run,'commit':commit}))
        else:
            values['H02-01']=result['status']
    except Exception:
        pass
    if mode=='after':
        try:
            from confirmation.recovery.confirmation_handover import record_script
            controller=next(host for host in hosts if host['name']=='ubuntu-101')
            key=connection.state/'login-keys/ubuntu-101/id_ed25519'
            result=connection.with_key(controller,record_script(values,'proxmox'),key=key)
            if result.returncode:
                raise SetupError('保護対象の比較結果を渡せません')
            for path in destination.iterdir():
                if path.is_symlink() or not path.is_file():
                    raise SetupError('比較記録に別の内容があります')
                if path.name != 'run.json' and not path.name.startswith('confirmation-compare-'+run+'-protected.'):
                    raise SetupError('別の比較記録を消しません')
            for path in destination.iterdir():
                path.unlink()
            destination.rmdir()
        except Exception:
            print('保護対象の比較記録または引継ぎが未完了です')
    return values
