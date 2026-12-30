######################################################################################################################################################
# ファイル   : confirmation_security.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""禁止されたSSH認証と秘密ファイルの権限を読み取りで確かめる。"""
import os
from pathlib import Path
import re
import subprocess
import json
import shlex

from apps import SETTINGS
from core.operations_runtime import Remote


######################################################################################################################################################
# ssh_refusal 関数
# 現在の鍵で疎通を確認してから、禁止方式とrootを照合する。
######################################################################################################################################################
def ssh_refusal(settings):
    remote = Remote(settings)
    results = {}
    for index, name in enumerate(sorted(remote.hosts), 1):
        base = remote.base(name)
        positive = subprocess.run(base + ['true'], capture_output=True, timeout=20, check=False).returncode == 0
        denied = []
        for method in ('password', 'keyboard-interactive'):
            args = list(base)
            args[args.index('PreferredAuthentications=publickey')] = 'PreferredAuthentications=' + method
            outcome = subprocess.run(args[:1] + ['-vv'] + args[1:] + ['true'], capture_output=True, timeout=20, check=False, env=dict(os.environ, LC_ALL='C'))
            offered = re.findall(rb'Authentications that can continue: ([^\r\n]+)', outcome.stderr)
            denied.append(outcome.returncode == 255 and bool(offered) and all(method.encode() not in row.split(b',') for row in offered))
        root = list(base)
        root[-1] = 'root@' + remote.hosts[name]['ip']
        outcome = subprocess.run(root + ['true'], capture_output=True, timeout=20, check=False, env=dict(os.environ, LC_ALL='C'))
        denied.append(outcome.returncode == 255 and b'Permission denied (publickey' in outcome.stderr)
        results['S01-' + str(index).zfill(2)] = positive and all(denied)
    return results


######################################################################################################################################################
# file_permissions 関数
# 秘密の内容を出さず、所有者とアクセス権だけを照合する。
######################################################################################################################################################
def file_permissions():
    paths = (SETTINGS, Path.home() / '.ssh/id_ed25519')
    return all(path.is_file() and not path.is_symlink() and path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o077 == 0 for path in paths)


######################################################################################################################################################
# isolated_permissions 関数
# 各機器の専用一時フォルダで、別UIDの読書きとlink作成を拒否する。
######################################################################################################################################################
def isolated_permissions(settings):
    import inspect
    from core.automation_runtime import private_write
    script = inspect.getsource(private_write) + r'''
import json, os, pathlib, pwd, subprocess, sys, tempfile
from pathlib import Path
from unittest.mock import patch
account = pwd.getpwnam('nobody')
with tempfile.TemporaryDirectory(prefix='linux-permission-check-') as folder:
    root = pathlib.Path(folder)
    root.chmod(0o755)
    (root / 'control').write_text('fixture')
    (root / 'control').chmod(0o644)
    private = root / 'private'
    private.mkdir(mode=0o700)
    descriptor = os.open(private / 'value', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, 'w') as stream:
        stream.write('fixture')
    child = r"""
import os, pathlib, sys
os.setgroups([])
os.setgid(int(sys.argv[2]))
os.setuid(int(sys.argv[3]))
root = pathlib.Path(sys.argv[1])
assert (root / 'control').read_text() == 'fixture'
assert os.geteuid() != 0
for operation in (lambda: (root / 'private/value').read_text(), lambda: (root / 'private/value').write_text('changed'), lambda: os.symlink(root / 'control', root / 'private/link')):
    try:
        operation()
    except PermissionError:
        continue
    raise SystemExit(1)
"""
    result = subprocess.run([sys.executable, '-c', child, str(root), str(account.pw_gid), str(account.pw_uid)], capture_output=True, timeout=15)
    valid = result.returncode == 0 and (private / 'value').read_text() == 'fixture' and not (private / 'link').exists()
    # 最終確認と置換の間にリンクへ替えても、参照先は変更しない。
    destination = private / 'value'
    target = root / 'control'
    replace = os.replace
    def exchange(source, path):
        destination.unlink()
        destination.symlink_to(target)
        replace(source, path)
    with patch.object(os, 'replace', side_effect=exchange) as exchanged:
        private_write(destination, 'after')
    valid = valid and exchanged.call_count == 1 and not destination.is_symlink() and destination.read_text() == 'after'
    valid = valid and target.read_text() == 'fixture' and target.stat().st_mode & 0o777 == 0o644
print(json.dumps({'ok': valid}))
'''
    remote = Remote(settings)
    results = []
    for name in sorted(remote.hosts):
        response = remote.run(name, 'python3 -c ' + shlex.quote(script)).stdout
        results.append(json.loads(response).get('ok') is True)
    return len(results) == 9 and all(results)


######################################################################################################################################################
# probe 関数
# 接続例外を含め、検査できなかった対象は合格にしない。
######################################################################################################################################################
def probe(settings):
    from confirmation.run.confirmation_evidence import installed
    try:
        result = {'S04-03': file_permissions() and installed(settings)}
    except Exception:
        result = {'S04-03': None}
    result['S04-04'] = isolated_permissions(settings)
    result.update(ssh_refusal(settings))
    return result
