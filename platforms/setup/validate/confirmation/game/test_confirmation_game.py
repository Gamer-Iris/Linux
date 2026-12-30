######################################################################################################################################################
# ファイル   : test_confirmation_game.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""ゲームの版、隔離の強制と通信例外時の削除を確かめる。"""
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.game import confirmation_isolated as game
from confirmation.game import trial_control as control
from confirmation.game import trial_host as host
from confirmation.game import confirmation_game_status as status


######################################################################################################################################################
# GameTestsクラス
# 本番を変更せず、失敗条件を模擬する。
######################################################################################################################################################
class GameTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_nethernet_http_version_and_transportメソッド
    # HTTPの版とtransportを照合し、既定値や別方式を成功にしない。
    ##################################################################################################################################################
    def test_nethernet_http_version_and_transport(self):
        for value, good in [({'version': '26.70', 'protocol': 2259, 'transportLayer': 2}, True), ({'version': '26.70', 'protocol': 2259, 'transportLayer': 1}, False), ({'version': '26.60', 'protocol': 2259, 'transportLayer': 2}, False), ({}, False)]:
            response = MagicMock()
            response.__enter__.return_value.status = 200
            response.__enter__.return_value.read.return_value = json.dumps(value).encode()
            opener = MagicMock()
            opener.open.return_value = response
            with patch.object(status.urllib.request, 'build_opener', return_value=opener):
                self.assertEqual(status.nethernet_status('example.invalid', 19132, '1.26.70'), good)
            self.assertTrue(opener.open.call_args.args[0].endswith('/v1/join'))

    ##################################################################################################################################################
    # test_varints_and_truncationメソッド
    # 可変長整数と途中切断の境界を確認する。
    ##################################################################################################################################################
    def test_varints_and_truncation(self):
        for value in (0, 127, 128, 777, 1048576):
            stream = io.BytesIO(status.varint(value))
            stream.recv = stream.read
            self.assertEqual(status.read_varint(stream), value)
        stream = io.BytesIO(b'\x80')
        stream.recv = stream.read
        with self.assertRaises(ValueError):
            status.read_varint(stream)

    ##################################################################################################################################################
    # test_phase_and_unverified_lock_stop_before_createメソッド
    # 本番時期と未照合の配布物では試験機を作らない。
    ##################################################################################################################################################
    def test_phase_and_unverified_lock_stop_before_create(self):
        with patch.object(control, 'execute') as execute:
            with self.assertRaises(game.SetupError):
                game.run('画面とゲーム', None, {})
            with patch.object(game, 'client_lock', side_effect=game.SetupError('unverified')):
                with self.assertRaises(game.SetupError):
                    game.run('作り直し前', None, {})
        execute.assert_not_called()

    ##################################################################################################################################################
    # test_failed_create_is_cleanedメソッド
    # 作成応答の欠落でも今回のVMを削除して照合する。
    ##################################################################################################################################################
    def test_failed_create_is_cleaned(self):
        from tempfile import TemporaryDirectory
        import contextlib
        with TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            for name in ('Remote', 'transfer', 'check_rows'):
                stack.enter_context(patch.object(control, name))
            stack.enter_context(patch('confirmation.recovery.confirmation_operations.private_json', side_effect=lambda path: json.loads(path.read_text())))
            stack.enter_context(patch.object(control.shutil, 'disk_usage', return_value=MagicMock(free=15 << 30)))
            stack.enter_context(patch.object(control, 'guard', return_value=contextlib.nullcontext()))
            execute = stack.enter_context(patch.object(control, 'host', side_effect=[{}, {}, RuntimeError('create'), {}]))
            with self.assertRaises(RuntimeError):
                control.execute({'storage': {'rbd_pool': 'test'}}, Path(tmp), lambda *args: ({}, {}), None)
            self.assertEqual([call.args[2] for call in execute.call_args_list], ['check', 'reserve', 'boot', 'cleanup'])
            self.assertEqual(list(Path(tmp).iterdir()), [])

    ##################################################################################################################################################
    # test_exposed_service_rejectedメソッド
    # 外部接続、所有違い、計画外のディスクを拒否する。
    ##################################################################################################################################################
    def test_exposed_service_rejected(self):
        tag = 'game-trial-' + 'a' * 32
        config = {'name': tag, 'description': tag, 'scsi0': 'pool:vm-904-disk-0'}
        host.ownership(config, 'a' * 32, 'pool')
        for change in ({'net0': 'virtio'}, {'onboot': 1}, {'description': 'other'}, {'scsi0': 'pool:vm-101-disk-0'}, {'unused0': 'other'}):
            with self.assertRaises(ValueError):
                host.ownership({**config, **change}, 'a' * 32, 'pool')


if __name__ == '__main__':
    unittest.main()
