######################################################################################################################################################
# ファイル   : ssh_client.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import os
from pathlib import Path
import shutil

from security.ssh_keys import SetupError


######################################################################################################################################################
# select_ssh 関数
# PATH上のOpenSSHを優先し、不在のWindowsだけGit付属版を使う。
######################################################################################################################################################
def select_ssh():
    binary = shutil.which('ssh')
    if binary:
        if not Path(binary).is_file():
            raise SetupError('PATHのOpenSSHを確認できません')
        return binary
    if os.name == 'nt':
        candidate = Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'Git/usr/bin/ssh.exe'
        if candidate.is_file():
            return str(candidate)
    raise SetupError('既存のOpenSSHが必要です')


######################################################################################################################################################
# private_file 関数
# POSIX権限またはWindows ACLで、利用者とOS管理者以外への許可を拒否する。
######################################################################################################################################################
def private_file(path):
    if path.is_symlink() or not path.is_file():
        raise SetupError('所有者限定の通常ファイルが必要です')
    if os.name != 'nt':
        if path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
            raise SetupError('秘密のファイルを所有者限定にしてください')
        return
    import subprocess
    script = "$ErrorActionPreference='Stop'; $sid=[System.Security.Principal.WindowsIdentity]::GetCurrent().User; $a=[System.IO.File]::GetAccessControl($env:LINUX_PRIVATE_FILE); if ($a.GetOwner([System.Security.Principal.SecurityIdentifier]).Value -notin @($sid.Value,'S-1-5-32-544')) {exit 1}; foreach($r in $a.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier])) {if($r.AccessControlType -eq 'Allow' -and $r.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value -notin @($sid.Value,'S-1-5-18','S-1-5-32-544')) {exit 1}}"
    result = subprocess.run(
        ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
        env=dict(os.environ, LINUX_PRIVATE_FILE=str(path)), capture_output=True, timeout=30,
    )
    if result.returncode:
        raise SetupError('秘密のファイルのWindows ACLを確認できません')
