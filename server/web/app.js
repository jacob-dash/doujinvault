/* DoujinVault single-page UI (no dependencies). */
'use strict';

const content = document.getElementById('content');
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const enc = encodeURIComponent;

// When another server shows the vault under a prefix it sets data-base on <html>.
// Paths in this file are always written without it; based() adds it to markup, here() strips it.
const BASE = document.documentElement.dataset.base || '';
const based = (html) => (BASE ? html.replace(/\b(href|src|poster)="\/(?!\/)/g, `$1="${BASE}/`) : html);
const here = () => location.pathname.slice(BASE.length) || '/';

const ICONS = {
  heart: '<path d="M12 20.5s-7.5-4.6-7.5-10.2A4.3 4.3 0 0 1 12 7.6a4.3 4.3 0 0 1 7.5 2.7c0 5.6-7.5 10.2-7.5 10.2z"/>',
  book: '<path d="M12 6.3c-2.6-1.6-5.2-1.8-8-.8v12.2c2.8-1 5.4-.8 8 .8 2.6-1.6 5.2-1.8 8-.8V5.5c-2.8-1-5.4-.8-8 .8zM12 6.3v12.2"/>',
  external: '<path d="M14 5h5v5M19 5l-8 8M17 13.5V19H5V7h5.5"/>',
  trash: '<path d="M5 7h14M10 7V4.5h4V7M7 7l.8 12.5h8.4L17 7M10.5 10.5v6M13.5 10.5v6"/>',
  download: '<path d="M12 4v11M7.5 10.5L12 15l4.5-4.5M5 19.5h14"/>',
  prev: '<path d="M14.5 5.5L8 12l6.5 6.5"/>',
  next: '<path d="M9.5 5.5L16 12l-6.5 6.5"/>',
  first: '<path d="M12 5.5L5.5 12l6.5 6.5M18.5 5.5L12 12l6.5 6.5"/>',
  lock: '<path d="M7 11V8a5 5 0 0 1 10 0v3M5.5 11h13v9.5h-13zM12 15v2"/>',
  last: '<path d="M12 5.5l6.5 6.5-6.5 6.5M5.5 5.5L12 12l-6.5 6.5"/>',
  translate: '<path d="M4 5.5h9M8.5 3.5v2M11 5.5c-.8 3.8-3.3 6.6-6.5 8M6.5 8.5c1.2 2.2 3 3.8 5 4.8M12.5 20.5l4-10 4 10M14 17h5"/>',
};
const icon = (name, filled) => `<svg class="ic${filled ? ' fill' : ''}" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name]}</svg>`;

// Only a same-site path is followed, never a full address handed over in a response.
// The way back is always this page; the response only says which sign-in to use.
const signInUrl = (login) => (typeof login === 'string' && login.startsWith('/auth/github') ? '/auth/github' : '/admin') + '?next=' + enc(location.pathname + location.search);

async function api(path, opts) {
  const r = await fetch(BASE + '/api' + path, opts);
  const data = await r.json().catch(() => ({}));
  // Signed out of the host site (NewsMap). On the vault's own public name it says where to sign in: GitHub.
  if (r.status === 401 && (BASE || data.login)) location.href = signInUrl(data.login);
  if (r.status === 423 && data.locked) { showLock(); throw Object.assign(new Error('locked'), { locked: true }); }
  if (!r.ok) throw Object.assign(new Error(data.error || r.statusText), { status: r.status });
  return numbersOnly(data);
}

// Much of what the API returns came from nhentai or a video site. Fields that are meant to be numbers are put
// into the page unescaped (sizes, page counts, progress), so anything else in them is dropped here.
const NUM_KEYS = new Set(['id', 'num_pages', 'pages_done', 'thumb_w', 'thumb_h', 'cover_w', 'cover_h', 'w', 'h', 'tw',
  'th', 'n', 'progress', 'duration', 'count', 'total', 'page', 'saved_at', 'done', 'galleries', 'videos', 'pending', 'inbox',
  'width', 'height', 'size', 'prev', 'next', 'all', 'images']);
function numbersOnly(x) {
  if (Array.isArray(x)) return x.map(numbersOnly);
  if (!x || typeof x !== 'object') return x;
  for (const [k, v] of Object.entries(x)) {
    if (NUM_KEYS.has(k) && v !== null && typeof v !== 'object') {
      const n = typeof v === 'number' ? v : NaN;
      x[k] = Number.isFinite(n) ? n : null;
    } else if (v && typeof v === 'object') x[k] = numbersOnly(v);
  }
  return x;
}

/* ------------------------------------------------------------ lock screen */

// The vault is only reached through NewsMap's GitHub gate, which opens it for the owner's account when this screen
// asks (a POST to /api/vault/wake from this page; nothing else unlocks it). So a locked vault is not a question for
// the visitor: this screen asks the gate ("wake") and carries on as soon as it is open. It asks by itself only right
// after the owner opened the page directly (NewsMap marks that page with data-wake="auto"), once; otherwise (after
// Lock, the idle lock in an open tab, a page reached from another site) it waits for a click or key press. The
// passphrase only appears when GitHub unlock is not available (never set up, or this Windows account's copy of the
// key is gone): recovery.
let lockShown = false;
let autoWake = document.documentElement.dataset.wake === 'auto';
const takeAutoWake = () => { const ok = autoWake && performance.now() < 15000; autoWake = false; return ok; };
function showLock(message = '', auto = takeAutoWake()) {
  if (lockShown) return;
  lockShown = true;
  clearTimeout(pollTimer);
  keyHandler = null;
  document.documentElement.classList.remove('reading');
  setTitle(auto ? 'Opening' : 'Locked');
  content.innerHTML = `<div class="container add-box lock-box">
      <h2>${icon('lock')}${auto ? 'Opening the vault…' : 'Vault locked'}</h2>
      <p class="result" id="unlock-msg">${esc(message || (auto ? '' : 'Click anywhere or press a key to open it.'))}</p></div>`;
  const msg = document.getElementById('unlock-msg');
  let tries = 0, timer = null;
  const stop = () => { clearTimeout(timer); document.removeEventListener('pointerdown', poke); document.removeEventListener('keydown', poke); };
  const attempt = () => {
    clearTimeout(timer);
    post('/vault/wake').then((s) => {
      if (!lockShown) return stop();
      if (s.mode !== 'locked') { stop(); lockShown = false; return render(); }
      if (!s.github_unlock) { stop(); return showRecovery(s); }
      if (++tries < 20) timer = setTimeout(attempt, 1500);
      else msg.textContent = 'The vault did not open. Reload the page to try again.';
    }).catch((err) => {
      // Not allowed to open it (a guest link): say so and stop asking.
      if (err.status === 403) { stop(); msg.textContent = err.message || 'Only the owner can open the vault.'; return; }
      // restarting after a lock: it is back within seconds
      if (lockShown && ++tries < 20) timer = setTimeout(attempt, 1500);
    });
  };
  const poke = () => { tries = 0; msg.textContent = ''; attempt(); };
  document.addEventListener('pointerdown', poke);
  document.addEventListener('keydown', poke);
  if (auto) attempt();
}

// Recovery only: GitHub unlock cannot open the vault, so the passphrase (and adding while locked) is offered.
function showRecovery(s) {
  setTitle('Locked');
  content.innerHTML = `<div class="container add-box lock-box">
      <h2>${icon('lock')}Vault locked</h2>
      <p>GitHub unlock is not available on this PC, so the vault needs its passphrase once. After that, signing in with GitHub opens it again.</p>
      <form id="unlock-form"><input type="password" id="unlock-pw" autocomplete="current-password" placeholder="Passphrase" autofocus>
      <button class="btn btn-primary" type="submit">Unlock</button></form>
      <p class="result" id="unlock-msg"></p></div>
    <div class="container add-box lock-box lock-add">
      <h2>Add while locked</h2>
      <p>nhentai links or gallery IDs, YouTube and xvideos links. They are stored encrypted and download the next time you unlock.</p>
      <textarea id="lock-add-input" spellcheck="false" placeholder="https://nhentai.net/g/123456/&#10;123457"></textarea>
      <div class="row"><button class="btn btn-secondary" id="lock-add-btn">Add</button><span class="result" id="lock-add-result"></span></div></div>`;
  const msg = document.getElementById('unlock-msg');
  const addInput = document.getElementById('lock-add-input'), addResult = document.getElementById('lock-add-result');
  if (s.inbox) addResult.textContent = `${s.inbox} addition${s.inbox === 1 ? '' : 's'} waiting for unlock`;
  document.getElementById('lock-add-btn').addEventListener('click', async () => {
    if (!addInput.value.trim()) return;
    try {
      const r = await post('/save', { input: addInput.value });
      const ok = r.saved.filter((x) => x.kind !== 'unknown').length, bad = r.saved.length - ok;
      addResult.textContent = (r.locked ? `${ok} added, downloads after unlock` : `${ok} queued`) + (bad ? `, ${bad} not recognised` : '');
      if (ok) addInput.value = '';
    } catch (err) {
      addResult.textContent = err.locked ? 'Unlock once to turn on adding while locked.' : err.message;
    }
  });
  document.getElementById('unlock-pw').focus();
  document.getElementById('unlock-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const pw = document.getElementById('unlock-pw');
    if (!pw.value) return;
    msg.textContent = 'Unlocking…';
    try {
      await post('/vault/unlock', { passphrase: pw.value });
    } catch (err) {
      pw.value = '';
      msg.textContent = err.status === 403 ? 'Wrong passphrase.' : (err.status >= 500 || !err.status) ? 'The vault is restarting - try again in a few seconds.' : err.message;
      return;
    }
    lockShown = false;
    render();
  });
}

async function lockNow() {
  try { await post('/vault/lock'); } catch (e) { /* already going down */ }
  lockShown = false;
  showLock('', false);
}
const post = (path, body) => api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });

const TYPES = { tag: 'Tags', artist: 'Artists', character: 'Characters', parody: 'Parodies', group: 'Groups', language: 'Languages', category: 'Categories' };
const PLURAL = { tags: 'tag', artists: 'artist', characters: 'character', parodies: 'parody', groups: 'group' };
const FIELD_ORDER = ['parody', 'character', 'tag', 'artist', 'group', 'language', 'category'];

let pollTimer = null;   // re-render timer for pages showing in-progress downloads
let renderToken = 0;    // guards against out-of-order async renders
let keyHandler = null;

/* ---------------------------------------------------------------- helpers */

function fmtDate(ts) {
  if (!ts) return '';
  return new Date(ts * 1000).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}
function fmtDuration(s) {
  if (!s) return '';
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(sec).padStart(2, '0');
}
// The tab title ends up in the browser's history. While the vault is encrypted it stays just "DoujinVault", so
// titles of what you read don't land on disk unencrypted. (Until the mode is known, assume encrypted.)
let vaultMode = null;
let wantedTitle = '';
function setTitle(t) {
  wantedTitle = t;
  document.title = t && vaultMode === 'plain' ? `${t} » DoujinVault` : 'DoujinVault';
}
function withParams(params) {
  const u = new URL(location.href);
  for (const [k, v] of Object.entries(params)) (v === null || v === '') ? u.searchParams.delete(k) : u.searchParams.set(k, v);
  return here() + u.search;
}

function tile(g) {
  const ratio = g.thumb_w && g.thumb_h ? Math.min((g.thumb_h / g.thumb_w) * 100, 160) : 141;
  const pending = g.status !== 'complete';
  const state = g.status === 'error' ? '<span class="state error">error</span>'
    : pending ? `<span class="state">${g.status === 'queued' ? 'queued' : `${g.pages_done}/${g.num_pages || '?'}`}</span>` : '';
  return `<div class="gallery${pending ? ' pending' : ''}">
    <a href="/g/${g.id}/" class="cover" style="padding:0 0 ${ratio.toFixed(1)}% 0">
      ${g.thumb ? `<img loading="lazy" alt="" src="${esc(g.thumb)}">` : ''}
      ${g.favorite ? '<span class="fav-dot">&#9829;</span>' : ''}${state}
      <div class="caption">${esc(g.title)}</div>
    </a></div>`;
}

function pagination(page, numPages) {
  if (numPages <= 1) return '';
  const link = (p, label, cls = '') => `<a class="${cls}" href="${esc(withParams({ page: p === 1 ? null : p }))}">${label}</a>`;
  let out = '';
  if (page > 1) out += link(1, '&laquo;') + link(page - 1, '&lsaquo;');
  const from = Math.max(1, page - 4), to = Math.min(numPages, page + 4);
  if (from > 1) out += '<span class="gap">&hellip;</span>';
  for (let p = from; p <= to; p++) out += p === page ? `<span class="current">${p}</span>` : link(p, p);
  if (to < numPages) out += '<span class="gap">&hellip;</span>';
  if (page < numPages) out += link(page + 1, '&rsaquo;') + link(numPages, '&raquo;');
  return `<section class="pagination">${out}</section>`;
}

function sortBar(current) {
  const opts = [['recent', 'Recent'], ['uploaded', 'Uploaded'], ['title', 'Title'], ['pages', 'Pages']];
  return `<div class="sort"><div class="sort-type">${opts.map(([k, label]) =>
    `<a class="${k === current ? 'current' : ''}" href="${esc(withParams({ sort: k === 'recent' ? null : k, page: null }))}">${label}</a>`).join('')}</div></div>`;
}

function schedulePoll(fn, ms = 3000) {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(fn, ms);
}

async function refreshBadge() {
  try {
    const s = await api('/stats');
    const b = document.getElementById('pending-badge');
    b.hidden = !s.pending;
    b.textContent = s.pending;
    const w = document.getElementById('vault-warning');     // changes that could not be saved: on every page
    w.hidden = !s.warning;
    w.textContent = s.warning || '';
    document.getElementById('menu-lock').hidden = s.mode !== 'unlocked';
    if (s.mode !== vaultMode) { vaultMode = s.mode; setTitle(wantedTitle); }
  } catch (e) { /* server restarting */ }
}

/* ------------------------------------------------------------ list pages */

async function listPage({ heading, icon = '', params = {}, emptyHtml }) {
  const sp = new URLSearchParams(location.search);
  const page = parseInt(sp.get('page') || '1', 10);
  const sort = sp.get('sort') || 'recent';
  const query = new URLSearchParams({ ...params, page, sort });
  const data = await api('/galleries?' + query);
  const body = data.result.length ? data.result.map(tile).join('')
    : `<div class="empty">${emptyHtml || 'Nothing here yet.'}</div>`;
  const html = `${data.total > 1 ? sortBar(sort) : ''}
    <div class="container index-container">
      <h1>${icon}${heading} <span class="count">(${data.total.toLocaleString()})</span></h1>
      ${body}
    </div>${pagination(data.page, data.num_pages)}`;
  return { html, pending: data.result.some((g) => g.status === 'queued' || g.status === 'downloading') };
}

const EMPTY_HOME = `Your vault is empty. Open a gallery on nhentai and press <b>Save to Vault</b>,
  or paste links on the <a href="/queue/">Add</a> page.`;

async function home() {
  setTitle('');
  return listPage({ heading: 'Recently Saved', icon: '<span class="color-icon">&#9733;</span> ', emptyHtml: EMPTY_HOME });
}
async function favorites() {
  setTitle('Favorites');
  return listPage({ heading: 'Favorites', icon: '<span class="color-icon">&#9829;</span> ', params: { fav: 1 },
    emptyHtml: 'No favorites yet. Press the Favorite button on any saved gallery.' });
}
async function search() {
  const qs = (new URLSearchParams(location.search).get('q') || '').trim();
  document.getElementById('search-q').value = qs;
  const m = qs.match(/^#?(\d+)$/);
  if (m) {  // a bare ID jumps straight to the gallery, like nhentai does
    try { await api('/galleries/' + m[1]); navigate(`/g/${m[1]}/`, true); return null; } catch (e) { /* fall through */ }
  }
  setTitle(`Search: ${qs}`);
  return listPage({ heading: `Results for &ldquo;${esc(qs)}&rdquo;`, params: { q: qs }, emptyHtml: 'No results in your vault.' });
}
async function tagged(type, slug) {
  const name = decodeURIComponent(slug).replace(/-/g, ' ');
  setTitle(`${name} - ${type}`);
  return listPage({
    heading: `<span style="text-transform:capitalize">${esc(type)}</span> <span class="tag"><span class="name">${esc(name)}</span></span>`,
    params: { tag_type: type, slug: decodeURIComponent(slug) },
  });
}

async function tagIndex(plural) {
  const type = PLURAL[plural];
  const sort = new URLSearchParams(location.search).get('sort') === 'popular' ? 'popular' : 'name';
  setTitle(TYPES[type]);
  const tags = await api(`/tags?type=${type}&sort=${sort}`);
  let body = '';
  if (!tags.length) body = '<div class="empty">Nothing here yet.</div>';
  else if (sort === 'popular') body = tags.map(tagHtml).join('');
  else {
    let letter = null;
    for (const t of tags) {
      const l = /[a-z]/i.test(t.name[0]) ? t.name[0].toUpperCase() : '#';
      if (l !== letter) { letter = l; body += `<h3 class="tag-letter">${l}</h3>`; }
      body += tagHtml(t);
    }
  }
  return { html: `<div class="sort"><div class="sort-type">
      <a class="${sort === 'name' ? 'current' : ''}" href="/${plural}/">Alphabetical</a>
      <a class="${sort === 'popular' ? 'current' : ''}" href="/${plural}/?sort=popular">Popular</a></div></div>
    <div class="container" id="tag-container">${body}</div>` };
}

const tagHtml = (t) => `<a class="tag" href="/${t.type}/${enc(t.slug)}/"><span class="name">${esc(t.name)}</span><span class="count">${t.count}</span></a>`;

/* --------------------------------------------------------- gallery detail */

function splitTitle(full, pretty) {
  const i = pretty ? (full || '').indexOf(pretty) : -1;
  if (i < 0) return `<span class="pretty">${esc(full)}</span>`;
  return `<span class="before">${esc(full.slice(0, i))}</span><span class="pretty">${esc(pretty)}</span><span class="after">${esc(full.slice(i + pretty.length))}</span>`;
}

async function gallery(id) {
  let g;
  try { g = await api('/galleries/' + id); } catch (e) {
    return { html: `<div class="container index-container"><h1>Gallery #${esc(id)} is not in your vault</h1>
      <div class="buttons" style="justify-content:center"><button class="btn btn-primary" data-save="${esc(id)}">&#10515; Save it now</button>
      <a class="btn btn-secondary" href="https://nhentai.net/g/${esc(id)}/" rel="noreferrer">Open on nhentai</a></div></div>` };
  }
  setTitle(g.pretty || g.title);
  const groups = {};
  for (const t of g.tags) (groups[t.type] = groups[t.type] || []).push(t);
  const fields = FIELD_ORDER.filter((k) => groups[k]).map((k) =>
    `<div class="tag-container"><span class="field">${TYPES[k]}:</span><span class="tags">${groups[k].map(tagHtml).join('')}</span></div>`).join('');
  const pending = g.status !== 'complete';
  const notice = g.status === 'error'
    ? `<div class="notice error"><b>Download incomplete.</b> ${esc(g.error || '')} <button class="btn btn-secondary btn-thin" data-save="${g.id}">Retry</button></div>`
    : pending ? `<div class="notice">Archiving&hellip; ${g.pages_done} / ${g.num_pages || '?'} pages</div>` : '';
  const html = `<div class="container" id="bigcontainer">
      <div id="cover"><a href="/g/${g.id}/1/">${g.cover ? `<img alt="" src="${esc(g.cover)}" width="${g.cover_w || 350}" height="${g.cover_h || 500}">` : ''}</a></div>
      <div id="info-block"><div id="info">
        <h1 class="title">${splitTitle(g.title, g.pretty)}</h1>
        ${g.japanese ? `<h2 class="title"><span class="pretty">${esc(g.japanese)}</span></h2>` : ''}
        <div class="actions">
          <div class="meta">${g.local ? '' : `<span id="gallery_id"><span class="hash">#</span>${g.id}</span>`}<span>${g.num_pages} pages</span>${g.upload_date ? `<span>Uploaded ${fmtDate(g.upload_date)}</span>` : ''}<span>Saved ${fmtDate(g.saved_at)}</span></div>
          <div class="buttons">
            <button class="btn ${g.favorite ? 'btn-primary' : 'btn-secondary'}" data-fav="galleries/${g.id}" title="${g.favorite ? 'Remove from favorites' : 'Add to favorites'}">${icon('heart', g.favorite)}${g.favorite ? 'Favorited' : 'Favorite'}</button>
            <a class="btn btn-secondary" href="/g/${g.id}/1/">${icon('book')}Read</a>
            ${g.local ? '' : `<a class="btn btn-secondary" href="https://nhentai.net/g/${g.id}/" target="_blank" rel="noreferrer noopener">${icon('external')}Original</a>`}
            <button class="btn btn-secondary" data-del="galleries/${g.id}" data-back="/">${icon('trash')}Delete</button>
          </div>
        </div>${notice}
        <section id="tags">${fields}</section>
      </div></div>
    </div>
    <div class="container" id="thumbnail-container"><div class="thumbs">${g.pages.map((p) =>
      `<div class="thumb-container"><a class="gallerythumb" href="/g/${g.id}/${p.n}/"><img loading="lazy" alt="Page ${p.n}" src="${esc(p.thumb)}" width="${p.tw || 200}" height="${p.th || 282}"></a></div>`).join('')}</div></div>`;
  return { html, pending: g.status === 'queued' || g.status === 'downloading' };
}

/* ----------------------------------------------------------------- reader */

const readerCache = {};

/* Translation over the page: boxes where the local model found text; hovering (or tapping) one shows its
   translation, "shown" draws every translation over its bubble. Pages are read on this PC by the vault. */
const TL_LABEL = { hover: 'Translation on hover', all: 'Translation shown', off: 'Translation off' };
let tlMode = TL_LABEL[localStorage.getItem('vault.tl')] ? localStorage.getItem('vault.tl') : 'hover';
const tlManual = new Set();     // galleries not tagged as foreign that were turned on by hand
const tlCache = {};             // "gallery/page" -> finished result
const tlOn = (g) => tlMode !== 'off' && (g.foreign || tlManual.has(String(g.id)));

function tlButton(g) {
  const on = tlOn(g);
  return `<button class="tl-btn${on ? ' on' : ''}" data-tl title="${on ? TL_LABEL[tlMode] : TL_LABEL.off} (T)" aria-label="Translation">${icon('translate')}<i class="tl-dot" hidden></i></button>`;
}

function tlCycle(g) {
  if (!tlOn(g)) { tlManual.add(String(g.id)); tlMode = 'hover'; }
  else tlMode = tlMode === 'hover' ? 'all' : 'off';
  localStorage.setItem('vault.tl', tlMode);
}

// Keeps the layer exactly over the picture as it is drawn (object-fit: contain, centred in the container).
function tlPlace(img, layer) {
  Object.assign(layer.style, { left: img.offsetLeft + 'px', top: img.offsetTop + 'px', width: img.offsetWidth + 'px', height: img.offsetHeight + 'px' });
  layer.querySelectorAll('.tl-text').forEach(tlFit);
}

function tlFit(el) {
  let size = Math.max(6, Math.min(18, el.clientHeight / 2.2, el.clientWidth / 3));
  el.style.fontSize = size + 'px';
  el.style.overflowWrap = 'normal';    // shrink the text before breaking a word in two
  const over = () => el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1;
  while (size > 6 && over()) {
    size -= 0.5;
    el.style.fontSize = size + 'px';
  }
  if (!over()) return;
  el.style.overflowWrap = 'anywhere';  // a narrow column: break words, then shrink further
  while (size > 4 && over()) {
    size -= 0.5;
    el.style.fontSize = size + 'px';
  }
}

function tlDraw(layer, r) {
  const pct = (v) => (Math.max(0, Math.min(1, Number(v) || 0)) * 100).toFixed(2) + '%';
  layer.classList.toggle('show-all', tlMode === 'all');
  layer.innerHTML = (r.blocks || []).filter((b) => Array.isArray(b.box) && b.translation).map((b) => {
    // The box stays exactly where the original text was; the text shrinks to fit it, never the other way.
    const [x0, y0, x1, y1] = b.box.map(Number);
    const side = `${y0 > 0.55 ? ' up' : ''}${x0 > 0.55 ? ' left' : x1 < 0.45 ? ' right' : ''}`;
    return `<div class="tl-box${side}" tabindex="-1" style="left:${pct(x0)};top:${pct(y0)};width:${pct(x1 - x0)};height:${pct(y1 - y0)}">
      <div class="tl-text">${esc(b.translation)}</div>
      <div class="tl-pop"><p>${esc(b.translation)}</p>${b.original ? `<small>${esc(b.original)}</small>` : ''}</div></div>`;
  }).join('');
  layer.querySelectorAll('.tl-text').forEach(tlFit);
}

async function tlLoad(g, n, layer) {
  const key = `${g.id}/${n}`;
  const dot = content.querySelector('.tl-dot');
  if (tlCache[key]) return tlDraw(layer, tlCache[key]);
  let r = await post(`/galleries/${g.id}/text/${n}`).catch(() => null);
  for (;;) {
    if (!layer.isConnected) return;
    const busy = r && (r.state === 'queued' || r.state === 'working');
    if (dot) { dot.hidden = !busy; dot.title = busy ? 'Reading this page' : ''; }
    if (!busy) break;
    await new Promise((ok) => setTimeout(ok, 1500));
    r = await api(`/galleries/${g.id}/text/${n}`).catch(() => null);
  }
  if (r && r.state === 'done') {
    tlCache[key] = r;
    tlDraw(layer, r);
  } else if (r && r.state === 'unavailable') {
    const b = content.querySelector('.tl-btn');
    if (b) b.title = 'Translation needs the local model: run get-ocr-model.ps1 in the vault folder';
  }
}

async function reader(id, n) {
  const g = readerCache[id] || await api('/galleries/' + id);
  if (g.status === 'complete') readerCache[id] = g;
  const total = g.pages.length;
  n = Math.min(Math.max(n, 1), total || 1);
  const page = g.pages[n - 1];
  if (!page) return { html: '<div class="container index-container"><div class="empty">No pages downloaded yet.</div></div>' };
  setTitle(`${g.pretty || g.title} - Page ${n}`);
  const href = (p) => `/g/${id}/${p}/`;
  const step = (name, p, label, on) => `<a class="${on ? '' : 'invisible'}" href="${href(p)}" title="${label}" aria-label="${label}">${icon(name)}</a>`;
  const bar = `<section class="reader-bar">
      <a class="back" href="/g/${id}/" title="Back to the gallery">${icon('prev')}<span>${esc(g.pretty || g.title)}</span></a>
      <div class="reader-pagination">
        ${step('first', 1, 'First page', n > 1)}${step('prev', n - 1, 'Previous page', n > 1)}
        <button class="page-number" data-jump title="Jump to page"><span class="current">${n}</span><span class="of">of</span><span class="num-pages">${total}</span></button>
        ${step('next', n + 1, 'Next page', n < total)}${step('last', total, 'Last page', n < total)}
      </div>
      <div class="reader-tools">${tlButton(g)}</div>
    </section>`;
  const go = (p) => navigate(p < 1 ? `/g/${id}/` : p > total ? `/g/${id}/` : href(p));
  keyHandler = (e) => {
    if (e.target.matches('input, textarea') || e.ctrlKey || e.altKey || e.metaKey) return;
    if (TV_ON && e.target.closest && e.target.closest('nav, .reader-bar')) return;
    if (e.key === 'ArrowRight' || e.key === 'd') { e.preventDefault(); go(n + 1); }
    else if (e.key === 'ArrowLeft' || e.key === 'a') { e.preventDefault(); go(n - 1); }
    else if (e.key === 't') { e.preventDefault(); tlCycle(g); render(); }
  };
  for (const next of g.pages.slice(n, n + 2)) new Image().src = BASE + next.src;  // preload
  return {
    html: `${bar}<section id="image-container"><img src="${esc(page.src)}" width="${page.w || ''}" height="${page.h || ''}" alt="Page ${n}"><div class="tl-layer" id="tl-layer"></div></section>`,
    after() {
      const box = document.getElementById('image-container');
      const img = box.querySelector('img');
      const layer = document.getElementById('tl-layer');
      const place = () => tlPlace(img, layer);
      img.addEventListener('load', place);
      new ResizeObserver(place).observe(box);
      place();
      if (tlOn(g)) tlLoad(g, n, layer);
      content.querySelector('[data-tl]').addEventListener('click', () => { tlCycle(g); render(); });
      layer.addEventListener('click', (e) => {
        const hit = e.target.closest('.tl-box');
        if (!hit) return;
        e.stopPropagation();        // a tap on a bubble shows its translation instead of turning the page
        const was = hit.classList.contains('pinned');
        layer.querySelectorAll('.pinned').forEach((el) => el.classList.remove('pinned'));
        hit.classList.toggle('pinned', !was);
      });
      box.addEventListener('click', (e) => {
        if (e.detail === 0) return go(n + 1);   // Enter on a remote / keyboard: next page
        const r = e.currentTarget.getBoundingClientRect();
        go((e.clientX - r.left) < r.width * 0.35 ? n - 1 : n + 1);
      });
      content.querySelectorAll('[data-jump]').forEach((b) => b.addEventListener('click', () => {
        ask({ title: 'Jump to page', text: `1 to ${total}`, ok: 'Go', input: { type: 'number', value: n, min: 1, max: total } }).then((v) => {
          const p = parseInt(v, 10);
          if (p >= 1 && p <= total) navigate(href(p));
        });
      }));
    },
    keepScroll: false,
    reading: true,
  };
}

/* ----------------------------------------------------------------- videos */

const SITE_NAMES = { youtube: 'YouTube', xvideos: 'XVideos' };

function videoCard(v) {
  if (v.status !== 'complete') {
    return `<div class="video-card pending"><a class="vthumb" href="/queue/">${v.status === 'error' ? 'error' : v.status === 'queued' ? 'queued' : Math.round(v.progress) + '%'}</a>
      <span class="vtitle">${esc(v.title)}</span><div class="vmeta">${esc(v.site)}</div></div>`;
  }
  return `<div class="video-card"><a class="vthumb" href="/v/${v.id}/">
      ${v.thumb ? `<img loading="lazy" alt="" src="${esc(v.thumb)}">` : ''}
      <span class="site">${esc(SITE_NAMES[v.site] || v.site)}</span>${v.duration ? `<span class="duration">${fmtDuration(v.duration)}</span>` : ''}</a>
    <a class="vtitle" href="/v/${v.id}/">${v.favorite ? '<span class="color-icon">&#9829;</span> ' : ''}${esc(v.title)}</a>
    <div class="vmeta">${esc(v.uploader || '')}</div></div>`;
}

async function videos() {
  setTitle('Videos');
  const sp = new URLSearchParams(location.search);
  const params = new URLSearchParams({ page: sp.get('page') || 1 });
  for (const k of ['q', 'site', 'fav']) if (sp.get(k)) params.set(k, sp.get(k));
  const data = await api('/videos?' + params);
  const site = sp.get('site') || '';
  const filters = `<div class="sort"><div class="sort-type">
      <a class="${!site && !sp.get('fav') ? 'current' : ''}" href="/videos/">All</a>
      ${data.sites.map((s) => `<a class="${s === site ? 'current' : ''}" href="/videos/?site=${enc(s)}">${esc(SITE_NAMES[s] || s)}</a>`).join('')}
      <a class="${sp.get('fav') ? 'current' : ''}" href="/videos/?fav=1">Favorites</a></div>
    <form class="sort-type" data-vsearch><input name="q" value="${esc(sp.get('q') || '')}" placeholder="search videos"></form></div>`;
  const body = data.result.length ? `<div class="video-grid">${data.result.map(videoCard).join('')}</div>`
    : `<div class="empty">No videos yet. Use the <b>Save to Vault</b> button on a YouTube or xvideos page, or paste a link on the <a href="/queue/">Add</a> page.</div>`;
  return {
    html: `${filters}<div class="container index-container"><h1><span class="color-icon">&#9654;</span> Videos <span class="count">(${data.total})</span></h1>${body}</div>${pagination(data.page, data.num_pages)}`,
    pending: data.result.some((v) => v.status === 'queued' || v.status === 'downloading'),
    after() {
      const f = content.querySelector('[data-vsearch]');
      f.addEventListener('submit', (e) => { e.preventDefault(); navigate(withParams({ q: f.q.value.trim(), page: null })); });
    },
  };
}

async function video(id) {
  let v;
  try { v = await api('/videos/' + id); } catch (e) {
    return { html: '<div class="container index-container"><div class="empty">Video not found.</div></div>' };
  }
  setTitle(v.title);
  if (!v.src) return { html: `<div class="container index-container"><h1>${esc(v.title)}</h1><div class="empty">Not downloaded yet - see the <a href="/queue/">queue</a>.</div></div>` };
  const date = v.upload_date ? `${v.upload_date.slice(0, 4)}-${v.upload_date.slice(4, 6)}-${v.upload_date.slice(6, 8)}` : '';
  return { html: `<div class="container" id="player-container"><video controls autoplay preload="metadata" src="${esc(v.src)}" ${v.thumb ? `poster="${esc(v.thumb)}"` : ''}></video></div>
    <div class="container video-info">
      <h1>${esc(v.title)}</h1>
      <div class="actions">
        <div class="meta">${[esc(v.uploader || ''), date, fmtDuration(v.duration), esc(SITE_NAMES[v.site] || v.site)].filter(Boolean).map((m) => `<span>${m}</span>`).join('')}</div>
        <div class="buttons">
          <button class="btn ${v.favorite ? 'btn-primary' : 'btn-secondary'}" data-fav="videos/${v.id}" title="${v.favorite ? 'Remove from favorites' : 'Add to favorites'}">${icon('heart', v.favorite)}${v.favorite ? 'Favorited' : 'Favorite'}</button>
          <a class="btn btn-secondary" href="${esc(v.url)}" target="_blank" rel="noreferrer noopener">${icon('external')}Original</a>
          <a class="btn btn-secondary" href="${esc(v.src)}" download>${icon('download')}Download</a>
          <button class="btn btn-secondary" data-del="videos/${v.id}" data-back="/videos/">${icon('trash')}Delete</button>
        </div>
      </div>
      ${v.tags.length ? `<div class="vtags">${v.tags.map((t) => `<a class="tag" href="/videos/?q=${enc(t)}"><span class="name">${esc(t)}</span></a>`).join('')}</div>` : ''}
      ${v.description ? `<div class="desc">${esc(v.description)}</div>` : ''}
    </div>` };
}

/* ------------------------------------------------------------ add / queue */

let draft = '';
let lastResult = '';

async function queuePage() {
  setTitle('Add & Downloads');
  const active = document.activeElement;
  const typing = active && active.id === 'add-input';
  if (typing) draft = active.value;
  const [data, vs] = await Promise.all([api('/queue'), api('/vault/state')]);
  const failed =[...data.galleries, ...data.videos].filter((x) => x.status === 'error').length;
  const rows = [
    ...data.galleries.map((g) => {
      const pct = g.num_pages ? (g.pages_done / g.num_pages) * 100 : 0;
      return `<tr><td class="t"><a href="/g/${g.id}/">${esc(g.title)}</a>${g.error ? `<div class="err">${esc(g.error)}</div>` : ''}</td>
        <td style="white-space:nowrap">${g.status === 'error' ? 'error' : `<span class="bar"><i style="width:${pct}%"></i></span>${g.pages_done}/${g.num_pages || '?'}`}</td>
        <td style="white-space:nowrap;text-align:right">${g.status === 'error' ? `<button class="btn btn-secondary btn-thin" data-save="${g.id}">Retry</button> ` : ''}<button class="btn btn-secondary btn-thin" data-del="galleries/${g.id}">Remove</button></td></tr>`;
    }),
    ...data.videos.map((v) => `<tr><td class="t">${esc(v.title)}${v.error ? `<div class="err">${esc(v.error)}</div>` : ''}</td>
        <td style="white-space:nowrap">${v.status === 'error' ? 'error' : `<span class="bar"><i style="width:${v.progress}%"></i></span>${v.status === 'queued' ? 'queued' : Math.round(v.progress) + '%'}`}</td>
        <td style="white-space:nowrap;text-align:right">${v.status === 'error' ? `<button class="btn btn-secondary btn-thin" data-save="${esc(v.url)}">Retry</button> ` : ''}<button class="btn btn-secondary btn-thin" data-del="videos/${v.id}">Remove</button></td></tr>`),
  ];
  return {
    html: `${vs.mode === 'plain' ? securityBox(vs) : ''}<div class="container add-box">
        <h2>Add</h2>
        <p>nhentai links or gallery IDs, YouTube and xvideos links - one per line.</p>
        <textarea id="add-input" spellcheck="false" placeholder="https://nhentai.net/g/123456/&#10;123457&#10;https://www.youtube.com/watch?v=...">${esc(draft)}</textarea>
        <div class="row"><button class="btn btn-primary" id="add-btn">Save</button><span class="result" id="add-result">${esc(lastResult)}</span></div>
      </div>
      <div class="container add-box"><div class="queue-head"><h2>Downloads</h2>${failed ? `<button class="btn btn-secondary btn-thin" data-clear-failed="${failed}">${icon('trash')}Remove failed (${failed})</button>` : ''}</div>
        ${rows.length ? `<table class="queue">${rows.join('')}</table>` : '<p style="margin:6px 0 0">Nothing in progress.</p>'}
      </div>
      ${translateBox(data.translate)}
      ${shrinkBox(data.shrink)}
      ${vs.mode === 'plain' ? '' : securityBox(vs)}`,
    pending: true,   // keep this page live
    after() {
      securityEvents();
      const input = document.getElementById('add-input');
      if (typing) { input.focus(); input.setSelectionRange(input.value.length, input.value.length); }
      input.addEventListener('input', () => { draft = input.value; });
      document.getElementById('add-btn').addEventListener('click', async () => {
        if (!input.value.trim()) return;
        const r = await post('/save', { input: input.value });
        const ok = r.saved.filter((s) => s.kind !== 'unknown');
        const dup = ok.filter((s) => s.status === 'complete').length;
        lastResult = `${ok.length - dup} queued` + (dup ? `, ${dup} already saved` : '') +
          (r.saved.length - ok.length ? `, ${r.saved.length - ok.length} not recognised` : '');
        draft = '';
        render();
      });
    },
    keepScroll: true,
  };
}

// Shrink videos: the server re-encodes saved videos as HEVC and replaces each original once the smaller copy checks out.
const HEVC = 'video/mp4; codecs="hvc1.1.6.L123.B0"';
const gb = (bytes) => (Number(bytes) / 2 ** 30).toFixed(Number(bytes) < 10 * 2 ** 30 ? 2 : 1) + ' GB';

function shrinkBox(s) {
  if (!s || !s.total) return '';
  const left = s.total - s.done - s.kept;
  const now = s.now ? `<p>${esc(s.now.title || '')} <span class="bar"><i style="width:${Number(s.now.progress) || 0}%"></i></span>${Math.round(Number(s.now.progress) || 0)}%</p>` : '';
  const sum = s.done || s.kept ? `${s.done} of ${s.total} smaller${s.done ? `, ${gb(s.before - s.after)} freed` : ''}${s.kept ? `, ${s.kept} kept as they were` : ''}${left ? `, ${left} to go` : ''}.` : '';
  return `<div class="container add-box"><div class="queue-head"><h2>Shrink videos: ${s.on ? 'on' : 'off'}</h2>
      ${s.ffmpeg ? `<button class="btn btn-secondary btn-thin" data-shrink="${s.on ? 'off' : 'on'}">${s.on ? 'Turn off' : 'Turn on'}</button>` : ''}</div>
      <p>Re-encodes saved videos as HEVC, about a third smaller, one at a time while the vault is unlocked. Each original is replaced
      once its smaller copy has been checked. <b>This loses a little quality and cannot be undone.</b>${s.ffmpeg ? '' : ' Needs ffmpeg.'}</p>
      ${sum ? `<p>${sum}</p>` : ''}${s.on ? now : ''}</div>`;
}

// Translate pages: the vault reads foreign-language pages with a local model; the reader shows the result.
function translateBox(t) {
  if (!t || !t.total) return '';
  const now = t.on && t.now ? ` Reading #${Number(t.now.gallery) || ''} page ${Number(t.now.page) || ''}.` : '';
  return `<div class="container add-box"><div class="queue-head"><h2>Translate pages: ${t.on ? 'on' : 'off'}</h2>
      ${t.available ? `<button class="btn btn-secondary btn-thin" data-translate="${t.on ? 'off' : 'on'}">${t.on ? 'Turn off' : 'Turn on'}</button>` : ''}</div>
      <p>Reads the text on pages in other languages and translates it with a model on this PC, so the reader can show
      translations over the bubbles. Pages you open are always done first; this goes through the rest while the vault is
      unlocked, using the graphics card.${t.available ? '' : ' Needs the local model: run get-ocr-model.ps1 in the vault folder.'}${t.holds_lock ? ' The idle lock waits while pages are being done.' : ''}</p>
      <p>${t.done} of ${t.total} pages done.${t.paused ? ` ${esc(t.pause_reason || 'The model could not start')}; trying again in a few minutes.` : now}${t.deferred ? ` ${t.deferred} page${t.deferred === 1 ? '' : 's'} that kept failing put aside for a later pass.` : ''}</p>${failNote(t.last_failure)}</div>`;
}

function failNote(f) {
  if (!f) return '';
  const what = [f.call, f.status ? `status ${f.status}` : f.error, f.elapsed != null ? `after ${f.elapsed} s` : ''].filter(Boolean).join(', ');
  const done = {retry: 'trying it again', defer: 'put aside', wait: 'waiting'}[f.action] || '';
  return `<p style="color: var(--text-muted)">Last failure ${esc(f.at)}: #${Number(f.gallery) || ''} page ${Number(f.page) || ''} (${esc(what)}): ${esc(f.message)}${done ? `; ${done}` : ''}.</p>`;
}

let securityMsg = '';

function securityBox(vs) {
  const msg = `<p class="result" id="sec-msg">${esc(securityMsg)}</p>`;
  if (vs.mode === 'plain') {
    return `<div class="container add-box security"><h2>Encryption: off</h2>
      <p>Encrypt every saved page, video and the index with a passphrase. While the vault runs it decrypts in memory only;
      after a restart or <b>Lock</b> nothing can be read until the passphrase is entered again.
      <b>If you forget the passphrase, nothing can recover the vault.</b></p>
      <form data-sec="encrypt"><input type="password" name="a" autocomplete="new-password" placeholder="New passphrase (8+ characters)">
      <input type="password" name="b" autocomplete="new-password" placeholder="Same again">
      <button class="btn btn-primary" type="submit">Encrypt vault</button></form>${msg}</div>`;
  }
  const m = vs.migrate;
  return `<div class="container add-box security"><div class="queue-head"><h2>Encryption: on</h2>
      <button class="btn btn-secondary btn-thin" data-lock>${icon('lock')}Lock now</button></div>
      ${m ? `<p>Encrypting existing files: ${m.done.toLocaleString()} of ${m.total.toLocaleString()}
        <span class="bar"><i style="width:${m.total ? (m.done / m.total) * 100 : 0}%"></i></span></p>` : '<p>All files are encrypted.</p>'}
      <form data-sec="passphrase"><input type="password" name="old" autocomplete="current-password" placeholder="Current passphrase">
      <input type="password" name="a" autocomplete="new-password" placeholder="New passphrase">
      <input type="password" name="b" autocomplete="new-password" placeholder="Same again">
      <button class="btn btn-secondary" type="submit">Change passphrase</button></form>${msg}</div>`;
}

function securityEvents() {
  content.querySelectorAll('form[data-sec]').forEach((f) => f.addEventListener('submit', async (e) => {
    e.preventDefault();
    const out = document.getElementById('sec-msg');
    if (f.a.value !== f.b.value) { out.textContent = 'The two new passphrases differ.'; return; }
    if (f.a.value.length < 8) { out.textContent = 'Use at least 8 characters.'; return; }
    const encrypt = f.dataset.sec === 'encrypt';
    if (encrypt && !await ask({ title: 'Encrypt the vault now?', ok: 'Encrypt',
      text: 'Write the passphrase down somewhere safe first: without it the vault cannot be opened.' })) return;
    out.textContent = encrypt ? 'Encrypting the index…' : 'Changing…';
    try {
      await post('/vault/' + f.dataset.sec, encrypt ? { passphrase: f.a.value } : { passphrase: f.old.value, new: f.a.value });
      securityMsg = encrypt ? 'Encrypted. Existing files are being converted in the background; the vault stays usable.' : 'Passphrase changed.';
    } catch (err) {
      securityMsg = err.message;
    }
    f.reset();
    render();
  }));
}

/* ----------------------------------------------------------------- router */

const routes = [
  [/^\/$/, home],
  [/^\/favorites\/?$/, favorites],
  [/^\/search\/?$/, search],
  [/^\/g\/(\d+)\/?$/, (id) => gallery(id)],
  [/^\/g\/(\d+)\/(\d+)\/?$/, (id, n) => reader(id, parseInt(n, 10))],
  [/^\/(tags|artists|characters|parodies|groups)\/?$/, tagIndex],
  [/^\/(tag|artist|character|parody|group|language|category)\/([^/]+)\/?$/, tagged],
  [/^\/videos\/?$/, videos],
  [/^\/v\/(\d+)\/?$/, (id) => video(id)],
  [/^\/images\/?$/, imagesPage],          // images.js
  [/^\/i\/(\d+)\/?$/, (id) => imagePage(id)],
  [/^\/queue\/?$/, queuePage],
  [/^\/random\/?$/, async () => {
    const r = await api('/galleries?sort=random&per_page=1');
    if (r.result.length) { navigate(`/g/${r.result[0].id}/`, true); return null; }
    return { html: `<div class="container index-container"><div class="empty">${EMPTY_HOME}</div></div>` };
  }],
];

async function render(isPoll = false) {
  const token = ++renderToken;
  clearTimeout(pollTimer);
  if (!isPoll) keyHandler = null;
  let view;
  try {
    const path = here();
    const match = routes.map(([re, fn]) => [path.match(re), fn]).find(([m]) => m);
    view = match ? await match[1](...match[0].slice(1))
      : { html: '<div class="container index-container"><h1>404 - Not Found</h1><div class="empty"><a href="/">Return home</a></div></div>' };
  } catch (e) {
    if (e.locked) return;
    view = { html:`<div class="container index-container"><h1>Something went wrong</h1><div class="empty">${esc(e.message)}</div></div>`, pending: true };
  }
  if (token !== renderToken || !view || lockShown) return;
  // Don't yank the page out from under an open video or text selection during background polls.
  const focused = document.activeElement;
  const typing = focused && content.contains(focused) && focused.matches('input, textarea');
  if (isPoll && (String(getSelection()) || typing)) {
    if (view.pending) schedulePoll(() => render(true));
    return;
  }
  const y = scrollY;
  // TV: a background refresh must not drop the remote's focus; it goes back to the same control afterwards.
  const tvAt = TV_ON && isPoll && focused && content.contains(focused) ? [...content.querySelectorAll(TV_TARGETS)].indexOf(focused) : -1;
  document.documentElement.classList.toggle('reading', Boolean(view.reading));   // reader: no page scrolling at all
  content.innerHTML = based(view.html);
  if (view.after) view.after();
  if (isPoll || view.keepScroll) scrollTo(0, y);
  if (view.pending) schedulePoll(() => render(true));
  if (TV_ON) tvFocus(isPoll, tvAt);
  document.querySelectorAll('nav .menu li').forEach((li) => li.classList.toggle('active', li.firstElementChild.getAttribute('href') === location.pathname));
  if (!/^\/search\/?$/.test(here()) && document.activeElement !== searchInput) searchInput.value = '';
  if (!isPoll) refreshBadge();
}

function navigate(url, replace = false) {
  history[replace ? 'replaceState' : 'pushState'](null, '', BASE + url);
  scrollTo(0, 0);
  closeMenus();
  render();
}

document.addEventListener('click', async (e) => {
  const el = e.target.closest('a, button');
  if (!el) return;
  if (el.dataset.fav) {
    await post(`/${el.dataset.fav}/favorite`);
    return render();
  }
  if (el.dataset.del) {
    const what = { galleries: 'gallery', videos: 'video', images: 'picture' }[el.dataset.del.split('/')[0]] || 'item';
    if (!await ask({ title: `Delete this ${what}?`, text: 'Its files are removed from disk. This cannot be undone.', ok: 'Delete', danger: true })) return;
    await api('/' + el.dataset.del, { method: 'DELETE' });
    delete readerCache[el.dataset.del.split('/')[1]];
    return el.dataset.back ? navigate(el.dataset.back) : render();
  }
  if (el.hasAttribute('data-lock')) {
    e.preventDefault();
    return lockNow();
  }
  if (el.dataset.clearFailed) {
    const n = el.dataset.clearFailed;
    if (!await ask({ title: `Remove ${n} failed download${n === '1' ? '' : 's'}?`, text: 'Any partly downloaded files are deleted too.',
      ok: 'Remove', danger: true })) return;
    await api('/queue/failed', { method: 'DELETE' });
    return render();
  }
  if (el.dataset.save) {
    await post('/save', { input: el.dataset.save });
    return render();
  }
  if (el.dataset.translate) {
    await post('/translate', { on: el.dataset.translate === 'on' });
    return render();
  }
  if (el.dataset.shrink) {
    const on = el.dataset.shrink === 'on';
    const plays = document.createElement('video').canPlayType(HEVC);
    if (on && !await ask({ title: 'Shrink every saved video?', ok: 'Shrink', danger: true,
      text: (plays ? '' : 'This browser cannot play HEVC, so shrunk videos will not play here. ') +
        'Originals are replaced by smaller HEVC copies. This loses a little quality and cannot be undone.' })) return;
    await post('/shrink', { on });
    return render();
  }
  if (el.tagName === 'A') {
    const full = el.getAttribute('href');
    if (!full || !full.startsWith(BASE + '/') || el.target || el.hasAttribute('download')) return;
    const href = full.slice(BASE.length);
    if (href.startsWith('/media/')) return;
    if (e.button !== 0 || e.ctrlKey || e.shiftKey || e.metaKey || e.altKey) return;
    e.preventDefault();
    navigate(href);
  }
});
document.addEventListener('keydown', (e) => keyHandler && !document.querySelector('dialog.vdialog[open]') && keyHandler(e));

/* ------------------------------------------------- themed dialog (instead of confirm / prompt) */

// Resolves true / false (confirm), or the typed value / null when `input` is given. Esc, Cancel and a click outside
// all cancel. `danger` makes the confirm button the red delete style.
function ask({ title, text = '', ok = 'OK', danger = false, input = null }) {
  return new Promise((resolve) => {
    const d = document.createElement('dialog');
    d.className = 'vdialog';
    const attr = (k, v) => (v === undefined || v === null ? '' : ` ${k}="${esc(v)}"`);
    d.innerHTML = `<form>
      <h3>${danger ? icon('trash') : ''}${esc(title)}</h3>${text ? `<p>${esc(text)}</p>` : ''}
      ${input ? `<input name="v" type="${esc(input.type || 'text')}"${attr('value', input.value)}${attr('min', input.min)}${attr('max', input.max)} autocomplete="off">` : ''}
      <div class="vdialog-buttons"><button type="button" class="btn btn-secondary" data-cancel>Cancel</button>
        <button type="submit" class="btn ${danger ? 'btn-danger' : 'btn-primary'}">${esc(ok)}</button></div></form>`;
    document.body.append(d);
    const field = d.querySelector('input');
    let result = input ? null : false;
    d.querySelector('form').addEventListener('submit', (e) => { e.preventDefault(); result = field ? field.value : true; d.close(); });
    d.querySelector('[data-cancel]').addEventListener('click', () => d.close());
    d.addEventListener('click', (e) => { if (e.target === d) d.close(); });     // the backdrop
    d.addEventListener('close', () => { d.remove(); resolve(result); });
    d.showModal();
    if (field) { field.focus(); field.select(); } else d.querySelector('[type=submit]').focus();
  });
}
/* ------------------------------------------------------- TV (tv.js) */

// tv.js turns TV mode on for TV browsers (or ?tv=1 for testing): bigger text, remote navigation.
const TV_ON = Boolean(window.TV && window.TV.on);
const TV_TARGETS = 'a[href], button, input, textarea, [tabindex]';
// After a new page: start on its first tile/button; in the reader on the page itself (arrows turn pages, Enter goes on).
// After a background refresh: back to the control that had focus.
function tvFocus(isPoll, at) {
  if (isPoll) {
    if (at >= 0) { const el = content.querySelectorAll(TV_TARGETS)[at]; if (el) el.focus({ preventScroll: true }); }
    return;
  }
  const page = document.getElementById('image-container');
  if (page) { page.tabIndex = 0; page.setAttribute('data-tv-autofocus', ''); page.focus({ preventScroll: true }); return; }
  const first = ['.gallery .cover', '.video-card .vthumb', '.img-tile', '.img-full', '#info .buttons a', '#tag-container .tag', '#add-btn', '.container a[href], .container button']
    .map((s) => content.querySelector(s)).find(Boolean);
  if (first) { first.setAttribute('data-tv-autofocus', ''); setTimeout(() => window.TV.focusFirst(), 0); }
}

/* ------------------------------------------------------- nav menus */

const nav = document.querySelector('nav');
function closeMenus() {
  nav.classList.remove('open');
  hideSuggest();
}
document.getElementById('hamburger').addEventListener('click', () => nav.classList.toggle('open'));
document.addEventListener('click', (e) => {
  if (!e.target.closest('#search-form')) hideSuggest();
});

/* ---------------------------------------------- search suggestions */

const searchForm = document.getElementById('search-form');
const searchInput = document.getElementById('search-q');
const suggestBox = document.getElementById('suggest');
let sgItems = [];      // actions for the rows currently shown, in order
let sgActive = -1;
let sgTimer = null;
let sgSeq = 0;

// Recent searches live in this tab's memory only: browser storage is written to disk unencrypted.
// (Earlier versions kept them in localStorage; that copy is removed.)
let recent = [];
try { localStorage.removeItem('recent'); } catch (e) { /* storage blocked */ }
function recentSearches() { return recent; }
function rememberSearch(v) { recent = [v, ...recent.filter((r) => r !== v)].slice(0, 6); }
function runSearch(v) {
  v = v.trim();
  searchInput.value = v;
  if (v) rememberSearch(v);
  searchInput.blur();
  navigate(v ? '/search/?q=' + enc(v) : '/');
}
// The word being typed: optional "-", optional "type:", then a bare or still-open quoted value.
function currentToken(value) {
  const m = value.match(/(-?)(?:(\w+):)?(?:"([^"]*)|([^\s"]*))$/);
  return { prefix: value.slice(0, m.index), neg: m[1], type: m[2] || '', term: m[3] !== undefined ? m[3] : (m[4] || '') };
}
function hideSuggest() {
  clearTimeout(sgTimer);
  sgSeq++;
  suggestBox.hidden = true;
  sgItems = [];
  sgActive = -1;
}
function setActive(i) {
  if (i === sgActive) return;
  sgActive = i;
  suggestBox.querySelectorAll('.sg-item').forEach((el, n) => {
    el.classList.toggle('active', n === i);
    if (n === i) el.scrollIntoView({ block: 'nearest' });
  });
}
function showSuggest(html, items) {
  sgItems = items;
  sgActive = -1;
  suggestBox.innerHTML = based(html);
  suggestBox.hidden = !html;
}
const HINT = '<div class="sg-hint"><code>artist:name</code> <code>tag:"full color"</code> <code>-excluded</code> <code>#id</code></div>';

async function updateSuggest() {
  const value = searchInput.value;
  const seq = ++sgSeq;
  if (!value.trim()) {
    const recent = recentSearches();
    const items = recent.map((r) => () => runSearch(r));
    return showSuggest((recent.length ? '<div class="sg-head">Recent searches</div>' + recent.map((r) =>
      `<div class="sg-item" role="option"><span class="sg-name">${esc(r)}</span></div>`).join('') : '') + HINT, items);
  }
  const tok = currentToken(value);
  let data;
  try {
    data = await api('/suggest?' + new URLSearchParams({ q: value.trim(), term: tok.term, type: tok.type }));
  } catch (e) { return; }
  if (seq !== sgSeq) return;   // a newer keystroke already took over
  let html = '';
  const items = [];
  if (data.tags.length) {
    html += '<div class="sg-head">Tags</div>';
    for (const t of data.tags) {
      html += `<div class="sg-item" role="option"><span class="sg-kind ${esc(t.type)}">${esc(t.type)}</span><span class="sg-name">${esc(t.name)}</span><span class="sg-count">${t.count}</span></div>`;
      items.push(() => runSearch(`${tok.prefix}${tok.neg}${t.type}:${/\s/.test(t.name) ? `"${t.name}"` : t.name}`));
    }
  }
  if (data.galleries.length) {
    html += '<div class="sg-head">Doujinshi</div>';
    for (const g of data.galleries) {
      html += `<div class="sg-item" role="option">${g.thumb ? `<img class="sg-thumb" alt="" src="${esc(g.thumb)}">` : '<span class="sg-thumb"></span>'}<span class="sg-name">${esc(g.pretty || g.title)}<small>#${g.id}</small></span><span class="sg-count">${g.num_pages}p</span></div>`;
      items.push(() => { searchInput.blur(); navigate(`/g/${g.id}/`); });
    }
  }
  if (data.videos.length) {
    html += '<div class="sg-head">Videos</div>';
    for (const v of data.videos) {
      html += `<div class="sg-item" role="option">${v.thumb ? `<img class="sg-thumb wide" alt="" src="${esc(v.thumb)}">` : '<span class="sg-thumb wide"></span>'}<span class="sg-name">${esc(v.title)}<small>${esc(v.uploader || v.site)}</small></span><span class="sg-count">${fmtDuration(v.duration)}</span></div>`;
      items.push(() => { searchInput.blur(); navigate(`/v/${v.id}/`); });
    }
  }
  html += `<div class="sg-item sg-go" role="option"><span class="sg-name">Search for &ldquo;${esc(value.trim())}&rdquo;</span><kbd>Enter</kbd></div>`;
  items.push(() => runSearch(value));
  showSuggest(html, items);
}

searchInput.addEventListener('input', () => {
  clearTimeout(sgTimer);
  sgTimer = setTimeout(updateSuggest, 110);
});
searchInput.addEventListener('focus', updateSuggest);
searchInput.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') { hideSuggest(); return; }
  if (suggestBox.hidden || !sgItems.length) return;
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault();
    const n = sgItems.length;
    setActive(e.key === 'ArrowDown' ? (sgActive + 1) % n : (sgActive - 1 + n) % n);
  } else if (e.key === 'Enter' && sgActive >= 0) {
    e.preventDefault();
    const act = sgItems[sgActive];
    hideSuggest();
    act();
  }
});
// mousedown (not click) so the choice lands before the input loses focus
suggestBox.addEventListener('mousedown', (e) => {
  e.preventDefault();
  const row = e.target.closest('.sg-item');
  if (!row) return;
  const act = sgItems[[...suggestBox.querySelectorAll('.sg-item')].indexOf(row)];
  hideSuggest();
  if (act) act();
});
suggestBox.addEventListener('mousemove', (e) => {
  const row = e.target.closest('.sg-item');
  if (row) setActive([...suggestBox.querySelectorAll('.sg-item')].indexOf(row));
});
searchForm.addEventListener('submit', (e) => {
  e.preventDefault();
  hideSuggest();
  runSearch(searchInput.value);
});
addEventListener('popstate', () => render());
setInterval(refreshBadge, 5000);
render();
