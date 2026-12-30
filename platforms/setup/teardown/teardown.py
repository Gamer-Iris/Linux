######################################################################################################################################################
# ファイル   : teardown.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

from pathlib import Path
import sys
import argparse
import contextlib
import json
import os
import shlex
import subprocess
import tempfile

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

import yaml
from security.ssh_keys import SetupError; from security.ssh_keys import load_hosts; from security.ssh_keys import register_by_web_shell
from security.ssh_keys import askpass_environment
from security.ssh_client import select_ssh
from tools.collect_keys import private_directory, ssh, key_state, verify_files
from teardown.teardown_rules import CLUSTER_NODES; from teardown.teardown_rules import volume_identifiers
from core import operation_receipts

ROOT = Path(__file__).resolve().parents[3]







HERE = Path(__file__).resolve().parents[1]
PHYSICAL = tuple(f'pve-0{index}' for index in range(1, 7))


######################################################################################################################################################
# exclusive 関数
# OSの排他を終了時に解放し、同じ解体記録での同時実行を拒否する。
######################################################################################################################################################
@contextlib.contextmanager
def exclusive(folder):
    path = folder / 'running.lock'
    if path.is_symlink():
        raise SetupError('解体の排他ファイルにリンクは使えません')
    with path.open('a+b') as handle:
        handle.seek(0)
        if handle.read(1) == b'':
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


######################################################################################################################################################
# save 関数
# 中断しても直前の完了記録が残るよう、所有者限定のJSONを置き換える。
######################################################################################################################################################
def save(path, data):
    temporary = path.with_suffix('.new')
    if temporary.is_symlink() or path.is_symlink():
        raise SetupError('解体記録にリンクは使えません')
    descriptor, staging = tempfile.mkstemp(dir=path.parent, prefix=temporary.name + '.')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
            json.dump(data, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(staging, path)
    finally:
        if os.path.exists(staging):
            os.unlink(staging)


######################################################################################################################################################
# script_for 関数
# 登録済みの対象検査と単一操作を、接続先の標準入力へ渡す本文にまとめる。
######################################################################################################################################################
def script_for(payload):
    sources = [((ROOT / {'proxmox_checks.py': 'platforms/setup/bootstrap/proxmox_checks.py', 'teardown_rules.py': 'platforms/setup/teardown/teardown_rules.py', 'teardown_remote.py': 'platforms/setup/teardown/teardown_remote.py'}[name])).read_text(encoding='utf-8') for name in ('proxmox_checks.py', 'teardown_rules.py', 'teardown_remote.py')]
    program = 'import json\nscope={"__name__":"teardown_worker"}\n'
    for source in sources:
        program += 'exec(compile(' + repr(source) + ',"teardown","exec"),scope)\n'
    program += 'print(json.dumps(scope["operate"](' + repr(payload) + ')))\n'
    return "set -eu\npython3 - <<'LINUX_TEARDOWN_PROGRAM'\n" + program + 'LINUX_TEARDOWN_PROGRAM\n'


######################################################################################################################################################
# key_options 関数
# この構築で回収した鍵と接続先記録だけを使うSSH引数を作る。
######################################################################################################################################################
def key_options(keys, host):
    return ['-i', str(keys / host['name'] / 'id_ed25519'), '-o', 'StrictHostKeyChecking=yes', '-o', 'BatchMode=yes', '-o', 'PreferredAuthentications=publickey']


######################################################################################################################################################
# call 関数
# 通常は新鍵とsudo、ユーザーを戻す最終操作だけは初回と同じroot認証を使う。
######################################################################################################################################################
def call(binary, host, keys, state, payload):
    script = script_for(payload)
    if payload['action'] == 'finish' and host['name'] in ('pve-04', 'pve-05'):
        register_by_web_shell(host, '', command=script)
        return {'status': 'restored', 'name': host['name']}
    if payload['action'] == 'finish' and host['name'] in CLUSTER_NODES:
        with tempfile.TemporaryDirectory(dir=state) as temporary:
            work = Path(temporary)
            private_directory(work)
            env = askpass_environment(work, host['root_password'])
            options = ['-o', 'StrictHostKeyChecking=yes', '-o', 'PreferredAuthentications=password', '-o', 'PubkeyAuthentication=no']
            result = ssh(binary, host, key_state(keys) / 'known_hosts', script, options, env, root=True)
    else:
        options = key_options(keys, host)
        # sudoの認証確認と本体を分け、NOPASSWDでも秘密をシェル本文として読ませない。
        probe = ssh(binary, host, key_state(keys) / 'known_hosts', 'if sudo -kn true; then echo no; else echo yes; fi\n', options).strip()
        if probe not in (b'yes', b'no'):
            raise SetupError('sudoの認証方式を確認できません')
        text = host['password'] + '\n' + script if probe == b'yes' else script
        command = "sudo -k -S -p '' bash -s" if probe == b'yes' else 'sudo -n bash -s'
        result = ssh(binary, host, key_state(keys) / 'known_hosts', text, options, command=command)
    return json.loads(result)


######################################################################################################################################################
# steps 関数
# VM、Ceph、クラスタ、共通設定の順に、再開可能な1操作ずつを列挙する。
######################################################################################################################################################
def steps(plan, snapshots):
    result = []
    for vm in sorted(plan['proxmox']['vms'], key=lambda item: item['vmid'] == 101):
        result.append((vm['node'], 'remove-vm', {'vmid': vm['vmid']}))
    result.extend((name, 'remove-daemon', {'kind': 'mds'}) for name in CLUSTER_NODES)
    result.append(('pve-01', 'remove-fs', {}))
    result.append(('pve-01', 'remove-pool', {'pool': plan['storage']['rbd_pool']}))
    result.extend((name, 'remove-daemon', {'kind': 'mgr'}) for name in CLUSTER_NODES)
    result.append(('pve-01', 'remove-pool', {'pool': '.mgr'}))
    result.extend((name, 'remove-osd', {'osd': snapshots[name]['osd']}) for name in CLUSTER_NODES)
    result.extend((name, 'remove-daemon', {'kind': 'mon'}) for name in ('pve-03', 'pve-02'))
    result.extend((name, 'purge', {}) for name in ('pve-03', 'pve-02', 'pve-01'))
    result.extend((name, 'mark-storage-removed', {}) for name in CLUSTER_NODES)
    result.extend((name, 'restore-pve', {}) for name in ('pve-03', 'pve-02', 'pve-01'))
    result.extend((name, 'finish', {}) for name in ('pve-06', 'pve-05', 'pve-04', 'pve-03', 'pve-02', 'pve-01'))
    return result


######################################################################################################################################################
# validate_plan 関数
# 保存されたdisk・VM・接続先を、現在の設定と完全に照合する。
######################################################################################################################################################
def validate_plan(plan, settings, hosts):
    identity = [{field: host[field] for field in ('name', 'ip', 'user')} for host in hosts]
    if plan['hosts'] != identity or plan['proxmox'] != settings['proxmox'] or plan['storage'] != settings['storage'] or plan['network'] != settings['network']:
        raise SetupError('構築時の対象と現在の設定が違います。記録を書き換えず停止してください')


######################################################################################################################################################
# register_maintenance 関数
# 見送りの登録失敗は値を表示せず警告し、解体の安全確認と実行を続ける。
######################################################################################################################################################
def register_maintenance(settings):
    from bootstrap.automation_gate import update
    try:
        update(settings, 'maintenance')
    except Exception:
        print('確認試験の見送りを登録できませんでした。作り直しの間、毎週の確認試験が失敗と通知されます。解体は続けます。', flush=True)


######################################################################################################################################################
# retire_writer 関数
# 解体再開時は最初に記録した鍵以外を削除対象にしない。
######################################################################################################################################################
def retire_writer(settings, saved, path):
    if (saved.get('completed') and 'writer' not in saved) or saved.get('writer_checked') or not settings['github'].get('enabled', True):
        return
    from core.automation_runtime import github_api
    from security.github_rules import deployment, receipt, retire
    config = settings['github']
    try:
        record = receipt(config, github_api)
        if record:
            if 'writer' not in saved:
                saved['writer'] = record
                save(path, saved)
            retire(config, github_api, deployment(settings, saved['baselines']), saved['writer'])
    except Exception:
        print('書込み鍵の解除は未確認です。再開時と再構築時に所有記録を照合します', flush=True)
        return
    saved['writer_checked'] = True
    save(path, saved)


######################################################################################################################################################
# execute_steps 関数
# 成功を確認した操作だけを記録し、失敗した操作から同じ対象で再開する。
######################################################################################################################################################
def execute_steps(saved, path, operation):
    pending = steps(saved['plan'], saved['snapshots'])
    for index, (name, action, extra) in enumerate(pending):
        if index < saved['completed']:
            continue
        identity = saved['baselines'][name]
        payload = dict(name=name, action=action, generation=identity['generation'], plan=saved['plan'], owner=saved['owner'], fsid=saved['fsid'], volume_ids=saved['volume_ids'], rebuild_key=saved['rebuild_key'], **extra)
        result = operation(name, payload)
        expected = 'restored' if action == 'finish' else 'ok'
        if result.get('status') != expected:
            raise SetupError('解体の完了を確認できませんでした')
        saved['completed'] = index + 1
        save(path, saved)
        print(f'{name}: {action} 完了（{index + 1}/{len(pending)}）')


######################################################################################################################################################
# verify_authentication 関数
# 削除の承認前に、6台で現在のパスワードによるPAM認証を確かめる。
######################################################################################################################################################
def verify_authentication(binary, hosts, keys):
    for host in hosts[:6]:
        user = shlex.quote(host['user'])
        body = f'test "$(id -un)" = {user} && test "$(id -u)" -ne 0 && exec su -s /bin/sh -c /usr/bin/true -- {user}'
        try:
            ssh(binary, host, key_state(keys) / 'known_hosts', host['password'] + '\n', key_options(keys, host), command='bash -c ' + shlex.quote(body))
        except SetupError as error:
            raise SetupError(host['name'] + ': 現在の設定で認証できません。設定を取り直してください。削除は始めていません') from error


######################################################################################################################################################
# main 関数
# 作業PCから対象一覧を確認し、DELETEの承認後にOSを残して6台を戻す。
######################################################################################################################################################
def main():
    parser = argparse.ArgumentParser(description='作業PCで構築済み環境を解体する')
    parser.add_argument('--settings', required=True, type=Path)
    parser.add_argument('--keys', required=True, type=Path)
    parser.add_argument('--state', required=True, type=Path)
    args = parser.parse_args()
    keys, folder = args.keys.absolute(), args.state.absolute()
    if keys == folder or keys in folder.parents or folder in keys.parents:
        raise SetupError('解体記録と鍵は別のフォルダにしてください')
    private_directory(folder)
    settings = yaml.safe_load(args.settings.read_text(encoding='utf-8'))
    hosts = load_hosts(settings, ['proxmox', 'control_plane', 'workers'])
    if tuple(host['name'] for host in hosts[:6]) != PHYSICAL or len(hosts) != 9:
        raise SetupError('解体の接続先は固定の9台です')
    mapped = {host['name']: host for host in hosts}
    binary = select_ssh()
    state = key_state(keys)
    if (state / 'pending.json').exists():
        raise SetupError('鍵の回収を完了してから解体してください')
    receipt = json.loads((state / 'collected.json').read_text(encoding='utf-8'))
    identity = [{field: host[field] for field in ('name', 'ip', 'user')} for host in hosts]
    if receipt['hosts'] != identity:
        raise SetupError('回収済みの鍵と対象が違います')
    verify_files(keys, state / 'known_hosts', receipt['hashes'])
    with exclusive(state), exclusive(folder):
        if (state / 'pending.json').exists() or json.loads((state / 'collected.json').read_text(encoding='utf-8')) != receipt:
            raise SetupError('回収済みの鍵が変わっています')
        confirmation = operation_receipts.start(folder / 'receipts', 'teardown')
        path = folder / 'teardown.json'
        if path.exists():
            saved = json.loads(path.read_text(encoding='utf-8'))
            validate_plan(saved['plan'], settings, hosts)
        else:
            verify_authentication(binary, hosts, keys)
            baselines = {name: call(binary, mapped[name], keys, folder, {'name': name, 'action': 'inspect', 'storage_ids': [settings['storage']['rbd_pool'], settings['storage']['cephfs_name']]}) for name in PHYSICAL}
            if len({item['machine_id'] for item in baselines.values()}) != 6:
                raise SetupError('同じ機器が複数の対象になっています')
            first = baselines['pve-01']
            validate_plan(first['plan'], settings, hosts)
            controller = mapped['ubuntu-101']
            resources = json.loads(ssh(binary, controller, key_state(keys) / 'known_hosts', 'set -eu\ntrial="$HOME/.local/state/linux-setup/game-trial-cleanup.json"\ntest ! -e "$trial"\ntest ! -L "$trial"\nkubectl get pv -o json\n', key_options(keys, controller)))
            volume_ids = sorted(volume_identifiers(resources['items']))
            shared = {key: first[key] for key in ('plan', 'owner', 'fsid')}
            snapshots = {name: call(binary, mapped[name], keys, folder, dict(name=name, action='snapshot', generation=baselines[name]['generation'], volume_ids=volume_ids, **shared)) for name in CLUSTER_NODES}
            saved = dict(baselines=baselines, snapshots=snapshots, volume_ids=volume_ids, completed=0, rebuild_key=(keys / 'pve-06/id_ed25519.pub').read_text().strip(), **shared)
            try:
                cluster = json.loads(ssh(binary, controller, key_state(keys) / 'known_hosts', 'kubectl get namespace kube-system -o json\n', key_options(keys, controller)))
                machine_ids = {
                    name: ssh(binary, mapped[name], key_state(keys) / 'known_hosts', 'sha256sum /etc/machine-id\n', key_options(keys, mapped[name])).decode().split()[0]
                    for name in PHYSICAL
                }
                saved['confirmation'] = dict(cluster_uid=cluster['metadata']['uid'], machine_ids=machine_ids, fingerprints=operation_receipts.public_fingerprints(keys))
            except Exception:
                operation_receipts.warning()
            print('消すVM: 101 / 201 / 301。Cephとクラスタ: pve-01〜03。共通設定の復旧: pve-01〜06。')
            for name, item in baselines.items():
                print(f'{name}: 復旧するパス {item["files"]}件、削除する追加ソフト {item["packages"]}件')
            for name, item in baselines.items():
                for package in item.get('retained_packages', []):
                    print(name + ': 維持する既存ソフト ' + package['name'] + ' ' + package['before'] + ' → ' + package['after'])
                for entry in item.get('preexisting', []):
                    print(name + ': 構築前から存在 ' + entry['kind'] + ' ' + str(entry['count']) + '件')
            print('残すもの: OS、導入前の設定とソフト、対象外の機器、pve-06の新しい公開鍵1件、再開用の完了識別子。')
            if not sys.stdin.isatty() or input('上記のデータを削除して構築前へ戻す場合は DELETE と入力してください: ') != 'DELETE':
                raise SetupError('解体は開始していません')
            save(path, saved)
        try:
            from confirmation.recovery.confirmation_rebuild import before as confirmation_before
            controller = mapped['ubuntu-101']
            confirmation_before(folder, keys, lambda body: ssh(binary, controller, key_state(keys) / 'known_hosts', body, key_options(keys, controller)))
        except Exception:
            operation_receipts.warning()
        save(state / 'rebuild.json', {'folder': str(folder.resolve())})
        register_maintenance(settings)
        retire_writer(settings, saved, path)
        execute_steps(saved, path, lambda name, payload: call(binary, mapped[name], keys, folder, payload))
        operation_receipts.finish(
            confirmation, **saved.get('confirmation', {}), steps_total=len(steps(saved['plan'], saved['snapshots'])), steps_completed=saved['completed']
        )
        try:
            from confirmation.recovery.confirmation_rebuild import completed as confirmation_completed
            confirmation_completed(folder, confirmation)
        except Exception:
            operation_receipts.warning()
        print('解体が完了しました。設定を準備し、setup.mdの最初の手順から構築できます。pve-06の次回登録は回収した新しい鍵だけで行います。')


if __name__ == '__main__':
    try:
        main()
    except (SetupError, OSError, ValueError, KeyError, subprocess.SubprocessError, yaml.YAMLError):
        print('解体を停止しました。対象と記録を変えず、同じコマンドで再開してください。秘密の内容は表示しません', file=sys.stderr)
        raise SystemExit(1)
