/*
######################################################################################################################################################
# ファイル   : test_homepage_fonts.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
// 書体の選択と公開できるファイルの範囲を検査する。
const test = require('node:test'), assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), os = require('node:os');
const crypto = require('node:crypto');
const site = path.resolve(__dirname, '../../../kubernetes/apps/homepage/site');
const {validateDisplay} = require(path.join(site,'server/settings-schema.cjs'));
const {createStore} = require(path.join(site,'server/settings-store.cjs'));
const {fontFile} = require(path.join(site,'server/font-files.cjs'));
test('font selection persists, undo/reset and legacy normalization retain settings', () => {
  const defaults={title:'test',subtitle:'test',background:'starlit-lake',positionDesktop:'center',positionMobile:'center',darkness:20,location:{name:'test',latitude:0,longitude:0},timezone:'UTC',refreshMinutes:30,newsFeed:'both',links:[]};
  const folder=fs.mkdtempSync(path.join(os.tmpdir(),'homepage-fonts-'));
  try {
    const store=()=>createStore(folder,structuredClone(defaults),v=>validateDisplay(v,[],[]));
    for(const font of ['noto','maru','game','story','dot','system']) {
      const value={...store().read(),font,positionDesktop:'left',positionMobile:'bottom'};
      store().save(value);assert.deepEqual(store().read(),value);
    }
    assert.throws(()=>store().save({...store().read(),font:'unapproved'}));
    assert.equal(store().undo().font,'dot');assert.equal(store().reset().font,'noto');
    fs.writeFileSync(path.join(folder,'display.json'),JSON.stringify({current:{...defaults,title:'legacy'},history:[]}));
    assert.equal(store().read().title,'legacy');assert.equal(store().read().font,'noto');
  } finally {fs.rmSync(folder,{recursive:true,force:true});}
});
test('only listed WOFF2 are served and distributed bytes match manifest',()=>{
  const directory=path.join(site,'fonts'),manifest=JSON.parse(fontFile('/fonts/fonts.json',directory).body);
  for(const rows of Object.values(manifest))for(const row of rows){const file=fontFile('/fonts/'+row.file,directory);assert.equal(file.type,'font/woff2');assert.equal(file.body.subarray(0,4).toString(),'wOF2');assert.equal(file.body.length,row.bytes);assert.equal(crypto.createHash('sha256').update(file.body).digest('hex'),row.sha256);}
  for(const url of ['/fonts/../runtime.cjs','/fonts/noto-999.woff2','/fonts/noto-0.woff2?x=1','/fonts/noto-OFL.txt'])assert.equal(fontFile(url,directory),null);
});
