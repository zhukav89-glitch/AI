# -*- coding: utf-8 -*-
"""EasyOCR: адаптер, независимый голос в отчёте и выбор остаточных страниц."""
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preop_check"))
import easyocr_reader
import ocr_judge
from ocr_judge import OK, CHECK, easyocr_candidate_pages, judge_page
from parser import ANALYTES
from text_extractor import ExtractedDoc, PageText, TextExtractor


class _FakeEasyOCR:
    def readtext(self, image, **kwargs):
        captured = kwargs
        self.captured = captured
        return [
            ([[10, 10], [500, 10], [500, 40], [10, 40]], "Калий 5,44 ммоль/л", 0.96),
            ([[10, 60], [180, 60], [180, 90], [10, 90]], "отр", 0.91),
            ([[10, 100], [90, 100], [90, 130], [10, 130]], "шум", 0.10),
        ]


class EasyOCReaderTests(unittest.TestCase):
    def tearDown(self):
        easyocr_reader._engine = None

    def test_boxes_are_grouped_to_rows_and_low_confidence_noise_removed(self):
        fake = _FakeEasyOCR()
        easyocr_reader._engine = fake
        with mock.patch.dict(os.environ, {"PREOP_EASYOCR_MIN_CONFIDENCE": "0.30"}):
            text = easyocr_reader.read_page("fake.png")
        self.assertEqual(text, "Калий 5,44 ммоль/л\nотр")
        self.assertFalse(fake.captured.get("paragraph", True))
        self.assertEqual(fake.captured.get("batch_size"), 1)
        self.assertEqual(fake.captured.get("workers"), 0)

    def test_engine_texts_record_easyocr_without_touching_tesseract(self):
        ex = TextExtractor(mock.Mock(storage_dir=tempfile.mkdtemp(), ocr_cache_dir="", tesseract_cmd=""))
        doc = ExtractedDoc("scan.pdf", [PageText(1, "TESS", "ocr", 80.0)])
        self.assertTrue(ex._record_engine_texts(doc, 0, easy_text="EASY"))
        self.assertEqual(doc.pages[0].text, "TESS")
        self.assertEqual(doc.pages[0].engine_texts["easyocr"], ["EASY"])

    def test_fourth_reader_gets_only_residual_unconfirmed_pages(self):
        # Tesseract дал 5.444, RapidOCR — 5.44; третий голос не разрешил спор.
        p = PageText(1, "Калий 5.444 3.5-5.3", "ocr", 80.0,
                     engine_texts={"rapidocr": ["Калий 5.44 3.5-5.3"]})
        doc = ExtractedDoc("bio.pdf", [p])
        parts = {"bio.pdf": [types.SimpleNamespace(findings=[
            types.SimpleNamespace(source_kind="ocr", source_page=1)])]}
        extracted = {"bio.pdf": doc}
        self.assertEqual(easyocr_candidate_pages(parts, extracted), {"bio.pdf": [1]})
        # После EasyOCR 2 из 3 — большинство, значение подтверждено, повтор не нужен.
        p.engine_texts["easyocr"] = ["Капий 5.44 3.5 5.3"]
        self.assertEqual(easyocr_candidate_pages(parts, extracted), {})
        verdict = judge_page({
            "tesseract": [p.text], **p.engine_texts,
        }, ANALYTES)["калий"]
        self.assertEqual(verdict.status, OK, verdict.reasons)

    def test_easyocr_unavailable_is_safe(self):
        # Нет каталога/интерпретатора — enrich возвращает 0 и не падает.
        ex = TextExtractor(mock.Mock(storage_dir=tempfile.mkdtemp(), ocr_cache_dir="", tesseract_cmd=""))
        doc = ExtractedDoc("scan.pdf", [PageText(1, "text", "ocr", 80.0)])
        with mock.patch.object(TextExtractor, "_easyocr_python", return_value=None):
            self.assertEqual(ex.enrich_easyocr_pages(doc, b"%PDF-1.7", [1]), 0)

    def test_blood_panel_does_not_trigger_fourth_reader_for_false_urine_match(self):
        # На биохимическом листе нет ОАМ. Даже если словарь мочи формально
        # распознал бы «глюкозу», остаточный кандидат не должен становиться
        # поводом для лишней загрузки 1,3-ГБ модели EasyOCR.
        p = PageText(1, "Глюкоза в моче 5.27", "ocr", 80.0,
                     engine_texts={"rapidocr": ["Глюкоза в моче 5.27"],
                                   "paddleocr": ["Глюкоза в моче 5.27"]})
        doc = ExtractedDoc("bio.pdf", [p])
        part = types.SimpleNamespace(
            all_types=["bio"], source_pages=[1],
            findings=[types.SimpleNamespace(source_kind="ocr", source_page=1, analyte="глюкоза")])
        self.assertEqual(easyocr_candidate_pages({"bio.pdf": [part]}, {"bio.pdf": doc}), {})


if __name__ == "__main__":
    unittest.main()
