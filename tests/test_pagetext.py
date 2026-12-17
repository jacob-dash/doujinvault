"""pagetext: the detector's input and output, reading order and replies (no model needed). Run: python -m unittest discover -s tests"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
import pagetext  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402


class ParseTranslation(unittest.TestCase):
    def test_pads_and_strips_numbers(self):
        src, lines = pagetext.parse_translation('{"source_language": "Japanese", "lines": ["1. It is too late"]}', 2)
        self.assertEqual((src, lines), ("Japanese", ["It is too late", ""]))

    def test_garbage(self):
        self.assertEqual(pagetext.parse_translation("no", 1), ("", [""]))


class Detector(unittest.TestCase):
    def test_input_is_the_page_scaled_into_the_top_left(self):
        im = Image.new("RGB", (500, 1000), (255, 255, 255))
        arr, scale = pagetext.detector_input(im)
        self.assertEqual((arr.shape, scale), ((1, 3, 1024, 1024), 1.024))
        self.assertEqual((arr[0, 0, 10, 10], arr[0, 0, 10, 600]), (1.0, 0.0))     # page, then padding

    def test_boxes_back_on_the_page_without_repeats(self):
        import numpy as np
        rows = np.array([[[100, 100, 40, 80, 0.9, 0.1, 0.95],      # a block
                          [102, 101, 40, 80, 0.8, 0.1, 0.90],      # the same block again
                          [110, 100, 10, 20, 0.9, 0.9, 0.10],      # a piece inside it
                          [400, 300, 60, 60, 0.9, 0.95, 0.1],      # another block
                          [600, 600, 50, 50, 0.3, 0.5, 0.5]]],     # not confident
                        dtype=np.float32)
        boxes = pagetext.detector_boxes(rows, 0.5, (2000, 2000))
        self.assertEqual(boxes, [[160.0, 120.0, 240.0, 280.0], [740.0, 540.0, 860.0, 660.0]])


class ReadingOrder(unittest.TestCase):
    def test_rows_from_the_top_right_to_left(self):
        a, b, c = [800, 100, 900, 300], [100, 120, 200, 260], [500, 600, 560, 700]
        self.assertEqual(pagetext.reading_order([c, b, a]), [a, b, c])


class CleanRead(unittest.TestCase):
    def test_none_and_marks_are_nothing(self):
        for reply in ("NONE", "None.", "", "  7 ", "……"):
            self.assertEqual(pagetext.clean_read(reply), "", reply)

    def test_loops_cut_to_three(self):
        self.assertEqual(pagetext.clean_read("しゅる… " * 40), "しゅる… しゅる… しゅる…")

    def test_lines_joined(self):
        self.assertEqual(pagetext.clean_read('"没错\n♪"'), "没错 ♪")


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
