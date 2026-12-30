/*
######################################################################################################################################################
# ファイル   : test_homepage_weather_news.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
// 天気とニュースの取得、変換と再利用を検査する。
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const info=require('../../../kubernetes/apps/homepage/site/server/information.cjs');
test('RSS rejects incomplete and nested items without searching the same text again', () => {
  assert.throws(() => info.news(Buffer.from('<item>'.repeat(128))));
  assert.throws(() => info.news(Buffer.from('<item><link>https://www.4gamer.net/</link><item></item></item>')));
  assert.equal(info.plain('a &lt;b&gt;test&lt;/b&gt;'), 'a test');
  assert.equal(info.plain('a<sc<b>ript>b</sc</b>ript>c'), 'abc');
  assert.equal(info.plain('&lt;x&lt;i&gt;y&gt;news', 3), 'new');
  assert.equal(info.plain('a < b'), 'a < b');
  assert.equal(info.plain('<'.repeat(10000) + 'tag' + '>'.repeat(10000) + 'ok'), 'ok');
});
test('official codes, humidity boundaries and two-digit dates',()=>{
  const text=fs.readFileSync(path.join(__dirname,'../../../kubernetes/apps/homepage/site/web/custom.js'),'utf8');
  const source=text.slice(text.indexOf('  const weatherKind ='),text.indexOf('  function showWeather'));
  const context={};vm.createContext(context);vm.runInContext(source+';this.kind=weatherKind;this.humidity=humidityState;this.date=twoDigitDate;',context);
  for(const code of [0,1,2,3,45,48,51,53,55,56,57,61,63,65,66,67,71,73,75,77,80,81,82,85,86,95,96,99])assert.notEqual(context.kind(code),'未取得');
  assert.equal(context.kind(10),'未取得');
  assert.deepEqual([39,40,70,71,null].map(context.humidity),['乾燥','ふつう','ふつう','高い','未取得']);
  assert.equal(context.date(new Date('2027-01-01T00:00:00Z')),'01/01（金）');
});
test('news quotas, fallback, selection and no gihyo images or body',()=>{
  const rows=source=>Array.from({length:5},(_,i)=>({source,date:`2027-01-0${9-i}`,url:source+i}));
  const game=rows('4Gamer'),it=rows('gihyo.jp');
  const mixed=info.combineNews(game,it);assert.equal(mixed.length,5);assert.equal(mixed.filter(x=>x.source==='4Gamer').length,3);
  assert.equal(info.combineNews([],it).length,5);assert.equal(info.combineNews(game,[]).length,5);
  assert(info.combineNews(game,it,'gihyo').every(x=>x.source==='gihyo.jp'));
  const raw=Buffer.from('<item><title>IT</title><link>https://gihyo.jp/article/1</link><description>PRIVATE BODY</description><img src="https://gihyo.jp/a.png"/></item>'.repeat(970));
  const items=info.news(raw,'gihyo.jp');assert.equal(items.length,5);assert(items.every(x=>x.imageSource===null));assert(!JSON.stringify(items).includes('PRIVATE BODY'));
  assert.throws(()=>info.news(Buffer.from('<item><link>https://127.0.0.1/</link></item>'),'gihyo.jp'));
});
test('RSS conditional requests reuse only a successful bounded body',async()=>{
  const https=require('node:https'),{EventEmitter}=require('node:events');
  const original=https.get;let calls=0;
  https.get=(url,options,callback)=>{
    const request=new EventEmitter();request.destroy=error=>request.emit('error',error);
    process.nextTick(()=>{
      calls++;const response=new EventEmitter();response.resume=()=>{};
      response.headers={etag:'"fixture"'};response.statusCode=calls===1?200:304;
      if(calls===2)assert.equal(options.headers['If-None-Match'],'"fixture"');
      callback(response);
      if(calls===1){response.emit('data',Buffer.from('<rss/>'));response.emit('end');}
      request.emit('close');
    });return request;
  };
  try {const first=await info.fetchBounded('https://gihyo.jp/feed/rss2');const next=await info.fetchBounded('https://gihyo.jp/feed/rss2');assert(first.equals(next));assert.equal(calls,2);}
  finally {https.get=original;}
});
test('thirty-minute shared cache preserves old news when both sources fail',async()=>{
  const https=require('node:https'),{EventEmitter}=require('node:events');
  const original=https.get,clock=Date.now;let now=clock(),mode='ok',calls=0;Date.now=()=>now;
  https.get=(url,options,callback)=>{
    const request=new EventEmitter();request.destroy=error=>request.emit('error',error);
    process.nextTick(()=>{
      calls++;
      if(mode==='fail'||mode==='game-only'&&url.hostname==='gihyo.jp'){request.emit('error',Error('offline'));request.emit('close');return;}
      const response=new EventEmitter();response.headers={};response.statusCode=200;response.resume=()=>{};callback(response);
      response.emit('data',Buffer.from(Array.from({length:5},(_,i)=>`<item><title>News ${i}</title><link>https://${url.hostname}/article/${i}</link><pubDate>2027-01-0${9-i}T00:00:00Z</pubDate></item>`).join('')));response.emit('end');request.emit('close');
    });return request;
  };
  try {
    const first=await info.newsResult();assert.equal(first.value.length,5);assert.equal(calls,2);
    await info.newsResult();assert.equal(calls,2);
    mode='fail';now+=1800001;const old=await info.newsResult();assert.deepEqual(old.value,first.value);assert(old.stale);
    await info.newsResult();assert.equal(calls,4);
    mode='game-only';now+=1800001;const fallback=await info.newsResult();assert.equal(fallback.value.length,5);assert(fallback.value.every(x=>x.source==='4Gamer'));
  } finally {https.get=original;Date.now=clock;}
});
