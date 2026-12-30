/*
######################################################################################################################################################
# ファイル   : runtime.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
const fs = require('node:fs');
const path = require('node:path');
const {createPublicServer} = require('./public-view.cjs');
const {createRequire} = require('node:module');
const {createStore} = require('./settings-store.cjs');
const {validateDisplay} = require('./settings-schema.cjs');
const {createAuth} = require('./settings-auth.cjs');
const {createAccessVerification} = require('./access-keys.cjs');
const {createSettingsServer} = require('./settings-server.cjs');
const {createBackgroundStore} = require('./background-store.cjs');
const {publicProbe} = require('./public-probe.cjs');
const {probe, classify} = require('./link-status.cjs');
const information = require('./information.cjs');

// 登録済みのリンクから監視先を決める。
function fixedTarget(config, link) {
  return (config.routeTargets || []).find(target => new URL(target.link).hostname === new URL(link.url).hostname)
    || config.targets.find(target => target.id === link.id && target.link === link.url);
}

// 閲覧者が増えてもリンクの確認は同時に4件までにする。
function scanner(config, store, checkTarget = probe, sleep = ms => new Promise(resolve => setTimeout(resolve, ms))) {
  let results = [], running = false;
  const scan = async () => {
    if (running) return; running = true;
    try {
      const connected = await checkTarget({url:config.connector}) === 200;
      const links = store.read().links, next = [];
      for (let index = 0; index < links.length; index += 4) {
        next.push(...await Promise.all(links.slice(index, index + 4).map(async link => {
          if (!link.url) return {id:link.id, state:'unknown', checkedAt:null};
          const fixed = fixedTarget(config, link);
          const check = async () => {
            if (fixed) return fixed.requiresConnector && !connected ? 'down' : classify(await checkTarget(fixed));
            const result = await publicProbe(link.url);
            return result.excluded ? 'unknown' : classify(result.code);
          };
          let state = await check();
          if (state === 'down') {await sleep(5000); state = await check();}
          return {id:link.id, state, checkedAt:new Date().toISOString()};
        })));
      }
      results = next;
    } finally {running = false;}
  };
  return {scan, status:() => results};
}

// 設定を読み、情報配信と設定用のサービスを起動する。
function start(configuration = '/configuration/runtime.json', directory = '/data') {
  const config = JSON.parse(fs.readFileSync(configuration, 'utf8'));
  const store = createStore(directory, config.display, value => validateDisplay(value, config.icons, config.groups), value => {
    if (value.background === 'uploaded' && !fs.existsSync(path.join(directory, '1.webp'))) value.background = config.display.background;
    return value;
  });
  const auth = createAuth(directory, () => ({passwordHash:fs.readFileSync('/credentials/password-hash', 'utf8').trim(), sessionKey:fs.readFileSync('/credentials/session-key', 'utf8').trim()}));
  const access = createAccessVerification(() => JSON.parse(fs.readFileSync('/access/access.json', 'utf8')));
  const images = createBackgroundStore(directory, store, async bytes => {
    const appRequire = createRequire('/app/server.js');
    const nextRequire = createRequire(appRequire.resolve('next/package.json'));
    const sharp = nextRequire('sharp');
    const {info} = await sharp(bytes, {failOn:'warning', limitInputPixels:6553600}).raw().toBuffer({resolveWithObject:true});
    return {width:info.width, height:info.height};
  }, config.display.background);
  images.builtin = name => {
    if (!['starlit-lake', 'flame-warrior'].includes(name)) throw Error('background rejected');
    return fs.readFileSync('/assets/' + name + '.webp');
  };
  const page = route => {
    const [file, type] = {'/':['settings.html', 'text/html; charset=utf-8'], '/settings.js':['settings.js', 'text/javascript; charset=utf-8'], '/image-transfer.js':['image-transfer.js', 'text/javascript; charset=utf-8'], '/settings.css':['settings.css', 'text/css; charset=utf-8']}[route];
    return {body:fs.readFileSync(path.join(__dirname, file)), type};
  };
  const geocode = async input => {
    if (!input || Object.keys(input).join(',') !== 'name' || typeof input.name !== 'string' || !input.name.trim() || input.name.length > 60) throw Error('location rejected');
    const url = new URL('https://geocoding-api.open-meteo.com/v1/search');
    url.search = new URLSearchParams({name:input.name, count:'5', language:'ja', format:'json'}).toString();
    const response = JSON.parse(await information.fetchBounded(url.href));
    return (response.results || []).slice(0, 5).map(item => {
      if (!Number.isFinite(item.latitude) || !Number.isFinite(item.longitude)) throw Error('location rejected');
      return {name:information.plain([item.name, item.admin1, item.country].filter(Boolean).join(' / '), 60), latitude:item.latitude, longitude:item.longitude};
    });
  };
  const settings = createSettingsServer({origin:config.settingsOrigin, access, auth, store, defaults:config.display, page, geocode, images, icons:config.icons, groups:config.groups});
  const {scan, status} = scanner(config, store);
  const publicServer = createPublicServer({store, images, defaults:config.display, settingsOrigin:config.settingsOrigin, status});
  const info = information.createServer(() => store.read().location, () => store.read().newsFeed);
  info.listen(9000, '0.0.0.0'); publicServer.listen(9001, '0.0.0.0'); settings.listen(9002, '0.0.0.0');
  scan().catch(() => {}); const timer = setInterval(() => scan().catch(() => {}), 300000);
  return {close() {clearInterval(timer); for (const server of [info, publicServer, settings]) server.close();}};
}
module.exports = {start, fixedTarget, scanner};
if (require.main === module) start();
