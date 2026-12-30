######################################################################################################################################################
# ファイル   : test_reboot_virtual_machines.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

# [環境設定エリア]
######################################################################################################################################################
import contextlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from maintenance import reboot_virtual_machines as reboot
from security.ssh_keys import SetupError


######################################################################################################################################################
# RebootTestsクラス
# 次のVMへ進む前の復帰検査と、管理VM再起動後の再開を確認する。
######################################################################################################################################################
class RebootTests(unittest.TestCase):
    ##################################################################################################################################################
    # exerciseメソッド
    # 接続先とboot IDを模擬し、実機を再起動せず順序を記録する。
    ##################################################################################################################################################
    def exercise(self, state, failure=False, health_check=None, music=True):
        settings = {} if music else {'features': {'smb': False}}
        source=state/'settings'; source.write_bytes(b'synthetic')
        remote=Mock();remote.hosts={name: {} for name in ('ubuntu-201','ubuntu-301','ubuntu-101')}
        calls=[]; ids={name:'old' for name in remote.hosts}

        ##############################################################################################################################################
        # restart 関数
        # 予約されたVMだけboot IDを変更する。
        ##############################################################################################################################################
        def restart(name, script):
            calls.append(name);ids[name]='new'

        ##############################################################################################################################################
        # healthy 関数
        # 最初の再起動後に健康確認の失敗を注入する。
        ##############################################################################################################################################
        def healthy(settings, directory):
            if failure and calls: raise SetupError('synthetic health failure')
            if health_check is not None: health_check(settings, directory)
        remote.run.side_effect=restart
        with contextlib.ExitStack() as stack:
            for name,value in {
                'SETTINGS':source,'Remote':Mock(return_value=remote), 'resume_service':Mock(),
                'boot_id':lambda connection,name:ids[name], 'wait_boot':Mock(),
                'drain_node':Mock(return_value=True),'kubectl':Mock(),'check':healthy,'wait_healthy':healthy
            }.items():
                stack.enter_context(patch.object(reboot,name,value))
            planned = stack.enter_context(patch('maintenance.control_watch_setup.planned'))
            from confirmation.run import confirmation_readonly
            receiver = stack.enter_context(patch.object(confirmation_readonly, 'receiver', return_value={'node': 'ubuntu-301', 'uid': 'before'}))
            moved = stack.enter_context(patch.object(confirmation_readonly, 'moved', return_value=True))
            if failure:
                with self.assertRaises(SetupError): reboot.reboot({},state)
                self.assertEqual(['ubuntu-201'],calls)
            else:
                self.assertFalse(reboot.reboot(settings,state))
                self.assertEqual(['ubuntu-201','ubuntu-301','ubuntu-101'],calls)
                self.assertTrue(reboot.reboot(settings,state,resume=True))
                self.assertEqual(3,len(calls))
                self.assertEqual([{}, {'finish': True}], [call.kwargs for call in planned.call_args_list])
                saved = json.loads((state/'reboot-vms-complete.json').read_text())
                if music:
                    moved.assert_called_once_with({}, {'node': 'ubuntu-301', 'uid': 'before'})
                    self.assertTrue(saved['hosts']['ubuntu-301']['delivered'])
                else:
                    receiver.assert_not_called()
                    moved.assert_not_called()
                    self.assertFalse(any('delivered' in item for item in saved['hosts'].values()))
                self.assertFalse((state/'reboot-vms-pending.json').exists())

    ##################################################################################################################################################
    # test_sequential_recovery_and_failureメソッド
    # 健康確認を故障させると1台で止まり、成功時だけ全台が完了する。
    ##################################################################################################################################################
    def test_sequential_recovery_and_failure(self):
        for failure in (False,True):
            with tempfile.TemporaryDirectory() as directory:
                self.exercise(Path(directory),failure)
        with tempfile.TemporaryDirectory() as directory:
            self.exercise(Path(directory), music=False)

if __name__ == '__main__':
    unittest.main()
