"""The reader in a real browser: keeping the place, the TV remote, leaving. Run by hand after changing the reader:

    python tests/reader_browser_check.py          (needs Playwright with its Chromium)

Not part of the unit tests, which need no browser. No vault is started: the web files come from this checkout and the
library is made up here, so nothing of a real vault is touched.
"""
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

WEB = Path(__file__).resolve().parent.parent / "server" / "web"
BASE = "http://vault.test"
BOOKS = {
    1: [(1400, 1000)] * 12,                                                 # landscape: shorter than half a phone
    2: [(800, 4500)] * 5 + [(800, 300)] + [(800, 4500)] * 4 + [(800, 200)] * 3,   # webtoon with short pages
    3: [(800, 2400)] * 20,
    4: [(1000, 1414)] * 8,
}
KINDS = {".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".svg": "image/svg+xml", ".woff2": "font/woff2"}
failed = []


def ok(name, good, extra=""):
    print("ok  " if good else "FAIL", name, extra)
    if not good:
        failed.append(name)


def answer(route):
    path = urlsplit(route.request.url).path
    m = re.fullmatch(r"/api/galleries/(\d+)", path)
    if m:
        gid = int(m[1])
        return route.fulfill(json={
            "id": gid, "title": f"Book {gid}", "pretty": f"Book {gid}", "status": "complete", "foreign": True, "tags": [],
            "num_pages": len(BOOKS[gid]), "pages_done": len(BOOKS[gid]),
            "pages": [{"n": n, "src": f"/media/{w}x{h}/{n}.svg", "thumb": f"/media/{w}x{h}/{n}.svg", "w": w, "h": h}
                      for n, (w, h) in enumerate(BOOKS[gid], 1)]})
    if "/text/" in path:
        return route.fulfill(json={"state": "done", "blocks": [{"box": [.2, .2, .5, .3], "translation": "Hello"}]})
    if path == "/api/galleries":
        return route.fulfill(json={"result": [], "total": 0, "page": 1, "num_pages": 1})
    if path.startswith("/api/"):
        return route.fulfill(json={"mode": "unlocked", "pending": 0, "warning": None})
    m = re.fullmatch(r"/media/(\d+)x(\d+)/\d+\.svg", path)
    if m:
        return route.fulfill(content_type="image/svg+xml", body=f'<svg xmlns="http://www.w3.org/2000/svg" width="{m[1]}" height="{m[2]}"><rect width="100%" height="100%" fill="#567"/></svg>')
    f = WEB / path.lstrip("/")
    f = f if f.is_file() else WEB / ("default-logo.svg" if path == "/logo" else "index.html")
    route.fulfill(content_type=KINDS.get(f.suffix, "application/octet-stream"), body=f.read_bytes())


def main(browser):
    def new(w, h, layout=None, init=""):
        ctx = browser.new_context(viewport={"width": w, "height": h})
        ctx.route("**/*", answer)
        if layout:
            ctx.add_init_script(f"localStorage.getItem('vault.layout') || localStorage.setItem('vault.layout', {json.dumps(layout)})")
        if init:
            ctx.add_init_script(init)
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: ok("no script error", False, str(e)))
        return pg

    def open_(pg, path):
        pg.goto(BASE + path)
        pg.wait_for_selector("#content > *")
        pg.wait_for_timeout(600)

    def press(pg, *keys, wait=450):
        for k in keys:
            pg.keyboard.press(k)
            pg.wait_for_timeout(wait)

    def at(pg):
        number = pg.query_selector(".page-number .current")       # None: no longer in the reader
        return number and number.inner_text(), pg.evaluate("location.pathname")

    # Which page is in the middle of the screen, and how far down that page.
    def middle(pg):
        return pg.evaluate("""() => { const b = document.getElementById('image-container'); if (!b) return null; const m = b.scrollTop + b.clientHeight / 2;
          const s = [...(b.querySelector('.rd-page') ? b.children : b.querySelectorAll('img'))];
          const i = s.findIndex(e => m < e.offsetTop + e.offsetHeight); return i < 0 ? null : i + 1 + (m - s[i].offsetTop) / s[i].offsetHeight; }""")

    def near(a, b, by=0.03):
        return a is not None and b is not None and abs(a - b) <= by

    scroll = "y => { document.getElementById('image-container').scrollTop += y }"

    p = new(390, 750, "strip")
    open_(p, "/g/1/5/")
    ok("strip, short pages: opens at the asked page", at(p) == ("5", "/g/1/5/"), at(p))
    p.reload(); p.wait_for_timeout(900)
    ok("strip, short pages: a reload stays", at(p) == ("5", "/g/1/5/"), at(p))
    press(p, "t")
    ok("strip, short pages: translation button stays", at(p) == ("5", "/g/1/5/"), at(p))
    press(p, "ArrowLeft", "ArrowLeft")
    ok("strip, short pages: previous twice", at(p) == ("3", "/g/1/3/"), at(p))
    press(p, "ArrowRight")
    ok("strip, short pages: next", at(p) == ("4", "/g/1/4/"), at(p))
    open_(p, "/g/1/10/")
    press(p, "ArrowRight", "ArrowRight")
    ok("strip, end: next reaches the last page", at(p) == ("12", "/g/1/12/"), at(p))
    press(p, "ArrowLeft")
    ok("strip, end: previous leaves the last page", at(p) == ("11", "/g/1/11/"), at(p))

    p = new(1920, 1000)
    open_(p, "/g/2/7/")
    press(p, "ArrowLeft")
    ok("webtoon: back to a short page", at(p)[0] == "6", at(p))
    press(p, "ArrowLeft")
    ok("webtoon: and past it", at(p)[0] == "5", at(p))

    # Safari before 27 has no scroll anchoring: the page has to keep the place itself.
    for anchor in ("none", "auto"):
        p = new(390, 750, "strip")
        open_(p, "/g/3/15/")
        p.add_style_tag(content=f"#image-container {{ overflow-anchor: {anchor} }}")
        p.evaluate(scroll, 500); p.wait_for_timeout(500)
        a = middle(p)
        p.set_viewport_size({"width": 750, "height": 390}); p.wait_for_timeout(500)
        b = middle(p)
        p.evaluate(scroll, 2); p.wait_for_timeout(500)
        ok(f"strip: turning the phone keeps the place (anchoring {anchor})", near(a, b) and at(p) == ("15", "/g/3/15/"), (a, b, at(p)))
        p.set_viewport_size({"width": 390, "height": 750}); p.wait_for_timeout(500)
        ok(f"strip: and turning it back (anchoring {anchor})", near(a, middle(p)), (a, middle(p)))

    for layout, book in (("strip", "/g/3/5/"), ("width", "/g/3/5/")):
        p = new(1200, 800, layout)
        open_(p, book)
        p.evaluate(scroll, 900); p.wait_for_timeout(500)
        a = middle(p)
        press(p, "t")
        ok(f"{layout}: translation button keeps the place", near(a, middle(p)), (a, middle(p)))
        p.click("[data-rd-menu]"); p.click("[data-rd-rtl]"); p.wait_for_timeout(500)
        ok(f"{layout}: right to left keeps the place", near(a, middle(p)), (a, middle(p)))
    press(p, "ArrowRight")
    ok("width: the next page starts at its top", p.evaluate("document.getElementById('image-container').scrollTop") == 0)
    p = new(1200, 800, "strip")
    open_(p, "/g/3/5/")
    p.evaluate(scroll, 2400 * 900 / 800); p.wait_for_timeout(60)
    a = middle(p)
    press(p, "t")
    ok("strip: a redraw right after scrolling keeps the place", near(a, middle(p)) and at(p) == ("6", "/g/3/6/"), (a, middle(p), at(p)))

    p = new(390, 750, init="delete Array.prototype.at")
    open_(p, "/g/4/2/")
    ok("works without Array.at (older TVs)", p.query_selector("#image-container img[src]") is not None)

    p = new(1600, 900)
    open_(p, "/g/4/2/")
    p.click("[data-rd-menu]"); press(p, "Escape")
    ok("Escape closes the layout menu", p.is_hidden("#rd-menu") and at(p)[1] == "/g/4/2/")
    press(p, "f")
    p.evaluate("showLock('', false)"); p.wait_for_timeout(400)
    ok("locking ends fullscreen", p.evaluate("!document.fullscreenElement"))

    active = "(document.activeElement.id || document.activeElement.className || document.activeElement.tagName) + (document.activeElement.hasAttribute('data-rd-menu') ? ' menu button' : '')"
    t = new(1920, 1080)
    open_(t, "/g/4/?tv=1")
    t.evaluate("navigate('/g/4/2/')"); t.wait_for_timeout(600)
    t.focus("[data-rd-menu]"); press(t, "Enter", "ArrowDown")
    ok("TV: down goes into the layout menu", t.evaluate("!!document.activeElement.closest('#rd-menu')"), t.evaluate(active))
    press(t, "Escape")
    ok("TV: Back closes the menu only", t.is_hidden("#rd-menu") and at(t)[1] == "/g/4/2/" and "menu button" in t.evaluate(active), t.evaluate(active))
    t.evaluate("navigate('/g/3/')"); t.wait_for_timeout(600)
    t.evaluate("navigate('/g/3/5/')"); t.wait_for_timeout(600)
    ok("TV: tall pages are a strip", t.query_selector(".rd-strip") is not None)
    press(t, "ArrowDown", "Escape")
    ok("TV strip: first Back reaches the bar", t.evaluate("location.pathname").startswith("/g/3/5") and "menu button" in t.evaluate(active), t.evaluate(active))
    press(t, "ArrowDown")
    ok("TV strip: down returns to the pages", t.evaluate(active) == "image-container", t.evaluate(active))
    press(t, "Escape", "Escape")
    ok("TV strip: second Back leaves", t.evaluate("location.pathname") == "/g/3/", t.evaluate("location.pathname"))

    # An answer that comes after the reader was left must not leave its keys behind.
    p = new(1200, 800)
    held = []
    open_(p, "/")
    p.route("**/api/galleries/4", lambda r: held.append(r))
    p.evaluate("navigate('/g/4/3/')"); p.wait_for_timeout(200)
    p.evaluate("navigate('/favorites/')"); p.wait_for_timeout(300)
    for r in held:
        answer(r)
    p.wait_for_timeout(300)
    press(p, "ArrowRight")
    ok("a late answer leaves nothing behind", p.evaluate("location.pathname") == "/favorites/", p.evaluate("location.pathname"))


if __name__ == "__main__":
    with sync_playwright() as pw:
        chromium = pw.chromium.launch()
        try:
            main(chromium)
        finally:
            chromium.close()
    print("FAILED: " + "; ".join(failed) if failed else "ALL OK")
    sys.exit(bool(failed))
