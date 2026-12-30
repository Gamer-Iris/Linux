/*
######################################################################################################################################################
# ファイル   : appearance.js
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
(() => {
  const fallback = 'Arial,"Yu Gothic",sans-serif';
  const sets = {system:[], noto:['noto'], maru:['maru','noto'], game:['game','noto'], story:['story','noto'], dot:['dot']};
  const loaded = new Map();
  let selection, manifest, queue = Promise.resolve();
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  // 選択された書体を読み込む。
  async function font(name = 'noto') {
    if (!Object.hasOwn(sets, name)) name = 'noto';
    if (selection === name) return queue;
    selection = name;
    document.body.style.fontFamily = fallback;
    document.body.style.setProperty('--homepage-heading-font', 'inherit');
    if (name === 'system') return;
    queue = queue.catch(() => {}).then(async () => {
      await pause(2000);
      if (selection !== name) return;
      manifest ||= await fetch('/fonts/fonts.json', {redirect:'error'}).then(r => {if (!r.ok) throw Error('font manifest'); return r.json();});
      for (const family of sets[name]) for (const row of manifest[family]) {
        if (selection !== name) return;
        if (loaded.has(row.file)) continue;
        if (!/^[a-z]+-[0-9]+\.woff2$/.test(row.file)) throw Error('font path');
        const response = await fetch('/fonts/' + row.file, {redirect:'error'});
        if (!response.ok) throw Error('font unavailable');
        const bytes = await response.arrayBuffer();
        const face = new FontFace('homepage-' + family, bytes, {weight:'100 900', unicodeRange:row.range, display:'swap'});
        await face.load(); document.fonts.add(face); loaded.set(row.file, face);
        if (family === 'noto' && row.range.includes('U+30,')) {const digits = new FontFace('homepage-digits', bytes, {weight:'100 900', unicodeRange:'U+0030-0039', display:'swap'}); await digits.load(); document.fonts.add(digits);}
        await pause(250);
      }
      if (selection !== name) return;
      document.body.style.fontFamily = (['maru','game'].includes(name)?'homepage-digits,':'') + (name === 'story' ? 'homepage-noto' : sets[name].map(f => 'homepage-' + f).join(',')) + ',' + fallback;
      document.body.style.setProperty('--homepage-heading-font', name === 'story' ? 'homepage-story,' + fallback : 'inherit');
    }).catch(() => {});
    return queue;
  }
  const observers = new WeakMap();
  // 選択した背景画像と表示位置を要素に反映する。
  function background(element, value, source) {
    observers.get(element)?.disconnect();
    element.querySelectorAll('.homepage-background-layer').forEach(node => node.remove());
    element.classList.toggle('homepage-contained', value.background === 'flame-warrior');
    const paint = () => {
      const position = matchMedia('(max-width:700px)').matches ? value.positionMobile : value.positionDesktop;
      if (value.background !== 'flame-warrior') {element.style.setProperty('background-position', position || 'center', 'important'); return;}
      element.style.setProperty('background-image', 'none', 'important');
      element.querySelectorAll('.homepage-background-layer').forEach(node => node.remove());
      const w = element.clientWidth, h = element.clientHeight, size = Math.min(w,h);
      const x = position === 'left' ? 0 : position === 'right' ? w-size : (w-size)/2;
      const y = position === 'top' ? 0 : position === 'bottom' ? h-size : (h-size)/2;
      const layer = kind => {const node = document.createElement('div'); node.className = 'homepage-background-layer '+kind; element.prepend(node); return node;};
      const shade = layer('homepage-shade'); shade.style.background = 'rgba(0,0,0,'+Math.max(.2,value.darkness/100)+')';
      const person = layer('homepage-person'); Object.assign(person.style,{left:x+'px',top:y+'px',width:size+'px',height:size+'px',backgroundImage:'url("'+source+'")'});
      for (const distance of [12,100]) {
        const edge = layer('homepage-edge'); edge.style.borderImageSource = 'url("'+source+'")';
        edge.style.borderImageWidth = y+'px '+(w-size-x)+'px '+(h-size-y)+'px '+x+'px';
        const start = w>=h?x:y,end=start+size;
        edge.style.maskImage = 'linear-gradient(to '+(w>=h?'right':'bottom')+',transparent '+(start-distance)+'px,#000 '+start+'px,#000 '+end+'px,transparent '+(end+distance)+'px)';
        edge.style.filter = distance===12?'none':'blur(16px)';
      }
      layer('homepage-fill').style.backgroundImage = 'url("'+source+'")';
    };
    paint(); const observer = new ResizeObserver(paint); observer.observe(element); observers.set(element,observer);
  }
  window.HomepageAppearance = {font, background};
})();
