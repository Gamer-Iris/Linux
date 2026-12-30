######################################################################################################################################################
# ファイル   : appNotice.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

# [環境設定エリア]
######################################################################################################################################################
# OS関連のモジュール
import json
from pathlib import Path
import sys

import requests
import yaml



# yaml関連のモジュール

# [定数定義エリア]
######################################################################################################################################################

# [変数定義エリア]
######################################################################################################################################################
# settings_secret.yml内容
settingsYaml              = []

# [前処理内容エリア]
######################################################################################################################################################

# [処理内容エリア]
######################################################################################################################################################


######################################################################################################################################################
# failure 関数
# 例外の本文とパスを含めず照会番号で診断記録と結び付ける。
######################################################################################################################################################
def failure(error, log):
    import uuid
    code = uuid.uuid4().hex[:12]
    category = '時間切れ' if isinstance(error, TimeoutError) else '入出力' if isinstance(error, OSError) else '入力' if isinstance(error, ValueError) else '中断' if isinstance(error, (KeyboardInterrupt, SystemExit)) else '処理失敗'
    trace = error.__traceback__
    while trace and trace.tb_next:
        trace = trace.tb_next
    filename = Path(trace.tb_frame.f_code.co_filename).name if trace else 'unknown'
    label = category + ' 照会番号 ' + code
    try:
        log(f'{label} {type(error).__name__} {filename} {trace.tb_lineno if trace else 0}')
    except Exception:
        pass
    return label


######################################################################################################################################################
# diagnostic 関数
# 通知失敗時の診断だけを機器のログへ送る。
######################################################################################################################################################
def diagnostic(message):
    import syslog
    syslog.syslog(syslog.LOG_ERR, message)


######################################################################################################################################################
# post 関数
# 送達を求める場合は同じ本文の受信記録だけを認める。
######################################################################################################################################################
def post(url, message, receipt, *, client=requests, timeout=30):
    response = client.post(url, {"content": message}, params={"wait": "true"} if receipt else None, timeout=timeout, allow_redirects=False)
    if response.status_code not in (200, 204):
        raise RuntimeError('notification response was not accepted')
    if receipt:
        value = response.json()
        identifier = value.get('id', '')
        if response.status_code != 200 or not str(identifier).isdigit() or value.get('content') != message:
            raise RuntimeError('receipt mismatch')
        return identifier


######################################################################################################################################################
# appNoticeクラス
# アプリの実行結果を設定した通知先に送る。
# @param  -
######################################################################################################################################################
class appNotice:
    ##################################################################################################################################################
    # sampleメソッド
    # 通知処理の識別名を表示する。
    # @param  self               : self
    ##################################################################################################################################################
    def sample(self):
        print(self.function)

    ##################################################################################################################################################
    # aplNoticeメソッド
    # プログラム名とメッセージを通知し、成否を返す。
    # @param  self               : self
    # @param  programName        : プログラム名
    # @param  noticeMessage1     : 通知メッセージ
    # @param  noticeMessage2     : エラーメッセージ
    # @param  receipt            : 同じ通知の再取得結果を返すか
    # @return True               : True（正常終了時）
    # @return False              : False（異常終了時）
    ##################################################################################################################################################
    def aplNotice(self, programName, noticeMessage1, noticeMessage2, receipt=False):
        try:
            # settings_secret.yml内容が空か確認 → settings_secret.yml内容を取得
            global settingsYaml
            if not settingsYaml:
                self.setSettingsYaml()
                settingsYaml = self.getSettingsYaml()

            # 送信メッセージ作成
            message = '\r\n' + "【プログラム名】" + '\r\n' + programName + '\r\n' + "【通知内容】" + '\r\n' + noticeMessage1
            if noticeMessage2 != "":
                message = message + '\r\n' + "【エラー内容】" + '\r\n' + noticeMessage2
            identifier = post(settingsYaml["discord"]["url"], message, receipt)
            if receipt:
                check = requests.get(settingsYaml["discord"]["url"].split('?')[0].rstrip('/') + '/messages/' + identifier, timeout=30, allow_redirects=False)
                if check.status_code != 200 or check.json().get('content') != message or check.json().get('id') != identifier:
                    raise RuntimeError('receipt mismatch')
                print(json.dumps({'id': identifier, 'program': programName, 'status': noticeMessage1}))
            else:
                print('aplNotice is succesed')

            # Trueを返却
            return True

        # エラーハンドリング時処理
        except Exception as error:
            print(failure(error, diagnostic))

            # Falseを返却
            return False

    ##################################################################################################################################################
    # setSettingsYamlメソッド
    # 通知先の設定を読み込んで保持する。
    # @param  self               : self
    ##################################################################################################################################################
    def setSettingsYaml(self):

        # settings_secret.yml内容セット
        global settingsYaml
        with open('../settings/settings_secret.yml', 'r') as yml:
            settingsYaml = yaml.safe_load(yml)

    ##################################################################################################################################################
    # getSettingsYamlメソッド
    # 保持した通知設定を返す。
    # @param  self               : self
    # @return settings_secret.yml : settings_secret.yml内容
    ##################################################################################################################################################
    def getSettingsYaml(self):

        # settings_secret.yml内容ゲット
        return settingsYaml

######################################################################################################################################################
# インスタンス生成
# @param  -
######################################################################################################################################################
if __name__ == '__main__':
    # プログラム名
    programName    = ""
    # 通知メッセージ
    noticeMessage1 = ""
    # エラーメッセージ
    noticeMessage2 = ""

    # 各メッセージのセット
    for index, item in enumerate(sys.argv):
        if index == 1:
            # プログラム名のセット
            programName    = sys.argv[index]
        elif index == 2:
            # 通知メッセージのセット
            noticeMessage1 = sys.argv[index]
        elif index == 3:
            # エラーメッセージのセット
            noticeMessage2 = sys.argv[index]

    # アプリ通知メソッドの呼出し
    appNotice = appNotice()
    raise SystemExit(0 if appNotice.aplNotice(programName, noticeMessage1, noticeMessage2, receipt='--receipt' in sys.argv[4:]) else 1)
