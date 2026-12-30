######################################################################################################################################################
# ファイル   : confirmation_settings_cycle.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################


"""設定を元へ戻す入口の中で、最初の状態と今回の認証を照合する。"""
import json
import uuid
from pathlib import Path

from core.automation_runtime import private_write
from security.ssh_keys import SetupError
from confirmation.recovery.confirmation_operations import private_json
from confirmation.recovery import confirmation_compare as comparison; from confirmation.run import confirmation_collect as collect



NUMBERS = tuple('O13-' + str(i).zfill(2) for i in range(1,9))


######################################################################################################################################################
# folder 関数
# 今回の設定比較に使う記録の保存先を決める。
######################################################################################################################################################
def folder(state):
    path=state/'confirmation-settings-cycle'
    if path.is_symlink():
        raise SetupError('設定比較の保存先がリンクです')
    path.mkdir(mode=0o700,exist_ok=True)
    return path


######################################################################################################################################################
# prepare 関数
# 設定の変更前に比較用の記録を準備する。
######################################################################################################################################################
def prepare(settings,state,commit):
    destination=folder(state)
    marker=destination/'cycle.json'
    if marker.exists():
        saved=private_json(marker)
        if saved.get('purpose')!='settings-restore':
            raise SetupError('設定比較の所属が違います')
        return saved
    run='test-'+uuid.uuid4().hex
    comparison.capture(destination,run,'configuration','before',commit,lambda:collect.configuration(settings, state))
    saved={'purpose':'settings-restore','run':run,'commit':commit}
    private_write(marker,json.dumps(saved))
    return saved


######################################################################################################################################################
# observe 関数
# 現在の設定と認証結果を今回の記録と照合する。
######################################################################################################################################################
def observe(settings,state,previous,commit):
    destination=folder(state)
    saved=private_json(destination/'cycle.json')
    run=saved['run']
    import re
    if saved.get('purpose')!='settings-restore' or not re.fullmatch('test-[a-f0-9]{32}',run):
        raise SetupError('設定比較の所属が違います')
    stem='confirmation-compare-'+run+'-configuration'
    before=private_json(destination/(stem+'.before.json'))
    key=bytes.fromhex(private_json(destination/(stem+'.key.json'))['key'])
    if 'settings' in before['unreadable']:
        raise SetupError('比較前の設定が読めません')
    if comparison.encoded(settings,key)!=before['values'].get('settings'):
        return {number:'対象なし' for number in NUMBERS}
    result_path=destination/'result.json'
    if result_path.exists():
        return private_json(result_path)['items']
    # アカウントの制限を避けるため、中断した拒否試験は繰り返さず未完了のまま残す。
    attempted=destination/'attempted.json'
    if attempted.exists():
        return {number:'未確認' for number in NUMBERS}
    private_write(attempted,json.dumps({'run':run}))
    compared=comparison.capture(destination,run,'configuration','after',commit,lambda:collect.configuration(settings, state))
    physical=collect.physical_auth(settings,previous,list(NUMBERS[:3]))
    services=collect.service_auth(settings,None,state,list(NUMBERS[3:]))
    # 認証情報を変更した場合は、今回の実行中だけ保持した旧値と照合する。
    selectors={'O13-04':lambda x:x['github']['token'],'O13-05':lambda x:x['cloudflare']['api_token'],'O13-07':lambda x:x['discord']['url'],'O13-08':collect.share}
    for number,select in selectors.items():
        if select(settings)!=select(previous):
            services.update(collect.service_auth(settings,previous,state,[number]))
    actual=dict(physical,**services)
    values={number:'NG' if compared['status']=='NG' or actual.get(number) is False else '未確認' if compared['status']=='未確認' or actual.get(number) is not True else 'OK' for number in NUMBERS}
    private_write(result_path,json.dumps({'run':run,'items':values}))
    return values


######################################################################################################################################################
# finish 関数
# 設定の比較を終え、今回の記録を回収する。
######################################################################################################################################################
def finish(state):
    destination=state/'confirmation-settings-cycle'
    if not destination.exists():
        return
    saved=private_json(destination/'cycle.json')
    run=saved['run']
    import re
    if saved.get('purpose')!='settings-restore' or not re.fullmatch('test-[a-f0-9]{32}',run):
        raise SetupError('設定比較の所属が違います')
    stem='confirmation-compare-'+run+'-configuration'
    allowed={'cycle.json','result.json','attempted.json',stem+'.key.json',stem+'.before.json',stem+'.after.json'}
    files=list(destination.iterdir())
    if destination.is_symlink() or any(p.is_symlink() or not p.is_file() or p.name not in allowed for p in files):
        raise SetupError('設定比較に別の内容があります')
    for path in files:
        path.unlink()
    destination.rmdir()
