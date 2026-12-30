/*
######################################################################################################################################################
# ファイル   : test_homepage_background.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {inspectWebP, createBackgroundStore} = require('../../../kubernetes/apps/homepage/site/server/background-store.cjs');
const {stripCanvasMetadata} = require('../../../kubernetes/apps/homepage/site/web/image-transfer.js');

// 圧縮部分の復号は別の実画像試験に任せ、保存の故障を小さな模擬chunkで再現する。
function fixture(width = 1, height = 1, extra = []) {
  const body = Buffer.alloc(6); body[0] = 47; body.writeUInt32LE((width - 1) | ((height - 1) << 14), 1);
  const chunks = [['VP8L', body], ...extra].map(([kind, value]) => {
    const header = Buffer.alloc(8); header.write(kind); header.writeUInt32LE(value.length, 4);
    return Buffer.concat([header, value, ...(value.length % 2 ? [Buffer.alloc(1)] : [])]);
  });
  const size = chunks.reduce((sum, chunk) => sum + chunk.length, 4), header = Buffer.alloc(12);
  header.write('RIFF'); header.writeUInt32LE(size, 4); header.write('WEBP', 8);
  return Buffer.concat([header, ...chunks]);
}
test('structure rejects metadata, animation, forged types, truncation and size', () => {
  assert.deepEqual(inspectWebP(fixture(10, 20)), {width:10, height:20});
  for (const kind of ['EXIF', 'XMP ', 'ICCP', 'ANIM', 'ANMF', 'HTML']) assert.throws(() => inspectWebP(fixture(1, 1, [[kind, Buffer.from('metadata')]])));
  assert.throws(() => inspectWebP(fixture(2561, 1)));
  assert.throws(() => inspectWebP(Buffer.alloc(2097153)));
  assert.throws(() => inspectWebP(Buffer.from('<svg/>')));
  assert.throws(() => inspectWebP(fixture().subarray(0, 24)));
  assert.throws(() => inspectWebP(Buffer.concat([fixture(), Buffer.from('trailing')])));
});
test('one image replaces atomically, failure keeps it, deletion resets selection', async () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'homepage-background-'));
  let selected = 'starlit-lake', failDecode = false;
  const settings = {read:() => ({background:selected}), save:value => {selected = value.background;}};
  const decode = async bytes => {if (failDecode) throw Error('bad frame'); return inspectWebP(bytes);};
  try {
    let store = createBackgroundStore(directory, settings, decode);
    await store.replace({webp:fixture().toString('base64')});
    assert.equal(store.selected(), null); selected = 'uploaded'; assert(store.selected());
    await store.replace({webp:fixture(2, 2).toString('base64')});
    assert.deepEqual(fs.readdirSync(directory), ['1.webp']); assert.equal(inspectWebP(store.selected()).width, 2);
    failDecode = true; await assert.rejects(() => store.replace({webp:fixture(3, 3).toString('base64')})); failDecode = false;
    const rename = fs.renameSync;
    try {fs.renameSync = () => {throw Error('disk failure');}; await assert.rejects(() => store.replace({webp:fixture(4, 4).toString('base64')}));}
    finally {fs.renameSync = rename;}
    assert.deepEqual(fs.readdirSync(directory), ['1.webp']); assert.equal(inspectWebP(store.selected()).width, 2);
    store = createBackgroundStore(directory, settings, decode); assert(store.exists());
    fs.writeFileSync(path.join(directory, '1.' + 'a'.repeat(16) + '.tmp'), 'interrupted upload');
    store = createBackgroundStore(directory, settings, decode);
    assert.deepEqual(fs.readdirSync(directory), ['1.webp']);
    store.remove(); assert.equal(selected, 'starlit-lake'); assert.equal(store.selected(), null); assert.deepEqual(fs.readdirSync(directory), []);
  } finally {fs.rmSync(directory, {recursive:true, force:true});}
});

test('browser transfer removes metadata without relaxing the server rejection', () => {
  const original = fixture(10, 20, [['EXIF', Buffer.from('synthetic-location')], ['ICCP', Buffer.from('profile')], ['XMP ', Buffer.from('description')]]);
  assert.throws(() => inspectWebP(original));
  const clean = Buffer.from(stripCanvasMetadata(new Uint8Array(original)));
  assert.deepEqual(inspectWebP(clean), {width:10, height:20});
  assert(!clean.includes(Buffer.from('synthetic-location')));
  assert.throws(() => stripCanvasMetadata(new Uint8Array(Buffer.from('<svg/>'))));
});
