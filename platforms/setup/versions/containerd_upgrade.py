######################################################################################################################################################
# ファイル   : containerd_upgrade.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Apply a reviewed containerd patch to the three Kubernetes VMs in sequence."""
import hashlib
from pathlib import Path
import json
import re
import sys

import yaml
from apps import SETTINGS, kubectl
from core.automation_runtime import private_write
from backup.backup_operations import new_run; from backup.backup_operations import run_backup
from core.operations_runtime import Remote
from security.ssh_keys import SetupError; from security.ssh_keys import with_values
from maintenance.update_operations import ceph; from maintenance.update_operations import drain_node; from maintenance.update_operations import update_lock
from core.version_lock import read_lock

ROOT = Path(__file__).resolve().parents[3]




NODES = ('ubuntu-201', 'ubuntu-301', 'ubuntu-101')


######################################################################################################################################################
# target_version 関数
# 採用版が現在と同じmajor/minorの上位patchで、他の固定版が同じことを確認する。
# @param  settings           : 現在の設定
# @param  lock               : 対応範囲を確認済みの版固定ファイル
# @return 値                  : 採用するcontainerdのパッケージ版
# @error 下位patch、別系列、未確認の対応範囲、他の部品との同時変更。
######################################################################################################################################################
def target_version(settings, lock):
    old = settings['versions']['containerd']
    target = lock['versions']['containerd']
    pattern = r'(\d+)\.(\d+)\.(\d+)(?:-\d+~ubuntu\.24\.04~noble)?'
    before, after = re.fullmatch(pattern, old), re.fullmatch(pattern, target)
    if not before or not after or before.groups()[:2] != after.groups()[:2] or int(after[3]) < int(before[3]):
        raise SetupError('containerdは同じmajor/minorの確認済みpatchだけを更新できます')
    if lock.get('compatibility', {}).get('status') != 'official-ranges-reviewed':
        raise SetupError('固定版の対応範囲が未確認です')
    if any(settings['versions'].get(k) != v for k, v in lock['versions'].items() if k != 'containerd') or any(settings['kubernetes'].get(k) != v for k, v in lock['kubernetes'].items()):
        raise SetupError('containerd以外の版変更を同時に適用できません')
    return target


######################################################################################################################################################
# install_script 関数
# 指定nodeで版を照合し、必要な場合だけ更新する遠隔実行用スクリプトを作る。
# @param  node               : 更新対象のKubernetes VM名
# @param  old                : 計画作成時の版
# @param  target             : 採用版
# @return 値                  : holdの復帰、再起動、CRI確認を含むスクリプト
######################################################################################################################################################
def install_script(node, old, target):
    if node not in NODES:
        raise SetupError('containerdの更新対象が違います')
    from pathlib import Path
    import base64
    lock = read_lock()
    if target != lock['versions']['containerd']:
        raise SetupError('containerdの導入版が固定した配布物と違います')
    source = (ROOT / 'platforms/setup/bootstrap/containerd_install.py').read_bytes()
    payload = base64.b64encode(source).decode()
    fixed = base64.b64encode(json.dumps(lock).encode()).decode()
    script = 'set -euo pipefail\n[ "$(hostname -s)" = "$NODE" ]\npython3 - <<\'PY\'\n'
    script += 'import base64,json\nnamespace={"__name__":"runtime_installer"}\n'
    script += 'exec(base64.b64decode(' + repr(payload) + '),namespace)\n'
    script += 'namespace["install"](json.loads(base64.b64decode(' + repr(fixed) + ')),old=' + repr(old) + ')\nPY\n'
    return with_values(script, NODE=node)


######################################################################################################################################################
# upgrade 関数
# 完全バックアップと対話確認の後に3台を順次更新し、中断時は保存計画から再開する。
# @param  settings           : 現在の設定
# @param  state              : 運用・復元検査と更新計画の保存先
# @return なし
# @note   採用版と一致する場合は更新せず戻る。
# @error 現設定の復元検査不足、確認拒否、計画不一致、退避や健康検査の失敗。
######################################################################################################################################################
def upgrade(settings, state):
    pending = state / 'containerd-pending.json'
    target = target_version(settings, read_lock())
    current = SETTINGS.read_bytes()
    if pending.exists():
        plan = json.loads(pending.read_text(encoding='utf-8'))
        if target != plan['target'] or hashlib.sha256(current).hexdigest() not in (plan['before'], plan['after']):
            raise SetupError('containerd更新中に固定版または設定が変わりました')
    else:
        from operations import verify_configuration
        verify_configuration(settings, state)
        ready = state / 'operations-ready'
        if not ready.is_file() or json.loads(ready.read_text(encoding='utf-8'))['settings_sha256'] != hashlib.sha256(current).hexdigest():
            raise SetupError('現設定でoperationsと復元検査を完了してください')
        if settings['versions']['containerd'] == target:
            print('containerdは採用版と一致しています')
            return
        if not sys.stdin.isatty() or input('3台のcontainerdを確認済みpatchへ順番に更新する場合は UPDATE と入力してください: ') != 'UPDATE':
            raise SetupError('containerdの更新を中止しました')
        backup = run_backup(settings, state, full=True)
        revised = yaml.safe_load(current)
        revised['versions']['containerd'] = target
        content = yaml.safe_dump(revised, allow_unicode=True, sort_keys=False).encode()
        private_write(state / 'containerd-settings.yml', content)
        plan = {
            'run': new_run(), 'old': settings['versions']['containerd'], 'target': target, 'backup': backup,
            'before': hashlib.sha256(current).hexdigest(), 'after': hashlib.sha256(content).hexdigest(), 'complete': [], 'nodes': {}
        }
        private_write(pending, json.dumps(plan))

    ##################################################################################################################################################
    # save 関数
    # nodeごとの退避状態と完了記録を、再開できるよう所有者限定で保存する。
    # @return なし
    ##################################################################################################################################################
    def save():
        private_write(pending, json.dumps(plan))
    update_lock(state, plan['run'])
    remote = Remote(settings)
    for node in NODES:
        if node in plan['complete']:
            continue
        ceph(remote)
        item = plan['nodes'].setdefault(node, {})
        if not drain_node(node, item, save, scheduled=False):
            raise SetupError('Podの退避が完了していません')
        remote.run(node, install_script(node, plan['old'], target), timeout=1800)
        kubectl('wait', '--for=condition=Ready', 'node/' + node, '--timeout=900s')
        kubectl('uncordon', node)
        plan['complete'].append(node)
        save()
    ceph(remote)
    from maintenance.health_operations import wait_healthy
    wait_healthy(settings, state)
    content = (state / 'containerd-settings.yml').read_bytes()
    if hashlib.sha256(content).hexdigest() != plan['after']:
        raise SetupError('保存した更新設定が一致しません')
    private_write(SETTINGS, content)
    private_write(state / 'current-settings.yml', content)
    (state / 'operations-ready').unlink(missing_ok=True)
    private_write(state / 'containerd-complete.json', json.dumps(plan))
    update_lock(state, plan['run'], release=True)
    pending.unlink()
    (state / 'containerd-settings.yml').unlink()
    print('3台のcontainerdを更新しholdを確認しました。operationsで復元検査を更新してください')
