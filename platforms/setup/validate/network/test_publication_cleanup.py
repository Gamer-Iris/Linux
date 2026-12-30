######################################################################################################################################################
# ファイル   : test_publication_cleanup.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開後の予期しない失敗と中断でも、秘密を表示せず閉鎖を試す。"""
import contextlib
import io
import json
import tempfile
import threading
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import apps
import orchestrate
from core import automation_runtime
from network import cloudflare_access, external_monitor, publication
from security.ssh_keys import SetupError


######################################################################################################################################################
# PublicationCleanupTestsクラス
# 通信や登録を行わず、公開した後の呼出し順を確認する。
######################################################################################################################################################
class PublicationCleanupTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 公開先への操作を置き換え、閉鎖と秘密の出力を記録する。
    ##################################################################################################################################################
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.output = io.StringIO()
        self.errors = io.StringIO()
        self.stack.enter_context(contextlib.redirect_stdout(self.output))
        self.stack.enter_context(contextlib.redirect_stderr(self.errors))
        for module, name in (
            (orchestrate, 'require_current'), (orchestrate, 'generated_changes'),
            (apps, 'publication_closed'), (orchestrate, 'publish_generated'),
            (cloudflare_access, 'before_open'), (cloudflare_access, 'monitor'),
            (external_monitor, 'write_intent')
        ):
            self.stack.enter_context(patch.object(module, name))
        self.calls = {}
        for name in (
            'preflight', 'require_rehearsal', 'require_confirmation', 'set_replicas',
            'sync_revision', 'kubectl', 'wait_public_http', 'game_access', 'private_write', 'close'
        ):
            self.calls[name] = self.stack.enter_context(patch.object(publication, name))
        self.calls['live'] = self.stack.enter_context(patch.object(publication.calico_pools, 'live'))
        self.calls['game_access'].return_value = {'session': 'a' * 32}
        self.stack.enter_context(patch.object(publication, 'SETTINGS', SimpleNamespace(read_bytes=lambda: b'synthetic')))
        self.stack.enter_context(patch.object(publication.sys.stdin, 'isatty', return_value=True))
        self.stack.enter_context(patch('builtins.input', return_value='OPEN'))

    ##################################################################################################################################################
    # test_normal_publication_keeps_success_and_no_cleanupメソッド
    # 成功時の公開と完了記録を保つ。
    ##################################################################################################################################################
    def test_normal_publication_keeps_success_and_no_cleanup(self):
        publication.publish({}, Path('synthetic-state'))
        self.calls['set_replicas'].assert_called_once_with(1)
        self.calls['live'].assert_called_once_with({}, opened=True)
        self.calls['game_access'].assert_called_once_with({}, 'open')
        self.assertEqual(2, self.calls['private_write'].call_count)
        self.calls['close'].assert_not_called()

    ##################################################################################################################################################
    # test_known_and_unexpected_errors_close_and_preserve_originalメソッド
    # API形違い・予期しない実行失敗でも停止し、元の例外を保つ。
    ##################################################################################################################################################
    def test_known_and_unexpected_errors_close_and_preserve_original(self):
        for kind in (SetupError, KeyError, RuntimeError):
            for step in ('sync_revision', 'live', 'game_access'):
                with self.subTest(kind=kind.__name__, step=step):
                    failure = kind('synthetic-private-value')
                    self.calls[step].side_effect = failure
                    try:
                        with self.assertRaises(kind) as caught:
                            publication.publish({}, Path('synthetic-state'))
                        self.assertIs(failure, caught.exception)
                        self.calls['close'].assert_called_once_with({}, Path.home())
                    finally:
                        self.calls[step].side_effect = None
                        self.calls['close'].reset_mock()
                    self.assertNotIn('synthetic-private-value', self.output.getvalue() + self.errors.getvalue())

    ##################################################################################################################################################
    # test_interrupt_closes_and_preserves_interruptメソッド
    # 公開後の中断を閉鎖なしで終えない。
    ##################################################################################################################################################
    def test_interrupt_closes_and_preserves_interrupt(self):
        failure = KeyboardInterrupt()
        self.calls['wait_public_http'].side_effect = failure
        with self.assertRaises(KeyboardInterrupt) as caught:
            publication.publish({}, Path('synthetic-state'))
        self.assertIs(failure, caught.exception)
        self.calls['close'].assert_called_once()

    ##################################################################################################################################################
    # test_failed_cleanup_does_not_replace_original_or_print_valuesメソッド
    # 閉鎖自体の失敗を固定文で伝え、元の失敗を上書きしない。
    ##################################################################################################################################################
    def test_failed_cleanup_does_not_replace_original_or_print_values(self):
        failure = KeyError('synthetic-private-value')
        self.calls['sync_revision'].side_effect = failure
        self.calls['close'].side_effect = RuntimeError('synthetic-private-value')
        emergency = self.enterContext(patch('confirmation.external.confirmation_external.emergency', side_effect=RuntimeError('synthetic-private-value')))
        with self.assertRaises(KeyError) as caught:
            publication.publish({}, Path('synthetic-state'))
        emergency.assert_called_once()
        self.assertIs(failure, caught.exception)
        self.assertIn('unpublish', self.errors.getvalue())
        self.assertNotIn('synthetic-private-value', self.errors.getvalue())

    ##################################################################################################################################################
    # test_cli_hides_unexpected_exception_and_reports_interruptメソッド
    # 入口で例外の本文を出さず、割込みは130で返す。
    ##################################################################################################################################################
    def test_cli_hides_unexpected_exception_and_reports_interrupt(self):
        for failure, expected in ((RuntimeError('synthetic-private-value'), 1), (KeyboardInterrupt(), 130)):
            with self.subTest(kind=type(failure).__name__), patch.object(automation_runtime, 'load_settings', side_effect=failure) as load, patch('sys.argv', ['publication.py', 'boundary-check']), patch.dict(sys.modules, {'fcntl': SimpleNamespace()}):
                with self.assertRaises(SystemExit) as caught:
                    runpy.run_module('network.publication', run_name='__main__')
                load.assert_called_once()
                self.assertEqual(expected, caught.exception.code)
                self.assertNotIn('synthetic-private-value', self.errors.getvalue())


######################################################################################################################################################
# TunnelRetryTestsクラス
# 仮想時計で実際のコマンド期限とゲーム終了後の再指示を確かめる。
######################################################################################################################################################
class TunnelRetryTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_retryメソッド
    # 一時障害・無応答・クラスタ違いのいずれでも、所有確認前に再指示しない。
    ##################################################################################################################################################
    def test_retry(self):
        for mode in ('manual', 'timed', 'emergency'):
            for fault in (9, 10, 40, 'down', 'foreign', 'slow', 'hung', 'lookup', 'missing'):
                with self.subTest(mode=mode, fault=fault), tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
                    state = Path(folder)
                    (state / 'cluster-uid').write_text('id')
                    delay = 7 if fault == 'slow' else 0.5
                    clock = stack.enter_context(patch.object(publication, 'time'))
                    now = [0 if mode == 'emergency' else delay]
                    clock.monotonic.side_effect = clock.time.side_effect = lambda: now[0]
                    pauses, calls, applied = [], [], []
                    ended = threading.Event()

                    ##################################################################################################################################
                    # pause 関数
                    # 休止を進め、待機なしの繰り返しを検出する。
                    ##################################################################################################################################
                    def pause(seconds):
                        pauses.append(seconds)
                        now[0] += seconds

                    ##################################################################################################################################
                    # run 関数
                    # 照合と停止の通信を模擬し、長い無応答はコマンドの上限まで進める。
                    ##################################################################################################################################
                    def run(args, *, timeout, **kwargs):
                        scale = 'scale' in args
                        retry = any(row[0] == 'scale' for row in calls)
                        if retry:
                            ended.wait(2)
                        calls.append(('scale' if scale else 'uid', timeout))
                        if retry and scale and fault == 'hung' and not pauses:
                            now[0] += timeout
                            raise TimeoutError()
                        now[0] += min(delay, timeout)
                        if delay > timeout or (not scale and retry and fault == 'lookup' and not pauses):
                            raise TimeoutError()
                        if scale:
                            if not retry or fault == 'down' or isinstance(fault, int) and now[0] <= fault:
                                raise OSError()
                            applied.append((args[-1], now[0], ended.is_set()))
                        uid = 'other' if retry and fault == 'foreign' else 'id'
                        if retry and fault == 'missing' and not pauses:
                            uid = None
                        return SimpleNamespace(returncode=0, stdout=json.dumps(dict(metadata=dict(uid=uid))).encode())

                    clock.sleep.side_effect = pause
                    stack.enter_context(patch.object(automation_runtime.subprocess, 'run', side_effect=run))
                    stack.enter_context(patch.object(publication, 'game_access', side_effect=lambda *args: ended.set()))
                    ordinary = mode == 'manual'
                    guards = {} if mode == 'emergency' else None
                    deadline, failed, _ = publication.stop_routes({}, state, 90, ordinary=ordinary, guards=guards)
                    self.assertTrue(ended.is_set())
                    self.assertLessEqual(now[0], 90)
                    self.assertEqual(deadline, 600 if ordinary and applied else 90)
                    scales = [i for i, call in enumerate(calls) if call[0] == 'scale']
                    self.assertTrue(scales)
                    self.assertTrue(all(0 < timeout <= 90 for _, timeout in calls))
                    first_end = scales[0] + (2 if fault in ('lookup', 'missing') else 3)
                    self.assertTrue(all(timeout <= 20 for _, timeout in calls[:first_end]))
                    for i in scales[1:]:
                        self.assertEqual(calls[i - 1][0], 'uid')
                    if fault in ('down', 'foreign'):
                        self.assertEqual(failed, ['tunnel'])
                        self.assertFalse(applied)
                        if fault == 'foreign':
                            self.assertEqual(len(calls), scales[0] + 2)
                            self.assertFalse(pauses)
                        else:
                            self.assertEqual(now[0], 90)
                            self.assertGreater(len(scales), 3)
                    else:
                        self.assertEqual(failed, [])
                        self.assertEqual(len(applied), 1)
                        self.assertEqual(applied[0], ('--replicas=0', now[0], True))
                    if fault not in ('foreign', 'slow'):
                        self.assertTrue(pauses)
                        self.assertTrue(all(2 <= value <= 5 for value in pauses[:-1]))

    ##################################################################################################################################################
    # test_slow_scaleメソッド
    # 初回と短い再試行で送信が間に合わなくても、残り時間で0台にする。
    ##################################################################################################################################################
    def test_slow_scale(self):
        import base64
        import os
        from confirmation.external import confirmation_external as external
        from unittest.mock import Mock
        for mode in ('manual', 'timed', 'retry', 'emergency'):
            for delay in (19, 21, 25, 28, 28.1, 30, 45, 56, 56.6, 56.8, 57):
                with self.subTest(mode=mode, delay=delay), tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
                    home = Path(folder)
                    state = home / '.local/state/linux-setup'
                    state.mkdir(parents=True)
                    (state / 'cluster-uid').write_text('id')
                    stack.enter_context(patch.object(Path, 'home', return_value=home))
                    stack.enter_context(patch.dict(sys.modules, fcntl=Mock(LOCK_EX=2, LOCK_NB=4)))
                    clock = stack.enter_context(patch.object(publication, 'time'))
                    stack.enter_context(patch.object(external, 'time', clock))
                    now = [0]
                    clock.time.side_effect = clock.monotonic.side_effect = lambda: now[0]
                    limits, applied = [], []

                    ##################################################################################################################################
                    # spend 関数
                    # 待機や照会で経過した時間を時計に加える。
                    ##################################################################################################################################
                    def spend(seconds):
                        now[0] += seconds

                    ##################################################################################################################################
                    # api 関数
                    # 登録の確認と接続一覧の取得を各0.1秒で返す。
                    ##################################################################################################################################
                    def api(settings, path, **kwargs):
                        spend(0.1)
                        return [] if path.endswith('/connections') else dict(id='id', config_src='cloudflare')

                    ##################################################################################################################################
                    # run 関数
                    # APIで反映される前に打ち切ったscaleでは台数を変えない。
                    ##################################################################################################################################
                    def run(args, *, timeout, **kwargs):
                        scale = 'scale' in args
                        cost = delay if scale else 0.1
                        now[0] += min(timeout, cost)
                        if scale:
                            limits.append(timeout)
                        if cost > timeout:
                            raise TimeoutError()
                        if scale:
                            applied.append(now[0])
                        data = dict(metadata=dict(uid='id'), spec={}, items=[])
                        return SimpleNamespace(returncode=0, stdout=json.dumps(data).encode())

                    stack.enter_context(patch.object(automation_runtime.subprocess, 'run', side_effect=run))
                    stack.enter_context(patch.object(publication, 'game_access'))
                    clock.sleep.side_effect = spend
                    if mode == 'emergency':
                        token = base64.b64encode(b'{"a":"owner","t":"id"}')
                        stack.enter_context(patch('network.cloudflare_initial.validate', return_value=[]))
                        stack.enter_context(patch('network.cloudflare_initial.api', side_effect=api))
                        stack.enter_context(patch('game.minecraft.minecraft_initial.patch_resource', side_effect=lambda *a: spend(0.1)))
                        stack.enter_context(patch('maintenance.health_operations.security_notify'))
                        external.emergency(dict(app_secrets=dict(cloudflare=dict(token=token))), state, subject='Access異常時')
                        failures = json.loads((state / 'confirmation-emergency.json').read_bytes())['failures']
                        self.assertEqual('tunnel' in failures, delay > 28)
                    else:
                        if mode == 'retry':
                            (state / 'game-stopping').write_text('stop')
                        stack.enter_context(patch.dict(os.environ, LINUX_TIMED_STOP='1' if mode == 'timed' else '0', LINUX_EXTERNAL_STOP='0'))
                        stack.enter_context(patch.object(sys, 'argv', ['publication.py', 'unpublish']))
                        stack.enter_context(patch.object(publication, 'load_settings', return_value={}))
                        stack.enter_context(patch.object(publication, 'verify_cluster', side_effect=lambda *a, **k: spend(0.1)))
                        for name in ('require_controller', 'configure_diagnostics', 'notify_failure', 'save_closure'):
                            stack.enter_context(patch.object(publication, name))
                        for name in ('orchestrate.recover_generated', 'confirmation.run.confirmation_automatic.after'):
                            stack.enter_context(patch(name))
                        finish = stack.enter_context(patch.object(publication, 'close_tunnel'))
                        with self.assertRaises(SetupError) if delay > 56.6 else contextlib.nullcontext():
                            publication.main()
                        if applied:
                            finish.assert_called_once_with({}, home, 90 if mode == 'timed' else 600)
                        else:
                            finish.assert_not_called()
                        self.assertEqual((state / 'game-stopping').exists(), not applied)
                    self.assertEqual(limits[:2], [10, 20])
                    self.assertEqual(bool(applied), delay <= 56.6)
                    if delay > 20:
                        self.assertAlmostEqual(limits[2], 56.7)
                    if applied:
                        self.assertAlmostEqual(applied[0], delay + (10.2 if delay <= 20 else 33.3))
                    self.assertLessEqual(now[0], 90)

    ##################################################################################################################################################
    # test_recovery_orderメソッド
    # 定期復旧が印を読んだ後で閉鎖が完了しても、古い停止を復活させない。
    ##################################################################################################################################################
    def test_recovery_order(self):
        from concurrent.futures import ThreadPoolExecutor
        from security import node_guard_control as control
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            state = Path(folder) / '.local/state/linux-setup'
            state.mkdir(parents=True)
            pending = state / 'game-stopping'
            owner = threading.current_thread()
            read, release = threading.Event(), threading.Event()
            pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
            jobs, locks = [], []
            stopping = control.stopping

            ##########################################################################################################################################
            # flock 関数
            # 最終削除の排他を求めた時点で、先に印を読んだ復旧処理を完了させる。
            ##########################################################################################################################################
            def flock(stream, flags):
                if Path(stream.name).name == 'game-recovery.lock' and threading.current_thread() is owner:
                    locks.append(stream)
                    if read.is_set():
                        release.set()
                        jobs[0].result(timeout=2)

            ##########################################################################################################################################
            # check 関数
            # 停止中という判断を取得したところで復旧処理を一時停止する。
            ##########################################################################################################################################
            def check(path):
                active = stopping(path)
                if threading.current_thread() is not owner:
                    read.set()
                    self.assertTrue(release.wait(2))
                return active

            ##########################################################################################################################################
            # save 関数
            # 閉鎖結果の保存中に定期復旧を開始する。
            ##########################################################################################################################################
            def save(*args):
                jobs.append(pool.submit(control.game_access, {}, 'retry'))
                self.assertTrue(read.wait(2))

            stack.enter_context(patch.object(Path, 'home', return_value=Path(folder)))
            stack.enter_context(patch.dict(sys.modules, fcntl=Mock(LOCK_EX=2, LOCK_NB=4, flock=flock)))
            stack.enter_context(patch.object(sys, 'argv', ['publication.py', 'unpublish']))
            stack.enter_context(patch.object(publication, 'load_settings', return_value={}))
            for name in ('require_controller', 'configure_diagnostics', 'verify_cluster', 'kubectl', 'close_tunnel', 'game_access'):
                stack.enter_context(patch.object(publication, name))
            for name in ('authority', 'verify_service', 'node_command'):
                stack.enter_context(patch.object(control, name))
            stack.enter_context(patch.object(control, 'stopping', side_effect=check))
            stack.enter_context(patch('maintenance.recovery_guest.displaced', return_value=False))
            stack.enter_context(patch('core.operations_runtime.Remote'))
            stack.enter_context(patch('orchestrate.recover_generated'))
            stack.enter_context(patch('confirmation.run.confirmation_automatic.after'))
            with patch.object(publication, 'save_closure', side_effect=save):
                try:
                    publication.main()
                finally:
                    release.set()
            jobs[0].result(timeout=2)
            self.assertFalse(pending.exists())
            self.assertEqual(len(locks), 2)
            self.assertTrue(all(lock.closed for lock in locks))
            with patch.object(publication, 'save_closure', side_effect=lambda *args: publication.request_stop(state)):
                publication.main()
            self.assertTrue(pending.exists())

    ##################################################################################################################################################
    # test_busy_stopメソッド
    # 復旧の排他が取れなくてもゲームとTunnelの遮断を送ってから印の書込みを待つ。
    ##################################################################################################################################################
    def test_busy_stop(self):
        from confirmation.external import confirmation_external as external
        from security import node_guard_control as control
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            state = Path(folder) / '.local/state/linux-setup'
            state.mkdir(parents=True)
            (state / 'published').touch()
            events = []

            ##########################################################################################################################################
            # flock 関数
            # 即時取得を拒否し、待機を始めた順番を残す。
            ##########################################################################################################################################
            def flock(stream, flags):
                if flags & 4:
                    raise BlockingIOError()
                events.append('wait')

            stack.enter_context(patch.object(Path, 'home', return_value=Path(folder)))
            stack.enter_context(patch.dict(sys.modules, fcntl=Mock(LOCK_EX=2, LOCK_NB=4, flock=flock)))
            stack.enter_context(patch.object(publication, 'tunnel_owner'))
            stack.enter_context(patch.object(publication, 'kubectl', side_effect=lambda *args: events.append('scale')))
            stack.enter_context(patch.object(publication, 'close_tunnel'))
            send = stack.enter_context(patch.object(control, 'operate', side_effect=lambda *a, **k: events.append('game')))
            stack.enter_context(patch('maintenance.health_operations.security_notify'))
            external.emergency({}, state, subject='通常公開')
            self.assertEqual(events, ['scale', 'game', 'wait'])
            send.assert_called_once_with({}, state, 'close', mark_stop=False)
            self.assertTrue((state / 'game-stopping').is_file())
            self.assertFalse((state / 'published').exists())
            self.assertIn('game', json.loads((state / 'confirmation-emergency.json').read_bytes())['failures'])

    ##################################################################################################################################################
    # test_pendingメソッド
    # 停止指示が一度も通らない場合もゲーム単独で停止の印を消さない。
    ##################################################################################################################################################
    def test_pending(self):
        from security import node_guard_control as control
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            state = Path(folder) / '.local/state/linux-setup'
            state.mkdir(parents=True)
            stack.enter_context(patch.object(Path, 'home', return_value=Path(folder)))
            stack.enter_context(patch.dict(sys.modules, fcntl=Mock(LOCK_EX=2, LOCK_NB=4)))
            for name in ('authority', 'verify_service', 'node_command'):
                stack.enter_context(patch.object(control, name))
            stack.enter_context(patch('maintenance.recovery_guest.displaced', return_value=False))
            stack.enter_context(patch('core.operations_runtime.Remote'))
            publication.request_stop(state)
            control.retry({}, state)
            self.assertFalse((state / 'cloudflare-close.json').exists())
            self.assertTrue(control.stopping(state))
            with self.assertRaisesRegex(SetupError, 'unpublish'):
                publication.publish({}, state)
            stack.enter_context(patch.object(sys, 'argv', ['publication.py', 'unpublish']))
            stack.enter_context(patch.object(publication, 'load_settings', return_value={}))
            for name in ('require_controller', 'configure_diagnostics', 'verify_cluster', 'kubectl', 'close_tunnel', 'notify_failure'):
                stack.enter_context(patch.object(publication, name))
            stack.enter_context(patch('orchestrate.recover_generated'))
            stack.enter_context(patch('confirmation.run.confirmation_automatic.after'))
            with patch.object(publication, 'save_closure', side_effect=OSError()), self.assertRaises(OSError):
                publication.main()
            self.assertTrue(control.stopping(state))
            with patch.object(publication, 'save_closure'):
                publication.main()
            self.assertFalse(control.stopping(state))


if __name__ == '__main__':
    unittest.main()
