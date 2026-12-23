import io
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

import text_extractor  # noqa: E402
from settings import Settings  # noqa: E402
from text_extractor import PageText, TextExtractor  # noqa: E402


class OcrAccelerationTests(unittest.TestCase):
    def test_omp_defaults_to_single_thread_but_preserves_explicit_setting(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            for key in ("OMP_THREAD_LIMIT", "OMP_NUM_THREADS"):
                os.environ.pop(key, None)
            TextExtractor(Settings())
            self.assertEqual(os.environ["OMP_THREAD_LIMIT"], "1")
            self.assertEqual(os.environ["OMP_NUM_THREADS"], "1")
        with mock.patch.dict(os.environ, {"OMP_THREAD_LIMIT": "2", "OMP_NUM_THREADS": "2"}):
            TextExtractor(Settings())
            self.assertEqual(os.environ["OMP_THREAD_LIMIT"], "2")
            self.assertEqual(os.environ["OMP_NUM_THREADS"], "2")

    def test_osd_is_reused_for_same_document(self):
        ex = TextExtractor(Settings())
        image = Image.new("L", (80, 80), 255)
        with mock.patch.object(text_extractor.pytesseract, "image_to_osd",
                               return_value={"rotate": 0}) as osd:
            ex._auto_orient(image)
            ex._auto_orient(image)
        self.assertEqual(osd.call_count, 1)

    def test_high_confidence_page_uses_two_readings_not_four_passes(self):
        ex = TextExtractor(Settings(storage_dir="unused"))
        ex._auto_orient = lambda image: image
        text = "Общий анализ крови гемоглобин лейкоциты эритроциты тромбоциты СОЭ " * 3
        calls = []

        def fake_ocr(image, page_num, psm=6):
            calls.append(psm)
            return PageText(page_num, text, "ocr", 90.0 if len(calls) == 1 else 84.0)

        ex._ocr_pil = fake_ocr
        image = Image.new("L", (100, 100), 255)
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        with mock.patch.object(text_extractor, "prepare_gray", lambda image: image), \
                mock.patch.object(text_extractor, "remove_table_lines", lambda gray: gray), \
                mock.patch.object(text_extractor, "table_rows_image", lambda gray: None), \
                mock.patch.object(text_extractor.pytesseract, "image_to_string",
                                  side_effect=AssertionError("лишний полный проход")):
            result = ex._image_to_page(1, buf.getvalue())
        self.assertEqual(result.confidence, 90.0)
        self.assertEqual(len(calls), 2)
        self.assertTrue(result.alt_text)
        self.assertIsNone(getattr(result, "alt2_text", None))

    @unittest.skipIf(text_extractor.pymupdf is None, "PyMuPDF не установлен")
    def test_low_confidence_page_is_escalated_to_216_dpi(self):
        pdf = text_extractor.pymupdf.open()
        pdf.new_page()
        data = pdf.tobytes()
        pdf.close()
        ex = TextExtractor(Settings(storage_dir="unused"))
        results = [
            PageText(1, "нечёткий текст " * 10, "ocr", 70.0),
            PageText(1, "чёткий текст " * 10, "ocr", 92.0),
        ]
        sizes = []

        def fake(page_num, image_bytes):
            sizes.append(len(image_bytes))
            return results[len(sizes) - 1]

        with mock.patch.object(ex, "_image_to_page", side_effect=fake):
            doc = ex._from_pdf("scan.pdf", data)
        self.assertEqual(len(sizes), 2)
        self.assertGreater(sizes[1], sizes[0])
        self.assertEqual(doc.pages[0].confidence, 92.0)
        self.assertIn("чёткий", doc.pages[0].text)

    @unittest.skipIf(text_extractor.pymupdf is None, "PyMuPDF не установлен")
    def test_document_cache_hit_skips_second_extraction(self):
        pdf = text_extractor.pymupdf.open()
        page = pdf.new_page()
        page.insert_text((72, 72), "Complete blood count: white blood cells 7.1, hemoglobin 149.", fontsize=14)
        data = pdf.tobytes()
        pdf.close()
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = os.path.join(tmp, "cache")
            settings = Settings(storage_dir=tmp, ocr_cache_dir=cache_dir)
            first = TextExtractor(settings).extract("first-name.pdf", data)
            self.assertFalse(first.cache_hit)
            self.assertTrue(os.listdir(cache_dir))
            second_extractor = TextExtractor(settings)
            with mock.patch.object(TextExtractor, "_from_pdf",
                                   side_effect=AssertionError("повторный OCR не нужен")):
                second = second_extractor.extract("renamed.pdf", data)
            self.assertTrue(second.cache_hit)
            self.assertEqual(second.name, "renamed.pdf")
            self.assertEqual(second.pages[0].text, first.pages[0].text)
            self.assertNotEqual(second_extractor._cache_key(data),
                                second_extractor._cache_key(data + b"changed"))

    def test_corrupted_cache_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = os.path.join(tmp, "cache")
            settings = Settings(storage_dir=tmp, ocr_cache_dir=cache_dir)
            ex = TextExtractor(settings)
            data = b"not a real file"
            key = ex._cache_key(data)
            os.makedirs(cache_dir, exist_ok=True)
            with open(os.path.join(cache_dir, key + ".json"), "w", encoding="utf-8") as fh:
                fh.write("{broken")
            result = ex.extract("bad.pdf", data)
            self.assertFalse(result.cache_hit)
            self.assertIsNotNone(result.error)


if __name__ == "__main__":
    unittest.main()
