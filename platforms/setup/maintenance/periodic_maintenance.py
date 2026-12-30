######################################################################################################################################################
# ファイル   : periodic_maintenance.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""定期healthで、管理者認証・古い圧縮ログを確認する。"""
import datetime
from pathlib import Path
import re
import tempfile

from apps import kubectl
from security.ssh_keys import SetupError


######################################################################################################################################################
# check_argocd 関数
# 認証値を対話入力へ渡し、一時的なCLIの接続記録を必ず消す。
######################################################################################################################################################
def check_argocd(settings):
    from lib.configure_argocd_password import terminal
    with tempfile.TemporaryDirectory(prefix='linux-argocd-health-') as folder:
        args = ['argocd', 'login', 'port-forward', '--username', 'admin', '--port-forward', '--port-forward-namespace', 'argocd', '--grpc-web', '--config', str(Path(folder) / 'config')]
        if not terminal(args, [settings['argocd']['admin_password']]):
            raise SetupError('Argo CD管理者の認証に失敗しました')


######################################################################################################################################################
# expired_logs 関数
# 日付と更新時刻の両方が14日を超えた、直下の圧縮ログだけを選ぶ。
######################################################################################################################################################
def expired_logs(lines, today):
    result = []
    for name in lines:
        match = re.fullmatch(r'([0-9]{4}-[0-9]{2}-[0-9]{2})(?:-[0-9]+)?\.log\.gz', name)
        if not match:
            continue
        try:
            date = datetime.date.fromisoformat(match[1])
        except ValueError:
            continue
        if (today - date).days > 14:
            result.append(name)
    return result


######################################################################################################################################################
# clean_logs 関数
# 指定の3台のログ直下だけを調べ、通常ログと任意のファイルを残す。
######################################################################################################################################################
def clean_logs():
    today = datetime.datetime.now(datetime.timezone.utc).date()
    for name in ('minecraft-proxy', 'minecraft-server1', 'minecraft-server2'):
        folder = '/server/logs' if name == 'minecraft-proxy' else '/data/logs'
        prefix = ['-n', 'minecraft', 'exec', 'deployment/' + name, '-c', name, '--']
        rows = kubectl(*prefix, 'find', folder, '-maxdepth', '1', '-type', 'f', '-mtime', '+14', '-name', '*.log.gz', '-printf', '%f\n').stdout.decode().splitlines()
        for filename in expired_logs(rows, today):
            kubectl(*prefix, 'rm', '--', folder + '/' + filename)


######################################################################################################################################################
# run 関数
# 認証後に古い圧縮ログを整理する。
######################################################################################################################################################
def run(settings):
    check_argocd(settings)
    clean_logs()
