######################################################################################################################################################
# ファイル   : confirmation_collect.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""前後比較の対象を、読み取り専用の命令で収集する。"""
import json
import re
import shlex
import time
from pathlib import Path

from apps import kubectl
from core.automation_runtime import command
from core.operations_runtime import Remote
from maintenance.optional_services import enabled
from security.ssh_keys import SetupError


######################################################################################################################################################
# stable 関数
# 時刻や使用量を除き、識別子の順で安定した一覧を返す。
######################################################################################################################################################
def stable(rows, fields):
    return sorted(({key: row.get(key) for key in fields} for row in rows), key=lambda row: json.dumps(row, sort_keys=True))


######################################################################################################################################################
# protected 関数
# 別用途のVMと、保護する二台の全VM・CT・保存先・ネットワークを読む。
######################################################################################################################################################
def protected(settings, remote=None):
    remote = remote or Remote(settings)
    tasks = {}
    for host, vmid in (('pve-04', 401), ('pve-05', 501)):
        ##############################################################################################################################################
        # machine 関数
        # 設定、起動状態、設定された全diskを読み取る。
        ##############################################################################################################################################
        def machine(host=host, vmid=vmid):
            config = remote.run(host, 'qm config ' + str(vmid) + '\n').stdout.decode()
            rows = dict(line.split(': ', 1) for line in config.splitlines() if ': ' in line)
            status = remote.run(host, 'qm status ' + str(vmid) + '\n').stdout.decode().strip()
            disks = {key: value for key, value in rows.items() if key.startswith(('scsi', 'sata', 'ide', 'virtio', 'unused')) and key[-1:].isdigit()}
            if not rows or not disks or status not in ('status: running', 'status: stopped', 'status: paused'):
                raise SetupError('保護対象VMの読み取りが不完全です')
            return {'config': rows, 'status': status, 'disks': disks}
        tasks['VM-' + str(vmid)] = machine
        for kind, fields in [('qemu', ('vmid', 'name', 'status', 'template')), ('lxc', ('vmid', 'name', 'status', 'template')), ('storage', ('storage', 'type', 'active', 'enabled', 'shared', 'content')), ('network', None)]:
            ##########################################################################################################################################
            # read 関数
            # 機器の一覧から、普段変動する統計だけを除く。
            ##########################################################################################################################################
            def read(host=host, kind=kind, fields=fields):
                rows = json.loads(remote.run(host, 'pvesh get /nodes/' + host + '/' + kind + ' --output-format json\n').stdout)
                if not isinstance(rows, list):
                    raise SetupError('保護する一覧が読めません')
                return stable(rows, fields) if fields else sorted(rows, key=lambda row: row['iface'])
            tasks[host + '-' + kind] = read
    return tasks


######################################################################################################################################################
# repository 関数
# 九台のcommit・取得元・変更と、実際に稼働中のPodの版を読む。
######################################################################################################################################################
def repository(settings):
    remote = Remote(settings)
    tasks = {}
    for name in sorted(remote.hosts):
        ##############################################################################################################################################
        # read 関数
        # ログインユーザーの資材を読み、変更や取得は行わない。
        ##############################################################################################################################################
        def read(name=name):
            script = 'set -eu\ntest "$(hostname -s)" = ' + shlex.quote(name) + '\ncd "$HOME/Linux"\n'
            values = []
            for arguments in ('rev-parse HEAD', 'remote get-url origin', 'status --porcelain --untracked-files=normal'):
                values.append(command(remote.base(name) + ['bash -s'], data=(script + 'git ' + arguments + '\n').encode()).stdout.decode().strip())
            if not re.fullmatch('[a-f0-9]{40}', values[0]) or not values[1]:
                raise SetupError('取得元の記録が読めません')
            return {'commit': values[0], 'origin': values[1], 'dirty': values[2]}
        tasks[name] = read

    ##################################################################################################################################################
    # pods 関数
    # 再作成で変わるPod名を除き、配置と実image IDの組を比較する。
    ##################################################################################################################################################
    def pods():
        wait_workloads()
        rows = json.loads(kubectl('get', 'pods', '-A', '-o', 'json').stdout)['items']
        values = []
        for row in rows:
            if any(owner.get('kind') == 'Job' for owner in row['metadata'].get('ownerReferences', [])):
                continue
            if row['metadata'].get('deletionTimestamp'):
                continue
            if row.get('status', {}).get('phase') != 'Running':
                continue
            for item in row['status'].get('containerStatuses', []):
                if not item.get('imageID'):
                    raise SetupError('稼働中の版が読めません')
                values.append({'namespace': row['metadata']['namespace'], 'container': item['name'], 'image': item['image'], 'imageID': item['imageID']})
        if not values:
            raise SetupError('稼働中のPodがありません')
        return sorted(values, key=lambda item: json.dumps(item, sort_keys=True))
    tasks['pods'] = pods
    return tasks


######################################################################################################################################################
# wait_workloads 関数
# 常駐処理の更新完了を最大約150秒待ち、一時的な増員を比較しない。
######################################################################################################################################################
def wait_workloads(attempts=31, interval=5):
    for attempt in range(attempts):
        rows = json.loads(kubectl('get', 'deployments,statefulsets,daemonsets', '-A', '-o', 'json', '--request-timeout=10s').stdout)['items']
        stable = True
        for row in rows:
            spec, status = row['spec'], row.get('status', {})
            stable &= status.get('observedGeneration', 0) >= row['metadata']['generation']
            if row['kind'] == 'DaemonSet':
                count = status['desiredNumberScheduled']
                stable &= all(status.get(key, 0) == count for key in ('updatedNumberScheduled', 'numberReady', 'numberAvailable')) and status.get('numberUnavailable', 0) == 0
            else:
                count = spec.get('replicas', 1)
                stable &= all(status.get(key, 0) == count for key in ('replicas', 'updatedReplicas', 'readyReplicas'))
                if row['kind'] == 'StatefulSet' and count:
                    stable &= bool(status.get('currentRevision')) and status.get('currentRevision') == status.get('updateRevision')
        if stable:
            return
        if attempt + 1 < attempts:
            time.sleep(interval)
    raise SetupError('常駐処理の更新が上限までに完了しませんでした')


######################################################################################################################################################
# game_closed 関数
# 全VMのゲーム通信の遮断を実際のルールと照合する。
######################################################################################################################################################
def game_closed(settings):
    from security.node_guard_control import game_access
    game_access(settings, 'closed')
    return True


######################################################################################################################################################
# configuration 関数
# 全設定と退避共有の検体、ゲームの遮断、利用中の音楽共有を比較する。
######################################################################################################################################################
def configuration(settings, state=None):
    from confirmation.configuration.confirmation_configuration import providers; from confirmation.configuration.confirmation_configuration import physical; from confirmation.configuration.confirmation_configuration import webhook
    from confirmation.run.confirmation_readonly import content_digest
    tasks = {'settings': lambda: settings, 'game_closed': lambda: game_closed(settings), 'discord': lambda: webhook(settings)}
    if enabled(settings)['smb']:
        tasks['music'] = lambda: content_digest('navidrome', 'navidrome', '/music')
    local = state or Path.home() / '.local/state/linux-setup'
    tasks['backup_sample'] = lambda: smb_auth(settings, share(settings, backup=True), local, sample=True)
    for number in ('O13-04', 'O13-05'):
        tasks[number] = lambda number=number: providers(settings, raw=True, only=number)[number]
    for name in ('pve-04', 'pve-05', 'pve-06'):
        tasks[name] = lambda name=name: physical(settings, host=name)
    return tasks


######################################################################################################################################################
# physical_auth 関数
# 現在値の成功と一時値の拒否を、一台につき各一回だけ試す。
######################################################################################################################################################
def physical_auth(settings, temporary, numbers=None):
    remote, old = Remote(settings), Remote(temporary)
    result = {}
    for index, name in enumerate(('pve-04', 'pve-05', 'pve-06'), 1):
        if numbers is not None and 'O13-0' + str(index) not in numbers:
            continue
        try:
            new_value, old_value = remote.hosts[name]['password'], old.hosts[name]['password']
            if new_value == old_value:
                result['O13-0' + str(index)] = None
                continue
            from confirmation.configuration.confirmation_credentials import sudo_pair
            result['O13-0' + str(index)] = sudo_pair(remote, name, old_value, new_value)
        except Exception:
            result['O13-0' + str(index)] = None
    return result


######################################################################################################################################################
# share 関数
# 音楽を使わないときは退避共有の接続情報を照合に使う。
######################################################################################################################################################
def share(settings, *, backup=False):
    if not backup and enabled(settings)['smb']:
        return settings['smb']
    data = settings['backup']
    return dict(ip=data['smb_server'], share=data['smb_share'], username=data['smb_username'], password=data['smb_password'])


######################################################################################################################################################
# service_auth 関数
# 対象ごとに現在値と一時値を一回ずつ試し、通信失敗を認証拒否に数えない。
######################################################################################################################################################
def service_auth(settings, temporary=None, state=None, numbers=None, *, backup=False):
    import urllib.request
    import urllib.error
    import urllib.parse
    from core.automation_runtime import NoRedirect

    ##################################################################################################################################################
    # http 関数
    # 固定したサービスの認証応答だけを確認する。
    ##################################################################################################################################################
    def http(url, token=None):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != 'https' or parsed.hostname not in ('api.github.com', 'api.cloudflare.com', 'discord.com', 'discordapp.com') or parsed.username or parsed.password:
            raise SetupError('認証確認の照会先が違います')
        request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + token} if token else {})
        try:
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=20) as response:
                data = json.loads(response.read(1024 * 1024))
                if parsed.hostname == 'api.cloudflare.com':
                    return data.get('success') is True and data.get('result', {}).get('status') == 'active'
                return response.status == 200
        except urllib.error.HTTPError as error:
            rejected = (401, 404) if parsed.hostname in ('discord.com', 'discordapp.com') else (401,)
            return False if error.code in rejected else None
    actions = {
        'O13-04': (lambda value: http('https://api.github.com/user', value), lambda value: value['github']['token']),
        'O13-05': (lambda value: http('https://api.cloudflare.com/client/v4/user/tokens/verify', value), lambda value: value['cloudflare']['api_token']),
        'O13-07': (lambda value: http(value), lambda value: value['discord']['url']),
        'O13-08': (lambda value: smb_auth(settings, dict(share(settings, backup=backup), username=value['username'], password=value['password']), state), lambda value: share(value, backup=backup))
    }
    results = {}
    if numbers is None or 'O13-06' in numbers:
        try:
            results['O13-06'] = game_closed(settings)
        except Exception:
            results['O13-06'] = None
    for number, (check, select) in actions.items():
        if numbers is not None and number not in numbers:
            continue
        try:
            current = select(settings)
            if number == 'O13-07':
                from confirmation.run.confirmation_evidence import installed
                results[number] = check(current) and installed(settings)
                continue
            if temporary is None:
                results[number] = check(current)
                continue
            previous = select(temporary)
            credential = (lambda value: (value.get('username'), value.get('password'))) if number == 'O13-08' else (lambda value: value)
            if credential(current) == credential(previous):
                results[number] = None
                continue
            first = check(current)
            if first is not True:
                results[number] = first
                continue
            second = check(previous)
            results[number] = None if first is None or second is None else first is True and second is False
        except Exception:
            results[number] = None
    return results


######################################################################################################################################################
# smb_auth 関数
# 独立した読取り専用mountで認証し、解除できた場合だけ一時ファイルを消す。
######################################################################################################################################################
def smb_auth(settings, value, state=None, *, sample=False):
    from security.ssh_keys import with_values
    from core.automation_runtime import private_write
    import secrets
    if state is None:
        raise SetupError('共有試験の後片付け記録先が必要です')
    for name in ('username', 'password', 'ip', 'share'):
        if not isinstance(value.get(name), str) or not value[name] or any(char in value[name] for char in '\r\n\x00'):
            raise SetupError('共有認証の入力が不正です')
    journal = state / 'confirmation-compare-smb.json'
    if journal.exists() or journal.is_symlink():
        raise SetupError('共有試験の後片付けが残っています')
    cluster = (state / 'cluster-uid').read_text().strip() if sample else ''
    if sample and not re.fullmatch('[a-f0-9-]{36}', cluster):
        raise SetupError('退避先の識別子を確認できません')
    owner = secrets.token_hex(16)
    private_write(journal, json.dumps({'owner': owner}))
    script = r'''work=/run/linux-confirmation-smb-$OWNER
mkdir -m 700 -- "$work"
printf '%s' "$OWNER" > "$work/owner"
cleanup() {
    if mountpoint -q "$work/mount"; then umount "$work/mount" || return 1; fi
    rm -f -- "$work/credentials" "$work/error" "$work/owner"
    rmdir -- "$work/mount" "$work"
}
trap cleanup EXIT
mkdir "$work/mount"
printf 'username=%s\npassword=%s\n' "$LOGIN" "$PASSWORD" > "$work/credentials"
chmod 600 "$work/credentials"
if mount -t cifs "$SOURCE" "$work/mount" -o "ro,vers=3.1.1,seal,credentials=$work/credentials" 2>"$work/error"; then
    if [ -n "$CLUSTER" ]; then
        file="$work/mount/linux-production/$CLUSTER/owner.json"
        test -f "$file" && test ! -L "$file" && sha256sum < "$file"
    else
        printf OK
    fi
elif grep -q 'mount error(13)' "$work/error"; then
    printf DENIED
else
    printf UNREADABLE
fi
'''
    try:
        response = Remote(settings).run('ubuntu-101', with_values(script, OWNER=owner, CLUSTER=cluster, LOGIN=value['username'], PASSWORD=value['password'], SOURCE='//' + value['ip'] + '/' + value['share'])).stdout.strip()
    finally:
        cleanup_smb(settings, state)
    if sample:
        if not re.fullmatch(rb'[a-f0-9]{64}  -', response):
            raise SetupError('退避先の検体を読めません')
        return response[:64].decode()
    return True if response == b'OK' else False if response == b'DENIED' else None


######################################################################################################################################################
# cleanup_smb 関数
# 中断した読取り専用の共有接続を、所属照合後に解除する。
######################################################################################################################################################
def cleanup_smb(settings, state):
    from confirmation.recovery.confirmation_operations import private_json
    from security.ssh_keys import with_values
    path = state / 'confirmation-compare-smb.json'
    if not path.exists():
        return
    owner = private_json(path).get('owner', '')
    if not re.fullmatch('[a-f0-9]{32}', owner):
        raise SetupError('共有試験の所属が違います')
    script = r'''work=/run/linux-confirmation-smb-$OWNER
[ ! -L "$work" ]
if [ -e "$work" ]; then
    [ ! -L "$work/owner" ] && [ "$(cat "$work/owner")" = "$OWNER" ]
    [ ! -L "$work/mount" ]
    if mountpoint -q "$work/mount"; then umount "$work/mount"; fi
    rm -f -- "$work/credentials" "$work/error" "$work/owner"
    if [ -d "$work/mount" ]; then rmdir -- "$work/mount"; fi
    rmdir -- "$work"
fi
[ ! -e "$work" ]
'''
    Remote(settings).run('ubuntu-101', with_values(script, OWNER=owner))
    path.unlink()
