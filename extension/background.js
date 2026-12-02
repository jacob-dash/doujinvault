'use strict';
// All talk to the local DoujinVault server goes through here, so page CSP / mixed-content
// rules on nhentai, YouTube etc. never get in the way.
const BASE = 'http://127.0.0.1:8765';

async function call(path, opts) {
  try {
    // the header tells the server this is the addon, not some web page
    const r = await fetch(BASE + path, { ...opts, headers: { 'X-DoujinVault': '1', ...(opts && opts.headers) } });
    const data = await r.json();
    return r.ok ? { ok: true, ...data } : { ok: false, locked: Boolean(data.locked), error: data.error || r.statusText };
  } catch (e) {
    return { ok: false, offline: true, error: 'DoujinVault is not running - start it with start.bat' };
  }
}

const save = (input) => call('/api/save', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ input }),
});

browser.runtime.onMessage.addListener((msg) => {
  switch (msg.type) {
    case 'save': return save(msg.input);
    case 'status': return call('/api/status?' + new URLSearchParams(msg.params));
    case 'stats': return call('/api/stats');
    case 'open': return browser.tabs.create({ url: BASE + (msg.path || '/') });
  }
});

browser.contextMenus.create({
  id: 'dv-save',
  title: 'Save to DoujinVault',
  contexts: ['link', 'page', 'video'],
});

browser.contextMenus.onClicked.addListener(async (info) => {
  if (info.menuItemId !== 'dv-save') return;
  const r = await save(info.linkUrl || info.pageUrl);
  const good = r.ok && r.saved.some((s) => s.kind !== 'unknown');
  browser.browserAction.setBadgeBackgroundColor({ color: good ? '#2e9e4f' : '#c0392b' });
  browser.browserAction.setBadgeText({ text: good ? '✓' : '!' });
  setTimeout(() => browser.browserAction.setBadgeText({ text: '' }), 2500);
});
