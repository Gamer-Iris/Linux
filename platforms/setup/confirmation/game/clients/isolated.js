//////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////
// ファイル   : isolated.js
//
// ----------------------------------------------------------------------------------------------------------------------------------------------------
// 【修正履歴】
// V-001      : 2027/01/09                 Gamer-Iris   新規作成
//
//////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////
'use strict';

// HTTPのシグナリングを、固定SDKが提供する交換用の入口へつなぐ。
function bridge(transport, host, request, signalType, attachIdentity) {
  transport.credentials = [];
  clearInterval(transport.pingInterval);
  transport.signalHandler = signal => {
    if (signal.type !== signalType.ConnectRequest) return;
    Promise.resolve().then(async () => {
      const deadline = Date.now() + 15000;
      while (transport.rtcConnection.iceGatheringState !== 'complete') {
        if (Date.now() >= deadline) throw Error('ice deadline');
        await new Promise(resolve => setTimeout(resolve, 50));
      }
      if (!transport.identity?.token) throw Error('isolated identity');
      const sdp = attachIdentity(transport.rtcConnection.localDescription.sdp, transport.identity);
      if (!sdp.includes('a=candidate:') || !sdp.includes('a=fingerprint:')) throw Error('sdp');
      const response = await request('http://' + host + ':19132/v1/join/' + transport.networkId, {
        method: 'POST', redirect: 'error', headers: {'Content-Type': 'application/sdp'}, body: sdp, signal: AbortSignal.timeout(15000)
      });
      if (response.status !== 200) throw Error('signalling');
      const answer = await response.text();
      if (answer.length > 65536 || !answer.includes('a=fingerprint:')) throw Error('answer');
      transport.handleSignal({type: signalType.ConnectResponse, connectionId: transport.connectionId, networkId: transport.serverNetworkId, data: answer});
    }).catch(error => {transport.reportError(error); transport.close();});
  };
}

// 通常の入場手順で起動し、本文を保存せず、合図と入場回数だけを記録する。
async function run(request, dependencies) {
  const {Client, SignalType, fetch, fs, attachIdentity} = dependencies;
  if (!/^test_[a-z0-9]{1,11}$/.test(request.name)) throw Error('name');
  const client = new Client({
    host: request.host, port: 19132, username: request.name, version: '1.26.70',
    transport: 'nethernet', nethernet: {networkId: 1n, signalling: 'lan', webrtcBackend: 'werift'},
    offline: true, delayedInit: true, skipPing: true, autoInitPlayer: true, conLog: null,
    profilesFolder: '/work/profiles', connectTimeout: 20000
  });
  const state = {alive: true, step: 0, spawns: 0, positions: 0, mode: -1, world: '', markers: [], refused: false};
  let interval;
  let timer;
  // 保存先は試験機の一時領域だけ。ゲームの本文、プロフィール、鍵は結果へ入れない。
  function save() {
    fs.writeFileSync('/work/client-state.tmp', JSON.stringify(state));
    fs.renameSync('/work/client-state.tmp', '/work/client-state.json');
  }
  try {
    await new Promise((resolve, reject) => {
      client.on('error', reject);
      client.on('close', resolve);
      client.on('kick', () => {state.alive = false;});
      client.on('spawn', () => {state.spawns++; state.positions++; save();});
      client.on('start_game', packet => {state.mode = packet.player_gamemode;});
      client.on('change_dimension', () => {state.spawns++; save();});
      client.on('move_player', () => {state.positions++;});
      client.on('text', packet => {
        const text = String(packet.message || '').replace(/§./g, '');
        if (/^test-[a-z0-9-]{1,80}$/.test(text)) state.markers.push(text);
        if (text.includes(request.name) && text.includes('ログインしました')) state.markers.push('greeting');
      });
      client.on('network_stack_latency', packet => {
        if (packet.needs_response) client.queue('network_stack_latency', {timestamp: packet.timestamp, needs_response: false});
      });
      const packs = () => client.write('resource_pack_client_response', {response_status: 'completed', response_status_name: 'resourcepackstackfinished', resourcepackids: []});
      client.on('resource_packs_info', () => {
        packs();
        client.queue('client_cache_status', {enabled: false});
        client.queue('request_chunk_radius', {chunk_radius: 2});
      });
      client.on('resource_pack_stack', packs);
      client.once('connect_allowed', () => {
        bridge(client.connection.nethernet, request.host, fetch, SignalType, attachIdentity);
        client.once('session', () => {client.createClientChain(null, true);});
        client.connect();
      });
      interval = setInterval(() => {
        try {
          if (fs.existsSync('/work/client-command.json')) {
            const action = JSON.parse(fs.readFileSync('/work/client-command.json', 'utf8'));
            if (action.step > state.step) {
              if (!/^server server[12]$/.test(action.command)) throw Error('command');
              client.queue('command_request', {command: '/' + action.command, origin: {type: 'player', uuid: '00000000-0000-4000-8000-000000000001', request_id: '', player_entity_id: 0n}, internal: false, version: 66});
              state.step = action.step;
            }
          }
          save();
        } catch (error) {reject(error);}
      }, 100);
      timer = setTimeout(() => reject(Error('deadline')), 900000);
      client.init();
    });
  } finally {
    clearInterval(interval);
    clearTimeout(timer);
    client.close();
    state.alive = false;
    save();
  }
}

module.exports = {bridge, run};
if (require.main === module) {
  console.log = console.warn = console.error = () => {};
  const fs = require('fs');
  run(JSON.parse(fs.readFileSync('/work/request.json', 'utf8')), {
    Client: require('bedrock-protocol').Client,
    SignalType: require('nethernet').SignalType,
    attachIdentity: require('nethernet/src/identity').attachIdentity,
    fetch: global.fetch, fs
  }).catch(() => {process.exitCode = 1;});
}
