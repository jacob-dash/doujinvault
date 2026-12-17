"""pagetext: reply parsing and box fitting (no model needed). Run: python -m unittest discover -s tests"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
import pagetext  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402


class ParseOcr(unittest.TestCase):
    def test_list_with_fence_and_scale(self):
        reply = '```json\n[{"bbox_2d": [100, 200, 300, 400], "text": "もう遅いよ"}]\n```'
        self.assertEqual(pagetext.parse_ocr(reply), [{"box": [0.1, 0.2, 0.3, 0.4], "original": "もう遅いよ"}])

    def test_cut_off_reply_keeps_complete_items(self):
        reply = '[{"bbox_2d": [0, 0, 500, 500], "text": "a"}, {"bbox_2d": [600, 600, 9'
        self.assertEqual(len(pagetext.parse_ocr(reply)), 1)

    def test_drops_repeats_empty_text_and_bad_boxes(self):
        reply = ('[{"bbox_2d": [0, 0, 100, 100], "text": "x"}, {"bbox_2d": [0, 0, 100, 100], "text": "x"},'
                 '{"bbox_2d": [0, 0, 100, 100], "text": ""}, {"bbox_2d": [5, 5, 5, 5], "text": "y"},'
                 '{"bbox_2d": "nope", "text": "z"}]')
        self.assertEqual([b["original"] for b in pagetext.parse_ocr(reply)], ["x"])

    def test_object_wrapping_a_list_and_swapped_corners(self):
        reply = '{"items": [{"bbox": [300, 400, 100, 200], "text_content": "t"}]}'
        self.assertEqual(pagetext.parse_ocr(reply)[0]["box"], [0.1, 0.2, 0.3, 0.4])

    def test_not_json(self):
        self.assertEqual(pagetext.parse_ocr("I see a comic page."), [])


class ParseTranslation(unittest.TestCase):
    def test_pads_and_strips_numbers(self):
        src, lines = pagetext.parse_translation('{"source_language": "Japanese", "lines": ["1. It is too late"]}', 2)
        self.assertEqual((src, lines), ("Japanese", ["It is too late", ""]))

    def test_garbage(self):
        self.assertEqual(pagetext.parse_translation("no", 1), ("", [""]))


class SnapBox(unittest.TestCase):
    def test_loose_box_fits_the_text(self):
        im = Image.new("L", (400, 400), 255)
        ImageDraw.Draw(im).rectangle((150, 100, 190, 260), fill=0)     # the "text"
        x0, y0, x1, y1 = pagetext.snap_box(im, [120, 80, 230, 300])
        self.assertTrue(abs(x0 - 146) <= 2 and abs(y0 - 96) <= 2 and abs(x1 - 195) <= 2 and abs(y1 - 265) <= 2,
                        (x0, y0, x1, y1))

    def test_short_box_grows_to_cut_text(self):
        im = Image.new("L", (400, 400), 255)
        d = ImageDraw.Draw(im)
        for y in range(100, 270, 10):       # a column of characters: thin strokes on the bubble's white
            d.rectangle((150, y, 190, y + 3), fill=0)
        box = pagetext.snap_box(im, [150, 100, 190, 230])      # the model's box missed the last characters
        self.assertGreaterEqual(box[3], 263)

    def test_does_not_follow_art_out_of_the_bubble(self):
        im = Image.new("L", (400, 400), 255)
        d = ImageDraw.Draw(im)
        for y in range(100, 200, 10):
            d.rectangle((150, y, 190, y + 3), fill=0)
        d.line((170, 195, 175, 399), fill=0, width=2)      # an art line running on from the text
        box = pagetext.snap_box(im, [148, 98, 192, 205])
        self.assertLessEqual(box[3], 210)

    def test_busy_area_keeps_the_model_box(self):
        im = Image.new("L", (400, 400), 128)        # grey art all around, black art strokes reaching far out
        d = ImageDraw.Draw(im)
        for i in range(0, 400, 12):
            d.line((i, 0, 400 - i, 400), fill=0, width=3)
        self.assertEqual(pagetext.snap_box(im, [150, 150, 200, 200]), [150, 150, 200, 200])


class BubbleBox(unittest.TestCase):
    def page(self):
        im = Image.new("L", (600, 600), 255)
        d = ImageDraw.Draw(im)
        for i in range(0, 600, 25):                         # busy art behind
            d.line((i, 0, 600 - i, 600), fill=0, width=3)
        d.ellipse((200, 150, 340, 450), fill=255, outline=0, width=3)
        for y in range(190, 410, 22):                       # a column of text in it
            d.rectangle((280, y, 305, y + 14), fill=0)
        return im

    def test_narrow_text_box_becomes_the_bubble(self):
        x0, y0, x1, y1 = pagetext.bubble_box(self.page(), [275, 185, 310, 415])
        self.assertTrue(abs(x0 - 200) <= 6 and abs(y0 - 150) <= 6 and abs(x1 - 340) <= 6 and abs(y1 - 450) <= 6,
                        (x0, y0, x1, y1))

    def test_loose_box_becomes_the_bubble(self):
        box = pagetext.bubble_box(self.page(), [180, 120, 360, 520])
        self.assertTrue(box and abs(box[3] - 450) <= 6, box)

    def test_text_on_the_art_has_no_bubble(self):
        im = Image.new("L", (600, 600), 255)
        d = ImageDraw.Draw(im)
        for y in range(190, 410, 22):
            d.rectangle((280, y, 305, y + 14), fill=0)
        self.assertIsNone(pagetext.bubble_box(im, [275, 185, 310, 415]))


class VerticalColumns(unittest.TestCase):
    """The model often boxes only the first (rightmost) column of vertical text; the box must take in the rest."""

    def page(self, left=None):
        im = Image.new("L", (600, 600), 255)
        d = ImageDraw.Draw(im)
        d.rectangle((60, 40, 560, 560), outline=0, width=4)        # a panel; its text sits on the white inside
        for x in (420, 380, 340):                                  # three columns, read right to left
            for y in range(100, 400 if x != 340 else 220, 30):     # the last one short
                d.rectangle((x, y, x + 24, y + 3), fill=0)
                d.rectangle((x + 10, y, x + 13, y + 24), fill=0)
        if left == "border":
            d.line((300, 40, 300, 560), fill=0, width=4)           # the panel's edge just past the text
        return im

    def fit(self, im, px):
        w, h = im.size
        return [v * (w if i % 2 == 0 else h) for i, v in enumerate(pagetext.fit_boxes(
            im, [{"box": [px[0] / w, px[1] / h, px[2] / w, px[3] / h]}])[0]["box"])]

    def test_box_on_the_first_column_takes_in_the_others(self):
        x0, y0, x1, y1 = self.fit(self.page(), [416, 96, 448, 404])
        self.assertTrue(330 <= x0 <= 342 and x1 <= 452 and y0 >= 90 and y1 <= 410, (x0, y0, x1, y1))

    def test_stops_at_the_panel_edge(self):
        x0 = self.fit(self.page("border"), [416, 96, 448, 404])[0]
        self.assertTrue(306 <= x0 <= 342, x0)

    def test_does_not_take_in_art(self):
        im = self.page()
        d = ImageDraw.Draw(im)
        for i in range(-200, 320, 8):                              # hatched art up to the last column
            d.line((max(64, i), 60, min(320, i + 200), 556), fill=0, width=3)
        x0 = self.fit(im, [416, 96, 448, 404])[0]
        self.assertTrue(310 <= x0 <= 342, x0)


class FindFiles(unittest.TestCase):
    def test_picks_named_model_and_matching_projector(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "llama").mkdir()
            (root / "models").mkdir()
            (root / "llama" / "llama-server.exe").write_bytes(b"")
            for n in ("Qwen3VL-4B-Instruct-Q4_K_M.gguf", "Qwen3VL-8B-Instruct-Q4_K_M.gguf",
                      "mmproj-Qwen3VL-4B-Instruct-F16.gguf", "mmproj-Qwen3VL-8B-Instruct-F16.gguf"):
                (root / "models" / n).write_bytes(b"")
            os.environ["VAULT_OCR_MODEL"] = "Qwen3VL-8B-Instruct-Q4_K_M.gguf"
            try:
                exe, model, proj = pagetext.find_files(root)
            finally:
                del os.environ["VAULT_OCR_MODEL"]
            self.assertEqual((model.name, proj.name), ("Qwen3VL-8B-Instruct-Q4_K_M.gguf",
                                                       "mmproj-Qwen3VL-8B-Instruct-F16.gguf"))


if __name__ == "__main__":
    unittest.main()
