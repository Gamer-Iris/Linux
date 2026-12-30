######################################################################################################################################################
# ファイル   : deploy_transport.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""設定反映と結果送信のときだけ専用鍵を使う。"""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import socket
import stat

from security.ssh_keys import SetupError


######################################################################################################################################################
# owned 関数
# 専用鍵と接続先の記録を所有者限定の通常ファイルに限る。
######################################################################################################################################################
def owned(path, folder=False):
    info = path.lstat()
    kind = stat.S_ISDIR if folder else stat.S_ISREG
    if not kind(info.st_mode) or info.st_uid != os.geteuid() or (not folder and info.st_nlink != 1) or stat.S_IMODE(info.st_mode) != (0o700 if folder else 0o600):
        raise SetupError('Deploy Keyの所有者または権限が一致しません')


######################################################################################################################################################
# location 関数
# 初回の構築でも101の実行アカウントとホームを照合する。
######################################################################################################################################################
def location(settings, home):
    import pwd
    user = pwd.getpwuid(os.geteuid())
    nodes = settings.get('nodes', {}).get('control_plane', [])
    expected = settings.get('controller_user') or (nodes[0].get('username') if len(nodes) == 1 else None) or settings.get('username')
    if socket.gethostname().split('.')[0] != 'ubuntu-101' or not user.pw_uid or user.pw_name != expected or home != Path(user.pw_dir) or home.resolve() != home:
        raise SetupError('Deploy Keyの利用場所が違います')
    owned(home / '.ssh', True)


######################################################################################################################################################
# transport 関数
# 登録した鍵と接続先を送信の直前にも照合する。
######################################################################################################################################################
def transport(settings, home, command):
    location(settings, home)
    folder = home / '.ssh'
    key, known = folder / 'linux-deploy-ed25519', folder / 'github_known_hosts'
    marker = home / '.local/state/linux-setup/deploy-key-ready.json'
    for path in (key, known, marker):
        owned(path)
    owner = settings['github']['owner']
    if not re.fullmatch('[A-Za-z0-9-]+', owner) or settings['github']['repo'] != 'Linux':
        raise SetupError('登録先が違います')
    public = command(['ssh-keygen', '-y', '-f', str(key)]).stdout.strip()
    if json.loads(marker.read_text()) != dict(repository=owner + '/Linux', public_sha256=hashlib.sha256(public).hexdigest()):
        raise SetupError('登録したDeploy Keyと異なります')
    ssh = f'ssh -F /dev/null -i {shlex.quote(str(key))} -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile={shlex.quote(str(known))} -o GlobalKnownHostsFile=/dev/null'
    return ssh, f'git@github.com:{owner}/Linux.git'


######################################################################################################################################################
# environment 関数
# 外部のSSH指定や参照の置換を送信処理に引き継がない。
######################################################################################################################################################
def environment():
    keep = ('HOME', 'PATH', 'LANG', 'LC_ALL')
    return dict({key: os.environ[key] for key in keep if key in os.environ}, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null', GIT_NO_REPLACE_OBJECTS='1', GIT_TERMINAL_PROMPT='0')


######################################################################################################################################################
# placement 関数
# 他の管理アカウントに同名の鍵やリンクがあれば異常とする。
######################################################################################################################################################
def placement(settings):
    from core.automation_runtime import command
    from core.operations_runtime import Remote
    remote = Remote(settings)
    home = Path.home()
    location(settings, home)
    owned(home / '.ssh/linux-deploy-ed25519')
    for name in sorted(set(remote.hosts) - {'ubuntu-101'}):
        command(remote.base(name) + ['test ! -e "$HOME/.ssh/linux-deploy-ed25519" && test ! -L "$HOME/.ssh/linux-deploy-ed25519"'], timeout=20)


######################################################################################################################################################
# result_record 関数
# 週次の試験対象版、項目書、結果、観測時刻を一緒に照合する。
######################################################################################################################################################
def result_record(message, raw, git):
    from confirmation.run import confirmation_weekly_proof as proof
    if message == proof.PREFIX:
        return
    row = proof.parse(message)
    if not row or not proof.verify(row, raw, git('show', row['commit'] + ':docs/confirmation-test.yml')):
        raise SetupError('試験対象の版と週次の結果が一致しません')


######################################################################################################################################################
# destination 関数
# 送信先を別のURLに置換するローカル設定を拒否する。
######################################################################################################################################################
def destination(root, command):
    result = command(['git', 'config', '--get-regexp', r'^url\..*\.(pushinsteadof|insteadof)$'], accepted=(0, 1), cwd=root, env=environment())
    if result.returncode != 1:
        raise SetupError('送信先の置換設定があります')
