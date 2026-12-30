/*
######################################################################################################################################################
# ファイル   : test_homepage_refresh.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
// 更新の延期、再開と取得失敗時の表示を検査する。
const test = require('node:test');
const assert = require('node:assert/strict');
const {createRefresh} = require('../../../kubernetes/apps/homepage/site/web/refresh.js');

test('deferred refresh keeps input and recovers once', async () => {
  let time = 0, shown = true, connected = true, input = false, available = true, calls = 0;
  const tick = createRefresh({minutes:30, now:() => time, visible:() => shown, online:() => connected,
    editing:() => input, probe:async () => available, reload:() => calls++});
  time = 1799999; await tick(); assert.equal(calls, 0);
  time++; input = true; await tick(); assert.equal(calls, 0);
  input = false; shown = false; await tick(); assert.equal(calls, 0);
  shown = true; connected = false; await tick(); assert.equal(calls, 0);
  connected = true; available = false; await tick(); assert.equal(calls, 0);
  available = true; await Promise.all([tick(), tick(), tick()]); assert.equal(calls, 1);
  await tick(); assert.equal(calls, 1);
});
test('zero disables refresh and a failed probe preserves the page', async () => {
  let calls = 0;
  const options = {minutes:0, now:() => 0, visible:() => true, online:() => true, editing:() => false,
    probe:async () => {throw Error('offline');}, reload:() => calls++};
  const off = createRefresh(options); await off(); assert.equal(calls, 0);
  let time = 0;
  const tick = createRefresh({...options, minutes:1, now:() => time}); time = 60000;
  await tick(); assert.equal(calls, 0);
});
