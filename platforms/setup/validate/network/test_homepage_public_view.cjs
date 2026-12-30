/*
######################################################################################################################################################
# ファイル   : test_homepage_public_view.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
// 公開画面に渡す画像と稼働情報の範囲を検査する。
const test = require('node:test'), assert = require('node:assert/strict');
const {createPublicServer} = require('../../../kubernetes/apps/homepage/site/server/public-view.cjs');

test('public reader serves only selected image and expires stale health without exposing location coordinates', async () => {
  let selection = 'starlit-lake';
  const server = createPublicServer({
    store:{read:() => ({background:selection, location:{name:'東京', latitude:35.68, longitude:139.76}})},
    defaults:{background:'flame-warrior'}, settingsOrigin:'https://settings.example.invalid',
    images:{exists:() => true, selected:() => selection === 'uploaded' ? Buffer.from('current image') : null, builtin:name => Buffer.from(name)},
    status:() => [{id:'fixed', state:'up', checkedAt:new Date(Date.now() - 600001).toISOString()}]
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const url = 'http://127.0.0.1:' + server.address().port;
  try {
    const get = route => fetch(url + route);
    assert.equal((await get('/images/starlit-lake.webp')).status, 200);
    assert.equal((await get('/images/flame-warrior.webp')).status, 404);
    assert.equal((await get('/information/background')).status, 404);
    selection = 'uploaded';
    assert.equal((await get('/images/starlit-lake.webp')).status, 404);
    assert.equal((await get('/images/flame-warrior.webp')).status, 404);
    const selected = await get('/information/background');
    assert.equal(selected.headers.get('content-type'), 'image/webp');
    assert.equal(selected.headers.get('x-content-type-options'), 'nosniff');
    assert.equal(selected.headers.get('cache-control'), 'no-store');
    assert.equal(await selected.text(), 'current image');
    const config = await (await get('/information/config')).json();
    assert.deepEqual(config.location, {name:'東京'});
    assert.deepEqual(await (await get('/information/status')).json(), [{id:'fixed', state:'unknown', checkedAt:null}]);
    for (const route of ['/api/save', '/api/background-preview', '/credentials/password-hash', '/information/background?name=previous']) assert.equal((await get(route)).status, 404);
    assert.equal((await fetch(url + '/information/config', {method:'POST'})).status, 405);
  } finally {server.closeAllConnections(); await new Promise(resolve => server.close(resolve));}
});
