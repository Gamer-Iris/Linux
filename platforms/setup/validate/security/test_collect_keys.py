######################################################################################################################################################
# ファイル   : test_collect_keys.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import io
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools import collect_keys
from security.ssh_keys import SetupError


######################################################################################################################################################
# archive 関数
# 架空の9台分の控えを作り、危険な項目を注入できるようにする。
######################################################################################################################################################
def archive(extra=None):
    output = io.BytesIO()
    names = [f'login-keys/{name}/{key}' for name in collect_keys.NAMES for key in ('id_ed25519', 'id_ed25519.pub')] + ['known_hosts']
    with tarfile.open(fileobj=output, mode='w') as stream:
        for name in names:
            item = tarfile.TarInfo(name)
            content = ('synthetic-' + name).encode()
            item.size = len(content)
            stream.addfile(item, io.BytesIO(content))
        if extra is not None:
            stream.addfile(extra)
    return output.getvalue()


######################################################################################################################################################
# CollectKeysTestsクラス
# 9台の鍵の回収、差し替えの中断と再開、削除の条件を確かめる。
######################################################################################################################################################
class CollectKeysTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_restore_hostsメソッド
    # 移行元の記録と別経路の指紋で照合し、不一致や中断時は登録しない。
    ##################################################################################################################################################
    def test_restore_hosts(self):
        import base64
        import hashlib
        import json
        from types import SimpleNamespace
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        keys, state, old = root / 'moved', root / 'new', root / 'old'
        old.mkdir()
        settings = root / 'fixture.yml'
        settings.write_text('{}')
        hosts = [dict(name=name, user=name, ip=f'192.0.2.{i}') for i, name in enumerate(collect_keys.NAMES, 1)]
        for name in collect_keys.key_names():
            target = keys / name
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_bytes(b'fixture')
        raw = b'\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20' + b'x' * 32
        pin = 'SHA256:' + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip('=')
        lines = [h['ip'] + ' ssh-ed25519 ' + base64.b64encode(raw).decode() + '\n' for h in hosts]
        known = old / 'known_hosts'
        known.write_bytes(''.join(lines).encode())
        hashes = {name: collect_keys.digest(keys / name) for name in collect_keys.key_names()}
        hashes['known_hosts'] = collect_keys.digest(known)
        (old / 'collected.json').write_text(json.dumps(dict(hosts=hosts, hashes=hashes)))
        argv = ['collect-keys', '--settings', str(settings), '--destination', str(keys), '--restore-hosts']
        self.enterContext(patch.object(sys, 'argv', argv))
        self.enterContext(patch.object(collect_keys, 'key_state', return_value=state))
        self.enterContext(patch.object(collect_keys, 'private_directory', side_effect=lambda p: p.mkdir(exist_ok=True)))
        self.enterContext(patch.object(collect_keys, 'private_file'))
        self.enterContext(patch.object(collect_keys, 'select_ssh', return_value='ssh'))
        self.enterContext(patch.object(collect_keys, 'load_hosts', return_value=hosts))
        self.enterContext(patch.object(collect_keys.operation_receipts, 'public_fingerprints'))
        self.enterContext(patch.object(sys.stdin, 'isatty', return_value=True))
        answer = self.enterContext(patch('builtins.input', return_value='SHA256:wrong'))
        ssh = self.enterContext(patch.object(collect_keys, 'ssh'))
        scan = self.enterContext(patch.object(collect_keys.subprocess, 'run'))
        scan.return_value = SimpleNamespace(stdout=lines[0].encode())
        with self.assertRaisesRegex(SetupError, '指紋'):
            collect_keys.main()
        ssh.assert_not_called()
        self.assertFalse((state / 'known_hosts').exists())
        argv.append(str(old))
        (old / 'pending.json').touch()
        with self.assertRaises(SetupError):
            collect_keys.main()
        (old / 'pending.json').unlink()
        known.write_bytes(b'changed')
        with self.assertRaises(SetupError):
            collect_keys.main()
        ssh.assert_not_called()
        known.write_bytes(''.join(lines).encode())
        ssh.side_effect = [b''] * 8 + [SetupError('offline')]
        with self.assertRaisesRegex(SetupError, 'offline'):
            collect_keys.main()
        self.assertFalse((state / 'known_hosts').exists())
        self.assertFalse((state / 'collected.json').exists())
        ssh.side_effect = None
        for source in (old, None):
            if not source:
                state = root / 'other'
                collect_keys.key_state.return_value = state
                argv.pop()
                answer.return_value = pin
                scan.side_effect = [SimpleNamespace(stdout=line.encode()) for line in lines] + [SimpleNamespace(stdout=b'fixture')] * 9
            ssh.reset_mock()
            collect_keys.main()
            self.assertEqual(ssh.call_count, 9)
            for call in ssh.call_args_list:
                self.assertIn('StrictHostKeyChecking=yes', call.args[4])
                self.assertNotIn('rm ', call.args[3])
            saved = json.loads((state / 'collected.json').read_bytes())
            self.assertEqual(saved['hosts'], hosts)
            collect_keys.verify_files(keys, state / 'known_hosts', saved['hashes'])
            with self.assertRaises(SetupError):
                collect_keys.main()

    ##################################################################################################################################################
    # test_replacement_and_resumeメソッド
    # 別用途のファイルを保持し、旧鍵の拒否、途中中断、再開と控えの削除を確認する。
    ##################################################################################################################################################
    def test_replacement_and_resume(self):
        import json
        import os
        from types import SimpleNamespace
        from confirmation.recovery import confirmation_rebuild as rebuild
        from validate.confirmation.run.test_confirmation_receipts import fixture
        hosts = [dict(name=name) for name in collect_keys.NAMES]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            keys = root / 'key folder'
            state = root / 'user state'
            state.mkdir()
            rebuild.before(root, keys, lambda body: b'{}')
            receipt = root / 'receipt.json'
            receipt.write_text(json.dumps(fixture('teardown')))
            self.enterContext(patch.object(rebuild, 'private_file'))
            rebuild.completed(root, receipt)
            for name in collect_keys.key_names():
                target = keys / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'old')
            other = keys / 'other folder'
            other.mkdir()
            (other / 'untouched').write_bytes(b'fixture')
            self.enterContext(patch.object(collect_keys, 'private_directory', side_effect=lambda path: path.mkdir(parents=True, exist_ok=True)))
            self.enterContext(patch.object(collect_keys, 'private_file'))
            self.enterContext(patch.object(collect_keys.operation_receipts, 'public_fingerprints'))
            self.enterContext(patch.object(collect_keys.subprocess, 'run', side_effect=lambda args, **kw: SimpleNamespace(stdout=Path(args[-1] + '.pub').read_bytes())))
            self.enterContext(patch.object(sys.stdin, 'isatty', return_value=True))
            answer = self.enterContext(patch('builtins.input', return_value='REPLACE'))
            ssh = self.enterContext(patch.object(collect_keys, 'ssh', side_effect=[b''] * 8 + [SetupError('offline')]))
            denial = self.enterContext(patch.object(rebuild, 'old_keys_denied', return_value=False))
            args = (archive(), 'ssh', hosts, keys, state, hosts, root)
            with self.assertRaisesRegex(SetupError, 'offline'):
                collect_keys.install_keys(*args)
            answer.assert_not_called()
            ssh.side_effect = None
            with self.assertRaisesRegex(SetupError, '拒否'):
                collect_keys.install_keys(*args)
            self.assertIn('9台', answer.call_args.args[0])
            self.assertTrue(all((keys / name).read_bytes() == b'old' for name in collect_keys.key_names()))
            answer.return_value = 'NO'
            with self.assertRaisesRegex(SetupError, '中止'):
                collect_keys.install_keys(*args)
            self.assertFalse((state / 'pending.json').exists())
            self.assertFalse(list((keys / 'pve-01').glob('.collect-*')))
            answer.return_value = 'REPLACE'
            denial.return_value = True
            replace = os.replace

            ##########################################################################################################################################
            # interrupt 関数
            # 途中で処理が止まる状況を再現する。
            ##########################################################################################################################################
            def interrupt(src, dst):
                if Path(dst) == keys / 'pve-04/id_ed25519':
                    raise KeyboardInterrupt()
                replace(src, dst)
            with patch.object(os, 'replace', side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
                collect_keys.install_keys(*args)
            stage = next((keys / 'pve-01').glob('.collect-*'))
            for name in collect_keys.key_names():
                paths = [keys / name, stage / name, stage / (name + '.old')]
                values = [path.read_bytes() for path in paths if path.is_file()]
                self.assertIn(b'old', values)
                self.assertIn(('synthetic-login-keys/' + name).encode(), values)
            denial.reset_mock()
            ssh.reset_mock()
            hashes = collect_keys.install_keys(*args)
            denial.assert_not_called()
            self.assertEqual(18, ssh.call_count)
            self.assertEqual(19, len(hashes))
            self.assertFalse(stage.exists())
            self.assertFalse((keys / 'known_hosts').exists())
            self.assertEqual(b'fixture', (other / 'untouched').read_bytes())
            self.assertFalse(any(b'synthetic-login-keys/' in p.read_bytes() for p in state.rglob('*') if p.is_file()))
            result = dict.fromkeys(('R02-01', 'R02-02', 'O12-04'), 'OK')
            with patch.object(collect_keys, 'key_state', return_value=state):
                proof = state / 'rebuild-verified.json'
                verified = json.loads(proof.read_text())
                self.assertEqual(hashes, verified['hashes'])
                proof.write_text(json.dumps(dict(verified, run='other')))
                with self.assertRaisesRegex(SetupError, '解体記録'):
                    rebuild.after(root, keys, 'ssh', hosts, lambda body: json.dumps(result))
                proof.write_text(json.dumps(verified))
                self.assertEqual(result, rebuild.after(root, keys, 'ssh', hosts, lambda body: json.dumps(result)))
            self.assertEqual(hashes, collect_keys.install_keys(b'', *args[1:]))

    ##################################################################################################################################################
    # test_deletion_requires_complete_verificationメソッド
    # 一時鍵の保護、配置後の接続と削除承認を別々に失敗させる。
    ##################################################################################################################################################
    def test_deletion_requires_complete_verification(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        import proxmox
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            keys = root / 'new keys'
            state = root / 'user'
            settings = root / 'fixture.yml'
            settings.write_text('{}')
            hosts = [dict(name=name, ip='192.0.2.1', user=name, root_password='synthetic') for name in collect_keys.NAMES]
            argv = ['collect-keys', '--settings', str(settings), '--destination', str(keys)]
            self.enterContext(patch.object(sys, 'argv', argv))
            self.enterContext(patch.object(collect_keys, 'key_state', return_value=state))
            self.enterContext(patch.object(collect_keys, 'private_directory', side_effect=lambda path: path.mkdir(parents=True, exist_ok=True)))
            secure = self.enterContext(patch.object(collect_keys, 'private_file', side_effect=SetupError('acl')))
            self.enterContext(patch.object(collect_keys, 'load_hosts', return_value=hosts))
            self.enterContext(patch.object(collect_keys, 'select_ssh', return_value='ssh'))
            self.enterContext(patch.object(collect_keys, 'askpass_environment', return_value={}))
            self.enterContext(patch.object(collect_keys, 'operation_receipts', Mock()))
            self.enterContext(patch.object(collect_keys.subprocess, 'run', side_effect=lambda args, **kw: SimpleNamespace(stdout=Path(args[-1] + '.pub').read_bytes())))
            self.enterContext(patch.object(proxmox, 'settings_check', return_value='true'))
            self.enterContext(patch.object(proxmox, 'without_root_passwords', return_value=''))
            self.enterContext(patch.object(sys.stdin, 'isatty', return_value=True))
            answer = self.enterContext(patch('builtins.input', return_value='NO'))
            ssh = self.enterContext(patch.object(collect_keys, 'ssh', return_value=archive()))
            with self.assertRaisesRegex(SetupError, 'acl'):
                collect_keys.main()
            self.assertEqual(b'', secure.call_args.args[0].read_bytes())
            secure.side_effect = None
            ssh.reset_mock()
            ssh.side_effect = [archive()] + [b''] * 17 + [SetupError('last')]
            with self.assertRaisesRegex(SetupError, 'last'):
                collect_keys.main()
            answer.assert_not_called()
            ssh.side_effect = None
            with self.assertRaisesRegex(SetupError, '控え'):
                collect_keys.main()
            self.assertFalse(any('rm -f' in call.args[3] for call in ssh.call_args_list))
            answer.return_value = 'DELETE'
            ssh.reset_mock()
            collect_keys.main()
            calls = ssh.call_args_list
            deletion = next(i for i, call in enumerate(calls) if 'rm -f' in call.args[3])
            self.assertEqual(20, deletion)
            self.assertEqual(list(collect_keys.NAMES), [call.args[1]['name'] for call in calls[10:19]])
            self.assertIn('test ! -e', calls[deletion + 1].args[3])
            self.assertEqual(set(collect_keys.NAMES), {path.name for path in keys.iterdir()})
            from teardown import teardown
            self.assertEqual(str(keys / 'pve-06/id_ed25519'), teardown.key_options(keys, hosts[5])[1])

    ##################################################################################################################################################
    # test_destination_onlyメソッド
    # 廃止した引数は接続前に拒否し、空白を含む記録先は一つの設定にする。
    ##################################################################################################################################################
    def test_destination_only(self):
        import contextlib
        output = io.StringIO()
        with patch.object(sys, 'argv', ['collect-keys', '--backup=unused']), contextlib.redirect_stderr(output), self.assertRaises(SystemExit):
            collect_keys.main()
        self.assertIn('廃止', output.getvalue())
        self.assertEqual('UserKnownHostsFile="user state/known_hosts"', collect_keys.known_option(Path('user state/known_hosts')))

    ##################################################################################################################################################
    # test_archive_scope_checked_before_any_file_is_writtenメソッド
    # パストラバーサル、余分なファイル、リンクを展開前に拒否する。
    ##################################################################################################################################################
    def test_archive_scope_checked_before_any_file_is_written(self):
        for name in ('../escape', '/root/file', 'unexpected'):
            extra = tarfile.TarInfo(name)
            with patch.object(collect_keys, 'private_directory') as create, self.assertRaises(SetupError):
                collect_keys.unpack_keys(archive(extra), None, None, 'ssh')
            create.assert_not_called()
        linked = tarfile.TarInfo('login-keys/pve-01/id_ed25519')
        linked.type = tarfile.SYMTYPE
        linked.linkname = '/elsewhere'
        with self.assertRaises(SetupError):
            collect_keys.unpack_keys(archive(linked), None, None, 'ssh')

    ##################################################################################################################################################
    # test_ssh_never_puts_script_or_secret_in_argumentsメソッド
    # 秘密を含む本文は標準入力だけに渡し、SSH失敗では削除へ進ませない。
    ##################################################################################################################################################
    def test_ssh_never_puts_script_or_secret_in_arguments(self):
        from types import SimpleNamespace
        host = dict(user='fixture', ip='192.0.2.1')
        with patch.object(collect_keys.subprocess, 'run', return_value=SimpleNamespace(returncode=1, stdout=b'')) as run:
            with self.assertRaises(SetupError):
                collect_keys.ssh('ssh', host, Path('known'), 'synthetic-password\n', [], command='sudo -S bash -s')
            args, kwargs = run.call_args
            self.assertNotIn('synthetic-password', ' '.join(args[0]))
            self.assertEqual(b'synthetic-password\n', kwargs['input'])
            self.assertIn('IdentityAgent=none', args[0])


if __name__ == '__main__':
    unittest.main()
