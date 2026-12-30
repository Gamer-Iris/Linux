/*
######################################################################################################################################################
# ファイル   : link-status.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
const http = require('node:http');
const https = require('node:https');

// 本文とLocationを読まず、設定済み宛先へ認証なしのGETを送る。
function probe(target, allowed = require('./probe-targets.json')) {
  return new Promise(resolve => {
    // 配備時に固定した宛先と証明書の検証方法を一組で照合する。
    const endpoint = allowed.find(item => item.url === target.url && (item.noTlsVerify === true) === (target.noTlsVerify === true));
    if (!endpoint) throw Error('target rejected');
    const url = new URL(endpoint.url);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) throw Error('target rejected');
    const request = (url.protocol === 'https:' ? https : http).get(url, {
      headers: {'User-Agent': 'Homepage-Link-Status/1.0', 'Accept': '*/*'},
      rejectUnauthorized: endpoint.noTlsVerify !== true
    }, response => {
      const code = response.statusCode;
      response.destroy();
      resolve(code);
    });
    const timer = setTimeout(() => request.destroy(), 5000);
    request.on('error', () => resolve(null));
    request.on('close', () => clearTimeout(timer));
  });
}

// 応答コードと例外設定から稼働状態を判定する。
function classify(code, exception = []) {
  if (code === 404 || code === 410 || code === null) return 'down';
  if ((code >= 200 && code < 400) || [401, 403, 429].includes(code) || exception.includes(code)) return 'up';
  return 'down';
}

module.exports = {probe, classify};
