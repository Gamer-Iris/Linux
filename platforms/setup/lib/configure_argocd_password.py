#!/usr/bin/env python3
######################################################################################################################################################
# ファイル   : configure_argocd_password.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
######################################################################################################################################################
"""Receive credentials on stdin; answer CLI terminal prompts without secret arguments."""
import json
import os
import re
import select
import sys
import time


######################################################################################################################################################
# terminal 関数
# Argo CDのpassword・confirm promptだけに回答し、CLIの正常終了を確認する。
# @param  command            : 秘密値を含めないCLI引数
# @param  answers            : prompt順に渡すパスワード
# @return 値 : 90秒以内に端末が閉じ、終了値0ならTrue。それ以外はFalse
######################################################################################################################################################
def terminal(command, answers):
    import pty
    import termios
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp(command[0], command)
    pending = b''
    index = 0
    complete = False
    try:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if not select.select([fd], [], [], 1)[0]:
                continue
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                complete = True
                break
            if not chunk:
                complete = True
                break
            pending += chunk
            if re.search(rb'(?i)(?:password|confirm)[^\r\n:]*:\s*$', pending):
                if index >= len(answers):
                    break
                attrs = termios.tcgetattr(fd)
                attrs[3] &= ~termios.ECHO
                termios.tcsetattr(fd, termios.TCSANOW, attrs)
                os.write(fd, answers[index].encode() + b'\n')
                index += 1
                pending = b''
    finally:
        if not complete:
            import signal
            os.kill(pid, signal.SIGTERM)
        os.close(fd)
    _, status = os.waitpid(pid, 0)
    return complete and os.waitstatus_to_exitcode(status) == 0


######################################################################################################################################################
# configure 関数
# 希望する認証で再実行を判定し、必要な初回だけ管理パスワードを設定する。
# @param  data               : server、desired、initialを持つ入力辞書
# @param  interact           : CLI対話を実行する関数。検査では置き換え可能
# @return 値 : 既設定ならALREADY_CONFIGURED、変更確認後はPASSWORD_CHANGED
# @error 初期認証・変更・変更後認証のいずれかが失敗した場合。
######################################################################################################################################################
def configure(data, interact=terminal):
    login = ['argocd', 'login', 'port-forward', '--username', 'admin', '--port-forward', '--port-forward-namespace', 'argocd', '--grpc-web']
    if interact(login, [data['desired']]):
        return 'ALREADY_CONFIGURED'
    if not data['initial'] or not interact(login, [data['initial']]):
        raise RuntimeError('Argo CD authentication failed')
    if not interact(
        ['argocd', 'account', 'update-password', '--port-forward', '--port-forward-namespace', 'argocd'],
        [data['initial'], data['desired'], data['desired']]
    ):
        raise RuntimeError('Argo CD password update failed')
    if not interact(login, [data['desired']]):
        raise RuntimeError('Argo CD updated password verification failed')
    return 'PASSWORD_CHANGED'


if __name__ == '__main__':
    try:
        print(configure(json.load(sys.stdin)))
    except Exception:
        sys.exit('Argo CD authentication/update failed; private output suppressed')
