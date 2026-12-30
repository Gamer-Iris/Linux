######################################################################################################################################################
# ファイル   : application_secrets.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Seal application credentials via stdin and wait for exact Secret contents."""
import base64
import json
import time

from apps import kubectl, resource
from core.automation_runtime import command
from security.ssh_keys import SetupError


######################################################################################################################################################
# desired 関数
# 有効なアプリの設定から、namespace・Secret名・平文データの対応を組み立てる。
# @param  settings           : 記入済みの設定。資格情報を含む
# @return list : 各Secretの対象とキー・値を並べたリスト。表示やログへ出さない
######################################################################################################################################################
def desired(settings):
    db, secrets = settings['databases'], settings['app_secrets']
    result = [
        ('monitoring', 'grafana-admin-secret', {'admin-user': 'admin', 'admin-password': secrets['monitoring']['grafana_admin_password']}),
        ('mariadb-phpmyadmin', 'mariadb-phpmyadmin-secret', {'MYSQL_ROOT_PASSWORD': db['root_password']}),
    ]
    minecraft = {}
    for index in (1, 2):
        database = db['database' + str(index)]
        minecraft.update(
            {
                'MINECRAFT_DB_URL' + str(index): f"jdbc:mariadb://{db['address']}/{database['databasename']}",
                'MINECRAFT_DB_USERNAME' + str(index): database['username'], 'MINECRAFT_DB_PASSWORD' + str(index): database['password'],
                'RCON_PASSWORD_SERVER' + str(index): secrets['minecraft']['rcon_password_server' + str(index)]
            }
        )
    result.append(('minecraft', 'minecraft-secret', minecraft))
    if settings.get('features', {}).get('cloudflare', True):
        result.append(('cloudflare', 'cloudflare-secret', {'CLOUDFLARE_TOKEN': secrets['cloudflare']['token']}))
    if settings.get('features', {}).get('discord', True):
        result.append(('monitoring', 'alertmanager-discord-secret', {'webhook_url': secrets['monitoring'].get('discord_webhook_url') or settings['discord']['url']}))
    if settings.get('features', {}).get('smb', True):
        result.append(('navidrome', 'navidrome-smb-secret', {key: settings['smb'][key] for key in ('username', 'password')}))
    return result


######################################################################################################################################################
# apply 関数
# 全対象をSealedSecretへ変換して反映し、復号後の値が揃うまで待つ。
# @param  settings           : アプリと外部連携の設定
# @return なし
# @note   対象Secretの反映が完了した場合だけ戻る。
# @error 暗号化結果の対象違い、コマンド失敗、反映待ちの期限超過で停止する。
######################################################################################################################################################
def apply(settings):
    values = desired(settings)
    from security.homepage_credentials import current
    values.append(('homepage', 'homepage-secret', current(settings)))
    apply_values(values)


######################################################################################################################################################
# apply_values 関数
# 指定したSecretだけを暗号化し、復号後の値まで照合する。
######################################################################################################################################################
def apply_values(values):
    encrypted = []
    for namespace, name, data in values:
        value = {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': name, 'namespace': namespace}, 'type': 'Opaque', 'stringData': data}
        result = command(['kubeseal', '--controller-name', 'sealed-secrets', '--controller-namespace', 'sealed-secrets', '--format=json'], data=json.dumps(value).encode())
        sealed = json.loads(result.stdout)
        if sealed.get('kind') != 'SealedSecret' or sealed['metadata'].get('name') != name or sealed['metadata'].get('namespace') != namespace:
            raise SetupError('暗号化したSecretの対象が違います')
        encrypted.append(sealed)
    kubectl('apply', '-f', '-', data=json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': encrypted}).encode())
    for namespace, name, data in values:
        expected = {key: base64.b64encode(value.encode()).decode() for key, value in data.items()}
        for _ in range(60):
            sealed = resource('sealedsecret', name, namespace)
            status = sealed.get('status', {})
            if (
                status.get('observedGeneration') == sealed['metadata']['generation']
                and any(item.get('type') == 'Synced' and item.get('status') == 'True' for item in status.get('conditions', []))
                and resource('secret', name, namespace).get('data') == expected
            ):
                break
            time.sleep(2)
        else:
            raise SetupError('Secretの新しい値への反映が時間切れになりました: ' + namespace + '/' + name)
