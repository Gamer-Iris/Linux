######################################################################################################################################################
# ファイル   : minecraft_resources.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Capture existing resource dimensions and reset only after explicit confirmation."""
import json
import re

from game.minecraft import minecraft_initial as minecraft
from apps import kubectl
from core.automation_runtime import private_write
from backup.backup_cleanup import confirm
from backup.backup_operations import new_run; from backup.backup_operations import open_store; from backup.backup_operations import run_backup; from backup.backup_operations import verify_restore
from backup.backup_volumes import INVENTORY
from core.operations_runtime import Quiesce
from security.ssh_keys import SetupError; from security.ssh_keys import with_values




RESOURCE_INVENTORY = INVENTORY.replace('find . -xdev', 'find resource resource_nether resource_the_end -xdev')
DIMENSIONS = ('resource', 'resource_nether', 'resource_the_end')
SERVERS = ('minecraft-server1', 'minecraft-server2')


######################################################################################################################################################
# base 関数
# 許可されたPaper 2台だけに、world配下のdimension基点を返す。
# @param  server             : 対象サーバー名
# @return 値                  : 保守Pod内の検証済みパス
######################################################################################################################################################
def base(server):
    if server not in SERVERS:
        raise SetupError('資源更新の対象serverが違います')
    return minecraft.safe_path(server + '/world/dimensions/minecraft')


######################################################################################################################################################
# shell 関数
# Minecraft保守Podでスクリプトを標準入力から実行する。
# @param  script             : 実行するbash本文
# @return 値                  : kubectl実行結果
######################################################################################################################################################
def shell(script):
    return kubectl('-n', 'minecraft', 'exec', '-i', minecraft.POD, '--', 'bash', '-s', data=script.encode())


######################################################################################################################################################
# existing 関数
# 資源dimensionのパスとsymlink不在を確認し、3種類がそろっているか検査する。
# @param  server             : 対象Paper
# @return 値 : 全部あればTrue、全部なければFalse。一部だけ存在する場合は停止する
######################################################################################################################################################
def existing(server):
    script = with_values(
        r'''set -euo pipefail
[ "$(realpath -m "$BASE")" = "$BASE" ]
for name in resource resource_nether resource_the_end; do
    if [ -e "$BASE/$name" ]; then
        [ -d "$BASE/$name" ] && [ ! -L "$BASE/$name" ]
        [ -z "$(find "$BASE/$name" -type l -print -quit)" ]
        printf '%s\n' "$name"
    fi
done
''', BASE=base(server)
    )
    rows = shell(script).stdout.decode().splitlines()
    if rows and tuple(rows) != DIMENSIONS:
        raise SetupError('資源dimensionが3種類揃っていません。削除も作成もしません')
    return bool(rows)


######################################################################################################################################################
# digest 関数
# 固定の資源dimensionだけのメタデータと内容を集約して照合値を取得する。
# @param  server             : 対象Paper
# @return 値                  : SHA-256の文字列
######################################################################################################################################################
def digest(server):
    # 指定した三つのディメンションだけを対象とし、通常ワールドは含めない。
    script = RESOURCE_INVENTORY.replace('cd /volume', 'cd ' + base(server))
    value = shell(script).stdout.decode().strip()
    if not re.fullmatch(r'[a-f0-9]{64}', value):
        raise SetupError('資源dimensionの内容を確認できません')
    return value


######################################################################################################################################################
# reset_script 関数
# 基準を準備先へ展開し、元データを退避してから資源3種類を1つずつ入れ替える処理を作る。
# @param  server             : 対象Paper
# @param  run                : 保守世代
# @param  expected           : 基準の検証値
# @param  phase              : 展開、切替、切戻し
# @return 値 : 入替用スクリプト。展開済み印と改名状態で中断後の再開を可能にする
######################################################################################################################################################
def reset_script(server, run, expected, phase):
    if not re.fullmatch('[a-f0-9]{64}', expected) or phase not in ('prepare', 'switch', 'rollback'):
        raise SetupError('資源の基準または更新段階が不正です')
    if not re.fullmatch(r'\d{8}T\d{6}Z-[a-f0-9]{8}', run):
        raise SetupError('資源更新の識別子が違います')
    return with_values(
        r'''set -euo pipefail
umask 077
[ "$(realpath -m "$BASE")" = "$BASE" ]
next="$BASE/.resource-next-$RUN"
before="$BASE/.resource-before-$RUN"
for path in "$next" "$before"; do
    [ "$(realpath -m "$path")" = "$path" ] && [ ! -L "$path" ]
done
mkdir -p -- "$next" "$before"
[ -z "$(find "$next" "$before" -type l -print -quit)" ]
rollback() {
    trap - EXIT HUP INT TERM
    for name in resource resource_nether resource_the_end; do
        if [ -d "$before/$name" ]; then
            if [ -e "$BASE/$name" ]; then
                [ ! -e "$next/$name" ] && [ ! -L "$BASE/$name" ] || exit 25
                command mv -- "$BASE/$name" "$next/$name"
            fi
            command mv -- "$before/$name" "$BASE/$name"
        fi
    done
}
if [ "$PHASE" != switch ]; then
    rollback
    if [ "$PHASE" = rollback ]; then exit 0; fi
    if [ ! -f "$next/.extracted" ]; then
        tar --numeric-owner --acls --xattrs -xpf - -C "$next"
        [ -z "$(find "$next" -type l -print -quit)" ]
        touch "$next/.extracted"
    else
        cat >/dev/null
    fi
fi
[ -f "$next/.extracted" ]
for name in resource resource_nether resource_the_end; do
    [ -d "$BASE/$name" ] && [ ! -L "$BASE/$name" ] && [ -d "$next/$name" ] && [ ! -e "$before/$name" ] || exit 26
done
[ "$(INVENTORY)" = "$EXPECTED" ]
if [ "$PHASE" = prepare ]; then exit 0; fi
trap rollback EXIT
trap 'exit 27' HUP INT TERM
for name in resource resource_nether resource_the_end; do
    mv -- "$BASE/$name" "$before/$name"
    mv -- "$next/$name" "$BASE/$name"
    [ -d "$BASE/$name" ] && [ ! -L "$BASE/$name" ] || exit 28
done
trap - EXIT HUP INT TERM
'''.replace('INVENTORY', RESOURCE_INVENTORY.replace('cd /volume', 'cd "$next"')), BASE=base(server), RUN=run, EXPECTED=expected, PHASE=phase
    )


######################################################################################################################################################
# run 関数
# 現在の資源dimensionを基準として外部へ保存するか、対話確認と全退避後に保存済み基準へ戻す。
# @param  settings           : 運用設定
# @param  state              : 記録先
# @param  refresh            : 基準への入替を行うか
# @return なし
# @note   停止中に内容を照合し、成功後だけMinecraftと同期を戻す。
######################################################################################################################################################
def run(settings, state, *, refresh=False):
    marker = state / 'resource-baseline.json'
    if not refresh and marker.exists() and not (state / 'resources-pending.json').exists():
        return
    if refresh and not marker.exists():
        raise SetupError('資源dimensionの基準がありません。作成規則を確認してからresource-baselineを実行してください')
    pending = state / 'resources-pending.json'
    if pending.exists():
        plan = json.loads(pending.read_text())
        if plan['refresh'] != refresh:
            raise SetupError('中断した資源処理と同じ手順で再開してください')
    else:
        if refresh:
            confirm('server1・2の資源dimension 3種類を保存した基準へ戻します。変更前の状態を外部へ退避し、元のdimensionは専用の退避フォルダへ移します。通常のworldは変更しません。', 'RESET RESOURCE WORLDS')
        plan = {'run': new_run(), 'refresh': refresh, 'complete': []}
        private_write(pending, json.dumps(plan))
    if refresh and not plan.get('backup'):
        plan['backup'] = run_backup(settings, state, full=True)
        private_write(pending, json.dumps(plan))
    work = state / 'operations' / plan['run']
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    quiet = Quiesce(settings, work, plan['run'], 'resources')
    if not refresh and plan.get('prepared') and not plan.get('resuming') and not marker.exists():
        plan.update(generation=new_run(), complete=[], digests={}, records={})
        private_write(pending, json.dumps(plan))
    generation = plan.get('generation', plan['run'])
    if not re.fullmatch(r'\d{8}T\d{6}Z-[a-f0-9]{8}', generation):
        raise SetupError('資源の退避世代が不正です')
    completed = state / 'operations' / generation / 'resources-complete.json'
    location = '各serverのworld/dimensions/minecraft/.resource-before-' + plan['run']
    if plan.get('resuming') or (work / 'resumed').exists():
        if set(plan['complete']) != set(SERVERS) or plan.get('switching') or not marker.is_file():
            raise SetupError('再開前の記録が一致しません。資源は変更しません。旧版の保存先は ' + location)
        if not (work / 'resumed').exists():
            quiet.acquire()
            quiet.resume(checks=minecraft.verify_runtime)
        else:
            minecraft.verify_runtime()
        private_write(completed, json.dumps(dict(plan, run=generation)))
        pending.unlink()
        return
    quiet.acquire()
    minecraft.verify_volumes(state / 'minecraft')
    minecraft.stop()
    minecraft.maintenance_pod()
    present = [True, True] if refresh and plan.get('prepared') else [existing(server) for server in SERVERS]
    if not all(present):
        raise SetupError('両serverに資源dimensionが揃っていません')
    plan['prepared'] = True
    private_write(pending, json.dumps(plan))
    store = open_store(settings, state)
    baseline = json.loads(marker.read_text()) if marker.exists() else {'run': generation, 'digests': {}}
    from backup.degraded import signature
    import hmac
    if marker.exists():
        if (
            not hmac.compare_digest(baseline.get('authentication', ''), signature(store, baseline))
            or not refresh and baseline['run'] != generation
            or baseline['uid'] != store.folder.name or set(baseline['digests']) != set(SERVERS)
            or set(baseline['records']) != {'resources-' + name for name in SERVERS}
        ):
            raise SetupError('資源の世代と基準を認証できません')
    if refresh:
        from confirmation.game.confirmation_game_operations import resource_observation
        store.verified_run = baseline['run']
        store.verified_records = baseline['records']
        if 'original' not in plan:
            if plan['complete']:
                raise SetupError('入替前の検証値がありません。停止を保ちます。旧版は ' + location)
            plan['original'] = {server: digest(server) for server in SERVERS}
            private_write(pending, json.dumps(plan))
        else:
            try:
                interrupted = plan.pop('switching', None)
                if interrupted:
                    shell(reset_script(interrupted, plan['run'], baseline['digests'][interrupted], 'rollback'))
                plan['complete'] = []
                for server in SERVERS:
                    current = digest(server)
                    if current == plan['original'][server]:
                        continue
                    if current != baseline['digests'][server]:
                        raise ValueError('digest')
                    plan['complete'].append(server)
            except Exception as error:
                raise SetupError('資源の検証値が不明です。停止を保ちます。旧版は ' + location) from error
            private_write(pending, json.dumps(plan))
        for server in SERVERS:
            if server in plan['complete']:
                continue
            resource_observation(state, plan['run'], server, 'before')
            script = reset_script(server, plan['run'], baseline['digests'][server], 'prepare')
            store.restore(
                baseline['run'], 'resources-' + server,
                ['kubectl', '-n', 'minecraft', 'exec', '-i', minecraft.POD, '--', 'bash', '-c', script]
            )
    for server in SERVERS:
        if server in plan['complete']:
            continue
        if refresh:
            expected = baseline['digests'][server]
            plan['switching'] = server
            private_write(pending, json.dumps(plan))
            try:
                shell(reset_script(server, plan['run'], expected, 'switch'))
                if digest(server) != expected:
                    raise SetupError('更新した資源dimensionが基準と一致しません。停止状態を保ちます')
            except (Exception, KeyboardInterrupt):
                for target in [server, *reversed(plan['complete'])]:
                    plan['switching'] = target
                    private_write(pending, json.dumps(plan))
                    shell(reset_script(target, plan['run'], baseline['digests'][target], 'rollback'))
                    plan.pop('switching')
                    if target in plan['complete']:
                        plan['complete'].remove(target)
                    private_write(pending, json.dumps(plan))
                raise
            plan.pop('switching')
            resource_observation(state, plan['run'], server, 'after')
        else:
            before = digest(server)
            record = store.export(
                generation, 'resources-' + server,
                ['kubectl', '-n', 'minecraft', 'exec', minecraft.POD, '--', 'tar', '--numeric-owner', '--acls', '--xattrs', '-cpf', '-', '-C', base(server), *DIMENSIONS]
            )
            if digest(server) != before:
                raise SetupError('退避中に資源dimensionが変わりました')
            if store.written.get((generation, 'resources-' + server)) != record:
                raise SetupError('今回取得した資源の退避記録を確認できません')
            plan.setdefault('records', {})['resources-' + server] = record
            plan.setdefault('digests', {})[server] = before
        plan['complete'].append(server)
        private_write(pending, json.dumps(plan))
    if not refresh and not marker.exists():
        baseline.update(digests=plan['digests'], records=plan['records'], uid=store.folder.name)
        baseline['authentication'] = signature(store, baseline)
        store.export(generation, 'resource-catalogue', ['cat'], data=json.dumps(baseline).encode())
        private_write(marker, json.dumps(baseline))
    minecraft.maintenance_pod()
    kubectl('-n', 'minecraft', 'delete', 'pod', minecraft.POD, '--wait=true')
    plan['resuming'] = True
    private_write(pending, json.dumps(plan))
    quiet.resume(checks=minecraft.verify_runtime)
    private_write(completed, json.dumps(dict(plan, run=generation)))
    pending.unlink()
    print('資源dimensionの処理とMinecraftの復帰確認が完了しました', flush=True)


######################################################################################################################################################
# cleanup_script 関数
# 指定世代の退避・準備フォルダだけを検査し、未知の内容がなければ削除する処理を作る。
# @param  server             : 対象Paper
# @param  source_run         : 整理する資源更新の世代
# @return 値                  : symlink・領域外・未知ファイルを拒否する削除スクリプト
######################################################################################################################################################
def cleanup_script(server, source_run):
    if not re.fullmatch(r'\d{8}T\d{6}Z-[a-f0-9]{8}', source_run):
        raise SetupError('整理する資源更新の識別子が違います')
    return with_values(
        r'''set -euo pipefail
[ "$(realpath -m "$BASE")" = "$BASE" ]
for prefix in .resource-before- .resource-next-; do
    target="$BASE/$prefix$RUN"
    [ "$(realpath -m "$target")" = "$target" ] && [ ! -L "$target" ]
    if [ -e "$target" ]; then
        [ -d "$target" ]
        [ -z "$(find "$target" -type l -print -quit)" ]
        for item in "$target"/* "$target"/.[!.]*; do
            [ -e "$item" ] || continue
            case "$(basename "$item")" in resource|resource_nether|resource_the_end|.extracted) ;; *) exit 24;; esac
        done
    fi
done
for prefix in .resource-before- .resource-next-; do
    rm --one-file-system -rf -- "$BASE/$prefix$RUN"
done
''', BASE=base(server), RUN=source_run
    )


######################################################################################################################################################
# cleanup 関数
# 完了済み資源更新の退避を、全バックアップの復元検査と対話確認後に整理する。
# @param  settings           : 運用設定
# @param  state              : 記録先
# @param  source_run         : 整理する更新世代
# @return なし
# @note   保守停止と復帰を記録し、別世代の中断記録では再開しない。
######################################################################################################################################################
def cleanup(settings, state, source_run):
    if not re.fullmatch(r'\d{8}T\d{6}Z-[a-f0-9]{8}', source_run or ''):
        raise SetupError('整理する資源更新を--runで指定してください')
    original = state / 'operations' / source_run / 'resources-complete.json'
    if not original.is_file():
        raise SetupError('完了した資源更新の記録がありません')
    source = json.loads(original.read_text())
    if not source.get('refresh') or set(source.get('complete', [])) != set(SERVERS) or not source.get('backup'):
        raise SetupError('全退避と資源更新の完了を確認できません')
    pending = state / 'resource-cleanup-pending.json'
    if pending.exists():
        plan = json.loads(pending.read_text())
        if plan['source_run'] != source_run:
            raise SetupError('整理途中の資源更新と指定が違います')
    else:
        # 保持中のディメンションを消す前に初期化前のデータを確認する。
        verify_restore(settings, state, source['backup'])
        confirm('資源更新 ' + source_run + ' のserver1・2の入れ替え前のdimensionと作業用フォルダを削除します。更新前の全バックアップは復元確認済みです。', 'DELETE RESOURCE BACKUPS ' + source_run)
        plan = {'run': new_run(), 'source_run': source_run}
        private_write(pending, json.dumps(plan))
    work = state / 'operations' / plan['run']
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    quiet = Quiesce(settings, work, plan['run'], 'resources')
    quiet.acquire()
    minecraft.verify_volumes(state / 'minecraft')
    minecraft.stop()
    minecraft.maintenance_pod()
    for server in SERVERS:
        shell(cleanup_script(server, source_run))
    minecraft.maintenance_pod()
    kubectl('-n', 'minecraft', 'delete', 'pod', minecraft.POD, '--wait=true')
    quiet.resume(checks=minecraft.verify_runtime)
    private_write(work / 'resource-cleanup-complete.json', json.dumps(plan))
    pending.unlink()
    print('指定した資源更新のローカル退避だけを整理しました', flush=True)
