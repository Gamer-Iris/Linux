######################################################################################################################################################
# ファイル   : minecraft_release.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""起動する本体jarと、保守停止中に置き換えるpluginを固定版へそろえる。"""
import hashlib
import json
import re
import ast

from core.automation_runtime import command
import apps
from game.minecraft import minecraft_initial as minecraft
from security.ssh_keys import SetupError


ALLOCATION = {
    'minecraft-proxy': ('luckperms-bungee', 'geyser', 'floodgate'),
    'minecraft-server1': ('bluemap', 'luckperms-bukkit', 'viaversion', 'greetmate', 'chunky', 'lunachat'),
    'minecraft-server2': ('bluemap', 'luckperms-bukkit', 'viaversion', 'greetmate', 'chunky', 'lunachat')
}


######################################################################################################################################################
# jar_config 関数
# 公開lockから本体jarのURLと検証値だけをConfigMapへ写す。
######################################################################################################################################################
def jar_config(lock):
    data = {}
    for name in ('paper', 'bungeecord'):
        item = lock[name]
        if not re.fullmatch('[a-f0-9]{64}', item['sha256']) or not item['url'].startswith('https://'):
            raise SetupError('本体jarの固定値が不正です')
        data[name + '-url'] = item['url']
        data[name + '-sha256'] = item['sha256']
    return {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': 'minecraft-jar-lock', 'namespace': 'minecraft'}, 'data': data}


######################################################################################################################################################
# replace_plugins 関数
# 旧版と一致する所有済みjarだけを停止中に置き換え、途中再開では新しい同一内容を許す。
######################################################################################################################################################
def replace_plugins(before, after):
    minecraft.verify_volumes()
    minecraft.maintenance_pod()
    for server, plugins in ALLOCATION.items():
        existing = minecraft.kubectl('-n', 'minecraft', 'exec', minecraft.POD, '--', 'find', minecraft.MOUNT + server + '/plugins', '-maxdepth', '1', '-type', 'f', '-name', '*.jar', '-printf', '%f\n').stdout.decode().splitlines()
        for filename in list(existing):
            if re.fullmatch(r'GreetMate-\d+\.\d+\.\d+\.jar', filename) and 'greetmate' in plugins:
                legacy = server + '/plugins/' + filename
                if minecraft.read_file(legacy) != before['greetmate']:
                    raise SetupError('旧名GreetMateの内容が退避した旧版と一致しません')
                destination = server + '/plugins/greetmate.jar'
                current = minecraft.read_file(destination, optional=True)
                if current is not None and current not in (before['greetmate'], after['greetmate']):
                    raise SetupError('統一名のGreetMateに別の内容があります')
                minecraft.write_file(destination, after['greetmate'], current)
                minecraft.kubectl('-n', 'minecraft', 'exec', minecraft.POD, '--', 'rm', '--', minecraft.safe_path(legacy))
                existing.remove(filename)
        if set(existing) - {name + '.jar' for name in plugins}:
            raise SetupError('所有を確認できないplugin jarがあります。重複配置せず停止します')
        for name in plugins:
            path = server + '/plugins/' + name + '.jar'
            current = minecraft.read_file(path, optional=True)
            if current not in (before[name], after[name]):
                raise SetupError('更新前後のどちらとも違うplugin jarがあります')
            minecraft.write_file(path, after[name], current)


######################################################################################################################################################
# replace_datapack 関数
# 旧commitの定数だけを読み、所有済みdatapackを停止中に置き換える。worldの内容は変更しない。
######################################################################################################################################################
def replace_datapack(revision):
    from game.minecraft import resource_datapack
    if not re.fullmatch('[a-f0-9]{40}', revision):
        raise SetupError('datapackの旧commitが不正です')
    raw = command(['git', 'show', revision + ':platforms/setup/game/minecraft/resource_datapack.py'], cwd=apps.ROOT).stdout
    tree = ast.parse(raw.decode('utf-8'))
    definitions = [node.value for node in tree.body if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == 'DEFINITIONS' for target in node.targets)]
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'files']
    if len(definitions) != 1 or len(functions) != 1:
        raise SetupError('旧datapackの定数を一意に確認できません')
    assignments = [node.value for node in functions[0].body if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == 'result' for target in node.targets)]
    if len(assignments) != 1:
        raise SetupError('旧datapackの形式を確認できません')
    values = ast.literal_eval(assignments[0])
    values.update({'data/minecraft/dimension/' + name + '.json': value for name, value in ast.literal_eval(definitions[0]).items()})
    before = {path: (json.dumps(value, sort_keys=True, indent=2) + '\n').encode() for path, value in values.items()}
    after = resource_datapack.files()
    if set(before) != set(after):
        raise SetupError('datapackの構造変更は個別の移行確認が必要です')
    planned = []
    for server in minecraft.NAMES[1:]:
        for name, content in after.items():
            relative = server + '/world/datapacks/linux-resources/' + name
            current = minecraft.read_file(relative)
            if current not in (before[name], content):
                raise SetupError('datapackが更新前後のどちらとも違います')
            planned.append((relative, content, current))
    for args in planned:
        minecraft.write_file(*args)
