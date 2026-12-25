"""The reader's layout rules (server/web/reader.js), run in Node. Skipped where Node is not installed."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

JS = Path(__file__).resolve().parent.parent / "server" / "web" / "reader.js"
STUBS = "const localStorage={getItem:()=>null}, addEventListener=()=>{};\n"
TALL, WIDE, WEBTOON = {"w": 1000, "h": 1414}, {"w": 2000, "h": 1414}, {"w": 800, "h": 4000}


@unittest.skipUnless(shutil.which("node"), "needs Node")
class ReaderLayout(unittest.TestCase):
    def js(self, expr):
        code = STUBS + JS.read_text("utf-8") + f"\nconsole.log(JSON.stringify({expr}));"
        out = subprocess.run(["node", "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def auto(self, pages, w, h, touch=False, tv=False):
        return self.js(f"rdAuto({json.dumps(pages)}, {json.dumps(dict(w=w, h=h, touch=touch, tv=tv))})")

    def test_layout_follows_the_screen(self):
        book = [TALL] * 20
        self.assertEqual(self.auto(book, 1920, 950), "spread")
        self.assertEqual(self.auto(book, 900, 950), "page")                     # half a monitor
        self.assertEqual(self.auto(book, 390, 700, touch=True), "page")         # phone
        self.assertEqual(self.auto(book, 844, 346, touch=True), "width")        # phone on its side
        self.assertEqual(self.auto(book, 820, 1090, touch=True), "page")        # tablet
        self.assertEqual(self.auto(book, 1366, 934, touch=True), "spread")      # large tablet on its side
        self.assertEqual(self.auto(book, 1280, 630, tv=True), "page")

    def test_layout_follows_the_pages(self):
        self.assertEqual(self.auto([WEBTOON] * 5, 1920, 950), "strip")
        self.assertEqual(self.auto([WIDE] * 5, 1920, 950), "page")
        self.assertEqual(self.auto([TALL] * 2, 1920, 950), "page")
        self.assertEqual(self.auto([{"w": None, "h": None}] * 5, 390, 700, touch=True), "page")

    def test_spreads_keep_the_cover_and_wide_pages_alone(self):
        self.assertEqual(self.js(f"rdSpreads({json.dumps([TALL] * 6)})"), [[0], [1, 2], [3, 4], [5]])
        self.assertEqual(self.js(f"rdSpreads({json.dumps([TALL, TALL, WIDE, TALL, TALL])})"), [[0], [1], [2], [3, 4]])
        self.assertEqual(self.js("rdSpreads([])"), [])


if __name__ == "__main__":
    unittest.main()
