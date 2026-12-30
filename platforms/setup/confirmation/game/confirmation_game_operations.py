######################################################################################################################################################
# ファイル   : confirmation_game_operations.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""既存の停止・再開入口の前後を、実際のKubernetes状態と照合する。"""
import json
import re
from pathlib import Path

from apps import resource, kubectl
from core.automation_runtime import private_write
from backup.backup_store import RUN_PATTERN; from backup.backup_store import unmount_store
from game.minecraft.minecraft_initial import NAMES; from game.minecraft.minecraft_initial import LOCK; from game.minecraft.minecraft_initial import verify_runtime
from confirmation.recovery.confirmation_operations import private_json
from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[4]


######################################################################################################################################################
# scheduling 関数
# 停止中の同期停止と、再開後の元の定期処理を比較する。
######################################################################################################################################################
def scheduling(saved, stopped):
    for name, expected in saved['applications'].items():
        actual = resource('application', name, 'argocd')
        wanted = None if stopped else expected['automated']
        if actual['metadata']['uid'] != expected['uid'] or actual['spec'].get('syncPolicy', {}).get('automated') != wanted:
            return False
    for expected in saved['crons']:
        actual = resource('cronjob', expected['name'], expected['namespace'])
        if actual['metadata']['uid'] != expected['uid'] or actual['spec'].get('suspend', False) != (True if stopped else expected['suspend']):
            return False
    return True


######################################################################################################################################################
# probe 関数
# 同じ停止記録に対応する3台と定期処理だけを判定する。
######################################################################################################################################################
def probe(state, selected):
    result = {}
    pending = state / 'minecraft-control.json'
    marker = state / 'confirmation-minecraft-stop.json'
    for number, stopped in [('M08-01', True), ('M08-02', False)]:
        if number not in selected:
            continue
        try:
            saved_run = private_json(pending if stopped else marker)['run']
            if not re.fullmatch(RUN_PATTERN, saved_run):
                raise SetupError('ゲームの停止記録が不正です')
            saved = private_json(state / 'operations' / saved_run / 'quiesce.json')
            if saved.get('run') != saved_run or saved.get('purpose') != 'manual-minecraft':
                raise SetupError('別の保守の記録です')
            targets = [item for item in saved['workloads'] if item['namespace'] == 'minecraft' and item['kind'] == 'deployments']
            valid = {item['name'] for item in targets} == set(NAMES)
            for item in targets:
                actual = resource('deployment', item['name'], 'minecraft')
                valid = valid and actual['metadata']['uid'] == item['uid'] and actual['spec'].get('replicas', 1) == (0 if stopped else 1)
            valid = valid and scheduling(saved, stopped)
            if stopped:
                pods = resource('pods', namespace='minecraft')['items']
                valid = valid and not any(pod.get('status', {}).get('phase') not in ('Succeeded', 'Failed') for pod in pods)
                if valid:
                    private_write(marker, json.dumps({'run': saved_run}))
            else:
                valid = valid and not pending.exists()
                valid = valid and not kubectl('-n', 'minecraft', 'get', 'configmap', LOCK, '--ignore-not-found=true', '-o', 'name').stdout.strip()
                verify_runtime()
            result[number] = bool(valid)
        except Exception:
            result[number] = False
    return result


######################################################################################################################################################
# exercise 関数
# 作り直す前の停止と再開を対にし、失敗時も今回の停止だけを復帰させる。
######################################################################################################################################################
def exercise(state, selected):
    from core.automation_runtime import command
    numbers = {'M08-01', 'M08-02'}.intersection(selected)
    if not numbers:
        return {}
    pending = state / 'minecraft-control.json'
    if pending.exists():
        raise SetupError('先に既存のゲーム保守を再開してください')
    if any(resource('deployment', name, 'minecraft')['spec'].get('replicas') != 1 for name in NAMES):
        raise SetupError('元から停止しているゲームを試験で起動しません')
    script = str(ROOT / 'platforms/setup/setup.sh')
    checks = {number: False for number in numbers}
    try:
        command(['bash', script, 'minecraft-stop'], timeout=1800)
        checks.update(probe(state, ['M08-01']))
    finally:
        if pending.exists():
            command(['bash', script, 'minecraft-start'], timeout=1800)
            checks.update(probe(state, ['M08-02']))
    return {number: checks[number] for number in numbers}


######################################################################################################################################################
# resources 関数
# 資源の保存記録と、整理後の二台のフォルダを読み直す。
######################################################################################################################################################
def resources(state, selected):
    result = {}
    if 'M09-01' in selected and (state / 'resource-baseline.json').exists():
        try:
            baseline = private_json(state / 'resource-baseline.json')
            run = baseline['run']
            if not re.fullmatch(RUN_PATTERN, run):
                raise SetupError('資源の保存記録が不正です')
            saved = private_json(state / 'operations' / run / 'resources-complete.json')
            names = {'minecraft-server1', 'minecraft-server2'}
            valid = saved.get('run') == run and saved.get('refresh') is False and set(saved.get('complete', [])) == names
            valid = valid and bool(re.fullmatch('[a-f0-9]{64}', baseline.get('authentication', '')))
            valid = valid and baseline.get('records') == saved.get('records') and set(baseline['records']) == {'resources-' + name for name in names}
            valid = valid and set(baseline.get('digests', {})) == names and baseline['digests'] == saved.get('digests')
            valid = valid and all(re.fullmatch('[a-f0-9]{64}', value) for value in baseline['digests'].values())
            result['M09-01'] = bool(valid and not (state / 'resources-pending.json').exists())
        except Exception:
            result['M09-01'] = False
    if 'M09-03' in selected:
        records = sorted((state / 'operations').glob('*/resource-cleanup-complete.json'))
        if records:
            try:
                for record in records:
                    saved = private_json(record)
                    run = saved['source_run']
                    if not re.fullmatch(RUN_PATTERN, run):
                        raise SetupError('資源の整理記録が不正です')
                    original = private_json(state / 'operations' / run / 'resources-complete.json')
                    if original.get('refresh') is not True or not original.get('backup') or set(original.get('complete', [])) != {'minecraft-server1', 'minecraft-server2'}:
                        raise SetupError('資源の更新が未完了です')
                    for server in ('minecraft-server1', 'minecraft-server2'):
                        for prefix in ('.resource-before-', '.resource-next-'):
                            kubectl('-n', 'minecraft', 'exec', 'deployment/' + server, '-c', server, '--', 'test', '!', '-e', '/data/world/dimensions/minecraft/' + prefix + run)
                result['M09-03'] = not (state / 'resource-cleanup-pending.json').exists()
            except Exception:
                result['M09-03'] = False
    return result


######################################################################################################################################################
# ordinary_world 関数
# 停止した二台の通常worldを読み、資源三種類と専用退避だけを除く。
######################################################################################################################################################
def ordinary_world(server):
    from game.minecraft import minecraft_resources as source
    from backup.backup_volumes import INVENTORY
    root = source.base(server).removesuffix('/world/dimensions/minecraft')
    excluded = ["./world/dimensions/minecraft/" + name for name in source.DIMENSIONS]
    excluded += ['./world/dimensions/minecraft/.resource-before-*', './world/dimensions/minecraft/.resource-next-*']
    expression = 'find . -xdev \\( ' + ' -o '.join("-path '" + name + "'" for name in excluded) + ' \\) -prune -o'
    script = INVENTORY.replace('cd /volume', 'cd ' + root).replace('find . -xdev', expression)
    value = source.shell(script).stdout.decode().strip()
    if not re.fullmatch('[a-f0-9]{64}', value):
        raise SetupError('通常worldの比較値が不正です')
    return value


######################################################################################################################################################
# refresh 関数
# 既存の資源復旧の停止区間で、入替直前と直後の通常worldを比較する。
######################################################################################################################################################
def refresh(settings, state, phase):
    from game.minecraft import minecraft_resources as source
    if phase != '作り直し前' or (state / 'resources-pending.json').exists():
        raise SetupError('新しい資源復旧の試験は作り直す前だけです。中断分を先に再開してください')
    original_reset, original_digest = source.reset_script, source.digest
    before, compared = {}, {}

    ##################################################################################################################################################
    # reset 関数
    # 復旧先を変えずに、停止後の通常worldを先に記録する。
    ##################################################################################################################################################
    def reset(server, run, expected, phase):
        if phase == 'prepare':
            before[server] = ordinary_world(server)
        return original_reset(server, run, expected, phase)

    ##################################################################################################################################################
    # digest 関数
    # 資源の一致と通常worldの不変を両方満たすまで再開させない。
    ##################################################################################################################################################
    def digest(server):
        value = original_digest(server)
        if server not in before:
            return value
        if ordinary_world(server) != before[server]:
            raise SetupError('通常worldが変わったため停止状態を保ちます')
        compared[server] = True
        return value

    # 本体は変更せず、この単一プロセスの試験中だけ観測点を差し込む。
    source.reset_script, source.digest = reset, digest
    try:
        source.run(settings, state, refresh=True)
        return set(compared) == set(source.SERVERS)
    finally:
        source.reset_script, source.digest = original_reset, original_digest
        unmount_store(settings)


######################################################################################################################################################
# resource_observation 関数
# 資源を戻す停止区間で通常worldの不変を記録し、運用の終了コードを変えない。
######################################################################################################################################################
def resource_observation(state, run, server, stage):
    path = state / 'confirmation-resource-auto.json'
    try:
        saved = private_json(path) if path.exists() else {}
        if saved.get('run') != run:
            saved = {'run': run, 'before': {}, 'results': {}}
        if stage == 'before':
            if server not in saved['before']:
                saved['before'][server] = ordinary_world(server)
        elif stage == 'after':
            saved['results'][server] = server in saved['before'] and saved['before'][server] == ordinary_world(server)
        else:
            raise SetupError('資源比較の時点が違います')
        private_write(path, json.dumps(saved))
    except Exception:
        try:
            private_write(path, json.dumps({'run': run, 'before': {}, 'results': {}, 'failed': True}))
        except Exception:
            pass
