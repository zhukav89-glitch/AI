# -*- coding: utf-8 -*-
"""python tests/test_docx_input.py — извлечение текста и таблиц из Word .docx."""
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preop_check"))

from docx import Document as WordDocument  # noqa: E402
from PIL import Image  # noqa: E402

from parser import DocumentParser  # noqa: E402
from settings import Settings  # noqa: E402
from text_extractor import ExtractedDoc, PageText, TextExtractor, _WordDocument  # noqa: E402


@unittest.skipUnless(_WordDocument is not None, "python-docx не установлен")
class DocxInputTests(unittest.TestCase):
    def _extractor(self):
        return TextExtractor(Settings(storage_dir=tempfile.mkdtemp()))

    def test_docx_paragraphs_and_tables_preserve_order(self):
        word = WordDocument()
        word.add_paragraph("Общий анализ крови")
        word.add_paragraph("Дата исследования: 16.04.2026")
        table = word.add_table(rows=2, cols=4)
        for cell, value in zip(table.rows[0].cells, ("Показатель", "Результат", "Ед.", "Норма")):
            cell.text = value
        for cell, value in zip(table.rows[1].cells, ("Гемоглобин", "135", "г/л", "130-160")):
            cell.text = value
        word.add_paragraph("Заключение: без особенностей")
        payload = io.BytesIO()
        word.save(payload)
        doc = self._extractor().extract("blood.docx", payload.getvalue())
        self.assertIsNone(doc.error)
        self.assertEqual(len(doc.pages), 1)
        self.assertEqual(doc.pages[0].source, "text_layer")
        text = doc.pages[0].text
        self.assertIn("Общий анализ крови", text)
        self.assertIn("Гемоглобин | 135 | г/л | 130-160", text)
        self.assertIn("Заключение: без особенностей", text)
        self.assertLess(text.index("Общий анализ крови"), text.index("Гемоглобин"))
        parsed = DocumentParser().parse_many("blood.docx", doc)
        vals = {f.analyte: f.value for d in parsed for f in d.findings}
        self.assertEqual(vals.get("гемоглобин"), 135.0)

    def test_docx_without_text_uses_embedded_images_for_ocr(self):
        image = io.BytesIO()
        Image.new("RGB", (120, 60), "white").save(image, "PNG")
        image.seek(0)
        word = WordDocument()
        word.add_picture(image)
        payload = io.BytesIO()
        word.save(payload)
        ex = self._extractor()
        fake = PageText(1, "Общий анализ крови\nГемоглобин 135 г/л 130-160", "ocr", 90.0)
        with mock.patch.object(ex, "_image_to_page", return_value=fake) as ocr:
            doc = ex.extract("scan-in-word.docx", payload.getvalue())
        ocr.assert_called_once()
        self.assertIsNone(doc.error)
        self.assertEqual(doc.source, "ocr")
        self.assertEqual(doc.pages[0].text, fake.text)

    def test_legacy_doc_returns_clear_error(self):
        doc = self._extractor().extract("old.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 64)
        self.assertIn(".docx или PDF", doc.error)
        self.assertEqual(doc.pages, [])

    def test_upload_control_accepts_docx(self):
        html = (ROOT / "preop_check" / "server.py").read_text(encoding="utf-8")
        self.assertIn('accept=".pdf,.docx,.jpg,.jpeg,.png"', html)
        self.assertIn("PDF, DOCX, JPG, PNG", html)


if __name__ == "__main__":
    unittest.main()
