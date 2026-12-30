######################################################################################################################################################
# ファイル   : test_confirmation_external.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""外部操作を行わず、公開制限と専用リポジトリの操作範囲を確認する。"""
import json
import base64
from pathlib import Path
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.external import confirmation_external as external
from confirmation.external import confirmation_external_worker as worker
import maintenance.health_operations as health
from validate.confirmation.run.test_confirmation_repository_permissions import access


######################################################################################################################################################
# ExternalTestsクラス
# 宛先と認証を合成値にし、APIは全て模擬する。
######################################################################################################################################################
class ExternalTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_key_expiration_is_required_and_boundedメソッド
    # 期限切れ、期限不足、長すぎる期限と時差なしを拒否する。
    ##################################################################################################################################################
    def test_key_expiration_is_required_and_bounded(self):
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)
        external.validate_access({**access(), 'expires_at': (now + timedelta(hours=2)).isoformat()})
        external.validate_access({**access(), 'expires_at': (now + timedelta(days=3)).isoformat()})
        for delta in (-1, 10, 10081):
            with self.assertRaises(external.SetupError):
                external.validate_access({**access(), 'expires_at': (now + timedelta(minutes=delta)).isoformat()})
        with self.assertRaises(external.SetupError):
            external.validate_access({**access(), 'expires_at': '2027-01-01T00:00:00'})

    ##################################################################################################################################################
    # test_current_publication_argument_contractメソッド
    # 原本と同じ時間指定の宣言を読み、APIや公開処理は実行しない。
    ##################################################################################################################################################
    def test_current_publication_argument_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'publication.py').write_text("parser.add_argument('--test-minutes', type=int, choices=range(1, 61), metavar='1..60')\n")
            with patch.object(external, 'HERE', root / 'tools'), patch.object(external, 'api') as api:
                external.require_timed_entry()
                api.assert_not_called()

    ##################################################################################################################################################
    # test_game_ports_and_cleanupメソッド
    # 三つの転送のどれかが応答しなければ外部試験を停止し、必ず閉じる。
    ##################################################################################################################################################
    def test_game_ports_and_cleanup(self):
        plan = {'web': {}, 'game': '192.0.2.1', 'deadline': worker.time.time()+60, 'open': True, 'full': False, 'run': 'test'}
        for failed in (25565, 19132, 'udp'):
            with patch.object(worker, 'tcp', side_effect=lambda host, port: 'closed' if failed == port else 'open'), patch.object(worker, 'udp_control', return_value=failed != 'udp'):
                answer = worker.run(plan)['checks']
            self.assertEqual(answer['W08-03'], 'NG')
            with patch.object(external, 'require_timed_entry'), patch.object(external, 'validate_access'), patch.object(external, 'preflight'), patch.object(external, 'command') as cmd, patch.object(external, 'hosted_run', return_value=answer):
                with self.assertRaisesRegex(external.SetupError, '転送3件'):
                    external.exercise('synthetic', plan, Path('.'), True)
                self.assertEqual(cmd.call_args.args[0][-1], 'unpublish')
        with patch.object(worker, 'tcp', return_value='closed'), patch.object(worker, 'udp_control', return_value=False), patch.object(worker, 'udp', return_value='unknown'):
            self.assertEqual(worker.run(dict(plan, open=False))['checks']['W09-03'], '未確認')

    ##################################################################################################################################################
    # test_four_network_scans_share_the_same_deadlineメソッド
    # 四経路を並行して調べ、期限を伸ばさずIPv6の片側の失敗を残す。
    ##################################################################################################################################################
    def test_four_network_scans_share_the_same_deadline(self):
        import threading
        barrier = threading.Barrier(4)
        plan = {'web': {}, 'game': '192.0.2.1', 'ipv6': '2001:db8::1', 'private_ports': {}, 'allowed_tcp': [25565, 19132], 'deadline': worker.time.time() + 600, 'open': True, 'run': 'test'}

        ##############################################################################################################################################
        # scan 関数
        # 四経路がそろってから、指定した一経路だけを不合格にする。
        ##############################################################################################################################################
        def scan(value, host, probe, allowed, family):
            self.assertIs(value, plan)
            barrier.wait(timeout=5)
            return 'NG' if family == worker.socket.AF_INET6 and probe is worker.udp else 'OK'
        with patch.object(worker, 'tcp', return_value='open'), patch.object(worker, 'udp_control', return_value=True), patch.object(worker, 'scan', side_effect=scan), patch.object(worker, 'ipv6_control', return_value=True):
            result = worker.run(plan)['checks']
        self.assertEqual(result, {'W08-03': 'OK', 'S03-01': 'OK', 'S03-02': 'OK', 'S03-03': 'NG'})

    ##################################################################################################################################################
    # test_open_failure_not_overwritten_by_closed_successメソッド
    # 閉じた状態の成功で公開時の失敗を上書きしない。
    ##################################################################################################################################################
    def test_open_failure_not_overwritten_by_closed_success(self):
        responses = [{**dict.fromkeys(('S02-12', 'S03-01', 'S03-02', 'S03-03'), 'OK'), 'W07-01': 'NG', 'W08-03': 'OK'}, {'W07-01': 'OK', 'W09-02': 'OK', 'W09-03': 'OK'}, {'W07-01': 'OK', 'W08-03': 'OK'}, {'W09-02': 'OK', 'W09-03': 'OK'}]
        with patch.object(external, 'require_timed_entry'), patch.object(external, 'validate_access'), patch.object(external, 'preflight'), patch.object(external, 'command') as command, patch.object(external, 'hosted_run', side_effect=responses):
            result = external.exercise('synthetic', {'web': {'W07-01': 'https://example.invalid'}}, Path('.'), True)
        self.assertEqual(result['W07-01'], 'NG')
        self.assertEqual(command.call_args.args[0][-1], 'unpublish')

    ##################################################################################################################################################
    # test_every_external_failure_closes_publicationメソッド
    # 公開、検査、閉鎖、再開の途中失敗でも最後に閉じる。
    ##################################################################################################################################################
    def test_every_external_failure_closes_publication(self):
        first = dict.fromkeys(('W08-03', 'S02-12', 'S03-01', 'S03-02', 'S03-03'), 'OK')
        for step in range(5):
            with self.subTest(step=step), patch.object(external, 'require_timed_entry'), patch.object(external, 'validate_access'), patch.object(external, 'preflight'), patch.object(external, 'command', side_effect=[RuntimeError(), None] if step == 0 else None) as command, patch.object(external, 'hosted_run', side_effect=[first.copy(), {'W09-02':'OK','W09-03':'OK'}, {'W08-03':'OK'}][:max(0, step - 1)] + [RuntimeError()]):
                with self.assertRaises((RuntimeError, KeyError)):
                    external.exercise('synthetic', {'web': {}}, Path('.'), True)
                self.assertEqual(command.call_args.args[0][-1], 'unpublish')

    ##################################################################################################################################################
    # test_network_error_and_http_not_found_not_closedメソッド
    # 到達できない経路と別画面の404を閉鎖成功にしない。
    ##################################################################################################################################################
    def test_network_error_and_http_not_found_not_closed(self):
        with patch.object(worker.socket, 'getaddrinfo', side_effect=worker.socket.gaierror()):
            self.assertEqual(worker.tcp('example.invalid', 22), 'unknown')
        for error in (TimeoutError(), urllib.error.HTTPError('https://example.invalid', 404, 'missing', {}, None)):
            with patch.object(worker.urllib.request, 'build_opener') as opener:
                opener.return_value.open.side_effect = error
                self.assertEqual(worker.http('https://example.invalid'), 'unknown')

    ##################################################################################################################################################
    # test_expired_scan_never_calls_socketメソッド
    # 期限を過ぎた走査は接続せず未確認で終わる。
    ##################################################################################################################################################
    def test_expired_scan_never_calls_socket(self):
        with patch.object(worker, 'tcp') as tcp:
            result = worker.scan({'deadline': 0}, 'example.invalid', worker.tcp, range(1, 65535))
        tcp.assert_not_called()
        self.assertEqual(result, '未確認')

    ##################################################################################################################################################
    # test_missing_timed_entry_stops_before_apiメソッド
    # 時間指定の入口がなければ何も公開しない。
    ##################################################################################################################################################
    def test_missing_timed_entry_stops_before_api(self):
        with patch.object(external, 'require_timed_entry', side_effect=external.SetupError('missing timed entry')), patch.object(external, 'api') as api, patch.object(external, 'command') as command:
            with self.assertRaises(external.SetupError):
                external.exercise('synthetic', {}, Path('.'), True)
        api.assert_not_called()
        command.assert_not_called()

    ##################################################################################################################################################
    # test_unknown_udp_is_not_passメソッド
    # UDP無応答を遮断成功と扱わない。
    ##################################################################################################################################################
    def test_unknown_udp_is_not_pass(self):
        with patch.object(worker.socket, 'socket', side_effect=TimeoutError()):
            self.assertEqual(worker.udp('example.invalid', 12345), 'unknown')

    ##################################################################################################################################################
    # test_stun_control_requires_matching_responseメソッド
    # 別の照会、途中切断、無関係なUDPを到達成功にしない。
    ##################################################################################################################################################
    def test_stun_control_requires_matching_response(self):
        transaction = b'012345678901'
        good = worker.struct.pack('>HHI', 0x0111, 0, 0x2112A442) + transaction
        for response, expected in [(good, True), (good[:-1], False), (good[:-1] + b'x', False), (b'test', False)]:
            with patch.object(worker.secrets, 'token_bytes', return_value=transaction), patch.object(worker.socket, 'socket') as socket:
                socket.return_value.__enter__.return_value.recv.return_value = response
                self.assertEqual(worker.udp_control('example.invalid'), expected)

    ##################################################################################################################################################
    # test_workflow_contains_no_targetsメソッド
    # 宛先をworkflowに埋め込まず、専用secretでだけ渡す。
    ##################################################################################################################################################
    def test_workflow_contains_no_targets(self):
        source = external.workflow()
        self.assertIn('secrets.TEST_TARGETS', source)
        self.assertIn('ubuntu-24.04', source)
        self.assertNotIn('self-hosted', source)
        self.assertNotIn('uses:', source)

    ##################################################################################################################################################
    # test_no_reopen_on_unsafe_or_missingメソッド
    # 否定試験と遮断のどちらが欠けても再開承認を求めない。
    ##################################################################################################################################################
    def test_no_reopen_on_unsafe_or_missing(self):
        plan = {'web': {}, 'private_ports': {'S02-09': 8006}}
        opened = dict.fromkeys(('W08-03', 'S02-09', 'S02-12', 'S03-01', 'S03-02', 'S03-03'), 'OK')
        closed = dict.fromkeys(('W09-02', 'W09-03'), 'OK')
        for number in (opened.keys() - {'W08-03'}) | closed.keys():
            for failure in ('NG', '未確認', None):
                first, last = opened.copy(), closed.copy()
                row = last if number in closed else first
                if failure:
                    row[number] = failure
                else:
                    row.pop(number)
                with self.subTest(number=number, failure=failure), patch.object(external, 'require_timed_entry'), patch.object(external, 'validate_access'), patch.object(external, 'preflight'), patch.object(external, 'command') as cmd, patch.object(external, 'hosted_run', side_effect=[first, last]), patch.object(external, 'emergency') as emergency, patch('builtins.print') as prompts:
                    result = external.exercise('fixture', plan, Path('.'), True)
                    self.assertEqual(2, cmd.call_count)
                    self.assertEqual('unpublish', cmd.call_args.args[0][-1])
                    self.assertEqual(1, prompts.call_count)
                    self.assertNotEqual('OK', result['W09-01'])
                    self.assertEqual(number in closed and failure == 'NG', emergency.called)

    ##################################################################################################################################################
    # test_emergency_stopメソッド
    # 通常閉鎖と片方の緊急遮断に失敗しても残る遮断と通知を試みる。
    ##################################################################################################################################################
    def test_emergency_stop(self):
        self.enterContext(patch.dict(sys.modules, fcntl=unittest.mock.Mock(LOCK_EX=2, LOCK_NB=4)))

        ##############################################################################################################################################
        # guard_run 関数
        # 並行した実行の順番にかかわらず、片方だけ失敗させる。
        ##############################################################################################################################################
        def guard_run(name, *args, **kwargs):
            if name == 'ubuntu-201':
                raise OSError()

        with tempfile.TemporaryDirectory() as directory, patch.object(external, 'command', side_effect=OSError()) as action, patch('core.operations_runtime.Remote.run', side_effect=guard_run) as guard, patch('core.operations_runtime.Remote.__init__', return_value=None), patch('network.publication.game_access') as game, patch('network.publication.close_tunnel') as tunnel, patch('maintenance.health_operations.security_notify') as notice:
            with patch('network.publication.tunnel_owner') as owner, patch('network.publication.kubectl', side_effect=[TimeoutError(), None]) as scale, self.assertRaises(OSError):
                external.stop_publication({}, Path(directory))
            self.assertEqual(owner.call_count, 2)
            self.assertEqual(scale.call_count, 2)
            self.assertEqual(action.call_args.kwargs['timeout'], 390)
            self.assertTrue((Path(directory) / 'game-stopping').is_file())
            self.assertEqual(2, guard.call_count)
            self.assertCountEqual([call.args[0] for call in guard.call_args_list], ['ubuntu-201', 'ubuntu-301'])
            game.assert_called_once_with({}, 'close')
            tunnel.assert_called_once()
            notice.assert_called_once()
            self.assertIn('ubuntu-201', notice.call_args.args[-1])
            self.assertEqual(action.call_args.kwargs['env']['LINUX_EXTERNAL_STOP'], '1')
            action.side_effect = TimeoutError()
            with patch.object(external, 'emergency') as retry, self.assertRaises(TimeoutError):
                external.stop_publication({}, Path(directory))
            retry.assert_called_once_with({}, Path(directory))

    ##################################################################################################################################################
    # test_stop_before_ipv6メソッド
    # 転送外到達や禁止経路の増加が分かった時点で後続照会を打ち切る。
    ##################################################################################################################################################
    def test_stop_before_ipv6(self):
        for initial in ('OK', 'NG'):
            data = {'S02-09': initial, 'S03-02': 'OK', 'S03-03': '未確認'}
            with patch.object(external, 'hosted_run', return_value=data), patch.object(external, 'counter_sample', side_effect=[{'a': (1, 1)}, {'a': (1, 2)}]), patch.object(external, 'no_public_ipv6') as later:
                result = external.measured_run({}, {}, {'open': True}, Path('.'))
                self.assertEqual('NG', result['S02-09' if initial == 'NG' else 'S03-02'])
                later.assert_not_called()

    ##################################################################################################################################################
    # test_closed_proofメソッド
    # 最後の閉鎖で3台の実効規則と外部確認を同じ公開番号へ結び付ける。
    ##################################################################################################################################################
    def test_closed_proof(self):
        self.check_closed(True)

    ##################################################################################################################################################
    # test_closed_without_musicメソッド
    # 音楽共有が無効の時だけ、公開する3画面で外部の確認を終える。
    ##################################################################################################################################################
    def test_closed_without_music(self):
        self.check_closed(False)

    ##################################################################################################################################################
    # check_closedメソッド
    # 公開時と閉鎖後の対象が音楽共有の設定と一致することを確認する。
    ##################################################################################################################################################
    def check_closed(self, music):
        settings = dict(features=dict(smb=music))
        from confirmation.run import confirmation_records as records
        from network import publication
        from unittest.mock import Mock
        import time
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        state = home / '.local/state/linux-setup'
        state.mkdir(parents=True)
        (state / 'cluster-uid').write_text('uid')
        from network.homepage_public import MANAGEMENT
        names = ('homepage', 'bluemap1', 'bluemap2', 'navidrome')
        hosts = {key: key + '.invalid' for key in (*names, *MANAGEMENT)}
        urls = {'W07-0' + str(i): 'https://' + hosts[k] + ('/app/' if i == 4 else '/') for i, k in enumerate(names, 1)}
        ports = {f'S02-{i:02}': port for i, port in enumerate((443, 9093, 80, 9090, 80, None, 25575, 25575, 8006, 22, 3306), 1) if port}
        plan = dict(web=urls, private_ports=ports, allowed_tcp=[25565, 19132], game='192.0.2.1', forwarded=['tcp/19132', 'tcp/25565', 'udp/19132'])
        with patch.object(external, 'public_hostnames', return_value=hosts), patch('ipaddress.IPv4Address', return_value=Mock(is_global=True)):
            external.validate_plan(plan, settings)
        self.assertEqual(4 if music else 3, len(plan['web']))
        web = dict.fromkeys(plan['web'], 'OK')
        opened = dict.fromkeys(('W08-03', 'S02-12', 'S03-01', 'S03-02', 'S03-03'), 'OK')
        opened.update(dict.fromkeys(ports, 'OK'))
        closed = {'W09-02': 'OK', 'W09-03': 'OK'}
        for name in ('require_timed_entry', 'validate_access', 'preflight'):
            self.enterContext(patch.object(external, name))
        first = dict(run='first', deadline=time.time()+850)
        last = dict(run='last', deadline=time.time()+500)
        self.enterContext(patch.object(external, 'effective_timer', side_effect=[first, last]))
        self.enterContext(patch.object(external, 'hosted_run', side_effect=[dict(web, **opened), dict(web, **closed), dict(web, **opened), dict(web, **closed)]))
        self.enterContext(patch.object(publication, 'game_access'))
        self.enterContext(patch.object(publication, 'kubectl'))
        self.enterContext(patch.object(publication, 'close_tunnel'))
        self.enterContext(patch('network.timed_publication.finish'))
        self.enterContext(patch('orchestrate.recover_generated'))
        self.enterContext(patch.object(external, 'stopped', return_value='OK'))
        self.enterContext(patch('confirmation.run.confirmation_collect.game_closed', return_value=True))
        self.enterContext(patch('builtins.print'))
        targets = ('ubuntu-101', 'ubuntu-201', 'ubuntu-301')
        remote = Mock(hosts=dict.fromkeys(targets))
        self.enterContext(patch('core.operations_runtime.Remote', return_value=remote))
        table = [{'set': {'name': 'game_open'}}]
        table.extend(dict(rule=dict(chain='game_' + key, expr=[{'drop': None}])) for key in ('before', 'after', 'reply', 'in', 'out'))
        samples = []
        for counter, count in [('trial-other', 0), ('trial-other', 0), ('trial-denied', 0), ('trial-denied', 1), ('trial-denied', 1), ('trial-denied', 2)]:
            rule = dict(chain='game_in', comment=counter, handle=2, expr=[dict(counter=dict(packets=count))])
            samples.extend([Mock(stdout=json.dumps(dict(nftables=table+[dict(rule=rule)])).encode())] * 3)
        remote.run.side_effect = samples
        timers = iter((first, last))

        ##############################################################################################################################################
        # dispatch 関数
        # 公開番号と通常閉鎖を模擬し、閉鎖の記録は実際の処理で作る。
        ##############################################################################################################################################
        def dispatch(args, **kwargs):
            if args[-1] == 'unpublish':
                publication.close(settings, home)
            else:
                (state / 'publication-test.json').write_text(json.dumps(next(timers)))

        with patch.object(external, 'command', side_effect=dispatch):
            result = external.exercise({}, plan, state, True, settings=settings, controls=dict.fromkeys(['S02-12', *ports], True))
        self.assertEqual('OK', result['W09-01'])
        self.assertEqual(music, 'W07-04' in result)
        self.assertEqual(22 if music else 21, len(result))
        self.assertTrue(records.read(settings, state, 'R09-03'))
        self.assertEqual(18, remote.run.call_count)

    ##################################################################################################################################################
    # test_resend_emergencyメソッド
    # 緊急通知が未達なら次の点検で送り直し、送達後は繰り返さない。
    ##################################################################################################################################################
    def test_resend_emergency(self):
        self.enterContext(patch.dict(sys.modules, fcntl=unittest.mock.Mock(LOCK_EX=2, LOCK_NB=4)))
        with tempfile.TemporaryDirectory() as folder, patch.object(health, 'security_notify', side_effect=[OSError(), OSError(), None]) as sent:
            state = Path(folder)
            path = state / 'confirmation-emergency.json'
            with patch('network.publication.game_access'), patch('network.publication.tunnel_owner'), patch('network.publication.kubectl'), patch('network.publication.close_tunnel', side_effect=TimeoutError()) as tunnel, self.assertRaises(OSError):
                external.emergency({}, state, subject='通常公開')
            tunnel.assert_called_once()
            self.assertTrue(json.loads(path.read_bytes())['pending'])
            with patch.object(health, 'Remote', side_effect=RuntimeError()):
                for expected in (True, False, False):
                    with self.assertRaises(RuntimeError):
                        health.check({}, state)
                    record = json.loads(path.read_bytes())
                    self.assertEqual(record['pending'], expected)
                    self.assertIn('tunnel', record['failures'])
            self.assertEqual(sent.call_count, 3)


if __name__ == '__main__':
    unittest.main()
