/*
######################################################################################################################################################
# ファイル   : test_homepage_routes.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
// 経路の設定が変わっても内部監視先を保持することを確認する。
const test = require('node:test');
const assert = require('node:assert/strict');
const {fixedTarget} = require('../../../kubernetes/apps/homepage/site/server/runtime.cjs');
test('all owned route hosts retain internal probes after path, port, id and scheme changes', () => {
  const targets = Array.from({length:14},(_,i)=>({link:`https://route${i}.example.test`,url:`http://internal${i}:8006`,requiresConnector:true}));
  const config = {routeTargets:targets,targets:[]};
  for(const target of targets)for(const suffix of ['/changed?view=2',':8443/other']) {
    const link={id:'new-id',url:target.link+suffix};
    assert.equal(fixedTarget(config,link),target);
  }
  assert.equal(fixedTarget(config,{id:'x',url:'https://outside.example.test'}),undefined);
});
