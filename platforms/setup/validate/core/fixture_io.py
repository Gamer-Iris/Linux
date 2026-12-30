######################################################################################################################################################
# ファイル   : fixture_io.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""一時記録を連続して置換する模擬試験の入出力。"""
import sys
import time
from pathlib import Path

from core.automation_runtime import private_write


######################################################################################################################################################
# fixture_write 関数
# 指定先への置換時に限り、Windowsの一時的な共有違反の解消を待つ。
######################################################################################################################################################
def fixture_write(path, content):
    for attempt in range(6):
        try:
            return private_write(path, content)
        except PermissionError as error:
            if getattr(error, 'winerror', None) not in (5, 32) or not error.filename2 or Path(error.filename2) != path or attempt == 5:
                raise
            print('fixture replace: Windows sharing violation, retry', attempt + 1, file=sys.stderr)
            time.sleep(0.05 * 2**attempt)
