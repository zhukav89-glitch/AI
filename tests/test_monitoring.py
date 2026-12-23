import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

from monitoring import JobRegistry  # noqa: E402
from orchestrator import Orchestrator  # noqa: E402
from settings import Settings  # noqa: E402
from text_extractor import ExtractedDoc, PageText  # noqa: E402
try:
    import pymupdf
except ImportError:
    pymupdf = None


class JobRegistryTests(unittest.TestCase):
    def test_log_progress_documents_and_owner_isolation(self):
        registry = JobRegistry()
        job_id = registry.create("alice")
        self.assertIsNone(registry.snapshot(job_id, "bob"))
        registry.start(job_id)
        registry.set_documents(job_id, [{"name": "a.pdf", "size": 10, "kind": "PDF"}])
        registry.emit(job_id, {"type": "progress", "percent": 25, "stage": "OCR",
                               "message": "Страница 1"})
        registry.emit(job_id, {"type": "progress", "percent": 10, "stage": "Не назад"})
        registry.emit(job_id, {"type": "log", "level": "warning", "stage": "OCR",
                               "message": "Проверка скана"})
        registry.emit(job_id, {"type": "document", "index": 0, "status": "processing",
                               "pages_done": 1, "pages_total": 5})
        snap = registry.snapshot(job_id, "alice")
        self.assertEqual(snap["status"], "running")
        self.assertEqual(snap["percent"], 25)
        self.assertEqual(snap["documents"][0]["pages_done"], 1)
        self.assertEqual(snap["logs"][0]["message"], "Проверка скана")
        self.assertEqual(snap["logs"][0]["level"], "warning")
        registry.finish(job_id, {"success": True, "report_markdown": "ok"})
        done = registry.snapshot(job_id, "alice")
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["percent"], 100.0)
        self.assertEqual(done["result"]["report_markdown"], "ok")
        registry.emit(job_id, {"type": "log", "message": "После завершения игнорируется"})
        self.assertEqual(len(registry.snapshot(job_id, "alice")["logs"]), 1)

    def test_failure_is_visible_to_owner(self):
        registry = JobRegistry()
        job_id = registry.create("alice")
        registry.start(job_id)
        registry.fail(job_id, "Тестовая ошибка")
        snap = registry.snapshot(job_id, "alice")
        self.assertEqual(snap["status"], "error")
        self.assertEqual(snap["error"], "Тестовая ошибка")
        self.assertEqual(snap["logs"][-1]["level"], "error")
        self.assertNotIn("result", snap)


class OrchestratorProgressTests(unittest.TestCase):
    @unittest.skipIf(pymupdf is None, "PyMuPDF не установлен")
    def test_pdf_text_layer_emits_page_progress(self):
        from text_extractor import TextExtractor
        pdf = pymupdf.open()
        page = pdf.new_page()
        page.insert_text((72, 72), "Complete blood count: white blood cells 7.1, hemoglobin 149.", fontsize=14)
        data = pdf.tobytes()
        pdf.close()
        events = []
        doc = TextExtractor(Settings(storage_dir="unused")).extract(
            "synthetic.pdf", data, progress=events.append)
        self.assertEqual(doc.pages[0].source, "text_layer")
        activities = [e for e in events if e.get("type") == "activity"]
        self.assertTrue(any(e.get("done") == 1 and e.get("total") == 1 for e in activities))
        logs = [e for e in events if e.get("type") == "log"]
        self.assertTrue(any("PDF, страниц" in e.get("message", "") for e in logs))
        self.assertTrue(any("готово — страниц 1" in e.get("message", "") for e in logs))

    def test_process_emits_live_documents_progress_and_logs(self):
        settings = Settings(storage_dir="unused")
        saved = [{"name": "scan.pdf", "data": b"fake", "size": 4, "sha256": "test"}]
        doc = ExtractedDoc("scan.pdf", [PageText(
            1, "Общий анализ крови\nЛейкоциты 7,1 4:10\nГемоглобин 149 130:160", "ocr", 90.0
        )])
        orch = Orchestrator(settings)
        events = []

        def fake_extract(name, data, progress=None):
            progress({"type": "log", "level": "info", "stage": "OCR TESSERACT",
                      "message": "scan.pdf: стр. 1/1 — распознано"})
            progress({"type": "activity", "stage": "OCR Tesseract", "done": 0, "total": 1,
                      "message": "scan.pdf: стр. 1/1 — OCR Tesseract"})
            progress({"type": "activity", "stage": "OCR Tesseract", "done": 1, "total": 1,
                      "message": "scan.pdf: стр. 1/1 — первичный OCR завершён"})
            return doc

        orch._save_files = lambda files: saved
        orch.extractor.extract = fake_extract
        result = orch.process(saved, surgery_date_str="2026-12-22",
                              progress=events.append)
        self.assertTrue(result["success"])
        kinds = [event["type"] for event in events]
        self.assertIn("documents", kinds)
        # Extractor activity преобразуется оркестратором в document + progress.
        doc_events = [e for e in events if e["type"] == "document" and "pages_total" in e]
        self.assertTrue(any(e.get("status") == "processing" and e.get("pages_total") == 1
                            for e in doc_events))
        self.assertTrue(any(e.get("findings", 0) >= 2 for e in events
                            if e["type"] == "document"))
        self.assertTrue(any(e.get("status") == "done" for e in events
                            if e["type"] == "document"))
        progress = [e for e in events if e["type"] == "progress"]
        self.assertTrue(progress)
        self.assertEqual(progress[0]["percent"], 1)
        self.assertGreaterEqual(progress[-1]["percent"], 99)
        log_stages = [e["stage"] for e in events if e["type"] == "log"]
        self.assertIn("OCR TESSERACT", log_stages)
        self.assertIn("ОТЧЕТ ГОТОВ", log_stages)

    def test_broken_progress_callback_does_not_break_analysis(self):
        settings = Settings(storage_dir="unused")
        saved = [{"name": "simple.txt", "data": b"abcd", "size": 4, "sha256": "test"}]
        doc = ExtractedDoc("simple.txt", [PageText(1, "Осмотр терапевта", "text_layer")])
        orch = Orchestrator(settings)
        orch._save_files = lambda files: saved
        orch.extractor.extract = lambda name, data, progress=None: doc

        def broken(event):
            raise RuntimeError("monitor down")

        result = orch.process(saved, surgery_date_str="2026-12-22", progress=broken)
        self.assertTrue(result["success"])


if __name__ == "__main__":
    unittest.main()
