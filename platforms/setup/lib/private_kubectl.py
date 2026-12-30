#!/usr/bin/env python3
######################################################################################################################################################
# ファイル   : private_kubectl.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
######################################################################################################################################################
"""Accept shell-function arguments on stdin and keep Secret values out of process argv."""
import json
import subprocess
import sys


######################################################################################################################################################
# prepare 関数
# Secret作成とpatchの機密値を、kubectlの引数から標準入力へ移す。
# @param  args               : 呼び出し元から標準入力で受け取ったkubectl引数
# @return 値                  : 変換後の引数と入力バイト列。変換不要なら入力はNone
# @error 未対応のSecretオプション、名前不足、literal不足の場合。
######################################################################################################################################################
def prepare(args):
    if 'create' in args:
        at = args.index('create')
        if args[at + 1:at + 3] == ['secret', 'generic']:
            data, names, kind = {}, [], 'Opaque'
            for arg in args[at + 3:]:
                if arg.startswith('--from-literal='):
                    key, value = arg[len('--from-literal='):].split('=', 1)
                    data[key] = value
                elif arg.startswith('--type='):
                    kind = arg.split('=', 1)[1]
                elif not arg.startswith('-'):
                    names.append(arg)
                else:
                    raise ValueError('Unsupported Secret creation option')
            if len(names) != 1 or not data:
                raise ValueError('Invalid Secret creation')
            body = {
                'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': names[0]},
                'type': kind, 'stringData': data
            }
            return args[:at] + ['create', '-f', '-'], json.dumps(body).encode()
    if 'patch' in args and '-p' in args:
        at = args.index('-p')
        payload = args[at + 1].encode()
        return args[:at] + ['--patch-file', '/dev/stdin'] + args[at + 2:], payload
    return args, None


if __name__ == '__main__':
    try:
        args = sys.stdin.buffer.read().decode().rstrip('\0').split('\0')
        command, payload = prepare(args)
        result = subprocess.run(['kubectl', *command], input=payload)
        sys.exit(result.returncode)
    except Exception:
        sys.exit('kubectl input conversion failed; private details suppressed')
