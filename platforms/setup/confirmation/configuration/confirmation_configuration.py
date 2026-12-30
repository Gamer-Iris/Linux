######################################################################################################################################################
# ファイル   : confirmation_configuration.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""試験前後の設定を読み取り、値を残さず検証値だけで比較する。"""
import hashlib
import json
from pathlib import Path
import urllib.parse
import urllib.request

from core.automation_runtime import github_api; from core.automation_runtime import private_write
from core.operations_runtime import Remote
from security.ssh_keys import SetupError
from confirmation.run.confirmation_readonly import content_digest


######################################################################################################################################################
# digest 関数
# 一定の並びにした設定から検証値を作る。
######################################################################################################################################################
def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


######################################################################################################################################################
# physical 関数
# 保護する三台の設定を読み、呼出元で項目ごとのHMACへ変換する。
######################################################################################################################################################
def physical(settings, host=None):
    remote = Remote(settings)
    program = """import json,pathlib
paths=['/etc/ufw','/etc/default/ufw','/etc/fstab','/etc/passwd','/etc/group','/etc/ssh/sshd_config','/etc/ssh/sshd_config.d','/etc/sudoers','/etc/sudoers.d']
values={}
for root in paths:
    base=pathlib.Path(root)
    if not base.exists():
        values[root]=None
        continue
    candidates=sorted(base.rglob('*')) if base.is_dir() else [base]
    for file in candidates:
        if file.is_file() and not file.is_symlink():
            values[str(file)]=file.read_text()
print(json.dumps(values))
"""
    if host:
        if host not in ('pve-04', 'pve-05', 'pve-06'):
            raise SetupError('保護する機器が違います')
        return json.loads(remote.run(host, "python3 - <<'PY'\n" + program + '\nPY\n').stdout)
    return {'O13-' + str(index).zfill(2): physical(settings, name) for index, name in enumerate(('pve-04', 'pve-05', 'pve-06'), 1)}


######################################################################################################################################################
# providers 関数
# GitHubとCloudflareの設定だけを読み、秘密や宛先を記録しない。
######################################################################################################################################################
def providers(settings, raw=False, only=None):
    github = settings['github']
    prefix = '/repos/' + github['owner'] + '/' + github['repo']
    github_values = {}
    for path in (() if only == 'O13-05' else ('/actions/permissions', '/actions/permissions/workflow', '/environments/production')):
        value = github_api(prefix + path, github['token'])
        # 作成・更新時刻は設定の同一性の条件にしない。
        value = {key: item for key, item in value.items() if key not in ('created_at', 'updated_at', 'html_url', 'url', 'id', 'node_id')}
        github_values[path] = value
    result = {'O13-04': github_values if raw else digest(github_values)}
    if only != 'O13-04' and settings.get('features', {}).get('cloudflare', True):
        from network.cloudflare_initial import resolve; from network.cloudflare_initial import api; from network.cloudflare_initial import canonical
        resolved = resolve(settings)
        cloudflare = resolved['cloudflare']
        prefix = '/accounts/' + cloudflare['account_id'] + '/cfd_tunnel/' + cloudflare['tunnel_id']
        values = {'config': canonical(api(resolved, prefix + '/configurations').get('config', {})), 'dns': []}
        for name in sorted(cloudflare['hostnames'].values()):
            records = api(resolved, '/zones/' + cloudflare['zone_id'] + '/dns_records?' + urllib.parse.urlencode({'name': name, 'per_page': 100}))
            if len(records) >= 100:
                raise SetupError('設定の全件を読み取れません')
            values['dns'].append(sorted(({key: record.get(key) for key in ('name', 'type', 'content', 'proxied', 'ttl')} for record in records), key=lambda row: row['type']))
        result['O13-05'] = values if raw else digest(values)
    return result


######################################################################################################################################################
# snapshot 関数
# 取得できた設定だけを記録し、欠落を比較成功にしない。
######################################################################################################################################################
def snapshot(settings):
    values = physical(settings)
    values.update(providers(settings))
    from maintenance.optional_services import enabled
    if enabled(settings)['smb']:
        values['O13-08'] = content_digest('navidrome', 'navidrome', '/music')
    if settings.get('features', {}).get('discord', True):
        url = settings['discord']['url']
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != 'https' or parsed.hostname not in ('discord.com', 'discordapp.com') or not parsed.path.startswith('/api/webhooks/'):
            raise SetupError('通知設定の照会先が不正です')
        with urllib.request.urlopen(url, timeout=15) as response:
            webhook = json.loads(response.read(65536))
        values['O13-07'] = digest({key: webhook.get(key) for key in ('id', 'type', 'name', 'avatar', 'channel_id', 'guild_id')})
    return values


######################################################################################################################################################
# compare 関数
# 両方にある検証値だけを照合し、欠落を不合格にする。
######################################################################################################################################################
def compare(before, after):
    expected = {'O13-' + str(number).zfill(2) for number in (1, 2, 3, 4, 5, 7, 8)}
    return {number: number in before and number in after and before[number] == after[number] for number in expected}


######################################################################################################################################################
# capture 関数
# 実行専用鍵を使わない操作を拒否し、共通の比較入口へ案内する。
######################################################################################################################################################
def capture(settings, state, mode, assets):
    raise SetupError('実行識別子を付けた--comparison configurationへ切り替えてください')


######################################################################################################################################################
# webhook 関数
# 通知先の設定を読み、転送や本文の保存は行わない。
######################################################################################################################################################
def webhook(settings):
    from core.automation_runtime import NoRedirect
    url = settings['discord']['url']
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'https' or parsed.hostname not in ('discord.com', 'discordapp.com') or not parsed.path.startswith('/api/webhooks/'):
        raise SetupError('通知設定の照会先が不正です')
    with urllib.request.build_opener(NoRedirect()).open(url, timeout=15) as response:
        value = json.loads(response.read(65536))
    return {key: value.get(key) for key in ('id', 'type', 'name', 'avatar', 'channel_id', 'guild_id')}
