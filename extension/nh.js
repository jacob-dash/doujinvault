'use strict';
// nhentai content script: adds "Save to Vault" on gallery pages and a small save
// button on every gallery tile. The site is a single-page app, so we re-scan on DOM changes.
(() => {
  const send = (msg) => browser.runtime.sendMessage(msg).catch(() => ({ ok: false, offline: true }));
  let statuses = {};      // gallery id -> {status, done, total}
  let offline = false;
  let locked = false;     // encrypted vault waiting for its passphrase: saving still works
  let scanTimer = null;
  let pollTimer = null;

  // /g/<id>/ is the gallery page, /g/<id>/<page>/ the reader: both save the whole gallery
  const pathMatch = () => location.pathname.match(/^\/g\/(\d+)(?:\/(\d+))?\/?$/) || [];
  const pageGalleryId = () => pathMatch()[1];
  const onReaderPage = () => Boolean(pathMatch()[2]);
  const tileId = (a) => (a.getAttribute('href').match(/^\/g\/(\d+)\//) || [])[1];

  function label(id) {
    const s = statuses[id];
    if (offline) return { text: 'Vault offline', cls: 'dv-off', title: 'Start DoujinVault (start.bat) and try again' };
    if (s && s.status === 'inbox') return { text: 'Saved, downloads after unlock', cls: 'dv-busy', title: 'Added to the locked vault - it downloads once you unlock it' };
    if (!s) return { text: 'Save to Vault', cls: '', title: locked ? 'The vault is locked - this is kept and downloads after you unlock' : 'Archive this gallery locally' };
    if (s.status === 'complete') return { text: 'In Vault', cls: 'dv-done', title: 'Saved - click to open your local copy' };
    if (s.status === 'error') return { text: 'Retry save', cls: 'dv-err', title: 'Download was incomplete - click to retry' };
    return { text: s.total ? `Saving ${s.done}/${s.total}` : 'Queued', cls: 'dv-busy', title: 'Archiving…' };
  }

  async function onClick(id, e) {
    e.preventDefault();
    e.stopPropagation();
    const s = statuses[id];
    if (s && s.status === 'complete') return send({ type: 'open', path: `/g/${id}/` });
    const r = await send({ type: 'save', input: String(id) });
    offline = !r.ok;
    if (r.ok) statuses[id] = { status: r.locked ? 'inbox' : 'queued', done: 0, total: 0 };
    paint();
    poll();
  }

  function ensureButtons() {
    const gid = pageGalleryId();
    const bar = gid && document.querySelector('#info .buttons, .buttons.btn-group');
    if (bar && !bar.querySelector('.dv-main')) {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'btn btn-secondary dv-main';
      b.dataset.dvId = gid;
      b.addEventListener('click', (e) => onClick(b.dataset.dvId, e));
      bar.appendChild(b);
    }
    // the reader has no button bar: use a floating button, kept in step with SPA page changes
    let float = document.querySelector('.dv-float');
    if (gid && onReaderPage()) {
      if (!float) {
        float = document.createElement('button');
        float.type = 'button';
        float.className = 'dv-float';
        float.addEventListener('click', (e) => onClick(float.dataset.dvId, e));
        document.body.appendChild(float);
      }
      float.dataset.dvId = gid;
    } else if (float) {
      float.remove();
    }
    document.querySelectorAll('.gallery > a.cover[href^="/g/"]').forEach((a) => {
      const id = tileId(a);
      if (!id) return;
      let b = a.parentElement.querySelector('.dv-tile');
      if (!b) {
        b = document.createElement('button');
        b.type = 'button';
        b.className = 'dv-tile';
        b.addEventListener('click', (e) => onClick(b.dataset.dvId, e));
        a.parentElement.appendChild(b);
      }
      b.dataset.dvId = id;
    });
  }

  function paint() {
    document.querySelectorAll('.dv-main, .dv-tile, .dv-float').forEach((b) => {
      const l = label(b.dataset.dvId);
      const float = b.classList.contains('dv-float');
      const main = float || b.classList.contains('dv-main');
      const cls = (float ? 'dv-float ' : main ? 'btn btn-secondary dv-main ' : 'dv-tile ') + l.cls;
      const text = main ? '⤓ ' + l.text
        : l.cls === 'dv-done' ? '✓' : l.cls === 'dv-busy' ? '…' : l.cls === 'dv-err' ? '!' : '⤓';
      if (b.className !== cls) b.className = cls;
      if (b.textContent !== text) b.textContent = text;
      if (b.title !== l.title) b.title = l.title;
    });
  }

  async function poll() {
    clearTimeout(pollTimer);
    const ids = [...new Set([...document.querySelectorAll('[data-dv-id]')].map((b) => b.dataset.dvId))];
    if (!ids.length) return;
    const r = await send({ type: 'status', params: { g: ids.slice(0, 200).join(',') } });
    locked = Boolean(r.locked);
    offline = !r.ok && !locked;
    if (r.ok) statuses = r.galleries;
    if (locked) { paint(); pollTimer = setTimeout(poll, 30000); return; }
    paint();
    const busy = Object.values(statuses).some((s) => s.status === 'queued' || s.status === 'downloading');
    pollTimer = setTimeout(poll, busy ? 2500 : 30000);
  }

  let lastIds = '';
  function scan() {
    ensureButtons();
    paint();
    const ids = [...document.querySelectorAll('[data-dv-id]')].map((b) => b.dataset.dvId).join(',');
    if (ids !== lastIds) {   // only ask the server again when the set of galleries on screen changed
      lastIds = ids;
      poll();
    }
  }

  new MutationObserver((muts) => {
    // Ignore our own edits, otherwise painting would retrigger the observer forever.
    if (muts.every((m) => m.target.closest && m.target.closest('.dv-main, .dv-tile, .dv-float'))) return;
    clearTimeout(scanTimer);
    scanTimer = setTimeout(scan, 400);
  }).observe(document.body, { childList: true, subtree: true });
  scan();
})();
