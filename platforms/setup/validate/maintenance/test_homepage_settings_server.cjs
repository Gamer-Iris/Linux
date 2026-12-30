/*
######################################################################################################################################################
# ファイル   : test_homepage_settings_server.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
const test = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
// 設定サーバーに試験用の要求を送る。
function request(url, options) {
  return new Promise((resolve, reject) => {
    const client = http.request(url, options, response => {response.resume(); response.on('end', () => resolve({status:response.statusCode}));});
    client.on('error', reject); client.end(options.body);
  });
}
const {createSettingsServer} = require('../../../kubernetes/apps/homepage/site/server/settings-server.cjs');
test('every settings request needs Access; config and mutations also need session and CSRF', async () => {
  let reads = 0, writes = 0, backgroundWrites = 0;
  let warning = '';
  const server = createSettingsServer({origin:'https://settings.example.invalid',
    access:async token => {if (token !== 'verified') throw Error('Access rejected'); return 'owner';},
    auth:{session:(_sub, token, csrf) => token === 'session' && (csrf === null || csrf === 'csrf') ? {csrf:'csrf'} : null,
      login:(_sub, password) => password === 'fixture' ? {cookie:'__Host-homepage=session', csrf:'csrf'} : null},
    store:{inspect:() => {reads++; return {current:{title:'saved'}, warning};}, read:() => ({title:'saved'}), save:() => {writes++; return {};}, validate:() => {}}, defaults:{},
    page:() => ({type:'text/html', body:'password screen'}), geocode:async () => [],
    images:{exists:() => false, replace:async () => {backgroundWrites++; return {};}, remove:() => {backgroundWrites++; return {};}}
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  try {
    const address = 'http://127.0.0.1:' + server.address().port;
    const headers = {host:'settings.example.invalid', 'cf-access-jwt-assertion':'verified'};
    const get = (url, extra = {}) => request(address + url, {headers:{...headers, ...extra}});
    assert.equal((await get('/', {'cf-access-jwt-assertion':''})).status, 403);
    assert.equal((await get('/')).status, 200);
    assert.equal((await get('/api/config')).status, 401); assert.equal(reads, 0);
    assert.equal((await get('/api/config', {cookie:'__Host-homepage=session'})).status, 200); assert.equal(reads, 1);
    const post = (url, extra = {}) => request(address + url, {method:'POST', headers:{...headers, cookie:'__Host-homepage=session',
      origin:'https://settings.example.invalid', 'content-type':'application/json', 'x-csrf-token':'csrf', ...extra}, body:'{}'});
    const login = (url, input, extra = {}) => request(address + url, {method:'POST', headers:{...headers,
      origin:'https://settings.example.invalid', 'content-type':'application/json', ...extra}, body:JSON.stringify(input)});
    const valid = {password:'fixture'};
    assert.equal((await login('/api/login', valid)).status, 200);
    assert.equal((await get('/api/login', {cookie:''})).status, 401);
    assert.equal((await login('/api/appearance', valid)).status, 401);
    assert.equal((await login('/api/login', valid, {'sec-fetch-site':'cross-site'})).status, 403);
    assert.equal((await login('/api/login', valid, {'cf-access-jwt-assertion':''})).status, 403);
    assert.equal((await login('/api/login', valid, {origin:'https://evil.invalid'})).status, 403);
    assert.equal((await login('/api/login', {password:'invalid'})).status, 401);
    assert.equal((await login('/api/login', {password:['fixture']})).status, 403);
    assert.equal((await login('/api/login', {...valid, session:true})).status, 403);
    for (const url of ['/api/login?next=/api/save', '/api/login/../save', '/api/save', '/api/background']) {
      assert.equal((await login(url, valid, {'x-csrf-token':'csrf'})).status, 401);
    }
    for (const url of ['/api/save', '/api/background', '/api/background/delete']) {
      assert.equal((await post(url, {origin:'https://evil.invalid'})).status, 403);
      assert.equal((await post(url, {'x-csrf-token':''})).status, 401);
      assert.equal((await post(url, {'cf-access-jwt-assertion':''})).status, 403);
      assert.equal((await post(url, {cookie:''})).status, 401);
    }
    assert.equal(writes, 0); assert.equal(backgroundWrites, 0);
    assert.equal((await post('/api/save')).status, 200); assert.equal(writes, 1);
    assert.equal((await post('/api/background')).status, 200); assert.equal(backgroundWrites, 1);
    warning = '破損';
    for (const url of ['/api/save', '/api/undo', '/api/reset', '/api/background', '/api/background/delete']) {
      assert.equal((await post(url)).status, 409);
    }
    assert.equal(writes, 1); assert.equal(backgroundWrites, 1);
  } finally {server.closeAllConnections(); await new Promise(resolve => server.close(resolve));}
});
