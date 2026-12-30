/*
######################################################################################################################################################
# ファイル   : access-keys.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
const https = require('node:https');
const {verifyAccess} = require('./settings-auth.cjs');

// 署名の検証に使う公開鍵を取得する。
function download(url) {
  return new Promise((resolve, reject) => {
    const request = https.get(url, {headers:{'Accept-Encoding':'identity'}}, response => {
      if (response.statusCode !== 200 || response.headers['content-encoding']) {response.destroy(); reject(Error('keys unavailable')); return;}
      const chunks = []; let size = 0;
      response.on('data', chunk => {size += chunk.length; if (size > 131072) request.destroy(Error('keys oversized')); else chunks.push(chunk);});
      response.on('error', reject);
      response.on('end', () => {try {resolve(JSON.parse(Buffer.concat(chunks)));} catch {reject(Error('keys rejected'));}});
    });
    const timeout = setTimeout(() => request.destroy(Error('keys timeout')), 5000);
    request.on('error', reject); request.on('close', () => clearTimeout(timeout));
  });
}

// 固定teamの公開署名鍵を共有し、期限切れや取得失敗では設定を公開しない。
function createAccessVerification(configuration, {fetchKeys = download, now = Date.now} = {}) {
  let cached, until = 0, pending;
  return async token => {
    if (typeof token !== 'string' || token.length > 16384) throw Error('Access required');
    const config = configuration();
    if (!/^[a-z0-9-]+\.cloudflareaccess\.com$/.test(config.teamDomain) || !/^[a-f0-9]{64}$/.test(config.audience)) throw Error('Access configuration unavailable');
    const issuer = 'https://' + config.teamDomain;
    if (!cached || cached.issuer !== issuer || now() >= until) {
      if (!pending) pending = fetchKeys(issuer + '/cdn-cgi/access/certs').then(value => {
        if (!Array.isArray(value.keys) || !value.keys.length || value.keys.length > 20) throw Error('keys rejected');
        cached = {issuer, keys:value.keys}; until = now() + 300000;
      }).finally(() => {pending = null;});
      await pending;
    }
    if (cached.issuer !== issuer) throw Error('Access configuration changed');
    return verifyAccess(token, {issuer, audience:config.audience, keys:cached.keys, now:now()});
  };
}
module.exports = {createAccessVerification};
