/*
######################################################################################################################################################
# ファイル   : appnotice_fixture.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
// 実際の通知処理へ、メモリ上のメールとHTTPの模擬応答だけを渡す。
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const path = require('node:path');
const root = path.resolve(__dirname, '../../../..');
const source = fs.readFileSync(path.join(root, 'platforms/appnotice/appNotice.gs'), 'utf8');
let count = 0;
// 検査を実行して件数を加算する。
function run(label, test) { test(); count++; }
// 通知処理を模擬するための環境を用意する。
function fixture(options = {}) {
  const logs = [], sent = [], sleeps = [];
  let reads = 0, trash = 0, attempts = 0;
  const marker = 'SYNTHETIC_PRIVATE_MARKER';
  const messages = (options.unread || [true]).map(unread => ({
    getFrom: () => 'fixture sender', getSubject: () => 'TrueNAS fixture', getPlainBody: () => 'fixture body',
    isUnread: () => unread, markRead: () => {unread=false; reads++;}
  }));
  const thread = {getId: () => 'fixture-id', getMessages: () => messages, refresh: () => thread,
    isUnread: () => messages.some(message => message.isUnread()), moveToTrash: () => trash++};
  const context = {console: {log: (...v) => logs.push(v.join(' ')), error: (...v) => logs.push(v.join(' '))},
    LockService: {getScriptLock: () => ({tryLock: () => !options.busy, releaseLock: () => {}})},
    GmailApp: {search: () => {if(options.mailError) throw Error(marker); return [thread];}},
    SpreadsheetApp: {openByUrl: () => ({getSheetByName: () => ({getRange: () => ({getValue: () => 'https://example.invalid/fixture'})})})},
    Utilities: {sleep: n => sleeps.push(n)},
    UrlFetchApp: {fetch: (url, cfg) => {attempts++; sent.push(cfg); if(options.fetchError) throw Error(marker); return {getResponseCode: () => options.code || 204, getContentText: () => options.body || marker};}}
  };
  vm.createContext(context); vm.runInContext(source, context);
  return {context, logs, sent, sleeps, marker, stats: () => ({reads,trash,attempts})};
}
run('only failed unread mail is retried', () => {
  const options = {unread:[false,true,true]};
  const f=fixture(options);
  let index=0;
  f.context.sendDiscordWebhook = () => ++index !== 2;
  f.context.hook(); assert.equal(f.stats().reads,1); assert.equal(f.stats().trash,0);
  f.context.hook(); assert.equal(index,3); assert.equal(f.stats().reads,2); assert.equal(f.stats().trash,1);
});
run('parallel trigger skipped', () => {const f=fixture({busy:true});f.context.hook();assert.equal(f.stats().attempts,0);});
run('normal delivery then trash', () => {const f=fixture();f.context.hook();assert.equal(f.stats().trash,1);assert.equal(f.stats().reads,1);});
run('failed response leaves mail', () => {const f=fixture({code:400});f.context.hook();assert.equal(f.stats().trash,0);assert.equal(f.stats().attempts,1);});
run('retry bounded and leaves mail', () => {const f=fixture({code:500});f.context.hook();assert.equal(f.stats().attempts,3);assert.equal(f.stats().trash,0);});
run('fetch exception concealed', () => {const f=fixture({fetchError:true});f.context.hook();assert(!f.logs.join('').includes(f.marker));assert.equal(f.stats().trash,0);});
run('mail exception concealed', () => {const f=fixture({mailError:true});f.context.hook();assert(!f.logs.join('').includes(f.marker));});
run('response body concealed', () => {const f=fixture({code:400});f.context.hook();assert(!f.logs.join('').includes(f.marker));});
run('no redirects and no mentions', () => {const f=fixture();f.context.hook();assert.equal(f.sent[0].followRedirects,false);assert.deepEqual(JSON.parse(f.sent[0].payload).allowed_mentions,{parse:[]});});
console.log(JSON.stringify({tests:count,failed:0,skip:0}));
