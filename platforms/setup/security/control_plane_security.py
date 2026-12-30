######################################################################################################################################################
# ファイル   : control_plane_security.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""初回構築で監査とSecret暗号化を用意し、再実行では鍵を交換しない。"""
import base64
import json
import os
from pathlib import Path
import secrets
import socket
import sys


######################################################################################################################################################
# validate 関数
# 平文へのfallbackや別の対象を許さず、32バイトの既存鍵を確認する。
######################################################################################################################################################
def validate(value):
    assert value['apiVersion'] == 'apiserver.config.k8s.io/v1', 'encryption apiVersion mismatch'
    assert value['kind'] == 'EncryptionConfiguration', 'encryption kind mismatch'
    entries = value['resources']
    assert len(entries) == 1 and entries[0]['resources'] == ['secrets'], 'encryption resources must be secrets only'
    providers = entries[0]['providers']
    assert len(providers) == 1 and set(providers[0]) == {'aescbc'}, 'encryption provider must be aescbc only'
    keys = providers[0]['aescbc']['keys']
    assert len(keys) == 1 and keys[0]['name'] == 'initial', 'encryption key name or count mismatch'
    assert len(base64.b64decode(keys[0]['secret'], validate=True)) == 32, 'encryption key must be 32 bytes'


######################################################################################################################################################
# prepare 関数
# 構築済みで鍵を失った場合は作り直さず止める。
######################################################################################################################################################
def prepare(folder):
    assert socket.gethostname().split('.')[0] == 'ubuntu-101', 'prepare requires ubuntu-101'
    assert not folder.is_symlink(), 'security directory is a symlink'
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    path = folder / 'encryption.json'
    assert not path.is_symlink(), 'encryption file is a symlink'
    if path.exists():
        assert path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o077, 'encryption owner or permissions mismatch'
        validate(json.loads(path.read_text()))
    else:
        assert not (folder.parent / 'admin.conf').exists(), 'existing control plane lost encryption file'
        value = {
            'apiVersion': 'apiserver.config.k8s.io/v1', 'kind': 'EncryptionConfiguration',
            'resources': [
                {
                    'resources': ['secrets'], 'providers': [
                        {
                            'aescbc': {
                                'keys': [
                                    {'name': 'initial', 'secret': base64.b64encode(secrets.token_bytes(32)).decode()}
                                ]
                            }
                        }
                    ]
                }
            ]
        }
        validate(value)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
    audit = folder / 'audit.json'
    assert not audit.is_symlink(), 'audit file is a symlink'
    value = {
        'apiVersion': 'audit.k8s.io/v1', 'kind': 'Policy', 'omitStages': ['RequestReceived'], 'rules': [
            {'level': 'None', 'resources': [{'group': '', 'resources': ['pods/exec', 'pods/attach', 'pods/portforward']}]},
            {'level': 'Metadata'}
        ]
    }
    audit.write_text(json.dumps(value), encoding='utf-8')
    os.chmod(audit, 0o600)


if __name__ == '__main__':
    try:
        prepare(Path('/etc/kubernetes/linux-security'))
    except Exception as error:
        import traceback
        frames = traceback.extract_tb(error.__traceback__)
        local = [frame for frame in frames if frame.filename == __file__]
        point = local[-1] if local else frames[-1]
        reason = str(error) if str(error) in ['encryption apiVersion mismatch', 'encryption kind mismatch', 'encryption resources must be secrets only', 'encryption provider must be aescbc only', 'encryption key name or count mismatch', 'encryption key must be 32 bytes', 'prepare requires ubuntu-101', 'security directory is a symlink', 'encryption file is a symlink', 'encryption owner or permissions mismatch', 'existing control plane lost encryption file', 'audit file is a symlink'] else type(error).__name__
        print('failed step=' + point.name + ' line=' + str(point.lineno) + ' reason=' + reason, file=__import__('sys').stderr)
        print('API監査と保存時暗号化の準備に失敗しました。既存の鍵は交換しません。', file=sys.stderr)
        raise SystemExit(1)
