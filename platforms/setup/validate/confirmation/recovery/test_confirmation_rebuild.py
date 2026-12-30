######################################################################################################################################################
# ファイル   : test_confirmation_rebuild.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""解体と鍵回収の引継ぎを、実接続なしで照合する。"""
import base64
import contextlib
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0,str(Path(__file__).resolve().parents[3]))
from confirmation.recovery import confirmation_rebuild as rebuild
from confirmation.run.confirmation_suite import catalog
from confirmation.recovery.confirmation_archive import archive
from validate.confirmation.run.test_confirmation_receipts import fixture


######################################################################################################################################################
# RebuildTestsクラス
# 正常・差分・読取り失敗・中断・回収後の再実行を確認する。
######################################################################################################################################################
class RebuildTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 架空の記録と一時フォルダを用意し、接続を模擬する。
    ##################################################################################################################################################
    def setUp(self):
        self.stack=contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.folder=Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.object(rebuild,'private_file'))
        self.stack.enter_context(patch('confirmation.recovery.confirmation_operations.private_json',side_effect=lambda p:json.loads(p.read_text(encoding='utf8'))))
        self.stack.enter_context(patch('confirmation.run.confirmation_automatic.revision',return_value='a'*40))
        self.dispatch=self.stack.enter_context(patch('confirmation.run.confirmation_automatic.dispatch_result'))
        self.receipt=fixture('teardown')

    ##################################################################################################################################################
    # test_pc_before_resume_complete_and_cleanupメソッド
    # 最初の記録を保持し、成功時だけ一時内容を除去する。
    ##################################################################################################################################################
    def test_pc_before_resume_complete_and_cleanup(self):
        send=Mock(return_value=b'{"fixture":true}')
        keys=self.folder/'old'
        rebuild.before(self.folder,keys,send)
        rebuild.before(self.folder,keys,send)
        send.assert_called_once()
        receipt=self.folder/'receipt.json'
        receipt.write_text(json.dumps(self.receipt))
        rebuild.completed(self.folder,receipt)
        expected=dict.fromkeys(('O12-04','R02-01','R02-02'),'OK')
        send.return_value=json.dumps(expected).encode()
        with patch.object(rebuild,'old_keys_denied',return_value=True) as denial:
            self.assertEqual(expected,rebuild.after(self.folder,self.folder/'new','ssh',[],send))
            self.assertEqual(expected,rebuild.after(self.folder,self.folder/'new','ssh',[],send))
            denial.assert_called_once()
        saved=json.loads((self.folder/rebuild.MARKER).read_text())
        self.assertNotIn('source',saved)
        self.assertNotIn('keys',saved)
        self.assertTrue(receipt.exists())

    ##################################################################################################################################################
    # test_export_unreadable_and_interrupted_transfer_keep_retry_recordメソッド
    # 失敗を成功とせず、再送まで自分の引継ぎ記録を維持する。
    ##################################################################################################################################################
    def test_export_unreadable_and_interrupted_transfer_keep_retry_record(self):
        with self.assertRaises(OSError):
            rebuild.before(self.folder,self.folder/'old',Mock(side_effect=OSError('fixture')))
        path=self.folder/rebuild.MARKER
        self.assertIsNone(json.loads(path.read_text())['source'])
        receipt=self.folder/'receipt.json';receipt.write_text(json.dumps(self.receipt))
        rebuild.completed(self.folder,receipt)
        original=path.read_bytes()
        with patch.object(rebuild,'old_keys_denied',return_value=True),self.assertRaises(OSError):
            rebuild.after(self.folder,self.folder/'new','ssh',[],Mock(side_effect=OSError('fixture')))
        self.assertEqual(original,path.read_bytes())
        path.write_text('unreadable')
        with self.assertRaises(ValueError):
            rebuild.after(self.folder,self.folder/'new','ssh',[],Mock())
        path.write_bytes(original)
        reply=Mock(return_value=json.dumps(dict.fromkeys(('O12-04','R02-01','R02-02'),'OK')).encode())
        with patch.object(rebuild,'old_keys_denied',return_value=True),patch.object(rebuild,'private_write',side_effect=PermissionError('fixture')),self.assertRaises(PermissionError):
            rebuild.after(self.folder,self.folder/'new','ssh',[],reply)
        self.assertEqual(original,path.read_bytes())
        with patch.object(rebuild,'old_keys_denied',return_value=True):
            rebuild.after(self.folder,self.folder/'new','ssh',[],reply)
        self.assertTrue(json.loads(path.read_text())['consumed'])

    ##################################################################################################################################################
    # test_old_key_response_and_identity_are_both_requiredメソッド
    # 旧鍵の拒否・不一致・読取り失敗を区別し、秘密鍵を複写しない。
    ##################################################################################################################################################
    def test_old_key_response_and_identity_are_both_required(self):
        hosts=[dict(name=name,user='fixture',ip='fixture.invalid') for name in rebuild.receipts.HOSTS]
        raw=b'public-fixture'
        expected=dict.fromkeys(rebuild.receipts.HOSTS,'SHA256:'+base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip('='))
        public=b'ssh-ed25519 '+base64.b64encode(raw)
        for refused in (True,False):
            calls=[]

            ##########################################################################################################################################
            # execute 関数
            # 公開鍵の導出と旧鍵の接続応答だけを模擬する。
            ##########################################################################################################################################
            def execute(args,**kwargs):
                calls.append(args)
                return subprocess.CompletedProcess(args,0,public,b'') if '-y' in args else subprocess.CompletedProcess(args,255 if refused else 0,b'',b'Permission denied (publickey).')
            with patch.object(Path,'is_file',return_value=True),patch.object(rebuild.subprocess,'run',side_effect=execute):
                self.assertEqual(refused,rebuild.old_keys_denied('ssh',hosts,self.folder/'old',self.folder/'new',expected))
            self.assertEqual(18,len(calls))
            self.assertTrue(all('-i' in args and 'BatchMode=yes' in args for args in calls if '-y' not in args))
        with patch.object(Path,'is_file',return_value=True),patch.object(rebuild.subprocess,'run',return_value=subprocess.CompletedProcess([],0,public,b'')),self.assertRaises(Exception):
            rebuild.old_keys_denied('ssh',hosts,self.folder/'old',self.folder/'new',dict.fromkeys(expected,'wrong'))
        with patch.object(Path,'is_file',return_value=True),patch.object(rebuild.subprocess,'run',side_effect=OSError('fixture')),self.assertRaises(OSError):
            rebuild.old_keys_denied('ssh',hosts,self.folder/'old',self.folder/'new',expected)
        self.assertEqual([],list(self.folder.iterdir()))

    ##################################################################################################################################################
    # test_server_real_comparison_and_previous_datesメソッド
    # 実記録の照合で合否を作り、引き継ぐ結果の日時を作り直さない。
    ##################################################################################################################################################
    def test_server_real_comparison_and_previous_dates(self):
        identity={'catalog':'b'*64,'code':'c'*64}
        items=catalog()
        record={'schema':1,'identity':identity,'cleanup':True,'items':{item['id']:{'status':'未確認','reason':'','phase':''} for item in items}}
        record['items']['O04-01']={'status':'OK','reason':'','phase':'作り直し前'}
        source={'archive':archive(record,identity,items),'cluster_uid':self.receipt['cluster_uid'],'latest':[dict(id='O04-01',result='OK',at='2025-12-31T01:00:00Z',commit='b'*40)]}
        observed={'cluster_uid':'22222222-2222-4222-8222-222222222222','machine_ids':self.receipt['machine_ids'],'fingerprints':{name:'SHA256:'+chr(75+i)*43 for i,name in enumerate(rebuild.receipts.HOSTS)}}
        observed['authorized']={name:[fp] for name,fp in observed['fingerprints'].items()}
        for case in ('normal','different','unreadable','interrupted','old-source','missing-denial'):
            with self.subTest(case=case),tempfile.TemporaryDirectory(dir=self.folder) as directory:
                state=Path(directory)
                from confirmation.run.confirmation_automatic import catalog_digest
                latest={'catalog':catalog_digest(),'items':{'H02-01':{'status':'OK','at':1767312000,'commit':'a'*40}}}
                (state/'confirmation-automatic.json').write_text(json.dumps(latest))
                request={'source':copy.deepcopy(source),'receipt':self.receipt,'denied':True}
                current=copy.deepcopy(observed)
                if case=='different':current['cluster_uid']=self.receipt['cluster_uid']
                if case=='old-source':request['source']['cluster_uid']='another'
                if case=='missing-denial':request['denied']=None
                with patch('confirmation.run.confirmation_suite.identity',return_value=identity),patch.object(rebuild.receipts,'observe',return_value=current) as read:
                    if case=='unreadable':read.side_effect=OSError('fixture')
                    if case=='interrupted':self.dispatch.side_effect=OSError('fixture')
                    result=rebuild.server({},state,'restore',request)
                    self.dispatch.side_effect=None
                self.assertEqual('NG' if case=='different' else '未確認' if case=='unreadable' else 'OK',result['R02-01'])
                self.assertEqual('NG' if case=='old-source' else 'OK',result['O12-04'])
                if case=='missing-denial':self.assertEqual('未確認',result['R02-02'])
                if case!='old-source':
                    saved=json.loads((state/'confirmation-automatic.json').read_text())['items']['O04-01']
                    self.assertEqual('b'*40,saved['commit'])
                    self.assertEqual(1767142800,saved['at'])
                if case=='interrupted':self.assertTrue((state/'confirmation-notification-pending.json').exists())


if __name__=='__main__':
    unittest.main()
