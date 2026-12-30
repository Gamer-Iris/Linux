######################################################################################################################################################
# ファイル   : test_confirmation_operational_boundaries.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""言語、定期Pod、変更記録と現在認証だけの判定を模擬する。"""
import json
import hashlib
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0,str(Path(__file__).resolve().parents[3]))
from confirmation.configuration import confirmation_credentials as credentials
from confirmation.run import confirmation_collect as collect
from confirmation.recovery import confirmation_comparison as comparison


######################################################################################################################################################
# ReviewTestsクラス
# 秘密や接続を使わず、指摘された境界条件を確認する。
######################################################################################################################################################
class ReviewTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_sudo_japanese_and_passwordlessメソッド
    # 日本語の環境でもCを指定し、パスワード不要は未確認にする。
    ##################################################################################################################################################
    def test_sudo_japanese_and_passwordless(self):
        remote=Mock()
        remote.base.return_value=['ssh','fixture']

        ##############################################################################################################################################
        # execute 関数
        # 機器は日本語設定だが、明示した言語に従って応答する。
        ##############################################################################################################################################
        def execute(args, **kwargs):
            self.assertIn('LC_ALL=C sudo',args[-1])
            if '-n true' in args[-1]: return SimpleNamespace(returncode=1,stderr=b'password required')
            return SimpleNamespace(returncode=0 if kwargs['input']==b'new\n' else 1,stderr=b'incorrect password')
        with patch.object(credentials.subprocess,'run',side_effect=execute) as run:
            self.assertTrue(credentials.sudo_pair(remote,'pve-04','old','new'))
            self.assertEqual(run.call_count,3)
        with patch.object(credentials.subprocess,'run',return_value=SimpleNamespace(returncode=0)) as run:
            self.assertIsNone(credentials.sudo_pair(remote,'pve-04','old','new'))
            self.assertEqual(run.call_count,1)

    ##################################################################################################################################################
    # test_workload_wait_and_timeoutメソッド
    # 増員中から正常になる場合と、上限・読取り不能を区別する。
    ##################################################################################################################################################
    def test_workload_wait_and_timeout(self):
        row=dict(kind='Deployment',metadata={'generation':2},spec={'replicas':1},status={'observedGeneration':2,'replicas':2,'updatedReplicas':1,'readyReplicas':1})
        pending=SimpleNamespace(stdout=json.dumps({'items':[row]}).encode())
        row['status']['replicas']=1
        ready=SimpleNamespace(stdout=json.dumps({'items':[row]}).encode())
        with patch.object(collect,'kubectl',side_effect=[pending,ready]),patch.object(collect.time,'sleep') as sleep:
            collect.wait_workloads(attempts=2)
            sleep.assert_called_once_with(5)
        with patch.object(collect,'kubectl',return_value=pending),patch.object(collect.time,'sleep'):
            with self.assertRaises(collect.SetupError):collect.wait_workloads(attempts=2)
        with patch.object(collect,'kubectl',side_effect=OSError('fixture')):
            with self.assertRaises(OSError):collect.wait_workloads(attempts=2)

    ##################################################################################################################################################
    # test_job_pods_excludedメソッド
    # Job所有の稼働Podが増減しても常駐Podの比較対象は同じにする。
    ##################################################################################################################################################
    def test_job_pods_excluded(self):
        stable={'metadata':{'namespace':'test'},'status':{'phase':'Running','containerStatuses':[{'name':'test','image':'test','imageID':'digest'}]}}
        job={'metadata':{'ownerReferences':[{'kind':'Job'}]},'status':{'phase':'Running'}}
        with patch.object(collect,'Remote',return_value=Mock(hosts={})),patch.object(collect,'wait_workloads'),patch.object(collect,'kubectl') as kube:
            kube.return_value.stdout=json.dumps({'items':[stable]}).encode()
            before=collect.repository({})['pods']()
            kube.return_value.stdout=json.dumps({'items':[stable,job]}).encode()
            self.assertEqual(before,collect.repository({})['pods']())

    ##################################################################################################################################################
    # test_current_service_auth_does_not_request_temporary_valuesメソッド
    # 共有は現在の認証だけを一回使い、余分な値を求めない。
    ##################################################################################################################################################
    def test_current_service_auth_does_not_request_temporary_values(self):
        settings={'smb':{'username':'fixture','password':'current'}}
        for response in (True,False,None):
            with patch.object(collect,'game_closed',return_value=response) as boundary,patch.object(collect,'smb_auth',return_value=response) as smb:
                actual=collect.service_auth(settings,numbers=['O13-06','O13-08'])
                self.assertEqual(actual,{'O13-06':response,'O13-08':response})
                self.assertEqual(boundary.call_count,1)
                self.assertEqual(smb.call_count,1)

    ##################################################################################################################################################
    # test_changed_targets_requires_current_completionメソッド
    # 完了記録、実ファイル、試験の開始日時を照合し、手入力では選ばない。
    ##################################################################################################################################################
    def test_changed_targets_requires_current_completion(self):
        import apps
        from security import credentials as core
        from core import operations_runtime
        with tempfile.TemporaryDirectory() as folder:
            home=Path(folder);state=home/'.local/state/linux-setup';state.mkdir(parents=True)
            current=home/'current';current.write_bytes(b'current')
            temporary=home/'temporary';temporary.write_bytes(b'temporary')
            receipt=state/'credentials-complete.json';receipt.write_text('{}')
            record={'settings_sha256':hashlib.sha256(b'current').hexdigest(),'before_sha256':hashlib.sha256(b'temporary').hexdigest(),'complete':['resume','distribute','password-pve-04']}
            old=Mock(hosts={name:{'password':'old' if name=='pve-04' else 'same'} for name in ('pve-04','pve-05','pve-06')})
            new=Mock(hosts={name:{'password':'new' if name=='pve-04' else 'same'} for name in ('pve-04','pve-05','pve-06')})
            with patch.object(Path,'home',return_value=home),patch.object(apps,'SETTINGS',current),patch.object(core,'changes',return_value=['password']),patch.object(operations_runtime,'Remote',side_effect=[old,new]),patch.object(comparison,'private_json',side_effect=[record,{'time':'2026-01-01T00:00:00+00:00'}]):
                self.assertEqual(comparison.changed_targets({}, {},state,'fixture',temporary),{'O13-01'})
            record['settings_sha256']='wrong'
            with patch.object(Path,'home',return_value=home),patch.object(apps,'SETTINGS',current),patch.object(comparison,'private_json',side_effect=[record,{'time':'2026-01-01T00:00:00+00:00'}]):
                with self.assertRaises(collect.SetupError):comparison.changed_targets({}, {},state,'fixture',temporary)

    ##################################################################################################################################################
    # test_service_rejection_selected_by_verified_recordメソッド
    # 記録が共有の変更を示す場合だけ一時値も渡し、それ以外では現在値だけを使う。
    ##################################################################################################################################################
    def test_service_rejection_selected_by_verified_record(self):
        for changed in (set(), {'O13-08'}):
            with tempfile.TemporaryDirectory() as folder,patch.object(comparison,'changed_targets',return_value=changed),patch.object(collect,'service_auth',side_effect=lambda settings,temporary,state,numbers:{numbers[0]:True}) as auth:
                state=Path(folder)
                comparison.authentication({}, {'test':'temporary'},state,'test-'+'a'*32)
                call=next(call for call in auth.call_args_list if call.args[-1]==['O13-08'])
                self.assertEqual(call.args[1],{'test':'temporary'} if changed else None)


if __name__=='__main__':
    unittest.main()
