######################################################################################################################################################
# ファイル   : confirmation_network_worker.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""一時Podからサービス名とLANの窓口を読み取りで確認する。"""
import json
import errno
import socket


######################################################################################################################################################
# run 関数
# 全ての窓口の応答を確認し、宛先は返さない。
######################################################################################################################################################
def run(request):
    answers = {target[0]: True for target in request['targets']}
    for number, host, port in request['targets']:
        try:
            with socket.create_connection((host, port), timeout=5):
                pass
        except OSError:
            answers[number] = False
    for number, host, port in request.get('blocked', []):
        answers.setdefault(number, True)
        try:
            with socket.create_connection((host, port), timeout=5):
                answers[number] = False
        except OSError as error:
            if not isinstance(error, TimeoutError) and error.errno != errno.ECONNREFUSED:
                answers[number] = False
    return {'status': 'ok', 'checks': answers}


if 'payload' in globals():
    print(json.dumps(run(payload)))
