'use strict';
// YouTube / xvideos content script: a floating "Save to Vault" button on video pages.
(() => {
  if (window.top !== window) return;
  const send = (msg) => browser.runtime.sendMessage(msg).catch(() => ({ ok: false, offline: true }));

  function videoUrl() {
    const { hostname, pathname, search } = location;
    if (hostname.endsWith('youtube.com')) {
      const v = new URLSearchParams(search).get('v');
      if (pathname === '/watch' && v) return `https://www.youtube.com/watch?v=${v}`;
      const m = pathname.match(/^\/(?:shorts|live)\/([\w-]+)/);
      return m ? `https://www.youtube.com/watch?v=${m[1]}` : null;
    }
    if (hostname.endsWith('xvideos.com')) return /^\/video/.test(pathname) ? location.origin + pathname : null;
    return null;
  }

  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'dv-float';
  btn.hidden = true;
  document.documentElement.appendChild(btn);

  let current = null;   // url the button currently refers to
  let state = null;     // {id, status, progress} from the server, or null
  let offline = false;
  let timer = null;

  function paint() {
    btn.hidden = !current;
    let text = '⤓ Save to Vault', cls = '';
    if (offline) { text = 'Vault offline'; cls = 'dv-off'; }
    else if (state && state.status === 'complete') { text = '✓ In Vault'; cls = 'dv-done'; }
    else if (state && state.status === 'error') { text = '! Retry save'; cls = 'dv-err'; }
    else if (state) { text = state.status === 'queued' ? 'Queued…' : `Saving ${Math.round(state.progress || 0)}%`; cls = 'dv-busy'; }
    btn.className = 'dv-float ' + cls;
    btn.textContent = text;
  }

  async function check() {
    clearTimeout(timer);
    const url = videoUrl();
    if (url !== current) { current = url; state = null; }
    if (current) {
      const r = await send({ type: 'status', params: { u: current } });
      offline = !r.ok;
      if (r.ok) state = r.video;
    }
    paint();
    const busy = state && (state.status === 'queued' || state.status === 'downloading');
    timer = setTimeout(check, busy ? 2000 : 15000);
  }

  btn.addEventListener('click', async () => {
    if (!current) return;
    if (state && state.status === 'complete') return send({ type: 'open', path: `/v/${state.id}/` });
    const r = await send({ type: 'save', input: current });
    offline = !r.ok;
    if (r.ok) state = { status: 'queued', progress: 0 };
    paint();
    check();
  });

  // Both sites change videos without a full page load; watch the address.
  let lastHref = location.href;
  setInterval(() => {
    if (location.href !== lastHref) { lastHref = location.href; check(); }
  }, 800);
  check();
})();
