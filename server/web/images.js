/* DoujinVault: the Images page, a booru-style dump of single pictures. Loaded before app.js and uses its helpers
   (api, esc, navigate, ...) only when called, so nothing here runs at load time except event listeners. */
'use strict';

let imgSelecting = false;
const imgSelected = new Set();
let imgUploadTags = '';
let imgStatus = '';

const IMG_SORTS = [['recent', 'Recent'], ['oldest', 'Oldest'], ['random', 'Random'], ['big', 'Largest']];
const IMG_EXT = /\.(jpe?g|jfif|png|gif|webp|avif|bmp)$/i;
const IMG_MAX = 64 * 1024 * 1024;
const fmtBytes = (n) => n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1024)) + ' KB';
const onImages = () => /^\/images\/?$/.test(here());

// The list a picture was opened from, carried along so prev/next walk the same search.
function imgListParams() {
  const sp = new URLSearchParams(location.search), out = new URLSearchParams();
  for (const k of ['q', 'sort']) if (sp.get(k)) out.set(k, sp.get(k));
  return out;
}
const imgQueryLink = (q) => '/images/' + (q ? '?q=' + enc(q) : '');

/* ------------------------------------------------- tag field autocomplete */

// Suggests existing tags for the word under the cursor in a tag input or textarea.
function tagComplete(input) {
  const box = document.createElement('div');
  box.className = 'tag-sg';
  box.hidden = true;
  input.after(box);
  let items = [], active = -1, seq = 0, timer = null;
  const token = () => {
    const v = input.value.slice(0, input.selectionStart);
    const m = v.match(/(-?)([^\s,]*)$/);
    return { start: v.length - m[0].length, neg: m[1], term: m[2] };
  };
  const hide = () => { box.hidden = true; items = []; active = -1; seq++; };
  const pick = (tag) => {
    const t = token();
    const before = input.value.slice(0, t.start) + t.neg + tag + ' ';
    const after = input.value.slice(input.selectionStart).replace(/^[^\s,]*\s*/, '');
    input.value = before + after;
    input.setSelectionRange(before.length, before.length);
    hide();
    input.focus();
  };
  const mark = () => box.querySelectorAll('.tag-sg-item').forEach((el, i) => el.classList.toggle('active', i === active));
  input.addEventListener('input', () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      const t = token(), my = ++seq;
      if (!t.term) return hide();
      let rows;
      try { rows = await api('/images/tags?term=' + enc(t.term)); } catch (e) { return; }
      if (my !== seq) return;
      items = rows.map((r) => r.tag);
      active = -1;
      box.innerHTML = rows.map((r) => `<div class="tag-sg-item"><span>${esc(r.tag)}</span><small>${r.count}</small></div>`).join('');
      box.hidden = !rows.length;
    }, 100);
  });
  input.addEventListener('keydown', (e) => {
    if (box.hidden || !items.length) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      active = e.key === 'ArrowDown' ? (active + 1) % items.length : (active - 1 + items.length) % items.length;
      mark();
    } else if ((e.key === 'Enter' && active >= 0) || e.key === 'Tab') {
      e.preventDefault();
      pick(items[Math.max(active, 0)]);
    } else if (e.key === 'Escape') hide();
  });
  input.addEventListener('blur', () => setTimeout(hide, 150));
  box.addEventListener('mousedown', (e) => {
    e.preventDefault();
    const row = e.target.closest('.tag-sg-item');
    if (row) pick(items[[...box.children].indexOf(row)]);
  });
}

/* --------------------------------------------------------------- upload */

// A short note (bulk edits, "no pictures in that") shown next to the upload tags.
function showImgStatus(text) {
  imgStatus = text;
  const el = document.getElementById('img-status');
  if (el) el.textContent = text;
}

// The upload in progress (or the last one, until dismissed): counts, a bar and the files that failed.
let imgUp = null;
function uploadPanel() {
  const u = imgUp;
  if (!u) return '';
  const done = u.added + u.dup + u.bad;
  const pct = u.total ? (done / u.total) * 100 : 0;
  const parts = [u.added && `${u.added} added`, u.dup && `${u.dup} already here`, u.bad && `${u.bad} failed`].filter(Boolean);
  return `<div class="img-progress${u.bad ? ' has-errors' : ''}${u.running ? '' : ' finished'}">
    <div class="img-progress-head">
      <b>${u.running ? `Uploading ${done} of ${u.total}` : u.stopped ? 'Upload stopped' : `Uploaded ${done} of ${u.total}`}</b>
      <span>${parts.join(' &middot; ')}</span>
      ${u.running ? '' : '<button class="btn btn-secondary btn-thin" data-img-dismiss>Dismiss</button>'}
    </div>
    <div class="img-bar"><i style="width:${pct.toFixed(1)}%"></i></div>
    ${u.errors.length ? `<ul class="img-errors">${u.errors.slice(0, 50).map((e) =>
      `<li><span class="fname">${esc(e.name)}</span><span>${esc(e.why)}</span></li>`).join('')}${u.errors.length > 50 ? `<li>and ${u.errors.length - 50} more</li>` : ''}</ul>` : ''}
  </div>`;
}
function paintUpload() {
  const box = document.getElementById('img-progress');
  if (box) box.innerHTML = uploadPanel();
}

// Plain words for what can go wrong on the way (the tunnel and the gateway answer some of these, not the vault).
function uploadError(e) {
  if (e.status === 413) return 'too large';
  if (e.status === 429) return 'too many at once, try again in a minute';
  if (e.status === 502 || e.status === 504 || !e.status) return 'the connection dropped, try again';
  return e.message || 'failed';
}

async function uploadImages(list) {
  const files = [...list].filter((f) => f.type.startsWith('image/') || IMG_EXT.test(f.name));
  if (!files.length) return showImgStatus('No pictures in that.');
  if (imgUp && imgUp.running) return showImgStatus('Wait for the current upload to finish.');
  const tags = imgUploadTags;
  imgUp = { total: files.length, added: 0, dup: 0, bad: 0, errors: [], running: true };
  const u = imgUp;
  paintUpload();
  let next = 0;
  const worker = async () => {
    while (next < files.length && !u.stopped) {
      const f = files[next++];
      try {
        if (f.size > IMG_MAX) throw Object.assign(new Error('over 64 MB'), { status: 0, message: 'over 64 MB' });
        const r = await api('/images/upload?' + new URLSearchParams({ name: f.name, tags }),
          { method: 'POST', headers: { 'Content-Type': f.type || 'application/octet-stream' }, body: f });
        if (r.duplicate) u.dup++; else u.added++;
      } catch (e) {
        if (e.locked) { u.stopped = true; break; }
        u.bad++;
        u.errors.push({ name: f.name, why: f.size > IMG_MAX ? 'over 64 MB' : uploadError(e) });
      }
      paintUpload();
    }
  };
  try {
    await Promise.all([worker(), worker(), worker()]);
  } finally {
    u.running = false;
  }
  if (u.stopped) return;
  // Nothing went wrong: the panel clears itself after a moment.
  if (!u.bad) setTimeout(() => { if (imgUp === u) { imgUp = null; paintUpload(); } }, 4000);
  if (onImages()) render(); else paintUpload();
}

function pickFiles(folder) {
  const inp = document.createElement('input');
  inp.type = 'file';
  inp.multiple = true;
  if (folder) inp.webkitdirectory = true;
  else inp.accept = 'image/*';
  inp.addEventListener('change', () => uploadImages(inp.files));
  inp.click();
}

// Drop or paste pictures anywhere on the Images page.
let dragDepth = 0;
const dragHasFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
const overlay = (on) => { const o = document.getElementById('img-drop'); if (o) o.hidden = !on; };
document.addEventListener('dragenter', (e) => { if (onImages() && dragHasFiles(e)) { dragDepth++; overlay(true); } });
document.addEventListener('dragleave', () => { if (dragDepth && --dragDepth === 0) overlay(false); });
document.addEventListener('dragover', (e) => { if (onImages() && dragHasFiles(e)) e.preventDefault(); });
document.addEventListener('drop', (e) => {
  if (!onImages() || !dragHasFiles(e)) return;
  e.preventDefault();
  dragDepth = 0;
  overlay(false);
  uploadImages(e.dataTransfer.files);
});
document.addEventListener('paste', (e) => {
  if (!onImages() || e.target.closest('input, textarea')) return;
  const files = e.clipboardData && e.clipboardData.files;
  if (files && files.length) { e.preventDefault(); uploadImages(files); }
});

/* ------------------------------------------------------------ list page */

// Justified rows: each tile is as wide as its picture's shape at the row height, and rows stretch to fill the width.
function imgTile(im, link) {
  const ratio = Math.min(Math.max(im.thumb_w && im.thumb_h ? im.thumb_w / im.thumb_h : 1, 0.45), 2.4);
  const tags = typeof im.tags === 'string' ? im.tags.replace(/_/g, ' ') : '';
  return `<a class="img-tile${imgSelected.has(im.id) ? ' selected' : ''}" href="/i/${im.id}/${link}" data-iid="${im.id}" style="--r:${ratio.toFixed(4)}" title="${esc(tags || 'no tags')}">
    <img loading="lazy" alt="" src="${esc(im.thumb)}">
    ${im.favorite ? '<span class="fav-dot">&#9829;</span>' : ''}${/\.gif$/i.test(im.src || '') ? '<span class="img-badge">GIF</span>' : ''}</a>`;
}

// Packs the tiles into rows close to the target height, then sizes each full row to fill the width exactly. The last
// row keeps the target height instead of being blown up. Runs again when the window is resized.
function justify(grid) {
  const width = grid.clientWidth, gap = 5;
  if (!width) return;
  grid.classList.add('justified');
  const target = width < 500 ? 120 : 190;
  const tiles = [...grid.querySelectorAll('.img-tile')];
  let row = [], sum = 0;
  const place = (items, h, fill) => {
    let used = 0;
    items.forEach(([el, r], i) => {
      let w = Math.floor(r * h);
      if (fill && i === items.length - 1) w = width - used - gap * (items.length - 1);
      used += w;
      Object.assign(el.style, { flex: 'none', width: w + 'px', height: Math.round(h) + 'px', maxWidth: 'none', aspectRatio: 'auto' });
    });
  };
  for (const el of tiles) {
    const r = parseFloat(el.style.getPropertyValue('--r')) || 1;
    row.push([el, r]);
    sum += r;
    const h = (width - gap * (row.length - 1)) / sum;
    if (h <= target) { place(row, h, true); row = []; sum = 0; }
  }
  if (row.length) place(row, target, false);
}
// Lays the grid out again whenever its width changes (first layout, window resize, phone rotation).
const gridWatch = typeof ResizeObserver === 'function' ? new ResizeObserver((entries) => {
  for (const e of entries) {
    const w = Math.round(e.contentRect.width);
    if (w && w !== Number(e.target.dataset.w)) { e.target.dataset.w = w; justify(e.target); }
  }
}) : null;

function imgTagRow(t, q) {
  const has = (q || '').split(/\s+/).filter(Boolean);
  const plus = [...has.filter((x) => x !== t.tag && x !== '-' + t.tag), t.tag].join(' ');
  const minus = [...has.filter((x) => x !== t.tag && x !== '-' + t.tag), '-' + t.tag].join(' ');
  return `<li><a class="pm" href="${esc(imgQueryLink(plus))}" title="Add to the search">+</a><a class="pm" href="${esc(imgQueryLink(minus))}" title="Leave these out">&minus;</a>
    <a class="tname" href="${esc(imgQueryLink(t.tag))}">${esc(t.tag.replace(/_/g, ' '))}</a><span class="tcount">${t.count}</span></li>`;
}

async function imagesPage() {
  setTitle('Images');
  const sp = new URLSearchParams(location.search);
  const q = (sp.get('q') || '').trim(), sort = sp.get('sort') || 'recent';
  const data = await api('/images?' + new URLSearchParams({ q, sort, page: sp.get('page') || 1 }));
  const link = imgListParams().toString() ? '?' + imgListParams() : '';
  const sorts = IMG_SORTS.map(([k, label]) =>
    `<a class="${k === sort ? 'current' : ''}" href="${esc(withParams({ sort: k === 'recent' ? null : k, page: null }))}">${label}</a>`).join('');
  const filter = (label, val) => `<a class="${q === val ? 'current' : ''}" href="${esc(imgQueryLink(val))}">${label}</a>`;
  const empty = data.all ? '<div class="empty">No pictures match.</div>'
    : `<button class="img-dropzone" data-img-upload><b>Drop pictures here</b><span>or click to choose files. Paste (Ctrl+V) works too.</span></button>`;
  const sel = imgSelected.size;
  const html = `<div class="sort"><div class="sort-type">${sorts}</div><div class="sort-type">${filter('All', '')}${filter('Favorites', 'fav')}${filter('Untagged', 'untagged')}</div></div>
    <div class="container img-layout">
      <aside class="img-side">
        <form data-isearch class="tag-field"><input name="q" value="${esc(q)}" placeholder="tags, -not, prefix*" autocomplete="off" autocapitalize="none" spellcheck="false"></form>
        ${data.tags.length ? `<h3>Tags</h3><ul class="img-tags">${data.tags.map((t) => imgTagRow(t, q)).join('')}</ul>` : ''}
      </aside>
      <div class="img-main">
        <div class="img-tools">
          <h1>Images <span class="count">(${data.total.toLocaleString()})</span></h1>
          <div class="buttons">
            <button class="btn btn-primary btn-thin" data-img-upload>Upload</button>
            <button class="btn btn-secondary btn-thin" data-img-folder>Folder</button>
            <button class="btn ${imgSelecting ? 'btn-primary' : 'btn-secondary'} btn-thin" data-img-select>${imgSelecting ? 'Done' : 'Select'}</button>
          </div>
        </div>
        <div class="img-upload tag-field"><input id="img-up-tags" value="${esc(imgUploadTags)}" placeholder="tags for new uploads (optional)" autocomplete="off" autocapitalize="none" spellcheck="false">
          <span class="result" id="img-status">${esc(imgStatus)}</span></div>
        <div id="img-progress">${uploadPanel()}</div>
        ${imgSelecting ? `<div class="img-bulk">
          <span><b>${sel}</b> selected</span>
          <button class="btn btn-secondary btn-thin" data-img-all>Select page</button>
          ${sel ? `<button class="btn btn-secondary btn-thin" data-img-none>Clear</button>` : ''}
          <span class="tag-field"><input id="img-bulk-tags" placeholder="tags" autocomplete="off" autocapitalize="none" spellcheck="false"></span>
          <button class="btn btn-secondary btn-thin" data-img-bulk="add" ${sel ? '' : 'disabled'}>Add tags</button>
          <button class="btn btn-secondary btn-thin" data-img-bulk="remove" ${sel ? '' : 'disabled'}>Remove tags</button>
          <button class="btn btn-secondary btn-thin" data-img-bulk="delete" ${sel ? '' : 'disabled'}>${icon('trash')}Delete</button>
        </div>` : ''}
        ${data.result.length ? `<div class="img-grid${imgSelecting ? ' selecting' : ''}">${data.result.map((im) => imgTile(im, link)).join('')}</div>` : empty}
        ${pagination(data.page, data.num_pages)}
      </div>
    </div>
    <div id="img-drop" class="img-drop" hidden><div>Drop pictures to add them</div></div>`;
  const pageIds = data.result.map((im) => im.id);
  return {
    html,
    keepScroll: true,
    after() {
      const f = content.querySelector('[data-isearch]');
      tagComplete(f.q);
      f.addEventListener('submit', (e) => { e.preventDefault(); navigate(imgQueryLink(f.q.value.trim().replace(/\s+/g, ' '))); });
      const up = document.getElementById('img-up-tags');
      tagComplete(up);
      up.addEventListener('input', () => { imgUploadTags = up.value; });
      const bulkTags = document.getElementById('img-bulk-tags');
      if (bulkTags) tagComplete(bulkTags);
      const grid = content.querySelector('.img-grid');
      if (gridWatch) gridWatch.disconnect();   // the previous render's grid is gone
      if (grid) { justify(grid); if (gridWatch) gridWatch.observe(grid); }
      if (grid) grid.addEventListener('click', (e) => {
        const a = e.target.closest('.img-tile');
        if (!a || !imgSelecting) return;
        e.preventDefault();
        e.stopPropagation();
        const id = Number(a.dataset.iid);
        if (imgSelected.has(id)) imgSelected.delete(id); else imgSelected.add(id);
        a.classList.toggle('selected', imgSelected.has(id));
        const n = content.querySelector('.img-bulk b');
        if (n) n.textContent = imgSelected.size;
        content.querySelectorAll('[data-img-bulk]').forEach((b) => { b.disabled = !imgSelected.size; });
      });
      content.querySelectorAll('[data-img-upload]').forEach((b) => b.addEventListener('click', () => pickFiles(false)));
      document.getElementById('img-progress').addEventListener('click', (e) => {
        if (e.target.closest('[data-img-dismiss]')) { imgUp = null; paintUpload(); }
      });
      content.querySelector('[data-img-folder]').addEventListener('click', () => pickFiles(true));
      content.querySelector('[data-img-select]').addEventListener('click', () => {
        imgSelecting = !imgSelecting;
        if (!imgSelecting) imgSelected.clear();
        render();
      });
      const all = content.querySelector('[data-img-all]');
      if (all) all.addEventListener('click', () => { pageIds.forEach((id) => imgSelected.add(id)); render(); });
      const none = content.querySelector('[data-img-none]');
      if (none) none.addEventListener('click', () => { imgSelected.clear(); render(); });
      content.querySelectorAll('[data-img-bulk]').forEach((b) => b.addEventListener('click', async () => {
        const op = b.dataset.imgBulk, ids = [...imgSelected];
        if (!ids.length) return;
        const body = { ids };
        if (op === 'delete') {
          if (!await ask({ title: `Delete ${ids.length} picture${ids.length === 1 ? '' : 's'}?`,
            text: 'They are removed from the vault and from disk. This cannot be undone.', ok: 'Delete', danger: true })) return;
          body.delete = true;
        } else {
          if (!bulkTags.value.trim()) { bulkTags.focus(); return; }
          body[op] = bulkTags.value;
        }
        try {
          await post('/images/bulk', body);
          if (op === 'delete') imgSelected.clear();
          showImgStatus(op === 'delete' ? `Deleted ${ids.length}.` : `Tags ${op === 'add' ? 'added to' : 'removed from'} ${ids.length}.`);
        } catch (e) { if (!e.locked) showImgStatus(e.message); }
        render();
      }));
    },
  };
}

/* ----------------------------------------------------------- image page */

async function imagePage(id) {
  const list = imgListParams();
  let im;
  try { im = await api(`/images/${id}?` + list); } catch (e) {
    if (e.locked) throw e;
    return { html: '<div class="container index-container"><div class="empty">Picture not found. <a href="/images/">Back to Images</a></div></div>' };
  }
  setTitle(im.name || `Image ${im.id}`);
  const link = list.toString() ? '?' + list : '';
  const href = (n) => `/i/${n}/${link}`;
  const back = '/images/' + link;
  const src = typeof im.source === 'string' && /^https?:\/\//i.test(im.source) ? im.source : '';
  const tagText = im.tags.map((t) => t.tag).join(' ');
  const html = `<div class="container img-layout img-view">
      <aside class="img-side">
        ${im.tags.length ? `<h3>Tags</h3><ul class="img-tags">${im.tags.map((t) =>
          `<li><a class="tname" href="${esc(imgQueryLink(t.tag))}">${esc(t.tag.replace(/_/g, ' '))}</a><span class="tcount">${t.count}</span></li>`).join('')}</ul>` : '<h3>Tags</h3><p class="muted">None yet.</p>'}
        <h3>Information</h3>
        <dl class="img-info">
          <dt>Size</dt><dd>${im.width} &times; ${im.height}</dd>
          <dt>File</dt><dd>${fmtBytes(im.size)}</dd>
          <dt>Saved</dt><dd>${fmtDate(im.saved_at)}</dd>
          ${im.name ? `<dt>Name</dt><dd class="wrap">${esc(im.name)}</dd>` : ''}
          ${im.source ? `<dt>Source</dt><dd class="wrap">${src ? `<a href="${esc(src)}" target="_blank" rel="noreferrer noopener">${esc(src)}</a>` : esc(im.source)}</dd>` : ''}
        </dl>
        <h3>Edit</h3>
        <form data-iedit class="img-edit">
          <div class="tag-field"><textarea name="tags" rows="5" spellcheck="false" autocapitalize="none" placeholder="tags, one word each: long_hair artist:name">${esc(tagText)}</textarea></div>
          <input name="source" value="${esc(im.source || '')}" placeholder="Source (optional)" autocomplete="off">
          <div class="row"><button class="btn btn-primary btn-thin" type="submit">Save</button><span class="result" id="img-edit-msg"></span></div>
        </form>
      </aside>
      <div class="img-main">
        <div class="img-tools">
          <div class="img-step">
            <a class="btn btn-secondary btn-thin" href="${esc(back)}">${icon('prev')}Back to images</a>
          </div>
          <div class="buttons">
            <button class="btn ${im.favorite ? 'btn-primary' : 'btn-secondary'} btn-thin" data-fav="images/${im.id}">${icon('heart', im.favorite)}${im.favorite ? 'Favorited' : 'Favorite'}</button>
            <a class="btn btn-secondary btn-thin" href="${esc(im.src)}" download="${esc(im.name || '')}">${icon('download')}Download</a>
            <button class="btn btn-secondary btn-thin" data-del="images/${im.id}" data-back="${esc(back)}">${icon('trash')}Delete</button>
          </div>
        </div>
        <div class="img-stage">
          <div class="img-full fit" id="img-full"><img alt="" src="${esc(im.src)}" width="${im.width}" height="${im.height}"></div>
          ${im.prev ? `<a class="img-arrow prev" href="${href(im.prev)}" aria-label="Previous">${icon('prev')}</a>` : ''}
          ${im.next ? `<a class="img-arrow next" href="${href(im.next)}" aria-label="Next">${icon('next')}</a>` : ''}
        </div>
      </div>
    </div>`;
  const keys = (e) => {
    if (e.target.matches('input, textarea') || e.ctrlKey || e.altKey || e.metaKey) return;
    if (TV_ON && e.target.closest && e.target.closest('nav, .img-side, .img-tools')) return;
    if ((e.key === 'ArrowRight' || e.key === 'd') && im.next) { e.preventDefault(); navigate(href(im.next)); }
    else if ((e.key === 'ArrowLeft' || e.key === 'a') && im.prev) { e.preventDefault(); navigate(href(im.prev)); }
    else if (e.key === 'e') { e.preventDefault(); content.querySelector('[data-iedit] textarea').focus(); }
  };
  return {
    html,
    after() {
      const box = document.getElementById('img-full');
      const leave = new AbortController();     // ends the listeners when another page is drawn
      rdStop = () => leave.abort();
      keyHandler = keys;
      // Click: fit to the window, or the picture at its own size.
      box.addEventListener('click', () => box.classList.toggle('fit'));
      onSwipe(box, (forward) => {
        const to = forward ? im.next : im.prev;
        if (to && box.classList.contains('fit')) navigate(href(to));    // at its own size the picture scrolls
      }, leave.signal);
      const f = content.querySelector('[data-iedit]');
      tagComplete(f.tags);
      f.tags.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) f.requestSubmit(); });
      f.addEventListener('submit', async (e) => {
        e.preventDefault();
        const msg = document.getElementById('img-edit-msg');
        try {
          await post(`/images/${im.id}`, { tags: f.tags.value, source: f.source.value });
          render();
        } catch (err) { if (!err.locked) msg.textContent = err.message; }
      });
      for (const n of [im.next, im.prev]) if (n) api(`/images/${n}?` + list).then((r) => { new Image().src = BASE + r.src; }).catch(() => {});
    },
  };
}
