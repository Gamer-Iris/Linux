/*
######################################################################################################################################################
# ファイル   : settings-server.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
const http = require('node:http');
const {fontFile} = require('./font-files.cjs');

// 要求の本文を上限まで読み取る。
function body(request, maximum = 65536) {
  return new Promise((resolve, reject) => {
    const chunks = []; let length = 0;
    request.on('data', chunk => {
      length += chunk.length;
      if (length > maximum) {reject(Error('body limit')); request.destroy();}
      else chunks.push(chunk);
    });
    request.on('error', reject);
    request.on('end', () => {try {resolve(JSON.parse(Buffer.concat(chunks)));} catch {reject(Error('invalid JSON'));}});
  });
}

// 全要求でAccessを先に検証し、設定の読み取りにもパスワードのsessionを要求する。
function createSettingsServer({origin, access, auth, store, defaults, page, geocode, images, icons = [], groups = []}) {
  const limits = new Map();
  // ログインでは認証だけを行い、設定の操作には進まない。
  async function login(request, response, send, sub) {
    const input = await body(request, 4096);
    if (!input || Object.keys(input).join(',') !== 'password' || typeof input.password !== 'string') throw Error('input rejected');
    const result = auth.login(sub, input.password);
    if (!result) {send(401, {error:'確認できませんでした。時間を置いて試してください'}); return;}
    response.setHeader('Set-Cookie', result.cookie);
    send(200, {csrf:result.csrf});
  }
  const beforeSession = new Map([
    ['POST /api/login', login],
    ['GET /api/appearance', (_request, _response, send) => send(200, {font:store.read().font || 'noto'})]
  ]);
  const server = http.createServer(async (request, response) => {
    response.setHeader('Cache-Control', 'no-store');
    response.setHeader('X-Content-Type-Options', 'nosniff');
    response.setHeader('Referrer-Policy', 'no-referrer');
    response.setHeader('Content-Security-Policy', "default-src 'self'; img-src 'self' blob: data:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'");
    const send = (code, value) => {response.writeHead(code, {'Content-Type':'application/json; charset=utf-8'}); response.end(JSON.stringify(value));};
    try {
      const sub = await access(request.headers['cf-access-jwt-assertion']);
      const now = Date.now();
      for (const [key, row] of limits) if (row.until <= now) limits.delete(key);
      if (limits.size > 1000) {send(429, {error:'しばらく待ってください'}); return;}
      const rate = limits.get(sub) || {count:0, until:now + 60000};
      rate.count++; limits.set(sub, rate);
      if (rate.count > 60) {send(429, {error:'しばらく待ってください'}); return;}
      if (request.headers.host !== new URL(origin).host) {send(403, {error:'接続先を確認してください'}); return;}
      const mutation = request.method === 'POST';
      if (mutation && (request.headers.origin !== origin || request.headers['content-type'] !== 'application/json' ||
        (request.headers['sec-fetch-site'] && request.headers['sec-fetch-site'] !== 'same-origin'))) {
        send(403, {error:'同じ設定画面から操作してください'}); return;
      }
      const font = request.method === 'GET' ? fontFile(request.url) : null;
      if (font) {response.writeHead(200, {'Content-Type':font.type}); response.end(font.body); return;}
      const entry = beforeSession.get(request.method + ' ' + request.url);
      if (entry) {await entry(request, response, send, sub); return;}
      if (request.method === 'GET' && ['/', '/settings.js', '/image-transfer.js', '/settings.css'].includes(request.url)) {
        const item = page(request.url);
        response.writeHead(200, {'Content-Type':item.type}); response.end(item.body); return;
      }
      const token = (request.headers.cookie || '').split(';').map(value => value.trim()).find(value => value.startsWith('__Host-homepage='))?.slice(16);
      const session = auth.session(sub, token, mutation ? request.headers['x-csrf-token'] || '' : null);
      if (!session) {send(401, {error:'パスワードを確認してください'}); return;}
      if (request.method === 'GET' && ['/api/background-preview', '/api/background/starlit-lake', '/api/background/flame-warrior'].includes(request.url)) {
        const image = request.url === '/api/background-preview' ? images.preview() : images.builtin(request.url.split('/').at(-1));
        response.writeHead(200, {'Content-Type':'image/webp'}); response.end(image); return;
      }
      if (request.method === 'GET' && request.url === '/api/config') {
        const {current, warning} = store.inspect();
        send(200, {current, warning, defaults, csrf:session.csrf, uploaded:images.exists(), icons, groups}); return;
      }
      if (!mutation) {send(404, {error:'見つかりません'}); return;}
      const input = await body(request, request.url === '/api/background' ? 2800000 : 65536);
      if (['/api/save', '/api/reset', '/api/undo', '/api/background', '/api/background/delete'].includes(request.url)) {
        const {warning} = store.inspect();
        if (warning) {send(409, {error:warning}); return;}
      }
      let result;
      switch (request.url) {
        case '/api/save': result = store.save(input); break;
        case '/api/undo': result = store.undo(); break;
        case '/api/reset': result = store.reset(); break;
        case '/api/preview': store.validate(input); result = input; break;
        case '/api/geocode': result = await geocode(input); break;
        case '/api/background': result = await images.replace(input); break;
        case '/api/background/delete': result = images.remove(); break;
        case '/api/logout': response.setHeader('Set-Cookie', auth.logout(sub, token, session.csrf)); result = {}; break;
        default: send(404, {error:'見つかりません'}); return;
      }
      send(200, {value:result});
    } catch {
      if (!response.headersSent && !response.destroyed) send(403, {error:'確認または保存に失敗しました。現在の設定は画面を開き直して確認してください'});
    }
  });
  server.requestTimeout = 15000;
  server.headersTimeout = 5000;
  server.maxHeadersCount = 40;
  return server;
}
module.exports = {createSettingsServer};
