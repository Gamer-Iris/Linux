######################################################################################################################################################
# ファイル   : register_key.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""利用者本人として公開鍵を登録する。"""
import base64
import os
from pathlib import Path
import secrets
import stat
import sys


######################################################################################################################################################
# install 関数
# 通常ファイルと所有者を確認し同じフォルダ内で置換する。
######################################################################################################################################################
def install(home, key, mode='add'):
    uid = os.getuid()
    if uid == 0 or not home.is_absolute() or home.resolve() != home or not key or any(c in key for c in '\r\n\0'):
        raise ValueError('identity')
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    folder = os.open('/', flags)
    try:
        for part in home.parts[1:] + ('.ssh',):
            if part == '.ssh' and os.fstat(folder).st_uid == uid and not os.fstat(folder).st_mode & 0o022:
                try:
                    os.mkdir(part, 0o700, dir_fd=folder)
                except FileExistsError:
                    pass
            elif part == '.ssh':
                raise ValueError('home')
            child = os.open(part, flags, dir_fd=folder)
            os.close(folder)
            folder = child
        info = os.fstat(folder)
        if info.st_uid != uid or info.st_mode & 0o022:
            raise ValueError('directory')
        os.fchmod(folder, 0o700)
        name = 'authorized_keys'
        before = None
        data = b''
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        except FileNotFoundError:
            pass
        else:
            with os.fdopen(fd, 'rb') as stream:
                before = os.fstat(fd)
                if not stat.S_ISREG(before.st_mode) or before.st_uid != uid or before.st_nlink != 1:
                    raise ValueError('file')
                data = stream.read()
        if mode == 'replace':
            if key.encode() not in data.splitlines() or len(data) > 65536:
                raise ValueError('registration')
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
            data = b''
        elif mode == 'restore':
            data = base64.b64decode(os.environ['PREVIOUS'], validate=True)
        if key.encode() not in data.splitlines():
            data += (b'\n' if data and not data.endswith(b'\n') else b'') + key.encode() + b'\n'
        temp = '.key-' + secrets.token_hex(16)
        out = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
        try:
            with os.fdopen(out, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(out)
                written = os.fstat(out)
            if before:
                current = os.stat(name, dir_fd=folder, follow_symlinks=False)
                if not os.path.samestat(current, before) or current.st_ctime_ns != before.st_ctime_ns:
                    raise ValueError('changed')
            elif name in os.listdir(folder):
                raise ValueError('created')
            current = os.stat(temp, dir_fd=folder, follow_symlinks=False)
            if not os.path.samestat(current, written) or current.st_nlink != 1:
                raise ValueError('temporary')
            os.replace(temp, name, src_dir_fd=folder, dst_dir_fd=folder)
            os.fsync(folder)
        finally:
            try:
                os.unlink(temp, dir_fd=folder)
            except FileNotFoundError:
                pass
    finally:
        os.close(folder)


if __name__ == '__main__':
    import pwd
    install(Path(pwd.getpwuid(os.getuid()).pw_dir), sys.argv[1], sys.argv[2])
