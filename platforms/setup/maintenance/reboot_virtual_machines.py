######################################################################################################################################################
# ファイル   : reboot_virtual_machines.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

# [環境設定エリア]
######################################################################################################################################################
import hashlib
import time
import json

from apps import SETTINGS, kubectl
from core.automation_runtime import private_write
from maintenance.health_operations import check; from maintenance.health_operations import wait_healthy
from core.operations_runtime import Remote
from security.ssh_keys import SetupError
from maintenance.update_operations import boot_id; from maintenance.update_operations import wait_boot; from maintenance.update_operations import drain_node; from maintenance.update_operations import resume_service




# [処理内容エリア]


######################################################################################################################################################
# reboot 関数
# VMの再起動と復帰を1台ずつ記録し、健康確認の失敗時は次へ進まない。
# @param  settings           : 現在の接続設定
# @param  state              : 再開記録の保存先
# @param  resume             : 再起動後の自動再開か
# @return bool               : 全完了はTrue、管理VMの再起動待ちはFalse
######################################################################################################################################################
def reboot(settings, state, *, resume=False):
    from confirmation.run.confirmation_readonly import receiver, moved
    from maintenance.control_watch_setup import planned
    from maintenance.optional_services import enabled
    music = enabled(settings)['smb']
    pending = state / 'reboot-vms-pending.json'
    fingerprint = hashlib.sha256(SETTINGS.read_bytes()).hexdigest()
    if not pending.exists() and resume:
        return True
    plan = json.loads(pending.read_text()) if pending.exists() else {'settings_sha256': fingerprint, 'hosts': {}, 'complete': []}
    if plan['settings_sha256'] != fingerprint:
        raise SetupError('VM再起動の途中で設定が変わっています')
    remote = Remote(settings)
    names = ('ubuntu-201', 'ubuntu-301', 'ubuntu-101')
    if not set(names) <= set(remote.hosts):
        raise SetupError('再起動するVMの接続情報が不足しています')

    ##################################################################################################################################################
    # save 関数
    # 再起動予約前に進捗を保存し、通信切断後も同じ処理を再開できるようにする。
    # @return なし
    ##################################################################################################################################################
    def save():
        private_write(pending, json.dumps(plan))

    save()
    resume_service(settings, state, enable=True, action='reboot-vms')
    for name in names:
        if name in plan['complete']:
            continue
        item = plan['hosts'].setdefault(name, {})
        if 'boot_id' not in item:
            check(settings, state)
            if music and 'receiver' not in item:
                try:
                    item['receiver'] = receiver()
                except Exception:
                    item['receiver'] = None
                save()
            if not drain_node(name, item, save, scheduled=resume):
                raise SetupError('未管理Podの削除承認が必要です。同じ入口で再実行してください')
            item['before_boots'] = boot_snapshot(remote, names)
            item['started'] = time.time()
            item['boot_id'] = boot_id(remote, name)
            save()
        if boot_id(remote, name) == item['boot_id']:
            if name == 'ubuntu-101':
                planned(remote, item, save)
            # 同名の予約が既にあれば重複して登録しない。
            remote.run(name, 'systemctl is-active --quiet linux-confirmation-reboot.timer || systemd-run --unit=linux-confirmation-reboot --on-active=30s /usr/bin/systemctl reboot\n')
            if name == 'ubuntu-101':
                return False
        wait_boot(remote, name, item['boot_id'])
        from confirmation.run import confirmation_capture as capture, confirmation_infrastructure as infrastructure
        item['dns_queries'] = capture.observe(infrastructure.host_samples, settings, state, name)
        kubectl('wait', '--for=condition=Ready', 'node/' + name, '--timeout=900s')
        kubectl('uncordon', name)
        item['healthy_at'] = wait_healthy(settings, state)
        item['healthy_boots'] = boot_snapshot(remote, names)
        item['inspection'] = inspection(settings, state, remote, name)
        if name == 'ubuntu-101':
            planned(remote, item, save, finish=True)
        # 同じPodが最後に元のnodeへ戻る場合も、移動した時点の応答を記録する。
        if music and not item.get('receiver'):
            item['delivered'] = False
        elif music and item['receiver']['node'] == name:
            try:
                item['delivered'] = moved(settings, item['receiver'])
            except Exception:
                item['delivered'] = False
        plan['complete'].append(name)
        save()
    from confirmation.run import confirmation_capture, confirmation_infrastructure
    queries = {name: item.get('dns_queries') for name, item in plan['hosts'].items()}
    confirmation_capture.observe(confirmation_infrastructure.cold_start, settings, state, queries)
    private_write(state / 'reboot-vms-complete.json', json.dumps(plan))
    pending.unlink()
    resume_service(settings, state, enable=False, action='reboot-vms')
    return True


######################################################################################################################################################
# boot_snapshot 関数
# 各機の再起動前と健全性の確認後に3台の起動識別子を比較用に残す。
######################################################################################################################################################
def boot_snapshot(remote, names):
    try:
        return {name: hashlib.sha256(boot_id(remote, name).encode()).hexdigest() for name in names}
    except Exception:
        return {}


######################################################################################################################################################
# inspection 関数
# 健全性確認直後に全機のReady、API応答、両機の監視履歴と実効公開時刻を採取する。
######################################################################################################################################################
def inspection(settings, state, remote, name):
    from maintenance import control_watch_setup as watch
    from security.node_guard_control import verify_remote
    try:
        marker = state / 'published'
        current = marker.read_text().strip() if marker.is_file() else 'closed'
        nodes = json.loads(kubectl('get', 'nodes', '-o', 'json').stdout)['items']
        ready = sorted(row['metadata']['name'] for row in nodes if any(c['type'] == 'Ready' and c['status'] == 'True' for c in row['status']['conditions']))
        if kubectl('get', '--raw=/readyz').stdout.strip() != b'ok':
            return {'api': False}
        verify_remote(settings)
        result = dict(api=True, ready=ready, session=current, watches={}, openings={})
        for worker in watch.WORKERS:
            raw = remote.run(worker, watch.OWNED + watch.ACTIVE + 'cat ' + str(watch.watch.STATE), read_only=True, timeout=15).stdout
            result['watches'][worker] = watch.watch.decode(raw).get('history', [])
            script = 'if test -f /etc/linux-node-guard/last-opening.json; then cat /etc/linux-node-guard/last-opening.json; fi\n'
            value = remote.run(worker, script, read_only=True, timeout=15).stdout
            result['openings'][worker] = json.loads(value) if value.strip() else None
        config = remote.run('pve-01', 'pvesh get /nodes/pve-01/qemu/101/config --output-format json\n', read_only=True)
        result['onboot'] = json.loads(config.stdout)['onboot']
        return result
    except Exception:
        return {}
