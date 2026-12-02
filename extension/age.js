'use strict';
// nhentai's "Are you 18 or older?" gate hides the whole page (and with it the Save to Vault button) until a date of
// birth is entered. It is checked in the page only, and the answer is kept in an "age_verified" cookie. Private
// browsers clear cookies on every restart, so this answers the gate each time. Any adult date passes the check;
// a fixed placeholder is used so no real date of birth is ever stored here.
(() => {
  const BIRTHDAY = '1990-01-01';
  let started = false;

  function fill(form) {
    const input = form.querySelector('input[type="date"]');
    if (!input) return;
    // Set through the native setter and announce it, so the page's own code sees the value.
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, BIRTHDAY);
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
  }

  function start(form) {
    if (started) return;
    started = true;
    // Never let the form fall back to a plain page reload (it would if clicked before the page's script is ready).
    form.addEventListener('submit', (e) => e.preventDefault());
    // Give the page a moment to finish starting up, then answer the way a person would.
    setTimeout(() => {
      fill(form);
      form.querySelector('button[type="submit"]')?.click();
      // Still there? Store the same answer the page itself would store, and load the page again.
      setTimeout(() => {
        if (!document.querySelector('form.age-card')) return;
        document.cookie = 'age_verified=1; path=/; max-age=31536000; SameSite=Lax; Secure';
        location.reload();
      }, 1500);
    }, 800);
  }

  const now = document.querySelector('form.age-card');
  if (now) return start(now);
  const watch = new MutationObserver(() => {
    const form = document.querySelector('form.age-card');
    if (form) { watch.disconnect(); start(form); }
  });
  watch.observe(document.documentElement, { childList: true, subtree: true });
  setTimeout(() => watch.disconnect(), 20000);
})();
