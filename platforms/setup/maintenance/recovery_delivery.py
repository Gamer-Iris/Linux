######################################################################################################################################################
# ファイル   : recovery_delivery.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""初回構築と資材同期で同じ復旧手順を配布し、点検では照合だけ行う。"""
import base64
import hashlib
import json
from pathlib import Path
import re

from security import controller_recovery as recovery
from security.ssh_keys import with_values

ROOT = Path(__file__).resolve().parents[1]
PVE = '/var/lib/linux-setup'
VM = '/var/lib/linux-recovery'
UNIT = '/etc/systemd/system/pve-guests.service.d/linux-recovery.conf'
OLD = '[Service]\nExecStartPre=/usr/bin/python3 -B /var/lib/linux-setup/incident_isolation.py before-guests\n'
BOOT = r"""[Service]
ExecStartPre=/bin/bash -c 'until grep -Eq "quorate[^:]*:[[:space:]]*1" /etc/pve/.members; do sleep 2; done; if test -e /var/lib/linux-incident/blocked || compgen -G "/etc/pve/priv/linux-incident-*" >/dev/null || compgen -G "/etc/pve/priv/linux-101-*" >/dev/null; then echo "linux recovery marker: checking guest startup" >&2; /usr/bin/python3 -B /var/lib/linux-setup/incident_isolation.py before-guests || { touch /run/linux-recovery-blocked; echo "linux recovery marker: guest startup blocked" >&2; exit 1; }; fi'
"""
HOST = ('security/incident_isolation.py', 'security/controller_recovery.py', 'security/ceph_safety.py', 'security/controller_state.py')
GUEST = ('maintenance/recovery_guest.py', 'network/publication_guard.py')
SAFE = r"""
test ! -e /var/lib/linux-incident/blocked
if compgen -G '/etc/pve/priv/linux-incident-*' || compgen -G '/etc/pve/priv/linux-101-*'; then exit 1; fi
test "$(cat /var/lib/linux-setup/cluster-owner)" = "$OWNER"
test "$(ceph fsid)" = "$FSID"
"""


######################################################################################################################################################
# sources 関数
# 機密を含まない配布対象だけを固定パスに対応させる。
######################################################################################################################################################
def sources(physical):
    items = HOST if physical else GUEST
    folder = PVE if physical else VM
    result = {folder + '/' + Path(name).name: (ROOT / name).read_bytes() for name in items}
    if physical:
        result[UNIT] = BOOT.encode()
    return result


######################################################################################################################################################
# publish 関数
# 一時ファイルを同じ場所で置き換え、途中で空の処理を残さない。
######################################################################################################################################################
def publish(files):
    lines = ['umask 077']
    for path, body in files.items():
        mode = '644' if path.startswith(VM + '/') else '600'
        encoded = base64.b64encode(body).decode()
        commands = [
            f'tmp=$(mktemp {path}.XXXXXXXX)',
            f'printf %s {encoded} | base64 -d > "$tmp"',
            f'chmod {mode} "$tmp"',
            f'mv -fT "$tmp" {path}'
        ]
        lines.extend(commands)
    return '\n'.join(lines) + '\n'


######################################################################################################################################################
# distribute 関数
# 前回の機器識別と所有を照合し、構成・鍵と処理を同時に更新する。
######################################################################################################################################################
def distribute(data, hosts, execute, initial=False):
    cluster = recovery.HOSTS
    data['addresses'] = {n: hosts[n]['ip'] for n in cluster}
    machines = {}
    pins = []
    keys = []
    for name in cluster:
        script = with_values(SAFE, OWNER=data['owner'], FSID=data['fsid'])
        script += 'cat /etc/machine-id /etc/ssh/ssh_host_ed25519_key.pub\n'
        script += 'if test -e /var/lib/linux-setup/recovery.json; then cat /var/lib/linux-setup/recovery.json; fi\n'
        lines = execute(name, script, True).splitlines()
        machine = lines[0]
        key = lines[1].split()
        recovery.require(re.fullmatch('[0-9a-f]{32}', machine), 'machine id')
        recovery.require(key[0] == 'ssh-ed25519' and re.fullmatch('[A-Za-z0-9+/=]+', key[1]), 'host key')
        if len(lines) > 2:
            previous = json.loads(lines[2])
            recovery.require(all(data[k] == previous[k] for k in ('owner', 'fsid', 'machine', 'pool', 'fs')), 'cluster identity')
            pins.append(previous.get('machines', {cluster[0]: previous['machine']}))
            for vm, conf in data['vms'].items():
                recovery.require(conf['smbios1'] == previous['vms'][vm]['smbios1'], 'VM replaced')
        machines[name] = machine
        keys.append(name + ' ' + ' '.join(key[:2]))
    recovery.require(machines[cluster[0]] == data['machine'] and len(set(machines.values())) == 3, 'machine mismatch')
    recovery.require(initial or pins, 'missing registry')
    recovery.require(all(machines.get(n) == value for saved in pins for n, value in saved.items()), 'machine replaced')
    data['machines'] = machines
    checks = {}
    for vm, _ in recovery.incident.TARGETS:
        name = 'ubuntu-' + str(vm)
        uuid = data['vms'][str(vm)]['smbios1']
        recovery.require(re.fullmatch(r'uuid=[0-9a-fA-F-]{36}', uuid), 'VM identity')
        checks[name] = with_values('test "$(cat /sys/class/dmi/id/product_uuid)" = "$UUID"\ntest ! -e /var/lib/linux-recovery/hold\n', UUID=uuid[5:].lower())
        execute(name, checks[name], True)
    host_files = sources(True)
    host_files[PVE + '/recovery-hosts'] = ('\n'.join(keys) + '\n').encode()
    host_files[PVE + '/recovery.json'] = (json.dumps(data, sort_keys=True) + '\n').encode()
    for name in cluster:
        lock = 'move.lock' if name == 'pve-02' else 'controller.lock'
        script = 'install -d -m 0700 /var/lib/linux-incident\n'
        if not initial or name != cluster[0]:
            script += f'exec 8>/var/lib/linux-incident/{lock}\nflock -n 8\n'
        script += with_values(SAFE, OWNER=data['owner'], FSID=data['fsid'])
        script += with_values('test "$(cat /etc/machine-id)" = "$MACHINE"\n', MACHINE=machines[name])
        script += with_values(
            'install -d -m 0755 /etc/systemd/system/pve-guests.service.d\n'
            'if test -e "$UNIT"; then test "$(cat "$UNIT")" = "$OLD" || test "$(cat "$UNIT")" = "$NEW"; fi\n',
            UNIT=UNIT, OLD=OLD.strip(), NEW=BOOT.strip()
        )
        script += publish(host_files) + 'systemctl daemon-reload\n'
        if initial:
            script += 'python3 /var/lib/linux-setup-baseline/runtime.py checkpoint\n'
        execute(name, script, False)
    for name, check in checks.items():
        files = sources(False)
        files[VM + '/user'] = (hosts[name]['user'] + '\n').encode()
        execute(name, check + 'install -d -m 0755 /var/lib/linux-recovery\n' + publish(files), False)


######################################################################################################################################################
# refresh 関数
# 引き継ぎ後は管理機の認証済み経路で現物を読み、初回と同じ配布を行う。
######################################################################################################################################################
def refresh(settings):
    from core.operations_runtime import Remote
    remote = Remote(settings)

    ##################################################################################################################################################
    # execute 関数
    # 物理機の変更を既存の原状記録に残す。
    ##################################################################################################################################################
    def execute(name, script, read):
        return remote.run(name, script, read_only=read).stdout.decode()

    storage = settings['storage']
    script = with_values(
        r"""
folder=$(mktemp -d)
trap 'rm -f -- "$folder/controller_recovery.py" "$folder/incident_isolation.py"; rmdir "$folder"' EXIT
printf '%s' "$CONTROL" | base64 -d > "$folder/controller_recovery.py"
printf '%s' "$INCIDENT" | base64 -d > "$folder/incident_isolation.py"
cd "$folder"
python3 -B - "$POOL" "$FS" "$IP" <<'PY'
import sys,json
import controller_recovery as c
owner=(c.BASE/'cluster-owner').read_text().strip()
c.members(False)
c.permitted()
c.require(not c.MOVE.exists(), 'moving')
print(json.dumps(c.inventory(owner,*sys.argv[1:])))
PY
""",
        POOL=storage['rbd_pool'], FS=storage['cephfs_name'], IP=remote.hosts['ubuntu-101']['ip'],
        CONTROL=base64.b64encode((ROOT / HOST[1]).read_bytes()).decode(),
        INCIDENT=base64.b64encode((ROOT / HOST[0]).read_bytes()).decode()
    )
    data = json.loads(execute('pve-01', script, True))
    distribute(data, remote.hosts, execute)
    for name in recovery.HOSTS[1:]:
        try:
            remote.run(name, 'python3 -B /var/lib/linux-setup/incident_isolation.py sample\n', timeout=60)
        except Exception:
            print(name + ' は移設先の測定が未完了です。healthで再確認します', flush=True)


######################################################################################################################################################
# sync_reader 関数
# 同期後の復旧ツールを配り、各機の版、所有、世代を読み直す。
######################################################################################################################################################
def sync_reader(settings, state, remote):
    from backup.backup_operations import current_full, run_backup
    from backup.backup_store import deliver_reader
    from maintenance.health_operations import WARNING_QUERY, reader_issue
    hosts = recovery.HOSTS
    path = state / 'reader-target.json'
    if not current_full(settings, state) or not path.exists() or 'info' not in json.loads(path.read_text()):
        from apps import verify_cluster
        from core.automation_runtime import require_no_maintenance
        from operations import cleanup_operation
        require_no_maintenance(state)
        verify_cluster(settings, state)
        try:
            generation = run_backup(settings, state, full=True)
        finally:
            cleanup_operation(settings)
        if current_full(settings, state) != generation:
            raise ValueError('同期後の全退避を認証できません')
    target = json.loads(path.read_text())
    info = target['info']
    proof = hashlib.sha256(json.dumps(info).encode()).hexdigest()
    expected = dict(info, proof=proof, program=info['version'])
    issue = reader_issue(state, expected, check_age=False, check_version=False)
    if issue:
        raise ValueError('復旧ツールの配布元 ' + issue)
    deliver_reader(state, remote, info, hosts)
    for host in hosts:
        actual = json.loads(remote.run(host, WARNING_QUERY, read_only=True).stdout)
        issue = reader_issue(state, actual.get('reader'), check_age=False)
        if issue:
            raise ValueError(host + ' 復旧ツール ' + issue)
    (state / 'reader-warning.json').unlink(missing_ok=True)


######################################################################################################################################################
# synchronize 関数
# 同期後は復旧処理、通信の制限、見張り、復旧ツールの順にそろえる。
######################################################################################################################################################
def synchronize(settings, state, previous):
    from core.operations_runtime import Remote
    from security.node_guard_control import game_access, reapply, runtime_digest
    from maintenance.control_watch_setup import install
    if (state / 'publication-test.json').exists() or (state / 'game-stopping').exists():
        raise ValueError('公開の変更が終わってから同期してください')
    refresh(settings)
    if (state / 'published').exists():
        game_access(settings, 'resume')
    elif previous != runtime_digest():
        reapply(settings, Remote(settings), previous)
        game_access(settings, 'closed')
    if (state / 'operations-ready').is_file():
        install(settings)
        sync_reader(settings, state, Remote(settings))


######################################################################################################################################################
# issues 関数
# 配布した処理の版と起動抑止の有無を機器別に返す。
######################################################################################################################################################
def issues(remote, reduced):
    result = []
    plans = set()
    for name in (*recovery.HOSTS, 'ubuntu-101', 'ubuntu-201', 'ubuntu-301'):
        if name == 'pve-01' and reduced:
            continue
        physical = name in recovery.HOSTS
        files = sources(physical)
        hashes = '\n'.join(hashlib.sha256(body).hexdigest() + '  ' + path for path, body in files.items())
        script = "sha256sum -c --status <<'HASHES' || echo mismatch\n" + hashes + '\nHASHES\n'
        if physical:
            script += 'case "$(systemctl show -p ActiveState --value pve-guests.service)" in active|inactive) ;; *) echo blocked ;; esac\n'
            script += 'test ! -e /run/linux-recovery-blocked || echo blocked\n'
            script += 'sha256sum /var/lib/linux-setup/recovery.json /var/lib/linux-setup/recovery-hosts || echo mismatch\n'
        try:
            output = remote.run(name, script, read_only=True, timeout=30).stdout.decode().split()
            if physical:
                plans.add(tuple(item for item in output if re.fullmatch('[0-9a-f]{64}', item)))
            if physical and 'blocked' in output:
                result.append(name + ' ゲスト起動抑止')
            if 'mismatch' in output:
                result.append(name + ' 復旧処理の版不一致')
        except Exception:
            result.append(name + ' 復旧処理の照合不能')
    if len(plans) > 1:
        result.append('物理機間で復旧台帳または鍵が不一致')
    return result


if __name__ == '__main__':
    from apps import SETTINGS
    from core.automation_runtime import load_settings, require_controller
    settings = load_settings(SETTINGS)
    require_controller(settings)
    import sys
    synchronize(settings, Path.home() / '.local/state/linux-setup', sys.argv[1])
