######################################################################################################################################################
# ファイル   : confirmation_restore.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""旧クラスタのアプリを隔離先だけに戻し、成功・失敗の両方で片付ける。"""
import json
from pathlib import Path
import re
import uuid

import yaml
from apps import kubectl, resource
from core.automation_runtime import private_write
from backup.backup_store import RUN_PATTERN; from backup.backup_store import recovered_store; from backup.backup_store import close_recovery_keyrings; from backup.backup_store import unmount_store
from backup.restore_applications import compatible_rebuild; from backup.restore_applications import verify_source_apps
from security.ssh_keys import SetupError
from confirmation.recovery.confirmation_operations import private_json


######################################################################################################################################################
# local_keys 関数
# 今回だけ作った既知の鍵ファイルを消し、未知のファイルは残して失敗する。
######################################################################################################################################################
def local_keys(state, source):
    local = state / 'recovered-keys' / source
    if local.is_symlink() or local.resolve().parent != (state / 'recovered-keys').resolve():
        raise SetupError('試験の復旧鍵が予定外の場所です')
    if not local.exists():
        return
    allowed = {'backup-keys', 'backup-keys/keyring', 'backup-keys/recipient.gpg', 'backup-keys/recovery-key.gpg'}
    entries = list(local.rglob('*'))
    if any(path.is_symlink() or path.relative_to(local).as_posix() not in allowed for path in entries):
        raise SetupError('試験の復旧鍵に別の内容があります')
    for path in sorted(entries, key=lambda item: len(item.parts), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    local.rmdir()
    if local.exists():
        raise SetupError('試験の復旧鍵が残っています')


######################################################################################################################################################
# cleanup 関数
# 所属とUIDを再確認し、今回のnamespace・PV・鍵だけを消す。
######################################################################################################################################################
def cleanup(settings, state):
    path = state / 'confirmation-restore-cleanup.json'
    if not path.exists():
        return True
    saved = private_json(path)
    run, source, namespace = saved['run'], saved['source'], saved['namespace']
    if not re.fullmatch(RUN_PATTERN, run) or not re.fullmatch('[A-Za-z0-9-]+', source) or namespace != 'linux-restore-' + run.lower() or saved['cluster'] != (state / 'cluster-uid').read_text().strip():
        raise SetupError('隔離復元の後片付け記録が違います')
    failures = []
    try:
        raw = kubectl('get', 'namespace', namespace, '--ignore-not-found=true', '-o', 'json').stdout
        if raw.strip():
            current = json.loads(raw)
            if current['metadata'].get('annotations', {}).get('confirmation-owner') != saved['owner']:
                raise SetupError('別の隔離復元を削除しません')
            volumes = saved.setdefault('volumes', {})
            for claim in resource('pvc', namespace=namespace)['items']:
                if claim['metadata'].get('annotations', {}).get('linux-setup-run') != run:
                    raise SetupError('別のPVCを削除しません')
                name = claim['spec'].get('volumeName')
                if name:
                    volume = resource('pv', name)
                    ref = volume['spec'].get('claimRef', {})
                    if ref.get('namespace') != namespace or ref.get('uid') != claim['metadata']['uid']:
                        raise SetupError('隔離復元のPVCとPVが一致しません')
                    volumes[name] = volume['metadata']['uid']
            private_write(path, json.dumps(saved))
            for name, uid in volumes.items():
                if resource('pv', name)['metadata']['uid'] != uid:
                    raise SetupError('隔離復元のPVが変わりました')
                kubectl('patch', 'pv', name, '--type=merge', '--patch-file=/dev/stdin', data=b'{"spec":{"persistentVolumeReclaimPolicy":"Delete"}}')
            if resource('namespace', namespace)['metadata']['uid'] != current['metadata']['uid']:
                raise SetupError('隔離復元のnamespaceが変わりました')
            kubectl('delete', 'namespace', namespace, '--wait=true', '--timeout=600s')
        for name in saved.get('volumes', {}):
            raw = kubectl('get', 'pv', name, '--ignore-not-found=true', '-o', 'json').stdout
            if raw.strip():
                if json.loads(raw)['metadata']['uid'] != saved['volumes'][name]:
                    raise SetupError('隔離復元のPVが別の資源へ変わりました')
                kubectl('wait', '--for=delete', 'pv/' + name, '--timeout=600s')
        if kubectl('get', 'namespace', namespace, '--ignore-not-found=true', '-o', 'name').stdout.strip():
            raise SetupError('隔離復元のnamespaceが残っています')
    except Exception:
        failures.append('resources')
    for operation in (close_recovery_keyrings, lambda: local_keys(state, source), lambda: unmount_store(settings)):
        try:
            operation()
        except Exception:
            failures.append('local')
    if failures:
        raise SetupError('隔離復元の後片付けが未完了です。記録を残しました')
    path.unlink()
    return True


######################################################################################################################################################
# exercise 関数
# 本番PVCへ書かず、旧世代のDBと保存領域を照合する。
######################################################################################################################################################
def exercise(settings, state, source, run):
    cluster = (state / 'cluster-uid').read_text().strip()
    if not re.fullmatch('[A-Za-z0-9-]+', source or '') or source == cluster or not re.fullmatch(RUN_PATTERN, run or ''):
        raise SetupError('別クラスタの完了世代を指定してください')
    path = state / 'confirmation-restore-cleanup.json'
    local = state / 'recovered-keys' / source
    namespace = 'linux-restore-' + run.lower()
    if path.exists() or local.exists() or local.is_symlink() or kubectl('get', 'namespace', namespace, '--ignore-not-found=true', '-o', 'name').stdout.strip():
        raise SetupError('既存の復旧記録や資源を試験へ流用しません')
    owner = uuid.uuid4().hex
    saved = {'run': run, 'source': source, 'namespace': namespace, 'cluster': cluster, 'owner': owner}
    private_write(path, json.dumps(saved))
    try:
        store = recovered_store(settings, state, source)
        from backup.degraded import source_plan
        catalogue = source_plan(store, run, source)
        old = yaml.safe_load(store.read(run, 'settings'))
        compatible_rebuild(old, settings)
        annotation = {'linux-setup-purpose': 'restore-check', 'linux-source-cluster': cluster, 'linux-setup-run': run, 'confirmation-owner': owner}
        metadata = {'name': namespace, 'annotations': annotation, 'labels': {'pod-security.kubernetes.io/enforce': 'baseline'}}
        kubectl('create', '-f', '-', data=json.dumps({'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': metadata}).encode())
        verify_source_apps(settings, state, store, run, catalogue, old)
        return True
    finally:
        cleanup(settings, state)
