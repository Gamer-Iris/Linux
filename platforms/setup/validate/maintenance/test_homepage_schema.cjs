/*
######################################################################################################################################################
# ファイル   : test_homepage_schema.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
// 表示設定の入力範囲と余分な項目の拒否を検査する。
const test = require('node:test'), assert = require('node:assert/strict');
const {validateDisplay} = require('../../../kubernetes/apps/homepage/site/server/settings-schema.cjs');

test('display input accepts supported fields and rejects code, credentials, excess and duplicates', () => {
  const value = {title:'表示', subtitle:'説明', background:'starlit-lake', positionDesktop:'center', positionMobile:'top', darkness:20,
    location:{name:'東京', latitude:35.68, longitude:139.76}, timezone:'Asia/Tokyo', refreshMinutes:30, newsFeed:'4gamer',
    links:[{id:'first', name:'リンク', url:'https://example.invalid/', group:'Group', icon:'generic', visible:true}]};
  const check = data => validateDisplay(data, ['generic'], ['Group']);
  check(value);
  for (const change of [
    {title:'<script>'}, {background:'../private'}, {positionMobile:'expression(code)'}, {darkness:81},
    {timezone:'invalid'}, {refreshMinutes:-1}, {refreshMinutes:1.5}, {newsFeed:'unapproved'}, {secret:'not allowed'},
    {location:{name:'場所', latitude:91, longitude:0}}, {links:[...value.links, ...value.links]}
  ]) assert.throws(() => check({...value, ...change}));
  for (const url of ['javascript:alert(1)', 'file:///private', ['https:', '//user', ':pass', '@example.invalid/'].join(''), 'https://example.invalid/?token=value']) {
    assert.throws(() => check({...value, links:[{...value.links[0], url}]}));
  }
  for (const key of ['icon', 'group']) assert.throws(() => check({...value, links:[{...value.links[0], [key]:'not-approved'}]}));
  check({...value, links:[{...value.links[0], url:'', visible:false}], refreshMinutes:0});
});
