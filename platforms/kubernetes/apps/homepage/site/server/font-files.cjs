/*
######################################################################################################################################################
# ファイル   : font-files.cjs
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
const fs = require('node:fs');
const path = require('node:path');
// 公開対象の書体ファイルをURLから特定する。
function fontFile(url, directory = '/fonts') {
  if (url !== '/fonts/fonts.json' && !/^\/fonts\/(noto|maru|game|story|dot)-[0-9]+\.woff2$/.test(url)) return null;
  const file = path.basename(url);
  try {
    const manifest = JSON.parse(fs.readFileSync(path.join(directory, 'fonts.json'), 'utf8'));
    if (file !== 'fonts.json' && !Object.values(manifest).flat().some(row => row.file === file)) return null;
    return {type:file.endsWith('.woff2')?'font/woff2':'application/json', body:fs.readFileSync(path.join(directory,file))};
  } catch {return null;}
}
module.exports = {fontFile};
