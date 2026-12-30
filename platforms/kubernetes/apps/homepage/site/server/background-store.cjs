/*
######################################################################################################################################################
# ファイル   : background-store.cjs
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

// RIFFの許可した画像chunkだけを受け付け、付加情報と動画を拒否する。
function inspectWebP(buffer) {
  if (!Buffer.isBuffer(buffer) || buffer.length < 26 || buffer.length > 2097152 || buffer.toString('ascii', 0, 4) !== 'RIFF' ||
    buffer.toString('ascii', 8, 12) !== 'WEBP' || buffer.readUInt32LE(4) + 8 !== buffer.length) throw Error('WebP rejected');
  let offset = 12, images = 0, width, height;
  const chunks = [];
  while (offset < buffer.length) {
    if (offset + 8 > buffer.length) throw Error('chunk rejected');
    const kind = buffer.toString('ascii', offset, offset + 4), length = buffer.readUInt32LE(offset + 4);
    const end = offset + 8 + length, next = end + (length & 1);
    if (next > buffer.length || (length & 1 && buffer[end] !== 0) || !['VP8 ', 'VP8L', 'VP8X', 'ALPH'].includes(kind) || chunks.includes(kind)) throw Error('chunk rejected');
    chunks.push(kind);
    const data = buffer.subarray(offset + 8, end);
    if (kind === 'VP8X') {
      if (chunks.length !== 1 || length !== 10 || (data[0] & ~16) || data[1] || data[2] || data[3]) throw Error('extended format rejected');
      width = data.readUIntLE(4, 3) + 1; height = data.readUIntLE(7, 3) + 1;
    }
    if (kind === 'VP8 ' || kind === 'VP8L') {
      images++;
      let w, h;
      if (kind === 'VP8 ') {
        if (length < 10 || (data[0] & 1) || !data.subarray(3, 6).equals(Buffer.from([157, 1, 42]))) throw Error('frame rejected');
        w = data.readUInt16LE(6) & 16383; h = data.readUInt16LE(8) & 16383;
      } else {
        if (length < 5 || data[0] !== 47 || (data[4] & 224)) throw Error('lossless frame rejected');
        const bits = data.readUInt32LE(1); w = (bits & 16383) + 1; h = ((bits >>> 14) & 16383) + 1;
      }
      if ((width && width !== w) || (height && height !== h)) throw Error('dimensions rejected');
      width = w; height = h;
    }
    offset = next;
  }
  if (images !== 1 || !width || !height || width > 2560 || height > 2560 || chunks.at(-1) === 'ALPH') throw Error('dimensions rejected');
  return {width, height};
}

// 固定の番号を原子的に置き換えるため、画像履歴や利用者のファイル名を残さない。
function createBackgroundStore(directory, store, decode, defaultBackground = 'starlit-lake') {
  fs.mkdirSync(directory, {recursive:true, mode:0o700});
  for (const name of fs.readdirSync(directory)) {
    if (/^1\.[a-f0-9]{16}\.tmp$/.test(name)) fs.unlinkSync(path.join(directory, name));
  }
  const file = path.join(directory, '1.webp');
  let busy = false;
  return {
    exists: () => fs.existsSync(file),
    preview: () => fs.readFileSync(file),
    selected() {
      if (store.read().background !== 'uploaded') return null;
      try {return fs.readFileSync(file);} catch {return null;}
    },
    async replace(input) {
      if (busy) throw Error('upload in progress');
      busy = true;
      let temporary, fd;
      try {
        if (!input || Object.keys(input).join(',') !== 'webp' || typeof input.webp !== 'string' || input.webp.length > 2796204 ||
          !/^(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?$/.test(input.webp)) throw Error('upload rejected');
        const bytes = Buffer.from(input.webp, 'base64'), dimensions = inspectWebP(bytes);
        // 構造だけが正しい壊れた圧縮データも、実際に復号して拒否する。
        const decoded = await decode(bytes);
        if (decoded.width !== dimensions.width || decoded.height !== dimensions.height) throw Error('decode rejected');
        temporary = path.join(directory, '1.' + crypto.randomBytes(8).toString('hex') + '.tmp');
        fd = fs.openSync(temporary, 'wx', 0o600); fs.writeFileSync(fd, bytes); fs.fsyncSync(fd); fs.closeSync(fd); fd = undefined;
        fs.renameSync(temporary, file); temporary = undefined;
        return {uploaded:true, ...dimensions};
      } finally {
        if (fd !== undefined) fs.closeSync(fd);
        if (temporary) {try {fs.unlinkSync(temporary);} catch (error) {if (error.code !== 'ENOENT') throw error;}}
        busy = false;
      }
    },
    remove() {
      if (busy) throw Error('upload in progress');
      if (store.read().background === 'uploaded') store.save({...store.read(), background:defaultBackground});
      try {fs.unlinkSync(file);} catch (error) {if (error.code !== 'ENOENT') throw error;}
      return {uploaded:false};
    }
  };
}
module.exports = {inspectWebP, createBackgroundStore};
