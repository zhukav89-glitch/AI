# -*- coding: utf-8 -*-
"""python tests/test_ocr_judge.py (без файлов пациентов)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preop_check"))
from ocr_judge import CHECK, ERROR, OK, judge_case, judge_page, report_section, summary
from parser import ANALYTES, URINE_ANALYTES, DocumentParser
from rapid_reader import group_rows
from text_extractor import ExtractedDoc, PageText
from validator import validate_finding


def one(name, dic=None, **r):
    r = {k: v if isinstance(v, list) else [v] for k, v in r.items()}
    return (judge_page(r, dic) if dic else judge_page(r))[name]


class JudgeTests(unittest.TestCase):
    def test_two_engines_agree(self):
        v = one("калий", tesseract="Калий 4,5 ммоль/л 3,5-5,1", rapidocr="Калий 4.5 ммоль/л 3.5-5.1")
        self.assertEqual(v.status, OK, v.reasons)

    def test_ocrmypdf_is_not_independent(self):
        self.assertEqual(one("калий", tesseract="Калий 4,5", ocrmypdf="Калий 4,5").status, CHECK)

    def test_disagree(self):
        v = one("калий", tesseract="Калий 4,5", rapidocr="Калий 4,8")
        self.assertEqual(v.status, CHECK)
        self.assertIn("расходятся", v.reasons[0])

    def test_agree_but_impossible(self):
        self.assertEqual(one("калий", tesseract="Калий 42", rapidocr="Калий 42").status, ERROR)

    def test_letters_in_number(self):
        v = one("гемоглобин", tesseract="Гемоглобин 1О5 г/л", rapidocr="Гемоглобин 105 г/л")
        self.assertEqual(v.status, CHECK)
        self.assertTrue(any("1О5" in r for r in v.reasons), v.reasons)

    def test_text_instead_of_number(self):
        v = one("гемоглобин", tesseract="Гемоглобин отрицательно", rapidocr="Гемоглобин отрицательно")
        self.assertEqual(v.status, ERROR)

    def test_lost_comma_in_both(self):
        v = one("билирубин", tesseract="Билирубин 215 3,4-20,5", rapidocr="Билирубин 215 3,4-20,5")
        self.assertEqual(v.status, CHECK)

    def test_pathology_is_not_ocr_error(self):
        v = one("алт", tesseract="АЛТ 1500 0-35", rapidocr="АЛТ 1500 0-35")
        self.assertEqual(v.status, OK, v.reasons)

    def test_tesseract_split_against_itself(self):
        v = one("лейкоциты", tesseract=["Лейкоциты 4,84", "Лейкоциты 4,64"], rapidocr="Лейкоциты 4,84")
        self.assertEqual(v.status, CHECK)

    def test_urine_text_is_normal(self):
        v = one("моча: белок", URINE_ANALYTES, tesseract="Белок отрицательно", rapidocr="Белок отрицательно")
        self.assertEqual(v.status, OK, v.reasons)

    def test_percent_unit(self):
        v = one("лейкоциты", tesseract="Лейкоциты 7,29 %", rapidocr="Лейкоциты 7,29 %")
        self.assertEqual(v.status, CHECK)

    def test_lab_asterisk_is_kept(self):
        """«134*» - отметка лаборатории об отклонении, значение терять нельзя."""
        v = one("натрий", tesseract="Натрий [134* | ммоль/л 136 - 145", rapidocr="Натрий 134* ммоль/л 136 - 145")
        self.assertEqual((v.status, v.values["rapidocr"]), (OK, "134"), v.reasons)

    def test_power_of_ten_is_not_a_value(self):
        f = DocumentParser()._parse_lines("Лейкоциты 10*9/л 4,5-11", ANALYTES, "", 1)["лейкоциты"]
        self.assertIsNone(f.value)

    def test_short_not_found(self):
        t = "Эритроциты (микроскопия) не обнар в п/зр"
        v = one("моча: эритроциты", URINE_ANALYTES, tesseract=t, rapidocr=t)
        self.assertEqual(v.status, OK, v.reasons)

    def test_rapid_rows(self):
        def box(x, y):
            return [(x, y), (x + 50, y), (x + 50, y + 30), (x, y + 30)]
        t = group_rows([box(500, 12), box(40, 10), box(40, 80), box(500, 81)], ["4,5", "Калий", "Натрий", "140"])
        self.assertEqual(t, "Калий 4,5\nНатрий 140")

    def test_unknown_engine(self):
        with self.assertRaises(ValueError):
            judge_page({"paddle": ["Калий 4,5"]})

    def case(self, tess, rapid):
        p = PageText(1, tess, "ocr", 90, alt_text=tess)
        if rapid:
            p.engine_texts = {"rapidocr": [rapid]}
        ed = ExtractedDoc("scan.pdf", [p])
        docs = DocumentParser().parse_many("scan.pdf", ed)
        for d in docs:
            for f in d.findings:
                validate_finding(f)
        return docs, judge_case(docs, {"scan.pdf": ed})

    def test_case_end_to_end(self):
        head = "Биохимический анализ крови\n"
        docs, vs = self.case(head + "Калий 4,5 3,5-5,1\nГлюкоза 5,1 3,9-6,1",
                             head + "Калий 4,5 3,5-5,1\nГлюкоза 5,7 3,9-6,1\nНатрий 140 136-145")
        rec = {f.analyte: f.recognition for d in docs for f in d.findings}
        self.assertTrue(rec["калий"].startswith("Подтверждено"), rec)
        self.assertTrue(rec["глюкоза"].startswith("Проверить"), rec)
        self.assertEqual((summary(vs)["confirmed"], summary(vs)["total"]), (1, 3))
        self.assertIn("не нашел", report_section(vs))

    def test_same_engine_twice_is_downgraded(self):
        docs, _ = self.case("Биохимический анализ крови\nКалий 4,5 3,5-5,1", None)
        f = next(f for d in docs for f in d.findings if f.analyte == "калий")
        self.assertTrue(f.recognition.startswith("Проверить"), f.recognition)


if __name__ == "__main__":
    unittest.main()
