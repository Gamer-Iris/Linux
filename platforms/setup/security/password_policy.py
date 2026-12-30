######################################################################################################################################################
# ファイル   : password_policy.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

# [環境設定エリア]
######################################################################################################################################################

from security.ssh_keys import PLACEHOLDER

NODE_NAMES = {
    'control_plane': ('ubuntu-101',),
    'workers': ('ubuntu-201', 'ubuntu-301'),
    'proxmox': ('pve-01', 'pve-02', 'pve-03', 'pve-04', 'pve-05', 'pve-06'),
}
SERVICE_NAMES = (
    'argocd', 'alertmanager', 'grafana', 'prometheus', 'phpmyadmin', 'homepage',
    'minecraft_proxy', 'minecraft_server1', 'minecraft_server2', 'navidrome',
)


######################################################################################################################################################
# node_label 関数
# 設定の位置を返し、サーバー名があれば固定名か「未知の項目」を添える。
######################################################################################################################################################
def node_label(group, index, node):
    label = f'nodes.{group}[{index}]'
    name = node.get('name')
    if 'name' not in node:
        return label
    fixed = next((item for item in NODE_NAMES[group] if item == name), '未知の項目')
    return f'{fixed} の {label}'




# [処理内容エリア]


######################################################################################################################################################
# policy_errors 関数
# パスワードの未記入、長さ、使い回しを調べ、値を伏せて項目名と理由を返す。
# @param  settings           : 構築前に検査する設定
# @return list               : 問題のある項目名と理由の一覧
######################################################################################################################################################
def policy_errors(settings):
    from security.security_settings import removed_item
    message = removed_item(settings)
    if message:
        return [message]
    entries = []
    errors = []
    common = settings.get('password')
    required = [
        'databases.root_password', 'argocd.admin_password',
        'applications.homepage.settings_password',
        'app_secrets.monitoring.grafana_admin_password'
    ]
    from maintenance.optional_services import enabled
    music = (settings.get('applications') or {}).get('navidrome') or {}
    password = music.get('admin_password') if isinstance(music, dict) else None
    if enabled(settings)['smb'] or isinstance(password, str) and password and PLACEHOLDER not in password:
        required.append('applications.navidrome.admin_password')
    required += [f'databases.database{i}.password' for i in range(1, 4)]
    required += [f'app_secrets.minecraft.rcon_password_server{i}' for i in (1, 2)]
    for path in required:
        value = settings
        for key in path.split('.'):
            value = value.get(key) if isinstance(value, dict) else None
        if not isinstance(value, str) or not value or PLACEHOLDER in value:
            errors.append('専用の値を記入してください: ' + path)
        elif path == 'applications.homepage.settings_password' and not 16 <= len(value) <= 1024:
            errors.append('16から1024文字で記入してください: ' + path)
        else:
            entries.append((path, value, path))
    fields = required + [
        'password', 'key', 'smb.password', 'backup.smb_password', 'backup.key_passphrase',
        'github.token', 'github.deploy_key_token', 'github.renovate_token',
        'discord.url', 'tailscale.auth_key', 'cloudflare.api_token', 'app_secrets.cloudflare.token',
        'app_secrets.monitoring.discord_webhook_url',
    ]
    labels = {tuple(field.split('.')): field for field in fields}
    for name in SERVICE_NAMES:
        labels['network', 'service_ips', name] = 'network.service_ips.' + name
    for group in NODE_NAMES:
        for index, node in enumerate(settings.get('nodes', {}).get(group, []) or []):
            path = node_label(group, index, node)
            for field in ('password', 'root_password', 'key'):
                labels['nodes', group, index, field] = path + '.' + field
            value = node.get('password') or common
            identity = f'nodes.{group}.{index}'
            if not isinstance(value, str) or not value or PLACEHOLDER in value:
                errors.append('専用の値を記入してください: ' + path + '.password')
            else:
                entries.append((path + '.password', value, identity))
            root = node.get('root_password')
            if isinstance(root, str) and root and PLACEHOLDER not in root:
                entries.append((path + '.root_password', root, identity))
    if isinstance(common, str) and common and PLACEHOLDER not in common:
        entries.append(('password', common, 'nodes.control_plane.0'))
    # 同じnodeのroot認証だけを同一用途とし、別nodeへの共有は拒否する。
    for index, (path, value, identity) in enumerate(entries):
        for other_path, other_value, other_identity in entries[:index]:
            if value == other_value and identity != other_identity:
                errors.append('パスワードの使い回し: ' + other_path + ', ' + path)
    homepage = settings.get('applications', {}).get('homepage', {}).get('settings_password')

    ##################################################################################################################################################
    # check_homepage_reuse 関数
    # 外部サービスやバックアップの値との共有も見落とさない。
    ##################################################################################################################################################
    def check_homepage_reuse(value, path=()):
        if isinstance(value, dict):
            for key, child in value.items():
                check_homepage_reuse(child, path + (key,))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                check_homepage_reuse(child, path + (index,))
        elif isinstance(homepage, str) and homepage and path != ('applications', 'homepage', 'settings_password') and value == homepage:
            errors.append('Homepageのパスワードをほかの項目と共有しないでください: ' + labels.get(path, '未知の項目'))
    check_homepage_reuse(settings)
    return errors
