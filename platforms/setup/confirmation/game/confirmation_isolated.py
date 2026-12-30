######################################################################################################################################################
# ファイル   : confirmation_isolated.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""本番と同じjarだけを読み、保存しない隔離環境でゲーム操作を確かめる。"""
import hashlib
import io
import json
from pathlib import Path
import re
import tarfile
import time
import uuid

import yaml
from apps import kubectl
from security.ssh_keys import SetupError
from confirmation.game.confirmation_game import versions, client_lock
from confirmation.game import trial_guest, trial_media, trial_control
from core.automation_runtime import private_write


ROLES = ('proxy', 'server1', 'server2')


######################################################################################################################################################
# bundle 関数
# 本番からjarだけを読み、固定版と自作pluginの一致を照合する。
######################################################################################################################################################
def bundle(role, lock):
    name = 'minecraft-' + role
    directory = '/server' if role == 'proxy' else '/data'
    script = 'set -eu\ncd ' + directory + '\nfind . -type f -name "*.jar" -print0 | tar --null -T - -cf -\n'
    raw = kubectl('-n', 'minecraft', 'exec', '-i', 'deployment/' + name, '-c', name, '--', 'sh', '-s', data=script.encode()).stdout
    if len(raw) > 768 * 1024 * 1024:
        raise SetupError('ゲーム実行用jarが想定サイズを超えました')
    files = {}
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        for member in archive.getmembers():
            path = member.name.removeprefix('./')
            if not member.isfile() or not re.fullmatch(r'[A-Za-z0-9_./+@ -]+\.jar', path) or '..' in path.split('/') or path.startswith('/'):
                raise SetupError('jar以外の資材は試験へコピーできません')
            if path in files:
                raise SetupError('同じjarの名前が重複しています')
            files[path] = archive.extractfile(member).read()
    hashes = {path: hashlib.sha256(raw).hexdigest() for path, raw in files.items()}
    main = 'bungeecord' if role == 'proxy' else 'paper'
    matched = [path for path, digest in hashes.items() if digest == lock[main]['sha256']]
    if len(matched) != 1:
        raise SetupError('本番のゲーム実行jarが固定版と違います')
    plugins = {path: digest for path, digest in hashes.items() if path.startswith('plugins/') and path.count('/') == 1}
    required = ('luckperms-bungee', 'geyser', 'floodgate') if role == 'proxy' else ('bluemap', 'luckperms-bukkit', 'viaversion')
    expected = {lock[name]['sha256'] for name in required}
    if role != 'proxy':
        original = Path.home() / '.local/state/linux-setup/minecraft/artifacts/greetmate.jar'
        if original.is_symlink() or not original.is_file() or original.stat().st_mode & 0o077:
            raise SetupError('初期配備した自作pluginの控えを確認できません')
        expected.add(hashlib.sha256(original.read_bytes()).hexdigest())
    # lockへ追加されたpluginも、本番と同じものだけを使う。
    for name in ('chunky', 'lunachat'):
        if role != 'proxy' and name in lock:
            expected.add(lock[name]['sha256'])
    if set(plugins.values()) != expected or len(plugins) != len(expected):
        raise SetupError('本番と検査対象のplugin一覧が一致しません')
    return files, matched[0]


######################################################################################################################################################
# deployment 関数
# 本番のimageだけを読み、権限や保存先は引き継がない。
######################################################################################################################################################
def deployment(role):
    name = 'minecraft-' + role
    value = json.loads(kubectl('-n', 'minecraft', 'get', 'deployment', name, '-o', 'json').stdout)
    containers = value['spec']['template']['spec']['containers']
    if len(containers) != 1 or not re.fullmatch(r'[^\s]+@sha256:[a-f0-9]{64}', containers[0]['image']):
        raise SetupError('本番のゲームimageが固定されていません')
    return containers[0]['image']


######################################################################################################################################################
# configure 関数
# 試験に必要な設定だけを型と値で選び、管理情報を引き継がない。
######################################################################################################################################################
def configure(role, targets, name, observers):
    files = {}
    if role == 'proxy':
        original = yaml.safe_load(configuration(role, 'config.yml'))
        if len(original.get('listeners', [])) != 1 or set(original.get('servers', {})) != {'server1', 'server2'} or original.get('ip_forward') is not True:
            raise SetupError('本番proxyの転送構成が違います')
        proxy = {
            'online_mode': False, 'ip_forward': True, 'groups': {}, 'connection_throttle': 0,
            'permissions': {'default': ['bungeecord.command.server']},
            'listeners': [{'host': '0.0.0.0:25565', 'forced_hosts': {}, 'priorities': ['server1'], 'force_default_server': True}],
            'servers': {key: {'address': targets[key] + ':25565', 'restricted': False, 'motd': key} for key in ('server1', 'server2')}
        }
        files['config.yml'] = yaml.safe_dump(proxy).encode()
        source = yaml.safe_load(configuration(role, 'plugins/Geyser-BungeeCord/config.yml'))
        version = source.get('config-version')
        if type(version) is not int or source.get('bedrock', {}).get('transport') != 'nethernet':
            raise SetupError('本番のGeyser設定の書式が違います')
        geyser = {'config-version': version, 'bedrock': {'transport': 'nethernet'}}
        geyser.setdefault('advanced', {}).setdefault('bedrock', {})['validate-bedrock-login'] = False
        geyser.setdefault('java', {}).update({'address': 'auto', 'port': 25565, 'auth-type': 'offline'})
        geyser['bedrock'].update({'address': '0.0.0.0', 'port': 19132, 'webrtc-port': 19132, 'clone-remote-port': False})
        geyser['bedrock']['signaling'] = {'mode': 'builtin', 'advertise-addresses': [targets['proxy'] + ':19132'], 'stun-discovery': False}
        geyser['metrics'] = {'enabled': False}
        geyser['saved-user-logins'] = []
        files['plugins/Geyser-BungeeCord/config.yml'] = yaml.safe_dump(geyser).encode()
    else:
        offline = uuid.UUID(bytes=hashlib.md5(('OfflinePlayer:' + name).encode()).digest(), version=3)
        files['eula.txt'] = b'eula=true\n'
        properties = configuration(role, 'server.properties').decode('utf-8')
        if re.findall(r'(?m)^level-name=([^\r\n]*)', properties) != ['world']:
            raise SetupError('本番と同じワールド構成を使用できません')
        values = ['level-name=world', 'online-mode=false', 'enforce-secure-profile=false', 'white-list=true', 'enable-rcon=false', 'server-port=25565']
        for key in ('view-distance', 'simulation-distance', 'max-players', 'spawn-protection'):
            values.extend(key + '=' + value for value in re.findall(r'(?m)^' + key + r'=([0-9]{1,5})\r?$', properties))
        files['server.properties'] = ('\n'.join(values) + '\n').encode()
        if yaml.safe_load(configuration(role, 'spigot.yml'))['settings']['bungeecord'] is not True:
            raise SetupError('本番の転送設定が違います')
        files['spigot.yml'] = b'settings:\n  bungeecord: true\n'
        files['config/paper-global.yml'] = b'proxies:\n  bungee-cord:\n    online-mode: false\n'
        files['plugins/BlueMap/core.conf'] = b'accept-download: false\n'
        files['plugins/BlueMap/webserver.conf'] = b'enabled: false\n'
        maps = kubectl('-n', 'minecraft', 'exec', 'deployment/minecraft-' + role, '-c', 'minecraft-' + role, '--', 'find', '/data/plugins/BlueMap/maps', '-maxdepth', '1', '-type', 'f', '-name', '*.conf', '-printf', '%f\n').stdout.decode().splitlines()
        if len(maps) != 6 or len(set(maps)) != 6:
            raise SetupError('本番の六つの地図設定がそろっていません')
        for index, world in enumerate(('world', 'world_nether', 'world_the_end', 'resource', 'resource_nether', 'resource_the_end')):
            files[f'plugins/BlueMap/maps/{index}.conf'] = json.dumps({'world': world, 'storage': 'sql'}).encode()
        files['plugins/BlueMap/storages/sql.conf'] = json.dumps({'storage-type': 'sql', 'connection-url': 'jdbc:mysql://' + targets['database'] + ':3306/' + role, 'connection-properties': {'user': 'test', 'password': 'test-ephemeral'}}).encode()
        allowed = [{'uuid': str(uuid.UUID(bytes=hashlib.md5(('OfflinePlayer:' + player).encode()).digest(), version=3)), 'name': player} for player in (name, *observers)]
        files['whitelist.json'] = json.dumps(allowed).encode()
        files['ops.json'] = json.dumps([{'uuid': str(offline), 'name': name, 'level': 4, 'bypassesPlayerLimit': False}]).encode()
        from game.minecraft.resource_datapack import files as dimensions
        files.update({'world/datapacks/linux-resources/' + path: raw for path, raw in dimensions().items()})
    luck = yaml.safe_load(configuration(role, 'plugins/LuckPerms/config.yml'))
    if luck.get('server') != role or luck.get('storage-method') not in ('mariadb', 'mysql'):
        raise SetupError('権限の保存方式が違います')
    luck = {'server': role, 'storage-method': luck['storage-method'], 'data': {'address': targets['database'], 'database': 'permissions', 'username': 'test', 'password': 'test-ephemeral'}}
    files['plugins/LuckPerms/config.yml'] = yaml.safe_dump(luck).encode()
    return files


######################################################################################################################################################
# configuration 関数
# 固定した設定だけをメモリーへ読み、本番の内容を結果やログに出さない。
######################################################################################################################################################
def configuration(role, path):
    if role not in ROLES or not re.fullmatch(r'[A-Za-z0-9_./-]+', path) or path.startswith('/') or '..' in path.split('/'):
        raise SetupError('ゲーム設定の読み取り先が不正です')
    root = '/server/' if role == 'proxy' else '/data/'
    raw = kubectl('-n', 'minecraft', 'exec', 'deployment/minecraft-' + role, '-c', 'minecraft-' + role, '--', 'cat', root + path).stdout
    if not raw or len(raw) > 1024 * 1024:
        raise SetupError('ゲーム設定を読み取れません')
    return raw


######################################################################################################################################################
# observe 関数
# 結果の型、項目、長さを確認し成功フラグの代用を拒否する。
######################################################################################################################################################
def observe(guest, name='java-client'):
    value = guest.call('read', name)
    if value == {}:
        return {}
    if not isinstance(value, dict) or set(value) != {'alive', 'step', 'spawns', 'positions', 'mode', 'world', 'markers', 'refused'}:
        raise SetupError('観測項目が違います')
    if any(type(value[key]) is not int for key in ('step', 'spawns', 'positions', 'mode')) or any(type(value[key]) is not bool for key in ('alive', 'refused')):
        raise SetupError('観測値の型が違います')
    if not isinstance(value['world'], str) or not isinstance(value['markers'], list) or not all(isinstance(item, str) for item in value['markers']):
        raise SetupError('合図の形式が違います')
    return value


######################################################################################################################################################
# console 関数
# 試験用コンソールだけに一行ずつ操作を送る。
######################################################################################################################################################
def console(guest, role, command):
    if role not in ROLES or '\n' in command or '\r' in command:
        raise SetupError('ゲーム操作の指定が違います')
    guest.call('console', role, command)


######################################################################################################################################################
# upload 関数
# 一度の送信で一つの操作だけを渡す。
######################################################################################################################################################
def upload(guest, role, files):
    (name, raw), = files.items()
    guest.call({'request.json': 'request', 'client-command.json': 'command'}[name], role, json.loads(raw))


######################################################################################################################################################
# start 関数
# 接続役ごとの動作を開始する。
######################################################################################################################################################
def start(guest, request, name='java-client'):
    guest.call('request', name, request)
    guest.call('start', name)


######################################################################################################################################################
# wait_for 関数
# 接続した証拠がそろうまで期限付きで待つ。
######################################################################################################################################################
def wait_for(guest, predicate, seconds=60, client='java-client'):
    for _ in range(seconds):
        value = observe(guest, client)
        if predicate(value):
            return value
        time.sleep(1)
    raise SetupError('ゲーム操作の応答が時間内にそろいません')


######################################################################################################################################################
# connect 関数
# 本物のゲーム接続で入場と往復を観測し、各サーバーから合図を返す。
######################################################################################################################################################
def connect(guest, context):
    guest.call('verify')
    for index, player in enumerate(context['observers'], 1):
        observer = 'observer' + str(index)
        start(guest, {'host': context['targets']['proxy'], 'name': player, 'watch': context['name'], 'negative': False}, observer)
        wait_for(guest, lambda value: value.get('alive') and value.get('positions', 0) > 0, client=observer)
        if index == 2:
            upload(guest, observer, {'client-command.json': b'{"step":1,"command":"server server2"}'})
            marker = 'test-' + uuid.uuid4().hex
            for _ in range(60):
                console(guest, 'server2', 'tellraw ' + player + ' ' + json.dumps({'text': marker}))
                if marker in observe(guest, observer).get('markers', []):
                    break
                time.sleep(1)
            else:
                raise SetupError('挨拶を読む接続の移動先を確認できません')
    start(guest, {'host': context['targets']['proxy'], 'name': context['name'], 'negative': False})
    first = wait_for(guest, lambda value: value.get('alive') and value.get('spawns', 0) > 0 and value.get('positions', 0) > 0)
    checks = {'M02-01': True}
    marker = 'test-' + uuid.uuid4().hex
    console(guest, 'server1', 'tellraw ' + context['name'] + ' ' + json.dumps({'text': marker}))
    wait_for(guest, lambda value: marker in value.get('markers', []))
    for step, role in enumerate(('server2', 'server1'), 1):
        upload(guest, 'java-client', {'client-command.json': json.dumps({'step': step, 'command': 'server ' + role}).encode()})
        moved = wait_for(guest, lambda value: value.get('spawns', 0) > first['spawns'])
        marker = 'test-' + uuid.uuid4().hex
        console(guest, role, 'tellraw ' + context['name'] + ' ' + json.dumps({'text': marker}))
        moved = wait_for(guest, lambda value: marker in value.get('markers', []))
        checks['M02-02' if role == 'server1' else 'M02-03'] = True
        first = moved
    # 権限を外す前後で同じ操作を行い、画面の拒否と実際のモードの両方を読む。
    console(guest, 'server1', 'deop ' + context['name'])
    upload(guest, 'java-client', {'client-command.json': b'{"step":3,"command":"gamemode creative"}'})
    denied = wait_for(guest, lambda value: value.get('step') == 3 and 'permission-denied' in value.get('markers', []))
    checks['M05-02'] = denied.get('mode') == 0
    console(guest, 'server1', 'op ' + context['name'])
    upload(guest, 'java-client', {'client-command.json': b'{"step":4,"command":"gamemode creative"}'})
    wait_for(guest, lambda value: value.get('mode') == 1)
    checks['M05-03'] = True
    upload(guest, 'java-client', {'client-command.json': b'{"step":5,"command":"gamemode spectator"}'})
    wait_for(guest, lambda value: value.get('mode') == 3)
    for index, dimension in enumerate(('resource', 'resource_nether', 'resource_the_end', 'overworld'), 1):
        operation = {'step': index + 5, 'command': 'execute in minecraft:' + dimension + ' run tp @s 0 100 0'}
        upload(guest, 'java-client', {'client-command.json': json.dumps(operation).encode()})
        wait_for(guest, lambda value: value.get('world') == 'minecraft:' + dimension)
        if index < 4:
            checks['M07-0' + str(index)] = True
    upload(guest, 'java-client', {'client-command.json': b'{"step":10,"command":"gamemode survival"}'})
    wait_for(guest, lambda value: value.get('mode') == 0)
    checks['M07-04'] = True
    # Javaを切断してから同じ試験名で統合版を動かす。
    guest.call('stop', 'java-client')
    time.sleep(2)
    java_greetings = {}
    for index in (1, 2):
        observed = observe(guest, 'observer' + str(index))
        java_greetings[index] = {kind: observed.get('markers', []).count('greeting-' + kind) for kind in ('login', 'logout')}
    upload(guest, 'bedrock-client', {'request.json': json.dumps({'host': context['targets']['proxy'], 'name': context['name']}).encode()})
    guest.call('start', 'bedrock-client')
    first = wait_for(guest, lambda value: value.get('alive') and value.get('spawns', 0) > 0, client='bedrock-client')
    for step, role in enumerate(('server1', 'server2', 'server1')):
        if step:
            upload(guest, 'bedrock-client', {'client-command.json': json.dumps({'step': step, 'command': 'server ' + role}).encode()})
        marker = 'test-' + uuid.uuid4().hex
        for _ in range(60):
            console(guest, role, 'tellraw ' + context['name'] + ' ' + json.dumps({'text': marker}))
            observed = observe(guest, 'bedrock-client')
            if marker in observed.get('markers', []):
                break
            time.sleep(1)
        else:
            raise SetupError('統合版の移動先からの合図を確認できません')
        checks[('M03-01', 'M03-03', 'M03-02')[step]] = True
        first = observed
    guest.call('stop', 'bedrock-client')
    time.sleep(2)
    for index in (1, 2):
        observed = observe(guest, 'observer' + str(index))
        for offset, kind in enumerate(('login', 'logout'), 1):
            before = java_greetings[index][kind]
            after = observed.get('markers', []).count('greeting-' + kind)
            checks['M04-0' + str((index - 1) * 2 + offset)] = before >= 1 and after > before
    # whitelistにない試験名は、正常入場した同じ接続経路で拒否されることを要求する。
    start(guest, {'host': context['targets']['proxy'], 'name': 'test_' + uuid.uuid4().hex[:10], 'negative': False})
    rejected = wait_for(guest, lambda value: 'whitelist-denied' in value.get('markers', []))
    checks['M05-01'] = rejected.get('spawns') == 0
    return checks


######################################################################################################################################################
# run 関数
# 手動と週次で起動、観測、回収の全手順を共有する。
######################################################################################################################################################
def run(phase, state, settings, evidence=None):
    from confirmation.run.confirmation_automatic import ISOLATED
    if phase not in ('weekly', '作り直し前'):
        raise SetupError('隔離ゲーム接続の実行区分が違います')
    context = {'targets': trial_guest.ADDRESSES, 'name': 'test_' + uuid.uuid4().hex[:10], 'observers': ['test_w1' + uuid.uuid4().hex[:8], 'test_w2' + uuid.uuid4().hex[:8]]}
    peaks = {}
    path = state / 'game-trial-result.json' if state is not None else None
    try:
        lock = client_lock()
        result = trial_control.execute(settings, state, lambda folder, record: trial_media.stage(folder, record, lock, context), lambda guest: connect(guest, context), peaks)
        if set(result) != set(ISOLATED) or any(type(value) is not bool for value in result.values()):
            raise SetupError('隔離試験の17件がそろっていません')
        if evidence is not None:
            evidence['M11-01'] = peaks.get('verified_boot') is True
            evidence['M11-02'] = peaks.get('verified_isolation') is True
            if phase == 'weekly':
                evidence['M11-05'] = None if not peaks.get('p95') else (
                    all(result.values()) and peaks.get('removed') is True
                    and peaks['elapsed'] <= trial_control.LIMIT['seconds'] and peaks['cleanup'] <= 300
                    and all(key in peaks for key in ('api_ms', 'game_ms', 'osd_ms'))
                )
        private_write(path, json.dumps({**result, 'maxima': peaks}))
        return result
    except Exception as error:
        message = str(error) if isinstance(error, SetupError) and str(error).startswith(('試験機の不足量', '101', 'H01-03', '隔離試験の中断', '前回の試験機', '保守処理', '試験機または所有', 'Ceph')) else '隔離試験の準備、観測または回収に失敗'
        if state is not None:
            private_write(path, json.dumps({'reason': message, 'maxima': peaks}, ensure_ascii=False))
        raise
