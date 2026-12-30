//////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////
// ファイル   : worker.js
//
// ----------------------------------------------------------------------------------------------------------------------------------------------------
// 【修正履歴】
// V-001      : 2027/01/09                 Gamer-Iris   新規作成
//
//////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////////

'use strict';

// 本番の認証を変更せず、認証のない正当なSDPへの明示的な拒否だけを判定する。
async function probe(request, dependencies) {
  const peer = new dependencies.Peer({iceServers: []});
  let timer;
  try {
    peer.createDataChannel('ReliableDataChannel', {ordered: true});
    peer.createDataChannel('UnreliableDataChannel', {ordered: false, maxRetransmits: 0});
    await peer.setLocalDescription(await peer.createOffer());
    await Promise.race([
      new Promise(resolve => {
        if (peer.iceGatheringState === 'complete') resolve();
        else peer.iceGatheringStateChange.subscribe(state => {if (state === 'complete') resolve();});
      }),
      new Promise((resolve, reject) => {timer = setTimeout(() => reject(Error('deadline')), 15000);})
    ]);
    const offer = peer.localDescription.sdp;
    if (!offer.includes('a=fingerprint:') || !offer.includes('a=candidate:') || offer.includes('a=identity:')) throw Error('offer');
    const id = dependencies.identifier();
    const response = await dependencies.fetch('http://' + request.host + ':19132/v1/join/' + id, {
      method: 'POST', redirect: 'error', headers: {'Content-Type': 'application/sdp'}, body: offer,
      signal: AbortSignal.timeout(15000)
    });
    // 400や無応答、transportだけの許可ではゲーム入場の認証成否を断定しない。
    return {'M05-05': response.status === 401 || response.status === 403 ? true : null};
  } finally {
    clearTimeout(timer);
    await peer.close();
  }
}

module.exports = {probe};

if (require.main === module) {
  const write = process.stdout.write.bind(process.stdout);
  console.log = console.warn = console.error = () => {};
  let input = '';
  process.stdin.on('data', part => {input += part;});
  process.stdin.on('end', async () => {
    try {
      const request = JSON.parse(input);
      const checks = await probe(request, {
        Peer: require('werift').RTCPeerConnection,
        identifier: () => require('crypto').randomBytes(8).readBigUInt64BE().toString(),
        fetch: global.fetch
      });
      write(JSON.stringify({status: 'ok', checks}));
    } catch (_) {
      write(JSON.stringify({status: 'failed'}));
      process.exitCode = 1;
    }
  });
}
