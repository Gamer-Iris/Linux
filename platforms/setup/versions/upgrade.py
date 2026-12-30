######################################################################################################################################################
# ファイル   : upgrade.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""承認、退避、復元確認を経て版を反映し、同じ計画の失敗箇所から再開する。"""
import hashlib
import json
import re
import sys
import time

import yaml
import apps
from bootstrap import argocd_apply
from core.automation_runtime import command; from core.automation_runtime import private_write
from backup.backup_operations import new_run; from backup.backup_operations import run_backup; from backup.backup_operations import verify_restore
from core.operations_runtime import Quiesce
from security.ssh_keys import SetupError
from game.minecraft import minecraft_artifacts
from game.minecraft import minecraft_release
from versions import upgrade_runtime
from versions import version_catalog
from versions import version_compatibility


######################################################################################################################################################
# release_at 関数
# 配備済みcommitの公開lockを読み、Minecraft台帳を同じ構造で扱う。
######################################################################################################################################################
def release_at(revision):
    if not re.fullmatch('[a-f0-9]{40}', revision):
        raise SetupError('配備済みcommitが固定されていません')
    lock = json.loads(command(['git', 'show', revision + ':platforms/settings/versions.lock.json'], cwd=apps.ROOT).stdout)
    if 'minecraft' not in lock:
        lock['minecraft'] = json.loads(command(['git', 'show', revision + ':platforms/kubernetes/apps/minecraft/settings/minecraft-jars.lock.json'], cwd=apps.ROOT).stdout)
    return lock


######################################################################################################################################################
# deployed_revision 関数
# 現在のMinecraftの参照が固定commitであることを確かめ、可変mainを受け入れない。
######################################################################################################################################################
def deployed_revision():
    app = apps.resource('application', 'minecraft', 'argocd')
    source = app['spec']['source']
    revision = source['targetRevision']
    if not re.fullmatch('[a-f0-9]{40}', revision) or app.get('status', {}).get('sync', {}).get('revision') != revision:
        raise SetupError('現在の配備commitの一致を確認できません')
    return revision


######################################################################################################################################################
# settings_content 関数
# 秘密値・コメント・その他の設定を保ったまま、版のscalarだけを置き換える。
######################################################################################################################################################
def settings_content(content, lock):
    text = content.decode('utf-8')
    document = yaml.compose(text)
    edits = []
    found = set()
    for group, mapping in document.value:
        if group.value == 'proxmox':
            for name, image in mapping.value:
                if name.value == 'image':
                    for key, value in image.value:
                        if key.value in ('url', 'file'):
                            if not isinstance(value, yaml.ScalarNode):
                                raise SetupError('cloud imageの設定が単一値ではありません')
                            edits.append((value.start_mark.index, value.end_mark.index, json.dumps(lock['extra']['cloud-image-' + key.value])))
        if group.value not in ('kubernetes', 'versions'):
            continue
        if not isinstance(mapping, yaml.MappingNode):
            raise SetupError('設定の版の形式が不正です')
        for key, value in mapping.value:
            if key.value not in lock[group.value]:
                continue
            identity = (group.value, key.value)
            if identity in found or not isinstance(value, yaml.ScalarNode):
                raise SetupError('版の設定に重複または複合値があります')
            found.add(identity)
            edits.append((value.start_mark.index, value.end_mark.index, json.dumps(lock[group.value][key.value])))
    expected = {(group, key) for group in ('kubernetes', 'versions') for key in lock[group]}
    if found != expected:
        raise SetupError('現在の設定に必要な版の項目がありません')
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return text.encode('utf-8')


######################################################################################################################################################
# validate_artifact_plan 関数
# 変更する道具・基盤の配布物が全てそろうまで、退避後の書換えへ進まない。
######################################################################################################################################################
def validate_artifact_plan(before, target):
    artifacts = target.get('upgrade_artifacts', {})
    for name in ('calico', 'argocd_chart', 'metallb_chart'):
        if before['versions'][name] != target['versions'][name] and name not in artifacts:
            raise SetupError('更新配布物が不足しています: ' + name)
    aliases = {'argocd_cli': 'argocd'}
    for name in ('helm', 'yq', 'kubeseal', 'argocd_cli', 'kubeconform', 'actionlint'):
        if before['versions'][name] != target['versions'][name] and aliases.get(name, name) not in artifacts.get('tools', {}):
            raise SetupError('道具の更新配布物が不足しています: ' + name)
    for name in ('rook_chart', 'smb_csi_chart', 'monitoring_chart', 'sealed_secrets_chart'):
        if before['versions'][name] != target['versions'][name] and name not in artifacts:
            raise SetupError('更新配布物が不足しています: ' + name)
    for name in ('ansible', 'ansible_core', 'pre_commit'):
        if before['versions'][name] != target['versions'][name] and not artifacts.get('packages', {}).get('versions/' + name):
            raise SetupError('Python環境の更新配布物が不足しています: ' + name)


######################################################################################################################################################
# stage_jars 関数
# 更新前後の本体・plugin・GreetMateを同時に保存し、復旧時も旧版とデータを組で扱う。
######################################################################################################################################################
def stage_jars(settings, folder, lock, revision):
    if folder.is_symlink():
        raise SetupError('jarの退避先がリンクです')
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker = folder / 'verified-jars.json'
    if marker.is_symlink():
        raise SetupError('jarの検証記録がリンクです')
    if marker.exists():
        saved = json.loads(marker.read_text(encoding='utf-8'))
        if saved['commit'] != revision:
            raise SetupError('jarの検証記録のcommitが一致しません')
        expected = {name: item['sha256'] for name, item in lock['minecraft'].items() if isinstance(item, dict) and 'url' in item and 'sha256' in item}
        if set(saved['hashes']) != set(expected) | {'greetmate'} or any(saved['hashes'][name] != value for name, value in expected.items()):
            raise SetupError('退避したjarと固定lockが一致しません')
        result = {}
        for name, digest in saved['hashes'].items():
            path = folder / (name + '.jar')
            if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise SetupError('退避したjarのchecksumが一致しません')
            result[name] = path.read_bytes()
        return result
    result = {}
    for name, item in lock['minecraft'].items():
        if not isinstance(item, dict) or 'url' not in item or 'sha256' not in item:
            continue
        result[name] = upgrade_runtime.verified_artifact(item, folder, name + '.jar')
    result['greetmate'] = minecraft_artifacts.greetmate(settings, folder, revision=revision)
    required = set(minecraft_release.ALLOCATION['minecraft-proxy']) | set(minecraft_release.ALLOCATION['minecraft-server1']) | {'paper', 'bungeecord'}
    if set(result) != required:
        raise SetupError('Minecraft更新前後の配布物が不足または過剰です')
    private_write(marker, json.dumps({'commit': revision, 'hashes': {name: hashlib.sha256(raw).hexdigest() for name, raw in result.items()}}))
    return result


######################################################################################################################################################
# perform 関数
# 一つの処理が成功した場合だけ進捗へ加え、次の再実行で重ねて変更しない。
######################################################################################################################################################
def perform(plan, save, name, action):
    if name not in plan['complete']:
        plan['phase'] = name
        save()
        result = action()
        plan['complete'].append(name)
        save()
        return result
    return None


######################################################################################################################################################
# resume_check 関数
# 再開する世代では更新前に保存した比較の起点だけを引き継ぐ。
######################################################################################################################################################
def resume_check(state):
    from confirmation.recovery.confirmation_operations import private_json
    pending = private_json(state / 'upgrade-pending.json')
    start = private_json(state / 'confirmation-upgrade-auto.json')
    if pending['commit'] != start['commit'] or pending['run'] in start['existing']:
        raise SetupError('中断前の版と試験の開始記録が異なります')
    return {'started': start['started'], 'run': start['test_run']}


######################################################################################################################################################
# discard_settings 関数
# 準備中断または完了の記録と設定のハッシュを照合して写しを除く。
######################################################################################################################################################
def discard_settings(folder, plan, *, phase='complete'):
    if folder.is_symlink() or folder.name != plan['run'] or plan['phase'] != phase:
        raise SetupError('更新の完了記録が設定の保存先と違います')
    paths = []
    for side in ('before', 'after'):
        path = folder / (side + '-settings.yml')
        if path.is_symlink() or path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() != plan[side + '_settings']:
            raise SetupError('更新時の設定の写しが変わりました。削除しません')
        paths.append(path)
    for path in paths:
        path.unlink(missing_ok=True)


######################################################################################################################################################
# run 関数
# mainの承認commitと現在の設定を固定し、確認後に更新と新設定での復元検査を完了する。
######################################################################################################################################################
def run(settings, state):
    commit = argocd_apply.approved_revision()
    version_catalog.synchronize()
    target = json.loads((apps.ROOT / version_catalog.LOCK).read_text(encoding='utf-8'))
    pending = state / 'upgrade-pending.json'
    current = apps.SETTINGS.read_bytes()
    if pending.is_symlink():
        raise SetupError('更新記録がリンクです')
    if pending.exists():
        plan = json.loads(pending.read_text(encoding='utf-8'))
        if plan['commit'] != commit or plan['target_lock'] != target or hashlib.sha256(current).hexdigest() not in (plan['before_settings'], plan['after_settings']):
            raise SetupError('更新途中の資材または設定が変わっています。同じ内容で再開してください')
    else:
        from operations import verify_configuration
        verify_configuration(settings, state)
        previous = deployed_revision()
        if previous == commit:
            print('実環境は承認commitと一致しています')
            return
        before = release_at(previous)
        version_compatibility.verify(before, target)
        validate_artifact_plan(before, target)
        from versions.version_health import actual
        if actual(before, previous, allow_equivalent=True):
            raise SetupError('実際の稼働版が更新前のlockと一致しません。ずれを確認してください')
        print('Kubernetes: ' + before['kubernetes']['version'] + ' -> ' + target['kubernetes']['version'])
        for name, value in target['versions'].items():
            if before['versions'].get(name) != value:
                print(name + ': ' + str(before['versions'].get(name)) + ' -> ' + str(value))
        for name, value in target['minecraft'].items():
            old = before['minecraft'].get(name, {})
            if isinstance(value, dict) and old != value:
                print('Minecraft/' + name + ': ' + str(old.get('version')) + '/' + str(old.get('build', '')) + ' -> ' + str(value.get('version')) + '/' + str(value.get('build', '')))
        for name, value in target['images'].items():
            old = before['images'].get(name, {})
            if old.get('pinned') != value['pinned']:
                print('image ' + name + ': ' + str(old.get('pinned')) + ' -> ' + value['pinned'])
        print('DBとMinecraftのデータ形式は更新前へ単純には戻せません。戻す場合は旧版と更新前の退避データを一緒に復元します。')
        if not sys.stdin.isatty() or input('全退避と復元確認の後に、承認済みの版へ更新する場合は UPGRADE と入力してください: ') != 'UPGRADE':
            raise SetupError('更新を開始していません')
        revised = settings_content(current, target)
        plan = {
            'run': new_run(), 'commit': commit, 'previous_commit': previous,
            'cluster_uid': (state / 'cluster-uid').read_text().strip(),
            'before_lock': before, 'target_lock': target,
            'before_settings': hashlib.sha256(current).hexdigest(), 'after_settings': hashlib.sha256(revised).hexdigest(),
            'complete': [], 'phase': 'prepare'
        }
        folder = state / 'upgrades' / plan['run']
        folder.mkdir(mode=0o700, parents=True)
        receipt = {key: plan[key] for key in ('cluster_uid', 'run', 'phase', 'before_settings', 'after_settings')}
        private_write(folder / 'preparing.json', json.dumps(receipt))
        private_write(folder / 'before-settings.yml', current)
        private_write(folder / 'after-settings.yml', revised)
        rollback = dict(available=True, previous_commit=previous, kubernetes=before['kubernetes'], versions=before['versions'])
        rollback['upgrade_artifacts'] = {key: item for key, item in before.get('upgrade_artifacts', {}).items() if key.endswith('_chart')}
        private_write(folder / 'versions_rollback.yml', yaml.safe_dump(rollback, sort_keys=False))
        private_write(pending, json.dumps(plan))
        (folder / 'preparing.json').unlink()
    folder = state / 'upgrades' / plan['run']
    before_settings = yaml.safe_load((folder / 'before-settings.yml').read_bytes())
    if hashlib.sha256((folder / 'before-settings.yml').read_bytes()).hexdigest() != plan['before_settings']:
        raise SetupError('保存した更新前の設定が一致しません')
    after_content = (folder / 'after-settings.yml').read_bytes()
    if hashlib.sha256(after_content).hexdigest() != plan['after_settings']:
        raise SetupError('保存した更新設定が一致しません')
    after_settings = yaml.safe_load(after_content)

    ##################################################################################################################################################
    # save 関数
    # 成功済み段階と採用commitを同じ記録へ保存する。
    ##################################################################################################################################################
    def save():
        private_write(pending, json.dumps(plan))
    old_jars = stage_jars(before_settings, folder / 'before-jars', plan['before_lock'], plan['previous_commit'])
    new_jars = stage_jars(after_settings, folder / 'after-jars', target, commit)
    if 'backup' not in plan:
        plan['backup'] = run_backup(before_settings, state, full=True, settings_content=(folder / 'before-settings.yml').read_bytes())
        save()
    perform(plan, save, 'verify-before', lambda: verify_restore(before_settings, state, plan['backup']))
    from backup.backup_cleanup import restore_check
    perform(plan, save, 'cleanup-before', lambda: restore_check(before_settings, state, plan['backup'], automatic=True, upgrade_run=plan['run']))
    quiet = Quiesce(before_settings, folder, plan['run'], 'upgrade')
    if 'resume' not in plan['complete']:
        quiet.acquire()
        quiet.stop(database=True)
        perform(plan, save, 'tools', lambda: upgrade_runtime.update_tools(target, folder / 'artifacts'))
        perform(plan, save, 'dependencies', lambda: upgrade_runtime.update_dependencies(after_settings, plan, folder / 'artifacts'))
        perform(plan, save, 'nodes', lambda: upgrade_runtime.update_nodes(before_settings, state, plan, save))
        perform(plan, save, 'platform', lambda: upgrade_runtime.update_platform(plan, folder / 'artifacts', after_settings))
        perform(plan, save, 'rook-material', lambda: upgrade_runtime.update_rook_material(after_settings, state, plan))
        perform(plan, save, 'plugins', lambda: minecraft_release.replace_plugins(old_jars, new_jars))
        perform(plan, save, 'datapack', lambda: minecraft_release.replace_datapack(plan['previous_commit']))
        minecraft_release.minecraft.maintenance_pod()
        apps.kubectl('-n', 'minecraft', 'delete', 'pod', minecraft_release.minecraft.POD, '--wait=true', '--timeout=300s')
        plan['phase'] = 'applications'
        save()
        upgrade_runtime.update_applications(after_settings, plan, save)

        ##############################################################################################################################################
        # check_before_publication 関数
        # 認証、Minecraft、採用版の照合が全て通るまで公開を戻さない。
        ##############################################################################################################################################
        def check_before_publication():
            from versions.version_health import actual
            for check in (apps.homepage, apps.navidrome, apps.grafana):
                check(after_settings, verify_only=True)
            minecraft_release.minecraft.verify_runtime()
            if actual(target, commit):
                raise SetupError('更新後の稼働版が採用lockと一致しません')
        perform(plan, save, 'resume', lambda: quiet.resume(checks=check_before_publication))
    from versions.version_health import actual
    if actual(target, commit):
        raise SetupError('更新後の稼働版が採用lockと一致しません')
    from security.node_guard_control import wait_production
    wait_production(after_settings, state)
    private_write(apps.SETTINGS, after_content)
    private_write(state / 'current-settings.yml', after_content)
    private_write(state / 'apps-ready', json.dumps({'settings_sha256': plan['after_settings']}))
    if 'after_backup' not in plan:
        plan['after_backup'] = run_backup(after_settings, state, full=True, settings_content=after_content)
        save()
    perform(plan, save, 'verify-after', lambda: verify_restore(after_settings, state, plan['after_backup']))
    perform(plan, save, 'cleanup-after', lambda: restore_check(after_settings, state, plan['after_backup'], automatic=True, upgrade_run=plan['run']))
    private_write(state / 'operations-ready', json.dumps({'settings_sha256': plan['after_settings'], 'run': plan['after_backup']}))
    from backup.backup_retired import listed_files
    plan['copies'] = {name: listed_files(folder / name) for name in ('before-jars', 'after-jars', 'artifacts') if (folder / name).is_dir()}
    plan['phase'] = 'complete'
    plan['rollback_until'] = time.time() + after_settings['backup']['keep_weekly'] * 7 * 86400
    private_write(folder / 'complete.json', json.dumps(plan))
    private_write(state / 'upgrade-complete.json', json.dumps({'run': plan['run'], 'commit': commit, 'backup': plan['backup'], 'rollback_until': plan['rollback_until'], 'settings_sha256': plan['after_settings'], 'complete': True}))
    pending.unlink()
    discard_settings(folder, plan)
    print('承認した版への更新と、新しい設定での復元検査が完了しました')
