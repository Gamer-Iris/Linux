/*
######################################################################################################################################################
# ファイル   : test_homepage_link_status.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
const assert = require('node:assert/strict');
const {classify, probe} = require('../../../kubernetes/apps/homepage/site/server/link-status.cjs');

// リンクの応答に応じた稼働判定を検査する。
async function main() {
  for (const code of [200, 204, 301, 302, 307, 401, 403, 429]) assert.equal(classify(code), 'up');
  for (const code of [400, 404, 410, 500, 503, null]) assert.equal(classify(code), 'down');
  assert.equal(classify(404, [404]), 'down');
  assert.equal(classify(403, [403]), 'up');
  const http = require('node:http');
  const original = http.get;
  const url = 'http://example.invalid/';
  let callsToHttp = 0;
  try {
    http.get = () => {callsToHttp++; throw Error('unexpected HTTP');};
    for (const target of [{url:url + '?data=fixture'}, {url, noTlsVerify:true}, {url:'http://other.invalid/'}]) {
      await assert.rejects(probe(target, [{url}]), /target rejected/);
    }
    assert.equal(callsToHttp, 0);
    const response = new (require('node:events').EventEmitter)();
    http.get = (address, options, respond) => {
      assert.equal(address.href, url);
      assert.equal(options.rejectUnauthorized, true);
      respond({statusCode:200, destroy() {}});
      return response;
    };
    const result = probe({url}, [{url}]);
    response.emit('close');
    assert.equal(await result, 200);
  } finally {http.get = original;}
  const targets = Array.from({length: 29}, (_, i) => ({id: `link${i}`, url: 'https://example.invalid/', requiresConnector: i < 14}));
  let calls = 0;
  let connected = true;
  let code = 200;
  const {scanner} = require('../../../kubernetes/apps/homepage/site/server/runtime.cjs');
  const config = {connector:'http://connector.invalid/', targets:targets.map(item => ({...item, link:item.url}))};
  let active = 0;
  const monitor = scanner(config, {read:() => ({links:targets})}, async target => {
    if (target.url === config.connector) return connected ? 200 : null;
    assert(++active <= 4);
    calls++;
    await Promise.resolve();
    active--;
    return code;
  }, async ms => assert.equal(ms, 5000));
  assert.deepEqual(monitor.status(), []);
  await Promise.all([monitor.scan(), monitor.scan(), monitor.scan()]);
  assert.equal(calls, 29);
  assert(monitor.status().every(row => row.state === 'up'));
  connected = false;
  await monitor.scan();
  assert(monitor.status().slice(0, 14).every(row => row.state === 'down'));
  assert(monitor.status().slice(14).every(row => row.state === 'up'));
  connected = true;
  for (const response of [404, 500, null]) {
    code = response;
    await monitor.scan();
    assert(monitor.status().every(row => row.state === 'down'));
  }
  code = 200;
  await monitor.scan();
  assert(monitor.status().every(row => row.state === 'up'));
  assert.deepEqual(Object.keys(monitor.status()[0]).sort(), ['checkedAt', 'id', 'state']);
  console.log('link status: passed');
}
main().catch(error => {console.error(error); process.exitCode = 1;});
