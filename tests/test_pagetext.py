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


class PublicModelRequest(unittest.TestCase):
    def test_chat_identifies_the_app_to_the_public_gateway(self):
        import io
        from unittest import mock
        answer = b'{"choices":[{"message":{"content":"OK"}}]}'
        with mock.patch.object(pagetext.urllib.request, "urlopen", return_value=io.BytesIO(answer)) as call:
            self.assertEqual(pagetext._chat("https://models.example", "test", 8), "OK")
        request = call.call_args.args[0]
        self.assertEqual(request.get_header("User-agent"), "DoujinVault/1.0")


class SharedServer(unittest.TestCase):
    """ocr/server.json points the vault at a model another local program serves (Nova's), so two copies
    never fight over one graphics card; its key file is read again for every call (it changes per start)."""

    def test_server_json_gives_the_url_and_the_key_header(self):
        import json
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "key.txt").write_text("first\n", encoding="utf-8")
            (root / "server.json").write_text(json.dumps(
                {"url": "http://127.0.0.1:9/api/local-model/qwen4/", "key_file": str(root / "key.txt")}), encoding="utf-8")
            saved = os.environ.pop("VAULT_OCR_URL", None)
            try:
                llm = pagetext.LlamaServer(root)
            finally:
                if saved is not None:
                    os.environ["VAULT_OCR_URL"] = saved
            self.assertEqual(llm.ensure(), "http://127.0.0.1:9/api/local-model/qwen4")
            self.assertEqual(llm.headers(), {"X-Nova-Token": "first"})
            (root / "key.txt").write_text("second", encoding="utf-8")
            self.assertEqual(llm.headers(), {"X-Nova-Token": "second"})
            self.assertEqual(llm.describe(), "external server")

    def test_server_json_may_name_the_key_header_and_the_model(self):
        # Sphere MCP serves several PCs' models: the vault names one and sends that service's key.
        import json
        import os
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "key.txt").write_text("k1", encoding="utf-8")
            (root / "server.json").write_text(json.dumps(
                {"url": "http://127.0.0.1:9", "key_file": str(root / "key.txt"),
                 "key_header": "X-Sphere-Local-Key", "model": "omen/qwen3-vl-8b"}), encoding="utf-8")
            saved = os.environ.pop("VAULT_OCR_URL", None)
            try:
                llm = pagetext.LlamaServer(root)
            finally:
                if saved is not None:
                    os.environ["VAULT_OCR_URL"] = saved
            self.assertEqual(llm.headers(), {"X-Sphere-Local-Key": "k1"})
            sent = []

            class Reply:
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def read(self):
                    return b'{"choices": [{"message": {"content": "NONE"}}]}'

            def fake_open(req, timeout):
                sent.append(json.loads(req.data))
                return Reply()

            with mock.patch("urllib.request.urlopen", fake_open):
                pagetext.read_page(Image.new("RGB", (100, 100), "white"), llm.ensure(), lambda im: [[5, 5, 50, 50]],
                                   headers=llm.headers(), model=llm.model)
            self.assertEqual(sent[0]["model"], "omen/qwen3-vl-8b")

    def test_no_server_json_means_no_extra_headers(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(pagetext.LlamaServer(d).headers(), {})

    def test_read_page_sends_the_headers(self):
        sent = []

        class Reply:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"choices": [{"message": {"content": "NONE"}}]}'

        def fake_open(req, timeout):
            sent.append(dict(req.header_items()))
            return Reply()

        from unittest import mock
        page = Image.new("RGB", (200, 200), "white")
        with mock.patch("urllib.request.urlopen", fake_open):
            pagetext.read_page(page, "http://x", lambda im: [[10, 10, 90, 90]], headers={"X-Nova-Token": "k"})
        self.assertEqual(sent[0].get("X-nova-token"), "k")


class Failure(unittest.TestCase):
    """A shared OCR worker that is slow or away is not reported as a local model that could not start."""

    def http(self, code, message):
        import io
        import json
        import urllib.error
        body = io.BytesIO(json.dumps({"error": {"message": message}}).encode())
        return urllib.error.HTTPError("http://x", code, "x", {}, body)

    def test_worker_timeout(self):
        e = self.http(502, "The linked PC doujinvault-worker did not answer within 600 s.")
        self.assertEqual(pagetext.describe_failure(e, True)[0], "worker_timeout")
        self.assertEqual(pagetext.describe_failure(TimeoutError("timed out"), True)[0], "worker_timeout")

    def test_worker_offline(self):
        e = self.http(503, "No local model doujinvault-worker/qwen3-vl-4b")
        self.assertEqual(pagetext.describe_failure(e, True)[0], "worker_offline")

    def test_key_refused(self):
        self.assertEqual(pagetext.describe_failure(self.http(401, "A key is required"), True)[0], "worker_refused")

    def test_service_down(self):
        import urllib.error
        e = urllib.error.URLError(ConnectionRefusedError(10061, "refused"))
        self.assertEqual(pagetext.describe_failure(e, True)[0], "service_unreachable")

    def test_local_model(self):
        self.assertEqual(pagetext.describe_failure(RuntimeError("stopped while starting"), False)[0], "local_start")


class PageRetries(unittest.TestCase):
    """A page that keeps failing on a working server is tried a few times, put aside (still not done) and the
    queue moves on; a server that is down pauses the queue without blaming the page."""

    def test_page_put_aside_after_tries(self):
        r = pagetext.PageRetries()
        job = (900001, 14)
        self.assertEqual(r.failed(job, "worker_error")[0], "retry")
        self.assertEqual(r.failed(job, "worker_timeout")[0], "retry")
        self.assertEqual(r.failed(job, "worker_error")[0], "defer")
        self.assertTrue(r.skip(job))
        self.assertFalse(r.skip((900001, 15)))

    def test_server_down_does_not_count_against_page(self):
        r = pagetext.PageRetries()
        job = (1, 1)
        for _ in range(5):
            action, pause = r.failed(job, "worker_offline")
            self.assertEqual(action, "wait")
            self.assertGreaterEqual(pause, 300)
        self.assertFalse(r.skip(job))
        self.assertEqual(r.failed(job, "worker_error")[0], "retry")

    def test_success_resets(self):
        r = pagetext.PageRetries()
        r.failed((1, 1), "worker_error"); r.failed((1, 1), "worker_error")
        r.done((1, 1))
        self.assertEqual(r.failed((1, 1), "worker_error")[0], "retry")

    def test_many_pages_failing_pauses_long(self):
        r = pagetext.PageRetries()
        for page in (1, 2, 3):
            for _ in range(pagetext.PAGE_TRIES):
                action, pause = r.failed((1, page), "worker_error")
        self.assertEqual(action, "defer")
        self.assertGreaterEqual(pause, 1800)            # three pages in a row: the worker, not the pages
        r.done((1, 4))
        for _ in range(pagetext.PAGE_TRIES):
            action, pause = r.failed((1, 5), "worker_error")
        self.assertEqual((action, pause), ("defer", 0))

    def test_later_pass(self):
        r = pagetext.PageRetries()
        for _ in range(pagetext.PAGE_TRIES):
            r.failed((1, 1), "worker_error")
        self.assertEqual(r.deferred(), 1)
        r.new_pass()
        self.assertFalse(r.skip((1, 1)))
        self.assertEqual(r.deferred(), 0)

    def test_failure_detail(self):
        import io
        import json
        import urllib.error
        body = io.BytesIO(json.dumps({"error": {"message": "the model on omen failed: timed out"}}).encode())
        e = urllib.error.HTTPError("http://x", 502, "x", {}, body)
        e.elapsed, e.call = 80.4, "translating 12 blocks"
        self.assertEqual(pagetext.describe_failure(e, True)[0], "worker_error")
        d = pagetext.failure_detail(e)      # the body was already read once: the message is kept
        self.assertEqual((d["status"], d["elapsed"], d["call"]), (502, 80.4, "translating 12 blocks"))
        self.assertEqual(d["message"], "the model on omen failed: timed out")


if __name__ == "__main__":
    unittest.main()
