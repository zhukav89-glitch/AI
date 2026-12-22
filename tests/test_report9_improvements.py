import pathlib
import sys
import unittest
from datetime import date

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

from analyzer import analyze_case  # noqa: E402
from parser import Document, Finding  # noqa: E402


class Report9ImprovementsTests(unittest.TestCase):
    def test_ocr_warnings_deduplicated_when_text_layer_confirms_analyte(self):
        good = Finding("фибриноген", "Фибриноген", value=1.49, value_raw="1.49",
                       unit="г/л", source_kind="text_layer", recognition="Подтверждено авто")
        bad_ocr = Finding("фибриноген", "[| Фибриноген |149", value_raw="149",
                          source_kind="ocr",
                          recognition="Не распознано (OCR: 149 — невозможное значение; вероятно 14,9, сверить с оригиналом)")
        single_ocr = Finding("фибриноген", "Фибриноген", value=1.49, value_raw="1.49",
                             source_kind="ocr", recognition="Проверить (одно чтение OCR)")
        docs = [
            Document("text.pdf [стр. 4, вложение 5]", doc_type="coag", source="text_layer",
                     exam_date=date(2026, 4, 20), findings=[good]),
            Document("scan.pdf [стр. 3, бланк 3]", doc_type="coag", source="ocr",
                     exam_date=date(2026, 4, 16), findings=[bad_ocr, single_ocr]),
        ]
        result = analyze_case(docs, [], date(2026, 12, 22))
        self.assertEqual(result.unrecognized, [])
        self.assertEqual(result.to_verify, [])

    def test_ocr_warning_kept_when_no_text_layer_confirmation(self):
        bad_ocr = Finding("соэ", "СОЭ", value_raw="200", source_kind="ocr",
                          recognition="Не распознано (OCR: 200 — невозможное значение; вероятно 20, сверить с оригиналом)")
        docs = [Document("scan.pdf", doc_type="oak", source="ocr",
                         exam_date=date(2026, 4, 16), findings=[bad_ocr])]
        result = analyze_case(docs, [], date(2026, 12, 22))
        self.assertEqual(len(result.unrecognized), 1)
        self.assertIn("СОЭ", result.unrecognized[0])

    def test_other_analyte_ocr_warning_not_suppressed(self):
        good = Finding("соэ", "СОЭ", value=2, value_raw="2", source_kind="text_layer",
                       recognition="Подтверждено авто")
        other = Finding("холестерин", "Холестерин", value_raw="5", source_kind="ocr",
                        recognition="Проверить (одно чтение OCR)")
        docs = [
            Document("text.pdf", doc_type="oak", source="text_layer",
                     exam_date=date(2026, 4, 16), findings=[good]),
            Document("scan.pdf", doc_type="bio", source="ocr",
                     exam_date=date(2026, 4, 20), findings=[other]),
        ]
        result = analyze_case(docs, [], date(2026, 12, 22))
        self.assertEqual(len(result.to_verify), 1)
        self.assertIn("холестерин", result.to_verify[0])

    def test_newer_ocr_warning_not_hidden_by_older_text_layer(self):
        old_text = Finding("фибриноген", "Фибриноген", value=2.0, value_raw="2.0",
                           source_kind="text_layer", recognition="Подтверждено авто")
        newer_ocr = Finding("фибриноген", "Фибриноген", value_raw="149",
                            source_kind="ocr",
                            recognition="Не распознано (OCR: 149 — невозможное значение)")
        docs = [
            Document("old-text.pdf", doc_type="coag", source="text_layer",
                     exam_date=date(2026, 4, 16), findings=[old_text]),
            Document("new-scan.pdf", doc_type="coag", source="ocr",
                     exam_date=date(2026, 4, 20), findings=[newer_ocr]),
        ]
        result = analyze_case(docs, [], date(2026, 12, 22))
        self.assertEqual(len(result.unrecognized), 1)

    def test_undated_ocr_warning_removed_when_value_matches_text_layer(self):
        good = Finding("аст", "АСТ", value=34.7, value_raw="34.7", source_kind="text_layer",
                       recognition="Подтверждено авто")
        ocr_same = Finding("аст", "АСТ", value=34.7, value_raw="34.70", source_kind="ocr",
                           recognition="Проверить (чтения расходятся: 34.70 / 340)")
        docs = [
            Document("text.pdf", doc_type="bio", source="text_layer",
                     exam_date=date(2026, 4, 16), findings=[good]),
            Document("scan-unknown-date.pdf", doc_type="bio", source="ocr",
                     exam_date=None, findings=[ocr_same]),
        ]
        result = analyze_case(docs, [], date(2026, 12, 22))
        self.assertEqual(result.to_verify, [])

    def test_undated_ocr_warning_with_different_value_kept(self):
        good = Finding("аст", "АСТ", value=34.7, value_raw="34.7", source_kind="text_layer",
                       recognition="Подтверждено авто")
        ocr_other = Finding("аст", "АСТ", value=340.0, value_raw="340", source_kind="ocr",
                            recognition="Проверить (чтения расходятся: 34.70 / 340)")
        docs = [
            Document("text.pdf", doc_type="bio", source="text_layer",
                     exam_date=date(2026, 4, 16), findings=[good]),
            Document("scan-unknown-date.pdf", doc_type="bio", source="ocr",
                     exam_date=None, findings=[ocr_other]),
        ]
        result = analyze_case(docs, [], date(2026, 12, 22))
        self.assertEqual(len(result.to_verify), 1)


if __name__ == "__main__":
    unittest.main()
