######################################################################################################################################################
# ファイル   : resource_datapack.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Vanilla definitions verified against the pinned official server JAR."""
import json
import re

from security.ssh_keys import SetupError



DEFINITIONS = {'resource': {'type': 'minecraft:overworld', 'generator': {'type': 'minecraft:noise', 'biome_source': {'type': 'minecraft:multi_noise', 'preset': 'minecraft:overworld'}, 'settings': 'minecraft:overworld'}}, 'resource_nether': {'type': 'minecraft:the_nether', 'generator': {'type': 'minecraft:noise', 'biome_source': {'type': 'minecraft:multi_noise', 'preset': 'minecraft:nether'}, 'settings': 'minecraft:nether'}}, 'resource_the_end': {'type': 'minecraft:the_end', 'generator': {'type': 'minecraft:noise', 'biome_source': {'type': 'minecraft:the_end'}, 'settings': 'minecraft:end'}}}


######################################################################################################################################################
# files 関数
# 固定版のpack形式と3種類のdimension定義を、再実行で比較できる一定のJSONにする。
# @return 値 : datapack内の相対パスをキー、UTF-8の内容を値とする辞書
######################################################################################################################################################
def files():
    result = {'pack.mcmeta': {'pack': {'description': 'Linux resource dimensions', 'min_format': 121, 'max_format': 121}}}
    result.update({'data/minecraft/dimension/' + name + '.json': value for name, value in DEFINITIONS.items()})
    return {path: (json.dumps(value, sort_keys=True, indent=2) + '\n').encode() for path, value in result.items()}


######################################################################################################################################################
# install 関数
# 両Paperのworldへ、未作成または同一内容のdatapackだけを配置する。
# @return なし
# @error 同じ配置先に異なる内容がある場合。書き込み前に全件を照合する。
######################################################################################################################################################
def install():
    from game.minecraft import minecraft_initial as minecraft
    # 全ての配置先を変更前に確認し、管理外のパックを上書きしない。
    planned = []
    for server in minecraft.NAMES[1:]:
        for name, content in files().items():
            relative = server + '/world/datapacks/linux-resources/' + name
            previous = minecraft.read_file(relative, optional=True)
            if previous is not None and previous != content:
                raise SetupError('同名の資源datapackが既存の別内容です。上書きしません')
            planned.append((relative, content, previous))
    for args in planned:
        minecraft.write_file(*args)


######################################################################################################################################################
# health 関数
# サーバー内の応答で、3つの資源dimensionが全て読み込まれたことを確認する。
# @param  response           : greethealth dimensionsの標準出力
# @return なし
# @error 応答が1件に特定できない、dimension名が違う、または未読み込みの場合。
######################################################################################################################################################
def health(response):
    matches = re.findall(r'LINUX_SETUP_DIMENSIONS:(\{[^\r\n]+\})', response)
    if len(matches) != 1:
        raise SetupError('資源dimensionのサーバー内の応答を確認できません')
    value = json.loads(matches[0])
    if set(value) != set(DEFINITIONS) or any(item is not True for item in value.values()):
        raise SetupError('3種類の資源dimensionが読み込まれていません')


######################################################################################################################################################
# verify 関数
# 両PaperへRCONで問い合わせ、datapackの実際の読み込みを確認する。
# @return なし
# @note   コマンド失敗や応答不整合は例外として呼び出し元へ返す。
######################################################################################################################################################
def verify():
    from game.minecraft import minecraft_initial as minecraft
    for server in minecraft.NAMES[1:]:
        result = minecraft.kubectl('-n', 'minecraft', 'exec', 'deployment/' + server, '-c', server, '--', 'rcon-cli', 'greethealth', 'dimensions')
        health(result.stdout.decode())
