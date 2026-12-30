######################################################################################################################################################
# ファイル   : test_containerd_install.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import contextlib
import hashlib
import io
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from bootstrap import containerd_install as runtime
from core.version_lock import read_lock


######################################################################################################################################################
# RuntimeTestsクラス
# 固定配布物、対象外ホスト、再実行と失敗時の停止を検査する。
######################################################################################################################################################
class RuntimeTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_version_diagnosticメソッド
    # 期待版と実版を表示し、版として読めない外部出力は表示しない。
    ##################################################################################################################################################
    def test_version_diagnostic(self):
        with contextlib.redirect_stderr(io.StringIO()) as output:
            self.assertFalse(runtime.version_matches('containerd runtime v2.4.3', ('2.4.4',)))
            self.assertFalse(runtime.version_matches('containerd runtime fixture-sensitive-value', ('2.4.4',)))
            self.assertTrue(runtime.version_matches('containerd runtime v2.4.4', ('2.4.4',)))
        self.assertIn('expected=2.4.4 actual=2.4.3', output.getvalue())
        self.assertNotIn('fixture-sensitive-value', output.getvalue())
        self.assertIn('invalid-version', output.getvalue())

    ##################################################################################################################################################
    # test_archive_rejects_links_traversal_and_missing_binaryメソッド
    # 許可した4つのbinary以外は1件でも拒否する。
    ##################################################################################################################################################
    def test_archive_rejects_links_traversal_and_missing_binary(self):
        for extra in ('none', 'link', 'path', 'missing'):
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode='w') as archive:
                for name in runtime.BINARIES:
                    if extra == 'missing' and name == 'ctr':
                        continue
                    entry = tarfile.TarInfo('bin/' + name)
                    entry.size = 4
                    archive.addfile(entry, io.BytesIO(b'data'))
                if extra in ('link', 'path'):
                    entry = tarfile.TarInfo('../../elsewhere' if extra == 'path' else 'bin/foreign')
                    if extra == 'link':
                        entry.type = tarfile.SYMTYPE
                        entry.linkname = '/etc/passwd'
                    archive.addfile(entry)
            if extra == 'none':
                self.assertEqual(len(runtime.contents(stream.getvalue())), 4)
            else:
                with self.assertRaises(ValueError):
                    runtime.contents(stream.getvalue())

    ##################################################################################################################################################
    # test_checksum_failure_and_wrong_host_do_not_installメソッド
    # hashが違う配布物と対象外のホストでは、導入処理を始めない。
    ##################################################################################################################################################
    def test_checksum_failure_and_wrong_host_do_not_install(self):
        body = b'official fixture'
        item = {'url': 'https://github.com/containerd/containerd/releases/download/fixture/file', 'sha256': hashlib.sha256(body).hexdigest()}
        with patch.object(runtime.urllib.request, 'urlopen', side_effect=lambda *a, **k: contextlib.closing(io.BytesIO(body))):
            self.assertEqual(runtime.fetch(item), body)
            item['sha256'] = '0' * 64
            with self.assertRaises(ValueError):
                runtime.fetch(item)
        with patch.object(runtime.os, 'geteuid', return_value=0, create=True), patch.object(runtime.socket, 'gethostname', return_value='pve-04'), patch.object(runtime, 'fetch') as download:
            with self.assertRaises(ValueError):
                runtime.install(read_lock())
            download.assert_not_called()

    ##################################################################################################################################################
    # test_rerun_keeps_identical_files_and_refuses_other_dataメソッド
    # 同じ内容は再利用し、破損・別内容・途中失敗は完了と扱わない。
    ##################################################################################################################################################
    def test_rerun_keeps_identical_files_and_refuses_other_data(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / 'runtime'
            runtime.install_files(folder, {'bin/ctr': b'first'})
            runtime.install_files(folder, {'bin/ctr': b'first'})
            with self.assertRaises(ValueError):
                runtime.install_files(folder, {'bin/ctr': b'changed'})
            self.assertEqual((folder / 'bin/ctr').read_bytes(), b'first')
            failed = Path(directory) / 'failed'
            with patch.object(runtime.os, 'rename', side_effect=OSError('fixture failure')), self.assertRaises(OSError):
                runtime.install_files(failed, {'bin/ctr': b'first'})
            self.assertFalse(failed.exists())
            runtime.install_files(failed, {'bin/ctr': b'first'})

    ##################################################################################################################################################
    # test_installer_stops_before_restart_on_failureメソッド
    # 正常時のCRI確認と、導入失敗・版違いで再起動へ進まないことを確かめる。
    ##################################################################################################################################################
    def test_installer_stops_before_restart_on_failure(self):
        from contextlib import ExitStack
        lock = read_lock()
        for fault in ('none', 'download', 'install', 'version', 'old', 'downgrade'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
                root = Path(temporary)

                ######################################################################################################################################
                # local_path 関数
                # OSの絶対パスだけを一時フォルダ内へ写す。
                ######################################################################################################################################
                def local_path(value):
                    if str(value).startswith(('/etc/', '/usr/local/')):
                        return root / str(value).lstrip('/')
                    return Path(value)

                self.assertEqual(Path('/tmp/runtime/content'), local_path('/tmp/runtime/content'))
                release = root / 'etc/os-release'
                release.parent.mkdir()
                release.write_text('ID=ubuntu\nVERSION_ID=24.04\n')
                unit = root / 'etc/systemd/system/containerd.service'
                unit.parent.mkdir(parents=True)
                prefix = root / 'opt/linux-runtime'
                stack.enter_context(patch.object(runtime, 'Path', local_path))
                stack.enter_context(patch.object(runtime, 'PREFIX', prefix))
                stack.enter_context(patch.object(runtime, 'UNIT', unit))
                stack.enter_context(patch.object(runtime.os, 'geteuid', return_value=0, create=True))
                stack.enter_context(patch.object(runtime.socket, 'gethostname', return_value='ubuntu-201'))
                stack.enter_context(patch.object(runtime.platform, 'machine', return_value='x86_64'))
                stack.enter_context(patch.object(runtime.shutil, 'which', return_value='/usr/local/bin/containerd'))
                if sys.platform == 'win32':
                    stack.enter_context(patch.object(Path, 'symlink_to', lambda path, destination: path.write_text(str(destination))))
                stack.enter_context(patch.object(runtime, 'contents', return_value={'bin/' + name: b'fixture' for name in runtime.BINARIES}))
                fetch = stack.enter_context(patch.object(runtime, 'fetch', side_effect=ValueError('download') if fault == 'download' else [b'tar', b'runc', b'[Service]\nExecStart=/usr/local/bin/containerd\n']))
                if fault == 'install':
                    stack.enter_context(patch.object(runtime, 'install_files', side_effect=OSError('install')))
                calls = []
                versions = iter(['2.4.3', '2.4.3' if fault == 'version' else lock['versions']['containerd']])

                ######################################################################################################################################
                # execute 関数
                # 外部処理を実行せず、返す版と呼出し順だけを記録する。
                ######################################################################################################################################
                def execute(args):
                    calls.append(args)
                    return 'containerd fixture ' + next(versions) if '--version' in args else '{}'

                stack.enter_context(patch.object(runtime, 'command', side_effect=execute))
                old = '2.3.9' if fault == 'old' else '2.4.99' if fault == 'downgrade' else '2.4.3'
                if fault == 'none':
                    runtime.install(lock, old=old)
                    self.assertEqual(calls[-3:], [['systemctl', 'restart', 'containerd'], ['systemctl', 'is-active', '--quiet', 'containerd'], ['crictl', 'info']])
                else:
                    with self.assertRaises(OSError if fault == 'install' else ValueError):
                        runtime.install(lock, old=old)
                    self.assertNotIn(['systemctl', 'restart', 'containerd'], calls)
                    self.assertNotIn(['crictl', 'info'], calls)
                    if fault in ('old', 'downgrade'):
                        fetch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
