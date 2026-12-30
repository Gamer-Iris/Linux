######################################################################################################################################################
# ファイル   : operation_lock.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Bounded serialization of scheduled operations."""
import time

from security.ssh_keys import SetupError


######################################################################################################################################################
# acquire 関数
# 共有の運用lockを期限付きで取得し、重なった定期処理の即時失敗を避ける。
# @param  stream             : 開いたrunning.lockのファイルオブジェクト
# @param  scheduled          : 定期実行ならTrue。既定の待機期限を長くする
# @param  timeout            : 待機秒数の上書き。Noneは実行区分の既定値
# @return なし
# @note   排他lockを取得した状態で戻る。解放は呼び出し側のcloseに任せる。
# @error 期限内に取得できなければSetupErrorで停止する。
######################################################################################################################################################
def acquire(stream, *, scheduled=False, timeout=None):
    import fcntl
    deadline = time.monotonic() + (21600 if scheduled else 30) if timeout is None else time.monotonic() + timeout
    announced = False
    while True:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise SetupError('別の運用処理の終了を待つ期限に達しました。running.lockを削除せず、実行中の処理を確認してください') from None
            if not announced:
                print('別の運用処理が実行中です。終了を待っています', flush=True)
                announced = True
            time.sleep(1)
