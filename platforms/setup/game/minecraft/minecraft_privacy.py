######################################################################################################################################################
# ファイル   : minecraft_privacy.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""地図の保存データとライブ配信から参加者情報を除く。"""
import re


######################################################################################################################################################
# prepare_webserver 関数
# 最初の起動から公開プロキシとportが衝突しない設定を置く。
######################################################################################################################################################
def prepare_webserver(name):
    from game.minecraft import minecraft_initial as mc
    path = name + '/plugins/BlueMap/webserver.conf'
    old = mc.read_file(path, optional=True)
    text = old.decode() if old is not None else 'enabled: true\nport: 8103\nsse-enabled: false\n'
    for key, value in (('port', '8103'), ('sse-enabled', 'false')):
        pattern = r'(?m)^\s*' + key + r'\s*[:=][^\r\n]*$'
        text, count = re.subn(pattern, key + ': ' + value, text)
        if count != 1:
            raise mc.SetupError('BlueMapの初期待ち受け設定を確認できません')
    mc.write_file(path, text.encode(), old)


######################################################################################################################################################
# disable_stored_players 関数
# 既存の設定を退避した上で、コメントアウトされた保存周期も無効に固定する。
######################################################################################################################################################
def disable_stored_players(name):
    from game.minecraft import minecraft_initial as mc
    path = name + '/plugins/BlueMap/plugin.conf'
    old = mc.read_file(path)
    text = old.decode()
    for key in ('write-players-interval', 'write-markers-interval'):
        pattern = r'(?m)^\s*#?\s*' + key + r'\s*[:=][^\r\n]*$'
        if len(re.findall(pattern, text)) > 1:
            raise mc.SetupError('BlueMapの情報保存設定が重複しています')
        if re.search(pattern, text):
            text = re.sub(pattern, key + ': 0', text)
        else:
            text += '\n' + key + ': 0\n'
    mc.write_file(path, text.encode(), old)
