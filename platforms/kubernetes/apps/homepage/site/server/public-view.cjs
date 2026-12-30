/*
######################################################################################################################################################
# ファイル   : public-view.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
const http = require('node:http');
const {fontFile} = require('./font-files.cjs');

// 選択中の画像と表示値だけを返し、管理用の状態や内部監視先を渡さない。
function createPublicServer({store, images, defaults, settingsOrigin, status}) {
  const server = http.createServer((request, response) => {
    response.setHeader('Cache-Control', 'no-store'); response.setHeader('X-Content-Type-Options', 'nosniff');
    if (!['GET', 'HEAD'].includes(request.method)) {response.writeHead(405); response.end(); return;}
    let body, type = 'application/json; charset=utf-8';
    const font = fontFile(request.url);
    if (font) {body = font.body; type = font.type;}
    else if (request.url === '/information/config') {
      const current = store.read();
      if (current.background === 'uploaded' && !images.exists()) current.background = defaults.background;
      body = JSON.stringify({...current, location:{name:current.location.name}, settingsURL:settingsOrigin});
    } else if (request.url === '/information/status') body = JSON.stringify(status().map(row =>
      row.checkedAt && Date.now() - Date.parse(row.checkedAt) > 600000 ? {id:row.id, state:'unknown', checkedAt:null} : row));
    else if (request.url === '/information/background') {body = images.selected(); type = 'image/webp';}
    else if (['/images/starlit-lake.webp', '/images/flame-warrior.webp'].includes(request.url)) {
      const selected = store.read().background;
      if (request.url === '/images/' + selected + '.webp') body = images.builtin(selected);
      type = 'image/webp';
    }
    if (!body) {response.writeHead(404); response.end(); return;}
    response.writeHead(200, {'Content-Type':type}); response.end(request.method === 'HEAD' ? '' : body);
  });
  server.requestTimeout = 10000; server.headersTimeout = 5000; server.maxHeadersCount = 30;
  return server;
}
module.exports = {createPublicServer};
