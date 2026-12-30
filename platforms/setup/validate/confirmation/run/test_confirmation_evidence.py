######################################################################################################################################################
# ファイル   : test_confirmation_evidence.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.run import confirmation_automatic as automatic
from confirmation.run import confirmation_evidence as evidence
from confirmation.run import confirmation_results as results
from confirmation.run import confirmation_scenarios as scenarios
from confirmation.run import confirmation_suite as suite
from confirmation.external import confirmation_external as external
from confirmation.external import confirmation_external_worker as worker
from confirmation.recovery import confirmation_operations as operations


######################################################################################################################################################
# EvidenceTestsクラス
# 観測が足りない場合や拒否時の誤合格を防ぐ。
######################################################################################################################################################
class EvidenceTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_catalogメソッド
    # 全番号が一つの実行区分に属し、未接続は合格しない。
    ##################################################################################################################################################
    def test_catalog(self):
        items = suite.catalog()
        groups = [set(scenarios.SCENARIOS), set(automatic.WEEKLY), set().union(*automatic.POST.values())]
        groups.append({row['id'] for row in items if row['execution_class'] == 'コマンド（理由）'})
        self.assertEqual([99, 97, 79, 67], list(map(len, groups)))
        self.assertEqual(len(items), len(set.union(*groups)))
        self.assertEqual(len(items) + 1, len(results.csv_bytes([], items).splitlines()))
        self.assertEqual(0, sum(bool(row.get('unverifiable')) for row in items))
        self.assertTrue(suite.SCREEN_RECORDS <= groups[-1])
        planned = set().union(*evidence.GROUPS.values())
        self.assertEqual(planned, planned & set.union(*groups))
        self.assertEqual(dict.fromkeys(planned), evidence.observations({}, None, planned))
        self.assertTrue(set(scenarios.RECOVERY) <= scenarios.SCENARIOS.keys())

    ##################################################################################################################################################
    # test_alarmメソッド
    # 送信番号と順番を調べ、復帰記録の欠落を区別する。
    ##################################################################################################################################################
    def test_alarm(self):
        row = {'alarm': {'id': 'a', 'since': 1, 'receipt': '1', 'delivered': 2}}
        self.assertIsNone(evidence.delivery(row, 5))
        row['recovery'] = {'id': 'a', 'receipt': '2', 'recovered': 3, 'delivered': 4}
        self.assertTrue(evidence.delivery(row, 5))
        row['recovery']['id'] = 'b'
        self.assertFalse(evidence.delivery(row, 5))

    ##################################################################################################################################################
    # test_controlメソッド
    # 同じ観測元で直後の対照が失敗したときは無応答を採用しない。
    ##################################################################################################################################################
    def test_control(self):
        plan = dict(web={}, game='fixture.invalid', open=True, deadline=time.time()+900, private_ports={'S02-09': 8006}, allowed_tcp=[25565, 19132], run='mock')
        self.assertFalse(external.forwards(plan))
        plan['forwarded'] = ['tcp/19132', 'tcp/25565', 'udp/19132']
        self.assertTrue(external.forwards(plan))
        self.assertFalse(external.forwards(dict(plan, forwarded=plan['forwarded']+['tcp/22'])))
        for port, last, expected in [('closed', 'open', 'OK'), ('open', 'open', 'NG'), ('closed', 'unknown', '未確認')]:
            with patch.object(worker, 'scan', return_value='OK'), patch.object(worker, 'tcp', side_effect=['open', 'open', port, last]), patch.object(worker, 'udp_control', return_value=True):
                self.assertEqual(expected, worker.run(plan)['checks']['S02-09'])

    ##################################################################################################################################################
    # test_packetsメソッド
    # 閉鎖時の遮断記録と非転送時の到達ゼロを分ける。
    ##################################################################################################################################################
    def test_packets(self):
        for opened, after, expected in [(True, (1, 0), 'OK'), (True, (1, 1), 'NG'), (True, (2, 0), '未確認'), (False, (1, 0), '未確認'), (False, (1, 1), 'OK')]:
            key = 'S03-02' if opened else 'W09-03'
            hosts = ('ubuntu-101', 'ubuntu-201', 'ubuntu-301')
            before = dict.fromkeys(hosts, (1, 0, True))
            current = dict.fromkeys(hosts, (*after, True))
            with patch.object(external, 'counters', side_effect=[before, current]), patch.object(external, 'hosted_run', return_value={key: 'OK'}), patch('confirmation.run.confirmation_collect.game_closed', return_value=True):
                self.assertEqual(expected, external.measured_run({}, {}, {'open': opened}, None)[key])

    ##################################################################################################################################################
    # test_independent_restoreメソッド
    # 一つの復元先の異常や欠測を他の対象の結果で補わない。
    ##################################################################################################################################################
    def test_independent_restore(self):
        item = dict(name='minecraft-proxy-pvc', key='k', namespace='minecraft', content_sha256='a'*64)
        backup = dict(cluster_uid='a', volumes=[item], database={'catalogue': {'db': {'t': 2}}})
        measured = dict(cluster_uid='a', databases={'1': {'name': 'db', 'tables': {'t': 1}}}, vms={'101': 901, '201': 903}, volumes={'k': {'claim': 'check-'+hashlib.sha256(b'k').hexdigest()[:16], 'digest': 'a'*64}})
        self.assertEqual({}, operations.restore_checks(backup, {}))
        self.assertEqual({'B02-01': False, 'B03-01': True, 'B04-01': True, 'B04-02': False}, operations.restore_checks(backup, measured))

    ##################################################################################################################################################
    # test_previous_catalogメソッド
    # 旧項目書の結果はCSVの合格として出さない。
    ##################################################################################################################################################
    def test_previous_catalog(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            old = {'items': {'H04': {'commit': 'a'*40, 'at': 1, 'status': 'OK'}}}
            (state / 'confirmation-automatic.json').write_text(json.dumps(old))
            with patch.object(operations, 'private_json', return_value=old):
                self.assertEqual('未実施', results.latest(state, [{'id': 'H04'}])[0]['result'])

    ##################################################################################################################################################
    # test_trial_budgetメソッド
    # 回収時間が残らない場合は試験VMを起動しない。
    ##################################################################################################################################################
    def test_trial_budget(self):
        with patch.object(time, 'monotonic', return_value=53*60), patch('confirmation.game.confirmation_isolated.run') as run:
            self.assertEqual({}, automatic.measured_trial({}, None, 0))
            run.assert_not_called()

    ##################################################################################################################################################
    # test_mergeメソッド
    # 別クラスタ、異なる版、古い観測、不合格を合格に置き換えない。
    ##################################################################################################################################################
    def test_merge(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / 'confirmation-automatic.json').write_text('{}')
            items = [{'id': 'M11-05', 'phase': '作り直し後', 'execution_class': '自動（毎週）'}]
            source = {'uid': 'cluster', 'settings': 'hash'}
            for case in ('ok', 'uid', 'commit', 'stale', 'failed'):
                row = {'status': 'OK', 'at': 0 if case == 'stale' else time.time(), 'environment': {} if case == 'uid' else source, 'commit': 'old' if case == 'commit' else 'rev'}
                record = {'identity': {'catalog': 'abc', 'settings_sha256': 'hash'}, 'items': {'M11-05': {'status': 'NG' if case == 'failed' else '未確認'}}}
                with patch.object(automatic, 'environment', return_value=source), patch.object(automatic, 'revision', return_value='rev'), patch.object(automatic, 'read', return_value={'catalog': 'abc', 'items': {'M11-05': row}}):
                    suite.merge_observations(state, record, items)
                self.assertEqual(record['items']['M11-05']['status'], 'OK' if case == 'ok' else 'NG' if case == 'failed' else '未確認')

    ##################################################################################################################################################
    # test_contentメソッド
    # 汎用ページや別の地図を予定の公開画面と誤認しない。
    ##################################################################################################################################################
    def test_content(self):
        with patch.object(worker.urllib.request, 'build_opener') as opener:
            reply = opener.return_value.open.return_value.__enter__.return_value
            reply.status = 200
            maps = ['one', 'two', 'three', 'four', 'five', 'six']
            for body, expected in [(json.dumps({'maps': maps}).encode(), 'open'), (b'{"maps":[]}', 'closed'), (b'error', 'closed')]:
                reply.read.return_value = body
                self.assertEqual(expected, worker.content({'maps': {'W07-02': maps}}, 'W07-02', 'https://fixture.invalid/'))
