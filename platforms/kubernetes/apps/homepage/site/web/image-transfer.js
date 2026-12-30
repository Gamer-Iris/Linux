/*
######################################################################################################################################################
# ファイル   : image-transfer.js
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
// canvasが付けた色プロファイルも除去し、画像chunkだけのWebPを送る。
function stripCanvasMetadata(bytes) {
  const text = (start, length) => String.fromCharCode(...bytes.subarray(start, start + length));
  if (!(bytes instanceof Uint8Array) || bytes.length < 12 || text(0, 4) !== 'RIFF' || text(8, 4) !== 'WEBP') throw Error('WebPへの変換を確認できません');
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  if (view.getUint32(4, true) + 8 !== bytes.length) throw Error('WebPが途中で切れています');
  const chunks = [];
  for (let offset = 12; offset < bytes.length;) {
    if (offset + 8 > bytes.length) throw Error('画像の形式を確認できません');
    const length = view.getUint32(offset + 4, true), end = offset + 8 + length + (length & 1), kind = text(offset, 4);
    if (end > bytes.length) throw Error('画像の形式を確認できません');
    if (!['ICCP', 'EXIF', 'XMP '].includes(kind)) {
      if (!['VP8X', 'VP8 ', 'VP8L', 'ALPH'].includes(kind)) throw Error('静止画像だけを選んでください');
      const chunk = bytes.slice(offset, end);
      if (kind === 'VP8X') {
        if (length !== 10 || chunk[8] & 2) throw Error('静止画像だけを選んでください');
        chunk[8] &= ~44;
      }
      chunks.push(chunk);
    }
    offset = end;
  }
  const output = new Uint8Array(12 + chunks.reduce((sum, chunk) => sum + chunk.length, 0));
  output.set(bytes.subarray(0, 12)); new DataView(output.buffer).setUint32(4, output.length - 8, true);
  let offset = 12; for (const chunk of chunks) {output.set(chunk, offset); offset += chunk.length;}
  return output;
}
if (typeof module !== 'undefined') module.exports = {stripCanvasMetadata};
else window.stripCanvasMetadata = stripCanvasMetadata;
