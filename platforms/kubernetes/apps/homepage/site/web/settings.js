/*
######################################################################################################################################################
# ファイル   : settings.js
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
*/
(() => {
  fetch('/api/appearance', {credentials:'same-origin', redirect:'error'}).then(response => response.json()).then(value => window.HomepageAppearance?.font(value.font)).catch(() => window.HomepageAppearance?.font());
  const $ = selector => document.querySelector(selector);
  const form = $('#configuration');
  let csrf = '', saved, draft, defaults, icons = [], groups = [], places = [], previewURL;
  let warning = '';
  const notice = message => {$('#notice').textContent = warning || message;};
  const api = async (route, value) => {
    const response = await fetch('/api/' + route, {method:value === undefined ? 'GET' : 'POST', credentials:'same-origin', redirect:'error',
      headers:value === undefined ? {} : {'Content-Type':'application/json', 'X-CSRF-Token':csrf}, body:value === undefined ? undefined : JSON.stringify(value)});
    const data = await response.json();
    if (!response.ok) throw Error(data.error || '操作を完了できませんでした');
    return data;
  };
  const handle = action => async event => {event?.preventDefault(); try {await action(event);} catch (error) {notice(error.message);}};
  // 指定した属性と値で入力要素を作る。
  function control(tag, value, attributes = {}) {
    const element = document.createElement(tag);
    Object.assign(element, attributes);
    if (value !== undefined) element.value = value;
    return element;
  }
  // 選択肢を作り、現在の値を選択する。
  function options(values, selected) {
    const element = control('select');
    values.forEach(value => {const option = document.createElement('option'); option.value = value; option.textContent = value; element.append(option);});
    element.value = selected;
    return element;
  }
  // 現在の設定を編集画面に反映する。
  function paint() {
    for (const key of ['font', 'title', 'subtitle', 'timezone', 'refreshMinutes', 'newsFeed', 'positionDesktop', 'positionMobile', 'darkness']) form.elements[key].value = draft[key];
    form.elements.background.value = draft.background;
    $('#location-current').textContent = '現在の地域: ' + draft.location.name;
    $('#links').replaceChildren();
    draft.links.forEach((link, index) => {
      const row = document.createElement('div'); row.className = 'link-row';
      const name = control('input', link.name, {maxLength:60, ariaLabel:'表示名'});
      const url = control('input', link.url, {type:'url', maxLength:2048, ariaLabel:'リンク先'});
      const group = options(groups, link.group), icon = options(icons, link.icon);
      group.setAttribute('aria-label', '分類'); icon.setAttribute('aria-label', 'アイコン');
      const visible = control('input', undefined, {type:'checkbox', checked:link.visible, ariaLabel:'表示する'});
      for (const [input, key] of [[name, 'name'], [url, 'url'], [group, 'group'], [icon, 'icon']]) input.oninput = () => {link[key] = input.value; changed();};
      visible.onchange = () => {link.visible = visible.checked; changed();};
      row.append(name, url, group, icon, visible);
      for (const [label, move] of [['上へ', -1], ['下へ', 1], ['削除', 0]]) {
        const button = control('button', undefined, {type:'button', textContent:label});
        button.disabled = move && (index + move < 0 || index + move >= draft.links.length);
        button.onclick = () => {if (!move) draft.links.splice(index, 1); else [draft.links[index], draft.links[index + move]] = [draft.links[index + move], draft.links[index]]; paint();};
        row.append(button);
      }
      $('#links').append(row);
    });
    window.HomepageAppearance?.font(draft.font);
    changed();
  }
  // 入力欄の値を表示設定にまとめる。
  function read() {
    for (const key of ['font', 'title', 'subtitle', 'timezone', 'newsFeed', 'positionDesktop', 'positionMobile', 'background']) draft[key] = form.elements[key].value;
    draft.refreshMinutes = Number(form.elements.refreshMinutes.value); draft.darkness = Number(form.elements.darkness.value);
    return structuredClone(draft);
  }
  // 入力の変更を編集画面に反映する。
  function changed() {
    const keys = Object.keys(draft).filter(key => JSON.stringify(draft[key]) !== JSON.stringify(defaults[key]));
    $('#changed').textContent = keys.length ? '初期値から変更: ' + keys.join('、') : '初期値と同じです';
  }
  // 保存済みの設定を取得して編集画面を更新する。
  async function load() {
    const data = await api('config'); csrf = data.csrf; defaults = data.defaults; saved = data.current; draft = structuredClone(saved);
    warning = data.warning || '';
    notice('');
    icons = data.icons; groups = data.groups;
    form.querySelector('[value=uploaded]').disabled = !data.uploaded;
    $('#remove-background').disabled = !data.uploaded;
    $('#login').hidden = true; $('#editor').hidden = false; paint();
    for (const image of document.querySelectorAll('[data-background]')) image.src = '/api/background/' + image.dataset.background;
  }
  $('#login').onsubmit = handle(async () => {
    const field = $('#login input');
    try {const data = await api('login', {password:field.value}); csrf = data.csrf;} finally {field.value = '';}
    await load(); notice('パスワードを確認しました');
  });
  form.oninput = () => {read(); window.HomepageAppearance?.font(draft.font); changed();};
  form.onsubmit = handle(async () => {await api('save', read()); await load(); notice('保存しました。次の自動更新で全端末に反映されます');});
  $('#cancel').onclick = () => {draft = structuredClone(saved); paint(); $('#preview-pane').hidden = true; notice('保存前の変更を取り消しました');};
  for (const action of ['undo', 'reset']) $('#' + action).onclick = handle(async () => {await api(action, {}); await load(); notice('保存済みの設定を更新しました');});
  $('#logout').onclick = handle(async () => {await api('logout', {}); location.reload();});
  $('#add-link').onclick = () => {read(); draft.links.push({id:'link-' + crypto.randomUUID().replaceAll('-', '').slice(0, 20), name:'新しいリンク', url:'', group:groups[0], icon:icons[0], visible:true}); paint();};
  $('#search-location').onclick = handle(async () => {
    const data = await api('geocode', {name:$('#location-search').value}); places = data.value;
    const placeholder = document.createElement('option'); placeholder.value = ''; placeholder.textContent = '地域を選んでください';
    $('#location-results').replaceChildren(placeholder, ...places.map((place, index) => {const option = document.createElement('option'); option.value = index; option.textContent = place.name; return option;}));
    notice('地域を候補から選んでください');
  });
  $('#location-results').onchange = () => {if ($('#location-results').value === '') return; const place = places[Number($('#location-results').value)]; if (place) {read(); draft.location = place; paint();}};
  $('#remove-background').onclick = handle(async () => {await api('background/delete', {}); await load(); notice('アップロード画像を削除しました');});
  // canvasへの描画から作り直し、元画像の付加情報やファイル名を送信しない。
  $('#upload').onchange = handle(async () => {
    const input = $('#upload'), file = input.files[0]; if (!file) return;
    try {
      if (file.size > 20 * 1024 * 1024) throw Error('元画像は20MB以下にしてください');
      if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) throw Error('JPEG・PNG・WebPを選んでください。HEICを変換できない場合は、写真をJPEGで書き出して選び直してください');
      const header = new Uint8Array(await file.slice(0, 12).arrayBuffer());
      const jpeg = header[0] === 255 && header[1] === 216 && header[2] === 255;
      const png = [137, 80, 78, 71, 13, 10, 26, 10].every((value, index) => header[index] === value);
      const webp = String.fromCharCode(...header.subarray(0, 4)) === 'RIFF' && String.fromCharCode(...header.subarray(8, 12)) === 'WEBP';
      if (!(file.type === 'image/jpeg' && jpeg || file.type === 'image/png' && png || file.type === 'image/webp' && webp)) throw Error('画像の形式が拡張子と一致しません。JPEG・PNG・WebPで保存し直してください');
      const bitmap = await createImageBitmap(file);
      try {
        const ratio = Math.min(1, 2560 / Math.max(bitmap.width, bitmap.height));
        const canvas = document.createElement('canvas'); canvas.width = Math.max(1, Math.round(bitmap.width * ratio)); canvas.height = Math.max(1, Math.round(bitmap.height * ratio));
        const context = canvas.getContext('2d', {alpha:false}); context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        const sample = document.createElement('canvas'); sample.width = sample.height = 16;
        const sampleContext = sample.getContext('2d'); sampleContext.drawImage(canvas, 0, 0, 16, 16);
        const pixels = sampleContext.getImageData(0, 0, 16, 16).data;
        let brightness = 0;
        for (let i = 0; i < pixels.length; i += 4) brightness += (pixels[i] * .2126 + pixels[i + 1] * .7152 + pixels[i + 2] * .0722) / 255;
        const initialDarkness = Math.round(20 + 45 * brightness / 256);
        const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/webp', .85));
        if (!blob || blob.type !== 'image/webp' || blob.size > 2097152) throw Error('変換後の画像が2MBを超えたか、WebPへ変換できませんでした。小さい画像を選んでください');
        const bytes = window.stripCanvasMetadata(new Uint8Array(await blob.arrayBuffer()));
        let binary = ''; for (let offset = 0; offset < bytes.length; offset += 8192) binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192));
        await api('background', {webp:btoa(binary)}); await load();
        draft.background = 'uploaded'; draft.darkness = initialDarkness; paint();
        notice('画像を差し替えました。「アップロードした画像」を選んで見本を確認し、保存してください');
      } finally {bitmap.close();}
    } finally {input.value = '';}
  });
  $('#preview').onclick = handle(async () => {
    const data = await api('preview', read()), value = data.value, pane = $('#preview-content'); pane.replaceChildren();
    const address = value.background === 'uploaded' ? '/api/background-preview' : '/api/background/' + value.background;
    const response = await fetch(address, {credentials:'same-origin', redirect:'error', cache:'no-store'});
    if (!response.ok) throw Error('背景の見本を取得できませんでした');
    if (previewURL) URL.revokeObjectURL(previewURL);
    previewURL = URL.createObjectURL(await response.blob());
    pane.style.backgroundImage = 'linear-gradient(rgba(0,0,0,' + value.darkness / 100 + '),rgba(0,0,0,' + value.darkness / 100 + ')),url("' + previewURL + '")';
    pane.style.backgroundPosition = matchMedia('(max-width:700px)').matches ? value.positionMobile : value.positionDesktop;
    window.HomepageAppearance?.background(pane, value, previewURL);
    window.HomepageAppearance?.font(value.font);
    const heading = document.createElement('h2'); heading.textContent = value.title; pane.append(heading);
    const subtitle = document.createElement('p'); subtitle.textContent = value.subtitle; pane.append(subtitle);
    for (const link of value.links.filter(link => link.visible)) {const element = document.createElement('a'); element.textContent = link.name; if (link.url) element.href = link.url; element.target = '_blank'; element.rel = 'noopener noreferrer'; pane.append(element);}
    $('#preview-pane').hidden = false;
  });
  form.addEventListener('change', event => {
    if (event.target.name !== 'background') return;
    const selected = form.elements.background.value;
    form.elements.darkness.value = { 'starlit-lake':20, 'flame-warrior':20, uploaded:40 }[selected];
    form.elements.positionDesktop.value = selected === 'flame-warrior' ? 'right' : 'center';
    form.elements.positionMobile.value = 'center';
    read(); changed();
  });
  load().catch(() => {$('#login').hidden = false; $('#editor').hidden = true;});
})();
