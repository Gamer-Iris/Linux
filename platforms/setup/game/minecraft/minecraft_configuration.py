######################################################################################################################################################
# ファイル   : minecraft_configuration.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""退避と所有確認を通して、導入済みMinecraftの設定だけを再適用する。"""
import json
from pathlib import Path
import re
import time

from core.automation_runtime import private_write
from security.ssh_keys import SetupError
from game.minecraft import minecraft_initial as mc




COMPONENTS = ('all', 'server', 'bluemap', 'geysermc', 'luckperms', 'chunky', 'lunachat')


######################################################################################################################################################
# spawn_map 関数
# spawnが作られた後だけ、通常世界の地図からspawn用の設定を加える。
######################################################################################################################################################
def spawn_map(name):
    folder = mc.safe_path(name + '/world/dimensions/minecraft/spawn')
    present = mc.kubectl('-n', 'minecraft', 'exec', mc.POD, '--', 'test', '-d', folder, accepted=(0, 1))
    if present.returncode:
        return
    maps = mc.generated_maps(name)
    source = None
    for filename in maps:
        text = mc.read_file(name + '/plugins/BlueMap/maps/' + filename).decode()
        if re.search(r'(?m)^dimension:\s*"minecraft:spawn"\s*$', text):
            return
        if re.search(r'(?m)^dimension:\s*"minecraft:overworld"\s*$', text):
            source = text
    if source is None:
        raise SetupError('spawn地図の複製元がありません')
    target = name + '/plugins/BlueMap/maps/world_spawn.conf'
    if mc.read_file(target, optional=True) is not None:
        raise SetupError('spawn地図の保存先に別の設定があります')
    text = re.sub(r'(?m)^dimension:[^\r\n]*', 'dimension: "minecraft:spawn"', source)
    text = re.sub(r'(?m)^name:[^\r\n]*', 'name: "world (spawn)"', text)
    mc.write_file(target, text.encode(), None)


######################################################################################################################################################
# extra_plugins 関数
# 初回構築で固定したChunkyとLunaChatへ、以前の設定を適用する。
######################################################################################################################################################
def extra_plugins(component):
    for name in mc.NAMES[1:]:
        if component in ('all', 'chunky'):
            mc.update_yaml(name + '/plugins/Chunky/config.yml', lambda value: value.update({'continue-on-restart': True, 'force-load-existing-chunks': True}))
        if component in ('all', 'lunachat'):
            mc.update_yaml(name + '/plugins/LunaChat/config.yml', lambda value: value.update({'japanizeType': 'GoogleIME'}))


######################################################################################################################################################
# reapply 関数
# 中断時の退避と同期状態を残し、同じ対象の設定適用から再開する。
######################################################################################################################################################
def reapply(settings, component):
    if component not in COMPONENTS:
        raise SetupError('設定の適用対象が正しくありません')
    state = Path.home() / '.local/state/linux-setup/minecraft'
    if not (state / 'complete').exists():
        raise SetupError('先にappsで初回構築を完了してください')
    pending = state / 'configuration-pending.json'
    if pending.exists():
        saved = json.loads(pending.read_text())
        if saved['component'] != component or not re.fullmatch(r'[0-9]+', saved['generation']):
            raise SetupError('中断した設定適用と同じ対象で再開してください')
    else:
        saved = {'component': component, 'generation': str(time.time_ns())}
        private_write(pending, json.dumps(saved))
    work = state / 'configuration' / saved['generation']
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    mc.verify_volumes(work)
    previous = mc.acquire(settings, work)
    try:
        mc.stop()
        mc.maintenance_pod()
        mc.backup(work, 'before-config')
        if component in ('all', 'server'):
            mc.forwarding()
        mc.configure_plugins(settings, component)
        if component in ('all', 'geysermc'):
            mc.configure_players(settings)
        mc.start()
        mc.verify_runtime()
        mc.grant_permissions(settings)
        mc.restore_scheduling(previous)
        mc.kubectl('-n', 'minecraft', 'delete', 'configmap', mc.LOCK, '--wait=true')
        pending.unlink()
    except Exception:
        try:
            mc.stop()
        except (SetupError, OSError):
            print('Minecraftの停止確認にも失敗しました。退避と中断記録を残します', flush=True)
        raise
