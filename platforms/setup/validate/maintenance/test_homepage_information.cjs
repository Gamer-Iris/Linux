/*
######################################################################################################################################################
# ファイル   : test_homepage_information.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
const assert = require('node:assert/strict');
const https = require('node:https');
const http = require('node:http');
const {EventEmitter} = require('node:events');
const source = require('../../../kubernetes/apps/homepage/site/server/information.cjs');

// 外部へ接続せず、配備する取得処理へHTTP応答と切断を渡す。
async function main() {
  let checks = 0;
  const ok = value => {assert.ok(value); checks++;};
  const reject = (fn) => {assert.throws(fn); checks++;};
  ok(source.plain('<b>hello</b>') === 'hello');
  ok(source.plain('x'.repeat(1000)).length === 200);
  ok(source.plain('news&#45;title &amp; item') === 'news-title & item');
  ok(source.news(Buffer.from('<item><link>https://www.4gamer.net/news/a&#45;b/</link></item>'))[0].url === 'https://www.4gamer.net/news/a-b/');
  ok(source.articleImage === undefined);
  reject(() => source.news(Buffer.from('<!DOCTYPE rss><rss/>')));
  reject(() => source.news(Buffer.from('<!ENTITY x "bad">')));
  reject(() => source.news(Buffer.from('<item><link>http://www.4gamer.net/</link></item>')));
  reject(() => source.news(Buffer.from('<item><link>https://127.0.0.1/</link></item>')));
  ok(source.news(Buffer.from('<item><title><![CDATA[<script>bad</script>]]></title><link>https://www.4gamer.net/news/1/</link></item>'))[0].title === 'bad');
  ok(source.news(Buffer.from('<item><link>https://www.4gamer.net/</link></item>'.repeat(20))).length === 5);
  reject(() => source.holidays(Buffer.from('empty')));
  ok(source.holidays(Buffer.from('date,name\n2027/1/1,holiday'))['2027-01-01'] === 'holiday');
  const forecast = {current: {temperature_2m: 12, private: 'sentinel'}, daily: {time: Array.from({length: 7}, (_, i) => `2027-01-0${i + 1}`)}};
  const weather = source.weather(JSON.stringify(forecast));
  ok(weather.daily.length === 7);
  ok(!JSON.stringify(weather).includes('sentinel'));
  reject(() => source.weather('{'));
  reject(() => source.weather(JSON.stringify({daily: {time: ['invalid']}})));
  reject(() => source.createServer({latitude: 91, longitude: 0}));
  for (const address of ['http://www.4gamer.net/', 'https://127.0.0.1/', 'https://user@www.4gamer.net/']) {
    await assert.rejects(source.fetchBounded(address)); checks++;
  }
  const original = https.get;
  let articleRequests = 0;
  https.get = () => {
    articleRequests++;
    const request = new EventEmitter();
    request.destroy = error => request.emit('error', error);
    process.nextTick(() => {request.emit('error', Error('synthetic')); request.emit('close');});
    return request;
  };
  ok((await source.illustratedNews(Buffer.from('<item><link>https://www.4gamer.net/news/example/</link></item>')))[0].image === null);
  ok(articleRequests === 0);
  const server = source.createServer({latitude: 0, longitude: 0});
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const request = path => new Promise((resolve, rejectPromise) => {
    http.get({hostname: '127.0.0.1', port: server.address().port, path}, response => {
      let body = '';
      response.on('data', chunk => {body += chunk;});
      response.on('end', () => resolve({code: response.statusCode, body}));
    }).on('error', rejectPromise);
  });
  try {
    ok((await request('/information/news?url=https://example.invalid')).code === 404);
    const result = await request('/information/weather');
    ok(result.code === 200 && JSON.parse(result.body).stale === true && JSON.parse(result.body).value === null);
  } finally {
    https.get = original;
    await new Promise(resolve => server.close(resolve));
  }
  console.log('checks=' + checks);
}
main().catch(() => {console.error('Homepage information test failed'); process.exitCode = 1;});
