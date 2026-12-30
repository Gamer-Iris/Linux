######################################################################################################################################################
# ファイル   : test_ssh_client.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import os
from pathlib import Path
import sys
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from security import ssh_client
from teardown import teardown
from tools import collect_keys
from security.ssh_keys import SetupError


######################################################################################################################################################
# SshClientTestsクラス
# SSH選択の優先順と不在時の停止を確認する。
######################################################################################################################################################
class SshClientTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_python_private_directory_filesメソッド
    # Pythonの通常保存とatomic保存を許し、明示した一般読取り権限は拒否する。
    ##################################################################################################################################################
    def test_python_private_directory_files(self):
        from core.automation_runtime import private_write
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary) / 'key folder'
            parent.mkdir()
            other = parent / 'other'
            other.mkdir()
            folder = parent / 'ubuntu-101'
            if os.name != 'nt':
                parent.chmod(0o755)
                other.chmod(0o750)
                folder.mkdir()
                folder.chmod(0o755)
                collect_keys.private_directory(folder)
                self.assertEqual(0o700, folder.stat().st_mode & 0o777)
                self.assertEqual(0o755, parent.stat().st_mode & 0o777)
                self.assertEqual(0o750, other.stat().st_mode & 0o777)
                private_write(folder / 'synthetic', 'fixture')
                ssh_client.private_file(folder / 'synthetic')
                return
            broad = "$ErrorActionPreference='Stop'; $a=[System.IO.Directory]::GetAccessControl($env:LINUX_ACL_PARENT); $r=[System.Security.AccessControl.FileSystemAccessRule]::new([System.Security.Principal.SecurityIdentifier]::new('S-1-1-0'),'Read','ContainerInherit,ObjectInherit','None','Allow'); $a.AddAccessRule($r); [System.IO.Directory]::SetAccessControl($env:LINUX_ACL_PARENT,$a)"
            command = ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command']
            env = dict(os.environ, LINUX_ACL_PARENT=str(parent))
            subprocess.run(command + [broad], env=env, capture_output=True, check=True, timeout=30)
            inspect = '[System.IO.Directory]::GetAccessControl($env:LINUX_ACL_PARENT).GetSecurityDescriptorSddlForm([System.Security.AccessControl.AccessControlSections]::Access)'
            original = subprocess.run(command + [inspect], env=env, capture_output=True, check=True, timeout=30).stdout
            collect_keys.private_directory(folder)
            self.assertEqual(original, subprocess.run(command + [inspect], env=env, capture_output=True, check=True, timeout=30).stdout)
            unrelated = other / 'fixture'
            unrelated.write_text('synthetic')
            with self.assertRaises(SetupError):
                ssh_client.private_file(unrelated)
            for atomic in (False, True):
                path = folder / ('atomic' if atomic else 'ordinary')
                if atomic:
                    private_write(path, 'synthetic')
                else:
                    path.write_text('synthetic', encoding='utf-8')
                ssh_client.private_file(path)
            script = "$ErrorActionPreference='Stop'; $a=[System.IO.Directory]::GetAccessControl($env:LINUX_ACL_PARENT); $r=[System.Security.AccessControl.FileSystemAccessRule]::new([System.Security.Principal.SecurityIdentifier]::new('S-1-1-0'),'Read','Allow'); $a.AddAccessRule($r); [System.IO.Directory]::SetAccessControl($env:LINUX_ACL_PARENT,$a)"
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script], env=dict(os.environ, LINUX_ACL_PARENT=str(folder)), capture_output=True, timeout=30)
            self.assertEqual(0, result.returncode)
            with self.assertRaises(SetupError):
                collect_keys.private_directory(folder)

    ##################################################################################################################################################
    # test_inherited_windows_aclメソッド
    # 実ファイルで各OSの本人限定の権限を確認し、一般読取り権限を拒否する。
    ##################################################################################################################################################
    def test_inherited_windows_acl(self):
        with tempfile.TemporaryDirectory() as folder:
            if os.name != 'nt':
                path = Path(folder) / 'synthetic'
                path.touch(mode=0o600)
                ssh_client.private_file(path)
                for access in (0o640, 0o604, 0o644):
                    path.chmod(access)
                    with self.assertRaises(SetupError):
                        ssh_client.private_file(path)
                linked = path.with_name('alias')
                os.link(path, linked)
                with self.assertRaises(SetupError):
                    collect_keys.digest(linked)
                linked.unlink()
                linked.symlink_to(path)
                with self.assertRaises(SetupError):
                    collect_keys.digest(linked)
                return
            parent_acl = "$ErrorActionPreference='Stop'; $a=[System.IO.Directory]::GetAccessControl($env:LINUX_ACL_PARENT); $a.SetAccessRuleProtection($true,$false); foreach($rule in $a.GetAccessRules($true,$false,[System.Security.Principal.SecurityIdentifier])) {$a.RemoveAccessRuleSpecific($rule)}; foreach($sid in @([System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value,'S-1-5-18','S-1-5-32-544')) {$r=[System.Security.AccessControl.FileSystemAccessRule]::new([System.Security.Principal.SecurityIdentifier]::new($sid),'FullControl','ContainerInherit,ObjectInherit','None','Allow'); $a.AddAccessRule($r)}; [System.IO.Directory]::SetAccessControl($env:LINUX_ACL_PARENT,$a)"
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', parent_acl], env=dict(os.environ, LINUX_ACL_PARENT=folder), capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0)
            path = Path(folder) / 'synthetic-settings.yml'
            path.write_text('fixture: true\n', encoding='utf-8')
            env = dict(os.environ, LINUX_ACL_FIXTURE=str(path))
            check = "$ErrorActionPreference='Stop'; $a=[System.IO.File]::GetAccessControl($env:LINUX_ACL_FIXTURE); foreach($sid in @('S-1-5-18','S-1-5-32-544')) {if(-not @($a.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier]) | Where-Object {$_.IsInherited -and $_.AccessControlType -eq 'Allow' -and $_.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value -eq $sid}).Count) {exit 1}}"
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', check], env=env, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, 'fixture must inherit SYSTEM and Administrators')
            ssh_client.private_file(path)
            for sid in ('S-1-5-32-545', 'S-1-1-0', 'S-1-5-11'):
                script = "$ErrorActionPreference='Stop'; $a=[System.IO.File]::GetAccessControl($env:LINUX_ACL_FIXTURE); $r=[System.Security.AccessControl.FileSystemAccessRule]::new([System.Security.Principal.SecurityIdentifier]::new($env:LINUX_ACL_SID),'Read','Allow'); $a.AddAccessRule($r); [System.IO.File]::SetAccessControl($env:LINUX_ACL_FIXTURE,$a)"
                result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script], env=dict(env, LINUX_ACL_SID=sid), capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0)
                with self.assertRaises(SetupError):
                    ssh_client.private_file(path)
                result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script.replace('$a.AddAccessRule($r)', '$a.RemoveAccessRuleSpecific($r)')], env=dict(env, LINUX_ACL_SID=sid), capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0)
                ssh_client.private_file(path)

    ##################################################################################################################################################
    # test_private_file_permissionsメソッド
    # OSごとの権限確認が失敗した場合に、秘密を読まず転送を止める。
    ##################################################################################################################################################
    def test_private_file_permissions(self):
        path = Path('fixture-key')
        with patch.object(Path, 'is_file', return_value=True), patch.object(Path, 'is_symlink', return_value=False):
            if os.name == 'nt':
                with patch.object(subprocess, 'run', return_value=SimpleNamespace(returncode=1)) as run:
                    with self.assertRaises(SetupError):
                        ssh_client.private_file(path)
                    self.assertIn("$ErrorActionPreference='Stop'", run.call_args.args[0][-1])
                with patch.object(subprocess, 'run', return_value=SimpleNamespace(returncode=0)):
                    ssh_client.private_file(path)
            else:
                with patch.object(Path, 'stat', return_value=SimpleNamespace(st_uid=os.getuid(), st_mode=0o644)):
                    with self.assertRaises(SetupError):
                        ssh_client.private_file(path)
                with patch.object(Path, 'stat', return_value=SimpleNamespace(st_uid=os.getuid(), st_mode=0o600)):
                    ssh_client.private_file(path)

    ##################################################################################################################################################
    # test_shared_path_firstメソッド
    # 両入口が同じ関数を使い、WindowsでもPATHのSSHを優先する。
    ##################################################################################################################################################
    def test_shared_path_first(self):
        self.assertIs(collect_keys.select_ssh, ssh_client.select_ssh)
        self.assertIs(teardown.select_ssh, ssh_client.select_ssh)
        with patch.object(ssh_client.shutil, 'which', return_value='ssh-fixture'), patch.object(Path, 'is_file', return_value=True):
            self.assertEqual(ssh_client.select_ssh(), 'ssh-fixture')

    ##################################################################################################################################################
    # test_missing_and_invalid_pathメソッド
    # 存在しないPATH候補を別のSSHで隠さず、不在なら停止する。
    ##################################################################################################################################################
    def test_missing_and_invalid_path(self):
        for candidate in (None, 'invalid-fixture'):
            with patch.object(ssh_client.shutil, 'which', return_value=candidate), patch.object(Path, 'is_file', return_value=False):
                with self.assertRaises(SetupError):
                    ssh_client.select_ssh()

    ##################################################################################################################################################
    # test_fallback_on_windowsメソッド
    # WindowsのPATH不在時だけ既存のGit付属SSHを選ぶ。
    ##################################################################################################################################################
    def test_fallback_on_windows(self):
        with patch.object(ssh_client.shutil, 'which', return_value=None), patch.object(Path, 'is_file', return_value=True):
            if os.name != 'nt':
                with self.assertRaises(SetupError):
                    ssh_client.select_ssh()
                self.enterContext(patch.object(ssh_client, 'os', SimpleNamespace(name='nt', environ={})))
            self.assertTrue(ssh_client.select_ssh().replace('\\', '/').endswith('/Git/usr/bin/ssh.exe'))


if __name__ == '__main__':
    unittest.main()
