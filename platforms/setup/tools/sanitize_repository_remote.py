#!/usr/bin/env python3
######################################################################################################################################################
# ファイル   : sanitize_repository_remote.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Git remote URLから認証情報を除去し、証跡用の識別子を返す。"""

from __future__ import annotations
import re
import sys
from urllib.parse import urlsplit


######################################################################################################################################################
# sanitize_repository_remote 関数
# remote URLのユーザー情報を除き、証跡向けのhostとpathへ変換する。
# @param  remote             : Gitが保持するremoteの文字列
# @return 値 : 対応するURL・scp形式ならhost/path、それ以外はlocal-or-unknown
######################################################################################################################################################
def sanitize_repository_remote(remote: str) -> str:
    value = remote.strip()
    if "://" in value:
        parsed = urlsplit(value)
        if parsed.scheme in {"http", "https", "ssh"} and parsed.hostname and parsed.path:
            return f"{parsed.hostname}{parsed.path}"
        return "local-or-unknown"

    scp_style = re.fullmatch(r"(?:[^@/:]+@)?([^/:]+):([^?#]+)", value)
    if scp_style:
        return f"{scp_style.group(1)}/{scp_style.group(2)}"
    return "local-or-unknown"


######################################################################################################################################################
# main 関数
# 1つのremote引数を受け取り、認証情報を除いた識別子を表示する。
# @return 値                  : 引数が正しければ0、引数数が違えば2
######################################################################################################################################################
def main() -> int:
    if len(sys.argv) != 2:
        print("usage: sanitize_repository_remote.py REMOTE_URL", file=sys.stderr)
        return 2
    print(sanitize_repository_remote(sys.argv[1]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
