######################################################################################################################################################
# ファイル   : test_recovery_wait.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""起動待ちと解体前の認証を、接続せずに検査する。"""
import contextlib
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from maintenance import health_operations as health
from teardown import teardown
from security.ssh_keys import SetupError


######################################################################################################################################################
# RecoveryWaitTestsクラス
# 回復の遅れと上限、古い設定での削除開始を区別する。
######################################################################################################################################################
class RecoveryWaitTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_late_successメソッド
    # 最初の異常から復帰すれば再試行して成功する。
    ##################################################################################################################################################
    def test_late_success(self):
        with patch.object(health, 'check', side_effect=[SetupError('app starting'), None]) as check, patch.object(health.time, 'monotonic', side_effect=[0, 1]), patch.object(health.time, 'sleep') as sleep, contextlib.redirect_stdout(io.StringIO()) as output:
            health.wait_healthy({}, Path('.'))
        self.assertEqual(check.call_count, 2)
        sleep.assert_called_once_with(15)
        self.assertIn('app starting', output.getvalue())

    ##################################################################################################################################################
    # test_timeout_preserves_last_failureメソッド
    # 900秒の上限で止まり、最後の異常を示す。
    ##################################################################################################################################################
    def test_timeout_preserves_last_failure(self):
        with patch.object(health, 'check', side_effect=[SetupError('first'), SetupError('last')]) as check, patch.object(health.time, 'monotonic', side_effect=[0, 890, 900]), patch.object(health.time, 'sleep') as sleep, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(SetupError, '最後の確認: last'):
                health.wait_healthy({}, Path('.'))
        self.assertEqual(check.call_count, 2)
        sleep.assert_called_once_with(10)

    ##################################################################################################################################################
    # test_six_current_passwords_requiredメソッド
    # NOPASSWDの成否に頼らず、古いパスワードでは削除に進まない。
    ##################################################################################################################################################
    def test_six_current_passwords_required(self):
        hosts = [dict(name=f'pve-0{i}', user=f'pve-0{i}', password='synthetic-current') for i in range(1, 7)]
        for rejected in (None, 0, 5):
            calls = []

            ##########################################################################################################################################
            # authenticate 関数
            # 指定した1台だけパスワード認証を拒否する。
            ##########################################################################################################################################
            def authenticate(binary, host, known, password, options, command):
                calls.append(host['name'])
                self.assertEqual(password, 'synthetic-current\n')
                self.assertNotIn('synthetic-current', command)
                self.assertIn('su -s /bin/sh -c /usr/bin/true', command)
                self.assertNotIn('sudo -n', command)
                if rejected is not None and len(calls) == rejected + 1:
                    raise SetupError('authentication denied')
            with patch.object(teardown, 'ssh', side_effect=authenticate), patch.object(teardown, 'key_options', return_value=[]):
                if rejected is None:
                    teardown.verify_authentication('ssh', hosts, Path('.'))
                    self.assertEqual(len(calls), 6)
                else:
                    with self.assertRaisesRegex(SetupError, '削除は始めていません'):
                        teardown.verify_authentication('ssh', hosts, Path('.'))
                    self.assertEqual(len(calls), rejected + 1)


if __name__ == '__main__':
    unittest.main()
