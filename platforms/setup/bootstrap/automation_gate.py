######################################################################################################################################################
# ファイル   : automation_gate.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""定期実行の開始と、期限付きの作り直しによる見送りを管理する。"""
import json
import time
import urllib.error


VARIABLE = 'LINUX_AUTOMATION'
DEFERRED = 'Preparation deferred'


######################################################################################################################################################
# deferred 関数
# 全jobの見送りでworkflow全体がsuccessとなる記録も、成功へ数えない。
######################################################################################################################################################
def deferred(run):
    return run.get('conclusion') == 'skipped' or run.get('display_title') == DEFERRED


######################################################################################################################################################
# update 関数
# 既存の開始印を保持し、作り直しの期限を再実行で延長しない。
######################################################################################################################################################
def update(settings, feature, api=None, now=None):
    if settings.get('github', {}).get('enabled', True) is False:
        return
    if api is None:
        from core.automation_runtime import github_api
        api = github_api
    config = settings['github']
    path = '/repos/' + config['owner'] + '/' + config['repo'] + '/actions/variables'
    token = config['token']
    present = True
    try:
        value = json.loads(api(path + '/' + VARIABLE, token)['value'])
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        present, value = False, {}
    if not isinstance(value, dict) or feature not in ('updates', 'production', 'maintenance'):
        raise ValueError('定期実行の準備記録が不正です')
    if feature == 'maintenance':
        value.setdefault('maintenance_until', int(time.time() if now is None else now) + 86400)
    else:
        value[feature] = True
        if feature == 'production':
            value.pop('maintenance_until', None)
    api(path + ('/' + VARIABLE if present else ''), token, method='PATCH' if present else 'POST', data={'name': VARIABLE, 'value': json.dumps(value)})
    if json.loads(api(path + '/' + VARIABLE, token)['value']) != value:
        raise ValueError('定期実行の開始を確認できません')


######################################################################################################################################################
# decision 関数
# 初期構築と24時間以内の作り直しだけを見送り、期限超過を異常とする。
######################################################################################################################################################
def decision(raw, now):
    value = json.loads(raw or '{}')
    if not isinstance(value, dict):
        raise ValueError('定期実行の準備記録が不正です')
    if set(value) - {'updates', 'production', 'maintenance_until'} or any(value[key] is not True for key in ('updates', 'production') if key in value):
        raise ValueError('定期実行の開始印が不正です')
    deadline = value.get('maintenance_until')
    if deadline is not None:
        if type(deadline) is not int or not now < deadline <= now + 86400:
            raise ValueError('作り直しの期限を超えました')
        return False
    return value.get('production') is True
