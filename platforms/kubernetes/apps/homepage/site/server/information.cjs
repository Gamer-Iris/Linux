/*
######################################################################################################################################################
# ファイル   : information.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
const https = require('node:https');
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const CACHE = new Map();
const FEED = 'https://www.4gamer.net/rss/index.xml';
const HOLIDAYS = 'https://www8.cao.go.jp/chosei/shukujitsu/syukujitsu.csv';
const CONDITIONAL = new Map();
const HOSTS = new Set(['gihyo.jp', 'api.open-meteo.com', 'geocoding-api.open-meteo.com', 'www.4gamer.net', 'www8.cao.go.jp']);

// 取得先を固定し、圧縮・転送・過大応答・時間切れを拒否する。
function fetchBounded(address, maximum = 1048576) {
  return new Promise((resolve, reject) => {
    const url = new URL(address);
    if (url.protocol !== 'https:' || !HOSTS.has(url.hostname) || url.username || url.password || url.port) {
      reject(new Error('source rejected'));
      return;
    }
    const previous = CONDITIONAL.get(address);
    const headers = {'Accept-Encoding':'identity', 'User-Agent':'Homepage-Information'};
    if(previous?.etag) headers['If-None-Match']=previous.etag;
    if(previous?.modified) headers['If-Modified-Since']=previous.modified;
    const request = https.get(url, {headers}, response => {
      const chunks = [];
      let length = 0;
      if(response.statusCode===304 && previous) {response.resume();resolve(previous.body);return;}
      if (response.statusCode !== 200 || response.headers['content-encoding']) {
        response.resume();
        reject(new Error('response rejected'));
        return;
      }
      response.on('data', chunk => {
        length += chunk.length;
        if (length > maximum) request.destroy(new Error('size exceeded'));
        else chunks.push(chunk);
      });
      response.on('error', reject);
      response.on('end', () => {if(length>maximum)return;const body=Buffer.concat(chunks);if(address===FEED || address==='https://gihyo.jp/feed/rss2')CONDITIONAL.set(address,{body,etag:response.headers.etag,modified:response.headers['last-modified']});resolve(body);});
    });
    const timer = setTimeout(() => request.destroy(new Error('deadline')), 7000);
    request.on('close', () => clearTimeout(timer));
    request.on('error', reject);
  });
}

// 外部の文字列はHTMLとして扱わず、表示に必要な長さだけを残す。
function plain(value, size = 200) {
  const entities = {amp: '&', lt: '<', gt: '>', quot: '"', apos: "'"};
  const decoded = String(value || '').replaceAll('<![CDATA[', '').replaceAll(']]>', '').replace(/&(#x[0-9a-f]+|#\d+|amp|lt|gt|quot|apos);/gi, (match, code) => {
    if (!code.startsWith('#')) return entities[code.toLowerCase()];
    const number = code[1].toLowerCase() === 'x' ? parseInt(code.slice(2), 16) : Number(code.slice(1));
    return Number.isInteger(number) && number >= 32 && number <= 0x10ffff && !(number >= 0xd800 && number <= 0xdfff) ? String.fromCodePoint(number) : '';
  });
  // 内側のタグを除いた後に現れるタグも、先頭から一度の走査で取り除く。
  const text = [], openings = [];
  for (const ch of decoded) {
    if (ch === '<') openings.push(text.length);
    if (ch === '>' && openings.length) text.length = openings.pop();
    else text.push(ch);
  }
  return text.join('').slice(0, size);
}

// RSSの宣言を拒否し、リンク先を配信元に限定して5件だけ返す。
function news(raw, source = '4Gamer') {
  const text = raw.toString('utf8');
  if (/<!DOCTYPE|<!ENTITY/i.test(text)) throw new Error('declaration rejected');
  const entries = [];
  let start = -1;
  for (const tag of text.matchAll(/<item\b[^<>]*>|<\/item>/gi)) {
    if (tag[0][1] !== '/') {
      if (start !== -1) throw Error('nested item');
      start = tag.index + tag[0].length;
    } else {
      if (start === -1) throw Error('unexpected end');
      entries.push(text.slice(start, tag.index));
      start = -1;
      if (entries.length === 5) break;
    }
  }
  if (start !== -1) throw Error('incomplete item');
  return entries.map(item => {
    const field = name => plain(item.match(new RegExp('<' + name + '\\b[^<>]*>([\\s\\S]*?)</' + name + '>', 'i'))?.[1]);
    const link = new URL(field('link'));
    if (link.protocol !== 'https:' || link.hostname !== (source==='gihyo.jp'?'gihyo.jp':'www.4gamer.net') || link.username || link.password || link.port) throw new Error('link rejected');
    const date = new Date(field('pubDate') || field('dc:date'));
    const candidate = item.match(/<img\b[^<>]*\bsrc=["'](https:\/\/www\.4gamer\.net\/[^"'\s<>]+)["']/i)?.[1];
    return {title: field('title'), url: link.href, date: Number.isFinite(+date) ? date.toISOString() : null, source, imageSource: source==='gihyo.jp'?null:candidate || null};
  });
}

// 記事の画像だけを小さい応答に限って取得し、SVGや任意URLの中継を作らない。
async function illustratedNews(raw) {
  return Promise.all(news(raw).map(async ({imageSource, ...item}) => {
    let image = null;
    if (imageSource) {
      try {
        const url = new URL(imageSource);
        if (url.hostname !== 'www.4gamer.net' || url.search || url.hash) throw Error('image rejected');
        const body = await fetchBounded(url.href, 131072);
        const kind = body.subarray(0, 3).equals(Buffer.from([255, 216, 255])) ? 'jpeg' : body.subarray(0, 8).equals(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10])) ? 'png' : null;
        if (kind) image = 'data:image/' + kind + ';base64,' + body.toString('base64');
      } catch { /* 画像の失敗で記事の見出しを消さない。 */ }
    }
    return {...item, image};
  }));
}

// 日付の書式を確認し、公式CSVに載る祝日だけを採用する。
function holidays(raw) {
  const text = new TextDecoder('shift_jis', {fatal: true}).decode(raw);
  const days = {};
  for (const line of text.split(/\r?\n/).slice(1, 10000)) {
    const match = line.match(/^(\d{4})\/(\d{1,2})\/(\d{1,2}),([^,]{1,80})$/);
    if (match) days[`${match[1]}-${match[2].padStart(2, '0')}-${match[3].padStart(2, '0')}`] = plain(match[4]);
  }
  if (!Object.keys(days).length) throw new Error('empty calendar');
  return days;
}

// 数値と配列長を限定し、外部APIの未使用フィールドを公開しない。
function weather(raw) {
  const data = JSON.parse(raw);
  const numeric = value => typeof value === 'number' && Number.isFinite(value) ? value : null;
  const current = {};
  for (const name of ['temperature_2m', 'relative_humidity_2m', 'wind_speed_10m', 'weather_code', 'is_day']) current[name] = numeric(data.current?.[name]);
  const daily = [];
  for (let i = 0; i < Math.min(7, data.daily?.time?.length || 0); i++) {
    const date = data.daily.time[i];
    if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) throw new Error('date rejected');
    const row = {date};
    for (const name of ['temperature_2m_max', 'temperature_2m_min', 'precipitation_probability_max', 'weather_code']) row[name] = numeric(data.daily[name]?.[i]);
    daily.push(row);
  }
  if (daily.length !== 7) throw new Error('incomplete forecast');
  return {current, daily};
}

// 同時取得を1つにまとめ、失敗時は最後の成功値と古いことを返す。
async function cached(name, address, parse, ttl) {
  const entry = CACHE.get(name) || {value: null, at: 0, pending: null};
  CACHE.set(name, entry);
  if (Date.now() - (entry.attempt || entry.at) < ttl) return {value: entry.value, at: entry.at, stale: !!entry.failed};
  if (!entry.pending) {entry.attempt=Date.now();entry.pending = fetchBounded(address).then(async raw => {
    entry.failed=false;
    entry.value = await parse(raw);
    entry.at = Date.now();
    return {value: entry.value, at: entry.at, stale: false};
  }).catch(() => {entry.failed=true;return {value:entry.value,at:entry.at || null,stale:true};}).finally(() => {entry.pending = null;});}
  return entry.pending;
}

// 配信元ごとの枠を確保し、一方が欠けた場合は残る配信元で補う。
function combineNews(game, technology, choice='both') {
  const a=choice==='gihyo'?[]:game, b=choice==='4gamer'?[]:technology;
  const selected=[...a.slice(0,choice==='both'?3:5),...b.slice(0,choice==='both'?2:5)];
  for(const item of [...a,...b]) if(selected.length<5&&!selected.includes(item))selected.push(item);
  return selected.sort((x,y)=>(Date.parse(y.date)||0)-(Date.parse(x.date)||0));
}
// 指定された配信元のニュースをまとめる。
async function newsResult(choice='both') {
  const empty={value:[],at:null,stale:false};
  const [game,it]=await Promise.all([
    choice==='gihyo'?empty:cached(FEED,FEED,illustratedNews,1800000),
    choice==='4gamer'?empty:cached('gihyo','https://gihyo.jp/feed/rss2',raw=>news(raw,'gihyo.jp').map(({imageSource,...item})=>({...item,image:null})),1800000)
  ]);
  const available = (game.value?.length && !game.stale) || (it.value?.length && !it.stale);
  return {value:combineNews(available&&game.stale?[]:game.value||[],available&&it.stale?[]:it.value||[],choice),at:Math.max(game.at||0,it.at||0)||null,stale:game.stale||it.stale};
}

// URL入力を受け取らず、公開可能な3種類の情報だけを提供する。
function createServer(configuration, selection = () => 'both') {
  const routesForLocation = () => {
  const {latitude, longitude} = typeof configuration === 'function' ? configuration() : configuration;
  if (!Number.isFinite(latitude) || Math.abs(latitude) > 90 || !Number.isFinite(longitude) || Math.abs(longitude) > 180) throw new Error('location invalid');
  const forecast = new URL('https://api.open-meteo.com/v1/forecast');
  forecast.search = new URLSearchParams({latitude, longitude, timezone: 'auto', wind_speed_unit: 'ms', forecast_days: 7,
    current: 'temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code,is_day',
    daily: 'temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code'}).toString();
  const routes = {'/information/weather': [forecast.href, weather, 1800000], '/information/news': [FEED, illustratedNews, 1800000], '/information/holidays': [HOLIDAYS, holidays, 86400000]};
  return routes;
  };
  routesForLocation();
  const server = http.createServer(async (request, response) => {
    const routes = routesForLocation();
    response.setHeader('X-Content-Type-Options', 'nosniff');
    response.setHeader('Cache-Control', 'no-store');
    if (!['GET', 'HEAD'].includes(request.method) || !Object.hasOwn(routes, request.url)) {
      response.writeHead(404, {'Content-Type': 'text/plain'});
      response.end('Not found');
      return;
    }
    const [address, parse, ttl] = routes[request.url];
    const body = JSON.stringify(request.url==='/information/news'?await newsResult(selection()):await cached(address,address,parse,ttl));
    response.writeHead(200, {'Content-Type': 'application/json; charset=utf-8'});
    response.end(request.method === 'HEAD' ? '' : body);
  });
  const refresh = () => Promise.all([newsResult(selection()),...Object.entries(routesForLocation()).filter(([key])=>key!=='/information/news').map(([, [address,parse,ttl]])=>cached(address,address,parse,ttl))]);
  const timer = setInterval(() => refresh().catch(() => {}), 1800000);
  server.once('listening', () => refresh().catch(() => {}));
  server.once('close', () => clearInterval(timer));
  server.requestTimeout = 10000; server.headersTimeout = 5000; server.maxHeadersCount = 30;
  return server;
}

module.exports = {combineNews, newsResult, news, holidays, weather, plain, createServer, fetchBounded, illustratedNews};
if (require.main === module) {
  const config = JSON.parse(fs.readFileSync('/configuration/location.json', 'utf8'));
  const server = createServer(config);
  server.requestTimeout = 10000;
  server.headersTimeout = 5000;
  server.maxHeadersCount = 30;
  server.listen(9000, '0.0.0.0');
}
