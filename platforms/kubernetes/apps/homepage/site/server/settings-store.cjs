/*
######################################################################################################################################################
# ファイル   : settings-store.cjs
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

// 同じフォルダ内で置き換え、書き込み途中の値を読ませない。
function atomic(file, value) {
  const temporary = file + '.' + crypto.randomBytes(8).toString('hex') + '.tmp';
  let fd;
  try {
    fd = fs.openSync(temporary, 'wx', 0o600);
    fs.writeFileSync(fd, JSON.stringify(value));
    fs.fsyncSync(fd); fs.closeSync(fd); fd = undefined;
    fs.renameSync(temporary, file);
  } finally {
    if (fd !== undefined) fs.closeSync(fd);
    try {fs.unlinkSync(temporary);} catch (error) {if (error.code !== 'ENOENT') throw error;}
  }
}

// 表示設定と履歴を保存して読み戻す処理を用意する。
function createStore(directory, defaults, validate, normalize = value => value) {
  fs.mkdirSync(directory, {recursive:true, mode:0o700});
  const file = path.join(directory, 'display.json');
  const valid = value => {validate(value); return normalize(structuredClone(value));};
  valid(defaults);
  const read = () => {
    let raw;
    try {raw = fs.readFileSync(file, 'utf8');}
    catch (error) {
      const warning = error.code === 'ENOENT' ? '' : '設定を読めません。保存先と権限を確認してください';
      return {current:valid(defaults), history:[], warning};
    }
    const warning = '設定または履歴が破損しています。保存先を保全し復元してください';
    try {
      const data = JSON.parse(raw);
      if (!Array.isArray(data.history) || data.history.length > 10) throw Error('history rejected');
      const candidates = [data.current, ...data.history];
      const usable = [];
      for (const value of candidates) {
        try {usable.push(valid(value));} catch { /* 読める履歴で表示を続ける。 */ }
      }
      if (usable.length === candidates.length) return {current:usable[0], history:data.history, warning:''};
      if (usable.length) return {current:usable[0], history:[], warning};
    } catch { /* 表示には初期値を使う。 */ }
    return {current:valid(defaults), history:[], warning};
  };
  const writable = () => {
    const state = read();
    if (state.warning) throw Error(state.warning);
    return state;
  };
  return {
    inspect: read,
    validate: valid,
    read: () => valid(read().current),
    save(value) {
      const current = valid(value), previous = writable();
      atomic(file, {current, history:[previous.current, ...previous.history].slice(0, 10)});
      return current;
    },
    undo() {
      const previous = writable();
      const current = valid(previous.history[0] || defaults);
      atomic(file, {current, history:previous.history.slice(1)});
      return current;
    },
    reset() {return this.save(defaults);}
  };
}
module.exports = {atomic, createStore};
