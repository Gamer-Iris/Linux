/*
######################################################################################################################################################
# ファイル   : settings-auth.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const {atomic} = require('./settings-store.cjs');

// 二つの値を照合する。
function same(left, right) {
  const a = Buffer.from(left), b = Buffer.from(right);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

// 署名鍵は管理したteamの公開鍵だけを受け取り、token内のURLを参照しない。
function verifyAccess(token, {issuer, audience, keys, now = Date.now()}) {
  if (typeof token !== 'string' || token.length > 16384) throw Error('Access required');
  const parts = token.split('.');
  if (parts.length !== 3 || parts.some(part => !/^[A-Za-z0-9_-]+$/.test(part))) throw Error('Access required');
  const header = JSON.parse(Buffer.from(parts[0], 'base64url'));
  const claims = JSON.parse(Buffer.from(parts[1], 'base64url'));
  if (header.alg !== 'RS256' || header.crit || header.jku || header.jwk || header.x5u) throw Error('Access required');
  const key = keys.find(item => item.kid === header.kid && item.kty === 'RSA' && (!item.use || item.use === 'sig'));
  if (!key || !crypto.verify('RSA-SHA256', Buffer.from(parts[0] + '.' + parts[1]),
    crypto.createPublicKey({key, format:'jwk'}), Buffer.from(parts[2], 'base64url'))) throw Error('Access required');
  const audiences = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
  if (claims.iss !== issuer || !audiences.includes(audience) || typeof claims.sub !== 'string' || !claims.sub || claims.sub.length > 256 ||
    !Number.isFinite(claims.exp) || claims.exp * 1000 <= now || !Number.isFinite(claims.iat) || claims.iat * 1000 > now ||
    (claims.nbf !== undefined && (!Number.isFinite(claims.nbf) || claims.nbf * 1000 > now))) throw Error('Access required');
  return claims.sub;
}

// 入力したパスワードを保存済みの検証情報と照合する。
function passwordMatches(value, stored) {
  if (typeof value !== 'string' || value.length > 1024) return false;
  const [scheme, salt, digest] = stored.split('$');
  if (scheme !== 'scrypt' || !/^[a-f0-9]{32}$/.test(salt) || !/^[a-f0-9]{128}$/.test(digest)) throw Error('password configuration rejected');
  return same(crypto.scryptSync(value, Buffer.from(salt, 'hex'), 64, {N:32768, r:8, p:1, maxmem:67108864}), Buffer.from(digest, 'hex'));
}

// 永続化する状態には失敗回数と時刻だけを保存し、入力したパスワードを残さない。
function createAuth(directory, credentials, now = Date.now) {
  fs.mkdirSync(directory, {recursive:true, mode:0o700});
  const file = path.join(directory, 'authentication.json');
  const credential = () => {
    const value = credentials();
    if (!/^[a-f0-9]{64}$/.test(value.sessionKey)) throw Error('session configuration rejected');
    return value;
  };
  const read = () => {
    try {
      const state = JSON.parse(fs.readFileSync(file, 'utf8'));
      if (!state.sessions || !state.failures) throw Error('authentication state rejected');
      return state;
    } catch (error) {
      if (error.code !== 'ENOENT') throw Error('authentication state unavailable');
      return {sessions:{}, failures:{}};
    }
  };
  const owner = sub => crypto.createHash('sha256').update(sub).digest('hex');
  const revision = value => crypto.createHash('sha256').update(value.passwordHash + value.sessionKey).digest('hex');
  const cookie = value => '__Host-homepage=' + value + '; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=43200';
  return {
    login(sub, password) {
      const state = read(), key = owner(sub), secret = credential(), timestamp = now();
      const failure = state.failures[key] || {count:0, until:0};
      if (timestamp < failure.until) return null;
      if (!passwordMatches(password, secret.passwordHash)) {
        failure.count++;
        failure.until = timestamp + (failure.count < 5 ? 0 : Math.min(3600000, 30000 * 2 ** Math.min(10, failure.count - 5)));
        state.failures[key] = failure; atomic(file, state); return null;
      }
      delete state.failures[key];
      for (const [id, row] of Object.entries(state.sessions)) if (timestamp - row.last >= 1800000 || timestamp - row.created >= 43200000) delete state.sessions[id];
      if (Object.keys(state.sessions).length >= 100) throw Error('session limit');
      const id = crypto.randomBytes(32).toString('hex'), csrf = crypto.randomBytes(32).toString('hex');
      state.sessions[id] = {owner:key, created:timestamp, last:timestamp, revision:revision(secret), csrf};
      atomic(file, state);
      const signature = crypto.createHmac('sha256', Buffer.from(secret.sessionKey, 'hex')).update(id).digest('hex');
      return {cookie:cookie(id + '.' + signature), csrf};
    },
    session(sub, token, csrf = null) {
      if (typeof token !== 'string' || !/^[a-f0-9]{64}\.[a-f0-9]{64}$/.test(token)) return null;
      const [id, signature] = token.split('.'), secret = credential();
      const expected = crypto.createHmac('sha256', Buffer.from(secret.sessionKey, 'hex')).update(id).digest('hex');
      if (!same(signature, expected)) return null;
      const state = read(), row = state.sessions[id], timestamp = now();
      if (!row || row.owner !== owner(sub) || row.revision !== revision(secret) || timestamp - row.last >= 1800000 || timestamp - row.created >= 43200000 ||
        (csrf !== null && !same(String(csrf), row.csrf))) return null;
      row.last = timestamp; atomic(file, state);
      return {id, csrf:row.csrf};
    },
    logout(sub, token, csrf) {
      const session = this.session(sub, token, csrf);
      if (!session) return null;
      const state = read(); delete state.sessions[session.id]; atomic(file, state);
      return '__Host-homepage=; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=0';
    }
  };
}
module.exports = {verifyAccess, passwordMatches, createAuth};
