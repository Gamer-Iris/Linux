######################################################################################################################################################
# ファイル   : test_homepage_runtime.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""配備するNode処理の試験を通常の全検査にも含める。"""
from pathlib import Path
import shutil
import subprocess
import time
import tempfile
import unittest


######################################################################################################################################################
# HomepageRuntimeTestsクラス
# 外部接続を模擬した認証・保存・画像・監視の検査を実行する。
######################################################################################################################################################
class HomepageRuntimeTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_child_exitメソッド
    # 試験中に終了した子プロセスの終了コードが報告に残ることを確認する。
    ##################################################################################################################################################
    @unittest.skipUnless(shutil.which('node'), 'Node.jsがこのPCにありません')
    def test_child_exit(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'test_homepage_exit.cjs'
            path.write_text('process.exit(17);', encoding='utf-8')
            with self.assertRaisesRegex(AssertionError, 'exitCode: 17'):
                self.check_script(path, 30)

    ##################################################################################################################################################
    # test_isolated_exitメソッド
    # 隔離試験が異常終了のコードを保ち、全件完了前の正常終了も拒否することを確認する。
    ##################################################################################################################################################
    @unittest.skipUnless(shutil.which('node'), 'Node.jsがこのPCにありません')
    def test_isolated_exit(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'test_homepage_isolated.cjs'
            for code, reason in ((17, 'exit=17 (0x00000011)'), (0, '隔離試験の完了件数')):
                path.write_text(f'process.exit({code});', encoding='utf-8')
                with self.subTest(code=code), self.assertRaises(AssertionError) as failed:
                    self.check_script(path, 30)
                self.assertIn(reason, str(failed.exception))

    ##################################################################################################################################################
    # check_scriptメソッド
    # 隔離試験は専用のNodeで直接実行し、終了状態と全ケースの成功を確認する。
    ##################################################################################################################################################
    def check_script(self, path, timeout):
        isolated = path.name == 'test_homepage_isolated.cjs'
        command = [shutil.which('node')]
        if not isolated:
            command.append('--test')
        command.extend(['--test-reporter=tap', str(path)])
        result = subprocess.run(command, capture_output=True, timeout=timeout)
        output = (result.stdout + result.stderr).decode('utf-8', errors='replace')
        status = result.returncode & 0xffffffff
        reason = ' Windows fail-fast' if status == 0xC0000409 else ''
        self.assertEqual(0, result.returncode, f'{path.name} exit={result.returncode} (0x{status:08X}){reason}\n{output}')
        if isolated:
            summary = result.stdout.splitlines()
            for line in (b'# tests 6', b'# pass 6', b'# fail 0', b'# skipped 0'):
                self.assertIn(line, summary, '隔離試験の完了件数が不正です\n' + output)

    ##################################################################################################################################################
    # test_node_runtimeメソッド
    # 全てのHomepage Node試験の終了コードを確認する。
    ##################################################################################################################################################
    @unittest.skipUnless(shutil.which('node'), 'Node.jsがこのPCにありません')
    def test_node_runtime(self):
        tests = sorted(Path(__file__).resolve().parents[1].rglob('test_homepage_*.cjs'))
        self.assertGreaterEqual(len(tests), 8)
        deadline = time.monotonic() + 120
        for path in tests:
            with self.subTest(script=path.name):
                self.check_script(path, deadline - time.monotonic())


if __name__ == '__main__':
    unittest.main()
