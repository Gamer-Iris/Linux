######################################################################################################################################################
# ファイル   : security_settings.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""必須項目を増やさず、任意の管理元と資格情報の期限だけを検査する。"""
import datetime
import ipaddress




CREDENTIALS = {
    'github_setup': 'github.token',
    'github_renovate': 'github.renovate_token',
    'github_deploy_key': 'github.deploy_key_token',
    'cloudflare_management': 'cloudflare.api_token',
    'tailscale_enrollment': 'tailscale.auth_key',
    'smb_backup': 'backup.smb_password',
    'homepage_settings': 'applications.homepage.settings_password',
}
FIELDS = {'management_cidrs', 'credential_expiry'}
EXPIRY_FIELDS = {'security.credential_expiry.' + name for name in CREDENTIALS}


######################################################################################################################################################
# removed_item 関数
# 廃止した設定は値を表示せず、空欄でも項目名を知らせる。
######################################################################################################################################################
def removed_item(settings):
    for path in ('router', 'github.version_read_token', 'security.credential_expiry.github_version_read'):
        section = settings
        for key in path.split('.'):
            if not isinstance(section, dict) or key not in section:
                break
            section = section[key]
        else:
            return f'{path} は廃止しました。設定ファイルから {path} 項目全体を削除してください'
    return ''


######################################################################################################################################################
# errors 関数
# 空欄は任意設定として扱い、全世界の許可や不正な日付を拒否する。
######################################################################################################################################################
def errors(settings):
    message = removed_item(settings)
    if message:
        return [message]
    github = settings.get('github', {})
    if not isinstance(github, dict):
        return ['githubの項目が正しくありません']
    config = settings.get('security')
    if config is None:
        return []
    if not isinstance(config, dict) or set(config) - FIELDS:
        return ['securityの項目が正しくありません']
    result = []
    networks = config.get('management_cidrs')
    if networks is None or networks == '':
        networks = []
    if not isinstance(networks, list):
        result.append('security.management_cidrsはCIDRの一覧にしてください')
    else:
        for value in networks:
            try:
                if not isinstance(value, str):
                    raise ValueError()
                network = ipaddress.ip_network(value, strict=True)
                if network.prefixlen == 0 or network.is_loopback or network.is_multicast or network.is_unspecified:
                    raise ValueError()
            except ValueError:
                result.append('security.management_cidrsに管理端末のIP/CIDRを指定してください')
    expiry = config.get('credential_expiry')
    if expiry is None or expiry == '':
        expiry = {}
    if not isinstance(expiry, dict):
        result.append('security.credential_expiryは項目名と日付の辞書にしてください')
    else:
        for name, date in expiry.items():
            if name not in CREDENTIALS:
                result.append('security.credential_expiryの項目名が正しくありません')
            if date in (None, ''):
                continue
            try:
                if not isinstance(date, str) or len(date) != 10 or datetime.date.fromisoformat(date).isoformat() != date:
                    raise ValueError()
            except ValueError:
                result.append('security.credential_expiryの日付はYYYY-MM-DDにしてください')
    return result
