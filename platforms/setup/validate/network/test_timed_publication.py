######################################################################################################################################################
# ファイル   : test_timed_publication.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import contextlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import apps
from network import publication_guard as guard
from security import node_guard
from network import timed_publication as timed
from security.ssh_keys import SetupError


######################################################################################################################################################
# TimedPublicationTestsクラス
# 制御機停止・再起動・検証失敗でも通信遮断を先に行うことを確かめる。
######################################################################################################################################################
class TimedPublicationTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_deadline_and_boot_close_before_verificationメソッド
    # 期限前は変更せず、期限到来とworker再起動では即時に通信を止める。
    ##################################################################################################################################################
    def test_deadline_and_boot_close_before_verification(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(guard, 'FOLDER', Path(folder)))
            stack.enter_context(patch.object(guard, 'load', return_value={'deadline': 100}))
            now = stack.enter_context(patch.object(guard.time, 'time', return_value=99))
            calls = []
            stack.enter_context(patch.object(guard, 'block', side_effect=lambda record: calls.append('block')))
            stack.enter_context(patch.object(guard, 'verify_block', side_effect=lambda: calls.append('verify')))
            guard.tick()
            self.assertEqual(calls, [])
            guard.tick(boot=True)
            self.assertEqual(calls, ['block', 'verify'])
            calls.clear()
            now.return_value = 100
            guard.tick()
            self.assertEqual(calls, ['block', 'verify'])

    ##################################################################################################################################################
    # test_verification_failures_keep_block_and_notifyメソッド
    # 閉鎖の確認失敗を通知し、通信遮断の解除を行わない。
    ##################################################################################################################################################
    def test_verification_failures_keep_block_and_notify(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(guard, 'FOLDER', Path(folder)))
            stack.enter_context(patch.object(guard, 'load', return_value={'deadline': 0}))
            blocked = stack.enter_context(patch.object(guard, 'block'))
            stack.enter_context(patch.object(guard, 'verify_block', side_effect=RuntimeError('expired')))
            notify = stack.enter_context(patch.object(guard, 'notify'))
            with self.assertRaises(RuntimeError):
                guard.tick()
            blocked.assert_called_once()
            notify.assert_called_once()
            self.assertTrue((Path(folder) / 'closure-failed').exists())

    ##################################################################################################################################################
    # test_two_workers_required_and_invalid_minutes_rejectedメソッド
    # 片方のworkerを準備できなければ公開予約を成功扱いにしない。
    ##################################################################################################################################################
    def test_two_workers_required_and_invalid_minutes_rejected(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            state = Path(folder)
            for minutes in (0, 61, -1, True):
                with self.assertRaises(SetupError):
                    timed.arm({}, state, minutes)
            stack.enter_context(patch.object(apps, 'resource', return_value={'metadata': {'uid': 'fixture'}, 'items': []}))
            stack.enter_context(patch.object(timed, 'netfilter_compatible'))
            remote = Mock()
            remote.run.side_effect = [None, SetupError('worker unavailable')]
            stack.enter_context(patch.object(timed, 'Remote', return_value=remote))
            stack.enter_context(patch.object(timed, 'prepare_script', return_value='fixture'))
            with self.assertRaises(SetupError):
                timed.arm({}, state, 15)
            self.assertEqual([call.args[0] for call in remote.run.call_args_list], list(timed.WORKERS))
            self.assertTrue((state / 'publication-test.json').exists())

    ##################################################################################################################################################
    # test_timer_and_filter_cannot_omit_a_public_pathメソッド
    # IPv4/IPv6、既存接続、再起動、閉鎖再試行の条件を固定する。
    ##################################################################################################################################################
    def test_timer_and_filter_cannot_omit_a_public_path(self):
        from validate.security.test_node_guard import config
        with patch.object(node_guard, 'gateway_mac', return_value='02:00:00:00:00:01'):
            source = node_guard.rules(config(), 1000)
        with patch.object(Path, 'read_text', return_value=source):
            rules = guard.rules()
        for expr in ('set game_open', 'chain game_before', 'chain game_after', 'chain game_reply', 'ether saddr', 'udp dport 19132'):
            self.assertIn(expr, rules)
        self.assertNotIn('chain output {', rules)
        with patch.object(Path, 'read_text', return_value=source.replace('set game_open', 'set other')), self.assertRaises(RuntimeError):
            guard.rules()
        self.assertIn('table inet ', rules)
        self.assertIn('hook prerouting priority -310', rules)
        self.assertIn('hook output priority -310', rules)
        for expression in ('tcp dport 7844 drop', 'udp dport 7844 drop'):
            self.assertEqual(rules.count(expression), 2)
            self.assertNotEqual(rules.replace(expression, ''), rules)
        self.assertNotIn('ct state established accept', rules)
        with patch.object(guard, 'run', side_effect=RuntimeError('stop')) as run, patch.object(guard, 'block_reserved') as tunnel, self.assertRaises(RuntimeError):
            guard.block({})
        tunnel.assert_called_once_with({})
        run.assert_called_once_with(['nft', 'flush', 'set', 'inet', 'linux_node_guard', 'game_open'])
        script = timed.prepare_script({'features': {'discord': False}}, {'deadline': 1800000000})
        self.assertIn('nft -c -f /var/lib/linux-publication-test/block.nft', script)
        self.assertNotIn('credentials.json', script)
        self.assertNotIn('pip install', script)
        units = timed.units(1800000000)
        self.assertIn('Persistent=true', units['linux-publication-test.timer'])
        self.assertIn('OnUnitInactiveSec=30s', units['linux-publication-test.timer'])
        self.assertIn('Before=kubelet.service', units['linux-publication-test-boot.service'])

    ##################################################################################################################################################
    # test_retry_notificationメソッド
    # 遮断失敗の通知が届かなければ復旧後も送り直す。
    ##################################################################################################################################################
    def test_retry_notification(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(guard, 'FOLDER', Path(folder)))
            stack.enter_context(patch.object(guard, 'load', return_value={'deadline': 0}))
            stack.enter_context(patch.object(guard, 'block'))
            stack.enter_context(patch.object(guard, 'verify_block', side_effect=[RuntimeError(), RuntimeError(), None, RuntimeError()]))
            notice = stack.enter_context(patch.object(guard, 'notify', side_effect=[OSError(), OSError(), True]))
            for index in range(4):
                with contextlib.nullcontext() if index == 2 else self.assertRaises((OSError, RuntimeError)):
                    guard.tick()
                self.assertEqual(notice.call_count, min(index + 1, 3))
                self.assertTrue((Path(folder) / 'closure-failed').exists())

    ##################################################################################################################################################
    # test_finish_noticeメソッド
    # 管理側で未達を引き受け、通知が成功してから保護を回収する。
    ##################################################################################################################################################
    def test_finish_notice(self):
        import json
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            state = Path(folder)
            marker = state / 'publication-test.json'
            marker.write_text(json.dumps(dict(run='a' * 32, cluster_uid='fixture')))
            stack.enter_context(patch.object(apps, 'resource', return_value={'metadata': {'uid': 'fixture'}}))
            stack.enter_context(patch.object(timed, 'privileged'))
            remote = stack.enter_context(patch.object(timed, 'Remote')).return_value
            remote.run.return_value.stdout = b'99'
            notice = stack.enter_context(patch('maintenance.health_operations.security_notify', side_effect=[OSError(), None, None]))
            with self.assertRaises(OSError):
                timed.finish({}, state)
            self.assertTrue(marker.exists())
            self.assertEqual(remote.run.call_count, 1)
            self.assertTrue(remote.run.call_args.kwargs['read_only'])
            timed.finish({}, state)
            self.assertFalse(marker.exists())
            self.assertEqual(notice.call_count, 3)
            self.assertIn('pending.unlink()', remote.run.call_args.args[1])
            self.assertNotIn('guard.py boot', remote.run.call_args.args[1])


if __name__ == '__main__':
    unittest.main()
