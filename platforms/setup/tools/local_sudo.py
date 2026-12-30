######################################################################################################################################################
# ファイル   : local_sudo.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Supply sudo's password privately for bootstrap commands, without adding sudoers rules."""
from pathlib import Path
import sys

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

from core.automation_runtime import load_settings; from core.automation_runtime import privileged; from core.automation_runtime import require_controller  # noqa: E402


######################################################################################################################################################
# main 関数
# 指定した設定でsudoコマンドを実行し、sudoersを変更せず準備処理を昇格する。
# @param  -
# @return int                : 成功は0。設定・対象・実行の失敗は1
# @note   成功時の標準出力だけを転送し、秘密を含み得る失敗詳細は表示しない。
######################################################################################################################################################
def main():
    try:
        settings = load_settings(sys.argv[1])
        require_controller(settings)
        result = privileged(settings, sys.argv[2:])
        sys.stdout.buffer.write(result.stdout)
        return 0
    except Exception:
        print('sudoでの準備に失敗しました。秘密を含む詳細は表示しません', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
