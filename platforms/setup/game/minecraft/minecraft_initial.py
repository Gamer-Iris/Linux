######################################################################################################################################################
# ファイル   : minecraft_initial.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Quiesce, back up and initialize only the three owned Minecraft volumes."""
import base64
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

import yaml
from core.automation_runtime import NoRedirect; from core.automation_runtime import private_write; from core.automation_runtime import record_output
from apps import ROOT, kubectl, resource, forward, sql
from game.minecraft.minecraft_artifacts import pinned_plugins; from game.minecraft.minecraft_artifacts import greetmate
from security.ssh_keys import SetupError; from security.ssh_keys import with_values
from game.minecraft.resource_datapack import install as install_resource_datapack





NAMES = ('minecraft-proxy', 'minecraft-server1', 'minecraft-server2')
PVCS = {name + '-pvc' for name in NAMES}
POD = 'minecraft-pvc-emergency-maintenance'
LOCK = 'linux-initial-setup-lock'
MOUNT = '/mnt/cephfs/'


######################################################################################################################################################
# digest 関数
# 設定やファイルの内容をSHA-256で識別する。
# @param  data               : 対象バイト列
# @return 値                  : 16進のchecksum
######################################################################################################################################################
def digest(data):
    return hashlib.sha256(data).hexdigest()


######################################################################################################################################################
# patch_resource 関数
# 対象資源へJSON merge patchを標準入力で渡す。
# @param  kind               : 変更するKubernetes資源の種類
# @param  name               : 変更する資源の名前
# @param  namespace          : 資源を配置したnamespace
# @param  value              : 変更内容
# @return なし
# @note   API失敗をそのまま停止へ伝える。
######################################################################################################################################################
def patch_resource(kind, name, namespace, value):
    kubectl('-n', namespace, 'patch', kind, name, '--type=merge', '--patch-file=/dev/stdin', data=json.dumps(value).encode())


######################################################################################################################################################
# safe_path 関数
# 3つのMinecraft mount配下だけを許し、絶対パスと親への移動を拒否する。
# @param  relative           : 対象の相対パス
# @return 値                  : 保守Pod内の絶対パス
######################################################################################################################################################
def safe_path(relative):
    path = PurePosixPath(relative)
    if path.is_absolute() or '..' in path.parts or not path.parts or path.parts[0] not in NAMES:
        raise SetupError('Minecraft PVC以外のパスは変更できません')
    return MOUNT + path.as_posix()


######################################################################################################################################################
# read_file 関数
# 対象パスが実パスと一致する通常ファイルであることを確認して読み出す。
# @param  relative           : 相対パス
# @param  optional           : ファイルの不在を許すか
# @return 値                  : 内容のバイト列。許可した不在時はNone
######################################################################################################################################################
def read_file(relative, optional=False):
    path = safe_path(relative)
    script = with_values(
        'set -eu\n[ "$(realpath -m "$FILE")" = "$FILE" ]\n'
        'if [ ! -e "$FILE" ]; then exit 44; fi\n[ -f "$FILE" ]\ncat -- "$FILE"\n', FILE=path
    )
    result = kubectl('-n', 'minecraft', 'exec', '-i', POD, '--', 'bash', '-s', data=script.encode(), accepted=(0, 44) if optional else (0,))
    return None if result.returncode == 44 else result.stdout


######################################################################################################################################################
# write_file 関数
# 読出し時からの内容一致を確認し、所有者を指定した一時ファイルからatomicに置換する。
# @param  relative           : 相対パス
# @param  content            : 新しいバイト列
# @param  previous           : 読出し時の内容、未作成ならNone
# @return なし
# @note   同じ内容なら書かず、競合やsymlinkは停止する。
######################################################################################################################################################
def write_file(relative, content, previous):
    if content == previous:
        return
    script = with_values(
        r'''set -euo pipefail
[ "$(realpath -m "$FILE")" = "$FILE" ]
if [ -e "$FILE" ]; then
    [ -f "$FILE" ] && [ ! -L "$FILE" ]
    [ "$(sha256sum < "$FILE" | cut -d' ' -f1)" = "$PREVIOUS" ]
else
    [ "$PREVIOUS" = absent ]
fi
install -d -o 1000 -g 1000 -m 750 "$(dirname "$FILE")"
temporary=$(mktemp "${FILE}.initial-XXXXXXXX")
trap 'rm -f -- "$temporary"' EXIT
printf '%s' "$CONTENT" | base64 -d > "$temporary"
[ "$(sha256sum < "$temporary" | cut -d' ' -f1)" = "$EXPECTED" ]
chmod 600 "$temporary"
chown 1000:1000 "$temporary"
mv -- "$temporary" "$FILE"
''', FILE=safe_path(relative), PREVIOUS=digest(previous) if previous is not None else 'absent',
        CONTENT=base64.b64encode(content).decode(), EXPECTED=digest(content)
    )
    kubectl('-n', 'minecraft', 'exec', '-i', POD, '--', 'bash', '-s', data=script.encode())


######################################################################################################################################################
# update_yaml 関数
# 既存のMinecraft YAMLを辞書として読み、指定した変更関数を適用して内容照合付きで保存する。
# @param  relative           : 設定パス
# @param  modify             : 辞書を変更する関数
# @return なし
# @note   辞書以外の書式は拒否する。
######################################################################################################################################################
def update_yaml(relative, modify):
    old = read_file(relative)
    value = yaml.safe_load(old)
    if not isinstance(value, dict):
        raise SetupError('Minecraftの設定形式を確認できません')
    modify(value)
    write_file(relative, yaml.safe_dump(value, allow_unicode=True, sort_keys=False).encode(), old)


######################################################################################################################################################
# pvc_users 関数
# Minecraft専用PVCのいずれかをmountしているPodを抽出する。
# @param  pods               : 調査するPod一覧
# @return 値                  : PVC利用Podの一覧
######################################################################################################################################################
def pvc_users(pods):
    return [pod for pod in pods if any(volume.get('persistentVolumeClaim', {}).get('claimName') in PVCS for volume in pod['spec'].get('volumes', []))]


######################################################################################################################################################
# verify_volumes 関数
# PVCの状態・接続先・PV参照を検査し、再実行時は前回の識別情報も照合する。
# @param state : 識別情報を保存・照合する場所。未指定なら現在の構成だけを検証する
# @return なし
# @note   別ボリュームや作り直しを検出したら停止する。
######################################################################################################################################################
def verify_volumes(state=None):
    identities = {}
    for name in sorted(PVCS):
        claim = resource('pvc', name, 'minecraft')
        if claim['status'].get('phase') != 'Bound' or claim['spec'].get('storageClassName') not in ('cephfs-storage-class', 'cephfs-storage-class-retain'):
            raise SetupError('Minecraft専用CephFS PVCを確認できません')
        pv = resource('pv', claim['spec']['volumeName'])
        reference = pv['spec']['claimRef']
        if reference['namespace'] != 'minecraft' or reference['name'] != name or reference['uid'] != claim['metadata']['uid']:
            raise SetupError('MinecraftのPVCとPVの対応が一致しません')
        driver = pv['spec'].get('csi', {})
        storage = resource('storageclass', claim['spec']['storageClassName'])
        if storage.get('provisioner') != 'rook-ceph.cephfs.csi.ceph.com' or driver.get('driver') != storage['provisioner'] or driver.get('volumeAttributes', {}).get('clusterID') != 'rook-ceph-external' or storage['parameters']['clusterID'] != 'rook-ceph-external':
            raise SetupError('MinecraftのPVが指定CephFSのCSIではありません')
        identities[name] = [claim['metadata']['uid'], pv['metadata']['uid'], driver['volumeHandle']]
    if state is not None:
        path = state / 'volume-identities.json'
        if path.exists() and json.loads(path.read_text()) != identities:
            raise SetupError('MinecraftのPVCまたはPVが前回から変わっています')
        private_write(path, json.dumps(identities))


######################################################################################################################################################
# acquire 関数
# Minecraftの取得元と保守lockを確認し、元の自動同期・CronJobを記録してから止める。
# @param  settings           : GitHub取得先
# @param  state              : 初期設定の状態先
# @return 値                  : 元の同期設定。実行中Jobが終わるまでPVCを変更しない
######################################################################################################################################################
def acquire(settings, state):
    expected_repo = f"https://github.com/{settings['github']['owner']}/Linux.git"
    application = resource('application', 'minecraft', 'argocd')
    source = application['spec'].get('source', {})
    if source.get('repoURL') != expected_repo or source.get('path', '').removeprefix('./') != 'platforms/kubernetes/apps/minecraft':
        raise SetupError('Minecraft Applicationの取得元が設定と一致しません')
    uid = resource('namespace', 'kube-system')['metadata']['uid']
    owner = digest(str(state.resolve()).encode())
    result = kubectl('-n', 'minecraft', 'get', 'configmap', LOCK, '--ignore-not-found', '-o', 'json').stdout
    if result:
        lock = json.loads(result)
        if lock.get('data') != {'cluster_uid': uid, 'purpose': 'apps-initial', 'owner': owner}:
            raise SetupError('別のMinecraft保守が進行中です')
    else:
        lock = {
            'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': LOCK, 'namespace': 'minecraft'},
            'data': {'cluster_uid': uid, 'purpose': 'apps-initial', 'owner': owner}
        }
        kubectl('create', '-f', '-', data=json.dumps(lock).encode())
    record = state / 'scheduling.json'
    if not record.exists():
        crons = resource('cronjobs', namespace='minecraft')['items']
        private_write(
            record, json.dumps(
                {
                    'automated': application['spec'].get('syncPolicy', {}).get('automated'),
                    'application_uid': application['metadata']['uid'],
                    'cron_uids': {job['metadata']['name']: job['metadata']['uid'] for job in crons},
                    'crons': {job['metadata']['name']: job['spec'].get('suspend', False) for job in crons}
                }
            )
        )
    previous = json.loads(record.read_text())
    verify_scheduling(previous)
    patch_resource('application', 'minecraft', 'argocd', {'spec': {'syncPolicy': {'automated': None}}})
    for name in previous['crons']:
        patch_resource('cronjob', name, 'minecraft', {'spec': {'suspend': True}})
    for _ in range(120):
        if not any(job.get('status', {}).get('active', 0) for job in resource('jobs', namespace='minecraft')['items']):
            return previous
        time.sleep(5)
    raise SetupError('実行中のMinecraft保守Jobが終わりません。PVCは変更していません')


######################################################################################################################################################
# verify_scheduling 関数
# 保存済みApplicationとCronJobが、同名の別資源へ置き換わっていないか検査する。
# @param  previous           : 元のUIDを持つ記録
# @return なし
# @note   UID不一致は停止する。
######################################################################################################################################################
def verify_scheduling(previous):
    if resource('application', 'minecraft', 'argocd')['metadata']['uid'] != previous['application_uid']:
        raise SetupError('Minecraft Applicationが記録後に作り直されています')
    for name, uid in previous['cron_uids'].items():
        if resource('cronjob', name, 'minecraft')['metadata']['uid'] != uid:
            raise SetupError('Minecraft CronJobが記録後に作り直されています')


######################################################################################################################################################
# restore_scheduling 関数
# UIDを再照合してから、元のCronJob停止状態とArgo CD自動同期設定へ戻す。
# @param  previous           : 初期設定前の記録
# @return なし
######################################################################################################################################################
def restore_scheduling(previous):
    verify_scheduling(previous)
    for name, suspended in previous['crons'].items():
        patch_resource('cronjob', name, 'minecraft', {'spec': {'suspend': suspended}})
    patch_resource('application', 'minecraft', 'argocd', {'spec': {'syncPolicy': {'automated': previous['automated']}}})


######################################################################################################################################################
# stop 関数
# 固定3台を停止し、保守Pod以外によるPVC利用がなくなるまで待つ。
# @return なし
# @note   利用Podが残る場合は書込みへ進まない。
######################################################################################################################################################
def stop():
    for name in NAMES:
        kubectl('-n', 'minecraft', 'scale', 'deployment/' + name, '--replicas=0')
    for _ in range(120):
        users = pvc_users(resource('pods', namespace='minecraft')['items'])
        if not any(pod['metadata']['name'] != POD for pod in users):
            return
        time.sleep(5)
    raise SetupError('Minecraft PVCを使用中のPodがあります。書き込みません')


######################################################################################################################################################
# maintenance_pod 関数
# 固定テンプレートで保守Podを作るか、既存Podの用途・PVC・mount・imageを照合して利用する。
# @param  owner              : 復元または設定変更の保守処理
# @return なし
# @note   手動Podや別構成を引き継がず停止する。
######################################################################################################################################################
def maintenance_pod(*, owner=None):
    template = yaml.safe_load((ROOT / 'platforms/setup/tools/minecraft-maintenance-pod.yml').read_text(encoding='utf-8'))
    existing = kubectl('-n', 'minecraft', 'get', 'pod', POD, '--ignore-not-found', '-o', 'json').stdout
    if existing:
        pod = json.loads(existing)
        if owner is not None:
            owner.check_work_pod(pod)
        if pod['metadata'].get('annotations', {}).get('linux-setup-purpose') != (owner.purpose if owner else 'apps-initial'):
            raise SetupError('手動の作業Podが残っています。自動で引き継ぎません')
        actual = {volume.get('persistentVolumeClaim', {}).get('claimName') for volume in pod['spec']['volumes']} - {None}
        if actual != PVCS:
            raise SetupError('作業PodのPVCが一致しません')
        spec = pod['spec']
        from backup.backup_volumes import check_pod_safety
        check_pod_safety(spec, template['spec'])
        if (
            len(spec.get('containers', [])) != 1 or spec.get('initContainers') or spec.get('hostNetwork')
            or spec.get('volumes') != template['spec']['volumes']
            or spec['containers'][0].get('volumeMounts') != template['spec']['containers'][0]['volumeMounts']
            or spec['containers'][0]['image'] != template['spec']['containers'][0]['image']
        ):
            raise SetupError('作業Podのmountまたは実行imageが固定資材と一致しません')
    else:
        pod = template
        pod['metadata']['annotations'] = {'linux-setup-purpose': owner.purpose if owner else 'apps-initial'}
        if owner is not None:
            owner.create_work_pod(pod)
        else:
            kubectl('create', '-f', '-', data=json.dumps(pod).encode())
    kubectl('-n', 'minecraft', 'wait', '--for=condition=Ready', 'pod/' + POD, '--timeout=300s')


######################################################################################################################################################
# backup 関数
# 3つのPVC内容を管理VMへ退避し、容量の余裕・取得完了・checksumを記録する。
# @param  state              : 所有者限定の保存先
# @param  label              : 変更前の退避段階名
# @return なし
# @note   既存archiveは記録との一致を検証して再利用する。
######################################################################################################################################################
def backup(state, label):
    archive = state / (label + '.tar.gz')
    record = state / (label + '.json')
    if archive.exists():
        if not record.exists():
            raise SetupError('退避archiveに完了記録がありません。上書きしません')
        expected = json.loads(record.read_text())['sha256']
        with archive.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
                raise SetupError('退避archiveのchecksumが一致しません')
        return
    sizes = kubectl('-n', 'minecraft', 'exec', POD, '--', 'du', '-sb', *[MOUNT + name for name in NAMES]).stdout.decode().splitlines()
    total = sum(int(line.split()[0]) for line in sizes)
    if len(sizes) != 3 or shutil.disk_usage(state).free < total * 1.1 + 1024 ** 3:
        raise SetupError('ubuntu-101に初期設定前の退避容量がありません。PVCは変更しません')
    partial = state / (label + '-' + str(time.time_ns()) + '.partial')
    with partial.open('xb') as output:
        partial.chmod(0o600)
        process = subprocess.Popen(['kubectl', '-n', 'minecraft', 'exec', POD, '--', 'tar', '--sparse', '-czf', '-', '-C', MOUNT, *NAMES], stdout=output, stderr=subprocess.PIPE)
        try:
            _, error = process.communicate(timeout=3600)
        except subprocess.TimeoutExpired:
            process.kill()
            _, error = process.communicate()
            raise SetupError('Minecraft退避が時間切れになりました。' + record_output(error, 'timeout')) from None
        if process.returncode:
            raise SetupError('Minecraft退避に失敗しました。' + record_output(error, process.returncode))
    with partial.open('rb') as stream:
        checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
    private_write(record, json.dumps({'sha256': checksum, 'size': partial.stat().st_size}))
    partial.rename(archive)


######################################################################################################################################################
# start 関数
# 保守Podを検証して削除し、他のPVC利用がないことを確認して3台を起動する。
# @return なし
# @note   各Deploymentの起動完了まで待つ。
######################################################################################################################################################
def start():
    # Podの削除でマウントを解放し、PVCのデータは削除しない。
    existing = kubectl('-n', 'minecraft', 'get', 'pod', POD, '--ignore-not-found', '-o', 'json').stdout
    if existing:
        maintenance_pod()  # Refuse a replaced or foreign Pod before deleting it.
    kubectl('-n', 'minecraft', 'delete', 'pod', POD, '--ignore-not-found', '--wait=true', '--timeout=300s')
    if pvc_users(resource('pods', namespace='minecraft')['items']):
        raise SetupError('起動前に別のPVC利用Podが見つかりました')
    for name in NAMES:
        kubectl('-n', 'minecraft', 'scale', 'deployment/' + name, '--replicas=1')
    for name in NAMES:
        kubectl('-n', 'minecraft', 'rollout', 'status', 'deployment/' + name, '--timeout=900s')


######################################################################################################################################################
# install_plugins 関数
# 検証済みJARをproxy・Paperへ割り当て、重複名や別内容の既存JARを上書きせず停止する。
# @param  artifacts          : plugin名から検証済みJAR内容への辞書
# @return なし
# @note   BlueMapの初回リソース取得設定も準備する。
######################################################################################################################################################
def install_plugins(artifacts):
    allocation = {
        'minecraft-proxy': ('luckperms-bungee', 'geyser', 'floodgate'),
        'minecraft-server1': ('bluemap', 'luckperms-bukkit', 'viaversion', 'greetmate', 'chunky', 'lunachat'),
        'minecraft-server2': ('bluemap', 'luckperms-bukkit', 'viaversion', 'greetmate', 'chunky', 'lunachat')
    }
    for name, plugins in allocation.items():
        existing = kubectl('-n', 'minecraft', 'exec', POD, '--', 'find', MOUNT + name + '/plugins', '-maxdepth', '1', '-type', 'f', '-name', '*.jar', '-printf', '%f\n').stdout.decode().splitlines()
        if set(existing) - {plugin + '.jar' for plugin in plugins}:
            raise SetupError('別名の既存plugin JARがあります。重複配置を避けるため変更しません')
        for plugin in plugins:
            path = name + '/plugins/' + plugin + '.jar'
            old = read_file(path, optional=True)
            if old is not None and old != artifacts[plugin]:
                raise SetupError('同名の別のplugin JARがあります。初期設定では上書きしません')
            write_file(path, artifacts[plugin], old)
    # 初回読込みで地図ファイルを生成するには資源のダウンロードを許可する。
    with zipfile.ZipFile(io.BytesIO(artifacts['bluemap'])) as archive:
        template = archive.read('de/bluecolored/bluemap/config/core.conf')
    for name in NAMES[1:]:
        path = name + '/plugins/BlueMap/core.conf'
        previous = read_file(path, optional=True)
        source = (previous if previous is not None else template).decode()
        updated, count = re.subn(r'(?m)^accept-download:\s*(?:true|false)\s*$', 'accept-download: true', source)
        if count != 1:
            raise SetupError('BlueMap coreの固定版書式を確認できません')
        write_file(path, updated.encode(), previous)
        from game.minecraft.minecraft_privacy import prepare_webserver
        prepare_webserver(name)


######################################################################################################################################################
# forwarding 関数
# world名を検査してから、Bungeeの認証付き転送とPaper側の受信設定をそろえる。
# @return なし
# @note   既存のlistener構成が違えば変更しない。
######################################################################################################################################################
def forwarding():
    verify_worlds()
    presentation = yaml.safe_load((ROOT / 'platforms/kubernetes/apps/minecraft/settings/minecraft-presentation.yml').read_text(encoding='utf-8'))

    ##################################################################################################################################################
    # proxy 関数
    # 1つのBungee listenerと固定2サーバーへの転送先を設定する。
    # @param  value              : 既存のproxy設定辞書
    # @return なし
    # @note   online modeとIP転送を有効にする。
    ##################################################################################################################################################
    def proxy(value):
        listeners = value.get('listeners')
        if not isinstance(listeners, list) or len(listeners) != 1:
            raise SetupError('BungeeCordのlistener構成が初期構成と違います')
        value['online_mode'], value['ip_forward'] = True, True
        value['connection_throttle'], value['connection_throttle_limit'] = 4000, 3
        value['servers'] = {f'server{i}': {'address': f'minecraft-server{i}.minecraft.svc.cluster.local:25565', 'restricted': False, 'motd': presentation['servers'][f'server{i}']} for i in (1, 2)}
        listeners[0].update(host='0.0.0.0:25565', priorities=['server1'], forced_hosts={}, motd=presentation['proxy'])
    update_yaml('minecraft-proxy/config.yml', proxy)
    icon = (ROOT / 'platforms/kubernetes/apps/minecraft/img/server-icon.png').read_bytes()
    for name in NAMES:
        path = name + '/server-icon.png'
        write_file(path, icon, read_file(path, optional=True))
    for name in NAMES[1:]:
        update_yaml(name + '/spigot.yml', lambda data: data.setdefault('settings', {}).update(bungeecord=True))
        update_yaml(name + '/config/paper-global.yml', lambda data: data.setdefault('proxies', {}).setdefault('bungee-cord', {}).update({'online-mode': True}))


######################################################################################################################################################
# verify_worlds 関数
# Paper 2台のserver.propertiesが、worldという単一のワールド名を指定しているか確認する。
# @return なし
# @note   別名を自動変更せず停止する。
######################################################################################################################################################
def verify_worlds():
    for name in NAMES[1:]:
        properties = read_file(name + '/server.properties').decode()
        if re.findall(r'(?m)^level-name=([^\r\n]*)\r?$', properties) != ['world']:
            raise SetupError('Minecraftのワールド名がworldではありません。変更せず停止します')


######################################################################################################################################################
# wait_generated 関数
# plugin設定と鍵の生成を待ち、BlueMapは通常3・資源3の地図設定まで確認する。
# @return なし
# @note   期限内にそろわなければSetupError。
######################################################################################################################################################
def wait_generated():
    files = {
        'minecraft-proxy': ['/server/plugins/Geyser-BungeeCord/config.yml', '/server/plugins/floodgate/key.pem', '/server/plugins/LuckPerms/config.yml'],
        **{name: ['/data/plugins/BlueMap/core.conf', '/data/plugins/LuckPerms/config.yml', '/data/plugins/Chunky/config.yml', '/data/plugins/LunaChat/config.yml'] for name in NAMES[1:]}
    }
    for name, paths in files.items():
        for path in paths:
            for _ in range(120):
                result = kubectl('-n', 'minecraft', 'exec', 'deployment/' + name, '-c', name, '--', 'test', '-s', path, accepted=(0, 1))
                if result.returncode == 0:
                    break
                time.sleep(5)
            else:
                raise SetupError('pluginの初回設定生成を確認できません')
    for name in NAMES[1:]:
        # BlueMapは初回読込み時に地図設定を非同期で作成する。
        # core.confは起動前からあるため準備完了の根拠にしない。
        for _ in range(120):
            result = kubectl(
                '-n', 'minecraft', 'exec', 'deployment/' + name, '-c', name, '--', 'sh', '-ec',
                'test -d /data/plugins/BlueMap/maps && find /data/plugins/BlueMap/maps -maxdepth 1 -type f -name "*.conf" | wc -l', accepted=(0, 1)
            )
            if result.returncode == 0 and result.stdout.strip() in (b'6', b'7'):
                break
            time.sleep(5)
        else:
            raise SetupError('BlueMapの通常3種類と資源3種類の地図生成が時間切れになりました')


######################################################################################################################################################
# configure_plugins 関数
# LuckPermsとBlueMapのDB接続・地図保存先を設定し、Geyserの接続先設定へつなぐ。
# @param  settings           : DBとMinecraftの設定
# @param  component          : 適用するpluginの種類。allは全て
# @return なし
# @note   想定外のtable-prefixや固定版の書式は拒否する。
######################################################################################################################################################
def configure_plugins(settings, component='all'):
    databases = settings['databases']
    for index, name in enumerate(NAMES):
        luck = databases['database3']

        ##############################################################################################################################################
        # configure_luck 関数
        # 共通DBの接続値とサーバー識別名をLuckPermsへ設定し、別のtable-prefixを拒否する。
        # @param  value              : 既存のLuckPerms設定辞書
        # @return なし
        ##############################################################################################################################################
        def configure_luck(value):
            if value.get('data', {}).get('table-prefix', 'luckperms_') != 'luckperms_':
                raise SetupError('LuckPermsの既存table-prefixが固定の構成と違います')
            value.update({'server': 'proxy' if index == 0 else 'server' + str(index), 'storage-method': databases['oss'], 'use-server-uuid-cache': True})
            value.setdefault('data', {}).update(address=databases['address'], database=luck['databasename'], username=luck['username'], password=luck['password'])
        if component in ('all', 'luckperms'):
            update_yaml(name + '/plugins/LuckPerms/config.yml', configure_luck)
        if index == 0 or component not in ('all', 'bluemap'):
            continue
        db = databases['database' + str(index)]
        config = {
            'storage-type': 'sql', 'connection-url': f"jdbc:mysql://{databases['address']}:3306/{db['databasename']}",
            'connection-properties': {'user': db['username'], 'password': db['password']}
        }
        path = name + '/plugins/BlueMap/storages/sql.conf'
        write_file(path, json.dumps(config).encode(), read_file(path, optional=True))
        from game.minecraft.minecraft_configuration import spawn_map
        spawn_map(name)
        maps = generated_maps(name)
        from game.minecraft.minecraft_privacy import disable_stored_players
        disable_stored_players(name)
        # HOCONが受け付けるJSONの値だけを指定し、他の生成設定を保つ。
        for filename, key, value in [
            ('core.conf', 'accept-download', True), ('webserver.conf', 'enabled', True),
            ('webserver.conf', 'port', 8103), ('webserver.conf', 'sse-enabled', False),
            ('plugin.conf', 'live-player-markers', False), ('plugin.conf', 'skin-download', False),
            *[(f'maps/{filename}', 'storage', 'sql') for filename in maps]
        ]:
            relative = name + '/plugins/BlueMap/' + filename
            old = read_file(relative)
            text = old.decode('utf-8')
            pattern = r'(?m)^([ \t]*)' + re.escape(key) + r'\s*[:=][^\r\n]*$'
            if len(re.findall(pattern, text)) != 1:
                raise SetupError('BlueMapの固定版設定の書式を確認できません')
            updated = re.sub(pattern, lambda match: match[1] + key + ': ' + json.dumps(value), text)
            write_file(relative, updated.encode(), old)
    if component in ('all', 'geysermc'):
        from game.minecraft.bedrock_address import configure
        configure(settings)
    from game.minecraft.minecraft_configuration import extra_plugins
    extra_plugins(component)


######################################################################################################################################################
# generated_maps 関数
# BlueMapの通常・資源6つと任意のspawn地図が、world内のdimensionへ一対一に対応するか検査する。
# @param  name               : 対象Paper
# @return 値                  : 検証済みmap設定ファイル名の一覧
######################################################################################################################################################
def generated_maps(name):
    # world内のディメンションごとに地図を扱う。
    folder = safe_path(name + '/plugins/BlueMap/maps')
    files = kubectl('-n', 'minecraft', 'exec', POD, '--', 'find', folder, '-maxdepth', '1', '-type', 'f', '-name', '*.conf', '-printf', '%f\n').stdout.decode().splitlines()
    dimensions = []
    for filename in files:
        if not re.fullmatch(r'[A-Za-z0-9_.-]+\.conf', filename):
            raise SetupError('BlueMap mapのファイル名を確認できません')
        text = read_file(name + '/plugins/BlueMap/maps/' + filename).decode()
        values = {}
        for field in ('world', 'dimension'):
            matches = re.findall(r'(?m)^' + field + r'\s*:\s*("[^"\r\n]+")\s*$', text)
            if len(matches) != 1:
                raise SetupError('BlueMap mapのworldとdimensionを確認できません')
            values[field] = json.loads(matches[0])
        if values['world'] not in ('world', './world', '/data/world'):
            raise SetupError('BlueMap mapがworld以外を参照しています。変更しません')
        dimensions.append(values['dimension'])
    expected = {'minecraft:overworld', 'minecraft:the_nether', 'minecraft:the_end', 'minecraft:resource', 'minecraft:resource_nether', 'minecraft:resource_the_end'}
    if len(files) != len(set(dimensions)) or set(dimensions) not in (expected, expected | {'minecraft:spawn'}):
        raise SetupError('BlueMapの通常3種類と資源3種類の地図を確認できません')
    return files


######################################################################################################################################################
# public_json 関数
# 公式プロフィールAPIのJSONを、転送禁止・サイズ上限・期限付きで読む。
# @param  url                : 公式の照会URL
# @return 値                  : 解析済みJSON。失敗時は応答本文を表示しない
######################################################################################################################################################
def public_json(url):
    try:
        with urllib.request.build_opener(NoRedirect()).open(url, timeout=30) as response:
            return json.loads(response.read(65536))
    except (urllib.error.URLError, ValueError):
        raise SetupError('プレイヤーの公式プロフィールを取得できません。名前と外部サービスの状態を確認してください') from None


######################################################################################################################################################
# resolve_profiles 関数
# Java名とBedrockのXUID・公式連携情報からUUIDを解決し、表示名と重複を検査する。
# @param  names              : whitelistに記入した名前の一覧
# @return 値                  : 記入名から実際の表示名・UUIDへの対応
######################################################################################################################################################
def resolve_profiles(names):
    profiles = {}
    for name in names:
        if name.startswith('bedrock:'):
            gamertag = name.removeprefix('bedrock:')
            value = public_json('https://api.geysermc.org/v2/xbox/xuid/' + urllib.parse.quote(gamertag, safe=''))
            xuid = value.get('xuid')
            if type(xuid) is not int or not 0 < xuid < 2 ** 63:
                raise SetupError('BedrockのXUIDを確認できません')
            linked = public_json('https://api.geysermc.org/v2/link/bedrock/' + str(xuid))
            if linked:
                if linked.get('bedrock_id') != xuid:
                    raise SetupError('BedrockとJavaの連携先が一致しません')
                identifier, player = str(uuid.UUID(linked['java_id'])), linked['java_name']
            else:
                identifier, player = str(uuid.UUID(int=xuid)), 'BE_' + gamertag.replace(' ', '_')
        else:
            if not re.fullmatch(r'[A-Za-z0-9_]{3,16}', name):
                raise SetupError('Javaプレイヤー名の形式が正しくありません')
            value = public_json('https://api.minecraftservices.com/minecraft/profile/lookup/name/' + name)
            identifier, player = str(uuid.UUID(value['id'])), value['name']
            if player.lower() != name.lower():
                raise SetupError('Javaプレイヤー名と公式プロフィールが一致しません')
        if not re.fullmatch(r'[A-Za-z0-9_.]{1,36}', player):
            raise SetupError('プレイヤーの表示名を確認できません')
        profiles[name] = {'name': player, 'uuid': identifier}
    if len({profile['uuid'] for profile in profiles.values()}) != len(profiles):
        raise SetupError('同じプレイヤーがJava・Bedrockなどで重複指定されています')
    return profiles


ADMIN_PERMISSIONS = ('greetmate.command.greetban', 'greetmate.command.greetrole', 'greetmate.command.greetunban')


######################################################################################################################################################
# permission_rows 関数
# 設定で付与する常設の管理権限だけを照合する。
# @param  database           : 検査済みのDB名
# @param  identifier         : プレイヤーのUUID
# @param  permission         : 権限名
# @return 値                  : 対象行のSQL条件
######################################################################################################################################################
def permission_rows(database, identifier, permission):
    return (
        f"FROM `{database}`.luckperms_user_permissions WHERE uuid='{identifier}' "
        f"AND permission='{permission}' AND value=1 AND expiry=0 AND server='global' AND world='global' AND contexts='{{}}'"
    )


######################################################################################################################################################
# configure_players 関数
# Floodgateの名前と連携規則を確認し、whitelist・管理者・GreetMate roleを一致させる。
# @param  settings           : 入場者と管理者の設定
# @param  removed            : 一覧ごとの削除承認済みUUID
# @return なし
# @note   承認のない入場者や管理者の削除は停止する。
######################################################################################################################################################
def configure_players(settings, *, removed=None):
    config = settings['applications']['minecraft']
    update_yaml('minecraft-proxy/plugins/floodgate/config.yml', lambda value: value.update({'username-prefix': 'BE_'}))
    floodgate = yaml.safe_load(read_file('minecraft-proxy/plugins/floodgate/config.yml'))
    link = floodgate.get('player-link', {})
    if (
        floodgate.get('username-prefix') != 'BE_' or floodgate.get('replace-spaces') is not True
        or link.get('enabled') is not True or link.get('enable-global-linking') is not True or link.get('enable-own-linking') is not False
    ):
        raise SetupError('Floodgateの名前・アカウント連携設定が初期構成と違います')
    profiles = resolve_profiles(config['whitelist'])
    removed = removed or {}
    files = []
    operators = [dict(profiles[name], level=4, bypassesPlayerLimit=False) for name in config['operators']]
    whitelist = list(profiles.values())
    for name in NAMES[1:]:
        for filename, entries, key in (('ops.json', operators, 'operators'), ('whitelist.json', whitelist, 'whitelist')):
            relative = name + '/' + filename
            old = read_file(relative, optional=True)
            current = json.loads(old) if old else []
            expected = {entry['uuid']: entry for entry in entries}
            approved = set(removed.get(key, []))
            if approved.intersection(expected) or not isinstance(current, list) or any(
                not isinstance(entry, dict) or entry.get('uuid') not in expected and entry.get('uuid') not in approved for entry in current
            ):
                raise SetupError('設定にない既存の管理者またはwhitelistがあります。削除しません')
            files.append((relative, json.dumps(entries).encode(), old))
    for relative, content, old in files:
        write_file(relative, content, old)
    revoked = [str(uuid.UUID(value)) for value in removed.get('operators', [])]
    for index in range(1, len(NAMES)):
        database = settings['databases']['database' + str(index)]['databasename']
        if not re.fullmatch(r'[A-Za-z0-9_]+', database):
            raise SetupError('GreetMateのDB名が正しくありません')
        for identifier in revoked:
            target = f"`{database}`.players"
            sql(f"UPDATE {target} SET role=0,update_time=NOW() WHERE uuid='{identifier}' AND role=4;\n")
            if sql(f"SELECT COUNT(*) FROM {target} WHERE uuid='{identifier}' AND role IN (3,4);\n").strip() != '0':
                raise SetupError('GreetMateの管理者roleが残っています。管理外の権限を確認してください')
        for operator in operators:
            # 厳密に検証したプロフィール名とUUIDだけを使い、任意のSQL入力を許さない。
            sql(f"INSERT INTO `{database}`.players (player_name,role,uuid,update_time) VALUES ('{operator['name']}',4,'{operator['uuid']}',NOW()) ON DUPLICATE KEY UPDATE player_name=VALUES(player_name),role=4,update_time=NOW();\n")
            if sql(f"SELECT role FROM `{database}`.players WHERE uuid='{operator['uuid']}';\n").strip() != '4':
                raise SetupError('GreetMateの管理者roleを確認できません')
    if revoked:
        database = settings['databases']['database3']['databasename']
        if not re.fullmatch(r'[A-Za-z0-9_]+', database):
            raise SetupError('LuckPermsのDB名が正しくありません')
        for identifier in revoked:
            for permission in ADMIN_PERMISSIONS:
                target = permission_rows(database, identifier, permission)
                sql("DELETE " + target + ";\n")
                if sql("SELECT COUNT(*) " + target + ";\n").strip() != '0':
                    raise SetupError('LuckPermsの管理権限を解除できません')
    private_write(Path.home() / '.local/state/linux-setup/minecraft/profiles.json', json.dumps(profiles))


######################################################################################################################################################
# grant_permissions 関数
# 管理者へGreetMateの3操作権限をRCON経由で設定し、LuckPerms DBへの保存を照合する。
# @param  settings           : 管理者とLuckPerms DB設定
# @return なし
# @note   反映が期限内に確認できなければ停止する。
######################################################################################################################################################
def grant_permissions(settings):
    profiles = json.loads((Path.home() / '.local/state/linux-setup/minecraft/profiles.json').read_text())
    database = settings['databases']['database3']['databasename']
    if not re.fullmatch(r'[A-Za-z0-9_]+', database):
        raise SetupError('LuckPermsのDB名が正しくありません')
    for name in NAMES[1:]:
        for account in settings['applications']['minecraft']['operators']:
            identifier = str(uuid.UUID(profiles[account]['uuid']))
            for permission in ADMIN_PERMISSIONS:
                kubectl(
                    '-n', 'minecraft', 'exec', 'deployment/' + name, '-c', name, '--', 'rcon-cli',
                    'lp', 'user', identifier, 'permission', 'set', permission, 'true'
                )
                # LuckPermsは非同期で処理するため、RCONの出力が空の場合もある。
                query = "SELECT COUNT(*) " + permission_rows(database, identifier, permission) + ";\n"
                for _ in range(30):
                    if sql(query).strip() == '1':
                        break
                    time.sleep(2)
                else:
                    raise SetupError('LuckPermsの管理権限を確認できません')


######################################################################################################################################################
# health 関数
# GreetMateの状態応答を解析し、DBと4pluginが全て正常であることを要求する。
# @param  response           : RCONからの応答文字列
# @return なし
# @note   欠落・余分な項目・falseはSetupError。
######################################################################################################################################################
def health(response):
    matches = re.findall(r'LINUX_SETUP_HEALTH:(\{[^\r\n]+\})', response)
    if len(matches) != 1:
        raise SetupError('GreetMateの状態確認応答を確認できません')
    value = json.loads(matches[0])
    if set(value) != {'database', 'Greetmate', 'BlueMap', 'LuckPerms', 'ViaVersion'} or any(item is not True for item in value.values()):
        raise SetupError('MinecraftのpluginまたはDB接続が正常ではありません')


######################################################################################################################################################
# verify_runtime 関数
# 資源ワールド、GreetMateの状態、Paper 2台のBlueMap HTTP応答を検証する。
# @return なし
# @note   どれか失敗したら初期設定や復帰を完了扱いにしない。
######################################################################################################################################################
def verify_runtime():
    from game.minecraft.resource_datapack import verify
    verify()
    for name in NAMES[1:]:
        result = kubectl('-n', 'minecraft', 'exec', 'deployment/' + name, '-c', name, '--', 'rcon-cli', 'greethealth')
        health(result.stdout.decode())
        with forward('minecraft', name, 8100) as base:
            with urllib.request.build_opener(NoRedirect()).open(base + '/', timeout=30) as response:
                if response.status != 200:
                    raise SetupError('BlueMapのHTTP応答を確認できません')


######################################################################################################################################################
# initialize 関数
# 所有PVCを退避してpluginと設定を2段階で導入し、稼働と権限確認後にだけ同期を戻す。
# @param  settings           : MinecraftとDBの設定
# @return なし
# @note   完了済みは退避して設定だけを再適用し、値の変更は専用運用手順へ案内する。
######################################################################################################################################################
def initialize(settings):
    state = Path.home() / '.local/state/linux-setup/minecraft'
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    plan = digest(json.dumps({'minecraft': settings['applications']['minecraft'], 'databases': settings['databases']}, sort_keys=True).encode())
    planned = state / 'plan'
    if planned.exists() and planned.read_text().strip() != plan:
        raise SetupError('Minecraft初期設定の途中または完了後に設定が変更されました。変更用の運用手順を使ってください')
    if (state / 'complete').exists():
        from game.minecraft.minecraft_configuration import reapply
        reapply(settings, 'all')
        return
    verify_volumes(state)
    folder = state / 'artifacts'
    artifacts = pinned_plugins(folder)
    artifacts['greetmate'] = greetmate(settings, folder)
    private_write(planned, plan)
    previous = acquire(settings, state)
    try:
        stop()
        maintenance_pod()
        verify_worlds()
        backup(state, 'before-plugins')
        install_plugins(artifacts)
        forwarding()
        install_resource_datapack()
        start()
        wait_generated()
        stop()
        maintenance_pod()
        backup(state, 'before-config')
        configure_plugins(settings)
        configure_players(settings)
        start()
        verify_runtime()
        grant_permissions(settings)
        restore_scheduling(previous)
        kubectl('-n', 'minecraft', 'delete', 'configmap', LOCK, '--wait=true')
        private_write(state / 'complete', 'complete\n')
    except Exception:
        # 編集に失敗したらロックとバックアップを残し、アプリを再起動しない。
        try:
            patch_resource('application', 'minecraft', 'argocd', {'spec': {'syncPolicy': {'automated': None}}})
            stop()
        except (SetupError, OSError):
            print('Minecraftの停止確認も失敗しました。保守lockを残して停止します', flush=True)
        raise
