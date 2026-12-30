######################################################################################################################################################
# ファイル   : test_confirmation_archive.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""作り直し前後で、別の資材や手入力の結果を引き継がない。"""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.recovery import confirmation_archive as archive


######################################################################################################################################################
# ArchiveTestsクラス
# 機器への転送をせず、結果の選別と資材照合を確かめる。
######################################################################################################################################################
class ArchiveTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_only_matching_before_results_restoredメソッド
    # 新しい環境の設定値が違っても、処理と固定版の一致を要求する。
    ##################################################################################################################################################
    def test_only_matching_before_results_restored(self):
        items = [{'id': 'O02-01', 'phase': '作り直し前'}, {'id': 'S01-01', 'phase': '作り直し後'}]
        identity = {'code': 'fixed', 'catalog': 'same', 'settings_sha256': 'old'}
        record = {'schema': 1, 'identity': identity, 'cleanup': True, 'items': {'O02-01': {'status': 'OK', 'phase': '作り直し前'}, 'S01-01': {'status': 'OK', 'phase': '作り直し後'}}}
        saved = archive.archive(record, identity, items)
        self.assertEqual(set(saved['items']), {'O02-01'})
        current = dict(identity, settings_sha256='new')
        self.assertEqual(archive.restore(saved, current, items), saved['items'])
        for field in ('code', 'catalog'):
            with self.assertRaises(archive.SetupError):
                archive.restore(saved, dict(current, **{field: 'changed'}), items)
        for status in ('PASS', True, ''):
            bad = copy.deepcopy(saved)
            bad['items']['O02-01']['status'] = status
            with self.assertRaises(archive.SetupError):
                archive.restore(bad, current, items)

    ##################################################################################################################################################
    # test_pending_cleanup_and_wrong_phase_block_archiveメソッド
    # 後片付け未完了と、別時期の合格を持ち越さない。
    ##################################################################################################################################################
    def test_pending_cleanup_and_wrong_phase_block_archive(self):
        items = [{'id': 'O02-01', 'phase': '作り直し前'}]
        identity = {'code': 'fixed', 'catalog': 'same'}
        record = {'schema': 1, 'identity': identity, 'cleanup': False, 'items': {'O02-01': {'status': 'OK', 'phase': '作り直し前'}}}
        with self.assertRaises(archive.SetupError):
            archive.archive(record, identity, items)
        record['cleanup'] = True
        record['items']['O02-01']['phase'] = '画面とゲーム'
        with self.assertRaises(archive.SetupError):
            archive.archive(record, identity, items)


if __name__ == '__main__':
    unittest.main()
