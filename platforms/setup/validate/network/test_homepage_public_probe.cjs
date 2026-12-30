/*
######################################################################################################################################################
# ファイル   : test_homepage_public_probe.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
// 公開先の検査で内部アドレスへの接続を防ぐことを確認する。
const test = require('node:test');
const assert = require('node:assert/strict');
const {EventEmitter} = require('node:events');
const {publicAddress, publicProbe} = require('../../../kubernetes/apps/homepage/site/server/public-probe.cjs');
test('private, metadata, mapped and special IPs never pass as Internet', () => {
  for (const address of ['127.0.0.1', '10.1.1.1', '169.254.169.254', '172.16.0.1', '192.168.0.1', '100.64.0.1', '0.0.0.0', '224.0.0.1', '::1', 'fe80::1', 'fc00::1', '::ffff:127.0.0.1', '2002:7f00:1::', '64:ff9b::7f00:1']) assert.equal(publicAddress(address), false, address);
  for (const address of ['1.1.1.1', '8.8.8.8', '2606:4700:4700::1111']) assert.equal(publicAddress(address), true, address);
});
test('mixed DNS rejects and the checked IP is pinned without redirect requests', async () => {
  let calls = 0;
  const get = (_url, options, callback) => {
    calls++;
    options.lookup('example.invalid', {}, (error, address) => {assert.ifError(error); assert.equal(address, '1.1.1.1');});
    const request = new EventEmitter(); request.destroy = () => request.emit('close');
    setImmediate(() => {callback({statusCode:302, headers:{location:'http://127.0.0.1/'}, destroy() {}}); request.emit('close');});
    return request;
  };
  const options = {get, lookup:async () => [{address:'1.1.1.1', family:4}, {address:'127.0.0.1', family:4}]};
  assert.deepEqual(await publicProbe('https://example.invalid/', options), {excluded:true}); assert.equal(calls, 0);
  options.lookup = async () => [{address:'1.1.1.1', family:4}];
  assert.deepEqual(await publicProbe('https://example.invalid/', options), {code:302}); assert.equal(calls, 1);
  assert.deepEqual(await publicProbe('http://example.invalid/', options), {excluded:true});
  assert.deepEqual(await publicProbe('https://' + 'user:pass' + '@example.invalid/', options), {excluded:true});
  assert.deepEqual(await publicProbe('https://127.0.0.1/', options), {excluded:true}); assert.equal(calls, 1);
});
