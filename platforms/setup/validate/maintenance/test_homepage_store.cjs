/*
######################################################################################################################################################
# ファイル   : test_homepage_store.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
// 設定の保存、再読込みと履歴の上限を検査する。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {createStore} = require('../../../kubernetes/apps/homepage/site/server/settings-store.cjs');
test('atomic settings survive restart, cap history, reject invalid saves and recover', () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'homepage-store-'));
  try {
    const validate = value => {if (!value || typeof value.title !== 'string') throw Error('invalid');};
    const defaults = {title:'Initial'};
    const store = createStore(directory, defaults, validate);
    for (let i = 0; i < 12; i++) store.save({title:String(i)});
    assert.equal(createStore(directory, defaults, validate).read().title, '11');
    assert.equal(JSON.parse(fs.readFileSync(path.join(directory, 'display.json'))).history.length, 10);
    assert.throws(() => store.save({title:5}));
    assert.equal(store.read().title, '11');
    assert.equal(store.undo().title, '10');
    const file = path.join(directory, 'display.json');
    const data = JSON.parse(fs.readFileSync(file)); data.current = {};
    fs.writeFileSync(file, JSON.stringify(data));
    assert.equal(store.read().title, '9');
    assert.throws(() => store.undo());
    fs.writeFileSync(file, 'broken');
    assert.deepEqual(store.read(), defaults);
    assert.match(store.inspect().warning, /破損/);
    assert.throws(() => store.reset());
    assert.throws(() => store.undo());
    assert.throws(() => store.save(defaults));
    assert.equal(fs.readFileSync(file, 'utf8'), 'broken');
    fs.unlinkSync(file);
    fs.mkdirSync(file);
    assert.match(store.inspect().warning, /読めません/);
    assert.throws(() => store.save(defaults));
    fs.rmdirSync(file);
    assert.deepEqual(store.reset(), defaults);
    const saved = {title:'Saved', links:[{id:'navidrome', url:'https://example.invalid/saved'}]};
    store.save(saved);
    for (const url of ['', 'https://example.invalid/default']) {
      const initial = {title:'Initial', links:[{id:'navidrome', url}]};
      assert.deepEqual(createStore(directory, initial, validate).read(), saved);
    }
  } finally {fs.rmSync(directory, {recursive:true, force:true});}
});
