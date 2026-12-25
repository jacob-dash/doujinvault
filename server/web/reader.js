/* DoujinVault: the gallery reader. Loaded before app.js and uses its helpers (api, esc, navigate, ...) only when
   called. "Auto" picks the layout from the screen and the pages; anything else is this device's own choice. */
'use strict';

const RD_MODES = [['auto', 'Automatic'], ['page', 'One page'], ['width', 'Full width'], ['spread', 'Two pages'], ['strip', 'Long strip']];
const RD_NAMES = Object.fromEntries(RD_MODES);

/* ------------------------------------------------- layout rules (no DOM: tests/test_reader_layout.py) */

const rdRatio = (p) => (p && p.w > 0 && p.h > 0 ? p.w / p.h : 0.7);
const rdWide = (p) => rdRatio(p) > 1.1;     // already a double page: never paired

// The pages shown together, as lists of page indexes. The cover stands alone, like in a book, so 2-3, 4-5 face.
function rdSpreads(pages) {
  const out = [];
  for (let i = 0; i < pages.length; i++) {
    if (i > 0 && i + 1 < pages.length && !rdWide(pages[i]) && !rdWide(pages[i + 1])) out.push([i, ++i]);
    else out.push([i]);
  }
  return out;
}

// screen: { w, h } of the room for the page, touch, tv.
function rdAuto(pages, { w, h, touch, tv }) {
  const ratios = pages.map(rdRatio).sort((a, b) => a - b);
  const typical = ratios[ratios.length >> 1] || 0.7;
  if (typical < 0.45) return 'strip';                       // webtoon-style pages, unreadable when fitted
  if (tv) return 'page';                                    // read from across a room
  if (touch && h < 480 && w > h) return 'width';            // a phone on its side
  // Two pages only when that hardly shrinks them, and there are two to show.
  if (pages.length > 2 && typical <= 1.1 && w >= h * typical * 2 * 0.95) return 'spread';
  return 'page';
}

/* ----------------------------------------------------------- the reader */

let rdMode = RD_NAMES[localStorage.getItem('vault.layout')] ? localStorage.getItem('vault.layout') : 'auto';
let rdRtl = localStorage.getItem('vault.rtl') !== '0';      // two pages: the first one on the right, as in manga
let rdRelayout = null;      // while reading: called when the window changes
let rdPlace = null;         // where a scrolling layout was, for the redraw that follows
let rdStop = null;          // takes down the open reader's observers and timers
const readerCache = {};

function rdScreen() {
  const nav = document.querySelector('nav');
  // The height without the nav and the reader bar. The nav is hidden while reading in fullscreen or on a low screen.
  const low = innerHeight < 480 || document.fullscreenElement;
  return { w: innerWidth, h: innerHeight - 44 - (low || !nav ? 0 : 46),
    touch: matchMedia('(pointer: coarse)').matches, tv: TV_ON };
}
const rdLayout = (pages) => (rdMode === 'auto' ? rdAuto(pages, rdScreen()) : rdMode);

function rdLeave() {
  rdRelayout = null;
  if (rdStop) rdStop();
  rdStop = null;
}

function rdMenu() {
  return `<div class="rd-menu" id="rd-menu" hidden>
      ${RD_MODES.map(([k, label]) => `<button data-rd-mode="${k}" class="${k === rdMode ? 'on' : ''}" aria-pressed="${k === rdMode}">${label}</button>`).join('')}
      <button data-rd-rtl class="rd-sep${rdRtl ? ' on' : ''}" aria-pressed="${rdRtl}">Right to left</button></div>`;
}

// Swipe sideways to turn: left is on, right is back, the same way round as the arrow keys. Used by the reader and by
// single pictures (images.js). The element needs touch-action: pan-y pinch-zoom, and auto while it has .zoomed.
function onSwipe(el, turn, signal) {
  const on = (target, type, fn) => target.addEventListener(type, fn, { signal, passive: true });
  const zoomed = () => Boolean(window.visualViewport && visualViewport.scale > 1.05);
  // A page that is pinched larger moves under the finger instead.
  if (window.visualViewport) {
    const mark = () => el.classList.toggle('zoomed', zoomed());
    on(visualViewport, 'resize', mark);
    mark();
  }
  let from = null;
  on(el, 'touchstart', (e) => {
    const t = e.touches[0];
    // The outer edge belongs to the phone's own back gesture.
    from = e.touches.length === 1 && !zoomed() && t.clientX > 24 && t.clientX < innerWidth - 24 ? { x: t.clientX, y: t.clientY, at: Date.now() } : null;
  });
  on(el, 'touchcancel', () => { from = null; });
  on(el, 'touchend', (e) => {
    if (!from || e.touches.length) return;
    const t = e.changedTouches[0], dx = t.clientX - from.x, dy = t.clientY - from.y, quick = Date.now() - from.at < 800;
    from = null;
    if (quick && Math.abs(dx) >= 45 && Math.abs(dx) >= Math.abs(dy) * 1.5) turn(dx < 0);
  });
}

async function reader(id, n) {
  const g = readerCache[id] || await api('/galleries/' + id);
  if (g.status === 'complete') readerCache[id] = g;
  const total = g.pages.length;
  n = Math.min(Math.max(n, 1), total || 1);
  if (!g.pages[n - 1]) return { html: '<div class="container index-container"><div class="empty">No pages downloaded yet.</div></div>' };

  const layout = rdLayout(g.pages);
  const strip = layout === 'strip', scrolls = strip || layout === 'width';
  const groups = layout === 'spread' ? rdSpreads(g.pages) : g.pages.map((_, i) => [i]);
  const at = () => groups.findIndex((s) => s.includes(n - 1));
  const label = () => groups[at()].map((i) => i + 1).join('-');
  // Page to go to from here; past either end is 0 or total + 1, which leads back to the gallery.
  const before = () => (at() > 0 ? groups[at() - 1][0] + 1 : 0);
  const after = () => (at() < groups.length - 1 ? groups[at() + 1][0] + 1 : total + 1);
  const href = (p) => (p < 1 || p > total ? `/g/${id}/` : `/g/${id}/${p}/`);
  const title = () => setTitle(`${g.pretty || g.title} - Page ${n}`);
  title();

  const step = (name, p, text, on) => `<a class="${on ? '' : 'invisible'}" data-step="${name}" href="${href(p)}" title="${text}" aria-label="${text}">${icon(name)}</a>`;
  const canFull = document.fullscreenEnabled && !TV_ON;
  const bar = `<section class="reader-bar">
      <a class="back" href="/g/${id}/" title="Back to the gallery">${icon('prev')}<span>${esc(g.pretty || g.title)}</span></a>
      <div class="reader-pagination">
        ${step('first', 1, 'First page', before() > 0)}${step('prev', before(), 'Previous page', before() > 0)}
        <button class="page-number" data-jump title="Jump to page"><span class="current">${label()}</span><span class="of">of</span><span class="num-pages">${total}</span></button>
        ${step('next', after(), 'Next page', after() <= total)}${step('last', total, 'Last page', after() <= total)}
      </div>
      <div class="reader-tools">${tlButton(g)}
        <button class="tl-btn" data-rd-menu title="Layout: ${RD_NAMES[rdMode]} (L)" aria-label="Layout" aria-expanded="false">${icon('layout')}</button>
        ${canFull ? `<button class="tl-btn" data-rd-full title="Fullscreen (F)" aria-label="Fullscreen">${icon('full')}</button>` : ''}${rdMenu()}</div>
    </section>`;

  const picture = (i, src) => {
    const p = g.pages[i];
    return `<img ${src ? `src="${esc(p.src)}"` : ''} width="${p.w || ''}" height="${p.h || ''}" alt="Page ${i + 1}" draggable="false"><div class="tl-layer" data-n="${i + 1}"></div>`;
  };
  const body = strip
    ? g.pages.map((p, i) => `<div class="rd-page" data-n="${i + 1}" style="--r:${rdRatio(p).toFixed(4)}">${picture(i, false)}</div>`).join('')
    : groups[at()].map((i) => picture(i, true)).join('');

  let go = (p) => navigate(href(p));        // the long strip scrolls instead
  let redraw = () => render();
  const full = () => {
    const r = document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen();
    if (r) r.catch(() => {});
  };
  const setMode = (m) => { rdMode = m; localStorage.setItem('vault.layout', m); redraw(); };

  const shown = groups[at()], end = shown[shown.length - 1] + 1;
  if (!strip) for (const next of g.pages.slice(end, end + 2)) new Image().src = BASE + next.src;  // preload

  return {
    html: `${bar}<section id="image-container" class="rd-${layout}${layout === 'spread' && rdRtl ? ' rtl' : ''}">${body}</section>`,
    after() {
      const box = document.getElementById('image-container');
      const stop = new AbortController();
      const on = (el, type, fn, opts) => el.addEventListener(type, fn, { signal: stop.signal, ...opts });
      const layers = [...box.querySelectorAll('.tl-layer')];
      const place = () => layers.forEach((l) => { if (l.previousElementSibling.getAttribute('src')) tlPlace(l.previousElementSibling, l); });
      const translate = (l) => { if (l && tlOn(g) && !l.dataset.asked) { l.dataset.asked = '1'; tlLoad(g, Number(l.dataset.n), l); } };
      let stripTimer = null, near = null;

      // Where the reader is, in the layouts that scroll: page n, and `part`, how far down that page the middle of the
      // screen is ('top': the page starts at the top of the screen). Turning the phone or drawing the reader again goes
      // back to it. Browsers without scroll anchoring (Safari before 27) would otherwise end up pages away.
      const slots = strip ? [...box.children] : [box.querySelector('img')];
      const slot = () => slots[strip ? n - 1 : 0];
      const measure = () => `${box.clientWidth}x${box.clientHeight}`;
      let part = 'top', held = -1, size = measure();
      // held: the scroll position set from here. Until the reader scrolls away from it, n stays the page asked for, even
      // where a short page leaves another one in the middle of the screen.
      const restore = () => {
        box.scrollTop = slot().offsetTop + (part === 'top' ? 0 : part * slot().offsetHeight - box.clientHeight / 2);
        held = box.scrollTop;
        size = measure();
      };
      const sizes = new ResizeObserver(() => { if (scrolls && measure() !== size) restore(); place(); });
      sizes.observe(box);
      layers.forEach((l) => on(l.previousElementSibling, 'load', () => {
        if (layout === 'width' && box.scrollTop === held) restore();     // a page whose size was not known before
        tlPlace(l.previousElementSibling, l);
      }));
      rdStop = () => { stop.abort(); sizes.disconnect(); if (near) near.disconnect(); clearTimeout(stripTimer); };

      // The current page is kept in the address and translated, along with the next one.
      const settle = () => {
        history.replaceState(null, '', BASE + href(n));
        title();
        translate(layers[n - 1]);
        translate(layers[n]);
      };
      const setPage = (p) => {
        if (p === n) return;
        n = p;
        content.querySelector('.page-number .current').textContent = n;
        for (const [name, to, shown] of [['first', 1, n > 1], ['prev', n - 1, n > 1], ['next', n + 1, n < total], ['last', total, n < total]]) {
          const link = content.querySelector(`[data-step="${name}"]`);
          link.classList.toggle('invisible', !shown);
          link.setAttribute('href', BASE + href(to));
        }
        clearTimeout(stripTimer);
        stripTimer = setTimeout(settle, 250);
      };
      if (scrolls) {
        if (rdPlace && rdPlace.id === id && rdPlace.n === n && rdPlace.layout === layout) part = rdPlace.part;
        restore();
        on(box, 'scroll', () => {
          if (measure() !== size || Math.abs(box.scrollTop - held) < 1) return;
          held = -1;
          const mid = box.scrollTop + box.clientHeight / 2;
          if (strip) {
            let lo = 0, hi = slots.length - 1;
            while (lo < hi) { const m = (lo + hi + 1) >> 1; if (slots[m].offsetTop <= mid) lo = m; else hi = m - 1; }
            setPage(box.scrollTop + box.clientHeight >= box.scrollHeight - 2 ? total : lo + 1);
          }
          part = Math.abs(box.scrollTop - slot().offsetTop) < 2 ? 'top' : (mid - slot().offsetTop) / (slot().offsetHeight || 1);
        }, { passive: true });
      }
      rdPlace = null;
      place();
      // Draws the reader again, for another setting, without losing the place.
      redraw = () => {
        if (strip) history.replaceState(null, '', BASE + href(n));
        rdPlace = scrolls ? { id, n, layout, part } : null;
        render();
      };
      rdRelayout = () => { if (rdLayout(g.pages) !== layout) redraw(); };

      if (!strip) layers.forEach(translate);
      else {
        // Pictures are fetched a couple of screens ahead of the scroll.
        near = new IntersectionObserver((seen) => {
          for (const s of seen) {
            const img = s.isIntersecting && s.target.querySelector('img');
            if (!img) continue;
            near.unobserve(s.target);
            img.src = BASE + g.pages[Number(s.target.dataset.n) - 1].src;
          }
        }, { root: box, rootMargin: '200% 0px' });
        slots.forEach((s) => near.observe(s));
        go = (p) => {
          if (p < 1 || p > total) return navigate(href(p));
          setPage(p);
          part = 'top';
          restore();
        };
        content.querySelectorAll('[data-step]').forEach((a) => on(a, 'click', (e) => {
          if (e.ctrlKey || e.shiftKey || e.metaKey) return;
          e.preventDefault();
          e.stopPropagation();
          go({ first: 1, prev: n - 1, next: n + 1, last: total }[a.dataset.step]);
        }));
        settle();
      }
      // Focus lets Space, Page Down and the like scroll a layout taller than the screen.
      if (!TV_ON && scrolls) { box.tabIndex = -1; box.focus({ preventScroll: true }); }

      on(content.querySelector('[data-tl]'), 'click', () => { tlCycle(g); redraw(); });
      for (const layer of layers) on(layer, 'click', (e) => {
        const hit = e.target.closest('.tl-box');
        if (!hit) return;
        e.stopPropagation();        // a tap on a bubble shows its translation instead of turning the page
        const was = hit.classList.contains('pinned');
        box.querySelectorAll('.pinned').forEach((el) => el.classList.remove('pinned'));
        hit.classList.toggle('pinned', !was);
      });

      const menu = document.getElementById('rd-menu'), menuBtn = content.querySelector('[data-rd-menu]');
      const openMenu = (yes) => { menu.hidden = !yes; menuBtn.setAttribute('aria-expanded', yes); };
      on(menuBtn, 'click', () => openMenu(menu.hidden));
      on(document, 'pointerdown', (e) => { if (!e.target.closest('.reader-tools')) openMenu(false); });
      on(menu, 'click', (e) => {
        const b = e.target.closest('button');
        if (!b) return;
        if (b.dataset.rdMode) return setMode(b.dataset.rdMode);
        rdRtl = !rdRtl;
        localStorage.setItem('vault.rtl', rdRtl ? '1' : '0');
        redraw();
      });
      const closeMenu = () => { openMenu(false); menuBtn.focus(); };
      if (canFull) on(content.querySelector('[data-rd-full]'), 'click', full);

      keyHandler = (e) => {
        if (e.target.matches('input, textarea') || e.ctrlKey || e.altKey || e.metaKey) return;
        if (TV_ON && e.target.closest && e.target.closest('nav, .reader-bar')) return;
        const dir = { ArrowDown: 1, ArrowUp: -1 }[e.key];
        if (e.key === 'Escape' && !menu.hidden) { e.preventDefault(); closeMenu(); }
        else if (e.key === 'ArrowRight' || e.key === 'd') { e.preventDefault(); go(after()); }
        else if (e.key === 'ArrowLeft' || e.key === 'a') { e.preventDefault(); go(before()); }
        else if (e.key === 't') { e.preventDefault(); tlCycle(g); redraw(); }
        else if (e.key === 'f' && canFull) { e.preventDefault(); full(); }
        else if (e.key === 'l') {
          e.preventDefault();
          const keys = RD_MODES.map(([k]) => k);
          setMode(keys[(keys.indexOf(rdMode) + 1) % keys.length]);
        } else if (dir && (dir > 0 ? box.scrollTop + box.clientHeight < box.scrollHeight - 1 : box.scrollTop > 0)) {
          e.preventDefault();       // at either end the key is left alone, so a TV remote can still reach the bar
          box.scrollBy({ top: dir * (TV_ON ? box.clientHeight * 0.5 : 90) });
        }
      };
      // Back on a remote closes the open menu; far down a long page it goes to the bar first, which Up only reaches from
      // the top. Back again leaves.
      on(window, 'tv-back', (e) => {
        if (!box.isConnected) return;
        if (!menu.hidden) { e.preventDefault(); closeMenu(); }
        else if (box.scrollTop > 0 && document.activeElement === box) { e.preventDefault(); menuBtn.focus(); }
      });

      if (!strip) onSwipe(box, (forward) => go(forward ? after() : before()), stop.signal);
      on(box, 'click', (e) => {
        if (e.detail === 0) return go(after());   // Enter on a remote / keyboard: next page
        const r = box.getBoundingClientRect();
        const back = (e.clientX - r.left) < r.width * 0.35;
        if (!strip) return go(back ? before() : after());
        if (!back && box.scrollTop + box.clientHeight >= box.scrollHeight - 2) return go(total + 1);
        box.scrollBy({ top: box.clientHeight * (back ? -0.85 : 0.85), behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' });
      });
      on(content.querySelector('[data-jump]'), 'click', () => {
        ask({ title: 'Jump to page', text: `1 to ${total}`, ok: 'Go', input: { type: 'number', value: n, min: 1, max: total } }).then((v) => {
          const p = parseInt(v, 10);
          if (p >= 1 && p <= total) go(p);
        });
      });
    },
    keepScroll: false,
    reading: true,
  };
}
addEventListener('resize', () => rdRelayout && rdRelayout());
