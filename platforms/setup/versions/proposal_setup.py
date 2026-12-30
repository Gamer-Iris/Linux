######################################################################################################################################################
# ファイル   : proposal_setup.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""版の提案用にLinuxだけを対象とする認証を登録する。"""
import base64
import hashlib
import json
import re

from core.automation_runtime import command; from core.automation_runtime import github_api; from core.automation_runtime import private_write; from core.automation_runtime import privileged
from security.ssh_keys import SetupError


######################################################################################################################################################
# github 関数
# 共通のGitHub API実行器へメソッドと要求本文を渡す。
# @param  method             : HTTPメソッド
# @param  path               : 固定GitHub API内のパス
# @param  token              : 認証token
# @param  data               : JSON化する本文。GETなどではNone
# @return dict/list/None     : API応答
######################################################################################################################################################
def github(method, path, token, data=None):
    return github_api(path, token, method=method, data=data)


######################################################################################################################################################
# install 関数
# Linuxの版の提案に使う認証を暗号化して登録する。
# @param  settings           : 対象の所有者、登録用token、提案用token
# @param  state              : 再開と完了の記録を所有者限定で保存する場所
# @return なし
# @note   同一対象の登録済み状態を確認できた場合も変更せず戻る。
# @error 別repository、token不足、暗号化または登録の失敗で停止する。
######################################################################################################################################################
def install(settings, state):
    config = settings['github']
    owner = config['owner']
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}', owner) or config.get('repo') != 'Linux':
        raise SetupError('版の提案用の対象は設定した所有者のLinuxだけです')
    token = config.get('renovate_token', '')
    admin = config.get('token', '')
    if len(token) < 16 or len(admin) < 16:
        raise SetupError('github.renovate_tokenと登録用github.tokenを記入してください')
    prefix = '/repos/' + owner + '/Linux'
    repo = github('GET', prefix, admin)
    from security.github_rules import require_public
    require_public(repo)
    if (
        repo.get('full_name', '').lower() != (owner + '/Linux').lower() or repo.get('default_branch') != 'main'
        or repo.get('archived') or repo.get('disabled')
    ):
        raise SetupError('版の提案用の登録先を確認できません')
    expected = {'environment': 'production', 'repository_id': repo['id'], 'token_sha256': hashlib.sha256(token.encode()).hexdigest()}
    marker = state / 'proposal-ready.json'
    if marker.exists() and json.loads(marker.read_text()).get('identity') == expected:
        secret = github('GET', prefix + '/environments/production/secrets/RENOVATE_TOKEN', admin)
        if secret.get('name') == 'RENOVATE_TOKEN':
            from bootstrap.automation_gate import update
            update(settings, 'updates')
            return
    # GitHubの手順に従い、既存のlibsodium実装を使う。
    # 実行時にLinuxの制御ノードだけに導入し、作業用PCには導入しない。
    privileged(settings, ['apt-get', 'install', '-y', 'python3-nacl'])
    public = github('GET', prefix + '/environments/production/secrets/public-key', admin)
    script = '''import base64,json,sys
from nacl.public import PublicKey,SealedBox
data=json.load(sys.stdin)
key=PublicKey(base64.b64decode(data['key'],validate=True))
print(base64.b64encode(SealedBox(key).encrypt(data['token'].encode())).decode())
'''
    encrypted = command(['/usr/bin/python3', '-c', script], data=json.dumps({'key': public['key'], 'token': token}).encode()).stdout.strip().decode()
    if len(base64.b64decode(encrypted, validate=True)) != len(token.encode()) + 48:
        raise SetupError('版の提案用の資格情報を暗号化できません')
    github('PUT', prefix + '/environments/production/secrets/RENOVATE_TOKEN', admin, {'encrypted_value': encrypted, 'key_id': public['key_id']})
    secret = github('GET', prefix + '/environments/production/secrets/RENOVATE_TOKEN', admin)
    if secret.get('name') != 'RENOVATE_TOKEN':
        raise SetupError('版の提案用の登録を確認できません')
    private_write(marker, json.dumps({'identity': expected}))
    from bootstrap.automation_gate import update
    update(settings, 'updates')
