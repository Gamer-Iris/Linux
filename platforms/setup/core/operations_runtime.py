######################################################################################################################################################
# ファイル   : operations_runtime.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Owned-target checks and resumable application quiescing for operations."""
import base64
from copy import deepcopy
import json
import inspect
from pathlib import Path
import re
import secrets
import time

from apps import kubectl, resource
from core.automation_runtime import command; from core.automation_runtime import private_write
from backup.backup_store import RUN_PATTERN
from game.minecraft.minecraft_initial import LOCK; from game.minecraft.minecraft_initial import patch_resource
from security.ssh_keys import SetupError; from security.ssh_keys import load_hosts; from security.ssh_keys import with_values




NAMESPACES = ('cloudflare', 'homepage', 'navidrome', 'minecraft', 'monitoring', 'mariadb-phpmyadmin')
DATABASE = 'mariadb-phpmyadmin-mariadb-deployment'


######################################################################################################################################################
# Remoteクラス
# 既知の9台だけへ、新しい専用SSH鍵と固定known_hostsで運用コマンドを送る窓口。
######################################################################################################################################################
class Remote:
    ##################################################################################################################################################
    # __init__メソッド
    # 設定から運用対象を組み立て、余分なサーバーや不足を拒否する。
    # @param  self               : self
    # @param  settings           : 9台の接続設定
    # @param  home               : 専用SSH鍵を置くホーム
    # @return なし
    # @note   対象集合が違えばSetupError。
    ##################################################################################################################################################
    def __init__(self, settings, home=None):
        self.home = home or Path.home()
        self.hosts = {host['name']: host for host in load_hosts(settings, ['proxmox', 'control_plane', 'workers'])}
        expected = {f'pve-0{i}' for i in range(1, 7)} | {'ubuntu-101', 'ubuntu-201', 'ubuntu-301'}
        if set(self.hosts) != expected:
            raise SetupError('運用の対象は既知の9台だけです')

    ##################################################################################################################################################
    # baseメソッド
    # 任意のSSH設定やagentを使わず、ホスト鍵の照合を必須とする引数を作る。
    # @param  self               : self
    # @param  name               : 許可されたホスト名
    # @return 値                  : SSHの共通引数配列
    ##################################################################################################################################################
    def base(self, name):
        if name not in self.hosts:
            raise SetupError('運用の接続先が対象の9台ではありません')
        host = self.hosts[name]
        return [
            'ssh', '-F', '/dev/null', '-T', '-i', str(self.home / '.ssh/id_ed25519'),
            '-o', 'IdentityAgent=none', '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes',
            '-o', 'PreferredAuthentications=publickey', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'UserKnownHostsFile=' + str(self.home / '.ssh/known_hosts'), '-o', 'GlobalKnownHostsFile=/dev/null',
            '-o', 'ConnectTimeout=10', host['user'] + '@' + host['ip']
        ]

    ##################################################################################################################################################
    # rootメソッド
    # 接続先のホスト名とパスワード不要のsudoを試し、必要な場合だけ標準入力用の認証を用意する。
    # @param  self               : self
    # @param  name               : 許可されたホスト名
    # @return 値                  : sudoのコマンド文字列と標準入力の先頭バイト列
    ##################################################################################################################################################
    def root(self, name):
        script = with_values('set -eu\n[ "$(hostname -s)" = "$EXPECTED" ] || exit 41\nsudo -kn true\n', EXPECTED=name)
        result = command(self.base(name) + ['bash -s'], data=script.encode(), accepted=(0, 1))
        if result.returncode == 0:
            return 'sudo -n', b''
        password = self.hosts[name]['password']
        if not password or any(c in password for c in '\r\n\x00'):
            raise SetupError('運用対象のsudo認証がありません')
        return "sudo -k -S -p ''", password.encode() + b'\n'

    ##################################################################################################################################################
    # sourceメソッド
    # rootで動く生成側スクリプトに、ホスト名確認・失敗停止・所有者限定のumaskを付ける。
    # @param  self               : self
    # @param  name               : 接続先
    # @param  script             : 実行するスクリプト
    # @param  read_only          : 読み取りだけの場合は管理記録を更新しない
    # @return 値                  : SSH引数とsudo認証を含む標準入力
    ##################################################################################################################################################
    def source(self, name, script, read_only=False):
        sudo, prefix = self.root(name)
        guarded = with_values('set -euo pipefail\numask 077\n[ "$(hostname -s)" = "$EXPECTED" ]\n' + script, EXPECTED=name)
        executable = 'python3 /var/lib/linux-setup-baseline/runtime.py track' if name.startswith('pve-') and not read_only else 'bash -s'
        if name.startswith('pve-') and not read_only:
            caller = inspect.stack()[2 if inspect.stack()[1].function == 'run' else 1]
            label = Path(caller.filename).stem + '.' + caller.function
            executable += ' --operation ' + label
        return self.base(name) + [sudo + ' ' + executable], prefix + guarded.encode()

    ##################################################################################################################################################
    # runメソッド
    # 対象確認付きスクリプトをSSHで実行し、期限と終了コードを検査する。
    # @param  self               : self
    # @param  name               : 接続先
    # @param  script             : 実行内容
    # @param  timeout            : 上限秒数
    # @param  read_only          : 読み取りだけの場合は管理記録を更新しない
    # @return 値                  : 共通commandの実行結果
    ##################################################################################################################################################
    def run(self, name, script, timeout=3600, read_only=False):
        if '--on-active=30s' in script and 'reboot' in script and name.startswith('pve-'):
            script = 'if systemctl is-active --quiet linux-update-reboot.timer; then systemctl stop linux-update-reboot.timer; fi\npython3 /var/lib/linux-setup-baseline/runtime.py prepare-reboot\ntest ! -f /var/lib/linux-setup-baseline/checkpoint-pending.json\n' + script
            read_only = True
        argv, payload = self.source(name, script, read_only=read_only)
        result = command(argv, data=payload, timeout=timeout)
        if name.startswith('pve-') and not read_only and result.stderr:
            print(name + ': 管理記録に警告があります。healthで確認してください', flush=True)
        return result

    ##################################################################################################################################################
    # consumerメソッド
    # 復元データを標準入力で受けられるよう、検証した専用パスへ受取スクリプトを先に配置する。
    # @param  self               : self
    # @param  name               : 接続先
    # @param  run                : 保守世代
    # @param  label              : 操作名
    # @param  script             : 受取処理
    # @return 値                  : 受取処理のSSH引数と認証用の入力
    ##################################################################################################################################################
    def consumer(self, name, run, label, script):
        if not re.fullmatch(RUN_PATTERN, run) or not re.fullmatch(r'[a-z0-9_-]+', label):
            raise SetupError('運用処理の識別子が正しくありません')
        folder = '/var/lib/linux-setup/operations/' + run
        path = folder + '/' + label + '.sh'
        guarded = with_values('set -euo pipefail\numask 077\n[ "$(hostname -s)" = "$EXPECTED" ]\n' + script, EXPECTED=name)
        install = with_values(
            r'''[ "$(realpath -m "$FOLDER")" = "$FOLDER" ]
install -d -m 700 "$FOLDER"
[ ! -L "$FILE" ]
temporary=$(mktemp "$FOLDER/script-XXXXXXXX")
printf '%s' "$BODY" | base64 -d > "$temporary"
chmod 600 "$temporary"
mv -- "$temporary" "$FILE"
''', FOLDER=folder, FILE=path, BODY=base64.b64encode(guarded.encode()).decode()
        )
        self.run(name, install)
        sudo, prefix = self.root(name)
        executable = 'python3 /var/lib/linux-setup-baseline/runtime.py track-file --script-file ' + path if name.startswith('pve-') else 'bash ' + path
        if name.startswith('pve-'):
            executable += ' --operation ' + label
        return self.base(name) + [sudo + ' ' + executable], prefix


######################################################################################################################################################
# Quiesceクラス
# 元のreplicas・自動同期・定期Jobを記録し、対象アプリの書込み停止と復帰を管理する。
######################################################################################################################################################
class Quiesce:
    ##################################################################################################################################################
    # __init__メソッド
    # 世代・用途・namespaceを許可範囲に限定して、保守状態を管理する準備をする。
    # @param  self               : self
    # @param  settings           : 設定
    # @param  state              : 保守記録先
    # @param  run                : 世代
    # @param  purpose            : 保守用途
    # @param  namespaces         : 停止対象、未指定なら全対象
    # @return なし
    # @note   不正な識別子や対象は拒否する。
    ##################################################################################################################################################
    def __init__(self, settings, state, run, purpose='backup', namespaces=None):
        if not re.fullmatch(RUN_PATTERN, run) or purpose not in ('backup', 'credentials', 'restore', 'resources', 'settings', 'manual-minecraft', 'upgrade'):
            raise SetupError('保守処理の識別子が正しくありません')
        self.settings, self.state, self.run, self.purpose = settings, state, run, purpose
        from maintenance.optional_services import services
        self.namespaces = tuple(namespaces) if namespaces is not None else services(settings, NAMESPACES)
        if not set(self.namespaces).issubset(NAMESPACES):
            raise SetupError('保守対象namespaceが許可範囲外です')
        self.record = state / 'quiesce.json'
        self.saved = None

    ##################################################################################################################################################
    # acquireメソッド
    # 所有クラスタとApplicationの取得元を検証し、状態保存後に同期・CronJobを止めて既存Jobの終了を待つ。
    # @param  self               : self
    # @return なし
    # @note   他の保守lockや別資材を見つけた場合は停止する。
    ##################################################################################################################################################
    def acquire(self):
        uid = resource('namespace', 'kube-system')['metadata']['uid']
        expected = {'cluster_uid': uid, 'purpose': self.purpose, 'run': self.run}
        lock = kubectl('-n', 'minecraft', 'get', 'configmap', LOCK, '--ignore-not-found', '-o', 'json').stdout
        if lock:
            if json.loads(lock).get('data') != expected:
                raise SetupError('別の初期設定または保守が進行中です')
        else:
            value = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': LOCK, 'namespace': 'minecraft'}, 'data': expected}
        if not self.record.exists():
            saved = {'applications': {}, 'workloads': [], 'crons': [], 'purpose': self.purpose, 'run': self.run, 'cluster_uid': uid}
            for namespace in self.namespaces:
                app = resource('application', namespace, 'argocd')
                spec = app['spec']
                sources = spec.get('sources', [spec.get('source', {})])
                git = [source for source in sources if source.get('path') or source.get('ref')]
                expected_repo = f"https://github.com/{self.settings['github']['owner']}/Linux.git"
                if not git or any(source.get('repoURL') != expected_repo for source in git) or spec['destination']['namespace'] != namespace:
                    raise SetupError('保守対象Applicationの取得元またはnamespaceが設定と違います')
                saved['applications'][namespace] = {'uid': app['metadata']['uid'], 'automated': spec.get('syncPolicy', {}).get('automated')}
                for kind in ('deployments', 'statefulsets'):
                    for item in resource(kind, namespace=namespace)['items']:
                        saved['workloads'].append(
                            {
                                'namespace': namespace, 'kind': kind, 'name': item['metadata']['name'], 'uid': item['metadata']['uid'], 'replicas': item['spec'].get('replicas', 1),
                                'selector': item['spec']['selector']['matchLabels']
                            }
                        )
                for item in resource('cronjobs', namespace=namespace)['items']:
                    saved['crons'].append({'namespace': namespace, 'name': item['metadata']['name'], 'uid': item['metadata']['uid'], 'suspend': item['spec'].get('suspend', False)})
            if 'cloudflare' in saved['applications']:
                saved['session'] = self.tunnel_session()
            private_write(self.record, json.dumps(saved))
        self.saved = json.loads(self.record.read_text())
        if self.saved.get('cluster_uid', uid) != uid or self.saved.get('purpose', self.purpose) != self.purpose:
            raise SetupError('保守記録が別のクラスタまたは処理です')
        if not lock:
            kubectl('create', '-f', '-', data=json.dumps(value).encode())
        for name, saved in self.saved['applications'].items():
            self.check_uid('application', name, 'argocd', saved['uid'])
            patch_resource('application', name, 'argocd', {'spec': {'syncPolicy': {'automated': None}}})
        for item in self.saved['crons']:
            self.check_uid('cronjob', item['name'], item['namespace'], item['uid'])
            patch_resource('cronjob', item['name'], item['namespace'], {'spec': {'suspend': True}})
        for _ in range(120):
            if all(not any(item.get('status', {}).get('active', 0) for item in resource('jobs', namespace=namespace)['items']) for namespace in self.namespaces):
                return
            time.sleep(5)
        raise SetupError('実行中のJobが終わりません。データは変更していません')

    ##################################################################################################################################################
    # check_uidメソッド
    # 保守前に記録したUIDと現在の資源を照合する。
    # @param  kind               : 資源の種類
    # @param  name               : 資源名
    # @param  namespace          : 対象namespace
    # @param  uid                : 保存済みの識別子
    # @return なし
    ##################################################################################################################################################
    @staticmethod
    def check_uid(kind, name, namespace, uid):
        if resource(kind, name, namespace)['metadata']['uid'] != uid:
            raise SetupError('保守対象のUIDが前回と違います。変更しません')

    ##################################################################################################################################################
    # work_identityメソッド
    # 作業Podと接続先PVCの識別子を処理番号に結び付ける。
    ##################################################################################################################################################
    def work_identity(self, pod):
        meta = pod['metadata']
        namespace = meta['namespace']
        annotation = meta.get('annotations', {})
        if namespace not in self.namespaces or annotation.get('linux-setup-run') != self.run or not annotation.get('linux-setup-purpose'):
            raise SetupError('作業Podの所属または処理番号が違います')
        claims = {}
        for volume in pod['spec']['volumes']:
            if 'persistentVolumeClaim' in volume:
                name = volume['persistentVolumeClaim']['claimName']
                claims[name] = resource('pvc', name, namespace)['metadata']['uid']
        if not claims or not all(claims.values()):
            raise SetupError('作業PodのPVCを確認できません')
        return dict(
            run=self.run, purpose=annotation['linux-setup-purpose'], namespace=namespace,
            name=meta['name'], uid=meta.get('uid'), claims=claims
        )

    ##################################################################################################################################################
    # create_work_podメソッド
    # 作成前に照合印と対象を保守記録へ残し、応答を照合する。
    ##################################################################################################################################################
    def create_work_pod(self, manifest):
        if self.saved.get('work_pod') or self.saved['run'] != self.run:
            raise SetupError('前の作業Podが未回収か保守記録が異なります')
        annotations = manifest['metadata']['annotations']
        annotations['linux-setup-run'] = self.run
        mark = annotations['linux-setup-work-id'] = secrets.token_hex(16)
        pending = dict(self.work_identity(manifest), mark=mark, spec=manifest['spec'])
        private_write(self.record, json.dumps(dict(self.saved, work_pod=pending)))
        self.saved['work_pod'] = pending
        created = json.loads(kubectl('create', '-f', '-', '-o', 'json', data=json.dumps(manifest).encode()).stdout)
        self.check_work_pod(created)

    ##################################################################################################################################################
    # check_work_specメソッド
    # APIが補う既定値を除き、作成前に記録した実行内容と接続先を照合する。
    ##################################################################################################################################################
    @staticmethod
    def check_work_spec(spec, expected):
        from backup.backup_volumes import check_pod_safety
        check_pod_safety(spec, expected)
        actual = deepcopy(spec)
        wanted = deepcopy(expected)
        for item in (actual, wanted):
            for volume in item.get('volumes', []):
                if 'persistentVolumeClaim' in volume:
                    volume['persistentVolumeClaim'].setdefault('readOnly', False)
            for mount in item['containers'][0].get('volumeMounts', []):
                mount.setdefault('readOnly', False)
        if (
            any(actual.get(key) != value for key, value in wanted.items() if key != 'containers')
            or any(actual['containers'][0].get(key) != value for key, value in wanted['containers'][0].items())
        ):
            raise SetupError('作業Podの仕様が保守記録と違います。回収しません')

    ##################################################################################################################################################
    # check_work_podメソッド
    # 作成応答が届かない場合も照合印と仕様とPVCを確認してからUIDを確定する。
    ##################################################################################################################################################
    def check_work_pod(self, pod):
        saved = self.saved.get('work_pod')
        uid = pod['metadata'].get('uid')
        if not saved or not uid or self.saved['run'] != self.run:
            raise SetupError('作業PodのUIDまたは保守記録を確認できません')
        expected = dict(saved)
        if 'mark' in expected:
            mark = expected.pop('mark')
            if not mark or pod['metadata'].get('annotations', {}).get('linux-setup-work-id') != mark:
                raise SetupError('作業Podの照合印が違います。回収しません')
            self.check_work_spec(pod['spec'], expected.pop('spec'))
            if expected['uid'] is None:
                expected['uid'] = uid
        if self.work_identity(pod) != expected:
            raise SetupError('作業PodまたはPVCが保守記録と違います。回収しません')
        if saved['uid'] is None:
            private_write(self.record, json.dumps(dict(self.saved, work_pod=dict(saved, uid=uid))))
            saved['uid'] = uid

    ##################################################################################################################################################
    # release_work_podメソッド
    # 同じ保守処理が作成したPodだけをUID指定で回収する。
    ##################################################################################################################################################
    def release_work_pod(self):
        saved = self.saved['work_pod']
        if self.saved['run'] != self.run or saved['run'] != self.run or saved['namespace'] not in self.namespaces:
            raise SetupError('回収する作業Podの保守記録が違います')
        namespace, name = saved['namespace'], saved['name']
        raw = kubectl('-n', namespace, 'get', 'pod', name, '--ignore-not-found', '-o', 'json').stdout
        if raw:
            self.check_work_pod(json.loads(raw))
            uri = '/api/v1/namespaces/' + namespace + '/pods/' + name
            options = {'apiVersion': 'v1', 'kind': 'DeleteOptions', 'preconditions': {'uid': saved['uid']}}
            kubectl('delete', '--raw', uri, '-f', '-', data=json.dumps(options).encode())
            kubectl('-n', namespace, 'wait', '--for=delete', 'pod/' + name, '--timeout=180s')
        del self.saved['work_pod']
        private_write(self.record, json.dumps(self.saved))

    ##################################################################################################################################################
    # stopメソッド
    # 記録済みworkloadを順番に止め、PVCを使うPodが残っていないことを待つ。
    # @param  self               : self
    # @param  database           : 共通DBも止める場合はtrue
    # @return なし
    # @note   停止待ちが時間切れなら書込みへ進まない。
    ##################################################################################################################################################
    def stop(self, *, database=False):
        if self.saved is None:
            raise SetupError('保守状態を保存する前には停止できません')
        # 生成されたStatefulSetより先にPrometheusのオペレーターを停止する。
        if self.purpose in ('restore', 'settings') and 'work_pod' in self.saved:
            self.release_work_pod()
        workloads = sorted(self.saved['workloads'], key=lambda item: (item['kind'] != 'deployments', item['namespace'] != 'monitoring'))
        for item in workloads:
            if item['name'] == DATABASE and not database:
                continue
            self.check_uid(item['kind'], item['name'], item['namespace'], item['uid'])
            kubectl('-n', item['namespace'], 'scale', item['kind'] + '/' + item['name'], '--replicas=0')
            if item['kind'] == 'deployments':
                selector = item['selector']
                if not selector:
                    raise SetupError('停止対象Deploymentのselectorが空です')
                for _ in range(60):
                    pods = resource('pods', namespace=item['namespace'])['items']
                    if not any(all(pod['metadata'].get('labels', {}).get(key) == value for key, value in selector.items()) for pod in pods):
                        break
                    time.sleep(5)
                else:
                    raise SetupError('DeploymentのPodが停止しません。保守を停止します')
        for _ in range(120):
            active = []
            for namespace in self.namespaces:
                for pod in resource('pods', namespace=namespace)['items']:
                    if pod.get('status', {}).get('phase') in ('Succeeded', 'Failed'):
                        continue
                    if not database and namespace == 'mariadb-phpmyadmin' and pod['metadata'].get('labels', {}).get('app') == 'mariadb':
                        continue
                    if any(volume.get('persistentVolumeClaim') for volume in pod['spec'].get('volumes', [])):
                        active.append(pod)
            if not active:
                return
            time.sleep(5)
        raise SetupError('保守対象のPVCを利用中のPodがあります。書き込みません')

    ##################################################################################################################################################
    # tunnel_sessionメソッド
    # 停止要求のない本公開の識別子だけを返す。
    ##################################################################################################################################################
    def tunnel_session(self):
        from security.node_guard_control import current_session, stopping
        state = Path.home() / '.local/state/linux-setup'
        try:
            if stopping(state):
                return None
            timer = state / 'publication-test.json'
            if timer.exists() or timer.is_symlink():
                from datetime import datetime
                marker = state / 'published'
                if any(p.is_symlink() or not p.is_file() or p.stat().st_mode & 0o077 for p in (timer, marker)):
                    return None
                row = json.loads(timer.read_bytes())
                uid = (state / 'cluster-uid').read_text().strip()
                started = datetime.fromisoformat(marker.read_text())
                if (
                    not uid or row['cluster_uid'] != uid or not re.fullmatch('[a-f0-9]{32}', row['run'])
                    or type(row['deadline']) is not int or started.tzinfo is None
                    or not row['deadline'] - 3600 <= started.timestamp() <= time.time() < row['deadline']
                ):
                    return None
                return 'timed-' + row['run']
            return current_session(state, self.settings)
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            return None

    ##################################################################################################################################################
    # resume_tunnelメソッド
    # 保守前と同じ公開に限って台数と自動同期を戻し、直後にも照合する。
    ##################################################################################################################################################
    def resume_tunnel(self):
        from network.cloudflare_access import before_open
        from network.publication import notify_failure
        from core.automation_runtime import stop_message, time_limit
        name = 'cloudflare'
        saved = self.saved['applications'].get(name)
        items = [row for row in self.saved['workloads'] if row['namespace'] == name]
        if not saved and not items:
            return
        self.check_uid('application', name, 'argocd', saved['uid'])
        for item in items:
            self.check_uid(item['kind'], item['name'], name, item['uid'])
        session = self.saved.get('session')
        active = bool(session and session == self.tunnel_session())
        restored = False
        try:
            if not active:
                return
            if any(item['replicas'] for item in items):
                before_open(self.settings)
            for item in items:
                active = session == self.tunnel_session()
                if not active:
                    return
                restored = True
                target = item['kind'] + '/' + item['name']
                kubectl('-n', name, 'scale', target, '--replicas=' + str(item['replicas']))
                active = session == self.tunnel_session()
                if not active:
                    return
                if item['replicas']:
                    kubectl('-n', name, 'rollout', 'status', target, '--timeout=900s')
            active = session == self.tunnel_session()
            if active:
                restored = True
                patch_resource('application', name, 'argocd', {'spec': {'syncPolicy': {'automated': saved['automated']}}})
        finally:
            if not active or session != self.tunnel_session():
                try:
                    with time_limit(lambda: 10):
                        try:
                            patch_resource('application', name, 'argocd', {'spec': {'syncPolicy': {'automated': None}}})
                        finally:
                            for item in items:
                                kubectl('-n', name, 'scale', item['kind'] + '/' + item['name'], '--replicas=0')
                finally:
                    state = Path.home() / '.local/state/linux-setup'
                    if restored:
                        notify_failure(self.settings, state, '保守復帰時')
                if restored or any(item['replicas'] for item in items):
                    from security.node_guard_control import stopping
                    if stopping(state):
                        stop_message('停止要求が残っているためTunnelを再開しません。unpublishを再実行してください')
                    else:
                        stop_message('保守前と同じ有効な公開を確認できないためTunnelを再開しません')

    ##################################################################################################################################################
    # resumeメソッド
    # DBを先に復帰させ、検査後に公開と同期・CronJobを戻し、同じ用途のlockだけを解除する。
    # @param  self               : self
    # @param  checks             : 公開を戻す前の検査
    # @param  after_database     : DB復帰直後の追加処理
    # @return なし
    # @note   状態変更を伴う保守は検査失敗時に後続へ進まない。
    ##################################################################################################################################################
    def resume(self, checks=None, after_database=None):
        if self.saved is None:
            self.saved = json.loads(self.record.read_text())
        if self.purpose == 'backup':
            self.resume_backup()
            return
        # 同名で作り直した資源がないことを確認する。
        for item in self.saved['workloads']:
            self.check_uid(item['kind'], item['name'], item['namespace'], item['uid'])
        ordered = sorted(self.saved['workloads'], key=lambda item: item['name'] != DATABASE)
        for item in ordered:
            if item['namespace'] == 'cloudflare':
                continue
            kubectl('-n', item['namespace'], 'scale', item['kind'] + '/' + item['name'], '--replicas=' + str(item['replicas']))
            if item['replicas']:
                kubectl('-n', item['namespace'], 'rollout', 'status', item['kind'] + '/' + item['name'], '--timeout=900s')
            if item['name'] == DATABASE and after_database is not None:
                after_database()
        if checks is not None:
            checks()
        for name, saved in self.saved['applications'].items():
            if name == 'cloudflare':
                continue
            self.check_uid('application', name, 'argocd', saved['uid'])
            patch_resource('application', name, 'argocd', {'spec': {'syncPolicy': {'automated': saved['automated']}}})
        for item in self.saved['crons']:
            self.check_uid('cronjob', item['name'], item['namespace'], item['uid'])
            patch_resource('cronjob', item['name'], item['namespace'], {'spec': {'suspend': item['suspend']}})
        self.resume_tunnel()
        raw = kubectl('-n', 'minecraft', 'get', 'configmap', LOCK, '--ignore-not-found', '-o', 'json').stdout
        if raw:
            lock = json.loads(raw)
            if lock.get('data', {}).get('run') != self.run or lock.get('data', {}).get('purpose') != self.purpose:
                raise SetupError('保守lockが別の処理のものへ変わっています')
            kubectl('-n', 'minecraft', 'delete', 'configmap', LOCK, '--wait=true')
        private_write(self.state / 'resumed', 'complete\n')

    ##################################################################################################################################################
    # resume_backupメソッド
    # 読取りバックアップの復帰を全対象で試し、1つの失敗で他の復帰を妨げないようにする。
    # @param  self               : self
    # @return なし
    # @note   失敗が残ればlockと記録を保持し、全復帰成功時だけ完了とする。
    ##################################################################################################################################################
    def resume_backup(self):
        # 一件の準備確認に失敗しても、他のアプリや同期処理を停止したままにしない。
        # 失敗した処理は保存した記録から再試行する。
        failed = []
        for item in sorted(self.saved['workloads'], key=lambda row: row['name'] != DATABASE):
            try:
                if item['namespace'] == 'cloudflare':
                    continue
                self.check_uid(item['kind'], item['name'], item['namespace'], item['uid'])
                kubectl('-n', item['namespace'], 'scale', item['kind'] + '/' + item['name'], '--replicas=' + str(item['replicas']))
            except (SetupError, OSError):
                failed.append('scale')
        for name, saved in self.saved['applications'].items():
            try:
                if name == 'cloudflare':
                    continue
                self.check_uid('application', name, 'argocd', saved['uid'])
                patch_resource('application', name, 'argocd', {'spec': {'syncPolicy': {'automated': saved['automated']}}})
            except (SetupError, OSError):
                failed.append('application')
        for item in self.saved['crons']:
            try:
                self.check_uid('cronjob', item['name'], item['namespace'], item['uid'])
                patch_resource('cronjob', item['name'], item['namespace'], {'spec': {'suspend': item['suspend']}})
            except (SetupError, OSError):
                failed.append('cronjob')
        for item in self.saved['workloads']:
            if item['replicas']:
                if item['namespace'] == 'cloudflare':
                    continue
                try:
                    self.check_uid(item['kind'], item['name'], item['namespace'], item['uid'])
                    kubectl('-n', item['namespace'], 'rollout', 'status', item['kind'] + '/' + item['name'], '--timeout=900s')
                except (SetupError, OSError):
                    failed.append('readiness')
        try:
            self.resume_tunnel()
        except (SetupError, OSError):
            failed.append('cloudflare')
        if failed:
            raise SetupError('バックアップ後の復帰の一部を確認できません。他のアプリと自動同期は復帰を試み、未完了記録から再試行します')
        raw = kubectl('-n', 'minecraft', 'get', 'configmap', LOCK, '--ignore-not-found', '-o', 'json').stdout
        if raw:
            lock = json.loads(raw)
            if lock.get('data', {}).get('run') != self.run or lock.get('data', {}).get('purpose') != 'backup':
                raise SetupError('復帰時の保守lockが別の処理のものです')
            kubectl('-n', 'minecraft', 'delete', 'configmap', LOCK, '--wait=true')
        private_write(self.state / 'resumed', 'complete\n')


######################################################################################################################################################
# operation_origin 関数
# 処理を起動した機器と利用した資材の位置だけを記録する。
######################################################################################################################################################
def operation_origin(settings):
    import socket
    import os
    import hashlib
    from pathlib import Path
    origin = {'host': socket.gethostname().split('.')[0], 'setup': str(Path(__file__).resolve().parents[1])}
    try:
        from apps import SETTINGS
        home = Path.home()
        remote = Remote(settings)
        paths = {'settings': SETTINGS, 'identity': home / '.ssh/id_ed25519', 'hosts': home / '.ssh/known_hosts', 'kube': Path(os.getenv('KUBECONFIG') or home / '.kube/config')}
        origin['local'] = sorted(key for key, path in paths.items() if path.is_file() and path.resolve() == path and path.is_relative_to(home))
        origin['relay'] = sorted(key for key, value in os.environ.items() if value and key.upper() in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'GIT_SSH_COMMAND', 'GIT_SSH'))
        origin['direct'] = []
        for name, host in remote.hosts.items():
            args = remote.base(name)
            if args[-1] == host['user'] + '@' + host['ip'] and 'IdentityAgent=none' in args and args[1:3] == ['-F', '/dev/null'] and not any('proxy' in arg.lower() for arg in args):
                origin['direct'].append(name)
        origin['cluster'] = (home / '.local/state/linux-setup/cluster-uid').read_text().strip()
        import json
        import yaml
        config = yaml.safe_load(paths['kube'].read_bytes())
        external = ('proxy-url', 'exec', 'auth-provider', 'client-key', 'client-certificate', 'certificate-authority', 'tokenFile')
        for group, name in (('clusters', 'cluster'), ('users', 'user')):
            for entry in config[group]:
                origin['relay'].extend(key for key in external if entry[name].get(key))
        api = [item['cluster']['server'] for item in config['clusters']]
        if api not in (['https://k8s-api.internal:6443'], ['https://' + remote.hosts['ubuntu-101']['ip'] + ':6443']):
            origin['relay'].append('api')
        stores = [settings['backup']['smb_server'], settings['backup']['smb_share']]
        if settings.get('features', {}).get('smb', True):
            stores.extend([settings['smb']['ip'], settings['smb']['share']])
        origin['storage'] = hashlib.sha256(json.dumps(stores).encode()).hexdigest()
        dependencies = {name: host['ip'] for name, host in remote.hosts.items()}
        dependencies.update(api=api, stores=stores, paths={k: str(v.resolve()) for k, v in paths.items()})
        origin['dependencies'] = hashlib.sha256(json.dumps(dependencies, sort_keys=True).encode()).hexdigest()
    except Exception:
        origin['incomplete'] = True
    return origin
