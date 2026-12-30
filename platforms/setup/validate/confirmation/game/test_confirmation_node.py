######################################################################################################################################################
# ファイル   : test_confirmation_node.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""NetherNetの認証拒否と一時Podの中断処理を模擬する。"""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.game import confirmation_node as node


######################################################################################################################################################
# NodeTestsクラス
# Nodeは既存の物だけを使い、依存物の導入も接続もしない。
######################################################################################################################################################
class NodeTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_all_dependencies_and_image_lockedメソッド
    # 全配布物に検証値があり、Git取得を残していない。
    ##################################################################################################################################################
    def test_all_dependencies_and_image_locked(self):
        sources = node.packages()
        self.assertEqual(len(sources), 101)
        base = Path(node.__file__).parent / 'clients'
        packages = json.loads((base / 'package-lock.json').read_bytes())['packages']
        self.assertEqual(set(sources), {v['resolved'] for k, v in packages.items() if k})
        self.assertEqual(len(packages), 103)
        overrides = json.loads((base / 'package.json').read_bytes())['overrides']
        self.assertEqual(overrides['raknet-native'], 'npm:raknet-node@0.5.0')
        self.assertEqual(packages['node_modules/raknet-native']['name'], 'raknet-node')
        self.assertEqual(overrides['uuid'], '11.1.1')
        self.assertEqual(packages['node_modules/uuid']['version'], overrides['uuid'])
        self.assertFalse({k.split('/')[-1] for k in packages} & {'cmake-js', 'axios', 'tar', 'unzipper'})
        lock = json.loads(((Path(__file__).resolve().parents[5] / 'platforms/setup/confirmation/game/confirmation-game-lock.json')).read_text(encoding='utf-8'))
        self.assertIn('@sha256:', lock['bedrock_image'])
        self.assertTrue(lock['bedrock_image'].startswith('node:24.24.0-bookworm-slim@'))

    ##################################################################################################################################################
    # test_failed_namespace_create_still_deletesメソッド
    # 作成応答の消失後にも削除と不存在を確認する。
    ##################################################################################################################################################
    def test_failed_namespace_create_still_deletes(self):
        calls = []

        ##############################################################################################################################################
        # execute 関数
        # 作成要求だけを失敗させ、実際のkubectlを呼ばない。
        ##############################################################################################################################################
        def execute(*args, **kwargs):
            calls.append(args)
            if args[0] == 'create':
                raise RuntimeError('synthetic')
            return SimpleNamespace(stdout=b'')
        with tempfile.TemporaryDirectory() as directory, patch.object(node, 'remember'), patch.object(node, 'forget') as forget, patch.object(node, 'kubectl', side_effect=execute), patch.object(node, 'download') as download:
            with self.assertRaises(RuntimeError):
                node.run({'host': '192.0.2.1'}, Path(directory))
        self.assertEqual([args[0] for args in calls], ['create', 'delete', 'get'])
        forget.assert_called_once()
        download.assert_not_called()

    ##################################################################################################################################################
    # test_http_auth_refusal_and_failure_close_peerメソッド
    # 401以外と通信失敗を成功にせず、全経路で接続を閉じる。
    ##################################################################################################################################################
    def test_http_auth_refusal_and_failure_close_peer(self):
        binary = shutil.which('node')
        if not binary:
            self.skipTest('既存Nodeがないため実行不可。導入しない')
        script = r'''
const assert=require('assert');
const {probe}=require(process.argv[1]);
let closed=0;
class Peer {
    constructor(){this.iceGatheringState='complete';this.localDescription={sdp:'v=0\r\na=fingerprint:sha-256 test\r\na=candidate:test\r\n'};}
    createDataChannel(){}
    async createOffer(){return {};}
    async setLocalDescription(){}
    async close(){closed++;}
}
(async()=>{
    for(const status of [401,403,400,200]){
        const result=await probe({host:'example.invalid'},{Peer,identifier:()=> '1',fetch:async(url,options)=>{assert(url.endsWith('/v1/join/1'));assert.equal(options.redirect,'error');assert(!options.body.includes('a=identity:'));return {status};}});
        assert.strictEqual(result['M05-05'],status===401||status===403?true:null);
    }
    await assert.rejects(probe({host:'example.invalid'},{Peer,identifier:()=> '1',fetch:async()=>{throw Error('synthetic');}}));
    assert.equal(closed,5);
})().catch(()=>process.exit(1));
'''
        result = subprocess.run([binary, '-e', script, str((Path(__file__).resolve().parents[5] / 'platforms/setup/confirmation/game/clients/worker.js'))], capture_output=True, timeout=20, check=False)
        self.assertEqual(result.returncode, 0, 'Nodeの模擬検査が失敗しました')


if __name__ == '__main__':
    unittest.main()
