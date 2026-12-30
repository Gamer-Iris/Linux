######################################################################################################################################################
# ファイル   : backup_store.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Stream encrypted backups to a verified external SMB filesystem."""
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid

from core.automation_runtime import command; from core.automation_runtime import private_write; from core.automation_runtime import privileged; from core.automation_runtime import record_output
from security.ssh_keys import SetupError




MOUNT = Path('/mnt/linux-backup')
RUN_PATTERN = r'\d{8}T\d{6}Z-[a-f0-9]{8}'
RECOVERY_KEYRINGS = []


######################################################################################################################################################
# reader_program 関数
# 配布と稼働確認で同じ版の復旧ツールを組み立てる。
######################################################################################################################################################
def reader_program():
    program = Path(__file__).with_name('offline_recovery.py').read_bytes()
    for key, name in ((b'GUEST', 'recovery_check.py'), (b'WORKER', 'recovery_worker.py')):
        content = Path(__file__).with_name(name).read_bytes()
        marker = key + b" = b''"
        if program.count(marker) != 1:
            raise SetupError('復旧ツールの組込み位置が不正です')
        program = program.replace(marker, key + b' = ' + repr(content).encode())
    for module, names in [('ceph_safety', 'pool_check, warnings'), ('controller_state', 'pinned_ssh, observation')]:
        marker = f'from security.{module} import {names}'.encode()
        if program.count(marker) != 1:
            raise SetupError('復旧用の共通処理を組み込めません')
        program = program.replace(marker, (Path(__file__).parents[1] / 'security' / (module + '.py')).read_bytes())
    return program


######################################################################################################################################################
# deliver_reader 関数
# 同期時にも退避時と同じ手順で復旧ツールと照合記録を配る。
######################################################################################################################################################
def deliver_reader(state, remote, info, targets):
    from security.ssh_keys import with_values
    program = reader_program()
    digest = hashlib.sha256(program).hexdigest()
    info = dict(info, version=digest)
    proof = json.dumps(info)
    private_write(state / 'reader-target.json', json.dumps({'info': info, 'run': info['run'], 'sha256': hashlib.sha256(proof.encode()).hexdigest()}))
    script = with_values(
        r"""
set -euo pipefail
base=/var/lib/linux-setup/recovery
test ! -L "$base"
install -d -m 700 "$base"
cd "$base"
tmp=$(mktemp -d)
trap 'rm -f "$tmp/reader" "$tmp/proof"; rmdir "$tmp"' EXIT
printf '%s' "$SOURCE" | base64 -d > "$tmp/reader"
printf '%s  %s\n' "$DIGEST" "$tmp/reader" | sha256sum -c -
printf '%s' "$PROOF" > "$tmp/proof"
chmod 600 "$tmp/reader" "$tmp/proof"
mv -T "$tmp/reader" reader.py
mv -T "$tmp/proof" proof.json
printf '%s  %s\n' "$DIGEST" reader.py | sha256sum -c -
printf '%s' "$PROOF" | cmp - proof.json
""", SOURCE=base64.b64encode(program).decode(), DIGEST=digest, PROOF=proof
    )
    failed = []
    for host in targets:
        try:
            remote.run(host, script)
        except Exception:
            failed.append(host)
    if failed:
        raise SetupError('復旧ツールの配布未完了 ' + '、'.join(failed))


######################################################################################################################################################
# validate 関数
# 保存先を構築対象9台・Service・音楽共有から分離し、SMB認証・容量・保管世代・復号用設定を検査する。
# @param  settings           : 利用者の設定
# @return 値                  : 値を含まない、不正な項目名の一覧
######################################################################################################################################################
def validate(settings):
    value = settings.get('backup') or {}
    errors = []
    try:
        server = str(ipaddress.IPv4Address(value.get('smb_server', '')))
        prohibited = {node['ip'] for group in ('proxmox', 'control_plane', 'workers') for node in settings['nodes'].get(group, [])}
        prohibited.update(settings['network']['service_ips'].values())
        if server in prohibited or ipaddress.ip_address(server).is_loopback:
            raise ValueError()
    except (ValueError, KeyError, TypeError, AttributeError):
        errors.append('backup.smb_server（9台とService以外の保存先）')
    share = value.get('smb_share', '')
    if not isinstance(share, str) or not re.fullmatch(r'[A-Za-z0-9_ -]+', share) or share in ('.', '..'):
        errors.append('backup.smb_share')
    music = settings.get('smb') or {}
    if (str(value.get('smb_server', '')).casefold(), str(share).casefold()) == (str(music.get('ip', '')).casefold(), str(music.get('share', '')).casefold()):
        errors.append('backup.smb_share（音楽共有とは分離する）')
    for key in ('smb_username', 'smb_password'):
        item = value.get(key)
        if not isinstance(item, str) or not item.strip() or any(c in item for c in '\r\n\x00') or '環境に合わせ' in item:
            errors.append('backup.' + key)
    if type(value.get('auto_prune', False)) is not bool:
        errors.append('backup.auto_prune')
    password = value.get('key_passphrase', '')
    if not isinstance(password, str) or len(password) < 20 or any(c in password for c in '\r\n\x00') or '環境に合わせ' in password:
        errors.append('backup.key_passphrase（20文字以上）')
    for key in ('minimum_free_gib', 'keep_daily', 'keep_weekly'):
        if type(value.get(key)) is not int or value[key] < 1:
            errors.append('backup.' + key)
    return errors


######################################################################################################################################################
# unmount_store 関数
# 専用mountが指定のSMB共有と一致する場合だけ解除し、残っていないことを再確認する。
# @param  settings           : 保存先の設定
# @return なし
# @note   別の共有や解除失敗はSetupError。
######################################################################################################################################################
def unmount_store(settings):
    for mount in (MOUNT.with_name(MOUNT.name + '-source'), MOUNT):
        unmount_path(settings, mount)


######################################################################################################################################################
# unmount_path 関数
# 読取用と書込用の接続元を個別に確認して解除する。
######################################################################################################################################################
def unmount_path(settings, mount):
    mounted = command(['findmnt', '--json', '--mountpoint', str(mount), '--output', 'SOURCE,FSTYPE,TARGET'], accepted=(0, 1), timeout=15)
    if not mounted.returncode:
        rows = json.loads(mounted.stdout)['filesystems']
        source = '//' + settings['backup']['smb_server'] + '/' + settings['backup']['smb_share']
        if len(rows) != 1 or rows[0]['source'] != source or rows[0]['fstype'] != 'cifs':
            raise SetupError('専用mountの対象が違います。unmountしません')
        privileged(settings, ['umount', str(mount)], timeout=60)
    if command(['findmnt', '--mountpoint', str(mount)], accepted=(0, 1), timeout=15).returncode != 1:
        raise SetupError('バックアップmountが残っています。再起動へ進めません')


######################################################################################################################################################
# mount_store 関数
# SMB 3.1.1の暗号化mountとクラスタ別の所有印を検証し、保存領域を返す。
# @param  settings           : 保存先設定
# @param  cluster_uid        : 対象クラスタ
# @param  read_only          : 既存領域だけを使い新規作成を拒否する指定
# @param  cleanup            : 既存領域の整理だけに使う指定
# @return 値                  : 専用共有内のクラスタフォルダ
# @note   read_onlyは資材側の作成禁止であり、OSのro mountを指定する引数ではない。
######################################################################################################################################################
def mount_store(settings, cluster_uid, *, read_only=False, cleanup=False):
    mount = MOUNT.with_name(MOUNT.name + '-source') if read_only else MOUNT
    errors = validate(settings)
    if errors:
        raise SetupError('設定を記入してください: ' + ', '.join(errors))
    if not re.fullmatch(r'[A-Za-z0-9-]+', cluster_uid):
        raise SetupError('保存対象のクラスタUIDが正しくありません')
    value = settings['backup']
    source = '//' + value['smb_server'] + '/' + value['smb_share']
    if mount.is_symlink() or mount.resolve() != mount:
        raise SetupError('バックアップのmount先がsymlinkです')
    privileged(settings, ['apt-get', 'install', '-y', 'cifs-utils', 'gnupg'])
    mounted = command(['findmnt', '--json', '--mountpoint', str(mount), '--output', 'SOURCE,FSTYPE,TARGET,OPTIONS'], accepted=(0, 1), timeout=15)
    if mounted.returncode:
        privileged(settings, ['install', '-d', '-m', '700', '-o', str(os.getuid()), '-g', str(os.getgid()), str(mount)])
        if any(mount.iterdir()):
            raise SetupError('mount先に既存ファイルがあります。隠さず停止します')
        with tempfile.TemporaryDirectory() as temporary:
            credentials = Path(temporary) / 'credentials'
            private_write(credentials, 'username=' + value['smb_username'] + '\npassword=' + value['smb_password'] + '\n')
            options = f'credentials={credentials},vers=3.1.1,seal,soft,echo_interval=5,cache=none,uid={os.getuid()},gid={os.getgid()},forceuid,forcegid,file_mode=0600,dir_mode=0700,nounix,nodfs,nosuid,nodev,noexec'
            if read_only:
                options += ',ro,nosharesock'
            privileged(settings, ['mount', '-t', 'cifs', '-o', options, source, str(mount)], timeout=60)
        mounted = command(['findmnt', '--json', '--mountpoint', str(mount), '--output', 'SOURCE,FSTYPE,TARGET,OPTIONS'], timeout=15)
    rows = json.loads(mounted.stdout)['filesystems']
    if len(rows) != 1 or rows[0]['source'] != source or rows[0]['fstype'] != 'cifs' or rows[0]['target'] != str(mount):
        raise SetupError('バックアップのmountが設定と一致しません')
    options = set(rows[0].get('options', '').split(','))
    required = {
        'seal', 'nosuid', 'nodev', 'noexec', 'soft', 'nodfs', 'nounix', 'cache=none', 'echo_interval=5',
        'file_mode=0600', 'dir_mode=0700', 'vers=3.1.1',
        'uid=' + str(os.getuid()), 'gid=' + str(os.getgid()), 'forceuid', 'forcegid'
    }
    if read_only and ('ro' not in options or 'rw' in options):
        raise SetupError('旧世代の専用mountが読取専用ではありません')
    if not required.issubset(options):
        raise SetupError('SMBの暗号化と所有者限定のmountを確認できません')
    parent = mount / 'linux-production'
    if parent.is_symlink() or parent.resolve() != parent:
        raise SetupError('専用フォルダの外へは書き込みません')
    if not (read_only or cleanup):
        parent.mkdir(mode=0o700, exist_ok=True)
    folder = parent / cluster_uid
    if folder.is_symlink() or folder.resolve().parent != parent:
        raise SetupError('クラスタの保存先が専用フォルダの外です')
    expected = {'purpose': 'linux-production-backup', 'cluster_uid': cluster_uid}
    if folder.exists():
        if (folder / 'owner.json').is_symlink() or not (folder / 'owner.json').is_file() or json.loads((folder / 'owner.json').read_text()) != expected:
            raise SetupError('保存先の所有印が一致しません。変更しません')
    else:
        if read_only or cleanup:
            raise SetupError('指定した旧クラスタの保存先がありません。作成しません')
        folder.mkdir(mode=0o700)
        private_write(folder / 'owner.json', json.dumps(expected))
        private_write(folder / 'created.json', json.dumps(dict(expected, creation_id=str(uuid.uuid4()), paths=['owner.json', 'created.json'])))
    if not (read_only or cleanup):
        free = shutil.disk_usage(folder).free
        if free < value['minimum_free_gib'] * 1024 ** 3:
            raise SetupError('外部保存先の空き容量が下限を下回っています')
        if free < value['minimum_free_gib'] * 2 * 1024 ** 3:
            from maintenance.health_operations import notify
            notify(settings, 'backup', 'LOW_SPACE')
            print('保存先の空き容量が下限の2倍未満です。保管数とprune-backupsを確認してください', flush=True)
    return folder


######################################################################################################################################################
# register_artifacts 関数
# 作成する相対パスを先に記録し、旧クラスタの専用領域だけを後で削除できるようにする。
######################################################################################################################################################
def register_artifacts(folder, paths):
    marker = folder / 'created.json'
    if not marker.exists():
        return
    if marker.is_symlink():
        raise SetupError('バックアップ作成記録がリンクです')
    data = json.loads(marker.read_text())
    if data.get('purpose') != 'linux-production-backup' or data.get('cluster_uid') != folder.name:
        raise SetupError('バックアップ作成記録の対象が違います')
    names = set(data['paths'])
    for path in paths:
        relative = path.relative_to(folder)
        if relative.is_absolute() or any(part in ('.', '..') for part in relative.parts):
            raise SetupError('バックアップ作成パスが範囲外です')
        names.add(relative.as_posix())
        names.update(parent.as_posix() for parent in relative.parents if parent != Path('.'))
    data['paths'] = sorted(names)
    private_write(marker, json.dumps(data))


######################################################################################################################################################
# checksum 関数
# 大きなバックアップも全体をメモリーに載せず、SHA-256を計算する。
# @param  path               : 対象ファイル
# @return 値                  : SHA-256の16進文字列
######################################################################################################################################################
def checksum(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


######################################################################################################################################################
# transfer 関数
# 平文の一時ファイルを作らず、容量を制限したパイプの送受信を個別に検査する。
######################################################################################################################################################
def transfer(producer, consumer, *, producer_input=b'', consumer_prefix=b'', timeout=14400):
    with tempfile.TemporaryFile() as producer_error, tempfile.TemporaryFile() as consumer_error:
        first = subprocess.Popen(producer, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=producer_error)
        second = None
        expired = threading.Event()

        ##############################################################################################################################################
        # stop 関数
        # 時間切れを記録して両プロセスを止め、pipeの読書き待ちを解除する。
        # @return なし
        ##############################################################################################################################################
        def stop():
            expired.set()
            first.kill()
            if second is not None:
                second.kill()
        timer = threading.Timer(timeout, stop)
        timer.daemon = True
        timer.start()
        input_errors = []

        ##############################################################################################################################################
        # feed 関数
        # 生成側への入力を別スレッドで送り、出力を同時に読み取れるようにする。
        # @return なし
        # @note   書込み障害は共有の一覧へ残す。
        ##############################################################################################################################################
        def feed():
            try:
                first.stdin.write(producer_input)
                first.stdin.close()
            except OSError as error:
                input_errors.append(error)
        writer = threading.Thread(target=feed, daemon=True)
        try:
            second = subprocess.Popen(consumer, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=consumer_error)
            writer.start()
            second.stdin.write(consumer_prefix)
            digest, total = hashlib.sha256(), 0
            while block := first.stdout.read(1024 * 1024):
                digest.update(block)
                total += len(block)
                second.stdin.write(block)
            first.stdout.close()
            second.stdin.close()
            codes = first.wait(), second.wait()
            writer.join()
            if expired.is_set() or input_errors or codes != (0, 0) or total == 0:
                raise SetupError('バックアップの転送が完了しませんでした')
            return {'plaintext_sha256': digest.hexdigest(), 'plaintext_bytes': total}
        except (OSError, SetupError):
            first.kill()
            if second is not None:
                second.kill()
            producer_error.seek(0)
            consumer_error.seek(0)
            detail = record_output(producer_error.read(1024*1024) + consumer_error.read(1024*1024), 'stream-failed')
            raise SetupError('バックアップの転送に失敗しました。' + detail) from None
        finally:
            timer.cancel()
            first.wait()
            if second is not None:
                second.wait()
            for process in (first, second):
                if process:
                    for stream in (process.stdin, process.stdout):
                        if stream and not stream.closed:
                            stream.close()


######################################################################################################################################################
# Storeクラス
# クラスタ別の保存先と専用鍵を束ね、世代ごとの暗号化・復元・記録の整合性を管理する。
######################################################################################################################################################
class Store:
    ##################################################################################################################################################
    # __init__メソッド
    # 所有者限定の鍵フォルダと、保存先・設定を保持する。
    # @param  self               : self
    # @param  settings           : 復号用設定
    # @param  state              : ローカル状態の保存先
    # @param  folder             : 検証済み外部領域
    # @param  read_only          : 旧クラスタへの書込み禁止
    # @return なし
    # @note   鍵の保存先がsymlinkなら停止する。
    ##################################################################################################################################################
    def __init__(self, settings, state, folder, *, read_only=False):
        self.settings, self.state, self.folder = settings, state, folder
        self.read_only = read_only
        self.degraded = False
        self.verified_records = None
        self.verified_run = None
        self.written = {}
        self.keys = state / 'backup-keys'
        self.keys.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.keys.is_symlink():
            raise SetupError('バックアップ鍵の保存先がsymlinkです')
        self.keys.chmod(0o700)
        self.home = self.keys / 'keyring'
        self.home.mkdir(mode=0o700, exist_ok=True)
        self.public = self.keys / 'recipient.gpg'
        self.secret = self.keys / 'recovery-key.gpg'

    ##################################################################################################################################################
    # gpgメソッド
    # 専用keyringと非対話実行の共通optionを付けたGnuPGコマンドを組み立てる。
    # @param  self               : self
    # @param  args               : 操作の引数
    # @param  keyring            : 通常と異なるkeyringを使う場合のパス
    # @return 値                  : 実行用の引数配列
    ##################################################################################################################################################
    def gpg(self, *args, keyring=None):
        return ['gpg', '--homedir', str(keyring or self.home), '--batch', '--no-tty', *args]

    ##################################################################################################################################################
    # passphraseメソッド
    # 復号用パスフレーズを標準入力向けの改行付きバイト列にする。
    # @param  self               : self
    # @return 値                  : 秘密のバイト列。引数やログへ出さずプロセスの入力だけに使う
    ##################################################################################################################################################
    def passphrase(self):
        return self.settings['backup']['key_passphrase'].encode() + b'\n'

    ##################################################################################################################################################
    # initialize_keyメソッド
    # 専用鍵を必要時に生成・退避し、別keyringでの復号と外部への同一鍵の保存を確認する。
    # @param  self               : self
    # @param  cleanup            : 既存の鍵だけを照合する指定
    # @return なし
    # @note   鍵欠落・外部の別鍵・読取り専用状態では上書きせず停止する。
    ##################################################################################################################################################
    def initialize_key(self, *, cleanup=False):
        if self.read_only:
            raise SetupError('旧クラスタの鍵を上書きしません')
        if cleanup:
            for key in (self.public, self.secret):
                copy = self.folder / 'recovery' / key.name
                if any(path.is_symlink() or not path.is_file() for path in (key, copy)):
                    raise SetupError('整理には既存の鍵と外部の控えが必要です')
        if not self.public.exists():
            listing = command(self.gpg('--with-colons', '--list-secret-keys')).stdout
            if b'sec:' not in listing:
                command(
                    self.gpg(
                        '--pinentry-mode', 'loopback', '--passphrase-fd', '0', '--quick-generate-key',
                        'Linux production backup', 'rsa3072', 'encrypt', 'never'
                    ), data=self.passphrase(), timeout=180
                )
            public = command(self.gpg('--export')).stdout
            secret = command(self.gpg('--pinentry-mode', 'loopback', '--passphrase-fd', '0', '--export-secret-keys'), data=self.passphrase()).stdout
            if not public or not secret:
                raise SetupError('バックアップの復号鍵を退避できません')
            private_write(self.secret, secret)
            private_write(self.public, public)
        if not self.secret.is_file() or self.secret.is_symlink() or self.public.is_symlink():
            raise SetupError('バックアップの復号鍵がありません。新しい鍵で上書きしません')
        # 独立した鍵束に復元し、実際に復号できることを確認する。
        with tempfile.TemporaryDirectory(dir=self.state) as temp:
            check = Path(temp)
            check.chmod(0o700)
            command(self.gpg('--import', str(self.secret), keyring=check), data=self.passphrase())
            fixture = os.urandom(64)
            encrypted = command(self.gpg('--trust-model', 'always', '--recipient-file', str(self.public), '--encrypt'), data=fixture).stdout
            path = check / 'roundtrip.gpg'
            private_write(path, encrypted)
            plain = command(self.gpg('--pinentry-mode', 'loopback', '--passphrase-fd', '0', '--decrypt', str(path), keyring=check), data=self.passphrase()).stdout
            command(['gpgconf', '--homedir', str(check), '--kill', 'gpg-agent'])
            if plain != fixture:
                raise SetupError('別のkeyringへ復号鍵を戻す検査に失敗しました')
        # 書き出した秘密鍵自体もパスフレーズで保護する。
        # 制御ノードを失っても復旧できるように、別の写しをVMの外にも保管する。
        recovery = self.folder / 'recovery'
        if recovery.is_symlink():
            raise SetupError('復号鍵の外部保存先がsymlinkです')
        if not cleanup:
            register_artifacts(self.folder, [recovery, recovery / self.public.name, recovery / self.secret.name])
            recovery.mkdir(mode=0o700, exist_ok=True)
        for original in (self.public, self.secret):
            target = recovery / original.name
            if cleanup or target.exists():
                if target.is_symlink() or checksum(target) != checksum(original):
                    raise SetupError('外部の復号鍵が現在の鍵と違います。上書きしません')
            else:
                private_write(target, original.read_bytes())

    ##################################################################################################################################################
    # install_readerメソッド
    # 全退避のVMと最新の制御面の照合値を復旧ツールと共に配置する。
    ##################################################################################################################################################
    def install_reader(self, remote, run, vms):
        anchor = self.state / 'recovery-vm.json'
        if vms:
            vm = {
                'full': run, 'uid': self.folder.name, 'vm': self.written[run, 'vm-101'], 'catalogue': self.written[run, 'catalogue'],
                'size': next(item['disk_bytes'] for item in vms if item['vmid'] == 101)
            }
        elif anchor.is_file() and not anchor.is_symlink():
            vm = json.loads(anchor.read_text())
            if vm['uid'] != self.folder.name or not re.fullmatch(RUN_PATTERN, vm['full']):
                raise SetupError('復旧用VMの所有記録を確認できません')
        else:
            raise SetupError('復旧用の全退避がありません。先にfullを実行してください')
        info = {
            'uid': self.folder.name, 'run': run,
            'server': self.settings['backup']['smb_server'], 'share': self.settings['backup']['smb_share'],
            'pool': self.settings['storage']['rbd_pool'], 'key': checksum(self.secret),
            'size': vm['size'], 'full': vm['full'], 'full_catalogue': vm['catalogue'], 'degraded': self.degraded,
            'fs': self.settings['storage']['cephfs_name'],
            'public': checksum(self.public), 'records': {}
        }
        for name in ('catalogue', 'vm-101', 'etcd', 'encryption-config', 'config-ubuntu-101', 'sealed-keys', 'settings'):
            info['records'][name] = vm['vm'] if name == 'vm-101' else self.written[run, name]
        if vms:
            private_write(anchor, json.dumps(vm))
        hosts = ('pve-02', 'pve-03') if self.degraded else ('pve-01', 'pve-02', 'pve-03')
        deliver_reader(self.state, remote, info, hosts)

    ##################################################################################################################################################
    # targetメソッド
    # 世代名と資材名を制限し、専用領域内の暗号化ファイルパスを返す。
    # @param  self               : self
    # @param  run                : 世代識別子
    # @param  name               : 資材識別名
    # @return 値                  : .gpgファイルのパス。symlinkと領域外の参照は拒否する
    ##################################################################################################################################################
    def target(self, run, name):
        if not re.fullmatch(RUN_PATTERN, run) or not re.fullmatch(r'[a-z0-9_-]+', name):
            raise SetupError('バックアップの識別子が正しくありません')
        folder = self.folder / ('degraded-' + run if self.degraded else run)
        if folder.is_symlink() or folder.resolve().parent != self.folder.resolve():
            raise SetupError('バックアップの保存先が専用領域外です')
        if self.read_only:
            if not folder.is_dir():
                raise SetupError('旧クラスタの世代がありません。作成しません')
        else:
            register_artifacts(self.folder, [folder, folder / (name + '.gpg'), folder / (name + '.json')])
            folder.mkdir(mode=0o700, exist_ok=True)
        target = folder / (name + '.gpg')
        if target.is_symlink() or target.with_suffix('.json').is_symlink():
            raise SetupError('バックアップのファイルまたは記録がsymlinkです')
        return target

    ##################################################################################################################################################
    # exportメソッド
    # データ生成から直接暗号化して外部に保存し、checksumの記録と共に完成名へ移す。
    # @param  self               : self
    # @param  run                : 世代識別子
    # @param  name               : 資材名
    # @param  argv               : データ生成コマンド
    # @param  data               : 生成側の入力
    # @return 値 : 保存した平文・暗号文のサイズとchecksum。既存の完成品は照合して再利用する
    ##################################################################################################################################################
    def export(self, run, name, argv, *, data=b''):
        if self.read_only:
            raise SetupError('旧クラスタの保存先は読み取り専用です')
        target = self.target(run, name)
        record = target.with_suffix('.json')
        if target.exists():
            if not record.is_file() or checksum(target) != json.loads(record.read_text())['ciphertext_sha256']:
                raise SetupError('既存バックアップの完了記録またはchecksumが一致しません')
            return json.loads(record.read_text())
        partial = target.with_name(target.name + '.' + str(time.time_ns()) + '.partial')
        register_artifacts(self.folder, [partial])
        result = transfer(argv, self.gpg('--trust-model', 'always', '--recipient-file', str(self.public), '--output', str(partial), '--encrypt'), producer_input=data)
        partial.chmod(0o600)
        with partial.open('r+b') as stream:
            os.fsync(stream.fileno())
        result.update(ciphertext_sha256=checksum(partial), ciphertext_bytes=partial.stat().st_size)
        private_write(record, json.dumps(result))
        if json.loads(record.read_text()) != result:
            raise SetupError('バックアップの完了記録を読み戻せません')
        self.verify_stream(partial, result, ['cat'])
        partial.rename(target)
        self.written[run, name] = result.copy()
        return result

    ##################################################################################################################################################
    # restoreメソッド
    # 目録のある復元は暗号文を固定し、転送前と転送中に平文を照合する。
    # @param  self               : self
    # @param  run                : 世代識別子
    # @param  name               : 資材名
    # @param  argv               : 復元先コマンド
    # @param  prefix             : 復元側の先頭入力
    # @param  keyring            : 使用する鍵
    # @return 値                  : 平文のchecksumと量。不一致はSetupError
    ##################################################################################################################################################
    def restore(self, run, name, argv, *, prefix=b'', keyring=None):
        target = self.target(run, name)
        record = target.with_suffix('.json')
        if not target.is_file() or not record.is_file():
            raise SetupError('復元元のバックアップがありません')
        expected = json.loads(record.read_text())
        if self.verified_records is not None and (self.verified_run != run or self.verified_records.get(name) != expected):
            raise SetupError('検証後に退避の記録が変わりました')
        if self.verified_records is None:
            raise SetupError('復元元の認証記録がありません')
        size = expected['ciphertext_bytes']
        if size <= 0 or shutil.disk_usage(self.state).free < size + 1024**3:
            raise SetupError('復元用の暗号文を固定する空きが不足しています')
        with tempfile.TemporaryDirectory(dir=self.state, prefix='restore-') as directory:
            fixed = Path(directory) / 'source.gpg'
            with target.open('rb') as source, fixed.open('xb') as output:
                while block := source.read(1024 * 1024):
                    size -= len(block)
                    if size < 0:
                        raise SetupError('暗号文の長さが変わりました')
                    output.write(block)
            if size or checksum(fixed) != expected['ciphertext_sha256']:
                raise SetupError('固定した暗号文が目録と一致しません')
            self.verify_stream(fixed, expected, ['cat'], keyring=keyring)
            return self.verify_stream(fixed, expected, argv, prefix=prefix, keyring=keyring)

    ##################################################################################################################################################
    # verify_streamメソッド
    # 保存の確定前と復元時に同じ平文のハッシュと長さを確かめる。
    ##################################################################################################################################################
    def verify_stream(self, target, expected, argv, *, prefix=b'', keyring=None):
        result = transfer(
            self.gpg('--pinentry-mode', 'loopback', '--passphrase-fd', '0', '--decrypt', str(target), keyring=keyring),
            argv, producer_input=self.passphrase(), consumer_prefix=prefix
        )
        if any(result[key] != expected[key] for key in ('plaintext_sha256', 'plaintext_bytes')):
            raise SetupError('復元したデータのchecksumが取得時と一致しません')
        return result

    ##################################################################################################################################################
    # readメソッド
    # 小さい設定・台帳を上限サイズと両checksumで検査してから読み出す。
    # @param  self               : self
    # @param  run                : 世代識別子
    # @param  name               : 資材名
    # @param  limit              : 許す平文の最大バイト数
    # @return 値                  : 復号したバイト列。サイズ超過・破損はSetupError
    ##################################################################################################################################################
    def read(self, run, name, *, limit=64 * 1024 * 1024):
        target = self.target(run, name)
        record = target.with_suffix('.json')
        if not target.is_file() or not record.is_file():
            raise SetupError('復元元の記録がありません')
        expected = json.loads(record.read_text())
        if self.verified_records is not None and (self.verified_run != run or self.verified_records.get(name) != expected):
            raise SetupError('検証後に退避の記録が変わりました')
        if expected['plaintext_bytes'] > limit or checksum(target) != expected['ciphertext_sha256']:
            raise SetupError('復元元の記録の大きさまたはchecksumが違います')
        content = command(self.gpg('--pinentry-mode', 'loopback', '--passphrase-fd', '0', '--decrypt', str(target)), data=self.passphrase()).stdout
        if len(content) != expected['plaintext_bytes'] or hashlib.sha256(content).hexdigest() != expected['plaintext_sha256']:
            raise SetupError('復元元の記録を復号した結果が一致しません')
        return content


######################################################################################################################################################
# recovered_store 関数
# 現在とは別のクラスタの所有印を検査し、外部へ退避した鍵を使う読取り専用Storeを作る。
# @param  settings           : 保存先と復号用設定
# @param  state              : 現在の状態先
# @param  source_uid         : 旧クラスタの識別子
# @return 値                  : 旧クラスタ用のStore。鍵やパスが想定と違えば停止する
######################################################################################################################################################
def recovered_store(settings, state, source_uid):
    current = (state / 'cluster-uid').read_text().strip()
    if not re.fullmatch(r'[A-Za-z0-9-]+', source_uid or '') or source_uid == current:
        raise SetupError('全損復旧には別クラスタのUIDを指定してください')
    folder = mount_store(settings, source_uid, read_only=True)
    local = state / 'recovered-keys' / source_uid
    if local.is_symlink() or local.resolve().parent != (state / 'recovered-keys').resolve():
        raise SetupError('復旧鍵のローカル保存先が範囲外です')
    local.mkdir(mode=0o700, parents=True, exist_ok=True)
    store = Store(settings, local, folder, read_only=True)
    # GnuPGのエージェントはUnixソケットを使う。
    # ホームのパスとクラスターUIDで長さの上限を超えないよう、一時的な鍵束に読み込む。
    temporary = tempfile.TemporaryDirectory(prefix='linux-recovery-')
    store.home = Path(temporary.name)
    store.home.chmod(0o700)
    RECOVERY_KEYRINGS.append(temporary)
    recovery = folder / 'recovery'
    if recovery.is_symlink() or recovery.resolve().parent != folder.resolve():
        raise SetupError('旧クラスタの鍵のパスが専用フォルダ外です')
    for name, target in [('recipient.gpg', store.public), ('recovery-key.gpg', store.secret)]:
        source = recovery / name
        if source.is_symlink() or not source.is_file() or source.stat().st_size > 1024 * 1024:
            raise SetupError('旧クラスタの復号鍵を確認できません')
        content = source.read_bytes()
        if target.exists() and target.read_bytes() != content:
            raise SetupError('退避済みの旧クラスタ鍵が変わっています')
        private_write(target, content)
    command(store.gpg('--import', str(store.secret)))
    return store


######################################################################################################################################################
# close_recovery_keyrings 関数
# 復旧用GnuPG agentを停止してから一時keyringを削除する。
# @return なし
# @note   停止・削除に失敗した項目は一覧に残す。
######################################################################################################################################################
def close_recovery_keyrings():
    while RECOVERY_KEYRINGS:
        temporary = RECOVERY_KEYRINGS[-1]
        command(['gpgconf', '--homedir', temporary.name, '--kill', 'gpg-agent'], timeout=30)
        temporary.cleanup()
        RECOVERY_KEYRINGS.pop()
