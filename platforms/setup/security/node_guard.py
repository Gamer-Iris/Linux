######################################################################################################################################################
# ファイル   : node_guard.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""VMの送信・転送を制限し、SSHで確定しなければ元のルールへ戻す。"""
import argparse
import ipaddress
import json
import os
import re
import time
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

FOLDER = Path('/etc/linux-node-guard')
TABLE = 'linux_node_guard'
UNIT = Path('/etc/systemd/system/linux-node-guard.service')
DEPENDENCIES = tuple(Path('/etc/systemd/system') / (unit + '.service.d/20-linux-node-guard.conf') for unit in ('containerd', 'kubelet'))
DEPENDENCY_TEXT = '[Unit]\nRequires=linux-node-guard.service\nAfter=linux-node-guard.service\n'
UNIT_TEXT = '''[Unit]
Description=Linux node management boundary
Before=containerd.service kubelet.service
After=network-pre.target
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/python3 /etc/linux-node-guard/runtime.py boot
[Install]
WantedBy=multi-user.target
'''


######################################################################################################################################################
# configuration 関数
# 秘密を含めず、VM・管理先・必要なportの宛先だけを取り出す。
######################################################################################################################################################
def configuration(settings, name):
    from security.node_guard_control import configuration as expected
    return expected(settings, name)


######################################################################################################################################################
# management_sources 関数
# 任意の管理元を使う場合も、構築用の物理機と管理VMの接続を残す。
######################################################################################################################################################
def management_sources(settings):
    from security.ssh_keys import load_hosts
    configured = settings.get('security', {}).get('management_cidrs') or []
    if not configured:
        return ''
    sources = {str(ipaddress.ip_network(value, strict=True)) for value in configured}
    for host in load_hosts(settings, ['proxmox', 'control_plane']):
        if host['name'] in ('pve-01', 'pve-02', 'pve-03', 'ubuntu-101'):
            sources.add(str(ipaddress.IPv4Address(host['ip'])) + '/32')
    return '\n'.join(sorted(sources))


######################################################################################################################################################
# install_script 関数
# 公開資材と台別の通信設定をstdinで渡す導入scriptを作る。
######################################################################################################################################################
def install_script(settings, name):
    import base64
    from security.ssh_keys import with_values
    source = base64.b64encode(Path(__file__).read_bytes()).decode()
    return with_values(
        '''set -eu
file=$(mktemp)
trap 'rm -f "$file"' EXIT
printf '%s' "$SOURCE" | base64 -d > "$file"
printf '%s' "$CONFIG" | python3 "$file" apply
''', SOURCE=source, CONFIG=json.dumps(configuration(settings, name))
    )


######################################################################################################################################################
# gateway_mac 関数
# LANから直接届く通信と、転送元で送信元を書き換えた通信を区別する。
######################################################################################################################################################
def gateway_mac(gateway):
    entries = json.loads(run(['ip', '-j', 'neigh', 'show', 'to', gateway]).stdout)
    addresses = {item.get('lladdr', '') for item in entries if item.get('dst') == gateway and not {'FAILED', 'INCOMPLETE'} & set(item.get('state', []))}
    if len(addresses) != 1 or not re.fullmatch(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}', next(iter(addresses))):
        raise ValueError('gateway identity unavailable')
    address = addresses.pop()
    if int(address[:2], 16) & 1 or address == '00:00:00:00:00:00':
        raise ValueError('gateway identity unavailable')
    return address


######################################################################################################################################################
# game_rules 関数
# 変換の前後と返送時に既存接続も検査し、公開許可は再起動で消す。
######################################################################################################################################################
def game_rules(config, lan, pod):
    gateway = str(ipaddress.IPv4Address(config['gateway']))
    game = str(ipaddress.IPv4Address(config['game']))
    if gateway == game or not all(ipaddress.IPv4Address(ip) in ipaddress.IPv4Network(lan) for ip in (gateway, game)):
        raise ValueError('game network')
    mac = gateway_mac(gateway)
    if config.get('expected_mac', mac) != mac:
        raise ValueError('gateway identity changed')
    return [
        ' set game_open { type ipv4_addr; flags timeout; }',
        ' chain game_in {',
        f'  ip saddr {lan} ip saddr != {gateway} ether saddr != {mac} return',
        f'  iifname "cali*" ip saddr {pod} return',
        f'  ip daddr {game} ip daddr @game_open return',
        f'  ct original ip daddr {game} ct original ip daddr @game_open return',
        '  udp dport 19132 udp length 25 @th,64,128 0x746573742d636f6e6669726d6174696f counter comment "trial-denied"',
        '  drop', ' }',
        ' chain game_out {',
        f'  ip daddr {lan} ip daddr != {gateway} return',
        f'  ip daddr {pod} return',
        f'  ip saddr {game} ip saddr @game_open return',
        '  drop', ' }',
        ' chain game_before { type filter hook prerouting priority -190; policy accept;',
        '  udp dport != 19132 udp length 25 @th,64,128 0x746573742d636f6e6669726d6174696f counter comment "trial-other"',
        '  tcp dport { 25565, 19132 } jump game_in', '  udp dport 19132 jump game_in', ' }',
        ' chain game_after { type filter hook forward priority -190; policy accept;',
        '  tcp dport { 25565, 19132 } jump game_in', '  udp dport 19132 jump game_in', ' }',
        ' chain game_reply { type filter hook postrouting priority 110; policy accept;',
        '  tcp sport { 25565, 19132 } jump game_out', '  udp sport 19132 jump game_out', ' }'
    ]


######################################################################################################################################################
# check_game 関数
# 公開許可の実際の要素を読み、空集合と対象IPだけの状態を区別する。
######################################################################################################################################################
def check_game(address=None):
    raw = run(['nft', '-j', 'list', 'set', 'inet', TABLE, 'game_open']).stdout
    sets = [row['set'] for row in json.loads(raw)['nftables'] if 'set' in row]
    if len(sets) != 1 or sets[0].get('name') != 'game_open' or sets[0].get('table') != TABLE:
        raise ValueError('game set missing')
    entries = sets[0].get('elem', [])
    actual = [item['elem']['val'] if isinstance(item, dict) else item for item in entries]
    if actual != ([address] if address else []):
        raise ValueError('game gate mismatch')


######################################################################################################################################################
# open_game 関数
# 時限公開は残り時間を超える許可を作らず、期限を過ぎたら開かない。
######################################################################################################################################################
def open_game(config):
    check_game()
    if Path('/var/lib/linux-publication-test/blocked').exists() or Path('/var/lib/linux-recovery/hold').exists():
        raise ValueError('game blocked')
    game = str(ipaddress.IPv4Address(config['game']))
    deadline = config.get('deadline')
    limit = ''
    if deadline is not None:
        remaining = deadline - int(time.time()) - 1
        if type(deadline) is not int or not 1 <= remaining <= 3600:
            raise ValueError('game deadline')
        run(['systemctl', 'is-active', '--quiet', 'linux-publication-test.timer'])
        limit = f' timeout {remaining}s'
    run(['nft', 'add', 'element', 'inet', TABLE, 'game_open', '{ ' + game + limit + ' }'])
    check_game(game)
    if config.get('session') and config.get('name'):
        try:
            stamp = dict(session=config['session'], boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip(), opened=time.time())
            write(FOLDER / 'last-opening.json', json.dumps(stamp))
        except OSError:
            pass


######################################################################################################################################################
# rules 関数
# 他のfilter chainの前に拒否を返し、許可候補は後続の制限にも渡す。
######################################################################################################################################################
def rules(config, controller_uid):
    if config['name'] not in ('ubuntu-101', 'ubuntu-201', 'ubuntu-301') or type(controller_uid) is not int or controller_uid < 1:
        raise ValueError('node guard target')

    ##################################################################################################################################################
    # addresses 関数
    # 文字列をIPv4として検査し、nftの集合表記へ変換する。
    ##################################################################################################################################################
    def addresses(key):
        values = sorted({str(ipaddress.IPv4Address(value)) for value in config[key]})
        if not values:
            raise ValueError('node guard empty addresses')
        return '{ ' + ', '.join(values) + ' }'
    cluster, nodes = addresses('cluster'), addresses('nodes')
    protected, smb, dns = addresses('protected'), addresses('smb'), addresses('dns')
    lan, pod, service = [str(ipaddress.IPv4Network(config[key], strict=True)) for key in ('lan', 'pod', 'service')]
    body = [f'table inet {TABLE} {{', *game_rules(config, lan, pod)]
    for chain in ('output', 'forward'):
        body.append(f' chain {chain} {{ type filter hook {chain} priority -10; policy accept;')
        body += ['  ct direction reply return', '  oifname "lo" return']
        if chain == 'output' and config['name'] == 'ubuntu-101':
            body.append(f'  meta skuid {controller_uid} ip daddr {protected} tcp dport 22 return')
        if chain == 'output':
            body.append('  icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert } ip6 hoplimit 255 return')
        body += [
            f'  ip daddr {cluster} tcp dport {{ 3300, 6789, 6800-7568 }} return',
            f'  ip daddr {smb} tcp dport 445 return',
            f'  ip daddr {dns} udp dport 53 return', f'  ip daddr {dns} tcp dport 53 return',
        ]
        if chain == 'forward' and config['name'] in ('ubuntu-201', 'ubuntu-301'):
            source = ipaddress.IPv4Network(config['dedicated'])
            if source.prefixlen != 28 or not source.subnet_of(ipaddress.IPv4Network(pod)):
                raise ValueError('node guard pool')
            for address, port in config['targets']:
                target = ipaddress.IPv4Address(address)
                if address not in config['protected'] or port not in (80, 8006):
                    raise ValueError('node guard target')
                body.append(f'  iifname "cali*" ip saddr {source} ip daddr {target} tcp dport {port} return')
        body += [
            f'  ip daddr {protected} drop',
            f'  ip daddr {nodes} return', f'  ip daddr {{ {pod}, {service} }} return',
            f'  ip daddr {lan} drop',
            '  ip daddr { 10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16 } drop',
            '  meta nfproto ipv6 drop', ' }',
        ]
    if config['management']:
        allowed = [str(ipaddress.ip_network(value, strict=True)) for value in config['management']]
        body += [' chain input { type filter hook input priority 10; policy accept;', '  ct state established,related return']
        body.append(f'  ip saddr {cluster} tcp dport 22 return')
        body.append(f'  ip saddr {str(ipaddress.IPv4Address(config["nodes"][0]))} tcp dport 22 return')
        for version, family in ((4, 'ip'), (6, 'ip6')):
            values = [value for value in allowed if ipaddress.ip_network(value).version == version]
            if values:
                body.append('  ' + family + ' saddr { ' + ', '.join(values) + ' } tcp dport 22 return')
        body += ['  tcp dport 22 drop', ' }']
    body = [expanded for line in body for expanded in ([line[:-5] + ' meta l4proto tcp reject with tcp reset', line[:-5] + ' reject with icmpx type admin-prohibited'] if line.endswith(' drop') and line.strip() != 'drop' else [line])]
    return '\n'.join(body + ['}']) + '\n'


######################################################################################################################################################
# run 関数
# コマンドの出力を保存せず、異常時は固定文で停止する。
######################################################################################################################################################
def run(args, data=None, accepted=(0,)):
    tool = args[0] if args[0] in ('nft', 'systemctl', 'systemd-run') else 'node-guard-command'
    step = args[1] if args[1] in ('--check', '-f', '-s', 'list', 'daemon-reload', 'enable', 'reset-failed', 'stop', 'start', 'is-enabled', 'is-active', '--unit=linux-node-guard-rollback') else 'execute'
    try:
        result = subprocess.run(args, input=data, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as error:
        print(f'failed step={tool}/{step} reason={type(error).__name__}', file=sys.stderr)
        raise
    if result.returncode not in accepted:
        print(f'failed step={tool}/{step} reason=exit-{result.returncode}', file=sys.stderr)
        raise ValueError('node guard command failed')
    return result


######################################################################################################################################################
# write 関数
# 同じフォルダに毎回別名で作成し、同期後に原子的に置き換える。
######################################################################################################################################################
def write(path, body):
    temporary = path.with_name(path.name + '.new')
    if path.is_symlink() or temporary.is_symlink():
        raise ValueError('node guard link')
    descriptor, staging = tempfile.mkstemp(dir=path.parent, prefix=temporary.name + '.')
    temporary = Path(staging)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


######################################################################################################################################################
# replace_table 関数
# 自分のtableだけを一度のnft transactionで置き換える。
######################################################################################################################################################
def replace_table(body):
    exists = run(['nft', 'list', 'table', 'inet', TABLE], accepted=(0, 1)).returncode == 0
    batch = (f'delete table inet {TABLE}\n' if exists else '') + (body or '')
    if batch:
        run(['nft', '--check', '-f', '-'], batch.encode())
        run(['nft', '-f', '-'], batch.encode())


######################################################################################################################################################
# rollback 関数
# 未確定の変更だけを元へ戻し、再起動でも元のルールを使う。
######################################################################################################################################################
def rollback():
    pending = FOLDER / 'pending.json'
    if not pending.exists():
        return
    old = json.loads(pending.read_text())['before']
    replace_table(old)
    write(FOLDER / 'rules.nft', old or '')
    if old:
        write(FOLDER / 'active.nft', run(['nft', '-s', '-t', 'list', 'table', 'inet', TABLE]).stdout.decode())
    pending.unlink()


######################################################################################################################################################
# apply 関数
# 既存の所有記録を照合し、復旧予約を入れてからルールを適用する。
######################################################################################################################################################
def apply(config):
    from pwd import getpwnam
    if config['name'] != socket.gethostname().split('.')[0]:
        raise ValueError('node guard wrong host')
    body = rules(config, getpwnam(config['controller_user']).pw_uid)
    identity = FOLDER / 'owner.json'
    current = FOLDER / 'rules.nft'
    if FOLDER.is_symlink() or (FOLDER.exists() and not identity.is_file()):
        raise ValueError('node guard foreign directory')
    if identity.exists():
        if json.loads(identity.read_text()) != {'host': config['name'], 'purpose': 'linux-node-guard'}:
            raise ValueError('node guard owner mismatch')
    else:
        if run(['nft', 'list', 'table', 'inet', TABLE], accepted=(0, 1)).returncode == 0:
            raise ValueError('node guard foreign table')
        FOLDER.mkdir(mode=0o700)
        write(identity, json.dumps({'host': config['name'], 'purpose': 'linux-node-guard'}))
    if UNIT.is_symlink() or UNIT.exists() and UNIT.read_text() != UNIT_TEXT:
        raise ValueError('node guard foreign unit')
    for path in DEPENDENCIES:
        if path.parent.is_symlink() or path.is_symlink() or path.exists() and path.read_text() != DEPENDENCY_TEXT:
            raise ValueError('node guard foreign dependency')
    if (FOLDER / 'pending.json').exists():
        raise ValueError('node guard previous change pending')
    if current.is_symlink():
        raise ValueError('node guard rules link')
    write(FOLDER / 'runtime.py', Path(__file__).read_text(encoding='utf-8'))
    write(FOLDER / 'pending.json', json.dumps({'before': current.read_text() if current.exists() else None}))
    write(UNIT, UNIT_TEXT)
    for path in DEPENDENCIES:
        path.parent.mkdir(mode=0o755, exist_ok=True)
        write(path, DEPENDENCY_TEXT)
    run(['systemctl', 'daemon-reload'])
    run(['systemctl', 'enable', 'linux-node-guard.service'])
    run(['systemctl', 'reset-failed', 'linux-node-guard-rollback.service'], accepted=(0, 1))
    run(['systemd-run', '--unit=linux-node-guard-rollback', '--on-active=300s', '/usr/bin/python3', str(FOLDER / 'runtime.py'), 'rollback'])
    replace_table(body)
    write(current, body)
    write(FOLDER / 'active.nft', run(['nft', '-s', '-t', 'list', 'table', 'inet', TABLE]).stdout.decode())


######################################################################################################################################################
# verify_remote 関数
# 3台とも保存したルールと稼働中のtableが一致し、復旧待ちでないことを確認する。
######################################################################################################################################################
def verify_remote(settings):
    from core.operations_runtime import Remote
    remote = Remote(settings)
    for name in ('ubuntu-101', 'ubuntu-201', 'ubuntu-301'):
        from security.ssh_keys import with_values
        script = with_values('printf "%s" "$EXPECTED_CONFIG" | python3 /etc/linux-node-guard/runtime.py verify\n', EXPECTED_CONFIG=json.dumps(configuration(settings, name)))
        remote.run(name, script, read_only=True)


######################################################################################################################################################
# production 関数
# 本公開の識別子とVM名と転送先をroot専用の印に結び付ける。
######################################################################################################################################################
def production(config, *, create=False):
    session = config.get('session')
    if not re.fullmatch('[0-9a-f]{32}', session or '') or config.get('deadline') is not None:
        raise ValueError('production identity')
    if Path('/var/lib/linux-publication-test').exists():
        raise ValueError('timed publication active')
    path = FOLDER / 'production.json'
    value = json.dumps({key: config[key] for key in ('session', 'name', 'game')}, sort_keys=True)
    if create:
        if path.exists() or path.is_symlink():
            raise ValueError('previous production marker')
        write(path, value)
    info = path.lstat()
    if path.is_symlink() or not path.is_file() or info.st_uid != 0 or info.st_mode & 0o7777 != 0o600 or info.st_nlink != 1:
        raise ValueError('production owner')
    if path.read_text() != value:
        raise ValueError('production mismatch')


######################################################################################################################################################
# gate 関数
# 起動後は照合済みのworkerだけを復帰し、管理VMの許可は空のままにする。
######################################################################################################################################################
def gate(config, action):
    marker = FOLDER / 'production.json'
    worker = config['name'] in ('ubuntu-201', 'ubuntu-301')
    if action in ('resume', 'ready', 'live'):
        production(config)
        if action == 'ready':
            return
        if action == 'resume' and worker:
            try:
                check_game(config['game'])
            except ValueError:
                open_game(config)
        check_game(config['game'] if worker else None)
    elif action == 'open':
        check_game()
        if config.get('deadline') is None:
            production(config, create=True)
        elif marker.exists() or marker.is_symlink():
            raise ValueError('previous production marker')
        if worker:
            open_game(config)
    elif action != 'verify':
        if action in ('close', 'closed') and (marker.exists() or marker.is_symlink()):
            raise ValueError('production marker remains')
        check_game(config['game'] if action == 'opened' else None)


######################################################################################################################################################
# main 関数
# rootとVM名を確認し、適用・新接続での確定・復旧・起動を処理する。
######################################################################################################################################################
def main():
    if os.geteuid() != 0 or socket.gethostname().split('.')[0] not in ('ubuntu-101', 'ubuntu-201', 'ubuntu-301'):
        raise ValueError('node guard execution target')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('apply', 'commit', 'rollback', 'boot', 'verify', 'open', 'close', 'closed', 'opened', 'ready', 'resume', 'live', 'revoke'))
    action = parser.parse_args().action
    if action == 'apply':
        apply(json.load(sys.stdin))
    elif action == 'revoke':
        path = FOLDER / 'production.json'
        try:
            path.unlink(missing_ok=True)
            os.sync()
            if path.exists() or path.is_symlink():
                raise ValueError('production marker remains')
        finally:
            run(['nft', 'flush', 'set', 'inet', TABLE, 'game_open'])
        check_game()
    elif action == 'commit':
        run(['nft', 'list', 'table', 'inet', TABLE])
        run(['systemctl', 'stop', 'linux-node-guard-rollback.timer'])
        (FOLDER / 'pending.json').unlink()
        run(['systemctl', 'start', 'linux-node-guard.service'])
    elif action == 'rollback':
        rollback()
    elif action in ('verify', 'open', 'close', 'closed', 'opened', 'ready', 'resume', 'live'):
        if action == 'close':
            (FOLDER / 'production.json').unlink(missing_ok=True)
            run(['nft', 'flush', 'set', 'inet', TABLE, 'game_open'])
        from pwd import getpwnam
        config = json.load(sys.stdin)
        if config['name'] != socket.gethostname().split('.')[0]:
            raise ValueError('node guard wrong host')
        if (FOLDER / 'rules.nft').read_text() != rules(config, getpwnam(config['controller_user']).pw_uid):
            raise ValueError('node guard settings mismatch')
        if (FOLDER / 'pending.json').exists():
            raise ValueError('node guard pending')
        expected = (FOLDER / 'active.nft').read_bytes()
        actual = run(['nft', '-s', '-t', 'list', 'table', 'inet', TABLE]).stdout
        if not expected or actual != expected:
            raise ValueError('node guard changed')
        run(['systemctl', 'is-enabled', '--quiet', 'linux-node-guard.service'])
        run(['systemctl', 'is-active', '--quiet', 'linux-node-guard.service'])
        if UNIT.read_text() != UNIT_TEXT or any(path.read_text() != DEPENDENCY_TEXT for path in DEPENDENCIES):
            raise ValueError('node guard boot dependency')
        if any('flowtable' in item for item in json.loads(run(['nft', '-j', 'list', 'ruleset']).stdout)['nftables']):
            raise ValueError('game flow offload')
        gate(config, action)
    else:
        rollback()
        body = (FOLDER / 'rules.nft').read_text()
        if not body:
            raise ValueError('node guard not configured')
        replace_table(body)
        write(FOLDER / 'active.nft', run(['nft', '-s', '-t', 'list', 'table', 'inet', TABLE]).stdout.decode())
        if Path('/var/lib/linux-recovery/hold').exists() and socket.gethostname().split('.')[0] != 'ubuntu-101':
            sys.path.insert(0, '/var/lib/linux-recovery')
            from recovery_guest import block
            block()


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        import traceback
        frames = traceback.extract_tb(error.__traceback__)
        local = [frame for frame in frames if frame.filename == __file__]
        point = local[-1] if local else frames[-1]
        reason = str(error) if str(error) in ['node guard changed', 'node guard command failed', 'node guard empty addresses', 'node guard execution target', 'node guard foreign dependency', 'node guard foreign directory', 'node guard foreign table', 'node guard foreign unit', 'node guard link', 'node guard not configured', 'node guard owner mismatch', 'node guard pending', 'node guard previous change pending', 'node guard rules link', 'node guard settings mismatch', 'node guard target', 'node guard wrong host'] else type(error).__name__
        print('failed step=' + point.name + ' line=' + str(point.lineno) + ' reason=' + reason, file=__import__('sys').stderr)
        raise SystemExit('VMの通信制限を確定できませんでした。復旧予約を残して停止します')
