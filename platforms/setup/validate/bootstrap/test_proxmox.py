######################################################################################################################################################
# ファイル   : test_proxmox.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""The build must stop before touching a wrong disk, cluster or VM, and must be safe to run again."""
import contextlib
import copy
import io
import json
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import proxmox  # noqa: E402
from bootstrap import proxmox_checks  # noqa: E402

ROOT = Path(__file__).resolve().parents[4]
BASH = shutil.which('bash') or 'C:/Program Files/Git/bin/bash.exe'
DISK = '/dev/disk/by-id/nvme-TEST'


######################################################################################################################################################
# settings 関数
# 物理host・VM・diskを試験用の識別子へ置き換えた設定を作る。
######################################################################################################################################################
def settings():
    data = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/settings/settings_secret_template.yml')).read_text(encoding='utf-8'))
    data.update(username='admin', password='synthetic-password')
    data['github']['owner'] = 'synthetic'
    data['safety']['protected_hosts'] = [{'name': 'TrueNAS-401', 'ip': '192.0.2.98', 'probe_port': 445}, {'name': 'keep-501', 'ip': '192.0.2.99', 'probe_port': 445}]
    number = 0
    for group, names in (('proxmox', [f'pve-0{n}' for n in range(1, 7)]), ('control_plane', ['ubuntu-101']), ('workers', ['ubuntu-201', 'ubuntu-301'])):
        for node, name in zip(data['nodes'][group], names):
            number += 1
            node.update(ip=f'192.0.2.{number}', username=name, password=f'synthetic-node-{number}')
    for node in data['proxmox']['nodes']:
        node['osd_disk'] = DISK
        node['osd_serial'] = 'TEST-SERIAL'
    from validate.crosscutting.test_validate_settings import valid_settings
    valid = valid_settings()
    for section in ('databases', 'app_secrets', 'applications', 'argocd'):
        data[section] = valid[section]
    data['tailscale']['auth_key'] = 'tskey-synthetic'
    return data


######################################################################################################################################################
# shell 関数
# サーバーのコマンドを模擬して実スクリプトを一つ実行し、変更を全て記録する。
######################################################################################################################################################
def shell(script, stubs='', **values):
    fake = 'changed() { echo "CHANGED $*"; }\n' + f'python3() {{ command {shlex.quote(Path(sys.executable).as_posix())} "$@"; }}\nhostname() {{ echo pve-01; }}\n' + stubs
    text = proxmox.with_values('main() {\n' + proxmox.PRELUDE + fake + script + '\n}\nmain </dev/null\n', **values)
    return subprocess.run([BASH, '-s'], input='export PATH=/usr/bin:/bin:$PATH\n' + text, capture_output=True, text=True, encoding='utf-8', timeout=30, cwd=ROOT)


######################################################################################################################################################
# FakeConnectionクラス
# SSHを行わず、hostごとの応答と実行scriptを記録する接続代替。
######################################################################################################################################################
class FakeConnection:
    ##################################################################################################################################################
    # __init__メソッド
    # 一時known_hostsと呼び出し記録、故障注入条件を用意する。
    ##################################################################################################################################################
    def __init__(self, state):
        self.state, self.known_hosts, self.calls = state, state / 'known_hosts', []
        self.known_hosts.write_text('192.0.2.1 ssh-ed25519 HOSTKEY\n', encoding='utf-8')
        self.fail = ''

    ##################################################################################################################################################
    # ensure_setup_keyメソッド
    # 実鍵を作らず、試験用の公開鍵を返す。
    ##################################################################################################################################################
    def ensure_setup_key(self):
        return 'ssh-ed25519 SETUP linux-setup'

    ##################################################################################################################################################
    # with_keyメソッド
    # pve-06のOSの違いを再現し、その他の処理を記録側へ渡す。
    ##################################################################################################################################################
    def with_key(self, host, script, **_):
        if 'test -d /etc/pve' in script:
            return subprocess.CompletedProcess([], 1 if host['name'] == 'pve-06' else 0, '', '')
        return self.with_sudo(host, script)

    ##################################################################################################################################################
    # with_sudoメソッド
    # scriptを記録し、待受け情報や版の応答、指定した失敗を返す。
    ##################################################################################################################################################
    def with_sudo(self, host, script):
        self.calls.append((host['name'], script))
        code = 1 if self.fail and self.fail in script else 0
        if 'qm guest exec' in script:
            import base64
            address = '192.0.2.' + str(6 + int(host['name'][-1]))
            raw = b'\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20' + bytes([int(host['name'][-1])])*32
            key = 'ssh-ed25519 ' + base64.b64encode(raw).decode()
            with self.known_hosts.open('a') as stream:
                stream.write(address + ' ' + key + '\n')
            reply = {'exited': 1, 'exitcode': 0, 'out-data': key if not getattr(self, 'mismatch', False) else key[:-1] + 'A'}
            return subprocess.CompletedProcess([], code, json.dumps(reply), '')
        if 'ss -H -lntup' in script:
            return subprocess.CompletedProcess([], code, 'tcp LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=1,fd=1))\n', '')
        return subprocess.CompletedProcess([], code, 'PUBLIC ssh-rsa KEY\nVERSION 9.3.1\nDISK 1T TEST\n', 'synthetic-password')


######################################################################################################################################################
# ProxmoxTestsクラス
# disk・VM・hostの取り違えと再実行時の破壊を防ぐことを確認する。
######################################################################################################################################################
class ProxmoxTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 各試験の状態と接続代替を作り、通常出力を試験内へ閉じる。
    ##################################################################################################################################################
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT.parent, prefix='.validation-proxmox-')
        self.addCleanup(temp.cleanup)
        self.connection = FakeConnection(Path(temp.name))
        output = contextlib.redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    ##################################################################################################################################################
    # builderメソッド
    # 模擬接続と指定設定で構築器を作る。
    ##################################################################################################################################################
    def builder(self, data=None):
        return proxmox.Builder(self.connection, data or settings(), 'https://example.invalid/x.git', 'abc')

    ##################################################################################################################################################
    # test_cluster_and_ceph_touch_only_the_three_selected_serversメソッド
    # クラスタ・Ceph・VM構築が対象hostだけを使い、VMパスワードを引数へ出さない。
    ##################################################################################################################################################
    def test_cluster_and_ceph_touch_only_the_three_selected_servers(self):
        builder = self.builder()
        builder.inspect()
        builder.build_cluster()
        builder.build_ceph()
        builder.build_vms()
        self.assertEqual({'pve-01', 'pve-02', 'pve-03', 'ubuntu-101', 'ubuntu-201', 'ubuntu-301'}, {name for name, _ in self.connection.calls})
        text = '\n'.join(script for _, script in self.connection.calls)
        self.assertNotIn('--cipassword synthetic', text)
        self.assertEqual(3, text.count('qm guest exec'))

    ##################################################################################################################################################
    # test_guest_key_before_passwordメソッド
    # 別の指紋では管理パスワードを設定しない。
    ##################################################################################################################################################
    def test_guest_key_before_password(self):
        self.connection.mismatch = True
        with self.assertRaisesRegex(proxmox.SetupError, 'guest agent'):
            self.builder().build_vms()
        self.assertFalse(any('chpasswd' in text for _, text in self.connection.calls))

    ##################################################################################################################################################
    # test_wait_visible_before_exitメソッド
    # 終了を待たずに定型の進捗だけを表示し、両出力と終了値は残す。
    ##################################################################################################################################################
    def test_wait_visible_before_exit(self):
        from security import ssh_keys
        from threading import Event
        released = Event()
        output = []
        line = '既存ジョブの終了を待っています（残り最大1799秒）'

        ##############################################################################################################################################
        # emit 関数
        # 子の終了待ちより先に表示を受け取る。
        ##############################################################################################################################################
        def emit(message, **kwargs):
            output.append(message.strip())
            released.set()
        child = mock.MagicMock()
        child.stdout = iter([line + '\n', line + '余分\n', 'other\n'])
        child.stderr.read.return_value = 'err'
        child.wait.side_effect = lambda timeout=0: self.assertTrue(released.wait(2))
        child.returncode = 8
        with mock.patch.object(ssh_keys.subprocess, 'Popen') as spawn, mock.patch('builtins.print', emit):
            spawn.return_value.__enter__.return_value = child
            result = ssh_keys.Connection(self.connection.state).with_key({'ip': '192.0.2.1', 'user': 'pve-01', 'name': 'pve-01'}, 'python3 /var/lib/linux-setup-baseline/runtime.py quiesce-cron\n')
        child.wait.assert_called_once_with(timeout=3600)
        self.assertEqual([line], output)
        self.assertEqual((8, 'err'), (result.returncode, result.stderr))
        self.assertIn('other', result.stdout)

    ##################################################################################################################################################
    # test_roles_decide_the_firewall_and_tailscaleメソッド
    # 各hostの役割とTailscale導入対象が設定どおりになることを確かめる。
    ##################################################################################################################################################
    def test_roles_decide_the_firewall_and_tailscale(self):
        builder = self.builder()
        for host in [*builder.physical, *builder.machines]:
            builder.common(host)
        roles = {name: script.split('ROLE=')[1].split('\n')[0] for name, script in self.connection.calls if '\nROLE=' in script}
        self.assertEqual(
            {
                'pve-01': 'cluster', 'pve-02': 'cluster', 'pve-03': 'cluster', 'pve-04': 'physical', 'pve-05': 'physical', 'pve-06': 'other',
                'ubuntu-101': 'control-plane', 'ubuntu-201': 'worker', 'ubuntu-301': 'worker'
            }, roles
        )
        self.assertEqual({f'pve-0{n}' for n in range(1, 7)}, {name for name, script in self.connection.calls if 'tailscale up' in script})

    ##################################################################################################################################################
    # test_failure_stops_and_the_log_hides_secretsメソッド
    # 最初のクラスタ作成失敗で止まり、ログや例外に秘密を残さないことを確かめる。
    ##################################################################################################################################################
    def test_failure_stops_and_the_log_hides_secrets(self):
        self.connection.fail = 'pvecm create'
        with self.assertRaises(proxmox.SetupError) as caught:
            self.builder().build_cluster()
        self.assertEqual(1, len(self.connection.calls))
        log = (self.connection.state / 'logs/pve-01.log').read_text(encoding='utf-8')
        self.assertIn('exit=1', log)
        self.assertNotIn('synthetic-password', log + str(caught.exception))

    ##################################################################################################################################################
    # test_wrong_settings_are_refusedメソッド
    # 不安定disk名・partition・保護host・重複ID・不正数値を構築器の作成時に拒否する。
    ##################################################################################################################################################
    def test_wrong_settings_are_refused(self):
        ##############################################################################################################################################
        # change 関数
        # 試験設定の指定した入れ子の項目だけを故障値へ置き換える。
        ##############################################################################################################################################
        def change(path, value):
            data = copy.deepcopy(settings())
            target = data
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            return data
        for path, value in (
            (('proxmox', 'nodes', 0, 'osd_disk'), '/dev/sda'), (('proxmox', 'nodes', 0, 'osd_disk'), DISK + '-part1'),
            (('proxmox', 'nodes', 0, 'name'), 'keep-501'), (('proxmox', 'nodes', 1, 'name'), 'pve-01'),
            (('nodes', 'proxmox', 3, 'ip'), '192.0.2.99'), (('proxmox', 'vms', 0, 'node'), 'pve-04'),
            (('proxmox', 'vms', 1, 'vmid'), 101), (('proxmox', 'vms', 0, 'memory'), 'x; reboot')
        ):
            with self.subTest(path=path, value=value), self.assertRaises(proxmox.SetupError):
                self.builder(change(path, value))

    ##################################################################################################################################################
    # test_inspection_refuses_an_unsafe_serverメソッド
    # host名・時刻同期・名前解決・既存VMが安全条件に合わなければ拒否する。
    ##################################################################################################################################################
    def test_inspection_refuses_an_unsafe_server(self):
        good = {
            'hostname': 'echo pve-01', 'timedatectl': 'echo yes', 'getent': 'echo 192.0.2.1 pve-01', 'qm': ':', 'pct': ':', 'readlink': 'echo /dev/x',
            'lsblk': 'case "$*" in *TYPE*) echo disk;; *SIZE*) echo 1T TEST;; *) echo x;; esac', 'ceph-volume': 'return 1', 'wipefs': ':',
            'pveversion': 'echo pve-manager/9.3.1/x', 'test': 'if [ "$1" = -b ]; then return 0; fi; builtin test "$@"'
        }

        ##############################################################################################################################################
        # inspect 関数
        # 正常な事前確認用コマンドの一部を故障応答へ差し替えて実行する。
        ##############################################################################################################################################
        def inspect(**change):
            stubs = ''.join(f'{name}() {{ {body}; }}\n' for name, body in {**good, **{key.replace('_', '-'): value for key, value in change.items()}}.items())
            return shell(proxmox.INSPECT, stubs, NODE='pve-01', IP='192.0.2.1', CLUSTER='production', DISK=DISK)
        result = inspect()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn('VERSION 9.3.1', result.stdout)
        for change in ({'hostname': 'echo pve-04'}, {'timedatectl': 'echo no'}, {'getent': 'echo 127.0.1.1'}, {'qm': 'printf "HEADER\\n401 protected\\n"'}):
            with self.subTest(change=change):
                result = inspect(**change)
                self.assertNotEqual(0, result.returncode)
                self.assertIn('NG ', result.stdout)

    ##################################################################################################################################################
    # test_used_disk_never_becomes_an_osdメソッド
    # 未使用diskだけにOSDを作り、既存所有OSDは再利用、不明diskは停止する。
    ##################################################################################################################################################
    def test_used_disk_never_becomes_an_osd(self):
        base = 'readlink() { echo /dev/x; }\nceph() { echo "{\\"pve-01\\":[\\"a\\"]}"; }\njq() { return 0; }\npveceph() { changed "$@"; }\nlsblk() { echo x; }\n'
        for stubs, code, created in (
            ('python3() { echo blank; }\n', 0, True), ('python3() { return 21; }\n', 21, False),
            ('python3() { echo owned; }\n', 0, False)
        ):
            with self.subTest(stubs=stubs):
                result = shell(proxmox.CEPH_OSD, base + stubs, NODE='pve-01', DISK=DISK, SERIAL='TEST-SERIAL')
                self.assertEqual(code, result.returncode, result.stderr)
                self.assertEqual(created, 'CHANGED osd create ' + DISK in result.stdout)

    ##################################################################################################################################################
    # test_vm_is_not_created_over_another_oneメソッド
    # 同じIDの別nodeのVMや使用中IPがあればVMを作らず、認証値も出さない。
    ##################################################################################################################################################
    def test_vm_is_not_created_over_another_one(self):
        values = dict(
            VMID='101', VM_NAME='ubuntu-101', VM_IP='192.0.2.7', PREFIX='24', GATEWAY='192.0.2.254', DNS='192.0.2.254', VM_USER='ubuntu-101',
            VM_PASSWORD='synthetic-password', SETUP_KEY='key', CORES='2', MEMORY='8192', DISK_SIZE='48G', POOL='rbd', FILE='x.img', OWNER='synthetic'
        )
        base = 'qm() { if [ "$1" = status ]; then echo stopped; else changed "$@"; fi; }\n'
        cases = (
            ('ls() { :; }\nping() { return 1; }\n', True), ('ls() { echo /etc/pve/nodes/pve-04/qemu-server/101.conf; }\nping() { return 1; }\n', False),
            ('ls() { :; }\nping() { return 0; }\n', False)
        )
        for stubs, created in cases:
            with self.subTest(stubs=stubs):
                result = shell(proxmox.VM_CREATE, base + stubs, **values)
                self.assertEqual(created, result.returncode == 0, result.stderr)
                self.assertEqual(created, 'CHANGED create 101' in result.stdout)
                self.assertNotIn('synthetic-password', result.stdout)
        self.assertIn('NG ', result.stdout)

    ##################################################################################################################################################
    # test_wrong_signature_never_installs_the_imageメソッド
    # cloud imageの署名者やchecksumが違えば配置しないことを確かめる。
    ##################################################################################################################################################
    def test_wrong_signature_never_installs_the_image(self):
        stubs = """wget() { for last; do :; done; case "$*" in *SHA256SUMS.gpg*) echo x > SHA256SUMS.gpg; printf '%064d *x.img\\n' 0 > SHA256SUMS;; *) echo image > x.img;; esac; }
gpg() { case "$*" in *verify*) echo "[GNUPG:] VALIDSIG 0000";; esac; }
install() { changed "$@"; }
"""
        result = shell(proxmox.IMAGE, stubs, URL='https://example.invalid', FILE='x.img', SIGNER=proxmox.UBUNTU_KEY)
        self.assertNotEqual(0, result.returncode)
        self.assertNotIn('CHANGED', result.stdout)
        # 署名が正しくても、checksumが違えば配置しない。
        result = shell(proxmox.IMAGE, stubs.replace('VALIDSIG 0000', 'VALIDSIG ' + proxmox.UBUNTU_KEY), URL='https://example.invalid', FILE='x.img', SIGNER=proxmox.UBUNTU_KEY)
        self.assertNotEqual(0, result.returncode)
        self.assertNotIn('CHANGED', result.stdout)

    ##################################################################################################################################################
    # test_existing_vm_is_reused_only_when_owner_and_network_matchメソッド
    # 既存VMは所有印・名前・IP・保存poolが一致するときだけ変更せず再利用する。
    ##################################################################################################################################################
    def test_existing_vm_is_reused_only_when_owner_and_network_match(self):
        folder = self.connection.state / 'vm-config'
        folder.mkdir()
        script = proxmox.VM_CREATE.replace('/etc/pve/qemu-server', folder.as_posix())
        good = '#linux-setup-owned\nname: ubuntu-101\nipconfig0: gw=192.0.2.254,ip=192.0.2.7/24\nscsi0: rbd:vm-101-disk-0,size=48G\n'
        values = dict(VMID='101', VM_NAME='ubuntu-101', VM_IP='192.0.2.7', PREFIX='24', GATEWAY='192.0.2.254', OWNER='owned', POOL='rbd', DISK_SIZE='48G')
        for content, accepted in ((good, True), (good.replace('owned', 'foreign'), False), (good.replace('192.0.2.7', '192.0.2.8'), False), (good.replace('rbd:', 'other:'), False)):
            (folder / '101.conf').write_text(content, encoding='utf-8')
            api = dict(line.split(': ', 1) for line in content.splitlines() if not line.startswith('#'))
            api['description'] = content.splitlines()[0][1:] + '\n'
            result = shell(script, 'qm() { if [ "$1" = status ]; then echo running; else changed "$@"; fi; }\npvesh() { printf "%s" "$API"; }\n', API=json.dumps(api), **values)
            self.assertEqual(accepted, result.returncode == 0, result.stderr)
            self.assertNotIn('CHANGED', result.stdout)

    ##################################################################################################################################################
    # test_changed_used_disk_plan_is_refused_and_unstarted_plan_is_editableメソッド
    # 未開始の計画は修正でき、開始後のdisk変更は未使用を確認できる場合だけ許す。
    ##################################################################################################################################################
    def test_changed_used_disk_plan_is_refused_and_unstarted_plan_is_editable(self):
        first = self.builder()
        self.assertFalse((self.connection.state / 'plan.json').exists())
        first.accept_plan()
        data = settings()
        data['proxmox']['nodes'][0]['osd_serial'] = 'OTHER'
        self.builder(data).accept_plan()
        first.accept_plan()
        (self.connection.state / 'started').write_text('started')
        with self.assertRaises(proxmox.SetupError):
            self.builder(data).accept_plan()
        self.assertTrue(all('disk_state(' in script for _, script in self.connection.calls))
        with mock.patch.object(self.connection, 'with_sudo', return_value=subprocess.CompletedProcess([], 0, 'blank\n', '')):
            self.builder(data).accept_plan()
        self.assertEqual('OTHER', json.loads((self.connection.state / 'plan.json').read_text())['proxmox']['nodes'][0]['osd_serial'])

    ##################################################################################################################################################
    # test_uncreated_vm_settings_can_change_but_created_vm_settings_cannotメソッド
    # 未作成VMの設定変更は許し、作成済みVMの変更は拒否することを確かめる。
    ##################################################################################################################################################
    def test_uncreated_vm_settings_can_change_but_created_vm_settings_cannot(self):
        self.builder().accept_plan()
        (self.connection.state / 'started').write_text('started')
        data = settings()
        data['proxmox']['vms'][0]['memory'] += 1024
        data['nodes']['control_plane'][0]['ip'] = '192.0.2.50'
        with mock.patch.object(self.connection, 'with_sudo', return_value=subprocess.CompletedProcess([], 0, '[{"vmid":101}]', '')):
            with self.assertRaisesRegex(proxmox.SetupError, r'proxmox.vms\[0\].memory'):
                self.builder(data).accept_plan()
        with mock.patch.object(self.connection, 'with_sudo', return_value=subprocess.CompletedProcess([], 0, '[]', '')):
            self.builder(data).accept_plan()
        self.assertEqual('192.0.2.50', json.loads((self.connection.state / 'plan.json').read_text())['hosts'][6]['ip'])

    ##################################################################################################################################################
    # test_only_cluster_hosts_can_be_automatically_rebootedメソッド
    # 自動再起動をクラスタhostだけに限定し、controllerの再開を準備する。
    ##################################################################################################################################################
    def test_only_cluster_hosts_can_be_automatically_rebooted(self):
        builder = self.builder()
        original = builder.execute

        ##############################################################################################################################################
        # execute 関数
        # 通常の模擬応答へ再起動要求を加え、再起動対象の選択を試せるようにする。
        ##############################################################################################################################################
        def execute(host, action, script, **values):
            output = original(host, action, script, **values)
            if script == proxmox.INSPECT:
                return output + 'REBOOT\n'
            return output

        builder.execute = execute
        self.connection.with_key = lambda *a, **k: subprocess.CompletedProcess([], 0, 'different-boot-id\n', '')
        with mock.patch.object(proxmox.time, 'sleep'):
            self.assertTrue(builder.inspect())
        rebooted = [name for name, script in self.connection.calls if 'linux-initial-reboot' in script]
        self.assertEqual(['pve-02', 'pve-03', 'pve-01'], rebooted)
        resumed = [name for name, script in self.connection.calls if 'ExecStart=' in script]
        self.assertEqual(['pve-01'], resumed)

    ##################################################################################################################################################
    # test_firewall_schedules_its_own_removal_before_enablingメソッド
    # 役割別の許可portと転送設定を確認し、有効化前に旧設定の復元を予約する。
    ##################################################################################################################################################
    def test_firewall_schedules_its_own_removal_before_enabling(self):
        stubs = 'pve-firewall() { echo "Status: disabled"; }\nufw() { changed ufw "$@"; }\nsystemctl() { :; }\nsystemd-run() { changed rollback; }\nsed() { changed sed "$@"; command sed "$@"; }\ncp() { :; }\ninstall() { :; }\nchmod() { :; }\nmkdir() { python3 -c \'import os,sys; os.mkdir(sys.argv[-1])\' "$@"; }\n'
        for role, opened, closed in (('cluster', '6800:7568', '10250'), ('other', 'port 22', '8006'), ('worker', '10250', '6443'), ('control-plane', '6443', '8006')):
            with self.subTest(role=role):
                folder = self.connection.state / role
                folder.mkdir()
                config = folder / 'default-ufw'
                config.write_text('IPV6=no\nDEFAULT_FORWARD_POLICY=DROP\n')
                script = proxmox.FIREWALL.replace('>/dev/null', '').replace('/var/lib/linux-setup', folder.as_posix()).replace('/etc/default/ufw', config.as_posix())
                result = shell(script, stubs, LAN='192.0.2.0/24', ROLE=role, EXTRA_ALLOWED='', EXTRA_CLOSED='')
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn('IPV6=yes', config.read_text())
                rules = [line for line in result.stdout.splitlines() if 'ufw allow' in line]
                self.assertTrue(any(opened in line for line in rules))
                self.assertFalse(any(closed in line for line in rules))
                if role in ('worker', 'control-plane'):
                    for protocol in ('tcp', 'udp'):
                        self.assertTrue(any(f'proto {protocol} from 192.0.2.0/24 to any port 7946' in line for line in rules))
                    self.assertIn('DEFAULT_FORWARD_POLICY="ACCEPT"', result.stdout)
                self.assertLess(result.stdout.index('CHANGED rollback'), result.stdout.index('--force enable'))
                restore = (folder / 'restore-ufw.sh').read_text()
                for active in ('active', 'inactive'):
                    backup = folder / 'ufw-before'
                    backup.mkdir(exist_ok=True)
                    (backup / 'state').write_text(active)
                    restored = shell(restore, 'cp() { changed restore "$@"; }\nufw() { changed ufw "$@"; }\nmv() { :; }\n')
                    self.assertEqual(0, restored.returncode, restored.stderr)
                    self.assertIn('/etc/ufw/', restored.stdout)
                    self.assertIn(config.as_posix(), restored.stdout)
                    self.assertEqual(active == 'active', '--force enable' in restored.stdout)
                    self.assertEqual(active == 'inactive', 'ufw disable' in restored.stdout)

    ##################################################################################################################################################
    # test_cloud_init_recoverable_warning_requires_done_without_errorsメソッド
    # 回復可能な警告は完了かつ各段階のerrorsなしの場合だけ許可する。
    ##################################################################################################################################################
    def test_cloud_init_recoverable_warning_requires_done_without_errors(self):
        self.assertTrue(proxmox.cloud_init_ready(0, ''))
        self.assertTrue(proxmox.cloud_init_ready(2, json.dumps({'status': 'done', 'errors': [], 'recoverable_errors': {'WARNING': ['fixture']}})))
        for code, data in (
            (1, {}), (2, {'status': 'running', 'errors': []}), (2, {'status': 'done', 'errors': ['fixture']}),
            (2, {'status': 'done'}), (2, {'status': 'done', 'errors': [], 'modules-final': {'errors': ['fixture']}})
        ):
            with self.subTest(code=code, data=data), self.assertRaises(proxmox.SetupError):
                proxmox.cloud_init_ready(code, json.dumps(data))

    ##################################################################################################################################################
    # test_running_service_ports_require_an_explicit_decisionメソッド
    # 未知の公開待受けは許可・閉鎖の指定があるまでfirewall変更を止める。
    ##################################################################################################################################################
    def test_running_service_ports_require_an_explicit_decision(self):
        text = 'tcp LISTEN 0 10 0.0.0.0:8080 0.0.0.0:* users:(("service",pid=1,fd=1))\nudp UNCONN 0 0 127.0.0.1:53 0.0.0.0:*\n'
        self.assertEqual(['tcp/8080 (service)'], proxmox.unapproved_listeners(text, 'other', [], []))
        self.assertEqual([], proxmox.unapproved_listeners(text, 'other', [('tcp', 8080)], []))
        self.assertEqual([], proxmox.unapproved_listeners(text, 'other', [], [('tcp', 8080)]))
        builder = self.builder()
        with mock.patch.object(builder, 'execute', return_value=text) as execute:
            with self.assertRaises(proxmox.SetupError):
                builder.common(builder.physical[-1])
            self.assertFalse(any(call.args[2] == proxmox.FIREWALL for call in execute.call_args_list))

    ##################################################################################################################################################
    # test_protected_host_loss_keeps_rollback_scheduledメソッド
    # 変更後に保護hostへ届かなくなったらfirewall復元予約を取り消さない。
    ##################################################################################################################################################
    def test_protected_host_loss_keeps_rollback_scheduled(self):
        builder = self.builder()

        ##############################################################################################################################################
        # execute 関数
        # 保護hostの変更後到達確認だけを失敗させる。
        ##############################################################################################################################################
        def execute(host, action, script, **values):
            if action == '保護対象への変更後の到達確認':
                raise proxmox.SetupError('unreachable')
            return ''
        with mock.patch.object(builder, 'execute', side_effect=execute) as calls:
            with self.assertRaises(proxmox.SetupError):
                builder.common(builder.physical[3])
            self.assertIn(proxmox.FIREWALL, [call.args[2] for call in calls.call_args_list])
            self.assertNotIn(proxmox.FIREWALL_KEEP, [call.args[2] for call in calls.call_args_list])

    ##################################################################################################################################################
    # test_tailscale_dynamic_ports_need_both_program_and_addressメソッド
    # Tailscaleの動的待受けはプロセスとアドレスの条件が一致するときだけ認める。
    ##################################################################################################################################################
    def test_tailscale_dynamic_ports_need_both_program_and_address(self):
        for protocol, address, program, accepted in (
            ('udp', '0.0.0.0', 'tailscaled', True), ('udp', '[::]', 'tailscaled', True),
            ('tcp', '100.64.2.3', 'tailscaled', True), ('tcp', '[fd7a:115c:a1e0::3]', 'tailscaled', True),
            ('tcp', '100.64.2.3', 'other', False), ('tcp', '192.0.2.3', 'tailscaled', False),
            ('tcp', '0.0.0.0', 'tailscaled', False), ('udp', '0.0.0.0', 'other', False)
        ):
            with self.subTest(protocol=protocol, address=address, program=program):
                line = f'{protocol} LISTEN 0 10 {address}:41847 *:* users:(("{program}",pid=4,fd=8))'
                self.assertEqual(not accepted, bool(proxmox.unapproved_listeners(line, 'other', [], [])))

    ##################################################################################################################################################
    # test_all_three_common_hosts_report_unknown_ports_before_changesメソッド
    # 共通設定だけのhost全てを確認し、未知のportを変更前にまとめて報告する。
    ##################################################################################################################################################
    def test_all_three_common_hosts_report_unknown_ports_before_changes(self):
        builder = self.builder()
        line = 'tcp LISTEN 0 10 0.0.0.0:8080 *:* users:(("service",pid=4,fd=8))'
        with mock.patch.object(builder, 'execute', return_value=line) as execute, self.assertRaises(proxmox.SetupError) as error:
            builder.inspect_common_ports()
        self.assertEqual(['pve-04', 'pve-05', 'pve-06'], [c.args[0]['name'] for c in execute.call_args_list])
        for name in ('pve-04', 'pve-05', 'pve-06', 'protocol: tcp', 'port: 8080'):
            self.assertIn(name, str(error.exception))

    ##################################################################################################################################################
    # test_fixed_disk_error_on_stderr_is_shown_without_external_outputメソッド
    # disk検査の既知エラーだけを表示し、外部コマンドの生の詳細は隠す。
    ##################################################################################################################################################
    def test_fixed_disk_error_on_stderr_is_shown_without_external_output(self):
        result = subprocess.CompletedProcess([], 1, '', 'NG diskの識別・未使用状態・OSDの所属を確認できません\nprivate external detail')
        with mock.patch.object(self.connection, 'with_sudo', return_value=result), contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(proxmox.SetupError):
                self.builder().execute({'name': 'pve-01'}, 'disk確認', proxmox.DISK_CHECK)
        self.assertIn('NG disk', output.getvalue())
        self.assertNotIn('private external detail', output.getvalue())

    ##################################################################################################################################################
    # test_root_credential_removal_preserves_comments_and_other_valuesメソッド
    # 引継ぎ設定からhostの初回root認証だけを除き、コメントとDB認証は残す。
    ##################################################################################################################################################
    def test_root_credential_removal_preserves_comments_and_other_values(self):
        for host in (
            '    - name: pve-01\n      root_password: secret\n      ip: test\n',
            '    - {name: pve-01, root_password: secret, ip: test}\n',
            '    - {name: pve-01, ip: test, root_password: secret}\n'
        ):
            text = '# explanatory comment\nnodes:\n  proxmox:\n' + host + 'databases:\n  root_password: database-secret\n'
            output = proxmox.without_root_passwords(text)
            data = yaml.safe_load(output)
            self.assertIn('# explanatory comment', output)
            self.assertNotIn('root_password', data['nodes']['proxmox'][0])
            self.assertEqual('database-secret', data['databases']['root_password'])

    ##################################################################################################################################################
    # test_root_passwords_are_not_handed_overメソッド
    # controllerへ渡す設定に物理hostの初回rootパスワードを含めない。
    ##################################################################################################################################################
    def test_root_passwords_are_not_handed_over(self):
        builder = self.builder()
        builder.deliver_settings('nodes:\n  proxmox:\n    - ip: x\n      root_password: first-secret\ndatabases:\n  root_password: keep-this\n')
        self.assertNotIn('first-secret', self.connection.calls[-1][1])
        self.assertIn('keep-this', self.connection.calls[-1][1])

    ##################################################################################################################################################
    # test_nothing_runs_without_confirmationメソッド
    # 所定の承認が得られなければ構築操作を一件も行わないことを確かめる。
    ##################################################################################################################################################
    def test_nothing_runs_without_confirmation(self):
        path = self.connection.state / 'settings.yml'
        path.write_text(yaml.safe_dump(settings()), encoding='utf-8')
        path.chmod(0o600)
        errors = io.StringIO()
        with mock.patch.object(proxmox, 'Connection', lambda state: self.connection), mock.patch.object(proxmox, 'git', lambda *a: 'x'), \
            mock.patch.object(proxmox.socket, 'gethostname', return_value='pve-01'), mock.patch.object(proxmox.os, 'geteuid', return_value=0, create=True), \
            mock.patch.object(proxmox.Path, 'stat', lambda *a, **k: mock.Mock(st_mode=0o100600)), mock.patch.object(proxmox.Path, 'exists', lambda item: False), \
            mock.patch.object(sys, 'argv', ['proxmox.py', str(path)]), mock.patch.object(sys, 'stdin', io.StringIO('yes\n')), contextlib.redirect_stderr(errors):
            self.assertEqual(1, proxmox.main())
        self.assertIn('登録済み', errors.getvalue())
        self.assertEqual([], self.connection.calls)

    ##################################################################################################################################################
    # test_protected_physical_hosts_cannot_be_selected_as_clusterメソッド
    # 共通設定専用hostをクラスタ対象へ差し替える設定を接続前に拒否する。
    ##################################################################################################################################################
    def test_protected_physical_hosts_cannot_be_selected_as_cluster(self):
        for name in ('pve-04', 'pve-05', 'pve-06'):
            data = settings()
            data['proxmox']['nodes'][0]['name'] = name
            with self.subTest(name=name), self.assertRaises(proxmox.SetupError):
                self.builder(data)
        self.assertEqual([], self.connection.calls)

    ##################################################################################################################################################
    # test_serial_mounts_foreign_osds_and_empty_reportsメソッド
    # disk識別・mount・子領域・署名・OSD所属の不一致や不明な照会結果を拒否する。
    ##################################################################################################################################################
    def test_serial_mounts_foreign_osds_and_empty_reports(self):
        tree = {'blockdevices': [{'path': '/dev/x', 'type': 'disk', 'serial': 'TEST', 'ro': False, 'mountpoints': [None]}]}
        signature = {'signatures': []}
        volume = {'1': [{'type': 'block', 'devices': ['/dev/x'], 'tags': {'ceph.cluster_fsid': 'cluster-a', 'ceph.osd_id': '1', 'ceph.osd_fsid': 'osd-a'}}]}
        self.assertEqual('blank', proxmox_checks.disk_state(tree, signature, {}, '/dev/x', 'TEST', ''))
        self.assertEqual('owned', proxmox_checks.disk_state(tree, signature, volume, '/dev/x', 'TEST', 'cluster-a'))
        bad_disk = [
            dict(tree['blockdevices'][0], **changed) for changed in (
                {'serial': 'OTHER'}, {'ro': True}, {'type': 'part'}, {'path': '/dev/y'}, {'mountpoints': ['/']},
                {'children': [{'ro': False, 'mountpoints': ['[SWAP]']}]}, {'children': [{'ro': False, 'mountpoints': [None]}]},
            )
        ]
        for disk in bad_disk:
            with self.subTest(disk=disk), self.assertRaises(ValueError):
                proxmox_checks.disk_state({'blockdevices': [disk]}, signature, {}, '/dev/x', 'TEST', '')
        for signatures, volumes, fsid in (({'signatures': [{'type': 'ext4'}]}, {}, ''), (signature, volume, 'other-cluster'), (signature, [], ''), (signature, {'1': []}, 'cluster-a')):
            with self.subTest(volumes=volumes, fsid=fsid), self.assertRaises(ValueError):
                proxmox_checks.disk_state(tree, signatures, volumes, '/dev/x', 'TEST', fsid)


if __name__ == '__main__':
    unittest.main()
