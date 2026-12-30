/*
######################################################################################################################################################
# ファイル   : test_homepage_auth.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
// 署名、認証失敗時の待機とセッションの有効条件を検査する。
const test = require('node:test');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {verifyAccess, createAuth} = require('../../../kubernetes/apps/homepage/site/server/settings-auth.cjs');
test('Access requires a trusted signature, audience and time window', () => {
  const {privateKey, publicKey} = crypto.generateKeyPairSync('rsa', {modulusLength:2048});
  const jwk = {...publicKey.export({format:'jwk'}), kid:'test', use:'sig'};
  const options = {issuer:'https://example.cloudflareaccess.com', audience:'example', keys:[jwk], now:100000};
  const sign = (claims, header = {alg:'RS256', kid:'test'}) => {
    const message = [header, claims].map(value => Buffer.from(JSON.stringify(value)).toString('base64url')).join('.');
    return message + '.' + crypto.sign('RSA-SHA256', Buffer.from(message), privateKey).toString('base64url');
  };
  const claims = {iss:options.issuer, aud:['example'], sub:'owner', iat:90, exp:200};
  assert.equal(verifyAccess(sign(claims), options), 'owner');
  for (const change of [{iss:'untrusted'}, {aud:['another']}, {exp:100}, {iat:101}, {nbf:101}, {sub:''}]) {
    assert.throws(() => verifyAccess(sign({...claims, ...change}), options));
  }
  assert.throws(() => verifyAccess(sign(claims, {alg:'none', kid:'test'}), options));
  const forged = sign({...claims, sub:'attacker'}).split('.');
  forged[2] = sign(claims).split('.')[2];
  assert.throws(() => verifyAccess(forged.join('.'), options));
  assert.throws(() => verifyAccess('', options));
});
test('password delay persists and sessions bind owner, CSRF, expiry and password revision', () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'homepage-auth-'));
  try {
    const password = 'synthetic-test-password', salt = Buffer.alloc(16, 9);
    const digest = crypto.scryptSync(password, salt, 64, {N:32768, r:8, p:1, maxmem:67108864}).toString('hex');
    let credentials = {passwordHash:'scrypt$' + salt.toString('hex') + '$' + digest, sessionKey:'12'.repeat(32)}, time = 1000000;
    const factory = () => createAuth(directory, () => credentials, () => time);
    let auth = factory();
    for (let i = 0; i < 5; i++) assert.equal(auth.login('owner', 'wrong'), null);
    auth = factory(); assert.equal(auth.login('owner', password), null);
    time += 30000;
    const login = auth.login('owner', password);
    assert.match(login.cookie, /Secure; HttpOnly; SameSite=Strict/);
    const token = login.cookie.split(';')[0].split('=')[1];
    assert(auth.session('owner', token, login.csrf));
    assert.equal(auth.session('other', token, login.csrf), null);
    assert.equal(auth.session('owner', token, 'wrong'), null);
    assert.equal(auth.session('owner', 'forged', login.csrf), null);
    time += 1800000; assert.equal(auth.session('owner', token), null);
    const next = auth.login('owner', password), nextToken = next.cookie.split(';')[0].split('=')[1];
    assert(auth.logout('owner', nextToken, next.csrf));
    assert.equal(auth.session('owner', nextToken), null);
    const final = auth.login('owner', password), finalToken = final.cookie.split(';')[0].split('=')[1];
    credentials = {...credentials, sessionKey:'34'.repeat(32)};
    assert.equal(auth.session('owner', finalToken), null);
    assert(!fs.readFileSync(path.join(directory, 'authentication.json'), 'utf8').includes(password));
  } finally {fs.rmSync(directory, {recursive:true, force:true});}
});
