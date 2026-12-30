######################################################################################################################################################
# ファイル   : update_operations.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Sequential OS updates, explicit protected-host reboot approval, boot-ID resume."""
import getpass
import hashlib
import json
from pathlib import Path
import re
import sys
import time

from apps import ROOT, SETTINGS, kubectl, resource, verify_cluster
from core.automation_runtime import private_write; from core.automation_runtime import privileged
from backup.backup_operations import new_run; from backup.backup_operations import run_backup
from backup.backup_virtual_machines import guard
from core.operations_runtime import Remote
from game.minecraft.minecraft_initial import LOCK
from security.ssh_keys import SetupError; from security.ssh_keys import with_values




ORDER = ('ubuntu-201', 'ubuntu-301', 'pve-02', 'pve-03', 'pve-06', 'pve-04', 'pve-05', 'ubuntu-101', 'pve-01')
VM_HOSTS = {'pve-01': 'ubuntu-101', 'pve-02': 'ubuntu-201', 'pve-03': 'ubuntu-301'}


######################################################################################################################################################
# resume_service 関数
# 中断記録を条件として更新を再開するsystemd serviceを配置し、有効・無効を切り替える。
# @param  settings           : sudo用設定
# @param  state              : 更新記録先
# @param  enable             : 起動時の再開を有効にするか
# @param  action             : 更新またはVM再起動の再開入口
# @return なし
# @note   パスにunit構文を壊す文字があれば拒否する。
######################################################################################################################################################
def resume_service(settings, state, *, enable, action='update'):
    if action not in ('update', 'reboot-vms'):
        raise SetupError('再開する操作が正しくありません')
    home = Path.home()
    script = ROOT / 'platforms/setup/setup.sh'
    if any(char in str(home) + str(script) for char in '\r\n"%'):
        raise SetupError('更新再開serviceのパスが正しくありません')
    value = f'''[Unit]
Description=Resume the recorded Linux sequential update
Wants=network-online.target
After=network-online.target
ConditionPathExists={state}/{action}-pending.json
[Service]
Type=oneshot
User={getpass.getuser()}
Environment="HOME={home}"
Environment="PATH={home}/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
ExecStart=/bin/bash "{script}" {action} --resume
UMask=0077
TimeoutStartSec=infinity
[Install]
WantedBy=multi-user.target
'''
    unit = 'linux-' + action + '-resume.service'
    privileged(settings, ['install', '-m', '0644', '/dev/stdin', '/etc/systemd/system/' + unit], data=value.encode())
    privileged(settings, ['systemctl', 'daemon-reload'])
    privileged(settings, ['systemctl', 'enable' if enable else 'disable', unit])


######################################################################################################################################################
# protected 関数
# pve-04・05から保護対象の指定portへ到達できることを確認する。
# @param  remote             : SSH窓口
# @param  settings           : 保護対象の設定
# @param  name               : 作業ホスト
# @return なし
# @note   他ホストでは何もしない。確認失敗は更新を停止する。
######################################################################################################################################################
def protected(remote, settings, name):
    if name not in ('pve-04', 'pve-05'):
        return
    hosts = settings['safety']['protected_hosts']
    if not hosts or any(type(item.get('probe_port')) is not int or not 1 <= item['probe_port'] <= 65535 for item in hosts):
        raise SetupError('保護対象の到達確認用probe_portを記入してください')
    script = with_values(
        r'''export CHECKS
python3 - <<'PY'
import json,os,socket
for item in json.loads(os.environ['CHECKS']):
    with socket.create_connection((item['ip'],item['probe_port']),timeout=5): pass
PY
''', CHECKS=json.dumps(hosts)
    )
    remote.run(name, script, read_only=True)


######################################################################################################################################################
# ceph 関数
# CephがHEALTH_OKへ戻るまで期限付きで待ち、次のサーバーを操作する前に確認する。
# @param  remote             : SSH窓口
# @param  name               : Cephの照会先
# @return なし
# @note   正常にならなければSetupError。
######################################################################################################################################################
def ceph(remote, name='pve-01'):
    for _ in range(120):
        result = remote.run(name, 'ceph health --format json\n', timeout=30, read_only=True)
        if json.loads(result.stdout).get('status') == 'HEALTH_OK':
            return
        time.sleep(5)
    raise SetupError('Cephが正常ではありません。次のサーバーへ進みません')


######################################################################################################################################################
# boot_id 関数
# サーバーのboot IDを読み、再起動判定に使える形式か検査する。
# @param  remote             : SSH窓口
# @param  name               : 対象ホスト
# @return 値                  : 現在のboot ID
######################################################################################################################################################
def boot_id(remote, name):
    value = remote.run(name, 'cat /proc/sys/kernel/random/boot_id\n', timeout=30, read_only=True).stdout.decode().strip()
    if not re.fullmatch(r'[a-f0-9-]{36}', value):
        raise SetupError('再起動の識別子を確認できません: ' + name)
    return value


######################################################################################################################################################
# wait_boot 関数
# 接続断を再試行し、boot IDが変わって再起動したことを確認する。
# @param  remote             : SSH窓口
# @param  name               : 対象ホスト
# @param  previous           : 再起動前のboot ID
# @return なし
# @note   期限内に変わらなければ停止する。
######################################################################################################################################################
def wait_boot(remote, name, previous):
    for _ in range(120):
        try:
            if boot_id(remote, name) != previous:
                return
        except SetupError:
            pass
        time.sleep(5)
    raise SetupError('再起動後の復帰が時間切れになりました: ' + name)


######################################################################################################################################################
# package_script 関数
# 削除を伴わないOS更新とCIFS支援の確認を、再開可能なホスト側処理として組み立てる。
# @param  run                : 更新世代
# @return 値                  : 更新結果のJSONを返すスクリプト
######################################################################################################################################################
def package_script(run):
    return with_values(
        r'''folder="/var/lib/linux-setup/operations/$RUN"
install -d -m 700 "$folder"
record="$folder/packages.json"
[ ! -L "$record" ]
if [ ! -f "$record" ]; then
    if [ ! -f "$record.before" ]; then
        dpkg-query -W -f='${Package} ${Version}\n' | sha256sum | cut -d' ' -f1 > "$record.before.new"
        mv -- "$record.before.new" "$record.before"
    fi
    before=$(cat "$record.before")
    export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l
    apt-get -o DPkg::Lock::Timeout=300 update -q
    if command -v pveversion >/dev/null 2>&1; then
        apt-get -o DPkg::Lock::Timeout=300 -o Dpkg::Options::=--force-confold --no-remove dist-upgrade -y -q
    else
        apt-get -o DPkg::Lock::Timeout=300 -o Dpkg::Options::=--force-confold --with-new-pkgs --no-remove upgrade -y -q
    fi
    case "$(hostname -s)" in
        ubuntu-101|ubuntu-201|ubuntu-301) /usr/local/sbin/linux-cifs-support install >&2;;
    esac
    apt-get check -q
    [ -z "$(dpkg --audit)" ]
    apt-get clean
    apt-get autoclean -q
    after=$(dpkg-query -W -f='${Package} ${Version}\n' | sha256sum | cut -d' ' -f1)
    reboot=false
    if [ "$before" != "$after" ] || [ -f /var/run/reboot-required ]; then reboot=true; fi
    printf '{"reboot":%s}\n' "$reboot" > "$record.new"
    mv -- "$record.new" "$record"
fi
cat "$record"
''', RUN=run
    )


######################################################################################################################################################
# vm_host_guard 関数
# 対象ホストの所有VM・自動起動設定を確認し、他の稼働VMがある場合はホスト再起動を拒否する。
# @param  settings           : VM設定
# @param  remote             : SSH窓口
# @param  name               : pve-01〜03の対象ホスト
# @return なし
# @note   保護条件の不一致で停止する。
######################################################################################################################################################
def vm_host_guard(settings, remote, name):
    vm = VM_HOSTS[name]
    vmid = int(vm.split('-')[1])
    script = guard(settings, vmid, name) + with_values(
        r'''export VMID NODE
python3 - <<'PY'
import json,os,subprocess
node,vmid=os.environ['NODE'],int(os.environ['VMID'])
rows=json.loads(subprocess.check_output(['pvesh','get','/cluster/resources','--type','vm','--output-format','json']))
assert all(r['vmid']==vmid or r.get('status')=='stopped' for r in rows if r['node']==node)
c=json.loads(subprocess.check_output(['pvesh','get',f'/nodes/{node}/qemu/{vmid}/config','--output-format','json']))
assert c.get('onboot')==1
PY
''', NODE=name, VMID=str(vmid)
    )
    remote.run(name, script, read_only=True)


######################################################################################################################################################
# approve_reboot 関数
# pve-04・05の再起動だけは対象名を含む対話入力を必須にする。
# @param  name               : 再起動するホスト名
# @return なし
# @note   非対話または不一致の入力はSetupError。
######################################################################################################################################################
def approve_reboot(name):
    if name not in ('pve-04', 'pve-05'):
        return
    print(name + ' の更新が終わり、再起動が必要です。保護対象の停止時間を確認してください。', flush=True)
    phrase = 'REBOOT ' + name
    if not sys.stdin.isatty() or input(phrase + ' と入力した場合だけ再起動します: ') != phrase:
        raise SetupError(name + ' の再起動の確認がありません。再起動していません')


######################################################################################################################################################
# update_lock 関数
# 現在のクラスタ・更新世代に対応するMinecraft保守lockだけを作成または解除する。
# @param  state              : クラスタUIDの保存先
# @param  run                : 更新世代
# @param  release            : 解除する場合はtrue
# @return なし
# @note   他の保守と競合したら停止する。
######################################################################################################################################################
def update_lock(state, run, *, release=False):
    expected = {'cluster_uid': (state / 'cluster-uid').read_text().strip(), 'purpose': 'update', 'run': run}
    raw = kubectl('-n', 'minecraft', 'get', 'configmap', LOCK, '--ignore-not-found', '-o', 'json').stdout
    if raw:
        if json.loads(raw).get('data') != expected:
            raise SetupError('別のMinecraft保守が進行中です。更新を進めません')
        if release:
            kubectl('-n', 'minecraft', 'delete', 'configmap', LOCK, '--wait=true')
    elif not release:
        value = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': LOCK, 'namespace': 'minecraft'}, 'data': expected}
        kubectl('create', '-f', '-', data=json.dumps(value).encode())


######################################################################################################################################################
# drain_node 関数
# 管理元のないPodの削除を確認し、再照合後に対象nodeをcordon・drainする。
# @param  node               : 対象node
# @param  item               : そのホストの記録
# @param  save               : 保存関数
# @param  scheduled          : 非対話の定期実行か
# @return 値 : drain完了ならTrue、未管理Podの対話待ちならFalse
######################################################################################################################################################
def drain_node(node, item, save, *, scheduled):
    ##################################################################################################################################################
    # temporary_pods 関数
    # 実在するcontrollerのUIDまで照合し、管理されていない稼働Podを列挙する。
    # @return 値 : namespace・名前・UIDの整列済み一覧。mirror Podと完了Podは除く
    ##################################################################################################################################################
    def temporary_pods():
        rows = json.loads(kubectl('get', 'pods', '-A', '--field-selector', 'spec.nodeName=' + node, '-o', 'json').stdout)['items']
        result = []
        for pod in rows:
            if pod.get('status', {}).get('phase') in ('Succeeded', 'Failed'):
                continue
            metadata = pod['metadata']
            if metadata.get('annotations', {}).get('kubernetes.io/config.mirror'):
                continue
            managed = False
            for owner in metadata.get('ownerReferences', []):
                if (
                    owner.get('controller') is not True or not owner.get('name') or not owner.get('uid')
                    or owner.get('kind') not in ('DaemonSet', 'ReplicaSet', 'Deployment', 'StatefulSet', 'Job', 'ReplicationController')
                ):
                    continue
                raw = kubectl('-n', metadata['namespace'], 'get', owner['kind'], owner['name'], '--ignore-not-found', '-o', 'json').stdout
                controller = json.loads(raw) if raw else {}
                if controller.get('metadata', {}).get('uid') == owner['uid']:
                    managed = True
                    break
            if managed:
                continue
            # --forceはemptyDirがない管理外のPodも削除する。
            # 管理外のPodを全て承認とUID再確認の対象に含める。
            result.append((metadata['namespace'], metadata['name'], metadata['uid']))
        return sorted(result)
    pods = temporary_pods()
    approved = [tuple(row) for row in item.get('temporary_pods', [])]
    if pods and not set(pods).issubset(set(approved)):
        print(node + ' のPod移動で、一時データemptyDirが削除される対象: ' + ', '.join(ns + '/' + name for ns, name, _ in pods), flush=True)
        if scheduled or not sys.stdin.isatty():
            return False
        phrase = 'DELETE TEMPORARY POD DATA ' + node
        if input(phrase + ' と入力した場合だけ続けます: ') != phrase:
            raise SetupError('一時データ削除の確認がありません。更新を停止しました')
        item['temporary_pods'] = pods
        save()
        approved = pods
    kubectl('cordon', node)
    if not set(temporary_pods()).issubset(set(approved)):
        raise SetupError('確認後に一時データを持つPodが変わりました。同じ更新手順で再確認してください')
    arguments = ['drain', node, '--ignore-daemonsets', '--timeout=900s']
    arguments.append('--delete-emptydir-data')
    if pods:
        arguments.append('--force')
    kubectl(*arguments)
    return True


######################################################################################################################################################
# update 関数
# full退避後に9台を順番に更新し、各再起動と復帰を記録して管理VMの再起動後も続行する。
# @param  settings           : 現在の設定
# @param  state              : 記録先
# @param  scheduled          : 定期実行
# @param  resume             : 起動後の再開
# @return 値 : 本体完了ならTrue、管理側の再起動待ちならFalse。承認待ちは独立の記録に残す
######################################################################################################################################################
def update(settings, state, *, scheduled=False, resume=False):
    ready = state / 'operations-ready'
    expected = hashlib.sha256(SETTINGS.read_bytes()).hexdigest()
    if not ready.is_file() or json.loads(ready.read_text())['settings_sha256'] != expected:
        raise SetupError('現在の設定でoperationsと復元検査を完了してから更新してください')
    pending = state / 'update-pending.json'
    if pending.exists():
        plan = json.loads(pending.read_text())
        if plan['settings_sha256'] != expected:
            raise SetupError('更新の途中で設定が変わっています')
        scheduled = plan['scheduled'] if resume else scheduled
    else:
        if resume:
            return True
        plan = {'run': new_run(), 'settings_sha256': expected, 'scheduled': scheduled, 'complete': [], 'hosts': {}}
        private_write(pending, json.dumps(plan))

    ##################################################################################################################################################
    # save 関数
    # 各ホストの更新・再起動・復帰状態を保存し、失敗直前までの進捗を残す。
    # @return なし
    ##################################################################################################################################################
    def save():
        private_write(pending, json.dumps(plan))
    remote = Remote(settings)
    if not plan.get('backup'):
        plan['backup'] = run_backup(settings, state, full=True)
        import datetime
        private_write(
            state / 'update-backup.json', json.dumps(
                {
                    'run': plan['backup'], 'settings_sha256': expected,
                    'date': datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date().isoformat()
                }
            )
        )
        save()
    from backup.backup_store import unmount_store
    unmount_store(settings)
    from maintenance.control_watch_setup import planned
    update_lock(state, plan['run'])
    resume_service(settings, state, enable=True)
    waiting = []
    for name in ORDER:
        if name in plan['complete']:
            continue
        item = plan['hosts'].setdefault(name, {})
        node = VM_HOSTS.get(name, name if name.startswith('ubuntu-') else None)
        if not item.get('packages'):
            protected(remote, settings, name)
            ceph(remote)
            if name in VM_HOSTS:
                vm_host_guard(settings, remote, name)
            if node:
                if not drain_node(node, item, save, scheduled=scheduled):
                    waiting.append(name)
                    continue
            result = json.loads(remote.run(name, package_script(plan['run']), timeout=14400).stdout)
            if type(result.get('reboot')) is not bool:
                raise SetupError('更新後の再起動要否を確認できません: ' + name)
            item.update(packages=True, reboot=result['reboot'])
            save()
        if item['reboot'] and not item.get('recovered'):
            previous = item.get('boot_id')
            if previous is None:
                item['boot_id'] = previous = boot_id(remote, name)
                save()
            needs_reboot = boot_id(remote, name) == previous
            if needs_reboot and name in ('pve-04', 'pve-05'):
                if scheduled or not sys.stdin.isatty():
                    waiting.append(name)
                    continue
                approve_reboot(name)
                protected(remote, settings, name)
                needs_reboot = boot_id(remote, name) == previous
            if needs_reboot:
                if name in VM_HOSTS:
                    vm_host_guard(settings, remote, name)
                    item['noout'] = True
                    save()
                    remote.run(name, 'ceph osd set noout\n')
                if name in ('ubuntu-101', 'pve-01'):
                    planned(remote, item, save)
                remote.run(name, 'systemd-run --unit=linux-update-reboot --on-active=30s /usr/bin/systemctl reboot\n')
                if name in ('ubuntu-101', 'pve-01'):
                    print(name + ' の再起動を予約しました。ubuntu-101の起動後に更新を自動で再開します', flush=True)
                    return False
            wait_boot(remote, name, previous)
            if item.get('noout'):
                remote.run(name, 'ceph osd unset noout\n')
                item['noout'] = False
                save()
            ceph(remote)
            if node:
                kubectl('wait', '--for=condition=Ready', 'node/' + node, '--timeout=900s')
            protected(remote, settings, name)
            if name in ('ubuntu-101', 'pve-01'):
                planned(remote, item, save, finish=True)
            item['recovered'] = True
            save()
        if name.startswith('ubuntu-'):
            remote.run(name, '/usr/local/sbin/linux-cifs-support check\n', read_only=True)
        if node:
            kubectl('wait', '--for=condition=Ready', 'node/' + node, '--timeout=900s')
            kubectl('uncordon', node)
            from security.node_guard_control import wait_production
            wait_production(settings, state)
        protected(remote, settings, name)
        plan['complete'].append(name)
        save()
    # 新しいパッケージがないだけでは、前回の再起動待ちを消さない。
    old = state / 'update-reboots-waiting.json'
    held = json.loads(old.read_text()) if old.exists() else {'hosts': {}}
    for name in ('pve-04', 'pve-05'):
        if name in waiting:
            held['hosts'][name] = dict(plan['hosts'][name], run=plan['run'])
        elif name in plan['complete'] and name in held['hosts']:
            prior = held['hosts'][name].get('boot_id')
            if plan['hosts'][name].get('recovered') or prior and boot_id(remote, name) != prior:
                del held['hosts'][name]
    if held['hosts']:
        private_write(old, json.dumps(held))
    else:
        old.unlink(missing_ok=True)
    deferred = state / 'update-deferred.json'
    pods = [name for name in waiting if name not in ('pve-04', 'pve-05')]
    if pods:
        private_write(deferred, json.dumps({'hosts': pods, 'run': plan['run']}))
    else:
        deferred.unlink(missing_ok=True)
    waiting = list(held['hosts']) + pods
    if waiting:
        from maintenance.health_operations import notify
        notify(settings, 'update', 'WAITING')
        print('再起動または未管理Podの確認待ち: ' + ', '.join(waiting), flush=True)
    verify_cluster(settings, state)
    ceph(remote)
    from maintenance.health_operations import wait_healthy
    wait_healthy(settings, state)
    update_lock(state, plan['run'], release=True)
    private_write(state / 'update-complete.json', json.dumps(plan))
    pending.unlink()
    resume_service(settings, state, enable=False)
    print('更新の本体が完了しました。確認待ちは独立した記録に残しました' if waiting else '9台の更新、必要な再起動、復帰確認が完了しました', flush=True)
    return True


######################################################################################################################################################
# redundant_backup 関数
# 同じ日本時間の日付と設定で更新時full退避が完了していれば、重複する日次退避を省く。
# @param  state              : 完了記録の保存先
# @return 値                  : 省略できる場合はTrue、それ以外はFalse
######################################################################################################################################################
def redundant_backup(state):
    import datetime
    marker = state / 'update-backup.json'
    if not marker.exists():
        return False
    saved = json.loads(marker.read_text())
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date().isoformat()
    if saved.get('date') != today or saved.get('settings_sha256') != hashlib.sha256(SETTINGS.read_bytes()).hexdigest():
        return False
    if not re.fullmatch(r'\d{8}T\d{6}Z-[a-f0-9]{8}', saved.get('run', '')):
        raise SetupError('更新時のバックアップ記録が不正です')
    complete = state / 'operations' / saved['run'] / 'backup-complete.json'
    if not complete.is_file() or not json.loads(complete.read_text()).get('backup_complete'):
        return False
    private_write(state / 'backup-skipped.json', json.dumps({'date': today, 'reason': 'update-full-backup-complete', 'run': saved['run']}))
    print('本日は更新時のfullバックアップが完了しているため、重複する日次退避を省きました', flush=True)
    return True


######################################################################################################################################################
# waiting_reboots 関数
# 保留時と起動IDが同じ機器だけ、個別の承認と保護先の検査を経て再起動する。
# @param  settings           : 現在の接続設定
# @param  state              : 再起動待ち記録
# @return なし
# @note   復帰を確認したホストだけ待ち一覧から除く。
######################################################################################################################################################
def waiting_reboots(settings, state):
    from backup.backup_store import unmount_store
    path = state / 'update-reboots-waiting.json'
    if not path.exists():
        print('保護対象の再起動待ちはありません', flush=True)
        return
    saved = json.loads(path.read_text())
    if not set(saved['hosts']).issubset({'pve-04', 'pve-05'}):
        raise SetupError('再起動待ちの対象が許可範囲外です')
    remote = Remote(settings)
    for name in list(saved['hosts']):
        item = saved['hosts'][name]
        previous = item.get('boot_id')
        if previous is None:
            item['boot_id'] = previous = boot_id(remote, name)
            private_write(path, json.dumps(saved))
        if boot_id(remote, name) == previous:
            approve_reboot(name)
            unmount_store(settings)
            protected(remote, settings, name)
            if boot_id(remote, name) == previous:
                remote.run(name, 'systemd-run --unit=linux-update-reboot --on-active=30s /usr/bin/systemctl reboot\n')
        wait_boot(remote, name, previous)
        protected(remote, settings, name)
        summary = state / 'update-complete.json'
        if summary.is_file() and not summary.is_symlink():
            plan = json.loads(summary.read_text())
            row = plan['hosts'].get(name, {})
            if item.get('run') and item['run'] == plan['run'] and row.get('packages') and row.get('reboot'):
                row.update(boot_id=previous, recovered=True)
                plan['complete'] = [host for host in ORDER if host == name or host in plan['complete']]
                private_write(summary, json.dumps(plan))
        del saved['hosts'][name]
        private_write(path, json.dumps(saved))
    path.unlink()
