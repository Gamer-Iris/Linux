######################################################################################################################################################
# ファイル   : incident_isolation.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""信頼できるクラスタ機のコンソールから、所有する3VMのNICだけを切り離す。"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time




INVENTORY = Path('/var/lib/linux-setup/recovery.json')
SHARED = Path('/etc/pve/priv')
STATE = Path('/var/lib/linux-incident')
TARGETS = ((201, 'pve-02'), (301, 'pve-03'), (101, 'pve-01'))


######################################################################################################################################################
# measured 関数
# 物理機での記録処理を停止操作から切り離す。
######################################################################################################################################################
def measured(number, **facts):
    try:
        if __package__:
            from security.controller_state import observation
        else:
            from controller_state import observation
        if number == 'R09-01':
            facts['production'] = int(Path('/var/lib/linux-setup/game-production').exists())
        observation(number, facts)
    except Exception:
        return


######################################################################################################################################################
# api 関数
# PVEのローカルAPIで固定対象を操作し、応答を画面へ出さない。
######################################################################################################################################################
def api(action, path, *args):
    result = subprocess.run(['pvesh', action, path, *args, '--output-format', 'json'], capture_output=True, timeout=5 if '/agent/' in path else 15 if path.endswith('/config') else 120)
    if result.returncode:
        raise ValueError('PVE API failed')
    return json.loads(result.stdout) if result.stdout.strip() else None


######################################################################################################################################################
# inspect_one 関数
# 誤ったVMへ隔離や再接続を行わないよう台別に確認する。
######################################################################################################################################################
def inspect_one(owner, vmid, enroll=False):
    rows = api('get', '/cluster/resources', '--type', 'vm')
    matches = [row for row in rows if row.get('vmid') == vmid]
    if len(matches) != 1 or matches[0].get('type') != 'qemu':
        raise ValueError('VM target mismatch')
    node = matches[0]['node']
    if node not in dict(TARGETS).values() or vmid != 101 and node != dict(TARGETS)[vmid]:
        raise ValueError('VM location')
    config = api('get', f'/nodes/{node}/qemu/{vmid}/config', '--current', '1')
    if config.get('description', '').rstrip('\n') != 'linux-setup-' + owner or config.get('name') != 'ubuntu-' + str(vmid):
        raise ValueError('VM owner mismatch')
    if [key for key in config if re.fullmatch(r'net\d+', key)] != ['net0']:
        raise ValueError('VM NIC mismatch')
    if any(key.startswith(('hostpci', 'usb', 'virtiofs')) or key in ('args', 'hookscript', 'cicustom') for key in config):
        raise ValueError('VM untracked connection')
    nic = config['net0']
    if not re.match(r'(?i)^virtio=(?:[0-9a-f]{2}:){5}[0-9a-f]{2},', nic) or 'bridge=vmbr0' not in nic.split(','):
        raise ValueError('VM NIC')
    if not enroll and normal(nic) != json.loads(INVENTORY.read_text())['vms'][str(vmid)]['net0']:
        raise ValueError('VM MAC mismatch')
    return {'vmid': vmid, 'node': node, 'net0': nic, 'digest': config['digest'], 'onboot': bool(config.get('onboot'))}


######################################################################################################################################################
# normal 関数
# 通信の切断指定だけを取り除く。
######################################################################################################################################################
def normal(nic):
    return ','.join(part for part in nic.split(',') if not part.startswith('link_down='))


######################################################################################################################################################
# inspect 関数
# 応答のない対象を未完了のまま残す。
######################################################################################################################################################
def inspect(owner):
    result = []
    for vmid, _ in TARGETS:
        try:
            result.append(inspect_one(owner, vmid))
        except Exception:
            print(f'{vmid} 所有・接続の確認が未完了です')
    return result


######################################################################################################################################################
# guest 関数
# ゲストの固定された保護処理だけを呼び出し、応答本文を外へ出さない。
######################################################################################################################################################
def guest(node, vm, action, wait=False):
    endpoint = f'/nodes/{node}/qemu/{vm}/agent/exec'
    for attempt in range(90 if wait else 1):
        try:
            process = api('create', endpoint, '--command', '/usr/bin/python3', '--command', '/var/lib/linux-recovery/recovery_guest.py', '--command', action)
            break
        except Exception:
            if not wait or attempt == 89:
                raise
            time.sleep(2)
    for _ in range({'backup': 21600, 'activate': 1800}.get(action, 60)):
        status = api('get', endpoint + '-status', '--pid', str(int(process['pid'])))
        if status.get('exited'):
            if status.get('exitcode') != 0:
                raise ValueError('guest action')
            return
        time.sleep(1)
    raise ValueError('guest timeout')


######################################################################################################################################################
# blocked 関数
# いずれかの機器に隔離記録があれば再起動を拒否する。
######################################################################################################################################################
def blocked():
    return (STATE / 'blocked').exists() or any(SHARED.glob('linux-incident-*'))


######################################################################################################################################################
# mark 関数
# 切断操作を待たせずに隔離の世代を残す。
######################################################################################################################################################
def mark(clear_local=True):
    token = socket.gethostname().split('.')[0] + '-' + str(time.time_ns())
    path = SHARED / ('linux-incident-' + token)
    try:
        path.write_text(token)
        if path.read_text() != token:
            raise OSError('marker')
        if clear_local:
            (STATE / 'blocked').unlink(missing_ok=True)
    except OSError:
        (STATE / 'blocked').write_text(token)
        raise
    return path


######################################################################################################################################################
# disconnect 関数
# 失効処理を待たず、照合できたVMの通信だけを順に止める。
######################################################################################################################################################
def disconnect(item):
    args = ['--net0', normal(item['net0']) + ',link_down=1', '--onboot', '0', '--digest', item['digest']]
    api('set', f"/nodes/{item['node']}/qemu/{item['vmid']}/config", *args)


######################################################################################################################################################
# network_lock 関数
# 復元処理と同じ101所有機の排他を最長5秒だけ待つ。
######################################################################################################################################################
@contextmanager
def network_lock():
    import fcntl
    fd = os.open('/run/linux-restore-network.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        deadline = time.monotonic() + 5
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError('復元の排他を取得できません')
                time.sleep(0.1)
        yield
    finally:
        os.close(fd)


######################################################################################################################################################
# cut 関数
# 連絡できる機器から切断し、ほかの機器の失敗で中断しない。
######################################################################################################################################################
def cut(rows, failed):
    for item in rows:
        if 'link_down=1' in item['net0'].split(',') and not item.get('onboot'):
            continue
        try:
            disconnect(item)
        except Exception:
            failed.append(str(item['vmid']))


######################################################################################################################################################
# locked_step 関数
# 101所有機で再照合から書込みまでを行い、接続元が停止しても排他を保つ。
######################################################################################################################################################
def locked_step(control, owner, request):
    with network_lock():
        if control.location() != control.LOCAL or owner != request['owner']:
            raise ValueError('101 owner changed')
        action = request['action']
        if action == 'cut':
            failed = []
            try:
                mark(clear_local=False)
            except OSError:
                failed.append('禁止印')
            cut(inspect(owner), failed)
            rows = inspect(owner)
            if failed or len(rows) != 3 or any('link_down=1' not in row['net0'].split(',') or row['onboot'] for row in rows):
                raise ValueError('隔離未確認')
            if control.location() != control.LOCAL:
                raise ValueError('101 moved')
            return rows
        marks = {p.name for p in SHARED.iterdir() if p.name.startswith('linux-incident-')}
        if marks != set(request['held']) or (STATE / 'blocked').exists():
            raise ValueError('new isolation')
        if action == 'clear':
            if not marks or control.MAINT.exists():
                raise ValueError('isolation missing')
            for name in marks:
                (SHARED / name).unlink()
            return
        if not request['maintenance']:
            control.permitted({SHARED / name for name in marks} or None)
        elif not control.MAINT.exists() or control.MOVE.exists() or marks:
            raise ValueError('maintenance')
        path = request['path']
        match = re.fullmatch(r'/nodes/(pve-0[123])/qemu/(101|201|301)/(config|status/start|status/shutdown|migrate)', path)
        if not match or action != ('set' if match[3] == 'config' else 'create'):
            raise ValueError('operation')
        row = inspect_one(owner, int(match[2]))
        if row['node'] != match[1] or control.location() != control.LOCAL:
            raise ValueError('location')
        args = request['args']
        if action == 'create':
            allowed = {'status/start': [], 'status/shutdown': ['--timeout', '180'], 'migrate': ['--target', 'pve-01', '--online', '0']}
            if match[2] != '101' or list(args) != allowed[match[3]] or request['maintenance']:
                raise ValueError('task')
        else:
            fields = dict(zip(args[::2], args[1::2], strict=True))
            if len(fields) * 2 != len(args) or fields.pop('--digest', None) != row['digest']:
                raise ValueError('digest')
            if not fields or set(fields) - {'--net0', '--onboot', '--smbios1'} or fields.get('--onboot', '0') not in ('0', '1'):
                raise ValueError('config')
            if '--net0' in fields and fields['--net0'] not in (normal(row['net0']), normal(row['net0']) + ',link_down=1'):
                raise ValueError('NIC')
            if '--smbios1' in fields:
                vm = control.plan(owner)['vms']['101']
                if match[2] != '101' or fields['--smbios1'] not in (vm['smbios1'], vm['smbios1'] + ',product=LinuxRecovery'):
                    raise ValueError('identity')
            if request['maintenance'] and (match[2] != '101' or set(fields) != {'--onboot'}):
                raise ValueError('maintenance')
        if marks != {p.name for p in SHARED.iterdir() if p.name.startswith('linux-incident-')} or (STATE / 'blocked').exists():
            raise ValueError('new isolation')
        return api(action, path, *args)


######################################################################################################################################################
# network_step 関数
# 固定したホスト鍵で101の所有機に依頼し、応答が途切れたら完了扱いにしない。
######################################################################################################################################################
def network_step(action, path='', *args, held=(), maintenance=False):
    if __package__:
        from security import controller_recovery as control
    else:
        import controller_recovery as control
    node = control.location()
    owner = (control.BASE / 'cluster-owner').read_text().strip()
    request = dict(owner=owner, action=action, path=path, args=args, held=sorted(p.name for p in held or ()), maintenance=maintenance)
    if node == control.LOCAL:
        return locked_step(control, owner, request)
    result = subprocess.run(
        [*control.ssh(node), 'python3', '-B', control.SCRIPT, 'network-step'],
        input=json.dumps(request).encode(), capture_output=True, timeout=180, check=True
    )
    return json.loads(result.stdout)


######################################################################################################################################################
# reconnect 関数
# 全機の外部遮断を確認した誤操作に限り、管理通信を段階的に戻す。
######################################################################################################################################################
def reconnect(owner, recovery):
    data = recovery.plan(owner)
    recovery.members(False)
    moved = json.loads(recovery.MOVE.read_text()) if recovery.MOVE.exists() else None
    if moved and (moved['stage'] != 'away' or moved['owner'] != owner or moved['node'] not in recovery.HOSTS[1:]):
        raise ValueError('interrupted move')
    target = moved['node'] if moved else 'pve-01'
    targets = (*TARGETS[:2], (101, target))
    if recovery.MAINT.exists() or not blocked():
        raise ValueError('recovery state')
    held = set(SHARED.glob('linux-incident-*'))
    local = STATE / 'blocked'
    token = local.read_text() if local.exists() else None
    if not held or input('誤操作・外部遮断・101の停止理由と起動可否を確認した場合だけ RECONNECT: ') != 'RECONNECT':
        raise ValueError('approval')
    recovery.peer('pve-01', 'revoke')
    for vm, node in targets:
        row = inspect_one(owner, vm)
        if row['node'] != node or row['onboot'] or 'link_down=1' not in row['net0'].split(','):
            raise ValueError('location')
        started = vm == 101 and recovery.reconnect_start(data, node, held)
        guest(node, vm, 'hold', wait=bool(started))
    started_at = time.time()
    order = []
    for vm, node in (targets[2], *targets[:2]):
        row = inspect_one(owner, vm)
        if (local.read_text() if local.exists() else None) != token or held != set(SHARED.glob('linux-incident-*')):
            raise ValueError('new isolation')
        network_step('set', f'/nodes/{node}/qemu/{vm}/config', '--net0', data['vms'][str(vm)]['net0'], '--digest', row['digest'], held=held)
        order.append(vm)
    recovery.verify(target, releasing=True)
    guest(target, 101, 'activate')
    for vm, node in (targets[:2] if moved else targets):
        row = inspect_one(owner, vm)
        if (local.read_text() if local.exists() else None) != token or held != set(SHARED.glob('linux-incident-*')) or row['net0'] != data['vms'][str(vm)]['net0']:
            raise ValueError('new isolation')
        network_step('set', f'/nodes/{node}/qemu/{vm}/config', '--onboot', '1', '--digest', row['digest'], held=held)
        if not moved:
            guest(node, vm, 'release')
    if (local.read_text() if local.exists() else None) != token:
        raise ValueError('new isolation')
    network_step('clear', held=held)
    if (local.read_text() if local.exists() else None) != token:
        raise ValueError('new isolation')
    local.unlink(missing_ok=True)
    recovery.clear_blocks()
    if not moved:
        guest('pve-01', 101, 'backup')
    rows = inspect(owner)
    changes = [row['vmid'] for row in rows if row['net0'] != data['vms'][str(row['vmid'])]['net0']]
    measured(
        'R09-02', reason='mistake', order=order, location=target, reconnect_at=started_at,
        nic_changes=changes if len(rows) == len(targets) else None,
        onboot=next((int(row['onboot']) for row in rows if row['vmid'] == 101), None)
    )
    print('復帰を確認しました。公開には改めて承認が必要です。')


######################################################################################################################################################
# save 関数
# 証拠を追記せず、所有者だけが読める新規ファイルへ保存する。
######################################################################################################################################################
def save(path, content):
    with path.open('xb') as output:
        os.chmod(path, 0o600)
        output.write(content)
        output.flush()
        os.fsync(output.fileno())


######################################################################################################################################################
# revoke 関数
# 電源断のVMにも有効な印を先に失効させ、各VMの印の削除も確認する。
######################################################################################################################################################
def revoke(targets=TARGETS):
    mark = Path('/var/lib/linux-setup/game-production')
    failed = False
    try:
        mark.unlink(missing_ok=True)
        os.sync()
        if mark.exists() or mark.is_symlink():
            failed = True
    except Exception:
        failed = True
    for vmid, node in targets:
        endpoint = f'/nodes/{node}/qemu/{vmid}/agent/exec'
        try:
            process = api('create', endpoint, '--command', '/usr/bin/python3', '--command', '/etc/linux-node-guard/runtime.py', '--command', 'revoke')
            for _ in range(4):
                status = api('get', endpoint + '-status', '--pid', str(int(process['pid'])))
                if status.get('exited'):
                    break
                time.sleep(1)
            if not status.get('exited') or status.get('exitcode') != 0:
                failed = True
        except Exception:
            failed = True
    return not failed


######################################################################################################################################################
# isolate 関数
# 禁止印を立ててworkerから切断し、101の所有機で再切断と照合を行う。
######################################################################################################################################################
def isolate(owner):
    if not sys.stdin.isatty() or input('201・301・101の全通信・自動起動を止めます。ISOLATE: ') != 'ISOLATE':
        raise ValueError('isolation not confirmed')
    failed = []
    folder = STATE / (str(time.time_ns()) + '-' + owner)
    try:
        mark()
    except Exception:
        failed.append('禁止印')
    marked = not failed
    marked_at = time.time()
    before = inspect(owner)
    cut(before, failed)
    first_cut = time.time()
    try:
        folder.mkdir(mode=0o700)
        save(folder / 'before.json', json.dumps({'owner': owner, 'vms': before}).encode())
    except OSError:
        print('隔離前の記録が未確認です', file=sys.stderr)
    try:
        after = network_step('cut')
        final_cut = time.time()
    except Exception:
        failed.append('101所有機での最終切断は未確認。外側も遮断して再実行してください')
        final_cut = None
        after = inspect(owner)
    cut_at = time.time()
    revoked = revoke([(r['vmid'], r['node']) for r in before])
    revoked_at = time.time()
    for row in before:
        try:
            guest(row['node'], row['vmid'], 'hold')
        except Exception:
            failed.append(str(row['vmid']) + ' 許可失効')
    if socket.gethostname().split('.')[0] in ('pve-02', 'pve-03'):
        try:
            recovery.peer('pve-01', 'revoke')
        except Exception:
            failed.append('01許可失効待ち')
    if len(before) != 3 or len(after) != 3 or any('link_down=1' not in row['net0'].split(',') or row.get('onboot') for row in after):
        failed.append('NIC・起動禁止')
    if not revoked:
        failed.append('公開停止')
    prior = {row['vmid']: row for row in before}
    changed = [row['vmid'] for row in after if row['vmid'] in prior and normal(row['net0']) != normal(prior[row['vmid']]['net0'])]
    links = [row['vmid'] for row in after if 'link_down=1' in row['net0'].split(',') and not row.get('onboot')]
    observed = dict(
        block_before=marked or None, link_down=links if len(after) == 3 else None, partial=failed,
        identity_errors=changed if changed or len(before) == len(after) == 3 else None,
        revoked=revoked if len(before) == 3 else None, cut_at=cut_at, revoked_at=revoked_at,
        marked_at=marked_at, first_cut=first_cut, final_cut=final_cut,
        auto_start=sum(bool(row.get('onboot')) for row in after) if len(after) == 3 else None
    )
    if failed:
        print('未完了 ' + '、'.join(failed), file=sys.stderr)
    try:
        save(folder / ('partial.json' if failed else 'isolated.json'), json.dumps(after).encode())
        for name, args in [('host-journal', ['journalctl', '--since=-24h', '--no-pager']), ('pve-tasks', ['pvesh', 'get', '/cluster/tasks', '--output-format', 'json'])]:
            result = subprocess.run(args, capture_output=True, timeout=120)
            if result.returncode:
                raise ValueError('isolation completed but evidence incomplete')
            save(folder / (name + '.txt'), result.stdout)
            if name == 'pve-tasks':
                rows = json.loads(result.stdout)
                observed['retries'] = sum(
                    row['type'] == 'qmstart' and str(row['id']) in ('101', '201', '301') and row['starttime'] >= cut_at for row in rows
                )
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print('遮断後の証拠が未確認です', file=sys.stderr)
    measured('R09-01', **observed)
    if failed:
        raise ValueError('未完了 ' + '、'.join(failed))
    print('3VMを切断しました。誤操作の場合だけ incident-isolate --release で復帰できます。')


######################################################################################################################################################
# main 関数
# 信頼できるクラスタ3機のrootだけが操作できる。
######################################################################################################################################################
def main():
    global recovery
    if __package__:
        from security import controller_recovery as recovery
    else:
        import controller_recovery as recovery
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', nargs='?', default='incident-isolate')
    parser.add_argument('--release', action='store_true')
    args = parser.parse_args()
    if os.geteuid() != 0 or recovery.LOCAL not in recovery.HOSTS:
        raise ValueError('trusted PVE console')
    owner = Path('/var/lib/linux-setup/cluster-owner').read_text().strip()
    if not re.fullmatch('[a-f0-9-]{36}', owner) or STATE.is_symlink():
        raise ValueError('cluster owner')
    os.umask(0o077)
    STATE.mkdir(mode=0o700, exist_ok=True)
    if args.action == 'network-step' and not args.release:
        recovery.plan(owner)
        print(json.dumps(locked_step(recovery, owner, json.load(sys.stdin))))
    elif args.action == 'incident-isolate':
        if args.release:
            if not sys.stdin.isatty():
                raise ValueError('console')
            recovery.execute(owner, 'incident-release')
        else:
            isolate(owner)
    elif not args.release and args.action != 'incident-release':
        recovery.execute(owner, args.action)
    else:
        raise ValueError('action')


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        if type(error) is ValueError:
            print(str(error), file=sys.stderr)
        raise SystemExit('操作未完了。起動を繰り返さず、隔離時は外側も遮断し各NICと記録を確認してください')
