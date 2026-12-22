'use strict';

const $ = (sel) => document.querySelector(sel);
const ui = {
  file: $('#file'), list: $('#list'), transfers: $('#transfers'), summary: $('#summary'),
  keep: $('#keep'), host: $('#host'), dest: $('#dest'), dot: $('#dot'),
  sheet: $('#sheet'), url: $('#shortcutUrl'), copy: $('#copy'),
};
const ICON_OK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
const ICON_ERR = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"><path d="M12 6.5v7"/><path d="M12 17.5h.01"/></svg>';

let uploadUrl = new URL('upload', location.href).href;
const queue = [];
let active = null;
let total = 0;
// Tanda actual: la PC espera a tenerla completa para avisar una sola vez (no un aviso por archivo).
let batch = null;
let sent = 0;

/* ---------- estado de la PC ---------- */
async function ping() {
  try {
    const res = await fetch('info', { cache: 'no-store' });
    const info = await res.json();
    ui.host.textContent = info.host;
    ui.dest.textContent = info.dest;
    document.title = `Enviar a ${info.host}`;
    ui.dot.classList.remove('off');
    ui.dot.title = 'Conectado';
    onInfo(info);
  } catch {
    ui.dot.classList.add('off');
    ui.dot.title = 'Sin conexión con la PC';
  }
}
setInterval(() => { if (!document.hidden) ping(); }, 15000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) ping(); });

/* ---------- elegir o soltar archivos ---------- */
ui.file.addEventListener('change', () => {
  enqueue([...ui.file.files]);
  ui.file.value = '';
});

let dragDepth = 0;
const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes('Files');
document.addEventListener('dragenter', (e) => {
  if (!hasFiles(e)) return;
  e.preventDefault();
  dragDepth++;
  document.body.classList.add('dragging');
});
document.addEventListener('dragover', (e) => { if (hasFiles(e)) e.preventDefault(); });
document.addEventListener('dragleave', () => {
  if (--dragDepth <= 0) { dragDepth = 0; document.body.classList.remove('dragging'); }
});
document.addEventListener('drop', (e) => {
  e.preventDefault();
  dragDepth = 0;
  document.body.classList.remove('dragging');
  enqueue([...(e.dataTransfer?.files || [])]);
});

/* ---------- cola de envíos (uno a la vez: aprovecha todo el WiFi) ---------- */
function enqueue(files) {
  if (!files.length) return;
  for (const file of files) {
    queue.push({ file, row: addRow(file), batch: joinBatch() });
    total++;
  }
  ui.transfers.hidden = false;
  pump();
}

function pump() {
  updateSummary();
  if (active) return;
  active = queue.shift() || null;
  ui.keep.hidden = !active;
  if (!active) { closeBatch(); return; }
  upload(active).then(() => { active = null; pump(); });
}

/* Cada archivo nuevo (o reintento) se suma a la tanda en curso, o abre una nueva. */
function joinBatch() {
  batch ??= { id: Math.random().toString(36).slice(2, 10) + Date.now().toString(36), total: 0 };
  batch.total++;
  return batch;
}

/* Ya no queda nada en cola: avisar a la PC que la tanda terminó (aunque alguno haya fallado). */
function closeBatch() {
  if (!batch) return;
  const { id } = batch;
  batch = null;
  fetch('done', { method: 'POST', headers: { 'X-Batch': id }, keepalive: true }).catch(() => {});
}

function upload({ file, row, batch: group }) {
  return new Promise((resolve) => {
    row.li.className = 'item active';
    row.state.innerHTML = '';
    row.sub.textContent = 'Conectando…';
    const started = performance.now();
    const xhr = new XMLHttpRequest();
    xhr.open('POST', 'upload');
    xhr.setRequestHeader('X-Filename', encodeURIComponent(file.name));
    xhr.setRequestHeader('X-Batch', group.id);
    xhr.setRequestHeader('X-Total', String(group.total));
    xhr.upload.onprogress = (e) => {
      if (!e.lengthComputable) return;
      const pct = e.loaded / e.total;
      const secs = (performance.now() - started) / 1000;
      row.bar.style.width = `${(pct * 100).toFixed(1)}%`;
      row.sub.textContent = `${Math.round(pct * 100)}% · ${size(e.loaded / Math.max(secs, 0.001))}/s`;
    };
    xhr.onload = () => {
      if (xhr.status === 200) {
        const secs = (performance.now() - started) / 1000;
        row.li.className = 'item ok';
        row.bar.style.width = '100%';
        row.state.innerHTML = ICON_OK;
        const folder = savedFolder(xhr.getResponseHeader('X-Saved'));
        row.sub.textContent = `${size(file.size)} · ${secs < 1 ? 'al instante' : `${secs.toFixed(1)} s`}`
          + (folder ? ` · ${folder}` : '');
        sent++;
      } else {
        fail(file, row, xhr.responseText.trim() || `Error ${xhr.status}`);
      }
      resolve();
    };
    xhr.onerror = () => { fail(file, row, 'Sin conexión con la PC'); resolve(); };
    xhr.onabort = xhr.onerror;
    xhr.send(file);
  });
}

function fail(file, row, message) {
  row.li.className = 'item err';
  row.state.innerHTML = ICON_ERR;
  row.sub.textContent = `${message} · Toca para reintentar`;
  row.bar.style.width = '0';
  row.li.addEventListener('click', () => {
    row.li.className = 'item';
    row.state.innerHTML = '';
    row.sub.textContent = `En cola · ${size(file.size)}`;
    queue.push({ file, row, batch: joinBatch() });
    pump();
  }, { once: true });
}

/* ---------- interfaz ---------- */
function addRow(file) {
  const li = document.createElement('li');
  li.className = 'item';
  li.innerHTML = '<div class="thumb"></div><div class="meta"><div class="name"></div><div class="sub"></div><div class="bar"><i></i></div></div><div class="state"></div>';
  li.querySelector('.name').textContent = file.name;
  const row = { li, sub: li.querySelector('.sub'), bar: li.querySelector('.bar i'), state: li.querySelector('.state') };
  row.sub.textContent = `En cola · ${size(file.size)}`;

  const thumb = li.querySelector('.thumb');
  thumb.textContent = extension(file.name);
  if (file.type.startsWith('image/')) {
    const img = new Image();
    img.alt = '';
    img.onload = () => { thumb.textContent = ''; thumb.append(img); URL.revokeObjectURL(img.src); };
    img.onerror = () => URL.revokeObjectURL(img.src);
    img.src = URL.createObjectURL(file);
  }
  ui.list.prepend(li);
  return row;
}

function updateSummary() {
  const pending = queue.length + (active ? 1 : 0);
  ui.summary.textContent = pending ? `${sent} de ${total}` : `${sent} ${sent === 1 ? 'enviado' : 'enviados'}`;
}

/* Carpeta donde la PC archivó el envío ("Documentos/Bancarios"), según la cabecera X-Saved. */
function savedFolder(header) {
  try {
    const paths = JSON.parse(header || '[]');
    const slash = paths.length ? paths[0].lastIndexOf('/') : -1;
    return slash > 0 ? paths[0].slice(0, slash) : '';
  } catch {
    return '';
  }
}

function extension(name) {
  const dot = name.lastIndexOf('.');
  return dot > 0 ? name.slice(dot + 1, dot + 5).toUpperCase() : 'FILE';
}

function size(bytes) {
  const units = ['B', 'KB', 'MB', 'GB'];
  let i = 0;
  while (bytes >= 1024 && i < units.length - 1) { bytes /= 1024; i++; }
  return `${i ? bytes.toFixed(1) : Math.round(bytes)} ${units[i]}`;
}

/* ---------- de la PC a este dispositivo ---------- */
const inbox = { section: $('#inbox'), list: $('#inboxList'), count: $('#inboxCount') };
const ICON_DL = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4v11"/><path d="M7 10.5l5 5 5-5"/><path d="M5 19.5h14"/></svg>';
const ICON_X = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M7 7l10 10M17 7L7 17"/></svg>';
const IMAGE_RE = /\.(jpe?g|png|gif|webp|heic|heif|avif)$/i;
let inboxKey = null;

async function refreshInbox() {
  let items;
  try {
    const res = await fetch('outbox', { cache: 'no-store' });
    if (!res.ok) return;
    items = await res.json();
  } catch {
    return;
  }
  // Solo se redibuja si algo cambió (si no, cada consulta volvería a bajar las miniaturas).
  const key = items.map((i) => `${i.name}|${i.size}|${i.added}`).join('\n');
  if (key === inboxKey) return;
  inboxKey = key;
  inbox.section.hidden = !items.length;
  inbox.count.textContent = items.length === 1 ? '1 archivo' : `${items.length} archivos`;
  const photos = items.filter((i) => IMAGE_RE.test(i.name));
  const others = items.filter((i) => !IMAGE_RE.test(i.name));
  inbox.list.hidden = !others.length;
  inbox.list.replaceChildren(...others.map(inboxRow));
  renderPhotos(photos);
  saveAll.again = false;
  renderSaveAll();
}

function inboxRow(item) {
  const url = `outbox/${encodeURIComponent(item.name)}`;
  const li = document.createElement('li');
  li.className = 'item out';
  li.innerHTML = '<a class="open" target="_blank" rel="noopener"><div class="thumb"></div><div class="meta"><div class="name"></div><div class="sub"></div></div></a>'
    + `<a class="act" aria-label="Guardar">${ICON_DL}</a>`
    + `<button class="act" type="button" aria-label="Quitar de la lista">${ICON_X}</button>`;
  const [open, dl] = li.querySelectorAll('a');
  open.href = `${url}?v=${item.added}`; // ?v=: si cambia el archivo, no se usa el de la caché
  dl.href = `${url}?dl=1&v=${item.added}`;
  dl.setAttribute('download', item.name);
  dl.addEventListener('click', (e) => saveClick(e, item, open.href, dl));
  // Desde el ícono de inicio, abrir un archivo puede dejar la app sin botón para volver: mejor Compartir.
  open.addEventListener('click', (e) => {
    if (!STANDALONE || !canShareItem(item)) return;
    e.preventDefault();
    shareItem(item, dl);
  });
  li.querySelector('.name').textContent = item.name;
  li.querySelector('.sub').textContent = `${size(item.size)} · ${ago(item.added)}`;

  const thumb = li.querySelector('.thumb');
  thumb.textContent = extension(item.name);
  if (IMAGE_RE.test(item.name)) {
    const img = new Image();
    img.alt = '';
    img.decoding = 'async';
    img.onload = () => { thumb.textContent = ''; thumb.append(img); };
    img.src = open.href;
  }

  li.querySelector('button').addEventListener('click', async () => {
    li.classList.add('gone');
    if (!await removeItem(item)) li.classList.remove('gone');
  });
  return li;
}

function saveClick(e, item, openHref, button) {
  if (usesShare(item)) { // menú Compartir de iOS: Guardar imagen / Guardar en Archivos
    e.preventDefault();
    shareItem(item, button);
  } else if (atajo.on) { // el Atajo lo baja y lo guarda solo
    e.preventDefault();
    location.href = shortcutUrl(item.name);
  } else if (STANDALONE) { // desde el ícono de inicio iOS no descarga bien: ofrecer el Atajo
    e.preventDefault();
    openAtajo(openHref);
  } // en Safari: descarga normal en la misma página (iOS pregunta una vez y va a Archivos › Descargas)
}

async function removeItem(item) {
  try {
    const res = await fetch(`outbox/${encodeURIComponent(item.name)}`, { method: 'DELETE' });
    if (!res.ok) throw new Error(res.status);
  } catch {
    return false;
  }
  inboxKey = null;
  refreshInbox();
  return true;
}

/* ---------- fotos: cuadrícula y visor a pantalla completa ---------- */
// En el visor la foto es un <img> de la página: al mantenerla presionada iOS ofrece «Guardar en Fotos»
// (también desde el ícono de inicio, donde abrir otra pestaña no funciona).
const viewer = {
  dlg: $('#viewer'), slides: $('#slides'), count: $('#viewerCount'),
  save: $('#viewerSave'), del: $('#viewerDel'), photos: [], index: 0,
};
let seenPhotos = null; // nombres ya vistos: si llegan fotos nuevas, el visor se abre solo

function photoUrl(item) {
  return `outbox/${encodeURIComponent(item.name)}?v=${item.added}`;
}

function renderPhotos(photos) {
  const grid = $('#photoGrid');
  grid.hidden = !photos.length;
  grid.replaceChildren(...photos.map((item, i) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'tile';
    b.setAttribute('aria-label', item.name);
    const img = new Image();
    img.alt = '';
    img.decoding = 'async';
    img.onerror = () => { b.textContent = extension(item.name); };
    img.src = photoUrl(item);
    b.append(img);
    b.addEventListener('click', () => openViewer(i));
    return b;
  }));
  viewer.photos = photos;
  if (viewer.dlg.open) buildSlides(Math.min(viewer.index, photos.length - 1));

  if (seenPhotos) {
    const fresh = photos.findIndex((p) => !seenPhotos.has(p.name));
    if (fresh !== -1 && !document.querySelector('dialog[open]')) openViewer(fresh);
  }
  seenPhotos = new Set(photos.map((p) => p.name));
}

function buildSlides(start) {
  if (!viewer.photos.length) { viewer.dlg.close(); return; }
  viewer.slides.replaceChildren(...viewer.photos.map((item) => {
    const fig = document.createElement('figure');
    const img = new Image();
    img.alt = item.name;
    img.decoding = 'async';
    img.src = photoUrl(item);
    fig.append(img);
    return fig;
  }));
  requestAnimationFrame(() => {
    viewer.slides.scrollLeft = start * viewer.slides.clientWidth;
    setSlide(start);
  });
}

function setSlide(i) {
  viewer.index = Math.max(0, Math.min(i, viewer.photos.length - 1));
  const item = viewer.photos[viewer.index];
  if (!item) return;
  viewer.count.textContent = viewer.photos.length > 1 ? `${viewer.index + 1} de ${viewer.photos.length}` : item.name;
  viewer.save.href = `outbox/${encodeURIComponent(item.name)}?dl=1&v=${item.added}`;
  viewer.save.setAttribute('download', item.name);
  const share = usesShare(item);
  if (share) prepare(item).catch(() => {}); // lista antes del toque
  $('#viewerHint').hidden = share;
  viewer.save.textContent = share ? 'Guardar en Fotos' : atajo.on ? 'Guardar con el Atajo' : 'Guardar en Archivos';
}

function openViewer(i) {
  viewer.dlg.showModal();
  buildSlides(i);
}

viewer.slides.addEventListener('scroll', () => {
  const w = viewer.slides.clientWidth;
  if (w) setSlide(Math.round(viewer.slides.scrollLeft / w));
}, { passive: true });
viewer.save.addEventListener('click', (e) => {
  const item = viewer.photos[viewer.index];
  if (!item) return;
  if (STANDALONE && !atajo.on && !usesShare(item)) viewer.dlg.close(); // se abre la hoja del Atajo
  saveClick(e, item, photoUrl(item), viewer.save);
});
viewer.del.addEventListener('click', async () => {
  const item = viewer.photos[viewer.index];
  if (item) await removeItem(item);
});
$('#viewerClose').addEventListener('click', () => viewer.dlg.close());
document.addEventListener('keydown', (e) => {
  if (!viewer.dlg.open) return;
  const step = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
  if (step) viewer.slides.scrollBy({ left: step * viewer.slides.clientWidth, behavior: 'smooth' });
});

/* ---------- guardar con el menú Compartir de iOS ---------- */
// Safari solo da navigator.share en HTTPS (https_local.py). El archivo tiene que estar descargado ANTES
// de llamarlo: si la descarga tarda, el toque caduca (NotAllowedError) y se pide un segundo toque.
const TOUCH = matchMedia('(pointer: coarse)').matches; // iPhone / iPad: en la PC se descarga normal
const SHARE = TOUCH && window.isSecureContext && !!navigator.share && !!navigator.canShare;
const MB = 1 << 20;
const MAX_SHARE = 200 * MB; // más grande no cabe en la memoria de la página: descarga normal
const GROUP_FILES = 10;
const GROUP_BYTES = 60 * MB;
const ready = new Map(); // archivos ya descargados: clave → { size, file (promesa) }
const saveAll = { btn: $('#saveAll'), group: [], files: null, again: false, left: [] };
let links = null; // { http, https } si la PC ofrece HTTPS

const itemKey = (item) => `${item.name}|${item.size}|${item.added}`;

function canShareItem(item) {
  if (!SHARE || item.size > MAX_SHARE) return false;
  try {
    return navigator.canShare({ files: [new File(['x'], item.name, { type: item.type || '' })] });
  } catch {
    return false;
  }
}

/* El Atajo guarda en Archivos: aunque esté activo, las fotos van por Compartir (→ Fotos). */
function usesShare(item) {
  return (!atajo.on || IMAGE_RE.test(item.name)) && canShareItem(item);
}

function prepare(item) {
  const key = itemKey(item);
  const hit = ready.get(key);
  if (hit) { ready.delete(key); ready.set(key, hit); return hit.file; } // al final: el más reciente
  const file = fetch(photoUrl(item)).then(async (res) => {
    if (!res.ok) throw new Error(res.status);
    return new File([await res.blob()], item.name, { type: item.type || '' });
  });
  file.catch(() => ready.delete(key));
  ready.set(key, { size: item.size, file });
  let sum = 0;
  for (const [k, v] of [...ready].reverse()) { // soltar los más viejos si ocupan demasiado
    sum += v.size;
    if (sum > GROUP_BYTES * 2 && k !== key) ready.delete(k);
  }
  return file;
}

/* 'ok' | 'cancel' (cerró el menú) | 'tap' (hace falta otro toque) | 'error' */
async function share(files) {
  try {
    await navigator.share({ files }); // solo files: con título o texto iOS puede quitar «Guardar imagen»
    return 'ok';
  } catch (err) {
    return { AbortError: 'cancel', NotAllowedError: 'tap' }[err.name] || 'error';
  }
}

async function shareItem(item, button) {
  if (button.classList.contains('busy')) return;
  button.classList.remove('ready');
  button.classList.add('busy');
  let result = 'error';
  try {
    const file = await prepare(item);
    button.classList.remove('busy');
    result = await share([file]);
  } catch { /* sin conexión con la PC */ }
  button.classList.remove('busy');
  if (result === 'ok') markSaved([item]);
  if (button === viewer.save) {
    if (viewer.photos[viewer.index] !== item) return; // ya pasó a otra foto
    button.textContent = { ok: 'Listo ✓', tap: 'Toca otra vez para guardar', error: 'No se pudo · reintentar' }[result]
      || 'Guardar en Fotos';
  } else {
    button.classList.toggle('ready', result === 'tap');
    const sub = button.parentElement.querySelector('.sub');
    sub.textContent = { tap: 'Listo: toca ↓ otra vez', error: 'No se pudo · toca ↓ para reintentar' }[result]
      || `${size(item.size)} · ${ago(item.added)}`;
  }
}

/* Fotos que ya pasaron por Compartir en este dispositivo: el botón ofrece solo las nuevas. */
function savedKeys() {
  try { return new Set(JSON.parse(localStorage.getItem('guardadas') || '[]')); } catch { return new Set(); }
}
function markSaved(items) {
  const keys = [...new Set([...savedKeys(), ...items.map(itemKey)])].slice(-500);
  try { localStorage.setItem('guardadas', JSON.stringify(keys)); } catch { /* sin localStorage */ }
  renderSaveAll();
}

async function renderSaveAll() {
  const { btn } = saveAll;
  const photos = viewer.photos;
  $('#photoHint').hidden = SHARE || !photos.length;
  btn.hidden = !photos.length || !(SHARE || (TOUCH && links && !window.isSecureContext));
  if (btn.hidden) return;
  btn.disabled = false;
  if (!SHARE) { btn.textContent = 'Guardar todas en Fotos…'; return; } // abre la configuración

  const usable = photos.filter(canShareItem);
  const saved = savedKeys();
  const fresh = usable.filter((p) => !saved.has(itemKey(p)));
  const pool = saveAll.again ? saveAll.left : fresh;
  if (!pool.length) {
    saveAll.again = false;
    saveAll.group = [];
    btn.hidden = !usable.length;
    btn.textContent = 'Ya guardadas ✓ · Volver a guardar';
    return;
  }
  const group = [];
  let bytes = 0;
  for (const item of pool) {
    if (group.length && (group.length >= GROUP_FILES || bytes + item.size > GROUP_BYTES)) break;
    group.push(item);
    bytes += item.size;
  }
  saveAll.group = group;
  btn.disabled = true;
  btn.textContent = `Preparando ${group.length === 1 ? 'la foto' : `${group.length} fotos`}…`;
  try {
    saveAll.files = await Promise.all(group.map(prepare));
  } catch {
    if (saveAll.group === group) { btn.disabled = false; btn.textContent = 'No se pudo preparar · reintentar'; saveAll.files = null; }
    return;
  }
  if (saveAll.group !== group) return; // la lista cambió mientras tanto
  btn.disabled = false;
  btn.textContent = pool.length > group.length ? `Guardar ${group.length} de ${pool.length} en Fotos`
    : group.length === 1 ? 'Guardar 1 foto en Fotos' : `Guardar ${group.length} en Fotos`;
}

saveAll.btn.addEventListener('click', async () => {
  if (!SHARE) { openFotos(); return; }
  const { group, files } = saveAll;
  if (!group.length) { // «Volver a guardar»
    saveAll.again = true;
    saveAll.left = viewer.photos.filter(canShareItem);
    renderSaveAll();
    return;
  }
  if (!files) { renderSaveAll(); return; }
  const result = await share(files); // sin nada asíncrono antes: el toque sigue vigente
  if (result === 'ok') {
    if (saveAll.again) saveAll.left = saveAll.left.filter((i) => !group.includes(i));
    markSaved(group);
  } else if (result !== 'cancel') {
    saveAll.btn.textContent = 'No se abrió Compartir · toca otra vez';
  }
});

/* ---------- pasar de HTTP a HTTPS ---------- */
const fotos = { sheet: $('#fotosSheet'), msg: $('#fotosMsg'), check: $('#fotosCheck') };
const secureUrl = () => links.https + location.pathname;

/* Solo responde si este dispositivo ya confía en el certificado. */
async function secureWorks() {
  try {
    await fetch(`${secureUrl()}icon.svg`, { mode: 'no-cors', cache: 'no-store', signal: AbortSignal.timeout(5000) });
    return true;
  } catch {
    return false;
  }
}

async function onInfo(info) {
  if (links || !info.https) return;
  links = { http: info.http, https: info.https };
  if (window.isSecureContext) { // los Atajos siguen por HTTP: no dependen del certificado
    uploadUrl = links.http + location.pathname + 'upload';
    ui.url.textContent = uploadUrl;
    return;
  }
  renderSaveAll();
  renderAtajoHint();
  // En Safari, si ya está configurado, pasar solo a la versión segura (el ícono de inicio no puede cambiar de dirección).
  if (!STANDALONE && await secureWorks() && !active && !queue.length && !document.querySelector('dialog[open]')) {
    location.replace(secureUrl());
  }
}

function openFotos() {
  $('#fotosSafari').hidden = !STANDALONE;
  $('#fotosUrl').textContent = location.href;
  fotos.msg.textContent = '';
  fotos.sheet.showModal();
}

fotos.check.addEventListener('click', async () => {
  fotos.check.disabled = true;
  fotos.msg.textContent = 'Comprobando…';
  const ok = await secureWorks();
  fotos.check.disabled = false;
  if (!ok) fotos.msg.textContent = 'Todavía no confía en el certificado. Revisa los pasos 2 y 3.';
  else if (STANDALONE) fotos.msg.textContent = `Funciona. Abre ${secureUrl()} en Safari y agrégala a la pantalla de inicio.`;
  else location.href = secureUrl();
});
$('#fotosCopy').addEventListener('click', async () => {
  $('#fotosCopy').textContent = await copyText(location.href, fotos.sheet) ? 'Copiado ✓' : 'Mantén presionado';
});
$('#fotosClose').addEventListener('click', () => fotos.sheet.close());
fotos.sheet.addEventListener('click', (e) => { if (e.target === fotos.sheet) fotos.sheet.close(); });

/* ---------- Atajo "Guardar de la PC": guardar sin preguntar ---------- */
const SHORTCUT_NAME = 'Guardar de la PC';
const STANDALONE = navigator.standalone === true || matchMedia('(display-mode: standalone)').matches;
const atajo = {
  sheet: $('#atajoSheet'), hint: $('#atajoHint'), manual: $('#atajoManual'),
  btnOn: $('#atajoOn'), btnOff: $('#atajoOff'), on: false,
};
try { atajo.on = localStorage.getItem('atajo') === '1'; } catch { /* sin localStorage */ }

function shortcutUrl(name) {
  // URL completa y sin ?dl=…: el Atajo toma el nombre del archivo de la ruta / Content-Disposition
  const file = new URL(`outbox/${encodeURIComponent(name)}`, uploadUrl).href; // siempre por HTTP
  return `shortcuts://run-shortcut?name=${encodeURIComponent(SHORTCUT_NAME)}&input=text&text=${encodeURIComponent(file)}`;
}

function setAtajo(on) {
  atajo.on = on;
  try { on ? localStorage.setItem('atajo', '1') : localStorage.removeItem('atajo'); } catch { /* sin localStorage */ }
  renderAtajoHint();
}

function renderAtajoHint() {
  const link = document.createElement('button');
  link.type = 'button';
  link.className = 'link';
  link.textContent = atajo.on ? 'Cambiar' : 'Guardar sin preguntar';
  link.addEventListener('click', () => openAtajo(null));
  if (SHARE && !atajo.on) {
    atajo.hint.textContent = STANDALONE ? '↓ abre el menú Compartir: Guardar en Archivos, Fotos…'
      : 'Para tenerla como app: Compartir → Agregar a pantalla de inicio (y borra el ícono anterior)';
    return;
  }
  atajo.hint.replaceChildren(atajo.on ? '↓ guarda con el Atajo «Guardar de la PC» · ' : '↓ lo baja a Archivos · ', link);
  if (TOUCH && links && !window.isSecureContext) {
    const setup = document.createElement('button');
    setup.type = 'button';
    setup.className = 'link';
    setup.textContent = 'Activar el menú Compartir';
    setup.addEventListener('click', openFotos);
    atajo.hint.append(' · ', setup);
  }
}

function openAtajo(manualHref) {
  $('#atajoHost').textContent = location.hostname;
  atajo.manual.hidden = !manualHref;
  if (manualHref) atajo.manual.href = manualHref;
  atajo.btnOn.textContent = atajo.on ? 'Listo' : 'Ya lo creé, usarlo';
  atajo.btnOff.hidden = !atajo.on;
  atajo.sheet.showModal();
}

atajo.btnOn.addEventListener('click', () => { setAtajo(true); atajo.sheet.close(); });
atajo.btnOff.addEventListener('click', () => { setAtajo(false); atajo.sheet.close(); });
atajo.manual.addEventListener('click', () => atajo.sheet.close());
$('#atajoClose').addEventListener('click', () => atajo.sheet.close());
atajo.sheet.addEventListener('click', (e) => { if (e.target === atajo.sheet) atajo.sheet.close(); });
renderAtajoHint();

function ago(secs) {
  const s = Math.max(0, Date.now() / 1000 - secs);
  if (s < 60) return 'ahora';
  if (s < 3600) return `hace ${Math.round(s / 60)} min`;
  if (s < 86400) return `hace ${Math.round(s / 3600)} h`;
  const days = Math.round(s / 86400);
  return days === 1 ? 'ayer' : `hace ${days} días`;
}

ping();
refreshInbox();
setInterval(() => { if (!document.hidden) refreshInbox(); }, 2500);
document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshInbox(); });

window.addEventListener('beforeunload', (e) => {
  if (active || queue.length) { e.preventDefault(); e.returnValue = ''; }
});

/* ---------- hoja del atajo de Compartir ---------- */
ui.url.textContent = uploadUrl;
$('#howto').addEventListener('click', () => ui.sheet.showModal());
$('#close').addEventListener('click', () => ui.sheet.close());
ui.sheet.addEventListener('click', (e) => { if (e.target === ui.sheet) ui.sheet.close(); });

ui.copy.addEventListener('click', async () => {
  const ok = await copyText(uploadUrl);
  ui.copy.textContent = ok ? 'Copied ✓' : 'Press and hold';
  setTimeout(() => { ui.copy.textContent = 'Copy'; }, 1800);
});

async function copyText(text, box = ui.sheet) {
  try {
    await navigator.clipboard.writeText(text); // solo existe en HTTPS
    return true;
  } catch {
    // En HTTP: textarea temporal dentro del diálogo (lo de afuera queda inerte)
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.readOnly = true;
    ta.style.cssText = 'position:fixed;top:0;left:0;opacity:0;font-size:16px';
    box.append(ta);
    ta.select();
    ta.setSelectionRange(0, text.length);
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { /* sin soporte */ }
    ta.remove();
    return ok;
  }
}
