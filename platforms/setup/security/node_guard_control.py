######################################################################################################################################################
# ファイル   : node_guard_control.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################


import hashlib
import ipaddress
import json
import re
import time
import uuid
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]


######################################################################################################################################################
# configuration 関数
# 秘密を含めず、VM・管理先・必要なportの宛先だけを取り出す。
######################################################################################################################################################
def configuration(settings, name):
    from security.ssh_keys import load_hosts
    from network.calico_pools import pools, PRIVATE
    from network.homepage_network import management_targets
    hosts = {host['name']: host for host in load_hosts(settings, ['proxmox', 'control_plane', 'workers'])}
    user = hosts[name]['user']
    smb = [settings['backup']['smb_server']]
    music = settings.get('smb', {})
    if settings.get('features', {}).get('smb', True) and isinstance(music, dict) and music.get('ip'):
        smb.append(music['ip'])
    return {
        'name': name, 'controller_user': user,
        'cluster': [hosts['pve-0' + str(n)]['ip'] for n in (1, 2, 3)],
        'nodes': [hosts['ubuntu-' + str(n)]['ip'] for n in (101, 201, 301)],
        'protected': [host['ip'] for label, host in hosts.items() if label.startswith('pve-')]
        + [host['ip'] for host in settings['safety']['protected_hosts']] + smb,
        'smb': smb, 'dns': settings['network']['dns_servers'],
        'gateway': settings['network']['gateway'], 'game': settings['network']['service_ips']['minecraft_proxy'],
        'lan': settings['network']['lan_cidr'],
        'dedicated': pools(settings['kubernetes']['pod_network_cidr'])[PRIVATE]['cidr'],
        'targets': management_targets(settings),
        'pod': settings['kubernetes']['pod_network_cidr'],
        'service': settings['kubernetes']['service_network_cidr'],
        'management': settings.get('security', {}).get('management_cidrs') or [],
    }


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
def install_script(settings, name, mac=None):
    import base64
    from security.ssh_keys import with_values
    source = base64.b64encode((ROOT / 'platforms/setup/security/node_guard.py').read_bytes()).decode()
    config = configuration(settings, name)
    if mac:
        config['expected_mac'] = mac
    return with_values(
        '''set -eu
file=$(mktemp)
trap 'rm -f "$file"' EXIT
printf '%s' "$SOURCE" | base64 -d > "$file"
printf '%s' "$CONFIG" | python3 "$file" apply
''', SOURCE=source, CONFIG=json.dumps(config)
    )


######################################################################################################################################################
# verify_service 関数
# 公開対象のServiceと実際の転送経路が想定どおりか検査する。
######################################################################################################################################################
def verify_service(settings):
    from apps import resource
    from network.timed_publication import netfilter_compatible
    from security.ssh_keys import SetupError
    netfilter_compatible()
    service = resource('service', 'minecraft-proxy', 'minecraft')
    spec = service['spec']
    game = settings['network']['service_ips']['minecraft_proxy']
    ports = [(item['protocol'], item['port'], item['targetPort']) for item in spec['ports']]
    if (
        spec['type'] != 'LoadBalancer' or spec.get('externalTrafficPolicy') != 'Local'
        or spec.get('loadBalancerIP') != game or spec.get('ipFamilies') != ['IPv4']
        or spec.get('externalIPs') or spec.get('selector') != {'app': 'minecraft-proxy'}
        or [item.get('ip') for item in service['status']['loadBalancer']['ingress']] != [game]
        or sorted(ports) != [('TCP', 19132, 19132), ('TCP', 25565, 25565), ('UDP', 19132, 19132)]
    ):
        raise SetupError('ゲームのServiceと通信制限が一致しません')


NODES = ('ubuntu-101', 'ubuntu-201', 'ubuntu-301')
AUTHORITY = '/var/lib/linux-setup/game-production'


######################################################################################################################################################
# authority 関数
# 緊急停止を行う物理機の印を照合し、停止時は電源断のVMより先に失効させる。
######################################################################################################################################################
def authority(remote, action, session, game):
    from security.ssh_keys import with_values
    if action == 'close':
        script = with_values('rm -f -- "$FILE"\nsync -f /var/lib/linux-setup\ntest ! -e "$FILE" && test ! -L "$FILE"\n', FILE=AUTHORITY)
        remote.run('pve-01', script, timeout=45)
        return
    if not re.fullmatch('[0-9a-f]{32}', session or ''):
        raise ValueError('game session')
    expected = session + ':' + str(ipaddress.IPv4Address(game))
    check = '''test ! -e /var/lib/linux-incident/blocked
test ! -e /etc/pve/priv/linux-101-move
test ! -e /etc/pve/priv/linux-101-maintenance
if compgen -G '/etc/pve/priv/linux-incident-*'; then exit 1; fi
test ! -L "$FILE"
test "$(stat -c '%u:%a:%h' "$FILE")" = 0:600:1
printf '%s' "$VALUE" | cmp -s - "$FILE"
'''
    if action == 'open':
        script = with_values(
            '''test ! -e "$FILE" && test ! -L "$FILE" || exit 1
(umask 077; set -C; printf '%s' "$VALUE" > "$FILE")
sync -f "$FILE"
''' + check, FILE=AUTHORITY, VALUE=expected
        )
        remote.run('pve-01', script, timeout=45)
    else:
        script = with_values(check, FILE=AUTHORITY, VALUE=expected)
        remote.run('pve-01', script, read_only=True, timeout=45)


######################################################################################################################################################
# install_timer 関数
# 制御機の起動後も繰り返し照合する。起動時の遮断とは別に動かす。
######################################################################################################################################################
def install_timer(settings):
    import getpass
    from core.automation_runtime import privileged
    home = Path.home()
    user = getpass.getuser()
    if not re.fullmatch('[a-z_][a-z0-9_-]*', user) or any(c in str(home) + str(ROOT) for c in '\r\n"%\\$'):
        raise ValueError('game timer path')
    service = f'''[Unit]
Description=Check production game access
After=network-online.target kubelet.service
[Service]
Type=oneshot
User={user}
Environment="HOME={home}"
Environment="PATH={home}/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
ExecStart=/usr/bin/python3 "{ROOT}/platforms/setup/network/publication.py" recover-game
TimeoutStartSec=300
'''
    timer = '''[Unit]
Description=Retry production game access
[Timer]
OnBootSec=30s
OnUnitInactiveSec=30s
AccuracySec=2s
[Install]
WantedBy=timers.target
'''
    units = {'service': service, 'timer': timer}
    for suffix, body in units.items():
        path = Path('/etc/systemd/system/linux-game-recovery.' + suffix)
        if path.is_symlink() or path.exists() and path.read_text() != body:
            raise ValueError('foreign game timer')
        if not path.exists():
            privileged(settings, ['install', '-m', '0644', '/dev/stdin', str(path)], data=body.encode())
    privileged(settings, ['systemctl', 'daemon-reload'])
    privileged(settings, ['systemctl', 'enable', '--now', 'linux-game-recovery.timer'])
    privileged(settings, ['systemctl', 'is-active', '--quiet', 'linux-game-recovery.timer'])


######################################################################################################################################################
# stopping 関数
# ゲームかTunnelの停止が終わっていない間は、公開と自動復帰を許可しない。
######################################################################################################################################################
def stopping(state):
    return any(path.exists() or path.is_symlink() for path in (state / 'game-stopping', state / 'cloudflare-close.json'))


######################################################################################################################################################
# current_session 関数
# 別の本公開や時限公開の記録では許可を戻さない。
######################################################################################################################################################
def current_session(state, settings):
    published = state / 'published'
    proof = state / 'production-published.json'
    if (state / 'publication-test.json').exists() or stopping(state):
        raise ValueError('not production')
    for path in (published, proof):
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
            raise ValueError('publication record')
    record = json.loads(proof.read_text())
    session = published.read_text()
    if not re.fullmatch('[0-9a-f]{32}', session) or record['session'] != session or record['game'] != settings['network']['service_ips']['minecraft_proxy']:
        raise ValueError('publication identity')
    return session


######################################################################################################################################################
# node_command 関数
# 停止時は実行ファイルの照合に失敗しても、印の失効と遮断を先に試す。
######################################################################################################################################################
def node_command(settings, name, operation, session, deadline):
    from security.ssh_keys import with_values
    config = configuration(settings, name)
    config.update(deadline=deadline, session=session)
    digest = runtime_digest()
    script = with_values(
        """test "$(sha256sum /etc/linux-node-guard/runtime.py | cut -d ' ' -f1)" = "$DIGEST"
printf "%s" "$EXPECTED_CONFIG" | python3 /etc/linux-node-guard/runtime.py "$OPERATION"
""", EXPECTED_CONFIG=json.dumps(config), DIGEST=digest, OPERATION=operation
    )
    if operation == 'close':
        script = """mark=/etc/linux-node-guard/production.json
failure=0
rm -f -- "$mark" || failure=1
sync -f /etc/linux-node-guard || failure=1
test ! -e "$mark" && test ! -L "$mark" || failure=1
nft flush set inet linux_node_guard game_open
test "$failure" = 0
""" + script
    return script


######################################################################################################################################################
# operate 関数
# 操作中は停止と自動復帰を重ねず、全台の確認後にだけ復帰を始める。
######################################################################################################################################################
def operate(settings, state, action, deadline=None, *, mark_stop=True):
    from core.automation_runtime import private_write
    from core.operations_runtime import Remote
    from security.ssh_keys import SetupError
    if action not in ('open', 'close', 'closed', 'opened', 'resume', 'live'):
        raise ValueError('game action')
    pending = state / 'game-stopping'
    session = None
    failed = []
    if action == 'close':
        try:
            if pending.is_symlink():
                raise ValueError('invalid stop marker')
            if mark_stop and not pending.exists():
                private_write(pending, 'stop')
            (state / 'published').unlink(missing_ok=True)
            if (state / 'published').exists():
                raise ValueError('publication record remains')
        except Exception:
            failed.append('停止記録')
    elif stopping(state):
        raise SetupError('停止処理が完了していません')
    remote = Remote(settings)
    if action == 'close':
        try:
            from maintenance.recovery_guest import displaced
            deferred = displaced()
            if not deferred:
                authority(remote, action, None, None)
        except Exception:
            failed.append('pve-01')
    else:
        verify_service(settings)
        if action in ('live', 'resume'):
            session = current_session(state, settings)
            if action == 'resume':
                from apps import verify_cluster
                if not (state / 'cluster-uid').is_file() or (state / 'cluster-uid').is_symlink():
                    raise SetupError('本公開時のクラスタの記録がありません')
                verify_cluster(settings, state)
        if action == 'open' and deadline is None:
            install_timer(settings)
            session = uuid.uuid4().hex
        if session:
            authority(remote, action, session, settings['network']['service_ips']['minecraft_proxy'])
    if action == 'resume':
        path = state / 'production-published.json'
        record = json.loads(path.read_text())
        if record['guard'] != runtime_digest():
            reapply(settings, remote, record['guard'])
            private_write(path, json.dumps(dict(record, guard=runtime_digest())))
    from core.automation_runtime import parallel_failures
    stops = {}
    for operation in (('ready', 'resume') if action == 'resume' else (action,)):
        for name in NODES:
            target = 'closed' if name == 'ubuntu-101' and operation == 'opened' else operation
            try:
                script = node_command(settings, name, target, session, deadline)
                if target in ('opened', 'closed', 'ready', 'live'):
                    remote.run(name, script, read_only=True, timeout=45)
                else:
                    send = lambda name=name, script=script: remote.run(name, script, timeout=45)
                    if action == 'close':
                        stops[name] = send
                    else:
                        send()
            except Exception:
                failed.append(name)
                if action != 'close':
                    break
        if failed:
            break
        if operation == 'ready':
            if session != current_session(state, settings):
                raise SetupError('照合中に公開の記録が変わりました')
            authority(remote, action, session, settings['network']['service_ips']['minecraft_proxy'])
    if stops:
        failed.extend(parallel_failures(stops))
    if failed:
        raise SetupError('ゲームの通信制限を確認できません。対象は ' + ', '.join(failed))
    if action == 'close':
        verify_service(settings)
        if deferred:
            from core.automation_runtime import stop_message
            stop_message('復旧中のためpve-01の公開許可は復帰時に失効します')
    if action == 'open' and session:
        return {'session': session, 'game': settings['network']['service_ips']['minecraft_proxy'], 'guard': runtime_digest()}


######################################################################################################################################################
# controller_boot 関数
# 制御機はクラスタへの起動情報の反映を待たずに再起動を検知する。
######################################################################################################################################################
def controller_boot():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


######################################################################################################################################################
# recovery_snapshot 関数
# 本公開の記録と起動ごとの識別子を読み、全台が正常な場合だけ前回と比較する。
######################################################################################################################################################
def recovery_snapshot(settings, state):
    from apps import resource
    session = current_session(state, settings)
    nodes = resource('nodes')['items']
    boots = {}
    for node in nodes:
        status = node['status']
        if not any(item['type'] == 'Ready' and item['status'] == 'True' for item in status['conditions']):
            return None
        boots[node['metadata']['name']] = status['nodeInfo']['bootID']
    if len(nodes) != len(NODES) or set(boots) != set(NODES):
        return None
    boots['controller'] = controller_boot()
    if not all(isinstance(value, str) and value for value in boots.values()):
        return None
    return {'boots': boots, 'session': session, 'guard': runtime_digest(), 'game': settings['network']['service_ips']['minecraft_proxy']}


######################################################################################################################################################
# retry_production 関数
# 成功後の待ち時間だけを記録する。通信を許可する前には必ず全台を照合する。
######################################################################################################################################################
def retry_production(settings, state):
    from core.automation_runtime import private_write
    path = state / 'game-checked.json'
    try:
        snapshot = recovery_snapshot(settings, state)
    except (KeyError, TypeError, ValueError, OSError):
        snapshot = None
    if snapshot and not (state / 'game-retry.json').exists() and not path.is_symlink() and path.is_file():
        try:
            previous = json.loads(path.read_text())
            recent = previous['snapshot'] == snapshot and 0 <= time.monotonic() - previous['checked'] < 300
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            recent = False
        if recent:
            return
    path.unlink(missing_ok=True)
    operate(settings, state, 'resume', None)
    if snapshot:
        private_write(path, json.dumps({'snapshot': snapshot, 'checked': time.monotonic()}))


######################################################################################################################################################
# game_access 関数
# 復帰処理はOS更新の再起動待ちと並行し、公開と停止には専用の排他を使う。
######################################################################################################################################################
def game_access(settings, action, deadline=None, *, mac=None):
    import fcntl
    state = Path.home() / '.local/state/linux-setup'
    with (state / 'game-recovery.lock').open('a') as lock:
        if action == 'close':
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                # 排他中でも遮断は先に送り、復帰と競合した結果は未完了とする。
                operate(settings, state, 'close', mark_stop=False)
                raise
        else:
            fcntl.flock(lock, fcntl.LOCK_EX)
        if action == 'retry':
            # 排他内で今の要求を照合し、定期復旧では印を作り直さない。
            if stopping(state):
                return operate(settings, state, 'close', mark_stop=False)
            elif (state / 'publication-test.json').exists() or not (state / 'published').exists():
                return
            else:
                return retry_production(settings, state)
        try:
            if action == 'refresh':
                return refresh(settings, state, mac)
            return operate(settings, state, action, deadline)
        except Exception:
            if action in ('live', 'refresh'):
                (state / 'game-checked.json').unlink(missing_ok=True)
            raise


######################################################################################################################################################
# reapply 関数
# 既知の版だけを更新し、新しいSSH接続で確定する。失敗時は既存の復旧予約を残す。
######################################################################################################################################################
def reapply(settings, remote, previous, mac=None, *, nodes=NODES):
    from security.ssh_keys import with_values
    current = runtime_digest()
    if not re.fullmatch('[0-9a-f]{64}', previous):
        raise ValueError('unknown node guard')
    for name in nodes:
        if name not in NODES:
            raise ValueError('unknown node guard target')
        script = with_values(
            """actual=$(sha256sum /etc/linux-node-guard/runtime.py | cut -d ' ' -f1)
test "$actual" = "$OLD" || test "$actual" = "$NEW"
""", OLD=previous, NEW=current
        )
        remote.run(name, script + install_script(settings, name, mac), timeout=180)
        remote.run(name, 'python3 /etc/linux-node-guard/runtime.py commit\n', timeout=90)


######################################################################################################################################################
# runtime_digest 関数
# 配布する公開プログラムとVM上のプログラムを照合する。
######################################################################################################################################################
def runtime_digest():
    return hashlib.sha256((ROOT / 'platforms/setup/security/node_guard.py').read_bytes()).hexdigest()


######################################################################################################################################################
# refresh 関数
# 未公開時は許可を作らず、本公開時は全台の再照合後に同じ公開だけを戻す。
######################################################################################################################################################
def refresh(settings, state, mac):
    from core.operations_runtime import Remote
    from security.ssh_keys import SetupError
    if not re.fullmatch('(?:[0-9a-f]{2}:){5}[0-9a-f]{2}', mac) or mac == '00:00:00:00:00:00' or int(mac[:2], 16) & 1:
        raise SetupError('交換後のゲートウェイのLAN側MACアドレスを指定してください')
    if (state / 'publication-test.json').exists() or stopping(state):
        raise SetupError('時限公開中または停止処理中は変更できません')
    remote = Remote(settings)
    published = (state / 'published').exists()
    if published:
        authority(remote, 'live', current_session(state, settings), settings['network']['service_ips']['minecraft_proxy'])
    reapply(settings, remote, runtime_digest(), mac)
    operate(settings, state, 'resume' if published else 'closed')


######################################################################################################################################################
# retry 関数
# 制御機や近隣情報の復帰を待ち、5分以上照合できなければ通知する。
######################################################################################################################################################
def retry(settings, state):
    from core.automation_runtime import private_write
    from maintenance.health_operations import security_notify
    path = state / 'game-retry.json'
    try:
        game_access(settings, 'retry')
    except Exception:
        now = time.time()
        old = json.loads(path.read_text()) if path.is_file() else {'first': now}
        private_write(path, json.dumps(old))
        if now - old['first'] >= 300 and ('sent' not in old or now - old['sent'] >= 3600):
            security_notify(settings, 'game-recovery', 'FAILED', 'ゲームの公開状態を復旧できません。VMの通信制限とゲートウェイを確認してください')
            private_write(path, json.dumps(dict(old, sent=now)))
        raise
    path.unlink(missing_ok=True)


######################################################################################################################################################
# verify_remote 関数
# healthでは時限公開を復帰させず、本公開の復帰途中だけ再照合する。
######################################################################################################################################################
def verify_remote(settings):
    state = Path.home() / '.local/state/linux-setup'
    if not (state / 'published').is_file():
        return game_access(settings, 'closed')
    if (state / 'publication-test.json').exists():
        return game_access(settings, 'opened')
    wait_production(settings, state)


######################################################################################################################################################
# wait_production 関数
# 順次再起動と版更新では、公開許可の復帰を待ってから次へ進む。
######################################################################################################################################################
def wait_production(settings, state):
    from security.ssh_keys import SetupError
    if not (state / 'published').exists() or (state / 'publication-test.json').exists():
        return
    for attempt in range(7):
        try:
            game_access(settings, 'live')
            return
        except Exception:
            if attempt == 6:
                raise SetupError('本公開の復帰を確認できません') from None
            time.sleep(15)


######################################################################################################################################################
# web_sources 関数
# 管理元の制限時だけ、台帳のPVEにSNAT後のworkerを個別に許可する。
######################################################################################################################################################
def web_sources(settings, name):
    from network.homepage_network import management_targets
    if not settings.get('security', {}).get('management_cidrs') or not name.startswith('pve-'):
        return ''
    nodes = settings['nodes']
    if not any(row['name'] == name and (row['ip'], 8006) in management_targets(settings) for row in nodes['proxmox']):
        return ''
    workers = {row['name']: str(ipaddress.IPv4Address(row['ip'])) for row in nodes['workers']}
    if set(workers) != {'ubuntu-201', 'ubuntu-301'} or len(set(workers.values())) != 2:
        raise ValueError('管理画面に接続するworkerを確認できません')
    return '\n'.join(ip + '/32' for ip in sorted(workers.values()))


######################################################################################################################################################
# legacy_web_sources 関数
# 印を付ける前の管理用許可は当時の3台とworkerの個別IPに限って照合する。
######################################################################################################################################################
def legacy_web_sources(settings, name):
    if name not in ('pve-01', 'pve-04', 'pve-05'):
        return ''
    return ' '.join(str(ipaddress.IPv4Address(node['ip'])) for node in settings['nodes']['workers'])
