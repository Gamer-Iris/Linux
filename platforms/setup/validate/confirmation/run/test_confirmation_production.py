######################################################################################################################################################
# ファイル   : test_confirmation_production.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""本番試験の固定範囲と出力制限を確認する。"""
import io
import json
from pathlib import Path
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.run import confirmation_production as module


######################################################################################################################################################
# ProductionTestsクラス
# 危険項目と任意入力を拒否する。
######################################################################################################################################################
class ProductionTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_workflow_contractメソッド
    # main・手動・guard・排他と固定項目を確認する。
    ##################################################################################################################################################
    def test_workflow_contract(self):
        root = Path(__file__).resolve().parents[5]
        raw = ((Path(__file__).resolve().parents[5] / '.github/workflows/confirmation-production.yml')).read_text(encoding='utf-8')
        self.assertIn('confirmation_badge.py', raw)
        for text in ('confirmation_production.py', 'self-hosted', 'pull_request:', 'push:', 'upload-artifact', 'secrets.'):
            self.assertNotIn(text, raw)
        script = (root / 'platforms/setup/setup.sh').read_text(encoding='utf-8')
        self.assertIn('confirmation-weekly', script)
        self.assertIn('confirmation_production.py', script)
        from confirmation.run.confirmation_suite import catalog
        items = catalog()
        self.assertEqual(set(module.PRODUCTION), {i['id'] for i in items if i['execution_class'] == '自動（毎週）'})
        self.assertEqual(342, len(items))
        self.assertIn('N05-05', module.PRODUCTION)
        weekly = {item['id']: item for item in items if item['id'] in module.PRODUCTION}
        self.assertTrue(all('linux-confirmation.timer' in item['execution_method'] for item in weekly.values()))
        for word in ('0台', '作業branch'):
            self.assertIn(word, weekly['O14-01']['requirement'])
        self.assertTrue({'S07-01', 'S07-02', 'S07-03'} <= set(module.PRODUCTION))
        self.assertTrue({'S04-05', 'O14-01', 'N04-03'} <= set(module.PRODUCTION))
        self.assertIn('S04-04', module.PRODUCTION)

    ##################################################################################################################################################
    # test_output_and_rejectionメソッド
    # 別branchや入力を拒否し、例外本文を出さない。
    ##################################################################################################################################################
    def test_output_and_rejection(self):
        for event, branch, argv in [('push', 'refs/heads/main', ['tool']), ('workflow_dispatch', 'refs/heads/other', ['tool']), ('workflow_dispatch', 'refs/heads/main', ['tool', 'delete'])]:
            with patch.object(sys, 'argv', argv), patch.dict(module.os.environ, {'GITHUB_EVENT_NAME': event, 'GITHUB_REF': branch}):
                with self.assertRaises(Exception):
                    module.execute()
        for outcome in ({key: 'OK' for key in module.PRODUCTION}, RuntimeError('SYNTHETIC_PRIVATE_ADDRESS')):
            with patch.object(module, 'execute', side_effect=outcome if isinstance(outcome, Exception) else None, return_value=outcome), redirect_stdout(io.StringIO()) as output:
                code = module.main()
            self.assertNotIn('SYNTHETIC_PRIVATE_ADDRESS', output.getvalue())
            self.assertEqual(1 if isinstance(outcome, Exception) else 0, code)


######################################################################################################################################################
# EvidenceTestsクラス
# 保留根拠と通知の実受信を模擬する。
######################################################################################################################################################
class EvidenceTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_review_requires_source_bytes_and_candidateメソッド
    # 根拠なし・別候補・資料相違・取得失敗を拒否する。
    ##################################################################################################################################################
    def test_review_requires_source_bytes_and_candidate(self):
        import hashlib
        from versions import version_sources
        from confirmation.configuration.confirmation_proposals import verify_review
        raw = b'official compatibility evidence with sufficient detail'
        proposal = {'fingerprint': 'candidate', 'components': [{'component': 'client', 'status': 'group-review-required'}]}
        review = {'fingerprint': 'candidate', 'components': {'client': {'url': 'https://docs.papermc.io/compatibility', 'reason': 'compatible pair', 'excerpt': raw.decode(), 'sha256': hashlib.sha256(raw).hexdigest()}}}
        with patch.object(version_sources, 'fetch', return_value=raw):
            verify_review(review, proposal)
            with self.assertRaises(Exception):
                verify_review({}, proposal)
            review['components']['client']['sha256'] = 'wrong'
            with self.assertRaises(Exception):
                verify_review(review, proposal)
        with patch.object(version_sources, 'fetch', side_effect=OSError('private')):
            with self.assertRaises(Exception):
                verify_review(review, proposal)

    ##################################################################################################################################################
    # test_notification_receipt_and_legacyメソッド
    # 既存の戻り値を保ち、同じ通知のIDと本文を再取得する。
    ##################################################################################################################################################
    def test_notification_receipt_and_legacy(self):
        import importlib.util
        from unittest.mock import Mock
        path = (Path(__file__).resolve().parents[5] / 'platforms/appnotice/appNotice.py')
        spec = importlib.util.spec_from_file_location('notice_fixture', path)
        notice = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(notice)
        log = Mock()
        label = notice.failure(ValueError('private-fixture'), log)
        self.assertIn('照会番号', label)
        self.assertIn('ValueError', log.call_args.args[0])
        self.assertNotIn('private-fixture', log.call_args.args[0] + label)
        notice.settingsYaml = {'discord': {'url': 'https://discord.com/api/webhooks/fixture/fixture'}}
        message = '\r\n【プログラム名】\r\nlinux-test\r\n【通知内容】\r\nEND'
        response = Mock(status_code=200)
        response.json.return_value = {'id': '123', 'content': message}
        with patch.object(notice.requests, 'post', return_value=response), patch.object(notice.requests, 'get', return_value=response), redirect_stdout(io.StringIO()) as output:
            self.assertTrue(notice.appNotice().aplNotice('linux-test', 'END', '', receipt=True))
            self.assertEqual('123', json.loads(output.getvalue())['id'])
            response.json.return_value = {'id': '123', 'content': 'different'}
            self.assertFalse(notice.appNotice().aplNotice('linux-test', 'END', '', receipt=True))
            response.status_code = 204
            self.assertTrue(notice.appNotice().aplNotice('linux-test', 'END', ''))

    ##################################################################################################################################################
    # test_dependency_lock_and_size_guardメソッド
    # ファイル単位の改変とAPI上限に近い台帳を拒否する。
    ##################################################################################################################################################
    def test_dependency_lock_and_size_guard(self):
        import tempfile
        from versions import version_catalog
        root = Path(__file__).resolve().parents[5]
        lock = json.loads((root / version_catalog.LOCK).read_text(encoding='utf-8'))
        self.assertLess((root / version_catalog.LOCK).stat().st_size, 900000)
        self.assertEqual(2, len(lock['catalog']['file_locks']))
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            target = folder / version_catalog.LOCK
            target.parent.mkdir(parents=True)
            target.write_text(json.dumps(lock))
            for name in lock['catalog']['file_locks']:
                file = folder / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(b'changed')
            with self.assertRaises(Exception):
                version_catalog.synchronize(folder)
            target.write_text(json.dumps(lock) + ' ' * 900000)
            with self.assertRaises(Exception):
                version_catalog.synchronize(folder)

    ##################################################################################################################################################
    # test_production_reads_and_private_failureメソッド
    # 固定読取り・記録失敗・排他を模擬し、NGを成功にしない。
    ##################################################################################################################################################
    @patch.dict('os.environ', GITHUB_ACTIONS='true')
    def test_production_reads_and_private_failure(self):
        from core import automation_runtime
        from confirmation.run import confirmation_automatic
        import tempfile
        from apps import SETTINGS
        from security.ssh_keys import SetupError
        with patch.object(sys, 'argv', ['tool', 'confirmation-weekly']), patch.object(automation_runtime, 'load_settings') as load:
            with self.assertRaisesRegex(SetupError, '起動条件'):
                module.execute()
            load.assert_not_called()
        for option in ([], ['--scheduled']):
            from maintenance import schedules
            with patch('maintenance.weekly.time.time', return_value=schedules.slots(1806500000)[0]), patch.dict('os.environ', GITHUB_ACTIONS=''), tempfile.TemporaryDirectory() as folder, patch.object(Path, 'home', return_value=Path(folder)), patch.object(sys, 'argv', ['tool', 'confirmation-weekly', *option]), patch.object(automation_runtime, 'load_settings', return_value={}) as load, patch.object(automation_runtime, 'require_controller'), patch('core.operation_lock.acquire'), patch.object(confirmation_automatic, 'history', return_value={'last_weekly': schedules.slots(1806500000)[0]} if not option else {}, side_effect=[{}, {'last_weekly': schedules.slots(1806500000)[0]}, {}] if option else None), patch('maintenance.deferred.completed'), patch.object(confirmation_automatic, 'dispatch_result') as publish, patch.object(confirmation_automatic, 'notice'), patch.object(confirmation_automatic, 'run', return_value={key: 'OK' for key in module.PRODUCTION}) as read:
                state = Path(folder) / '.local/state/linux-setup'
                state.mkdir(parents=True)
                (state / 'operations-ready').touch()
                self.assertTrue(all(v == 'OK' for v in module.execute().values()))
                read.assert_called_once()
                publish.assert_called_once()
                load.assert_called_once_with(SETTINGS)
                read.side_effect = OSError('private')
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(1, module.main())
                self.assertNotIn('private', output.getvalue())
