import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

import text_extractor  # noqa: E402
from orchestrator import Orchestrator  # noqa: E402
from settings import Settings  # noqa: E402
from text_extractor import ExtractedDoc, PageText, TextExtractor  # noqa: E402

GOOD = ("Общий анализ крови\nГемоглобин 135 г/л\nЛейкоциты 6,0 x 10^9/л\n"
        "Тромбоциты 250 x 10^9/л\nСОЭ 5 мм/ч")
GOOD_OCR = GOOD + "\nПримечание: контрольный образец"
MISSING_VALUE = ("Общий анализ крови\nГемоглобин г/л\nЛейкоциты 6,0 x 10^9/л\n"
                 "Тромбоциты 250 x 10^9/л\nСОЭ 5 мм/ч")


class OcrCascadeTests(unittest.TestCase):
    def test_secondary_readings_keep_tesseract_and_add_both_engines(self):
        ex = TextExtractor(Settings())
        old = PageText(page=1, text="h/WW G EOD 123", source="ocr", confidence=12.0)
        doc = ExtractedDoc("scan.pdf", [old])
        changed = ex._apply_secondary_page(doc, 0, GOOD, GOOD_OCR)
        self.assertTrue(changed)
        page = doc.pages[0]
        self.assertEqual(page.source, "ocr")
        self.assertIsNone(page.confidence)
        self.assertIn("Общий анализ крови", page.text)
        self.assertTrue(page.alt_text and "Общий анализ крови" in page.alt_text)
        self.assertTrue(page.alt2_text and "h/WW" in page.alt2_text)
        self.assertEqual(doc.rechecked_pages, [1])
        self.assertEqual(doc.secondary_changed_pages, [1])

    def test_secondary_readings_do_not_replace_normal_primary_text(self):
        ex = TextExtractor(Settings())
        old = PageText(page=1, text="Общий анализ крови " * 8, source="ocr", confidence=44.0)
        doc = ExtractedDoc("scan.pdf", [old])
        self.assertTrue(ex._apply_secondary_page(doc, 0, GOOD, GOOD_OCR))
        page = doc.pages[0]
        self.assertEqual(page.text, old.text)
        self.assertEqual(page.confidence, 44.0)
        self.assertEqual({page.alt_text, page.alt2_text}, {GOOD, GOOD_OCR})

    def test_garbage_secondary_reading_is_ignored(self):
        ex = TextExtractor(Settings())
        old = PageText(page=1, text="h/WW G EOD 123", source="ocr", confidence=12.0)
        doc = ExtractedDoc("scan.pdf", [old])
        self.assertFalse(ex._apply_secondary_page(doc, 0, "EOD 123", "G 456"))
        self.assertEqual(doc.pages[0].text, old.text)
        self.assertEqual(doc.secondary_changed_pages, [])

    def test_tesseract_finishes_before_secondary_recheck(self):
        if not text_extractor.pymupdf:
            self.skipTest("PyMuPDF недоступен")
        pdf_bytes = text_extractor.pymupdf.open()
        pdf_bytes.new_page()
        data = pdf_bytes.tobytes()
        pdf_bytes.close()
        ex = TextExtractor(Settings())
        order = []
        poor = PageText(page=1, text="h/WW G EOD 123", source="ocr", confidence=10.0)

        def fake_tesseract(page_num, img_bytes):
            order.append("tesseract")
            return poor

        def fake_secondary(doc, pdf, indices):
            order.append(("secondary", list(indices)))
            return 0

        with mock.patch.object(TextExtractor, "_image_to_page", side_effect=fake_tesseract), \
                mock.patch.object(TextExtractor, "_recheck_pdf_pages", side_effect=fake_secondary):
            ex._from_pdf("scan.pdf", data)
        self.assertEqual(order[0], "tesseract")
        # Слабая страница после быстрого 180 dpi перечитывается в 216 dpi.
        self.assertEqual(order[:2], ["tesseract", "tesseract"])
        self.assertEqual(order[-1], ("secondary", [0]))
        self.assertEqual(order.count("tesseract"), 2)

    def test_deferred_secondary_skips_automatic_recheck(self):
        if not text_extractor.pymupdf:
            self.skipTest("PyMuPDF недоступен")
        pdf = text_extractor.pymupdf.open()
        pdf.new_page()
        data = pdf.tobytes()
        pdf.close()
        ex = TextExtractor(Settings(storage_dir="unused"))
        ex.defer_secondary = True
        pt = PageText(1, "Общий анализ крови " * 10, "ocr", 70.0)
        with mock.patch.object(TextExtractor, "_image_to_page", return_value=pt), \
                mock.patch.object(TextExtractor, "_recheck_pdf_pages") as recheck:
            doc = ex._from_pdf("scan.pdf", data)
        recheck.assert_not_called()
        self.assertEqual(len(doc.pages), 1)
        self.assertEqual(doc.pages[0].engine_texts, {})

    def test_recheck_is_not_repeated(self):
        ex = TextExtractor(Settings())
        doc = ExtractedDoc("scan.pdf", [PageText(1, GOOD, "ocr", 90.0)])
        doc.rechecked_pages.append(1)
        with mock.patch.object(TextExtractor, "_recheck_pdf_pages") as recheck:
            self.assertFalse(ex.recheck_pages(doc, b"%PDF-1.4 test", [1]))
            recheck.assert_not_called()

    def test_orchestrator_retries_only_missing_values(self):
        settings = Settings(storage_dir="unused")
        ed = ExtractedDoc("scan.pdf", [PageText(1, MISSING_VALUE, "ocr", 90.0)])
        saved = [{"name": "scan.pdf", "data": b"fake", "size": 4, "sha256": "test"}]
        orch = Orchestrator(settings)
        with mock.patch.object(orch, "_save_files", return_value=saved), \
                mock.patch.object(orch.extractor, "extract", return_value=ed):
            def repair(extracted_doc, data, pages, **kwargs):
                self.assertEqual(pages, [1])
                extracted_doc.pages[0].alt_text = GOOD
                extracted_doc.rechecked_pages.append(1)
                extracted_doc.secondary_changed_pages.append(1)
                return True

            with mock.patch.object(orch.extractor, "recheck_pages", side_effect=repair) as retry:
                result = orch.process(saved, surgery_date_str="2026-12-22")
                retry.assert_called_once()
        self.assertTrue(result["success"])
        self.assertIn("135", result["report_markdown"])
        self.assertTrue(any(log["stage"] == "ПЕРЕПРОВЕРЕНО OCR"
                            and "RapidOCR перепроверил" in log["detail"]
                            for log in result["audit_log"]))

    def test_orchestrator_sends_finding_page_only_to_second_voice(self):
        settings = Settings(storage_dir="unused")
        ed = ExtractedDoc("scan.pdf", [PageText(1, GOOD, "ocr", 90.0)])
        saved = [{"name": "scan.pdf", "data": b"fake", "size": 4, "sha256": "test"}]
        orch = Orchestrator(settings)
        with mock.patch.object(orch, "_save_files", return_value=saved), \
                mock.patch.object(orch.extractor, "extract", return_value=ed), \
                mock.patch.object(orch.extractor, "recheck_pages", return_value=False) as retry:
            result = orch.process(saved, surgery_date_str="2026-12-22")
            retry.assert_called_once()
            self.assertEqual(retry.call_args.args[2], [1])
            self.assertIs(retry.call_args.kwargs["allow_paddle"], False)
        self.assertIn("135", result["report_markdown"])

    def test_orchestrator_retries_classified_lab_page_without_findings(self):
        settings = Settings(storage_dir="unused")
        raw = ("Исследование системы гемостаза\n"
               "Наименование | Результат | Ед.изм. | Норма\n"
               "[| м№ю_ [6.82 |- [0.85:1,25 Пониж |\n")
        ed = ExtractedDoc("scan.pdf", [PageText(1, raw, "ocr", 88.0)])
        saved = [{"name": "scan.pdf", "data": b"fake", "size": 4, "sha256": "test"}]
        orch = Orchestrator(settings)
        # Убеждаемся, что это именно классифицированный лабораторный бланк,
        # который Tesseract оставил без числовых findings.
        docs = orch.parser.parse_many("scan.pdf", ed)
        self.assertTrue(docs)
        self.assertTrue(any(d.doc_type == "coag" and not d.findings for d in docs))
        with mock.patch.object(orch, "_save_files", return_value=saved), \
                mock.patch.object(orch.extractor, "extract", return_value=ed), \
                mock.patch.object(orch.extractor, "recheck_pages", return_value=False) as retry:
            orch.process(saved, surgery_date_str="2026-12-22")
        retry.assert_called_once()
        self.assertEqual(retry.call_args.args[2], [1])
        self.assertIs(retry.call_args.kwargs["allow_paddle"], False)

    def test_cached_document_is_not_enriched_with_new_paddle_pages(self):
        settings = Settings(storage_dir="unused")
        ed = ExtractedDoc("scan.pdf", [PageText(1, GOOD, "ocr", 90.0)])
        ed.cache_hit = True
        saved = [{"name": "scan.pdf", "data": b"fake", "size": 4, "sha256": "test"}]
        orch = Orchestrator(settings)
        with mock.patch.object(orch, "_save_files", return_value=saved), \
                mock.patch.object(orch.extractor, "extract", return_value=ed), \
                mock.patch.object(orch.extractor, "recheck_pages", return_value=False), \
                mock.patch("orchestrator.paddle_candidate_pages",
                           return_value={"scan.pdf": [1]}), \
                mock.patch.object(orch.extractor, "enrich_paddleocr_pages",
                                  return_value=1) as enrich:
            orch.process(saved, surgery_date_str="2026-12-22")
        enrich.assert_not_called()

    def test_paddle_consensus_pti_is_reparsed_into_main_report(self):
        text = "Коагулограмма\nАЧТВ 24,56 сек 20,8-28,2\nФибриноген 2 г/л 2-4\nМНО 0,94 0,8-1,4"
        ed = ExtractedDoc("scan.pdf", [PageText(
            1, text, "ocr", 85.0, alt_text=text,
            engine_texts={"rapidocr": ["ПТИ 115.1 % 70-130"]})])
        saved = [{"name": "scan.pdf", "data": b"fake", "size": 4, "sha256": "test"}]
        orch = Orchestrator(Settings(storage_dir="unused"))

        def add_paddle(doc, data, pages):
            self.assertEqual(pages, [1])
            doc.pages[0].engine_texts.setdefault("paddleocr", []).append("ПТИ 115.1 % 70-130")
            return 1

        with mock.patch.object(orch, "_save_files", return_value=saved), \
                mock.patch.object(orch.extractor, "extract", return_value=ed), \
                mock.patch.object(orch.extractor, "recheck_pages", return_value=False), \
                mock.patch.object(orch.extractor, "enrich_paddleocr_pages",
                                  side_effect=add_paddle):
            result = orch.process(saved, surgery_date_str="2026-12-22")
        main = {i["analyte"]: i for i in result["ocr_quality"]["items"]}
        self.assertIn("пти", main)
        self.assertEqual(main["пти"]["status"], "ПОДТВЕРЖДЕНО")
        self.assertTrue(main["пти"]["in_report"])
        self.assertFalse([i for i in result["ocr_quality"]["service_items"]
                          if i["analyte"] == "пти"])


if __name__ == "__main__":
    unittest.main()
