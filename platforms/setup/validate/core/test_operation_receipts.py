######################################################################################################################################################
# ファイル   : test_operation_receipts.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import ast
import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core import operation_receipts as receipts
from security.ssh_keys import SetupError


######################################################################################################################################################
# ReceiptTestsクラス
# 成功記録、失敗の分離、再実行の識別と、確認試験側との形式一致を調べる。
######################################################################################################################################################
class ReceiptTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_all_kinds_and_interrupted_runsメソッド
    # 未完了を完了にせず、公開鍵の指紋だけを3種類の記録へ保存する。
    ##################################################################################################################################################
    def test_all_kinds_and_interrupted_runs(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            for index, name in enumerate(receipts.HOSTS):
                target = folder / name / 'id_ed25519.pub'
                target.parent.mkdir(parents=True)
                raw = b'\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20' + bytes([index]) * 32
                target.write_text('ssh-ed25519 ' + base64.b64encode(raw).decode(), encoding='utf-8')
            fingerprints = receipts.public_fingerprints(folder)
            payloads = {
                'keys': dict(fingerprints=fingerprints, copies_verified=1, connections_verified=dict.fromkeys(receipts.HOSTS, True), server_private_absent=True),
                'precheck': dict(checks=[dict(id=name, prerequisite=label, status='OK') for name, label in receipts.CHECKS.items()]),
                'teardown': dict(fingerprints=fingerprints, machine_ids={name: str(index) * 64 for index, name in enumerate(receipts.HOSTS[:6])}, cluster_uid='a' * 8 + '-aaaa-aaaa-aaaa-' + 'a' * 12, steps_total=42, steps_completed=42)
            }
            for kind, fields in payloads.items():
                with patch.object(receipts.subprocess, 'run', return_value=types.SimpleNamespace(stdout=b'a' * 40)):
                    path = receipts.start(folder / 'receipts', kind)
                    later = receipts.start(folder / 'receipts', kind)
                self.assertNotEqual(path, later)
                self.assertFalse(json.loads(later.read_text())['complete'])
                self.assertFalse(receipts.finish(path, **dict(fields, secret='synthetic-not-permitted')))
                self.assertFalse(json.loads(path.read_text())['complete'])
                self.assertTrue(receipts.finish(path, **fields))
                value = json.loads(path.read_text(encoding='utf-8'))
                self.assertTrue(value['complete'])
                self.assertNotIn('synthetic-not-permitted', path.read_text())
                source = Path(__file__).resolve().parents[2] / 'confirmation/run/confirmation_receipts.py'
                self.assertTrue(source.is_file())
                if source.is_file():
                    tree = ast.parse(source.read_text(encoding='utf-8'))
                    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in ('exact', 'fingerprint', 'validate', 'precheck')]
                    scope = dict(datetime=datetime, timezone=timezone, re=re, SetupError=SetupError, HOSTS=receipts.HOSTS, CHECKS=receipts.CHECKS)
                    exec(compile(tree, str(source), 'exec'), scope)
                    self.assertEqual(value, scope['validate'](value, kind, value['run']))
                    if kind == 'precheck':
                        self.assertTrue(scope['precheck'](value))

    ##################################################################################################################################################
    # test_record_failure_and_missing_check_do_not_report_successメソッド
    # 記録障害は例外を漏らさず、欠けた前提検査ではcompleteを残さない。
    ##################################################################################################################################################
    def test_record_failure_and_missing_check_do_not_report_success(self):
        with patch.object(receipts.subprocess, 'run', side_effect=OSError('synthetic-hidden')):
            with tempfile.TemporaryDirectory() as temporary:
                self.assertIsNone(receipts.start(Path(temporary), 'keys'))
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(receipts.subprocess, 'run', return_value=types.SimpleNamespace(stdout=b'a' * 40)):
                path = receipts.start(Path(temporary), 'precheck')
            self.assertFalse(receipts.finish(path, checks=[]))
            self.assertFalse(json.loads(path.read_text())['complete'])
            with patch.object(receipts, 'private_write', side_effect=OSError('synthetic-hidden')):
                self.assertFalse(receipts.finish(path, checks=[dict(id=name, prerequisite=label, status='OK') for name, label in receipts.CHECKS.items()]))


if __name__ == '__main__':
    unittest.main()
