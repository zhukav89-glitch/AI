import io
import os
import pathlib
import shutil
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

import text_extractor  # noqa: E402
from settings import Settings  # noqa: E402
from text_extractor import PageText, TextExtractor  # noqa: E402

HAS_OCRMYPDF = bool(shutil.which("ocrmypdf"))
HAS_OCR_DEPS = bool(text_extractor.pymupdf and text_extractor.pytesseract and text_extractor.Image)


class OcrmypdfFallbackTests(unittest.TestCase):
    def test_env_switch(self):
        with mock.patch.dict(os.environ, {"PREOP_OCRMYPDF_FALLBACK": "0"}):
            self.assertFalse(TextExtractor._ocrmypdf_fallback_enabled())
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PREOP_OCRMYPDF_FALLBACK", None)
            self.assertTrue(TextExtractor._ocrmypdf_fallback_enabled())

    def test_candidate_quality_gate(self):
        old = "h/WW G EOD 123 456"
        good = ("Общий анализ крови\nГемоглобин 135 г/л\nЛейкоциты 6,0 x 10^9/л\n"
                "Тромбоциты 250 x 10^9/л\nСОЭ 5 мм/ч")
        self.assertTrue(TextExtractor._ocrmypdf_candidate_better(old, good))
        self.assertFalse(TextExtractor._ocrmypdf_candidate_better(good, old))
        self.assertFalse(TextExtractor._ocrmypdf_candidate_better(old, "h/WW G EOD"))
        self.assertFalse(TextExtractor._ocrmypdf_candidate_better(good, "abc 123"))

    def test_candidate_must_clearly_improve_good_text(self):
        old = "Общий анализ крови гемоглобин 135 г/л лейкоциты 6,0"
        same = "Общий анализ крови гемоглобин 135 г/л лейкоциты 6,1"
        self.assertFalse(TextExtractor._ocrmypdf_candidate_better(old, same))

    @unittest.skipUnless(HAS_OCRMYPDF and HAS_OCR_DEPS, "OCRmyPDF/Tesseract/PyMuPDF недоступны")
    def test_real_fallback_replaces_poor_ocr(self):
        from PIL import Image, ImageDraw, ImageFont

        font_path = None
        for candidate in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            r"C:\Windows\Fonts\arial.ttf",
        ):
            if os.path.isfile(candidate):
                font_path = candidate
                break
        if not font_path:
            self.skipTest("нет Unicode TTF-шрифта для синтетического документа")
        lines = ["Общий анализ крови", "Гемоглобин 135 г/л", "Лейкоциты 6,0 x 10^9/л",
                 "Тромбоциты 250 x 10^9/л", "СОЭ 5 мм/ч"]
        image = Image.new("RGB", (1240, 500), "white")
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype(font_path, 40)
        for index, line in enumerate(lines):
            draw.text((50, 35 + index * 80), line, fill="black", font=font)
        pdf_bytes = io.BytesIO()
        image.save(pdf_bytes, format="PDF", resolution=150.0)

        extractor = TextExtractor(Settings(
            tesseract_cmd=shutil.which("tesseract") or "",
            max_pdf_pages=5,
        ))
        poor = PageText(page=1, text="h/WW G EOD 123", source="ocr", confidence=12.0)
        with mock.patch.dict(os.environ, {"PREOP_OCRMYPDF_FALLBACK": "1"}), \
                mock.patch.object(TextExtractor, "_image_to_page", return_value=poor):
            doc = extractor._from_pdf("synthetic-scan.pdf", pdf_bytes.getvalue())
        self.assertEqual(len(doc.pages), 1)
        self.assertIsNone(doc.pages[0].confidence)
        self.assertIn("Общий анализ крови", doc.pages[0].text)
        self.assertIn("Гемоглобин", doc.pages[0].text)
        self.assertIsNotNone(doc.pages[0].alt_text)


if __name__ == "__main__":
    unittest.main()
