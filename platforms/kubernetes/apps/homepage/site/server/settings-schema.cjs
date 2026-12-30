/*
######################################################################################################################################################
# ファイル   : settings-schema.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
// 許可した項目だけを持つことを確認する。
function exact(value, keys) {
  if (!value || Array.isArray(value) || typeof value !== 'object' || Object.keys(value).sort().join(',') !== [...keys].sort().join(',')) throw Error('fields rejected');
}
// 文字列の種類と長さを確認する。
function text(value, maximum) {
  if (typeof value !== 'string' || !value.trim() || value.length > maximum || /[<>\x00-\x1f\x7f]/.test(value)) throw Error('text rejected');
}
// 表示に使うURLが許可された形式かを確認する。
function safeURL(value) {
  if (value === '') return;
  if (typeof value !== 'string' || value.length > 2048 || /[\\\x00-\x20\x7f]/.test(value)) throw Error('URL rejected');
  const parsed = new URL(value);
  if (!['http:', 'https:'].includes(parsed.protocol) || !parsed.hostname || parsed.username || parsed.password) throw Error('URL rejected');
  for (const key of parsed.searchParams.keys()) if (/password|secret|token|api.?key|authorization|credential/i.test(key)) throw Error('URL rejected');
}

// 表示だけを許可し、公開経路・認証・任意のHTMLやCSSを設定値に入れない。
function validateDisplay(value, icons, groups) {
  if (value && value.font === undefined) value.font = 'noto';
  if (!['noto', 'maru', 'game', 'story', 'dot', 'system'].includes(value?.font)) throw Error('font rejected');
  exact(value, ['font', 'title', 'subtitle', 'background', 'positionDesktop', 'positionMobile', 'darkness', 'location', 'timezone', 'refreshMinutes', 'newsFeed', 'links']);
  text(value.title, 100); text(value.subtitle, 100);
  if (!['starlit-lake', 'flame-warrior', 'uploaded'].includes(value.background)) throw Error('background rejected');
  for (const key of ['positionDesktop', 'positionMobile']) if (!['center', 'top', 'bottom', 'left', 'right'].includes(value[key])) throw Error('position rejected');
  if (!Number.isFinite(value.darkness) || value.darkness < 0 || value.darkness > 80) throw Error('darkness rejected');
  exact(value.location, ['name', 'latitude', 'longitude']); text(value.location.name, 60);
  for (const [key, limit] of [['latitude', 90], ['longitude', 180]]) if (!Number.isFinite(value.location[key]) || Math.abs(value.location[key]) > limit) throw Error('location rejected');
  if (typeof value.timezone !== 'string' || value.timezone.length > 80) throw Error('timezone rejected');
  new Intl.DateTimeFormat('ja', {timeZone:value.timezone}).format();
  if (!Number.isInteger(value.refreshMinutes) || value.refreshMinutes < 0 || value.refreshMinutes > 1440) throw Error('interval rejected');
  if (!['both','4gamer','gihyo'].includes(value.newsFeed)) throw Error('feed rejected');
  if (!Array.isArray(value.links) || value.links.length > 100) throw Error('links rejected');
  const identities = new Set();
  for (const link of value.links) {
    exact(link, ['id', 'name', 'url', 'group', 'icon', 'visible']);
    if (typeof link.id !== 'string' || !/^[a-z][a-z0-9-]{0,39}$/.test(link.id) || identities.has(link.id)) throw Error('identity rejected');
    identities.add(link.id); text(link.name, 60); safeURL(link.url);
    if (!groups.includes(link.group) || !icons.includes(link.icon) || typeof link.visible !== 'boolean') throw Error('link rejected');
  }
}
module.exports = {validateDisplay, safeURL};
