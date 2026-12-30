######################################################################################################################################################
# ファイル   : settings_scope.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""管理VM以外には、その台の通知に必要な値だけを配る。"""
from pathlib import Path
import sys
import argparse

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

import yaml
from core.automation_runtime import load_settings
from security.ssh_keys import SetupError; from security.ssh_keys import load_hosts


######################################################################################################################################################
# for_host 関数
# 通知先以外には空の設定を返し、別ホストの認証を混ぜない。
######################################################################################################################################################
def for_host(settings, name):
    hosts = {host['name']: host for host in load_hosts(settings, ['proxmox', 'control_plane', 'workers'])}
    if name not in hosts:
        raise SetupError('設定を配布する対象が違います')
    if name == 'ubuntu-101':
        return settings
    notice = settings.get('appnotice', {})
    if notice.get('enabled') and notice.get('ip') == hosts[name]['ip'] and notice.get('username') == hosts[name]['user']:
        return {'discord': {'url': settings['discord']['url']}}
    return {}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('host')
    args = parser.parse_args()
    settings = load_settings(Path(__file__).resolve().parents[2] / 'settings/settings_secret.yml')
    sys.stdout.write(yaml.safe_dump(for_host(settings, args.host), allow_unicode=True, sort_keys=False))
