#!/usr/bin/env python3
######################################################################################################################################################
# ファイル   : test_sanitize_repository_remote.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""構築証跡へ保存するGit remote識別子のテスト。"""

from __future__ import annotations

import importlib.util
import pathlib
import unittest


MODULE_PATH = pathlib.Path(__file__).resolve().parents[2] / "tools" / "sanitize_repository_remote.py"
SPEC = importlib.util.spec_from_file_location("sanitize_repository_remote", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


######################################################################################################################################################
# SanitizeRepositoryRemoteTestクラス
# Git remoteから安全な配布元識別子だけを記録することを確認する。
######################################################################################################################################################
class SanitizeRepositoryRemoteTest(unittest.TestCase):
    ##################################################################################################################################################
    # test_scp_style_sshメソッド
    # scp形式のSSH URLからユーザー名を除くことを確かめる。
    ##################################################################################################################################################
    def test_scp_style_ssh(self) -> None:
        self.assertEqual(
            MODULE.sanitize_repository_remote("git@github.com:owner/repository.git"),
            "github.com/owner/repository.git",
        )

    ##################################################################################################################################################
    # test_https_userinfo_query_and_fragmentメソッド
    # HTTPS URLから認証・クエリ・fragmentを除くことを確かめる。
    ##################################################################################################################################################
    def test_https_userinfo_query_and_fragment(self) -> None:
        self.assertEqual(
            MODULE.sanitize_repository_remote(
                "https://token:secret@github.com/owner/repository.git?access_token=secret#fragment"
            ),
            "github.com/owner/repository.git",
        )

    ##################################################################################################################################################
    # test_ssh_urlメソッド
    # SSH URLから認証ユーザーとポートを除いた識別子になることを確かめる。
    ##################################################################################################################################################
    def test_ssh_url(self) -> None:
        self.assertEqual(
            MODULE.sanitize_repository_remote("ssh://git@github.com:2222/owner/repository.git"),
            "github.com/owner/repository.git",
        )

    ##################################################################################################################################################
    # test_local_path_is_not_recordedメソッド
    # ローカルの保存先をそのまま記録しないことを確かめる。
    ##################################################################################################################################################
    def test_local_path_is_not_recorded(self) -> None:
        self.assertEqual(
            MODULE.sanitize_repository_remote("/srv/private/repository"),
            "local-or-unknown",
        )


if __name__ == "__main__":
    unittest.main()
