######################################################################################################################################################
# ファイル   : containerd_install.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公式binaryをchecksumで固定し、Kubernetes VMだけへ導入する。"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import urllib.request


ROOT = Path(__file__).resolve().parents[3]



BINARIES = ('containerd', 'containerd-shim-runc-v2', 'ctr', 'containerd-stress')
PREFIX = Path('/opt/linux-runtime')
UNIT = Path('/etc/systemd/system/containerd.service')


######################################################################################################################################################
# fetch 関数
# HTTPS配布物を固定hashと照合し、変更する前に全内容を受け取る。
######################################################################################################################################################
def fetch(item):
    if not re.fullmatch('[a-f0-9]{64}', item['sha256']) or not item['url'].startswith(('https://github.com/', 'https://raw.githubusercontent.com/')):
        raise ValueError('runtime download specification')
    with urllib.request.urlopen(item['url'], timeout=120) as response:
        data = response.read(128 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != item['sha256']:
        raise ValueError('runtime checksum mismatch')
    return data


######################################################################################################################################################
# contents 関数
# 配布物のbin以外やlinkを展開せず、許可した実行ファイルだけを取り出す。
######################################################################################################################################################
def contents(archive):
    result = {}
    with tarfile.open(fileobj=io.BytesIO(archive)) as stream:
        for entry in stream:
            if entry.isdir() and entry.name == 'bin':
                continue
            if not entry.isfile() or entry.name not in ['bin/' + name for name in BINARIES] or entry.name in result:
                raise ValueError('unexpected runtime archive member')
            result[entry.name] = stream.extractfile(entry).read()
    if set(result) != {'bin/' + name for name in BINARIES}:
        raise ValueError('missing runtime binary')
    return result


######################################################################################################################################################
# command 関数
# 導入結果を取得し、外部処理が失敗したら後続へ進まない。
######################################################################################################################################################
def command(args):
    try:
        return subprocess.run(args, check=True, capture_output=True, timeout=180).stdout.decode().strip()
    except (OSError, subprocess.SubprocessError) as error:
        tool = Path(args[0]).name
        tool = tool if tool in ('systemctl', 'containerd', 'crictl') else 'runtime-command'
        step = args[1] if args[1] in ('--version', 'daemon-reload', 'enable', 'restart', 'is-active', 'info') else 'execute'
        code = error.returncode if isinstance(error, subprocess.CalledProcessError) else type(error).__name__
        print(f'failed step={tool}/{step} reason={code}', file=sys.stderr)
        raise


######################################################################################################################################################
# version_matches 関数
# 版の比較が失敗したときだけ、版の形式を確認して期待値と実値を表示する。
######################################################################################################################################################
def version_matches(output, expected):
    parts = output.split()
    actual = parts[2].lstrip('v') if len(parts) >= 3 else ''
    if actual in expected:
        return True
    safe = lambda value: value if re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', value) else 'invalid-version'
    print('failed step=containerd/version expected=' + ','.join(safe(value) for value in expected) + ' actual=' + safe(actual), file=sys.stderr)
    return False


######################################################################################################################################################
# install_files 関数
# 再実行では全binaryを照合し、既存の別内容を上書きしない。
######################################################################################################################################################
def install_files(folder, values):
    if folder.is_symlink():
        raise ValueError('runtime destination symlink')
    if folder.exists():
        for name, data in values.items():
            path = folder / name
            if path.is_symlink() or path.read_bytes() != data:
                raise ValueError('runtime destination mismatch')
        return
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix='.runtime-') as temporary:
        candidate = Path(temporary) / 'content'
        candidate.mkdir(mode=0o755)
        for name, data in values.items():
            path = candidate / name
            path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o755)
        os.rename(candidate, folder)


######################################################################################################################################################
# replace_file 関数
# 同じフォルダで内容を確定してから置換し、途中で空のunitを残さない。
######################################################################################################################################################
def replace_file(path, content):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.linux-runtime-')
    candidate = Path(temporary)
    try:
        with os.fdopen(fd, 'wb') as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        candidate.chmod(0o644)
        os.replace(candidate, path)
    finally:
        candidate.unlink(missing_ok=True)


######################################################################################################################################################
# install 関数
# 初回か承認済み同系列patchだけを許可し、既存の別設定を置き換えない。
######################################################################################################################################################
def install(lock, *, old=None):
    if os.geteuid() != 0 or socket.gethostname().split('.')[0] not in ('ubuntu-101', 'ubuntu-201', 'ubuntu-301'):
        raise ValueError('runtime host')
    release = dict(line.split('=', 1) for line in Path('/etc/os-release').read_text().splitlines() if '=' in line)
    if release['ID'].strip('"') != 'ubuntu' or release['VERSION_ID'].strip('"') != '24.04' or platform.machine() != 'x86_64':
        raise ValueError('runtime platform')
    target = lock['versions']['containerd']
    spec = lock['runtime_binaries']
    if not re.fullmatch(r'2\.4\.[0-9]+', target) or spec['version'] != target or tuple(map(int, target.split('.'))) < (2, 4, 4):
        raise ValueError('runtime fixed version')
    if old is not None:
        previous = old.split('-')[0]
        if not re.fullmatch(r'2\.4\.[0-9]+', previous) or tuple(map(int, previous.split('.'))) > tuple(map(int, target.split('.'))):
            raise ValueError('runtime upgrade range')
    if old is None and Path('/etc/kubernetes/kubelet.conf').exists():
        raise ValueError('joined node requires reviewed upgrade')
    current = shutil.which('containerd')
    if old is not None:
        installed = command([current or '/usr/local/bin/containerd', '--version'])
        if not version_matches(installed, (old.split('-')[0], target)):
            raise ValueError('runtime installed version')
    containerd = contents(fetch(spec['containerd']))
    runc = fetch(spec['runc'])
    unit = fetch(spec['service'])
    if b'ExecStart=/usr/local/bin/containerd\n' not in unit:
        raise ValueError('runtime service path')
    updated_unit = unit.replace(b'[Service]\n', b'[Service]\nEnvironment=PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n', 1)
    marker = PREFIX / 'installed.json'
    if PREFIX.is_symlink() or marker.is_symlink() or UNIT.is_symlink():
        raise ValueError('runtime ownership')
    if UNIT.exists() and UNIT.read_bytes() != updated_unit and (not marker.exists() or hashlib.sha256(UNIT.read_bytes()).hexdigest() != json.loads(marker.read_text())['service_sha256']):
        raise ValueError('foreign runtime service')
    version_folder = PREFIX / ('containerd-' + target)
    runc_folder = PREFIX / ('runc-' + spec['runc_version'])
    links = {Path('/usr/local/bin') / name: version_folder / 'bin' / name for name in BINARIES}
    links[Path('/usr/local/sbin/runc')] = runc_folder / 'runc'
    for path in links:
        if path.exists() or path.is_symlink():
            if not path.is_symlink() or not path.resolve().is_relative_to(PREFIX):
                raise ValueError('foreign runtime binary')
    PREFIX.mkdir(mode=0o755, parents=True, exist_ok=True)
    install_files(version_folder, containerd)
    install_files(runc_folder, {'runc': runc})
    for path, destination in links.items():
        path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        candidate = path.with_name(path.name + '.linux-new')
        if candidate.exists() or candidate.is_symlink():
            if not candidate.is_symlink() or candidate.readlink() != destination:
                raise ValueError('runtime temporary link exists')
        else:
            candidate.symlink_to(destination)
        os.replace(candidate, path)
    replace_file(UNIT, updated_unit)
    replace_file(marker, json.dumps({'version': target, 'runc_version': spec['runc_version'], 'service_sha256': hashlib.sha256(updated_unit).hexdigest()}).encode())
    command(['systemctl', 'daemon-reload'])
    command(['systemctl', 'enable', 'containerd'])
    if not version_matches(command(['/usr/local/bin/containerd', '--version']), (target,)):
        raise ValueError('runtime version after install')
    if old is not None:
        command(['systemctl', 'restart', 'containerd'])
        command(['systemctl', 'is-active', '--quiet', 'containerd'])
        command(['crictl', 'info'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--old')
    args = parser.parse_args()
    try:
        install(json.loads((ROOT / 'platforms/settings/versions.lock.json').read_text(encoding='utf-8')), old=args.old)
    except Exception as error:
        import traceback
        frames = traceback.extract_tb(error.__traceback__)
        local = [frame for frame in frames if frame.filename == __file__]
        point = local[-1] if local else frames[-1]
        reason = str(error) if str(error) in ['foreign runtime binary', 'foreign runtime service', 'joined node requires reviewed upgrade', 'missing runtime binary', 'runtime checksum mismatch', 'runtime destination mismatch', 'runtime destination symlink', 'runtime download specification', 'runtime fixed version', 'runtime host', 'runtime installed version', 'runtime ownership', 'runtime platform', 'runtime service path', 'runtime temporary link exists', 'runtime upgrade range', 'runtime version after install', 'unexpected runtime archive member'] else type(error).__name__
        print('failed step=' + point.name + ' line=' + str(point.lineno) + ' reason=' + reason, file=__import__('sys').stderr)
        raise SystemExit('containerdの固定版を導入できません。対象・checksum・既存設定を確認してください。')
