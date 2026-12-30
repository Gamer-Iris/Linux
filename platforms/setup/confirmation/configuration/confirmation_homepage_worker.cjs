/*
######################################################################################################################################################
# ファイル   : confirmation_homepage_worker.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const http = require('node:http');
const assert = require('node:assert/strict');
const {createRequire} = require('node:module');

// この引数は隔離した検査用。配備する本番の部品は変更しない。
async function exercise(phase, run, code = '/code', directory = '/data', configuration = '/configuration/runtime.json', decoder) {
  const {createStore} = require(path.join(code, 'settings-store.cjs'));
  const {validateDisplay} = require(path.join(code, 'settings-schema.cjs'));
  const {createAuth} = require(path.join(code, 'settings-auth.cjs'));
  const {createAccessVerification} = require(path.join(code, 'access-keys.cjs'));
  const {createSettingsServer} = require(path.join(code, 'settings-server.cjs'));
  const {createBackgroundStore} = require(path.join(code, 'background-store.cjs'));
  const config = JSON.parse(fs.readFileSync(configuration, 'utf8'));
  const store = createStore(directory, config.display, value => validateDisplay(value, config.icons, config.groups));
  const digest = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
  const marker = path.join(directory, 'confirmation.json');
  if (phase === 'reopen') {
    const previous = JSON.parse(fs.readFileSync(marker, 'utf8'));
    assert.equal(previous.run, run);
    assert.equal(digest(Buffer.from(JSON.stringify(store.read()))), previous.settings);
    assert.equal(digest(fs.readFileSync(path.join(directory, '1.webp'))), previous.image);
    assert.deepEqual(fs.readdirSync(directory).filter(name => name.endsWith('.webp')), ['1.webp']);
    return {run, phase, checks:{persisted:true}};
  }
  assert.equal(phase, 'save');
  const appRequire = decoder ? null : createRequire('/app/server.js');
  const sharp = decoder || createRequire(appRequire.resolve('next/package.json'))('sharp');
  let decoded = 0;
  const images = createBackgroundStore(directory, store, async bytes => {
    const {info} = await sharp(bytes, {failOn:'warning', limitInputPixels:6553600}).raw().toBuffer({resolveWithObject:true});
    decoded++;
    return {width:info.width, height:info.height};
  }, config.display.background);
  const password = crypto.randomBytes(24).toString('hex'), salt = crypto.randomBytes(16);
  const credentials = {passwordHash:['scrypt', salt.toString('hex'), crypto.scryptSync(password, salt, 64, {N:32768, r:8, p:1, maxmem:67108864}).toString('hex')].join('$'), sessionKey:crypto.randomBytes(32).toString('hex')};
  const auth = createAuth(directory, () => credentials);
  const {privateKey, publicKey} = crypto.generateKeyPairSync('rsa', {modulusLength:2048});
  const accessConfig = {teamDomain:'example.cloudflareaccess.com', audience:'a'.repeat(64)};
  const jwk = {...publicKey.export({format:'jwk'}), kid:'confirmation', use:'sig'};
  const access = createAccessVerification(() => accessConfig, {fetchKeys:async () => ({keys:[jwk]})});
  const claims = {iss:'https://' + accessConfig.teamDomain, aud:accessConfig.audience, sub:run, iat:Math.floor(Date.now()/1000), exp:Math.floor(Date.now()/1000)+600};
  const message = [{alg:'RS256', kid:jwk.kid}, claims].map(value => Buffer.from(JSON.stringify(value)).toString('base64url')).join('.');
  const token = message + '.' + crypto.sign('RSA-SHA256', Buffer.from(message), privateKey).toString('base64url');
  const wrongMessage = [ {alg:'RS256', kid:jwk.kid}, {...claims, aud:'b'.repeat(64)} ].map(value => Buffer.from(JSON.stringify(value)).toString('base64url')).join('.');
  const wrongAudience = wrongMessage + '.' + crypto.sign('RSA-SHA256', Buffer.from(wrongMessage), privateKey).toString('base64url');
  const origin = 'https://settings.example.invalid';
  const server = createSettingsServer({origin, access, auth, store, defaults:config.display, page:() => ({body:'', type:'text/plain'}), geocode:async () => {throw Error('not used');}, images, icons:config.icons, groups:config.groups});
  let cookie, csrf;
  // 接続先はこのPod内のループバックだけ。応答の秘密は外へ返さない。
  const request = (route, input, assertion = token) => new Promise((resolve, reject) => {
    const headers = {Host:new URL(origin).host, Origin:origin, 'cf-access-jwt-assertion':assertion, 'Content-Type':'application/json'};
    if (cookie) headers.Cookie = cookie;
    if (csrf) headers['x-csrf-token'] = csrf;
    const req = http.request({hostname:'127.0.0.1', port:server.address().port, path:route, method:input === undefined ? 'GET' : 'POST', headers}, response => {
      const chunks = [];
      response.on('data', chunk => chunks.push(chunk));
      response.on('error', reject);
      response.on('end', () => {try {resolve({status:response.statusCode, headers:response.headers, body:JSON.parse(Buffer.concat(chunks))});} catch (error) {reject(error);}});
    });
    req.setTimeout(15000, () => req.destroy(Error('timeout')));
    req.on('error', reject); req.end(input === undefined ? undefined : JSON.stringify(input));
  });
  try {
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    assert.equal((await request('/api/config')).status, 401);
    assert.equal((await request('/api/config', undefined, message + '.' + Buffer.alloc(256).toString('base64url'))).status, 403);
    assert.equal((await request('/api/config', undefined, wrongAudience)).status, 403);
    const login = await request('/api/login', {password});
    assert.equal(login.status, 200);
    cookie = login.headers['set-cookie'][0].split(';')[0]; csrf = login.body.csrf;
    const current = (await request('/api/config')).body.current;
    const desired = {...current, title:'確認試験 ' + run.slice(0, 8), font:'maru', positionDesktop:'left', positionMobile:'bottom'};
    assert.equal((await request('/api/save', desired)).status, 200);
    assert.deepEqual((await request('/api/config')).body.current, desired);
    let previous;
    for (const background of ['#123456', '#654321']) {
      const bytes = await sharp({create:{width:16, height:16, channels:3, background}}).webp().toBuffer();
      assert.equal((await request('/api/background', {webp:bytes.toString('base64')})).status, 200);
      const stored = fs.readFileSync(path.join(directory, '1.webp'));
      assert.equal(digest(stored), digest(bytes));
      assert.notEqual(digest(stored), previous);
      previous = digest(stored);
      assert.deepEqual(fs.readdirSync(directory).filter(name => name.endsWith('.webp') || name.endsWith('.tmp')), ['1.webp']);
    }
    assert.equal(decoded, 2);
    // 末尾の静止画chunkを延ばし、復号できる2 MiBと、末尾に1 byte付けた入力を比べる。
    const limit = 2097152;
    const sample = await sharp({create:{width:16, height:16, channels:3, background:'#abcdef'}}).webp().toBuffer();
    assert.ok(['VP8 ', 'VP8L'].includes(sample.toString('ascii', 12, 16)));
    const exact = Buffer.alloc(limit);
    sample.copy(exact);
    exact.writeUInt32LE(limit - 8, 4);
    exact.writeUInt32LE(limit - 20, 16);
    const cases = [[exact, 16, 16, 200], [Buffer.concat([exact, Buffer.alloc(1)]), 16, 16, 403]];
    for (const [width, height] of [[2560, 2560], [2561, 16], [16, 2561]]) {
      const bytes = await sharp({create:{width, height, channels:3, background:'#abcdef'}}).webp().toBuffer();
      cases.push([bytes, width, height, width === 2560 ? 200 : 403]);
    }
    for (const [bytes, width, height, status] of cases) {
      const {info} = await sharp(bytes, {failOn:'warning', limitInputPixels:6553600}).raw().toBuffer({resolveWithObject:true});
      assert.deepEqual([info.width, info.height], [width, height]);
      const before = decoded;
      assert.equal((await request('/api/background', {webp:bytes.toString('base64')})).status, status);
      if (status === 200) {
        assert.equal(decoded, before + 1);
        previous = digest(bytes);
      }
      assert.equal(digest(fs.readFileSync(path.join(directory, '1.webp'))), previous);
    }
    const valid = fs.readFileSync(path.join(directory, '1.webp'));
    const broken = Buffer.alloc(30);
    broken.write('RIFF'); broken.writeUInt32LE(22, 4); broken.write('WEBPVP8 ', 8);
    broken.writeUInt32LE(10, 16); broken.set([157, 1, 42], 23);
    broken.writeUInt16LE(16, 26); broken.writeUInt16LE(16, 28);
    for (const bytes of [Buffer.from('<svg/>'), broken, Buffer.alloc(2097153)]) {
      const rejected = await request('/api/background', {webp:bytes.toString('base64')});
      assert.equal(rejected.status, 403);
      assert.equal(digest(fs.readFileSync(path.join(directory, '1.webp'))), previous);
      assert.equal((await request('/api/config')).status, 200);
    }
    // 同じ保存処理へ同時に渡し、一方の拒否後も一枚だけを保持する。
    const simultaneous = await Promise.allSettled([images.replace({webp:valid.toString('base64')}), images.replace({webp:valid.toString('base64')})]);
    assert.deepEqual(simultaneous.map(result => result.status), ['fulfilled', 'rejected']);
    assert.equal(digest(fs.readFileSync(path.join(directory, '1.webp'))), previous);
    assert.deepEqual(fs.readdirSync(directory).filter(name => name.endsWith('.webp') || name.endsWith('.tmp')), ['1.webp']);
    fs.writeFileSync(marker, JSON.stringify({run, settings:digest(Buffer.from(JSON.stringify(desired))), image:previous}), {mode:0o600});
    return {run, phase, checks:{save:true, images:true, password:true, signature:true, decode:true, boundaries:true, audience:true}};
  } finally {
    await new Promise(resolve => server.close(resolve));
  }
}
module.exports = {exercise};
if (require.main === module) exercise(process.argv[2], process.argv[3]).then(value => process.stdout.write(JSON.stringify(value))).catch(() => {process.stderr.write('isolated confirmation failed\n'); process.exitCode=1;});
