######################################################################################################################################################
# ファイル   : test_confirmation_clients.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""ゲームの実接続器を外部へ接続せず、失敗と後片付けまで確かめる。"""
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.game import confirmation_game as game
from confirmation.game import confirmation_java as java
from confirmation.game import confirmation_isolated as isolated


######################################################################################################################################################
# ClientTestsクラス
# 正常な応答の不足や隔離の破損を成功に数えない。
######################################################################################################################################################
class ClientTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_trial_placementメソッド
    # 8役の接続先を分け、作業領域とメモリの上限を守る。
    ##################################################################################################################################################
    def test_trial_placement(self):
        from confirmation.game import trial_guest as guest
        self.assertEqual(len(set(guest.ADDRESSES.values())), 8)
        self.assertNotEqual(guest.ADDRESSES['server1'], guest.ADDRESSES['server2'])
        self.assertEqual(sum(pair[0] for pair in guest.LIMITS.values()), 21)
        self.assertEqual(sum(pair[1] for pair in guest.LIMITS.values()), 63)
        for name in ('server1', 'server2', 'proxy'):
            self.assertEqual(guest.LIMITS[name], (4, 12))
        self.assertEqual(guest.LIMITS['database'], (1, 12))
        self.assertEqual(guest.LIMITS['bedrock-client'], (2, 12))
        for name in guest.JAVA:
            self.assertEqual(guest.LIMITS[name], (2, 1))

    ##################################################################################################################################################
    # test_isolation_preserves_gameplay_configurationメソッド
    # 表示距離とplugin設定を維持し、本番のDB認証を渡さない。
    ##################################################################################################################################################
    def test_isolation_preserves_gameplay_configuration(self):
        import yaml
        sources = {
            'server.properties': b'level-name=world\nview-distance=11\nsimulation-distance=9\nonline-mode=false\nrcon.password=test-original-value\n',
            'config/paper-global.yml': b'proxies:\n  bungee-cord:\n    online-mode: true\n',
            'spigot.yml': b'settings:\n  bungeecord: true\n',
            'plugins/LuckPerms/config.yml': b'server: server1\nstorage-method: mariadb\ndata:\n  address: old.invalid\n  database: old\n  password: test-original-value\n',
        }
        names = [str(index) + '.conf' for index in range(6)]
        with patch.object(isolated, 'configuration', side_effect=lambda role, path: sources.get(path, b'test: true\n')), patch.object(isolated, 'kubectl', return_value=SimpleNamespace(stdout=('\n'.join(names)).encode())):
            files = isolated.configure('server1', {'database': '192.0.2.1'}, 'test_client', ['test_observer'])
        self.assertIn(b'view-distance=11\nsimulation-distance=9', files['server.properties'])
        self.assertFalse(any(b'test-original-value' in raw for raw in files.values()))
        luck = yaml.safe_load(files['plugins/LuckPerms/config.yml'])
        self.assertEqual(luck['data']['address'], '192.0.2.1')
        self.assertEqual(luck['server'], 'server1')
        self.assertEqual(len([key for key in files if key.startswith('plugins/BlueMap/maps/')]), 6)

    ##################################################################################################################################################
    # test_bedrock_session_failure_and_success_close_clientメソッド
    # 入場後の正常終了と接続失敗の両方で接続とタイマーを片付ける。
    ##################################################################################################################################################
    def test_bedrock_session_failure_and_success_close_client(self):
        binary = shutil.which('node')
        if not binary:
            self.skipTest('既存Nodeがありません')
        source = r'''
const assert=require('assert');
const {EventEmitter}=require('events');
const {run}=require(process.argv[1]);
(async()=>{
    for(const failed of [false,true]){
        let closed=0, saved=null;
        class Client extends EventEmitter {
            init(){setImmediate(()=>this.emit(failed?'error':'spawn',Error('test')));if(!failed)setImmediate(()=>this.emit('close'));}
            close(){closed++;}
        }
        const fs={existsSync:()=>false,writeFileSync:(path,value)=>saved=JSON.parse(value),renameSync:()=>{}};
        let rejected=false;
        try {await run({name:'test_client',host:'example.invalid'},{Client,fs});} catch(error){rejected=true;}
        assert.equal(rejected,failed);assert.equal(closed,1);assert.equal(saved.alive,false);
        if(!failed)assert.equal(saved.spawns,1);
    }
})().catch(()=>process.exit(1));
'''
        result = subprocess.run([binary, '-e', source, str((Path(__file__).resolve().parents[5] / 'platforms/setup/confirmation/game/clients/isolated.js'))], capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, '統合版の接続終了の模擬検査が失敗しました')

    ##################################################################################################################################################
    # test_isolated_game_actions_observe_both_servers_and_refusalメソッド
    # 入場、往復、挨拶、権限、資源移動と未登録の拒否を同じ状態モデルで通す。
    ##################################################################################################################################################
    def test_isolated_game_actions_observe_both_servers_and_refusal(self):
        import copy
        context = {'name': 'test_client', 'observers': ['test_watch1', 'test_watch2'], 'targets': {'proxy': '192.0.2.1'}}
        states, roles = {}, {}
        operator = True

        ##############################################################################################################################################
        # notice 関数
        # 該当サーバーにいる観測者だけへ通知する。
        ##############################################################################################################################################
        def notice(role, kind):
            for client in ('observer1', 'observer2'):
                if roles.get(client) == role:
                    states[client]['markers'].append('greeting-' + kind)

        ##############################################################################################################################################
        # start 関数
        # 許可された名前だけを入場させる。
        ##############################################################################################################################################
        def start(namespace, request, name='java-client'):
            states[name] = {'alive': True, 'positions': 1, 'spawns': 1, 'step': 0, 'mode': 0, 'world': 'minecraft:overworld', 'markers': []}
            roles[name] = 'server1'
            if request['name'] not in [context['name'], *context['observers']]:
                states[name].update(spawns=0, markers=['whitelist-denied'])
            elif name == 'java-client':
                notice('server1', 'login')

        ##############################################################################################################################################
        # upload 関数
        # 接続側の操作がサーバーの状態へ反映した場合だけ観測値を更新する。
        ##############################################################################################################################################
        def upload(namespace, client, files):
            if 'client-command.json' not in files:
                return
            action = json.loads(files['client-command.json'])
            value = states[client]
            value['step'] = action['step']
            command = action['command']
            if command.startswith('server '):
                if client in ('java-client', 'bedrock-client'):
                    notice(roles[client], 'logout')
                roles[client] = command.split()[1]
                value['spawns'] += 1
                if client in ('java-client', 'bedrock-client'):
                    notice(roles[client], 'login')
            elif command.startswith('gamemode'):
                if operator:
                    value['mode'] = {'creative': 1, 'spectator': 3, 'survival': 0}[command.split()[1]]
                else:
                    value['markers'].append('permission-denied')
            else:
                value['world'] = command.split()[2]

        ##############################################################################################################################################
        # console 関数
        # サーバーが合図を返した証拠と管理者の変更を模擬する。
        ##############################################################################################################################################
        def console(namespace, role, command):
            nonlocal operator
            if command.startswith(('op ', 'deop ')):
                operator = command.startswith('op ')
                return
            _, player, body = command.split(' ', 2)
            client = next((name for name, player_name in zip(('observer1', 'observer2'), context['observers']) if player_name == player), 'java-client' if states.get('java-client', {}).get('alive') else 'bedrock-client')
            if roles.get(client) == role:
                states[client]['markers'].append(json.loads(body)['text'])

        ##############################################################################################################################################
        # action 関数
        # 実機を使わず切断と接続を観測者に反映する。
        ##############################################################################################################################################
        def action(operation, client=None):
            if operation == 'start':
                start('test', {'name': context['name']}, 'bedrock-client')
                notice('server1', 'login')
            elif operation == 'stop':
                states[client]['alive'] = False
                notice(roles[client], 'logout')
            return True
        guest = Mock()
        guest.call.side_effect = action
        with patch.object(isolated, 'start', side_effect=start), patch.object(isolated, 'upload', side_effect=upload), patch.object(isolated, 'observe', side_effect=lambda namespace, client='java-client': copy.deepcopy(states[client])), patch.object(isolated, 'console', side_effect=console), patch.object(isolated.time, 'sleep'):
            checks = isolated.connect(guest, context)
        self.assertEqual(len(checks), 17)
        self.assertTrue(all(checks.values()))

    ##################################################################################################################################################
    # test_fixed_protocol_and_every_java_dependencyメソッド
    # 固定された配布物とimageを全件照合する。
    ##################################################################################################################################################
    def test_fixed_protocol_and_every_java_dependency(self):
        lock = game.client_lock()
        self.assertEqual(lock['java']['minecraft'], '26.3')
        self.assertEqual(lock['java']['protocol'], 777)
        self.assertGreater(len(lock['java']['dependencies']), 50)
        protocol = [item for item in lock['java']['dependencies'] if item['artifact'] == 'protocol']
        self.assertEqual(len(protocol), 1)
        self.assertEqual(protocol[0]['sha256'], lock['java']['sha256'])
        self.assertIn('@sha256:', lock['java_image'])

    ##################################################################################################################################################
    # test_each_build_and_connection_failure_deletes_vmメソッド
    # 構築、隔離照合、接続の各失敗と正常終了で削除する。
    ##################################################################################################################################################
    def test_each_build_and_connection_failure_deletes_vm(self):
        from confirmation.game import trial_control as control
        import contextlib
        for failed in ('build', 'verify', 'connect', None):
            stage = Mock(side_effect=RuntimeError('build') if failed == 'build' else None, return_value=({'identity': []}, {}))
            guest = Mock()
            guest.call.side_effect = RuntimeError('verify') if failed == 'verify' else None
            connect = Mock(side_effect=RuntimeError('connect') if failed == 'connect' else None, return_value={'M02-01': True})
            with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
                for name in ('Remote', 'transfer', 'check_rows'):
                    stack.enter_context(patch.object(control, name))
                stack.enter_context(patch('confirmation.recovery.confirmation_operations.private_json', side_effect=lambda path: json.loads(path.read_text())))
                stack.enter_context(patch.object(control.shutil, 'disk_usage', return_value=Mock(free=12 << 30)))
                stack.enter_context(patch.object(control, 'guard', return_value=contextlib.nullcontext()))
                stack.enter_context(patch.object(control, 'channel', return_value=contextlib.nullcontext(guest)))
                stack.enter_context(patch.object(control, 'host', side_effect=lambda remote, record, *args: {'started': record['run']}))
                settings = {'storage': {'rbd_pool': 'test'}}
                if failed:
                    with self.assertRaises(RuntimeError):
                        control.execute(settings, Path(tmp), stage, connect)
                else:
                    self.assertEqual(control.execute(settings, Path(tmp), stage, connect), {'M02-01': True})
                self.assertEqual(list(Path(tmp).iterdir()), [])
                if failed in ('build', 'verify'):
                    connect.assert_not_called()

    ##################################################################################################################################################
    # test_failed_decoder_prevents_connection_and_cleansメソッド
    # jarやdecoderの検査に失敗したら、本番へ接続せず消す。
    ##################################################################################################################################################
    def test_failed_decoder_prevents_connection_and_cleans(self):
        calls = []
        network = {}

        ##############################################################################################################################################
        # invoke 関数
        # 作った制限を返し、実サーバーへは到達しない。
        ##############################################################################################################################################
        def invoke(*args, **kwargs):
            nonlocal network
            calls.append(args)
            if args[0] == 'create':
                value = json.loads(kwargs['data'])
                if value['kind'] == 'NetworkPolicy':
                    network = value
            if 'networkpolicy' in args:
                return SimpleNamespace(stdout=json.dumps(network).encode())
            return SimpleNamespace(stdout=b'')
        with tempfile.TemporaryDirectory() as directory, patch.object(java, 'remember'), patch.object(java, 'forget') as forget, patch.object(java, 'kubectl', side_effect=invoke), patch.object(java, 'prepare', side_effect=game.SetupError('decoder')), patch.object(java, 'start') as start:
            with self.assertRaises(game.SetupError):
                java.negative({'network': {'service_ips': {'minecraft_proxy': '192.0.2.1'}}}, Path(directory))
        start.assert_not_called()
        forget.assert_called_once()
        self.assertEqual([call[0] for call in calls[-2:]], ['delete', 'get'])

    ##################################################################################################################################################
    # test_bundle_rejects_symlinks_and_unpinned_mainメソッド
    # 本番の保存領域や別の実行jarを持ち込ませない。
    ##################################################################################################################################################
    def test_bundle_rejects_symlinks_and_unpinned_main(self):
        for link in (False, True):
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode='w') as archive:
                item = tarfile.TarInfo('server.jar')
                if link:
                    item.type, item.linkname = tarfile.SYMTYPE, '/etc/shadow'
                else:
                    item.size = 4
                archive.addfile(item, None if link else io.BytesIO(b'test'))
            with patch.object(isolated, 'kubectl', return_value=SimpleNamespace(stdout=buffer.getvalue())):
                with self.assertRaises(game.SetupError):
                    isolated.bundle('proxy', game.versions())

    ##################################################################################################################################################
    # test_http_bridge_success_and_failure_closesメソッド
    # 固定SDKを導入せず、HTTP交換と失敗時の接続解放を模擬する。
    ##################################################################################################################################################
    def test_http_bridge_success_and_failure_closes(self):
        binary = shutil.which('node')
        if not binary:
            self.skipTest('既存Nodeがありません')
        source = r'''
const assert=require('assert');
const {bridge}=require(process.argv[1]);
(async()=>{
    for(const status of [200,401,500]){
        let closed=false,answer=null;
        const transport={networkId:1n,connectionId:2n,serverNetworkId:3n,identity:{token:'test'},rtcConnection:{iceGatheringState:'complete',localDescription:{sdp:'a=candidate:test\na=fingerprint:test'}},handleSignal:value=>answer=value,reportError:()=>{},close:()=>closed=true};
        bridge(transport,'example.invalid',async(url,options)=>{assert(url.endsWith('/v1/join/1'));assert.equal(options.redirect,'error');return {status,text:async()=> 'a=fingerprint:test'};},{ConnectRequest:'request',ConnectResponse:'response'},sdp=>sdp+'\na=identity:test');
        transport.signalHandler({type:'request'});
        await new Promise(resolve=>setImmediate(resolve));
        if(status===200){assert.equal(answer.connectionId,2n);assert.equal(answer.type,'response');assert(!closed);}
        else {assert(closed);assert.equal(answer,null);}
    }
})().catch(()=>process.exit(1));
'''
        result = subprocess.run([binary, '-e', source, str((Path(__file__).resolve().parents[5] / 'platforms/setup/confirmation/game/clients/isolated.js'))], capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, 'HTTP交換の模擬検査が失敗しました')


if __name__ == '__main__':
    unittest.main()
