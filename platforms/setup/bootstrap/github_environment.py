######################################################################################################################################################
# ファイル   : github_environment.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""productionの作成と、mainだけに限定された配備条件の確認。"""
from pathlib import Path
import sys
import json
import os
import re
import urllib.error

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))






ENVIRONMENT = 'production'
POLICY = {'protected_branches': False, 'custom_branch_policies': True}


######################################################################################################################################################
# validate 関数
# 同名tagやワイルドカードを含む制限を、main限定とは扱わない。
######################################################################################################################################################
def validate(environment, policies):
    if environment.get('name') != ENVIRONMENT or environment.get('deployment_branch_policy') != POLICY:
        raise ValueError('productionのbranch制限がありません')
    rules = policies.get('branch_policies', [])
    if policies.get('total_count') != 1 or len(rules) != 1 or rules[0].get('name') != 'main' or rules[0].get('type') != 'branch':
        raise ValueError('productionはmain branchだけを許可してください')
    for rule in environment.get('protection_rules', []):
        if rule.get('type') == 'required_reviewers' and rule.get('reviewers'):
            raise ValueError('productionに必須の対話承認が残っています')
        if rule.get('type') == 'wait_timer' and rule.get('wait_timer', 0):
            raise ValueError('productionに待機時間が残っています')


######################################################################################################################################################
# ensure 関数
# 既存権限でproductionを作成・修復し、読取り結果で制限を確認する。
######################################################################################################################################################
def ensure(settings, api=None):
    if api is None:
        from core.automation_runtime import github_api
        api = github_api
    config = settings['github']
    if not all(re.fullmatch(r'[A-Za-z0-9_.-]+', config[key]) for key in ('owner', 'repo')):
        raise ValueError('GitHubの対象が正しくありません')
    base = '/repos/' + config['owner'] + '/' + config['repo'] + '/environments/' + ENVIRONMENT
    token = config['token']
    try:
        current = api(base, token)
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        current = {}
    policies = api(base + '/deployment-branch-policies?per_page=100', token) if current.get('deployment_branch_policy') == POLICY else None
    if policies is not None:
        try:
            validate(current, policies)
            return
        except ValueError:
            pass
    api(base, token, method='PUT', data={'wait_timer': 0, 'reviewers': [], 'deployment_branch_policy': POLICY})
    policies = api(base + '/deployment-branch-policies?per_page=100', token)
    if policies['total_count'] > 100:
        raise ValueError('productionの既存許可が多すぎます')
    keep = False
    for item in policies['branch_policies']:
        if item.get('name') == 'main' and item.get('type') == 'branch' and not keep:
            keep = True
        else:
            identifier = item['id']
            if type(identifier) is not int:
                raise ValueError('許可の識別子を確認できません')
            api(base + '/deployment-branch-policies/' + str(identifier), token, method='DELETE')
    if not keep:
        api(base + '/deployment-branch-policies', token, method='POST', data={'name': 'main', 'type': 'branch'})
    validate(api(base, token), api(base + '/deployment-branch-policies?per_page=100', token))


######################################################################################################################################################
# ensure_all 関数
# 生成資材に差分がない再構築でも、mainの保護を照合する。
######################################################################################################################################################
def ensure_all(settings):
    home = controller_home(settings) if settings.get('github', {}).get('enabled', True) else None
    ensure(settings)
    if settings.get('github', {}).get('enabled', True):
        from orchestrate import deploy_key
        deploy_key(settings, home)


######################################################################################################################################################
# controller_home 関数
# 委譲元の管理ユーザー・ホームと実効ユーザー・HOMEを照合し、別の鍵を作らない。
######################################################################################################################################################
def controller_home(settings):
    import pwd
    from pathlib import Path
    account = pwd.getpwuid(os.geteuid())
    expected = Path(settings['controller_home'])
    if (
        account.pw_name != settings['controller_user'] or not expected.is_absolute()
        or expected.resolve() != Path(account.pw_dir).resolve() or expected.resolve() != Path.home().resolve()
    ):
        raise ValueError('管理ユーザーとホームが一致しません。鍵の登録前に停止します')
    return expected


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['--ensure']:
            ensure_all(json.load(sys.stdin))
        elif len(sys.argv) == 4 and sys.argv[1] == '--verify':
            from pathlib import Path
            validate(json.loads(Path(sys.argv[2]).read_text()), json.loads(Path(sys.argv[3]).read_text()))
        else:
            raise ValueError('引数が正しくありません')
    except Exception:
        sys.exit('productionの制限を確認できません。認証内容は表示しません')
