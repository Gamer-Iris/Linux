/*
######################################################################################################################################################
# ファイル   : custom.js
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
(() => {
  let month = null;
  let holidayNames = {};
  let root;
  // 選んだ時間帯の日付を端末の設定に依存せず取り出す。
  const today = () => new Intl.DateTimeFormat('sv-SE', {timeZone: window.homepageDisplay?.timezone || 'Asia/Tokyo'}).format(new Date());
  const node = (tag, text, className) => {
    const value = document.createElement(tag);
    if (text !== undefined) value.textContent = text;
    if (className) value.className = className;
    return value;
  };
  // 外部応答は文字として挿入し、HTMLやスクリプトとして解釈しない。
  const put = (selector, text) => {const target = root.querySelector(selector); if (target) target.textContent = text;};
  // 種類に応じたアイコンを組み立てる。
  function outlineIcon(kind) {
    const paths = [
      'M3 3h18v5H3zM3 10h18v5H3zM3 17h18v4H3zM6 5.5h1m-1 7h1m-1 7h1',
      'M3 3v18h19M6 16l5-6 4 3 6-8M18 5h3v3',
      'M7 6h10c3 0 5 5 5 11 0 2-2 3-4 1l-3-3H9l-3 3c-2 2-4 1-4-1C2 11 4 6 7 6zM7 8v6m-3-3h6m6-1h1m2 3h1',
      'M9 18V5l11-3v13M9 6l11-3M9 18a3 2 0 1 1-3-2 3 2 0 0 1 3 2m11-3a3 2 0 1 1-3-2 3 2 0 0 1 3 2',
      'M14 3a6 6 0 0 0-6 8l-6 7a2 2 0 0 0 4 3l7-7a6 6 0 0 0 8-7l-4 4-4-4 4-4z',
      'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M3 12h18M12 3c-6 5-6 13 0 18 6-5 6-13 0-18M5 6h14M5 18h14',
      'M16 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0m-1 5 6 6'
    ];
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('aria-hidden', 'true'); svg.classList.add('outline-icon');
    const path = document.createElementNS(svg.namespaceURI, 'path'); path.setAttribute('d', paths[kind]); svg.append(path);
    return svg;
  }
  // 表示中の月のカレンダーを描画する。
  function calendar() {
    const current = today();
    if (!month) month = current.slice(0, 7);
    const [year, number] = month.split('-').map(Number);
    const start = new Date(Date.UTC(year, number - 1, 1)).getUTCDay();
    const count = new Date(Date.UTC(year, number, 0)).getUTCDate();
    put('.month-name', `${year}年${number}月`);
    put('.current', new Intl.DateTimeFormat('ja-JP', {timeZone:window.homepageDisplay?.timezone || 'Asia/Tokyo',year:'numeric',month:'long',day:'numeric',weekday:'short'}).format(new Date()));
    const grid = root.querySelector('.days');
    grid.replaceChildren();
    for (const day of ['日', '月', '火', '水', '木', '金', '土']) grid.append(node('span', day));
    const cells = Math.ceil((start + count) / 7) * 7;
    for (let index = 0; index < cells; index++) {
      const date = new Date(Date.UTC(year, number - 1, index - start + 1));
      const iso = date.toISOString().slice(0, 10), weekday = index % 7;
      const cell = node('span', date.getUTCDate(), holidayNames[iso] || weekday === 0 ? 'sunday' : weekday === 6 ? 'saturday' : '');
      if (!iso.startsWith(month)) cell.classList.add('adjacent-month');
      if (iso === current) cell.classList.add('today');
      if (holidayNames[iso]) cell.title = holidayNames[iso];
      grid.append(cell);
    }
    put('.holiday-status', Object.keys(holidayNames).some(date => date.startsWith(`${year}-`)) ? '' : 'この年の祝日は未取得です');
  }
  // 表示月を移動してカレンダーを更新する。
  function moveMonth(delta) {
    const [year, value] = month.split('-').map(Number);
    const date = new Date(Date.UTC(year, value - 1 + delta, 1));
    month = date.toISOString().slice(0, 7);
    calendar();
  }
  // 秒針と数字を同じ時間帯から更新する。
  function clock() {
    const text = new Intl.DateTimeFormat('ja-JP', {timeZone: window.homepageDisplay?.timezone || 'Asia/Tokyo', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'}).format(new Date());
    put('.digital', text);
    const [hour, minute, second] = text.split(':').map(Number);
    for (const [name, angle] of [['hour', (hour % 12) * 30 + minute / 2], ['minute', minute * 6 + second / 10], ['second', second * 6]]) {
      root.querySelector('.' + name + '-hand').style.transform = `rotate(${angle}deg)`;
    }
  }
  const value = (number, unit) => number === null || number === undefined ? '未取得' : `${number}${unit}`;
  const weatherKind = code => ({0:'晴れ',1:'晴れ時々曇り',2:'晴れ時々曇り',3:'曇り',45:'霧',48:'霧',51:'小雨',53:'小雨',55:'小雨',56:'小雨',57:'小雨',61:'雨',63:'雨',65:'雨',66:'雨',67:'雨',71:'雪',73:'雪',75:'雪',77:'雪',80:'雨',81:'雨',82:'雨',85:'雪',86:'雪',95:'雷',96:'雷',99:'雷'}[code] || '未取得');
  const humidityState = amount => !Number.isFinite(amount) ? '未取得' : amount < 40 ? '乾燥' : amount <= 70 ? 'ふつう' : '高い';
  // 自作の図形で全WMOコードを表し、湿度は色と水位を併用する。
  function weatherGraphic(code, kind = weatherKind(code), amount = null, night = false) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '-4 -4 40 40'); svg.classList.add('weather-graphic'); svg.setAttribute('aria-hidden', 'true');
    const shape = (tag, attributes) => {const item = document.createElementNS(svg.namespaceURI, tag); for (const [key, value] of Object.entries(attributes)) item.setAttribute(key, value); svg.append(item);};
    const cloud = () => shape('path', {d:'M7 22a6 6 0 0 1 0-12 8 8 0 0 1 15 1 5.5 5.5 0 0 1 0 11Z',fill:'#f1f5fa',stroke:'#aab8c8','stroke-width':.6});
    if (kind === '湿度') {
      const state=humidityState(amount), color={'乾燥':'#ffb34d','ふつう':'#74d6ff','高い':'#2085e8','未取得':'#a3aab4'}[state];
      shape('path',{d:'M16 3C12 10 6 16 6 22a10 10 0 0 0 20 0c0-6-6-12-10-19Z',fill:'none',stroke:color,'stroke-width':2});
      if(state==='乾燥')shape('path',{d:'M10 27q6 5 12 0Z',fill:color});
      if(state==='ふつう')shape('path',{d:'M8 20h16v2a8 8 0 0 1-16 0Z',fill:color});
      if(state==='高い')shape('path',{d:'M16 7C12 13 8 17 8 22a8 8 0 0 0 16 0c0-5-4-9-8-15Z',fill:color});
    } else if(kind==='傘') {
      const color=!Number.isFinite(amount)?'#a3aab4':amount<40?'#89d9ff':amount<=70?'#40acff':'#1476dc';
      shape('path',{d:'M3 17a13 13 0 0 1 26 0q-4-4-8 0-5-4-10 0-4-4-8 0Z',fill:color});
      shape('path',{d:'M16 3v24q0 5-5 2',fill:'none',stroke:color,'stroke-width':2});
    } else if(kind==='風') shape('path',{d:'M3 11h18q7 0 5-5t-6 0M3 17h24M3 23h15q7 0 5 5t-6 0',fill:'none',stroke:'#73e2d5','stroke-width':2,'stroke-linecap':'round'});
    else if(kind==='未取得') {shape('circle',{cx:16,cy:16,r:10,fill:'none',stroke:'#a3aab4','stroke-width':2});shape('path',{d:'M9 16h14',stroke:'#a3aab4','stroke-width':2});}
    else {
      if(kind.startsWith('晴れ')) {
        if(night) shape('path',{d:'M23 3a13 13 0 1 0 6 20A12 12 0 0 1 23 3Z',fill:'#ffe79b'});
        else {shape('circle',{cx:16,cy:13,r:7,fill:'#ffb13b'});for(let i=0;i<8;i++){const r=i*Math.PI/4;shape('path',{d:`M${16+10*Math.cos(r)} ${13+10*Math.sin(r)}L${16+13*Math.cos(r)} ${13+13*Math.sin(r)}`,stroke:'#ffb13b','stroke-width':2});}}
      }
      if(kind==='晴れ時々曇り')for(const part of [...svg.children])part.setAttribute('transform','translate(-3 -3) scale(.85)');
      if(kind!=='晴れ')cloud();
      if(kind==='霧')for(const y of [23,27,31])shape('path',{d:`M3 ${y}h26`,stroke:'#bacbd8','stroke-width':1.5});
      if(kind==='雪')for(const x of [8,17,26])shape('path',{d:`M${x} 24v7m-3-3.5h6m-5-2 4 4m0-4-4 4`,stroke:'#a4eaff','stroke-width':1.2});
      if(kind==='小雨'||kind==='雨')for(const x of (kind==='小雨'?[10,23]:[7,17,27]))shape('path',{d:`M${x} 23q-5 7-1 8t1-8Z`,fill:'#45adff'});
      if(kind==='雷')shape('path',{d:'M16 19h8l-6 7h5L12 32l4-8h-5Z',fill:'#ffde45'});
    }
    return svg;
  }
  const twoDigitDate = (date, zone='UTC') => new Intl.DateTimeFormat('ja-JP',{timeZone:zone,month:'2-digit',day:'2-digit'}).format(date)+'（'+new Intl.DateTimeFormat('ja-JP',{timeZone:zone,weekday:'short'}).format(date)+'）';
  // 天気の取得結果を画面に表示する。
  function showWeather(data) {
    const forecast = root.querySelector('.forecast');
    forecast.replaceChildren();
    if (!data.value) {put('.weather-status', '天気を取得できません。後で自動更新します。'); return;}
    const {current, daily} = data.value;
    put('.temperature', value(current.temperature_2m, '°C'));
    root.querySelector('.weather-icon').replaceChildren(weatherGraphic(current.weather_code, weatherKind(current.weather_code), null, current.is_day === 0));
    put('.condition', weatherKind(current.weather_code));
    const details=root.querySelector('.weather-details'); details.replaceChildren();
    for(const [kind,number,unit,label] of [['湿度',current.relative_humidity_2m,'%', '湿度'],['傘',daily[0]?.precipitation_probability_max,'%', '降水確率'],['風',current.wind_speed_10m,'m/s', '風速']]) {
      const cell=node('span'), description=label+' '+value(number,unit)+(kind==='湿度'?'（'+humidityState(number)+'）':'');
      cell.title=description;cell.setAttribute('aria-label',description);cell.append(weatherGraphic(null,kind,number),node('span',(kind==='傘'?'降水':label)+' '+value(number,unit)));details.append(cell);
    }
    const headings=node('div',undefined,'forecast-head');headings.append(node('span',''),node('span',''),node('span','最高 / 最低'),node('span','降水'));forecast.append(headings);
    for (const row of daily) {
      const date = new Date(row.date + 'T00:00:00Z');
      const weekday = new Intl.DateTimeFormat('ja-JP', {timeZone: 'UTC', weekday: 'short'}).format(date);
      const day = twoDigitDate(date);
      const line = node('div');
      const className = holidayNames[row.date] || weekday === '日' ? 'sunday' : weekday === '土' ? 'saturday' : '';
      const temperature = number => Number.isFinite(number) ? number.toFixed(1)+'°C' : '未取得';
      line.className='forecast-row';
      line.append(node('span',day,className),weatherGraphic(row.weather_code),node('span',temperature(row.temperature_2m_max),'high'),node('span','/','divider'),node('span',temperature(row.temperature_2m_min),'low'),weatherGraphic(null,'傘',row.precipitation_probability_max),node('span',value(row.precipitation_probability_max,'%'),'probability'));
      forecast.append(line);
    }
    put('.weather-status', data.stale ? '前回取得した天気です' : 'Open-Meteo');
  }
  // ニュースの取得結果を画面に表示する。
  function showNews(data) {
    const list = root.querySelector('.news-items');
    list.replaceChildren();
    if (!data.value) {list.append(node('p', 'ニュースを取得できません。後で自動更新します。')); return;}
    for (const item of data.value.slice(0, 5)) {
      const row = node('div', undefined, 'news-item');
      const link = node('a', item.title);
      const url = new URL(item.url);
      if (url.protocol !== 'https:' || !['www.4gamer.net','gihyo.jp'].includes(url.hostname)) continue;
      link.href = url.href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      let picture = node('span', undefined, 'news-placeholder '+(item.source==='gihyo.jp'?'news-it':'news-game')); picture.innerHTML=item.source==='gihyo.jp'?'<svg viewBox="0 0 32 32"><rect x="4" y="5" width="24" height="17" rx="2"/><path d="M16 22v5M10 27h12M12 10l-4 4 4 4m8-8 4 4-4 4"/></svg>':'<svg viewBox="0 0 32 32"><path d="M9 9h14q5 0 6 14 0 6-7-1H10q-7 7-7 1Q4 9 9 9Z M10 12v8m-4-4h8m7-2h1m3 4h1"/></svg>';
      if (item.source !== 'gihyo.jp' && typeof item.image === 'string' && /^data:image\/(jpeg|png);base64,[A-Za-z0-9+/=]+$/.test(item.image) && item.image.length < 175000) {
        picture = node('img');
        picture.src = item.image;
        picture.alt = '';
        picture.loading = 'lazy';
        picture.referrerPolicy = 'no-referrer';
      }
      const headline=node('div',undefined,'news-headline');headline.append(link,node('small',item.source || '4Gamer','news-source'));
      row.append(picture,headline,node('time',item.date?twoDigitDate(new Date(item.date),window.homepageDisplay?.timezone || 'Asia/Tokyo'):'日付未取得'));
      list.append(row);
    }
    if (data.stale) list.append(node('p', '前回取得したニュースです'));
  }
  // 各取得を独立させ、1つの失敗でほかの部品を消さない。
  async function refresh() {
    for (const [name, display] of [['weather', showWeather], ['news', showNews], ['holidays', data => {holidayNames = data.value || {}; calendar();}]]) {
      fetch(`/information/${name}`, {credentials: 'omit', redirect: 'error'}).then(response => {
        if (!response.ok) throw Error('unavailable');
        return response.json();
      }).then(display).catch(() => display({value: null, stale: true}));
    }
  }
  // Homepageが描いた分類の手前に、追加情報欄を1回だけ作る。
  function install() {
    const groups = document.getElementById('layout-groups') || document.getElementById('services');
    if (!groups || document.getElementById('homepage-information')) return false;
    root = node('aside', undefined, 'information');
    root.id = 'homepage-information';
    root.innerHTML = '<div class="clock-calendar"><section><h2><span class="symbol">◷</span>時刻</h2><div class="clock"><i class="hour-hand"></i><i class="minute-hand"></i><i class="second-hand"></i></div><p class="digital"></p></section><section><h2><span class="symbol">▦</span>カレンダー</h2><nav><button type="button" class="previous" aria-label="前の月">‹</button><b class="month-name"></b><button type="button" class="next" aria-label="次の月">›</button></nav><div class="days"></div><button type="button" class="current" aria-label="今日へ戻る"></button><small class="holiday-status"></small></section></div><section><h2><span class="symbol">☼</span><span class="weather-heading">今日の天気（東京）</span></h2><div class="weather-current"><span class="weather-icon"></span><div><p class="temperature">未取得</p><p class="condition"></p></div></div><p class="weather-details"></p><h2 class="week-title">今週の天気</h2><div class="forecast"></div><small class="weather-status">取得中</small></section><section class="news-panel"><h2><span class="symbol">▥</span>オタク系 NEWS（直近）</h2><div class="news-items">取得中</div><a class="news-more" href="https://www.4gamer.net/" target="_blank" rel="noopener noreferrer">4Gamer</a><a class="news-more" href="https://gihyo.jp/" target="_blank" rel="noopener noreferrer">gihyo.jp</a></section>';
    for (let hour = 1; hour <= 12; hour++) {
      const mark = node('span', undefined, 'clock-mark');
      mark.style.setProperty('--angle', `${hour * 30}deg`);
      const label = node('span', hour, 'clock-label');
      const angle = hour * Math.PI / 6;
      label.style.cssText = `left:${50 + 43 * Math.sin(angle)}%;top:${50 - 43 * Math.cos(angle)}%;transform:translate(-50%,-50%)`;
      root.querySelector('.clock').append(mark, label);
    }
    const display = window.homepageDisplay || {title: 'Gamer-Iris LAB', subtitle: 'My Infrastructure & Services'};
    const bar = node('header', undefined, 'homepage-brandbar');
    const brand = node('div', undefined, 'homepage-brand');
    const logo = node('img'); logo.src = '/images/logo-lab.svg'; logo.alt = '';
    const titles = node('div'); titles.append(node('h1', display.title), node('p', display.subtitle));
    brand.append(logo, titles);
    const search = node('form', undefined, 'homepage-search');
    search.setAttribute('role', 'search');
    const google = node('img'); google.src = '/images/logo-google.svg'; google.alt = '';
    const input = node('input'); input.type = 'search'; input.placeholder = 'Google で検索...'; input.autocomplete = 'off'; input.name = 'q'; input.setAttribute('aria-label', 'Google検索');
    const submit = node('button'); submit.append(outlineIcon(6)); submit.type = 'submit'; submit.setAttribute('aria-label', '検索');
    search.append(google, input, submit);
    search.onsubmit = event => {event.preventDefault(); if (input.value.trim()) window.open('https://www.google.com/search?' + new URLSearchParams({q: input.value}).toString(), '_blank', 'noopener,noreferrer');};
    const gear = node('a', '⚙', 'homepage-settings-link');
    gear.href = window.homepageDisplay?.settingsURL || '#'; gear.target = '_blank'; gear.rel = 'noopener noreferrer'; gear.setAttribute('aria-label', 'Homepageの設定');
    bar.append(brand, search, gear); groups.before(bar);
    const layout = node('div', undefined, 'homepage-layout');
    groups.before(layout);
    layout.append(root, groups);
    const colors = ['#72d3ff', '#70f4b1', '#cd9cff', '#ffadd7', '#ffd18c', '#73edff'];
    [...groups.children].forEach((group, index) => {
      group.classList.add('service-group');
      group.style.setProperty('--group-color', colors[index % colors.length]);
      const heading = group.querySelector('h2,h3');
      if (heading) heading.prepend(outlineIcon(index % 6));
    });
    groups.querySelectorAll('.service').forEach(service => {
      const link = service.querySelector('a[href]');
      if (link) {link.target = '_blank'; link.rel = 'noopener noreferrer';}
      else {const inner = service.firstElementChild; if (inner) {inner.classList.add('homepage-disabled'); inner.setAttribute('aria-disabled', 'true');}}
    });
    const statusLabels = {up: '稼働中', down: '停止中', unknown: '確認中'};
    groups.querySelectorAll('.service').forEach(service => {
      const icon = service.querySelector('.service-icon');
      if (!icon) return;
      const badge = node('span', undefined, 'link-state');
      badge.dataset.state = 'unknown'; badge.title = statusLabels.unknown;
      badge.setAttribute('role', 'img'); badge.setAttribute('aria-label', statusLabels.unknown);
      icon.append(badge);
    });
    const updateStates = async () => {
      try {
        const response = await fetch('/information/status', {credentials:'omit', redirect:'error'});
        if (!response.ok) throw Error('unavailable');
        const rows = await response.json();
        if (!Array.isArray(rows) || rows.length > 100) throw Error('invalid');
        for (const row of rows) {
          if (!Object.hasOwn(statusLabels, row.state) || !/^[a-z][a-z0-9-]{0,39}$/.test(row.id)) throw Error('invalid');
          const badge = document.getElementById(row.id)?.querySelector('.link-state');
          const label = row.state === 'unknown' && row.checkedAt ? '確認対象外' : statusLabels[row.state];
          if (badge) {badge.dataset.state = row.state; badge.title = label; badge.setAttribute('aria-label', label);}
        }
      } catch {groups.querySelectorAll('.link-state').forEach(badge => {badge.dataset.state='unknown'; badge.title=statusLabels.unknown; badge.setAttribute('aria-label',statusLabels.unknown);});}
    };
    updateStates(); setInterval(updateStates, 30000);
    const footer = document.getElementById('footer');
    if (footer) footer.replaceChildren(node('span', '© ' + new Date().getFullYear() + ' Gamer-Iris LAB. All rights reserved.'), node('small', 'Weather: Open-Meteo · News: '+({both:'4Gamer / gihyo.jp',gihyo:'gihyo.jp','4gamer':'4Gamer'}[window.homepageNewsFeed] || '4Gamer / gihyo.jp')));
    root.querySelector('.previous').onclick = () => moveMonth(-1);
    root.querySelector('.next').onclick = () => moveMonth(1);
    root.querySelector('.current').onclick = () => {month = null; calendar();};
    calendar();
    clock();
    let day = today();
    setInterval(() => {clock(); if (day !== today()) {if (month === day.slice(0, 7)) month = today().slice(0, 7); day = today(); calendar();}}, 1000);
    refresh();
    setInterval(refresh, 1800000);
    let composing = false;
    document.addEventListener('compositionstart', () => {composing = true;});
    document.addEventListener('compositionend', () => {composing = false;});
    const savedScroll = sessionStorage.getItem('homepage-scroll');
    if (savedScroll) {
      try {const point = JSON.parse(savedScroll); window.scrollTo(Number(point.x) || 0, Number(point.y) || 0);} catch {}
      sessionStorage.removeItem('homepage-scroll');
    }
    const tick = window.homepageRefresh({
      minutes: display.refresh_minutes ?? 30, now: Date.now,
      visible: () => document.visibilityState === 'visible', online: () => navigator.onLine,
      editing: () => composing || [...document.querySelectorAll('input,textarea')].some(field => field.value.length > 0),
      probe: async () => {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 5000);
        try {const response = await fetch('/api/hash', {cache:'no-store', redirect:'error', credentials:'omit', signal:controller.signal}); return response.ok;}
        finally {clearTimeout(timeout);}
      },
      reload: () => {sessionStorage.setItem('homepage-scroll', JSON.stringify({x:window.scrollX, y:window.scrollY})); window.location.reload();}
    });
    setInterval(tick, 1000);
    document.addEventListener('visibilitychange', tick);
    window.addEventListener('online', tick);
    return true;
  }
  // 表示の初期化と情報の取得を開始する。
  async function boot() {
    let configuration;
    try {
      const controller = new AbortController(), timer = setTimeout(() => controller.abort(), 5000);
      try {
        const response = await fetch('/information/config', {credentials:'omit', redirect:'error', cache:'no-store', signal:controller.signal});
        if (!response.ok) throw Error('configuration unavailable');
        configuration = await response.json();
        if (!Array.isArray(configuration.links) || configuration.links.length > 100) throw Error('configuration rejected');
        window.homepageDisplay = {...window.homepageDisplay, ...configuration, refresh_minutes:configuration.refreshMinutes};
      } finally {clearTimeout(timer);}
    } catch {configuration = null;}
    const begin = () => {
      const groups = document.getElementById('layout-groups') || document.getElementById('services');
      if (!groups) return false;
      if (configuration) {
        const sections = new Map();
        for (const link of configuration.links.filter(link => link.visible)) {
          if (!/^[a-z][a-z0-9-]{0,39}$/.test(link.id) || !/^[a-z0-9-]+$/.test(link.icon)) continue;
          if (!sections.has(link.group)) {const section = node('section', undefined, 'service-group'); section.append(node('h2', link.group), node('ul')); sections.set(link.group, section);}
          const service = node('li', undefined, 'service'); service.id = link.id;
          const anchor = node(link.url ? 'a' : 'div', undefined, link.url ? '' : 'homepage-disabled');
          if (link.url) {const parsed = new URL(link.url); if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password) continue; anchor.href = parsed.href; anchor.target = '_blank'; anchor.rel = 'noopener noreferrer';}
          const icon = node('span', undefined, 'service-icon'), image = node('img'); image.src = '/images/logo-' + link.icon + '.svg'; image.alt = ''; icon.append(image);
          anchor.append(icon, node('span', link.name, 'service-name')); service.append(anchor); sections.get(link.group).querySelector('ul').append(service);
        }
        groups.replaceChildren(...sections.values());
        window.HomepageAppearance?.font(configuration.font);
        const backdrop = document.getElementById('background');
        document.documentElement.dataset.homepageBackground = configuration.background;
        window.homepageNewsFeed = configuration.newsFeed;
        const credit=document.querySelector('#footer small');
        if(credit)credit.textContent='Weather: Open-Meteo · News: '+({both:'4Gamer / gihyo.jp',gihyo:'gihyo.jp', '4gamer':'4Gamer'}[configuration.newsFeed] || '4Gamer / gihyo.jp');
        if (backdrop && ['starlit-lake', 'flame-warrior', 'uploaded'].includes(configuration.background)) {
          const source = configuration.background === 'uploaded' ? '/information/background' : '/images/' + configuration.background + '.webp';
          backdrop.style.backgroundImage = 'linear-gradient(#000000' + Math.round(configuration.darkness * 255 / 100).toString(16).padStart(2,'0') + ',#000000' + Math.round(configuration.darkness * 255 / 100).toString(16).padStart(2,'0') + '),url("' + source + '")';
          window.HomepageAppearance?.background(backdrop, configuration, source);
        }
      }
      return install();
    };
    if (!begin()) {const observer = new MutationObserver(() => {if (begin()) observer.disconnect();}); observer.observe(document.documentElement, {childList:true, subtree:true});}
  }
  boot();
})();
