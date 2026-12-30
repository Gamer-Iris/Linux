######################################################################################################################################################
# ファイル   : minecraft_control.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Start and stop the three verified Minecraft deployments using saved scheduling."""
import json

from game.minecraft import minecraft_initial as minecraft
from core.automation_runtime import private_write
from backup.backup_operations import new_run
from core.operations_runtime import Quiesce


######################################################################################################################################################
# control 関数
# 同じ保守記録を使ってMinecraftを停止・起動し、起動時は稼働検査後に同期と定期処理を復帰させる。
# @param  settings           : 対象設定
# @param  state              : 記録先
# @param  start              : Trueなら起動、Falseなら停止状態を保持する
# @return なし
# @note   停止中の記録は起動に成功するまで残す。
######################################################################################################################################################
def control(settings, state, *, start):
    pending = state / 'minecraft-control.json'
    if pending.exists():
        plan = json.loads(pending.read_text())
    else:
        plan = {'run': new_run()}
        private_write(pending, json.dumps(plan))
    work = state / 'operations' / plan['run']
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    minecraft.verify_volumes(state / 'minecraft')
    if start:
        for name in minecraft.NAMES:
            found = minecraft.kubectl('-n', 'minecraft', 'get', 'deployment', name, '--ignore-not-found', '-o', 'name').stdout.strip()
            if not found:
                from security.ssh_keys import SetupError
                raise SetupError('MinecraftのDeploymentがありません。Argo CDでminecraftの同期状態を確認し、登録済み資材を復帰してから再実行してください')
    quiet = Quiesce(settings, work, plan['run'], 'manual-minecraft')
    quiet.acquire()
    minecraft.stop()
    if not start:
        print('Minecraft 3台を停止しました。minecraft-startで自動同期と定期処理を戻します', flush=True)
        return
    # 明示的な起動では意図的にゼロにしたレプリカ数も戻す。
    for item in quiet.saved['workloads']:
        if item['namespace'] == 'minecraft' and item['kind'] == 'deployments' and item['name'] in minecraft.NAMES:
            item['replicas'] = 1
    private_write(quiet.record, json.dumps(quiet.saved))
    quiet.resume(checks=minecraft.verify_runtime)
    pending.unlink()
    print('Minecraft 3台を起動し、稼働状態と自動同期・定期処理の復帰を確認しました', flush=True)
