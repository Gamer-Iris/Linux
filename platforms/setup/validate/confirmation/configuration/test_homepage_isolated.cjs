/*
######################################################################################################################################################
# ファイル   : test_homepage_isolated.cjs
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
const {exercise} = require('../../../confirmation/configuration/confirmation_homepage_worker.cjs');

// PCでは画像ライブラリだけを模擬し、実機ではコンテナのsharpを使う。
function decoder(mode, observed) {
  return value => ({
    raw() {return this;}, webp() {return this;},
    async toBuffer(options) {
      if (options) {
        if (mode === 'decode-failure' || value.length === 30) throw Error('fixture');
        const bits = value.readUInt32LE(21);
        observed.add([value.length, (bits & 16383) + 1, ((bits >>> 14) & 16383) + 1].join('/'));
        return {info:{width:mode === 'different' ? 17 : (bits & 16383) + 1, height:((bits >>> 14) & 16383) + 1}};
      }
      const bytes = Buffer.alloc(26);
      bytes.write('RIFF'); bytes.writeUInt32LE(18, 4); bytes.write('WEBPVP8L', 8);
      bytes.writeUInt32LE(5, 16); bytes[20] = 47;
      bytes.writeUInt32LE((value.create.width - 1) | ((value.create.height - 1) << 14) | (value.create.background === '#123456' ? 1 << 28 : 0), 21);
      return bytes;
    }
  });
}
for (const mode of ['normal', 'different', 'decode-failure', 'unreadable', 'interrupted', 'persisted-difference']) {
  test('isolated worker ' + mode + ' and cleanup', async () => {
    const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'homepage-isolated-'));
    const configuration = path.join(folder, 'config.json'), directory = path.join(folder, 'data');
    fs.mkdirSync(directory);
    const display = {title:'Initial', subtitle:'Fixture', background:'starlit-lake', positionDesktop:'center', positionMobile:'center', darkness:20, location:{name:'Fixture', latitude:0, longitude:0}, timezone:'Asia/Tokyo', refreshMinutes:5, newsFeed:'both', links:[]};
    fs.writeFileSync(configuration, mode === 'unreadable' ? 'broken' : JSON.stringify({display, icons:[], groups:[]}));
    if (mode === 'interrupted') fs.mkdirSync(path.join(directory, '1.webp'));
    const observed = new Set();
    const args = ['save', 'a'.repeat(32), path.resolve(__dirname, '../../../../kubernetes/apps/homepage/site/server'), directory, configuration, decoder(mode, observed)];
    try {
      if (['different', 'decode-failure', 'unreadable', 'interrupted'].includes(mode)) await assert.rejects(exercise(...args));
      else {
        const result = await exercise(...args);
        assert.equal(result.checks.boundaries, true);
        for (const entry of ['2097152/16/16', '2097153/16/16', '26/2560/2560', '26/2561/16', '26/16/2561']) assert.ok(observed.has(entry));
        assert.equal(result.checks.audience, true);
        assert.ok(Object.values(result.checks).every(value => value === true));
        args[0] = 'reopen';
        if (mode === 'persisted-difference') {
          fs.writeFileSync(path.join(directory, '1.webp'), 'different');
          await assert.rejects(exercise(...args));
        } else assert.equal((await exercise(...args)).checks.persisted, true);
      }
      assert.equal(fs.readdirSync(directory).filter(name => name.endsWith('.tmp')).length, 0);
    } finally {fs.rmSync(folder, {recursive:true, force:true});}
    assert.equal(fs.existsSync(folder), false);
  });
}
