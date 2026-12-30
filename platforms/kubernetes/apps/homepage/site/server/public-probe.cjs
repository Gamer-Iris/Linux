/*
######################################################################################################################################################
# ファイル   : public-probe.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
const dns = require('node:dns').promises;
const net = require('node:net');
const https = require('node:https');

// 接続先のIPアドレスが公開範囲にあるかを調べる。
function publicAddress(address) {
  if (net.isIP(address) === 4) {
    const [a, b, c] = address.split('.').map(Number);
    return !(a === 0 || a === 10 || a === 127 || a >= 224 || (a === 100 && b >= 64 && b <= 127) ||
      (a === 169 && b === 254) || (a === 172 && b >= 16 && b <= 31) || (a === 192 && (b === 168 || b === 0 || (b === 88 && c === 99))) ||
      (a === 198 && (b === 18 || b === 19 || (b === 51 && c === 100))) || (a === 203 && b === 0 && c === 113));
  }
  // IPv4を埋め込んだ形式と予約範囲を通さず、通常のglobal unicastに限定する。
  if (net.isIP(address) !== 6 || address.includes('.')) return false;
  const pieces = address.toLowerCase().split('::');
  const left = pieces[0] ? pieces[0].split(':') : [], right = pieces[1] ? pieces[1].split(':') : [];
  const parts = pieces.length === 1 ? left : [...left, ...Array(8 - left.length - right.length).fill('0'), ...right];
  const first = parseInt(parts[0], 16), second = parseInt(parts[1], 16);
  return first >= 0x2000 && first <= 0x3fff && first !== 0x2002 && !(first === 0x2001 && (second < 0x200 || second === 0xdb8)) && !(first === 0x3fff && second < 0x1000);
}

// 全回答を検査して選んだIPへ固定し、転送は追わず内部へ接続しない。
async function publicProbe(address, {lookup = dns.lookup, get = https.get} = {}) {
  let url;
  try {url = new URL(address);} catch {return {excluded:true};}
  if (url.protocol !== 'https:' || url.username || url.password || (url.port && url.port !== '443')) return {excluded:true};
  const hostname = url.hostname.replace(/^\[|\]$/g, '');
  let answers;
  let deadline;
  try {answers = net.isIP(hostname) ? [{address:hostname, family:net.isIP(hostname)}] : await Promise.race([
    lookup(hostname, {all:true, verbatim:true}), new Promise((_, reject) => {deadline = setTimeout(() => reject(Error('DNS timeout')), 5000);})
  ]);}
  catch {return {code:null};}
  finally {clearTimeout(deadline);}
  if (!answers.length || answers.some(row => !publicAddress(row.address))) return {excluded:true};
  const selected = answers[0];
  return new Promise(resolve => {
    const request = get(url, {agent:false, headers:{'User-Agent':'Homepage-Link-Status/1.0'},
      lookup:(_host, options, callback) => options.all ? callback(null, [selected]) : callback(null, selected.address, selected.family)}, response => {
      response.destroy(); resolve({code:response.statusCode});
    });
    const timer = setTimeout(() => request.destroy(), 5000);
    request.on('error', () => resolve({code:null}));
    request.on('close', () => clearTimeout(timer));
  });
}
module.exports = {publicAddress, publicProbe};
