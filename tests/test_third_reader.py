# -*- coding: utf-8 -*-
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

import ocr_judge  # noqa: E402
import paddle_reader  # noqa: E402
import text_extractor  # noqa: E402
import vlm_reader  # noqa: E402
from settings import Settings  # noqa: E402
from text_extractor import ExtractedDoc, PageText, TextExtractor  # noqa: E402


class _FakeLegacyPaddle:
    def ocr(self, image, cls=True):
        def box(x, y):
            return [[x, y], [x + 80, y], [x + 80, y + 20], [x, y + 20]]
        return [[
            [box(120, 40), ("4,5 ммоль/л", 0.99)],
            [box(10, 40), ("Калий", 0.98)],
            [box(10, 100), ("Глюкоза 5,1", 0.97)],
        ]]


class _FakeModernPaddle:
    def predict(self, image):
        return [{
            "rec_texts": ["Калий 4,5 ммоль/л", "Глюкоза 5,1"],
            "rec_boxes": [[10, 10, 200, 30], [10, 60, 200, 80]],
        }]


STUB_PADDLEOCR = "\n".join([
    "class PaddleOCR:",
    "    def __init__(self, **kwargs):",
    "        print('noise from paddle init')",
    "    def predict(self, image):",
    "        return [{'rec_texts': ['Калий 4,5 ммоль/л 3,5-5,1', 'Натрий 140 ммоль/л 136-145'],",
    "                 'rec_boxes': [[10, 10, 200, 30], [10, 60, 200, 80]]}]",
    "",
])


class PaddleReaderTests(unittest.TestCase):
    def tearDown(self):
        paddle_reader._engine = None

    def test_legacy_paddle_result_is_grouped_in_rows(self):
        paddle_reader._engine = _FakeLegacyPaddle()
        text = paddle_reader.read_page("page.png")
        self.assertEqual(text, "Калий 4,5 ммоль/л\nГлюкоза 5,1")

    def test_modern_paddle_result_is_supported(self):
        paddle_reader._engine = _FakeModernPaddle()
        text = paddle_reader.read_page("page.png")
        self.assertEqual(text, "Калий 4,5 ммоль/л\nГлюкоза 5,1")

    def test_engine_disables_mkldnn_for_paddlepaddle3(self):
        captured = {}

        class FakePaddleOCR:
            def __init__(self, **kwargs):
                if "show_log" in kwargs:
                    raise ValueError("Unknown argument: show_log")
                captured.update(kwargs)

        paddle_reader._engine = None
        fake_module = types.SimpleNamespace(PaddleOCR=FakePaddleOCR)
        with mock.patch.dict(sys.modules, {"paddleocr": fake_module}):
            engine = paddle_reader._get_engine()
        self.assertIsInstance(engine, FakePaddleOCR)
        self.assertIs(captured.get("enable_mkldnn"), False)
        self.assertEqual(captured.get("cpu_threads"), 1)
        self.assertEqual(captured.get("text_detection_model_name"), "PP-OCRv5_mobile_det")
        self.assertFalse(captured.get("use_textline_orientation"))

    def test_engine_texts_accept_paddle_and_vlm_without_touching_tesseract(self):
        ex = TextExtractor(Settings(storage_dir=tempfile.mkdtemp()))
        doc = ExtractedDoc("scan.pdf", [PageText(1, "TESSERACT", "ocr", 80.0,
                                                 alt_text="ALT", table_text="TABLE")])
        changed = ex._record_engine_texts(
            doc, 0, rapid_text="RAPID", ocr_text="OCRMYPDF",
            paddle_text="PADDLE", vlm_text="VLM")
        self.assertTrue(changed)
        page = doc.pages[0]
        self.assertEqual((page.text, page.alt_text, page.table_text),
                         ("TESSERACT", "ALT", "TABLE"))
        self.assertEqual(page.engine_texts, {
            "rapidocr": ["RAPID"], "ocrmypdf": ["OCRMYPDF"],
            "paddleocr": ["PADDLE"], "vlm": ["VLM"],
        })


class ThirdReaderJudgeTests(unittest.TestCase):
    def test_paddle_candidates_are_limited_to_unresolved_pages(self):
        doc = ExtractedDoc("scan.pdf", [
            PageText(1, "Калий 3,8 ммоль/л", "ocr", 85.0),
            PageText(2, "Натрий 140 ммоль/л 136-145", "ocr", 90.0,
                     engine_texts={"rapidocr": ["Натрий 140 ммоль/л 136-145"]}),
        ])
        findings = [types.SimpleNamespace(source_kind="ocr", source_page=1),
                    types.SimpleNamespace(source_kind="ocr", source_page=2)]
        part = types.SimpleNamespace(findings=findings)
        candidates = ocr_judge.paddle_candidate_pages(
            {"scan.pdf": [part]}, {"scan.pdf": doc})
        self.assertEqual(candidates, {"scan.pdf": [1]})

    def test_paddle_page_budget_prefers_fewest_unresolved_items(self):
        doc = ExtractedDoc("scan.pdf", [
            PageText(1, "МНО 0,94\nАЧТВ 24,56\nФибриноген 2", "ocr", 85.0),
            PageText(2, "Калий 3,8 ммоль/л", "ocr", 85.0),
        ])
        findings = [types.SimpleNamespace(source_kind="ocr", source_page=1),
                    types.SimpleNamespace(source_kind="ocr", source_page=2)]
        part = types.SimpleNamespace(findings=findings)
        candidates = ocr_judge.paddle_candidate_pages(
            {"scan.pdf": [part]}, {"scan.pdf": doc}, max_pages=1)
        self.assertEqual(candidates, {"scan.pdf": [2]})

    def test_two_independent_readers_confirm_when_third_is_invalid(self):
        verdict = ocr_judge.judge_page({
            "tesseract": ["Калий 42 ммоль/л 3,5-5,1"],
            "rapidocr": ["Калий 4,5 ммоль/л 3,5-5,1"],
            "paddleocr": ["Калий 4.5 ммоль/л 3.5-5.1"],
        })["калий"]
        self.assertEqual(verdict.status, ocr_judge.OK, verdict.reasons)
        self.assertEqual(verdict.values["paddleocr"], "4.5")

    def test_paddleocr_is_full_independent_voter(self):
        verdict = ocr_judge.judge_page({
            "rapidocr": ["Калий 4,5 ммоль/л 3,5-5,1"],
            "paddleocr": ["Калий 4.5 ммоль/л 3.5-5.1"],
        })["калий"]
        self.assertEqual(verdict.status, ocr_judge.OK, verdict.reasons)

    def test_vlm_alone_never_confirms(self):
        verdict = ocr_judge.judge_page({
            "tesseract": ["Калий не прочитано"],
            "vlm": ["Калий 4,5 ммоль/л 3,5-5,1"],
        })["калий"]
        self.assertEqual(verdict.status, ocr_judge.CHECK, verdict.reasons)
        self.assertTrue(any("только VLM" in reason for reason in verdict.reasons))

    def test_vlm_disagreement_downgrades_two_agreeing_ocr(self):
        verdict = ocr_judge.judge_page({
            "tesseract": ["Калий 4,5 ммоль/л 3,5-5,1"],
            "rapidocr": ["Калий 4,5 ммоль/л 3,5-5,1"],
            "vlm": ["Калий 4,8 ммоль/л 3,5-5,1"],
        })["калий"]
        self.assertEqual(verdict.status, ocr_judge.CHECK)
        self.assertTrue(any("vlm" in reason for reason in verdict.reasons), verdict.reasons)

    def test_vlm_agreement_does_not_block_confirmation(self):
        verdict = ocr_judge.judge_page({
            "tesseract": ["Калий 4,5 ммоль/л 3,5-5,1"],
            "rapidocr": ["Калий 4,5 ммоль/л 3,5-5,1"],
            "vlm": ["Калий 4.5 ммоль/л 3,5-5,1"],
        })["калий"]
        self.assertEqual(verdict.status, ocr_judge.OK, verdict.reasons)
        report = ocr_judge.report_section([verdict])
        self.assertIn("PaddleOCR", report)
        self.assertIn("VLM", report)


class ExtractorThirdReaderTests(unittest.TestCase):
    @unittest.skipIf(text_extractor.pymupdf is None, "PyMuPDF не установлен")
    def test_external_python313_worker_is_used_for_paddleocr(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "stub"
            (stub / "paddleocr").mkdir(parents=True)
            (stub / "paddleocr" / "__init__.py").write_text(STUB_PADDLEOCR, encoding="utf-8")
            pdf = text_extractor.pymupdf.open()
            pdf.new_page()
            ex = TextExtractor(Settings(storage_dir=tmp, ocr_cache_dir=str(Path(tmp) / "cache")))
            ex._paddleocr_python = lambda: sys.executable
            ex._paddleocr_inprocess_ok = False
            env = os.environ.copy()
            env["PYTHONPATH"] = str(stub) + os.pathsep + env.get("PYTHONPATH", "")
            try:
                with mock.patch.dict(os.environ, {"PYTHONPATH": env["PYTHONPATH"]}, clear=False):
                    results = ex._paddleocr_candidates(pdf, [0])
            finally:
                ex.close()
                pdf.close()
        self.assertEqual(results[0], "Калий 4,5 ммоль/л 3,5-5,1\nНатрий 140 ммоль/л 136-145")
        self.assertEqual(ex.stats["paddleocr_worker_starts"], 1)
        self.assertEqual(ex.stats["paddleocr_worker_pages"], 1)

    @unittest.skipIf(text_extractor.pymupdf is None, "PyMuPDF не установлен")
    def test_pdf_extraction_records_paddle_and_vlm_without_changing_tesseract(self):
        pdf = text_extractor.pymupdf.open()
        pdf.new_page()
        pdf.new_page()
        good = ("Общий анализ крови гемоглобин лейкоциты эритроциты тромбоциты СОЭ " * 3)
        doc = ExtractedDoc("scan.pdf", [
            PageText(1, good, "ocr", 92.0), PageText(2, good, "ocr", 92.0),
        ])
        ex = TextExtractor(Settings(storage_dir=tempfile.mkdtemp()))
        with mock.patch.object(TextExtractor, "_rapidocr_fallback_enabled", return_value=False), \
                mock.patch.object(TextExtractor, "_paddleocr_reader_enabled", return_value=True), \
                mock.patch.object(TextExtractor, "_vlm_reader_enabled", return_value=True), \
                mock.patch.object(paddle_reader, "read_page", return_value="Paddle: Калий 4,5"), \
                mock.patch.object(vlm_reader, "read_page", return_value="VLM: Калий 4,5"):
            try:
                changed = ex._recheck_pdf_pages(doc, pdf, [0, 1])
            finally:
                ex.close()
                pdf.close()
        self.assertEqual(changed, 2)
        self.assertEqual(doc.pages[0].text, good)
        self.assertIsNone(doc.pages[0].alt_text)
        self.assertEqual(doc.pages[0].engine_texts, {
            "paddleocr": ["Paddle: Калий 4,5"], "vlm": ["VLM: Калий 4,5"]})
        self.assertEqual(doc.pages[1].engine_texts["paddleocr"], ["Paddle: Калий 4,5"])
        self.assertEqual(ex.stats["paddleocr_pages"], 2)
        self.assertEqual(ex.stats["vlm_pages"], 2)
        self.assertGreater(ex.stats["paddleocr_seconds"], 0)


class VlmReaderTests(unittest.TestCase):
    def test_only_loopback_endpoint_is_allowed(self):
        self.assertEqual(
            vlm_reader._validate_local_url("http://127.0.0.1:11434/v1/chat/completions"),
            "http://127.0.0.1:11434/v1/chat/completions")
        with self.assertRaises(vlm_reader.VLMConfigurationError):
            vlm_reader._validate_local_url("https://api.example.com/v1/chat/completions")
        with self.assertRaises(vlm_reader.VLMConfigurationError):
            vlm_reader._validate_local_url("http://user:pass@localhost/v1/chat/completions")

    def test_local_vlm_request_and_fenced_response(self):
        captured = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                size = int(self.headers.get("Content-Length", "0"))
                captured["body"] = json.loads(self.rfile.read(size).decode("utf-8"))
                payload = json.dumps({"choices": [{"message": {
                    "content": "```text\nКалий 4,5 ммоль/л 3,5-5,1\n```"}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, fmt, *args):
                return

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        url = "http://127.0.0.1:%d/v1/chat/completions" % httpd.server_address[1]
        with mock.patch.dict(os.environ, {
            "PREOP_VLM_URL": url, "PREOP_VLM_MODEL": "local-vlm",
            "PREOP_VLM_TIMEOUT": "10",
        }):
            text = vlm_reader.read_page(b"fake-png-bytes")
        self.assertEqual(text, "Калий 4,5 ммоль/л 3,5-5,1")
        content = captured["body"]["messages"][1]["content"]
        self.assertTrue(any(part.get("type") == "image_url" for part in content))
        self.assertTrue(content[-1]["image_url"]["url"].startswith("data:image/png;base64,"))


if __name__ == "__main__":
    unittest.main()
