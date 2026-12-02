'use strict';
const statusEl = document.getElementById('status');
const send = (msg) => browser.runtime.sendMessage(msg);
const setStatus = (text, bad = false) => { statusEl.textContent = text; statusEl.className = bad ? 'bad' : ''; };

async function refresh() {
  const s = await send({ type: 'stats' });
  if (!s.ok) return setStatus(s.offline ? 'Not running - launch start.bat' : s.error, true);
  setStatus(`${s.galleries} doujinshi · ${s.videos} videos` + (s.pending ? ` · ${s.pending} downloading` : ''));
}

document.getElementById('save').addEventListener('click', async () => {
  const [tab] = await browser.tabs.query({ active: true, currentWindow: true });
  if (!tab || !/^https?:/.test(tab.url || '')) return setStatus('Nothing to save on this page', true);
  const r = await send({ type: 'save', input: tab.url });
  if (!r.ok) return setStatus(r.error, true);
  const item = r.saved[0];
  setStatus(!item || item.kind === 'unknown' ? 'Could not recognise this page'
    : item.status === 'complete' ? 'Already in your vault' : r.locked ? `Added ${item.kind} - downloads after you unlock` : `Queued ${item.kind}`, !item || item.kind === 'unknown');
});
document.getElementById('open').addEventListener('click', () => { send({ type: 'open', path: '/' }); window.close(); });
document.getElementById('queue').addEventListener('click', () => { send({ type: 'open', path: '/queue/' }); window.close(); });
refresh();
