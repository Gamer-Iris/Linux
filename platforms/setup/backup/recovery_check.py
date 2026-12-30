######################################################################################################################################################
# ファイル   : recovery_check.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""NICを外した復旧VMでetcdとAPIだけを検査する。"""
import base64
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

ROOT = Path('/root/linux-recovery')
CTR = ['ctr', '-n', 'k8s.io']
ADMIN = ['kubectl', '--kubeconfig=/etc/kubernetes/admin.conf', '--request-timeout=10s']


######################################################################################################################################################
# run 関数
# 出力は照合にだけ使い、エラーにも秘密を出さない。
######################################################################################################################################################
def run(*args):
    return subprocess.run(args, check=True, capture_output=True, timeout=180).stdout


######################################################################################################################################################
# require 関数
# 条件を満たさない構成での起動を拒否する。
######################################################################################################################################################
def require(condition):
    if not condition:
        raise ValueError()


######################################################################################################################################################
# wait 関数
# 起動直後のAPIとetcdの応答を待つ。
######################################################################################################################################################
def wait(*args):
    for _ in range(60):
        try:
            return run(*args)
        except subprocess.CalledProcessError:
            time.sleep(2)
    raise TimeoutError()


######################################################################################################################################################
# isolate 関数
# kubeletを起こさず保存した静的Podの引数で2つのプロセスを起動する。
######################################################################################################################################################
def isolate(plan):
    import yaml
    require(not Path('/sys/class/net/eth0').exists())
    require(all(p.name == 'lo' or not (p / 'device').exists() for p in Path('/sys/class/net').iterdir()))
    require(run('systemctl', 'show', '-p', 'ActiveState', '--value', 'kubelet').strip() == b'inactive')
    ip = plan['ip']
    run('ip', 'address', 'replace', ip + '/32', 'dev', 'lo')
    manifests = Path('/etc/kubernetes/manifests')
    etcd = yaml.safe_load((manifests / 'etcd.yaml').read_bytes())['spec']['containers'][0]['command']
    api = yaml.safe_load((manifests / 'kube-apiserver.yaml').read_bytes())['spec']['containers'][0]['command']
    peer = 'https://' + ip + ':2380'
    require(etcd[0] == 'etcd' and '--name=ubuntu-101' in etcd and '--initial-advertise-peer-urls=' + peer in etcd)
    require(api[0] == 'kube-apiserver' and '--encryption-provider-config=/etc/kubernetes/linux-security/encryption.json' in api)
    require('--advertise-address=' + ip in api and '--data-dir=/var/lib/etcd' in etcd)
    data = Path('/var/lib/etcd')
    original = ROOT / 'original'
    if not original.exists():
        data.rename(original)
    data.mkdir(mode=0o700, exist_ok=True)
    prefix = CTR + ['run', '--rm', '--net-host']
    for path in ('/etc/kubernetes', '/var/lib/etcd', '/var/log/kubernetes-audit', '/etc/ssl/certs'):
        Path(path).mkdir(parents=True, exist_ok=True)
        prefix.extend(['--mount', f'type=bind,src={path},dst={path},options=rbind:rw'])
    if not (data / 'member').exists():
        run(
            *prefix, '--mount', f'type=bind,src={ROOT},dst=/restore,options=rbind:rw',
            plan['etcd'], 'recover-snapshot', 'etcdutl', 'snapshot', 'restore', '/restore/etcd', '--data-dir=/restore/fresh',
            '--name=ubuntu-101', '--initial-cluster=ubuntu-101=' + peer, '--initial-advertise-peer-urls=' + peer,
            '--bump-revision=1000000000', '--mark-compacted'
        )
        (ROOT / 'fresh/member').rename(data / 'member')
    for key, args in [('etcd', etcd), ('api', api)]:
        name = 'recover-' + key
        if name.encode() not in run(*CTR, 'tasks', 'ls', '-q').split():
            run('systemd-run', '--collect', '--unit=' + name, *prefix, plan[key], name, *args)
        if key == 'etcd':
            output = wait(
                *CTR, 'tasks', 'exec', '--exec-id', 'revision', name, 'etcdctl', '--endpoints=https://127.0.0.1:2379',
                '--cacert=/etc/kubernetes/pki/etcd/ca.crt', '--cert=/etc/kubernetes/pki/etcd/healthcheck-client.crt',
                '--key=/etc/kubernetes/pki/etcd/healthcheck-client.key', 'get', '/registry/namespaces/kube-system', '-w', 'json'
            )
            result = json.loads(output)
            require(result['count'] == 1 and result['header']['revision'] >= plan['revision'] + 1000000000)
    return result['header']['revision']


######################################################################################################################################################
# inventory 関数
# 鍵の内容を返さず全Secretの復号とPV・PVC対応を検査する。
######################################################################################################################################################
def inventory(plan):
    wait(*ADMIN, 'get', '--raw=/readyz')
    uid = json.loads(run(*ADMIN, 'get', 'ns', 'kube-system', '-o', 'json'))['metadata']['uid']
    require(uid == plan['uid'])
    secrets = json.loads(run(*ADMIN, 'get', 'secrets', '-A', '-o', 'json'))['items']
    canary = [s for s in secrets if s['metadata']['namespace'] == 'kube-system' and s['metadata']['name'] == 'linux-encryption-check']
    require(len(canary) == 1)
    value = hashlib.sha256(base64.b64decode(canary[0]['data']['check'], validate=True)).hexdigest()
    require(value == plan['canary'])
    claims = []
    volumes = []
    for obj in json.loads(run(*ADMIN, 'get', 'pvc', '-A', '-o', 'json'))['items']:
        meta = obj['metadata']
        require(obj['status']['phase'] == 'Bound')
        claims.append([meta['namespace'], meta['name'], meta['uid'], obj['spec']['volumeName']])
    for obj in json.loads(run(*ADMIN, 'get', 'pv', '-o', 'json'))['items']:
        meta, spec = obj['metadata'], obj['spec']
        ref, driver = spec['claimRef'], spec['csi']
        require(obj['status']['phase'] == 'Bound')
        values = driver.get('volumeAttributes', {})
        row = [
            ref['namespace'], ref['name'], ref['uid'], meta['name'], meta['uid'], driver['driver'], driver['volumeHandle'],
            values.get('clusterID'), values.get('fsName'), driver.get('readOnly', False)
        ]
        volumes.append(row)
    keys = [row for row in secrets if row['metadata']['namespace'] == 'sealed-secrets' and 'sealedsecrets.bitnami.com/sealed-secrets-key' in row['metadata'].get('labels', {})]
    fingerprints = sorted(hashlib.sha256(base64.b64decode(row['data']['tls.key'], validate=True)).hexdigest() for row in keys)
    return {'uid': uid, 'canary': value, 'volumes': volumes, 'claims': claims, 'api': 200, 'fingerprints': fingerprints}


######################################################################################################################################################
# restore_cloud 関数
# 復旧時だけ作った無効化ファイルを除き、既存のものは変えない。
######################################################################################################################################################
def restore_cloud(path, disabled):
    require(not path.is_symlink())
    if not disabled and path.exists():
        require(path.is_file() and path.stat().st_size == 0)
        path.unlink()
    require(path.is_file() == disabled)
    return path.is_file()


######################################################################################################################################################
# check_timer 関数
# 起動直後の処理が終わり、次回時刻が設定されるまで待つ。
######################################################################################################################################################
def check_timer(name, deadline):
    while time.monotonic() < deadline:
        require(run('systemctl', 'is-active', name).strip() == b'active')
        rows = json.loads(run('systemctl', 'list-timers', '--all', '--output=json', name))
        require(len(rows) == 1 and rows[0]['unit'] == name)
        scheduled = rows[0]['next']
        if isinstance(scheduled, int) and time.time_ns() // 1000 < scheduled < 2**64 - 1:
            return
        time.sleep(2)
    raise TimeoutError()


######################################################################################################################################################
# finish 関数
# 回収後にマスクを戻し、元から有効なタイマーだけを始動する。
######################################################################################################################################################
def finish(folder, timers):
    names = ('linux-operations-update.timer', 'linux-game-recovery.timer')
    require(set(timers) == set(names) and set(timers.values()) <= {'enabled', 'disabled', 'masked'})
    for name in (*names, 'linux-backup-recover.service'):
        if timers.get(name) == 'masked':
            continue
        path = folder / name
        held = path.with_suffix(path.suffix + '.held')
        if path.is_symlink() and path.readlink() == Path('/dev/null'):
            path.unlink()
        if held.is_file() and not path.exists():
            held.rename(path)
    run('systemctl', 'daemon-reload')
    enabled = [name for name in names if timers[name] == 'enabled']
    if enabled:
        for name in enabled:
            require(run('systemctl', 'is-enabled', name).strip() == b'enabled')
        run('systemctl', 'start', *enabled)
        deadline = time.monotonic() + 360
        for name in enabled:
            check_timer(name, deadline)


######################################################################################################################################################
# workspace 関数
# 世代と実行ごとに専用の作業先を限定する。
######################################################################################################################################################
def workspace(base, name):
    require(re.fullmatch(r'recovery-[0-9]{8}t[0-9]{6}z-[a-f0-9]{8}-[a-f0-9]{8}', name))
    path = base / name
    require(path.resolve() == path)
    return path


######################################################################################################################################################
# reclaim 関数
# 切戻し終了後、次の全退避より先に元データと展開物を回収する。
######################################################################################################################################################
def reclaim(path):
    require(path.resolve() == path)
    if path.exists():
        require({p.name for p in path.iterdir()} <= {'original', 'fresh', 'etcd'})
        shutil.rmtree(path)
    require(not path.is_symlink() and not path.exists() and not any(path.parent.iterdir()))


######################################################################################################################################################
# transitions 関数
# ノードと各Podの準備完了、アプリの最終同期の時刻を取得する。
######################################################################################################################################################
def transitions():
    from datetime import datetime
    groups = {name: [] for name in ('node-csi', 'database', 'apps', 'sync')}
    ready = set()
    for kind in ('nodes', 'pods', 'applications.argoproj.io'):
        rows = json.loads(run(*ADMIN, 'get', kind, '-A', '-o', 'json'))['items']
        for row in rows:
            meta, status = row['metadata'], row['status']
            name = meta['name']
            ns = meta.get('namespace')
            if kind == 'applications.argoproj.io':
                if ns == 'argocd' and status['sync']['status'] == 'Synced':
                    end = status.get('operationState', {}).get('finishedAt')
                    if end:
                        groups['sync'].append(datetime.fromisoformat(end.replace('Z', '+00:00')).timestamp())
                continue
            if kind == 'nodes' or 'cephfsplugin' in name:
                group = 'node-csi'
            elif ns == 'mariadb-phpmyadmin' and name.startswith('mariadb-phpmyadmin-mariadb-deployment-'):
                group = 'database'
            elif ns in ('homepage', 'navidrome', 'minecraft'):
                group = 'apps'
            else:
                continue
            for condition in status.get('conditions', []):
                if condition['type'] == 'Ready' and condition['status'] == 'True':
                    if group == 'node-csi':
                        ready.add(name if kind == 'nodes' else 'csi')
                    groups[group].append(datetime.fromisoformat(condition['lastTransitionTime'].replace('Z', '+00:00')).timestamp())
    if not {'ubuntu-101', 'ubuntu-201', 'ubuntu-301', 'csi'} <= ready:
        groups['node-csi'] = []
    return groups


######################################################################################################################################################
# main 関数
# 検査先と切替後の101で実行できる段階を分ける。
######################################################################################################################################################
def main(action):
    global ROOT
    ROOT = workspace(ROOT, sys.argv[2])
    plan = json.loads(sys.argv[3])
    require(run('hostname', '-s').strip() == b'ubuntu-101')
    if action == 'check':
        revision = isolate(plan)
        result = inventory(plan)
        result['revision'] = revision
        try:
            previous = subprocess.run(
                [
                    *CTR, 'tasks', 'exec', '--exec-id', 'previous', 'recover-etcd', 'etcdctl', '--endpoints=https://127.0.0.1:2379',
                    '--cacert=/etc/kubernetes/pki/etcd/ca.crt', '--cert=/etc/kubernetes/pki/etcd/healthcheck-client.crt',
                    '--key=/etc/kubernetes/pki/etcd/healthcheck-client.key', 'get', '/registry/namespaces/kube-system',
                    '--rev=' + str(plan['revision']), '--keys-only'
                ], capture_output=True, timeout=15
            )
            if previous.returncode == 0:
                result['old_watches'] = 1
            elif b'required revision has been compacted' in previous.stderr:
                result['old_watches'] = 0
            tasks = set(run(*CTR, 'tasks', 'ls', '-q').split())
            if tasks == {b'recover-etcd', b'recover-api'}:
                result.update(controllers=0, csi=0)
        except (OSError, subprocess.SubprocessError):
            pass
        run(*ADMIN, '-n', 'argocd', 'patch', 'application', 'cloudflare', '--type=merge', '-p', '{"spec":{"syncPolicy":{"automated":null}}}')
        run(*ADMIN, '-n', 'cloudflare', 'scale', 'deployment/cloudflare', '--replicas=0')
        run(*ADMIN, '-n', 'cloudflare', 'delete', 'pod', '--all', '--wait=false')
        print(json.dumps(result))
        return
    require(any((p / 'device').exists() for p in Path('/sys/class/net').iterdir()))
    if action == 'cloud':
        reclaim(ROOT)
        disabled = restore_cloud(Path('/etc/cloud/cloud-init.disabled'), plan['cloud_disabled'])
        print(json.dumps({'disabled': disabled}))
        return
    if action == 'finish':
        finish(Path('/etc/systemd/system'), plan['timers'])
        print(json.dumps({'enabled': sorted(name for name, mode in plan['timers'].items() if mode == 'enabled')}))
        return
    if action == 'backup':
        require(not ROOT.exists() and not ROOT.is_symlink() and not any(ROOT.parent.iterdir()))
        paths = list(Path('/home').glob('*/.local/state/linux-setup/cluster-uid'))
        require(len(paths) == 1 and paths[0].read_text().strip() == plan['uid'])
        state = paths[0].parent
        ready = state / 'operations-ready'
        if (state / 'operations-ready.held').exists() and not ready.exists():
            (state / 'operations-ready.held').rename(ready)
        if ready.exists():
            run('systemctl', 'start', '--no-block', 'linux-backup-weekly.service')
        else:
            home = state.parents[2]
            script = home / 'Linux/platforms/setup/setup.sh'
            run('systemd-run', '--collect', '--uid=' + home.name, '--setenv=HOME=' + str(home), '/bin/bash', str(script), 'backup', '--full')
        print('{}')
        return
    if action == 'activate':
        run('systemctl', 'unmask', 'kubelet.service')
        run('systemctl', 'start', 'kubelet.service')
    wait(*ADMIN, 'get', '--raw=/readyz')
    nodes = ['node/ubuntu-101'] if action == 'activate' else ['node/ubuntu-' + n for n in ('101', '201', '301')]
    run(*ADMIN, 'wait', '--for=condition=Ready', '--timeout=150s', *nodes)
    for node in nodes:
        target = node.split('/')[1]
        args = ADMIN + ['-n', 'kube-node-lease', 'get', 'lease', target, '-o', 'jsonpath={.spec.renewTime}']
        before = run(*args)
        for _ in range(30):
            time.sleep(2)
            if before and run(*args) > before:
                break
        else:
            raise TimeoutError()
    result = inventory(plan)
    if action == 'activate':
        result['api_at'] = time.time()
    if action == 'full':
        try:
            result['transitions'] = transitions()
        except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError):
            pass
        paths = list(Path('/home').glob('*/.local/state/linux-setup/cluster-uid'))
        require(len(paths) == 1 and paths[0].read_text().strip() == plan['uid'])
        state = paths[0].parent
        require(not (state / 'backup-pending.json').exists())
        current = (state / 'latest-full-backup').read_text().strip()
        require(len(current) == 25 and '/' not in current)
        mark = json.loads((state / 'operations' / current / 'backup-complete.json').read_bytes())
        require(mark['run'] == current and mark['full'] and mark['backup_complete'] and mark['cluster_uid'] == plan['uid'])
        result['full'] = current
        database = mark.get('database', {})
        if database.get('catalogue') and database.get('accounts'):
            structure = {db: {key: table.get('schema_sha256') for key, table in rows.items()} for db, rows in database['catalogue'].items()}
            result['database'] = hashlib.sha256(json.dumps([structure, database['accounts']], sort_keys=True).encode()).hexdigest()
        result['permits'] = sum((state / key).exists() for key in ('published', 'production-published.json', 'publication-test.json'))
        result['manifest'] = hashlib.sha256(json.dumps(mark).encode()).hexdigest()
    print(json.dumps(result))


if __name__ == '__main__':
    try:
        main(sys.argv[1])
    except Exception:
        raise SystemExit(1) from None
