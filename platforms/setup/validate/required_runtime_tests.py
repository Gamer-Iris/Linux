######################################################################################################################################################
# ファイル   : required_runtime_tests.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import argparse
import contextlib
import functools
import io
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

from core.private_output import redact

HEADING = '模擬の試験です。本番のサーバーには接続しません。'


######################################################################################################################################################
# public_text 関数
# 試験の診断には実際の設定を読み込まず、認証情報らしい値を伏せる。
######################################################################################################################################################
def public_text(text):
    text = re.sub(r"""(?im)\b(?:\w*(?:password|token|secret|api_key)|authorization|cookie|bearer)\b['"]?\s*[:= ]+[^\r\n]+""", '[PRIVATE]', text)
    return redact(text, {})


######################################################################################################################################################
# case_name 関数
# 試験の識別子を残し、サブテストの引数は伏せて表示する。
######################################################################################################################################################
def case_name(test):
    name, separator, values = test.id().partition(' ')
    return name + separator + public_text(values)


######################################################################################################################################################
# child_output 関数
# Pythonのbufferを通らない子プロセスの標準出力と標準エラーも受け取る。
######################################################################################################################################################
@contextlib.contextmanager
def child_output():
    with tempfile.TemporaryFile() as output, contextlib.ExitStack() as stack:
        for fd, stream in ((1, sys.stdout), (2, sys.stderr)):
            stream.flush()
            saved = os.dup(fd)
            stack.callback(os.close, saved)
            stack.callback(os.dup2, saved, fd)
            os.dup2(output.fileno(), fd)
        yield output


######################################################################################################################################################
# SimulationResultクラス
# unittestの試験・クラス・モジュールごとの出力保留に子プロセスを合わせる。
######################################################################################################################################################
class SimulationResult(unittest.TextTestResult):
    ##################################################################################################################################################
    # __init__メソッド
    # 一時ファイルは1回の検査内で再利用する。
    ##################################################################################################################################################
    def __init__(self, *args, output, **kwargs):
        super().__init__(*args, **kwargs)
        self.output = output
        self.passed = set()

    ##################################################################################################################################################
    # addSuccessメソッド
    # 成功した模擬検査の名前を照合する。
    ##################################################################################################################################################
    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed.add(test.id())

    ##################################################################################################################################################
    # getDescriptionメソッド
    # 失敗した試験を完全な識別子で示す。
    ##################################################################################################################################################
    def getDescription(self, test):
        return case_name(test)

    ##################################################################################################################################################
    # _setupStdoutメソッド
    # 前の試験の出力を次の失敗に混ぜない。
    ##################################################################################################################################################
    def _setupStdout(self):
        super()._setupStdout()
        self.output.seek(0)
        self.output.truncate()

    ##################################################################################################################################################
    # _exc_info_to_stringメソッド
    # 標準の原因とPython出力に、同じ試験の子プロセスの出力を添える。
    ##################################################################################################################################################
    def _exc_info_to_string(self, err, test):
        detail = super()._exc_info_to_string(err, test)
        self.output.seek(0)
        child = self.output.read().decode('utf-8', errors='replace')
        return public_text(detail + ('\n子プロセス:\n' + child if child else ''))


######################################################################################################################################################
# run 関数
# 成功時は集計と見送りだけを出し、必須試験の不足や見送りを拒否する。
######################################################################################################################################################
def run(suite, *, required=False, catalog=False):
    print(HEADING, file=sys.stderr, flush=True)
    report = io.StringIO()
    with child_output() as output:
        result_class = functools.partial(SimulationResult, output=output)
        runner = unittest.TextTestRunner(stream=report, resultclass=result_class, verbosity=0, buffer=True)
        # 失敗時にunittestが元の出力先にも書く複製は公開しない。
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            result = runner.run(suite)
    print(report.getvalue(), end='', file=sys.stderr)
    failures = len(result.failures) + len(result.unexpectedSuccesses)
    print(f'実行{result.testsRun}件、失敗{failures}件、エラー{len(result.errors)}件、見送り{len(result.skipped)}件', file=sys.stderr)
    for test, reason in result.skipped:
        print(f'見送り {case_name(test)}：{public_text(reason)}', file=sys.stderr)
    if required and (result.skipped or result.testsRun < 4):
        print('必須試験の見送りまたは件数不足のため失敗しました。', file=sys.stderr)
        return 1
    if catalog and result.testsRun and result.wasSuccessful():
        from confirmation.run.confirmation_scenarios import SCENARIOS
        for number, names in SCENARIOS.items():
            if not set(names if isinstance(names, tuple) else (names,)) <= result.passed:
                print('確認試験の成功記録が不足しています ' + number, file=sys.stderr)
                return 1
    if not result.wasSuccessful():
        return 1
    return 0 if result.testsRun else 5


######################################################################################################################################################
# main 関数
# Homepageの情報処理とPOSIX疑似端末の検査を実行し、skipを自動検査の失敗にする。
######################################################################################################################################################
def main():
    suite = unittest.defaultTestLoader.loadTestsFromNames(
        [
            'validate.security.test_homepage_security',
            'validate.bootstrap.test_registration_transport.RegistrationTransportTests.test_canonical_pty_long_payload',
        ]
    )
    return run(suite, required=True)


######################################################################################################################################################
# discover 関数
# 通常の全試験は指定の探索起点とファイル名を維持する。
######################################################################################################################################################
def discover():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['discover'])
    parser.add_argument('-s', required=True)
    parser.add_argument('-t', required=True)
    parser.add_argument('-p', required=True)
    args = parser.parse_args()
    return run(unittest.defaultTestLoader.discover(args.s, pattern=args.p, top_level_dir=args.t), catalog=args.p == 'test_*.py')


if __name__ == '__main__':
    sys.exit(discover() if len(sys.argv) > 1 else main())
