######################################################################################################################################################
# ファイル   : test_registration_guards.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開鍵、送信経路、初期chartの拒否条件を確認する。"""
import hashlib
import subprocess
import shlex
import jinja2
import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import orchestrate
from security import deploy_transport as deploy, register_key, ssh_keys
from versions import upgrade_runtime, version_proposal


######################################################################################################################################################
# BoundaryTestsクラス
# 利用者の実際の鍵と接続先には触れず権限と内容を照合する。
######################################################################################################################################################
class BoundaryTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_registrationメソッド
    # 降格とリンク拒否を確認し、所有者の違うファイルには書き込まない。
    ##################################################################################################################################################
    def test_registration(self):
        for source in (ssh_keys.PREPARE, ssh_keys.REGISTER_ONCE):
            self.assertIn('runuser -u "$TARGET_USER" -- /usr/bin/python3 -I -', source)
            self.assertNotIn('>> "$home/', source)
        home = Mock(parts=('/', 'home', 'fixture'))
        home.resolve.return_value = home
        for uid, links, kind in ((3, 1, stat.S_IFREG), (2, 2, stat.S_IFREG), (2, 1, stat.S_IFLNK), (2, 1, stat.S_IFREG)):
            with patch.object(register_key, 'os') as system:
                system.O_DIRECTORY, system.O_NOFOLLOW, system.O_RDONLY, system.O_NONBLOCK = 1, 2, 4, 8
                system.O_WRONLY, system.O_CREAT, system.O_EXCL = 16, 32, 64
                system.getuid.return_value = 2
                folder = Mock(st_uid=2, st_mode=0o700)
                existing = Mock(st_uid=uid, st_nlink=links, st_mode=kind)
                written = Mock(st_nlink=1)
                system.fstat.side_effect = [folder, folder, folder, existing, written]
                system.stat.side_effect = [existing, written]
                stream = system.fdopen.return_value.__enter__.return_value
                stream.read.return_value = b'old\n'
                if uid == 2 and links == 1 and kind == stat.S_IFREG:
                    register_key.install(home, 'new')
                    system.replace.assert_called_once()
                    stream.write.assert_called_once_with(b'old\nnew\n')
                    system.fsync.assert_called()
                else:
                    with self.assertRaises(ValueError):
                        register_key.install(home, 'new')
                    system.replace.assert_not_called()
                self.assertTrue(all(call.args[1] & system.O_NOFOLLOW for call in system.open.call_args_list))

    ##################################################################################################################################################
    # test_keyメソッド
    # 送信用鍵の所有者、権限、通常ファイルと単一リンクを要求する。
    ##################################################################################################################################################
    def test_key(self):
        info = dict(st_mode=stat.S_IFREG | 0o600, st_uid=9, st_nlink=1)
        path = Mock()
        with patch.object(deploy.os, 'geteuid', create=True, return_value=9):
            path.lstat.return_value = Mock(**info)
            deploy.owned(path)
            for change in [dict(st_mode=stat.S_IFLNK | 0o600), dict(st_uid=1), dict(st_mode=stat.S_IFREG | 0o644), dict(st_nlink=2)]:
                path.lstat.return_value = Mock(**{**info, **change})
                with self.assertRaises(ssh_keys.SetupError):
                    deploy.owned(path)

    ##################################################################################################################################################
    # test_generatedメソッド
    # 親の追加や同じパスでの内容の差し替えを送信前に拒否する。
    ##################################################################################################################################################
    def test_generated(self):
        parent, head = 'a' * 40, 'b' * 40
        name = 'platforms/kubernetes/apps/cloudflare/cloudflare-deployment.yml'
        approved = {name: hashlib.sha256(b'good').hexdigest()}
        normal = [(head + ' ' + parent).encode(), (name + '\0').encode(), b'100644 blob ', b'good']
        for index, value in enumerate([b'other', b'other\0', b'120000 blob ', b'changed', b'']):
            outputs = normal.copy()
            if index < 4:
                outputs[index] = value
            with patch.object(orchestrate, 'command', side_effect=[Mock(stdout=row) for row in outputs]):
                if index < 4:
                    with self.assertRaises(ssh_keys.SetupError):
                        orchestrate.verify_output({}, head, [parent], approved)
                else:
                    orchestrate.verify_output({}, head, [parent], approved)

    ##################################################################################################################################################
    # test_placementメソッド
    # 送信は設定反映と結果だけに限定し、他機に同名の鍵があれば検知する。
    ##################################################################################################################################################
    def test_placement(self):
        directory = Path(ssh_keys.__file__).resolve().parents[1]
        users = set()
        for path in directory.rglob('*.py'):
            if 'validate' in path.parts:
                continue
            source = path.read_text(encoding='utf8')
            if 'linux-deploy-ed25519' in source:
                users.add(path.name)
            if 'core.sshCommand=' in source:
                self.assertIn(path.name, ('orchestrate.py', 'confirmation_results.py'))
        self.assertEqual(users, {'deploy_transport.py', 'orchestrate.py'})
        with patch.object(deploy, 'location'), patch.object(deploy, 'owned'), patch('core.operations_runtime.Remote') as remote, patch('core.automation_runtime.command') as command:
            remote.return_value.hosts = ['ubuntu-101', 'ubuntu-201', 'pve-01']
            remote.return_value.base.return_value = ['ssh']
            deploy.placement({})
            self.assertEqual(command.call_count, 2)
            command.side_effect = ssh_keys.SetupError('foreign')
            with self.assertRaises(ssh_keys.SetupError):
                deploy.placement({})

    ##################################################################################################################################################
    # test_chartsメソッド
    # 初期構築と版の提案が同じ台帳を使い、配布物の変更を拒否する。
    ##################################################################################################################################################
    def test_charts(self):
        root = orchestrate.ROOT
        lock = json.loads((root / 'platforms/settings/versions.lock.json').read_bytes())
        tasks = yaml.safe_load((root / 'platforms/setup/roles/control_plane/tasks/apps_base.yml').read_bytes())
        for name in ('metallb', 'argocd'):
            key = name + '_chart'
            item = lock['upgrade_artifacts'][key]
            self.assertIn(lock['versions'][key], item['url'])
            script, = [task['ansible.builtin.shell'] for task in tasks if 'helm upgrade --install ' + name in task.get('ansible.builtin.shell', '')]
            self.assertIn('upgrade_artifacts.' + key + '.sha256', script)
            self.assertLess(script.index('sha256sum --check --strict -'), script.index('helm upgrade --install ' + name + ' "$work/chart.tgz"'))
            with tempfile.TemporaryDirectory() as folder, patch.object(upgrade_runtime, 'fetch', return_value=b'changed'), self.assertRaises(ssh_keys.SetupError):
                upgrade_runtime.verified_artifact(item, Path(folder), 'chart.tgz')
            env = jinja2.Environment(autoescape=False, undefined=jinja2.StrictUndefined)
            env.filters['quote'] = shlex.quote
            template = env.from_string(script)
            with tempfile.TemporaryDirectory() as tmp:
                prefix = 'curl() { printf fixture > "$work/chart.tgz"; }\nhelm() { test "$4" = "$work/chart.tgz" && echo installed; }\n'
                for valid in (False, True):
                    if valid:
                        item['sha256'] = hashlib.sha256(b'fixture').hexdigest()
                    body = template.render(versions=lock['versions'], _chart_lock=lock, repo_root='.', helm_install_timeout='1m', metallb_namespace='metallb', argocd_namespace='argocd')
                    result = subprocess.run(['bash', '-s'], input=(prefix + body).encode(), capture_output=True, cwd=tmp)
                    self.assertEqual(result.returncode == 0, valid)
                    self.assertEqual(b'installed' in result.stdout, valid)
            new = dict(url='https://example.org/fixture', sha256='b' * 64)
            version_proposal.install_candidate(lock, 'versions/' + key, dict(pointer=['versions', key], provider='helm'), dict(version='99.0.0', artifacts=dict(chart=new)))
            self.assertEqual(lock['upgrade_artifacts'][key], new)


if __name__ == '__main__':
    unittest.main()
