######################################################################################################################################################
# ファイル   : restore_applications.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Restore the existing application PVCs after rehearsal, backup and confirmation."""
import hashlib
import json
import re

import yaml
from maintenance.optional_services import enabled, services
import apps
from backup import backup_volumes as volumes
from security import credential_apps
from game.minecraft import minecraft_initial as minecraft
from security.application_secrets import apply as apply_secrets
from core.automation_runtime import private_write; from core.automation_runtime import configure_diagnostics
from backup.backup_cleanup import confirm
from backup.backup_operations import new_run; from backup.backup_operations import open_store; from backup.backup_operations import run_backup; from backup.backup_operations import verify_restore
from backup.backup_store import RUN_PATTERN; from backup.backup_store import recovered_store
from security.credentials import changes
from core.operations_runtime import DATABASE; from core.operations_runtime import Quiesce
from security.ssh_keys import SetupError


######################################################################################################################################################
# mount_volume 関数
# 毎回、復元先の所有と他の書込み元がないことを確認する。
######################################################################################################################################################
def mount_volume(item, run, *, owner=None):
    volumes.check_identity(item)
    namespace = item['namespace']
    users = apps.resource('pods', namespace=namespace)['items']
    if any(pod['metadata']['name'] != volumes.POD and any(v.get('persistentVolumeClaim', {}).get('claimName') == item['name'] for v in pod['spec'].get('volumes', [])) for pod in users):
        raise SetupError('本番復元先のPVCを利用中のPodがあります')
    volumes.pod(namespace, item['name'], run, writable=True, approved_item=item, owner=owner)
    if not re.fullmatch(RUN_PATTERN, run):
        raise SetupError('復元作業の識別子が不正です')
    return '.linux-restore-' + run


VOLUME = '''set -euo pipefail
mountpoint -q /volume
[ ! -L /volume ]
cd /volume
umask 077
stage=STAGE_PATH
[ ! -L "$stage" ]
'''
PREPARE = '''
if [ -d "$stage" ] && [ ! -e "$stage/owned" ]; then
    rmdir "$stage"
fi
if [ -d "$stage" ]; then
    test -f "$stage/owned" && test ! -L "$stage/owned" || exit 1
    test ! -e "$stage/old" && test ! -L "$stage/old" || exit 1
    rm -rf -- "$stage/new"
else
    mkdir -- "$stage"
    touch "$stage/owned"
fi
free=$(df -B1 --output=avail . | tail -1)
(( free >= REQUIRED_BYTES ))
mkdir "$stage/new"
tar --numeric-owner --acls --xattrs -xpf - -C "$stage/new"
[ ! -e "$stage/new/$stage" ] && [ ! -L "$stage/new/$stage" ] || exit 1
sync -f .
'''
PROMOTE = '''
test -f "$stage/owned"
test ! -L "$stage/new"
test ! -L "$stage/old"
mkdir -p "$stage/old"
shopt -s dotglob nullglob
if [ ! -f "$stage/saved" ]; then
    for file in ./*; do
        if [ "$file" = "./$stage" ]; then continue; fi
        mv -nT -- "$file" "$stage/old/${file##*/}"
        test ! -e "$file" && test ! -L "$file" || exit 1
    done
    sync -f .
    touch "$stage/saved"
    sync -f .
fi
for file in "$stage/new"/*; do
    mv -nT -- "$file" "./${file##*/}"
    test ! -e "$file" && test ! -L "$file" || exit 1
done
tar --numeric-owner --acls --xattrs --no-recursion -cpf - -C "$stage/new" . | tar --numeric-owner --acls --xattrs -xpf -
sync -f .
'''
DISCARD = '''
if [ -d "$stage" ]; then
    if [ -f "$stage/saved" ]; then
        rm -rf -- "$stage/old" "$stage/new"
        rm -f -- "$stage/owned" "$stage/saved"
    fi
    rmdir "$stage"
fi
sync -f .
'''


######################################################################################################################################################
# restore_volume 関数
# 現用の内容を移動する前に専用フォルダで展開と検算を完了する。
######################################################################################################################################################
def restore_volume(store, source_run, run, item, *, owner=None):
    stage = mount_volume(item, run, owner=owner)
    namespace = item['namespace']
    record = store.verified_records[item['key']]
    size = max(item.get('source_bytes', 0), record['plaintext_bytes']) * 12 // 10 + 1024**2
    script = (VOLUME + PREPARE).replace('STAGE_PATH', stage).replace('REQUIRED_BYTES', str(size))
    store.restore(source_run, item['key'], ['kubectl', '-n', namespace, 'exec', '-i', volumes.POD, '--', 'bash', '-ec', script])
    inventory = volumes.INVENTORY.replace('cd /volume', 'cd /volume/' + stage + '/new')
    if volumes.content_digest(namespace, inventory) != item['content_sha256']:
        raise SetupError('展開結果が一致しません。元データを保持します')
    volumes.release(namespace, run, owner=owner)


######################################################################################################################################################
# switch_volume 関数
# 同じPVCで移動を再開し、全対象の切替確認後に元の内容を回収する。
######################################################################################################################################################
def switch_volume(item, run, discard, *, owner=None):
    stage = mount_volume(item, run, owner=owner)
    namespace = item['namespace']
    inventory = volumes.INVENTORY.replace('find . -xdev', 'find . -xdev -path ./' + stage + ' -prune -o')
    command = ['-n', namespace, 'exec', volumes.POD, '--', 'bash', '-ec']
    if not discard:
        apps.kubectl(*command, (VOLUME + PROMOTE).replace('STAGE_PATH', stage))
    if volumes.content_digest(namespace, inventory) != item['content_sha256']:
        raise SetupError('切替後の内容が一致しません。停止を保ちます')
    if discard:
        apps.kubectl(*command, (VOLUME + DISCARD).replace('STAGE_PATH', stage))
    volumes.release(namespace, run, owner=owner)


######################################################################################################################################################
# compare_game 関数
# ゲームと現用DBの対応を確認し、行数と検体の変化を知らせる。
######################################################################################################################################################
def compare_game(settings, source):
    from game.minecraft.minecraft_backup import database_summary
    volumes.check_identity(source['database'])
    actual = database_summary(settings)
    saved = source['comparison']
    if actual['identity'] != saved['identity']:
        raise SetupError('DB構造、権限またはゲーム設定と版が退避時と違います。切り替えません')
    rows = '一致' if actual['rows'] == saved['rows'] else '差あり'
    samples = '一致' if actual['samples'] == saved['samples'] else '差あり'
    print(f'現用DBを維持します。構造と権限は一致。行数は{rows}、検体は{samples}', flush=True)
    return actual


######################################################################################################################################################
# restore 関数
# 事前の隔離復元検査と対話確認、現在状態の退避を済ませてからアプリデータを戻す。
# @param  settings           : 現在の設定
# @param  state              : 記録先
# @param  source_run         : 認証済みの全退避、日次、縮退またはゲームの世代
# @param  source_uid         : 全損復旧で指定する旧クラスタUID
# @return なし
# @note   再開時は世代・設定・PVCの一致を必須にし、現在の認証で検査後に公開を戻す。
######################################################################################################################################################
def restore(settings, state, source_run, source_uid=None):
    if not re.fullmatch(RUN_PATTERN, source_run or ''):
        raise SetupError('復元する世代を--runで指定してください')
    store = recovered_store(settings, state, source_uid) if source_uid else open_store(settings, state)
    from backup.degraded import source_plan
    uid = (state / 'cluster-uid').read_text().strip()
    from game.minecraft import minecraft_backup
    if source_uid:
        source = source_plan(store, source_run, source_uid)
    else:
        store, source = minecraft_backup.source(store, source_run, uid)
    game = isinstance(store, minecraft_backup.GameStore)
    if (not source_uid and store.degraded) or not source.get('backup_complete') or source['cluster_uid'] != (source_uid or uid):
        raise SetupError('指定した環境の復元可能な完了世代ではありません')
    from confirmation.run import confirmation_capture as capture
    item_id = 'R04-04' if store.degraded else 'R04-03'
    ticket = capture.start(settings, state, item_id, source_run) if source_uid and (store.degraded or source['full']) else None
    if ticket:
        from backup.degraded import snapshot
        before = capture.observe(snapshot, store.folder)
    old = settings if game else yaml.safe_load(store.read(source_run, 'settings'))
    configure_diagnostics({'before': old, 'after': settings}, state / 'logs')
    # 認証情報だけは差異を許し、構成を変える場合は対応関係の確認を求める。
    if source_uid:
        compatible_rebuild(old, settings)
    else:
        changes(old, settings)
    targets = [dict(item) for item in source['volumes'] if (item['namespace'], item['name']) != ('navidrome', 'navidrome-music-pvc')]
    if source_uid:
        targets = map_targets(targets, volumes.inventory(settings))
    for item in targets:
        volumes.check_identity(item)
    evidence_hash = hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()
    pending = state / 'restore-pending.json'
    expected = hashlib.sha256(apps.SETTINGS.read_bytes()).hexdigest()
    partial = not source_uid and not source['full']
    if partial:
        evidence = state / 'apps-verified.json'
        mark = json.loads(evidence.read_text()) if evidence.is_file() else {}
        if mark.get('source_hash') != evidence_hash or mark.get('run') != source_run or mark.get('source_uid') != uid:
            if pending.exists():
                raise SetupError('承認した隔離検査の記録が違います')
            verify_source_apps(settings, state, store, source_run, source, old, current=True)
            mark = json.loads(evidence.read_text())
        if game:
            for target in targets:
                target['content_sha256'] = mark['digests'][target['key']]
    if pending.exists():
        plan = json.loads(pending.read_text())
        if plan.get('source_hash') != evidence_hash:
            raise SetupError('承認した復元元の目録が変わりました')
        if plan['source_run'] != source_run or plan.get('source_uid') != source_uid or plan['settings_sha256'] != expected or plan['targets'] != targets:
            raise SetupError('中断した復元と指定の世代・設定・PVCが違います')
    else:
        evidence = state / 'restore-verified.json'
        if source_uid:
            verify_source_apps(settings, state, store, source_run, source, old)
        elif not partial:
            if not evidence.exists() or json.loads(evidence.read_text()).get('source_hash') != evidence_hash:
                verify_restore(settings, state, source_run)
            verified = json.loads(evidence.read_text())
            if verified['run'] != source_run or verified.get('source_hash') != evidence_hash:
                raise SetupError('検査中に復元元の目録が変わりました')
        print('復元元', source_uid or uid, source_run, '目録SHA256', evidence_hash, flush=True)
        print('復元対象: ' + ', '.join(item['namespace'] + '/' + item['name'] for item in targets), flush=True)
        comparison = None
        if game:
            comparison = compare_game(settings, source)
        elif not source['full']:
            print('同じ世代のDBとPVCを復元します。隔離先でDBの構造・行数・権限を確認済みです', flush=True)
        if not source['full']:
            print('世代とゲームの状態がDBと整合する場合だけ承認してください。不明なら中止してください', flush=True)
        confirm('上記PVCの現在の内容を外部へ退避し、全対象の検算後に指定世代へ切り替えます。NASの音楽共有、VM、etcdは変更しません。', 'RESTORE APPLICATION DATA')
        from core.operations_runtime import operation_origin
        plan = {'run': new_run(), 'source_hash': evidence_hash, 'origin': operation_origin(settings), 'source_run': source_run, 'source_uid': source_uid, 'settings_sha256': expected, 'targets': targets, 'complete': []}
        if game:
            plan['comparison'] = comparison
        private_write(pending, json.dumps(plan))

    ##################################################################################################################################################
    # save 関数
    # 復元済みPVCと段階の進捗を、所有者限定の中断記録へ保存する。
    # @return なし
    ##################################################################################################################################################
    def save():
        private_write(pending, json.dumps(plan))
    if not plan.get('backup'):
        plan['backup'] = run_backup(settings, state, full=True)
        save()
    work = state / 'operations' / plan['run']
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    quiet = Quiesce(settings, work, plan['run'], 'restore')
    quiet.acquire()
    if not plan.get('configured'):
        quiet.stop(database=not game)
        for item in targets:
            if item['key'] not in plan['complete']:
                restore_volume(store, source_run, plan['run'], item, owner=quiet)
                plan.setdefault('verified_volumes', {})[item['key']] = item.get('content_sha256')
                plan['complete'].append(item['key'])
                save()
        if game and not plan.get('switched'):
            comparison = compare_game(settings, source)
            if comparison != plan['comparison']:
                confirm('承認後にDBが変わりました。退避世代 ' + source_run + ' との整合を再確認してください', 'RESTORE APPLICATION DATA')
                plan['comparison'] = comparison
                save()
        for action in ('switched', 'collected'):
            done = plan.setdefault(action, [])
            for item in targets:
                if item['key'] not in done:
                    switch_volume(item, plan['run'], action == 'collected', owner=quiet)
                    done.append(item['key'])
                    save()
        if not game:
            apply_secrets(old)
            minecraft.verify_volumes(state / 'minecraft')
            minecraft.maintenance_pod(owner=quiet)
            minecraft.configure_plugins(settings)
            minecraft.maintenance_pod(owner=quiet)
            quiet.release_work_pod()
        plan['configured'] = True
        save()

    ##################################################################################################################################################
    # database_ready 関数
    # DB復帰直後に必要な論理データと現在の認証を反映し、Secret更新後の再起動を確認する。
    # @return なし
    # @note   完了した段階は中断記録で再実行を省く。
    ##################################################################################################################################################
    def database_ready():
        if not plan.get('database_ready'):
            restore_logical_database(store, source_run, old, source['database'])
            if not source_uid or ticket:
                from backup import backup_database
                try:
                    measured = backup_database.catalogue(old)
                    plan['database_comparison'] = {
                        'structure': measured == source['database']['catalogue'],
                        'samples': backup_database.sample_digests(measured) == source['database'].get('samples')
                    }
                except Exception:
                    plan['database_comparison'] = {}
            credential_apps.database(old, settings)
            apply_secrets(settings)
            apps.kubectl('-n', 'mariadb-phpmyadmin', 'rollout', 'restart', 'deployment/' + DATABASE)
            apps.kubectl('-n', 'mariadb-phpmyadmin', 'rollout', 'status', 'deployment/' + DATABASE, '--timeout=900s')
            plan['database_ready'] = True
            save()

    ##################################################################################################################################################
    # check 関数
    # 現在のアプリ管理者認証へそろえ、アプリとMinecraftの稼働を公開復帰前に確認する。
    # @return なし
    # @note   どれか失敗すれば公開を戻さない。
    ##################################################################################################################################################
    def check():
        plan['verified_apps'] = []
        for name in services(settings, ('navidrome', 'grafana')):
            getattr(credential_apps, name)(old, settings)
            getattr(apps, name)(settings, verify_only=True)
            plan['verified_apps'].append(name)
        apps.homepage(settings, verify_only=True)
        minecraft.verify_runtime()
        plan['verified_apps'].extend(('homepage', 'minecraft'))
    if game:
        quiet.resume(checks=minecraft.verify_runtime)
        plan['verified_apps'] = ['minecraft']
    else:
        quiet.resume(checks=check, after_database=database_ready)
    if not source_uid and not game:
        from confirmation.recovery.confirmation_operations import resumption
        plan['resumption'] = resumption(state, old, settings)
    private_write(work / 'restore-complete.json', json.dumps(plan))
    pending.unlink()
    if ticket:
        capture.observe(rebuilt, settings, state, ticket, store, plan, old, before)
    print('アプリの復元と現在の設定での認証・稼働確認が完了しました', flush=True)


######################################################################################################################################################
# rebuilt 関数
# 作り直し後に新旧の環境と照合済みの退避世代を結ぶ。
######################################################################################################################################################
def rebuilt(settings, state, ticket, store, plan, old, before=None):
    from confirmation.recovery.confirmation_operations import resumption
    from confirmation.run import confirmation_capture as capture
    source = json.loads((state / 'rebuild-restore-verified.json').read_text())
    if source['source_hash'] != plan['source_hash'] or source['source_uid'] != plan['source_uid'] or source['run'] != store.verified_run:
        raise ValueError('復元前の照合記録が異なります')
    current = {(item['namespace'], item['name']): item for item in volumes.inventory(settings)}
    keys = [item['key'] for item in plan['targets']]
    replaced = []
    for item in plan['targets']:
        observed = current.get((item['namespace'], item['name']), {})
        if any(item[key] != observed.get(key) for key in ('uid', 'pv_uid', 'handle')):
            replaced.append(item['key'])
    comparisons = plan.get('database_comparison', {})
    verified = [row['key'] for row in plan['targets'] if row.get('content_sha256') and plan['verified_volumes'].get(row['key']) == row['content_sha256']]
    facts = dict(
        old_uid=source['source_uid'], new_uid=(state / 'cluster-uid').read_text().strip(),
        source=plan['source_run'], verified_source=store.verified_run, claims=keys, verified_claims=verified,
        replaced=replaced, missing=sorted(set(keys) - set(plan['complete'])), backup=bool(plan.get('backup')),
        pvc_differences=sorted(set(keys) ^ set(verified)), residual=len(set(plan['switched']) - set(plan['collected'])),
        db_differences=[key for key in ('structure', 'samples') if comparisons.get(key) is False] or ([] if all(comparisons.get(key) is True for key in ('structure', 'samples')) else None)
    )
    from backup.degraded import snapshot, source_plan
    after = capture.observe(snapshot, store.folder)
    if before is not None and after is not None:
        facts['foreign_deletes'] = len(before[1] - after[1])
    try:
        from copy import copy
        current_source = source_plan(copy(store), plan['source_run'], plan['source_uid'])
        facts['original_changes'] = int(hashlib.sha256(json.dumps(current_source, sort_keys=True).encode()).hexdigest() != source['source_hash'])
    except SetupError as error:
        if isinstance(error.__cause__, (ValueError, KeyError, TypeError)) or '一致しません' in str(error):
            facts['original_changes'] = 1
    except (OSError, ValueError):
        pass
    nodes = capture.observe(apps.resource, 'nodes')
    if isinstance(nodes, dict) and 'items' in nodes:
        facts['ready'] = sum(any(c['type'] == 'Ready' and c['status'] == 'True' for c in node['status']['conditions']) for node in nodes['items'])
    checks = capture.observe(resumption, state, old, settings) or {}
    required = services(settings, ('grafana', 'navidrome', 'database'))
    if all(name in checks for name in required):
        values = [checks[name] for name in required]
        facts['current_auth'] = False if False in values else None if None in values else all(values)
    if all(name in checks for name in ('game', 'git', 'argo', 'tunnel', 'permit')):
        facts['public'] = sum(checks[name] is not True for name in ('game', 'git', 'argo', 'tunnel', 'permit'))
    if facts.get('current_auth'):
        from confirmation.configuration.confirmation_credentials import accounts, application, database
        previous, current = accounts(old), accounts(settings)
        if all(previous[name][1] != current[name][1] for name in current) and old['databases']['root_password'] != settings['databases']['root_password']:
            accepted = [capture.observe(database, old['databases']['root_password'], 'root')]
            accepted.extend(capture.observe(application, name, *previous[name]) for name in current)
            facts['old_auth'] = True if True in accepted else None if None in accepted else False
    capture.finish(settings, state, ticket, facts)


######################################################################################################################################################
# compatible_rebuild 関数
# 新クラスタへの復旧でも変えてはならないDB名・ユーザー・公開名・Minecraft権限を照合する。
# @param  old                : 復元世代の設定
# @param  settings           : 新クラスタの設定
# @return なし
# @note   アプリ識別設定の差はSetupError。
######################################################################################################################################################
def compatible_rebuild(old, settings):
    # アプリの識別子とスキーマは固定し、再構築時はサーバーのアドレスと新しいクラスターUIDの変更を許す。
    # 古いetcd、VM、ホストの状態は復元しない。
    paths = [('databases', 'oss')]
    paths += [('databases', 'database' + str(i), key) for i in range(1, 4) for key in ('username', 'databasename')]
    if enabled(old)['smb'] or enabled(settings)['smb']:
        paths.append(('applications', 'navidrome', 'admin_user'))
    paths += [('applications', 'minecraft', key) for key in ('operators', 'whitelist')]
    paths += [('cloudflare',)]

    ##################################################################################################################################################
    # value 関数
    # 指定パスの入れ子設定を取り出し、途中に項目がなければNoneを返す。
    # @param  tree               : 設定辞書
    # @param  path               : 辿る項目名の列
    # @return 値                  : 見つかった値またはNone
    ##################################################################################################################################################
    def value(tree, path):
        for name in path:
            tree = tree.get(name) if isinstance(tree, dict) else None
        return tree
    # Cloudflareには現在の認証情報を使う。
    # 提供元の移行を別途確認するまでは、アプリのドメインURLの一致を求める。
    for path in paths[:-1]:
        if value(old, path) != value(settings, path):
            raise SetupError('全損復旧で変更できないアプリの識別設定: ' + '.'.join(path))
    old_cf, new_cf = old.get('cloudflare', {}), settings.get('cloudflare', {})
    for key in ('hostnames', 'public_hostnames'):
        if old_cf.get(key) != new_cf.get(key):
            raise SetupError('全損復旧と公開先の変更は同時に行えません: cloudflare.' + key)


######################################################################################################################################################
# map_targets 関数
# 旧世代と新クラスタのPVC名を一対一で照合し、十分な容量を持つ新UIDとhandleへ対応付ける。
# @param  source             : 旧世代のPVC記録
# @param  current            : 現在のPVC一覧
# @return 値                  : 復元内容を維持し、操作対象の識別子だけを新しくした一覧
######################################################################################################################################################
def map_targets(source, current):
    keys = lambda items: [(item['namespace'], item['name']) for item in items]
    if len(set(keys(source))) != len(source) or len(set(keys(current))) != len(current) or set(keys(source)) != set(keys(current)):
        raise SetupError('旧世代と新クラスタのnamespace/PVC名が一対一で対応しません')
    targets = {(item['namespace'], item['name']): item for item in current}
    from backup.backup_virtual_machines import quantity_bytes
    result = []
    for item in source:
        target = targets[(item['namespace'], item['name'])]
        if quantity_bytes(target['size']) < quantity_bytes(item['size']):
            raise SetupError('復旧先PVCの容量が旧世代より小さいため停止しました')
        result.append(dict(item, **{key: target[key] for key in ('uid', 'pv_uid', 'handle', 'storage_class')}))
    return result


######################################################################################################################################################
# verify_source_apps 関数
# 対象のPVCと退避に含むDBを隔離先に展開して本番切替前に確認する。
# @param  settings           : 新クラスタ設定
# @param  state              : 記録先
# @param  store              : 旧保存先
# @param  run                : 旧世代
# @param  source             : 台帳
# @param  old                : 旧設定
# @param  current            : 現環境の日次とゲームの検査記録を分ける指定
# @return なし
# @note   容量を先に検査し、成功した世代と旧UIDを記録する。
######################################################################################################################################################
def verify_source_apps(settings, state, store, run, source, old, *, current=False):
    from backup.backup_operations import isolated_namespace
    from backup.backup_virtual_machines import capacity
    from core.operations_runtime import Remote
    from backup import backup_database
    capacity(settings, Remote(settings), source, vms=False)
    # Namespaceには新しいクラスターのものを使う。
    # 通常の確認手順で試験用PVCを削除できるよう、移行元UIDを手元の記録に残す。
    namespace = isolated_namespace(run, (state / 'cluster-uid').read_text().strip())
    from game.minecraft.minecraft_backup import GameStore
    game = isinstance(store, GameStore)
    evidence = state / ('apps-verified.json' if current else 'rebuild-restore-verified.json')
    mark = {'source_uid': source['cluster_uid'], 'run': run, 'source_hash': hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()}
    if game:
        compare_game(settings, source)
        progress = state / 'operations' / run / 'game-check.json'
        saved = json.loads(progress.read_text()) if progress.exists() else dict(mark, claims={})
        if any(saved.get(key) != value for key, value in mark.items()):
            raise SetupError('ゲームの隔離検査中に世代または目録が変わりました')
        previous = json.loads(evidence.read_text()) if evidence.exists() else {}
        if previous.get('source_hash') == mark['source_hash']:
            evidence.unlink()
        mark['digests'] = {}
        # 中断時に作業Podが残るため、未完了のPVCから再検査する。
        for item in sorted(source['volumes'], key=lambda row: row['key'] in saved['claims']):
            key = item['key']
            target = dict(item)
            if key in saved['claims']:
                target['check_uid'], target['content_sha256'] = saved['claims'][key]
            elif previous.get('source_hash') == mark['source_hash']:
                target['content_sha256'] = previous['digests'][key]
            volumes.restore_test(store, run, target, namespace, game=True)
            saved['claims'][key] = [target['check_uid'], target['content_sha256']]
            private_write(progress, json.dumps(saved))
            mark['digests'][key] = target['content_sha256']
    else:
        for item in source['volumes']:
            volumes.restore_test(store, run, item, namespace)
        backup_database.restore_test(store, run, old, source['database'], namespace)
    if getattr(store, 'degraded', False) is True:
        from backup import backup_etcd
        backup_etcd.restore_test(store, run, source['etcd'], namespace)
    private_write(evidence, json.dumps(mark))


######################################################################################################################################################
# restore_logical_database 関数
# SQLは隔離DBだけに投入し、切替後のDBの構造・行数・権限を旧台帳と照合する。
# @param  store              : 復元元
# @param  run                : 世代
# @param  old                : 旧DB設定
# @param  database           : 台帳のDB記録
# @return なし
# @note   不一致は公開を止めたまま例外にする。
######################################################################################################################################################
def restore_logical_database(store, run, old, database):
    from backup import backup_database
    if backup_database.catalogue(old) != database['catalogue'] or backup_database.accounts(old) != database['accounts']:
        raise SetupError('本番DBの復旧結果が旧世代の構造・行数・権限と一致しません。停止状態を保ちます')
