######################################################################################################################################################
# ファイル   : test_confirmation_results.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開CSVとブランチの固定、再試行と破損の境界を確認する。"""
import csv
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.run import confirmation_results as results
from confirmation.run.confirmation_suite import catalog


######################################################################################################################################################
# ResultTestsクラス
# 確認結果のCSVと公開先の制約を検査する。
######################################################################################################################################################
class ResultTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_csv_all_items_and_quote_roundtripメソッド
    # 全項目と引用符をCSVに書き、読み戻した内容を照合する。
    ##################################################################################################################################################
    def test_csv_all_items_and_quote_roundtrip(self):
        items = catalog()
        row = dict(id=items[0]['id'], result='NG', at='2026-12-29T00:00:00Z', commit='a' * 40)
        raw = results.csv_bytes([row], items)
        parsed = list(csv.reader(io.StringIO(raw.decode())))
        self.assertEqual(len(items) + 1, len(parsed))
        self.assertEqual('最終試験日時（日本時間）', parsed[0][4])
        self.assertEqual('2026/12/29 09:00', parsed[1][4])
        self.assertTrue(all(len(v) == 6 for v in parsed))
        self.assertNotIn(b'\r', raw)
        self.assertLess(len(raw), results.LIMIT)
        with patch.object(results, 'LIMIT', 32), self.assertRaises(Exception):
            results.csv_bytes([row], items)
        self.assertEqual('未実施', parsed[2][3])
        self.assertEqual('', parsed[2][4])
        self.assertEqual(row['commit'], parsed[1][5])
        changed = dict(items[0], requirement='カンマ, と "引用" を扱うこと')
        self.assertEqual(changed['requirement'], list(csv.reader(io.StringIO(results.csv_bytes([], [changed]).decode())))[1][2])

    ##################################################################################################################################################
    # test_rejects_extra_fields_formula_and_bad_identityメソッド
    # 余分な列、数式、不正な識別情報を拒否することを確認する。
    ##################################################################################################################################################
    def test_rejects_extra_fields_formula_and_bad_identity(self):
        items = catalog()
        good = dict(id=items[0]['id'], result='NG', at='2026-12-29T00:00:00Z', commit='a' * 40)
        for row in (dict(good, error='private'), dict(good, id='other'), dict(good, result='arbitrary'), dict(good, at='bad'), dict(good, commit='main')):
            with self.assertRaises(Exception):
                results.csv_bytes([row], items)
        with self.assertRaises(Exception):
            results.csv_bytes([good, good], items)
        for text in ('=cmd()', '+1', '-1', '@x', 'line\nbreak'):
            with self.assertRaises(Exception):
                results.csv_bytes([], [dict(items[0], requirement=text)])

    ##################################################################################################################################################
    # test_new_branch_has_no_main_parent_or_other_fileメソッド
    # 新しい結果ブランチにmainの親や他のファイルがないことを確認する。
    ##################################################################################################################################################
    def test_new_branch_has_no_main_parent_or_other_file(self):
        calls = []

        ##############################################################################################################################################
        # api 関数
        # 結果ブランチを新設するAPIの応答を模擬する。
        ##############################################################################################################################################
        def api(method, path, data=None, optional=False):
            calls.append((method, path, data))
            if optional:
                return None
            return {'sha': 'a' * 40}
        results.publish([], catalog(), api)
        commit = next(data for _, path, data in calls if path == '/git/commits')
        self.assertEqual([], commit['parents'])
        self.assertEqual('chore: 確認試験の結果を更新', commit['message'])
        tree = next(data for _, path, data in calls if path == '/git/trees')
        self.assertEqual(['confirmation-test-result.csv'], [v['path'] for v in tree['tree']])
        self.assertEqual('refs/heads/test-result', calls[-1][2]['ref'])

    ##################################################################################################################################################
    # test_existing_branch_preserves_history_and_refuses_foreign_treeメソッド
    # 既存の履歴を保ち、別のファイルを含むツリーを拒否することを確認する。
    ##################################################################################################################################################
    def test_existing_branch_preserves_history_and_refuses_foreign_tree(self):
        calls = []

        ##############################################################################################################################################
        # api 関数
        # 既存ブランチの履歴とツリーの応答を模擬する。
        ##############################################################################################################################################
        def api(method, path, data=None, optional=False):
            calls.append((method, path, data))
            if optional:
                return {'object': {'sha': 'b' * 40}}
            if method == 'GET' and '/commits/' in path:
                return {'tree': {'sha': 'c' * 40}}
            if method == 'GET':
                return {'tree': [{'path': 'confirmation-test-result.csv', 'type': 'blob'}]}
            return {'sha': 'a' * 40}
        results.publish([], catalog(), api)
        self.assertEqual({'sha': 'a' * 40, 'force': False}, calls[-1][2])
        self.assertEqual(['b' * 40], next(d for m, p, d in calls if p == '/git/commits')['parents'])
        bad = Mock(side_effect=[{'object': {'sha': 'b' * 40}}, {'tree': {'sha': 'c' * 40}}, {'tree': [{'path': 'README.md', 'type': 'blob'}]}])
        with self.assertRaises(Exception):
            results.publish([], catalog(), bad)
        self.assertEqual(3, bad.call_count)

    ##################################################################################################################################################
    # test_japan_time_rollover_preserves_inputメソッド
    # 年月日の繰越と分表示を確認し、保存済みのUTCと未実施を変えない。
    ##################################################################################################################################################
    def test_japan_time_rollover_preserves_input(self):
        item = catalog()[0]
        for source, expected in (
            ('2026-12-31T15:00:59Z', '2027/01/01 00:00'),
            ('2027-01-01T01:00:00Z', '2027/01/01 10:00'),
            ('2028-02-29T23:59:59Z', '2028/03/01 08:59')
        ):
            for state in ('OK', 'NG', '未確認', '対象なし'):
                row = dict(id=item['id'], result=state, at=source, commit='a' * 40)
                saved = dict(row)
                parsed = list(csv.reader(io.StringIO(results.csv_bytes([row], [item]).decode())))
                self.assertEqual(expected, parsed[1][4])
                self.assertEqual(saved, row)
        row = dict(id=item['id'], result='未実施', at='', commit='')
        self.assertEqual('', list(csv.reader(io.StringIO(results.csv_bytes([row], [item]).decode())))[1][4])
