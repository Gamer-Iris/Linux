######################################################################################################################################################
# ファイル   : test_health_entry.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Run health-check control flow with command doubles."""
import pathlib
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[4]


######################################################################################################################################################
# HealthEntryTestsクラス
# healthの実行先と失敗の扱いを確認する。
######################################################################################################################################################
class HealthEntryTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_scheduled_lock_timeoutメソッド
    # バックアップが排他を保持し続けたら、定期処理の失敗をDiscordへ送る。
    ##################################################################################################################################################
    def test_scheduled_lock_timeout(self):
        import sys
        import tempfile
        from unittest.mock import Mock, patch
        sys.path.insert(0, str(ROOT / 'platforms/setup'))
        import operations
        from core import operation_lock
        lock = Mock(LOCK_EX=1, LOCK_NB=2)
        lock.flock.side_effect = BlockingIOError
        settings = dict(discord=dict(url='https://discord.com/api/webhooks/fixture'))
        with tempfile.TemporaryDirectory() as temp, patch.dict(sys.modules, fcntl=lock), patch.object(pathlib.Path, 'home', return_value=pathlib.Path(temp)):
            with patch.object(operations, 'require_controller'), patch.object(operations, 'configure_diagnostics'), patch.object(operations, 'load_settings', return_value=settings):
                for action in ('health', 'backup', 'backup-minecraft'):
                    with patch.object(sys, 'argv', ['tool', action, '--scheduled']), patch.object(operation_lock, 'time') as clock, patch('urllib.request.urlopen') as send:
                        send.return_value.__enter__.return_value.status = 204
                        clock.monotonic.side_effect = [0, 21599, 21600]
                        with self.assertRaisesRegex(operations.SetupError, '期限'):
                            operations.main()
                        clock.sleep.assert_called_once_with(1)
                        send.assert_called_once()
                        self.assertIn(('linux-' + action + ' FAILED').encode(), send.call_args.args[0].data)

    ##################################################################################################################################################
    # test_health_entry_dispatches_to_checked_operationsメソッド
    # healthが検査用の設定と状態パスを状態確認処理へ渡すことを確かめる。
    ##################################################################################################################################################
    def test_health_entry_dispatches_to_checked_operations(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import patch
        sys.path.insert(0, str(ROOT / 'platforms/setup'))
        import operations
        from maintenance import health_operations
        with patch.object(health_operations, 'check') as check, patch('security.security_health.check') as security, patch('confirmation.run.confirmation_automatic.watch') as watch:
            operations.dispatch(SimpleNamespace(action='health', scheduled=False), {'fixture': True}, ROOT)
        check.assert_called_once_with({'fixture': True}, ROOT, measurement={})
        security.assert_called_once_with({'fixture': True}, ROOT)
        watch.assert_called_once_with({'fixture': True}, ROOT, None)
        for security_failure in (None, RuntimeError('notification failure')):
            with patch.object(health_operations, 'check', side_effect=RuntimeError('original health failure')), patch('security.security_health.check', side_effect=security_failure) as security, patch('confirmation.run.confirmation_automatic.watch') as watch:
                with self.assertRaisesRegex(RuntimeError, 'original health failure'):
                    operations.dispatch(SimpleNamespace(action='health', scheduled=False), {'fixture': True}, ROOT)
                security.assert_called_once()
                watch.assert_called_once_with({'fixture': True}, ROOT, None)


if __name__ == '__main__':
    unittest.main()
