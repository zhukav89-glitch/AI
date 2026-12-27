import csv
import importlib.util
import io
import pathlib
import sys
import unittest
import xml.etree.ElementTree as ET
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

import exporters  # noqa: E402

HAS_PYMUPDF = bool(importlib.util.find_spec("pymupdf"))
HAS_DOCX = bool(importlib.util.find_spec("docx"))

MARKDOWN = """# Предоперационный аудит «ПреОпКонтроль»

**Версия правил:** Приказ №41-ОД, ред. 1.0
**Сформирован:** 21.12.2026 22:30
**Файлов обработано:** 1

## А. Карточка пациента и исходные условия

- Возраст на дату аудита: **43** (пол: не указан)
- Направление: **хирургия**

> ⚠️ **Направление не указано** — проверка.

## Б. Проверка обследований по приказу

| № | Требование | Основание | Найдено | Дата обсл. | Срок | Результат | Референс | Оценка | Распознавание |
|---|---|---|---|---|---|---|---|---|---|
| 1.1 | ОАК развернутый (лейкоц. формула, СОЭ) | Базовое | ✅ Найдено | 20.12.2026 | Актуально | гемоглобин 135 г/л | 130–160 | норма | OCR |
| 1.9 | ЭКГ | Базовое | ❌ Не найдено | — | — | — | — | — | — |

## В. Сводка

**1. Не найдено в загруженных документах (1):**
- ❌ 1.9 ЭКГ

---
*Отчет сформирован автоматически и является вспомогательным инструментом.*
"""

ITEM = {
    "id": 7,
    "created_at": "2026-12-21T19:30:00+00:00",
    "status": "ОТЧЕТ ГОТОВ; ТРЕБУЕТ ПРОВЕРКИ ВРАЧОМ",
    "direction": "хирургия",
    "operation": "Тестовая операция",
    "anesthesia": "",
    "surgery_date": "2026-12-22",
    "file_count": 1,
    "files": [{"name": "test.pdf", "type": "application/pdf", "size": 123}],
    "request": {"direction": "хирургия", "comorbidities": []},
    "result": {
        "success": True,
        "version": "1.10",
        "status": "ОТЧЕТ ГОТОВ; ТРЕБУЕТ ПРОВЕРКИ ВРАЧОМ",
        "report_markdown": MARKDOWN,
        "docs": [{"name": "test.pdf", "type": "ОАК (развернутый)", "date": "2026-12-20",
                  "source": "text_layer", "pages": [1], "findings": 4,
                  "recognition": "Текстовый слой: не гарантия точности", "ocr_error": None}],
    },
}


class ExporterTests(unittest.TestCase):
    def test_csv_export(self):
        data = exporters.export_csv(ITEM)
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig")), delimiter=";"))
        self.assertEqual(rows[0][0], "№")
        self.assertIn("Требование", rows[0])
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1][0], "1.1")
        self.assertIn("ОАК", rows[1][1])
        self.assertEqual(rows[2][0], "1.9")
        self.assertNotIn("|", ";".join(rows[1]))

    def test_xls_export_is_valid_spreadsheetml(self):
        data = exporters.export_xls(ITEM)
        root = ET.fromstring(data)
        ns = {"ss": "urn:schemas-microsoft-com:office:spreadsheet"}
        sheets = root.findall("ss:Worksheet", ns)
        self.assertEqual([s.attrib["{urn:schemas-microsoft-com:office:spreadsheet}Name"] for s in sheets],
                         ["Сводка", "Проверка", "Документы", "Отчёт"])
        values = [el.text or "" for el in root.findall(".//ss:Data", ns)]
        self.assertIn("ОАК развернутый (лейкоц. формула, СОЭ)", values)
        self.assertIn("Тестовая операция", values)
        self.assertIn("ОАК (развернутый)", values)
        self.assertIn("Дата аудита", values)
        self.assertNotIn("Дата операции", values)
        self.assertTrue(any("Предоперационный аудит" in value for value in values))

    @unittest.skipUnless(HAS_DOCX, "python-docx не установлен")
    def test_docx_export(self):
        data = exporters.export_docx(ITEM)
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(data)))
        from docx import Document

        doc = Document(io.BytesIO(data))
        all_text = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("Предоперационный аудит", all_text)
        self.assertGreaterEqual(len(doc.tables), 1)
        self.assertEqual(len(doc.tables[0].rows), 3)
        self.assertEqual(len(doc.tables[0].columns), 10)
        self.assertIn("ОАК", doc.tables[0].cell(1, 1).text)

    @unittest.skipUnless(HAS_PYMUPDF, "PyMuPDF не установлен")
    def test_pdf_export(self):
        import pymupdf

        data = exporters.export_pdf(ITEM)
        self.assertTrue(data.startswith(b"%PDF"))
        doc = pymupdf.open(stream=data, filetype="pdf")
        try:
            self.assertGreaterEqual(doc.page_count, 1)
            text = "\n".join(page.get_text() for page in doc).replace("\xa0", " ")
            self.assertIn("Предоперационный аудит", text)
            self.assertIn("ОАК", text)
            self.assertIn("Сводка", text)
            self.assertNotIn("\x00", text)
        finally:
            doc.close()

    def test_dispatch(self):
        data, ctype, ext = exporters.export_report(ITEM, "csv")
        self.assertEqual((ctype, ext), ("text/csv; charset=utf-8", "csv"))
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        with self.assertRaises(ValueError):
            exporters.export_report(ITEM, "exe")


if __name__ == "__main__":
    unittest.main()
