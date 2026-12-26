# -*- coding: utf-8 -*-
"""python tests/test_ocr_judge.py (без файлов пациентов)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preop_check"))
from ocr_judge import CHECK, ERROR, OK, Verdict, judge_case, judge_page, report_section, summary
from parser import ANALYTES, URINE_ANALYTES, DocumentParser, canonical_unit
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
        s = summary(vs)
        # Натрий прочитан только RapidOCR: он уже в основной таблице как
        # «Проверить», а не теряется среди служебных кандидатов.
        self.assertEqual((s["confirmed"], s["total"]), (1, 3))
        self.assertEqual(s["service_total"], 0)
        sodium = next(v for v in s["items"] if v["analyte"] == "натрий")
        self.assertEqual(sodium["status"], "ПРОВЕРИТЬ")
        self.assertEqual(sodium["values"].get("rapidocr"), "140")

    def test_secondary_only_value_is_promoted_to_main_as_check(self):
        tess = ("Исследование системы гемостаза\n"
                "Наименование | Результат | Ед.изм. | Норма\n"
                "[| м№ю_ [6.82 |- [0.85:1,25 Пониж |\n")
        rapid = ("MHO\n0.82\n0,85:1,25\nПониж\n20.04.2026 10:15:49")
        page = PageText(1, tess, "ocr", 91.0, alt_text=tess,
                        engine_texts={"rapidocr": [rapid]})
        ed = ExtractedDoc("hemostasis.pdf", [page])
        docs = DocumentParser().parse_many("hemostasis.pdf", ed)
        self.assertTrue(docs)
        # RapidOCR — равноправное чтение основной таблицы. Одиночный голос
        # не подтверждает значение, но и не должен исчезать из неё.
        vals = {f.analyte: f for d in docs for f in d.findings}
        self.assertIn("мно", vals)
        self.assertEqual(vals["мно"].value, 0.82)
        verdicts = judge_case(docs, {"hemostasis.pdf": ed})
        s = summary(verdicts)
        self.assertEqual(s["total"], 1)
        self.assertEqual(s["confirmed"], 0)
        self.assertEqual(s["service_total"], 0)
        mho = next(v for v in s["items"] if v["analyte"] == "мно")
        self.assertTrue(mho["in_report"])
        self.assertEqual(mho["values"].get("rapidocr"), "0.82")
        self.assertEqual(mho["status"], CHECK)
        self.assertTrue(any("независимого подтверждения нет" in r for r in mho["reasons"]))

    def test_ocr_unit_noise_does_not_block_confirmation(self):
        cases = [
            ("общий белок", ANALYTES, {
                "tesseract": ["Общий белок 67 г/л 66-83"],
                "rapidocr": ["Общий белок 67\nr/n\n66-83"],
                "paddleocr": ["Общий белок 67"],
            }),
            ("глюкоза", ANALYTES, {
                "tesseract": ["Глюкоза 5,23 ммоль/л 3,3-6,1"],
                "rapidocr": ["Глюкоза 5.23\n/o\n3.3-6.1"],
            }),
            ("аст", ANALYTES, {
                "tesseract": ["АСТ 19,8 ЕД/Л 0-35"],
                "rapidocr": ["АСТ 19.8\n0-35\n0-35"],
                "paddleocr": ["АСТ 19.8"],
            }),
            ("моча: лейкоциты", URINE_ANALYTES, {
                "tesseract": ["Лейкоциты 2 кл/мкл 0-20"],
                "rapidocr": ["Лейкоциты 2 КЛ/MКЛ 0-20"],
            }),
        ]
        for name, dictionary, readings in cases:
            with self.subTest(name=name):
                v = judge_page(readings, dictionary)[name]
                self.assertEqual(v.status, OK, v.reasons)

    def test_canonical_unit_maps_ocr_lookalikes(self):
        self.assertEqual(canonical_unit("r/n"), "г/л")
        self.assertEqual(canonical_unit("ЕД/Л"), "ед/л")
        self.assertEqual(canonical_unit("КЛ/MКЛ"), "кл/мкл")
        self.assertEqual(canonical_unit("g/l"), "г/л")
        self.assertIsNone(canonical_unit("/o"))
        self.assertIsNone(canonical_unit("0-35"))
        self.assertIsNone(canonical_unit("None"))

    def test_pti_is_extracted_when_shares_line_with_prothrombin_time(self):
        text = "Коагулограмма\nПротромбиновое время 10,2 сек 10.2-13.8 ПТИ 115.1 % 70-130"
        d = DocumentParser().parse("coag.pdf", ExtractedDoc("coag.pdf", [
            PageText(1, text, "ocr", 85.0, alt_text=text)]))
        vals = {f.analyte: f for f in d.findings}
        self.assertEqual(vals["протромбин_время"].value, 10.2)
        self.assertEqual(vals["пти"].value, 115.1)
        self.assertEqual(vals["пти"].unit, "%")
        self.assertEqual((vals["пти"].ref_low, vals["пти"].ref_high), (70.0, 130.0))

    def test_pti_is_promoted_from_two_secondary_ocr_voices(self):
        text = "Коагулограмма\nАЧТВ 24,56 сек 20,8-28,2\nФибриноген 2 г/л 2-4\nМНО 0,94 0,8-1,4"
        page = PageText(1, text, "ocr", 85.0, alt_text=text,
                        engine_texts={"rapidocr": ["ПТИ 115.1 % 70-130"],
                                      "paddleocr": ["ПТИ 115.1 % 70-130"]})
        extracted = ExtractedDoc("scan.pdf", [page])
        docs = DocumentParser().parse_many("scan.pdf", extracted)
        vals = {f.analyte: f for d in docs for f in d.findings}
        self.assertIn("пти", vals)
        self.assertEqual(vals["пти"].value, 115.1)
        for f in vals.values():
            validate_finding(f)
        verdicts = judge_case(docs, {"scan.pdf": extracted})
        pti = next(v for v in verdicts if v.analyte == "пти")
        self.assertTrue(pti.in_report)
        self.assertEqual((pti.status, pti.values.get("rapidocr"), pti.values.get("paddleocr")),
                         (OK, "115.1", "115.1"))

    def test_pti_single_secondary_voice_is_visible_but_not_confirmed(self):
        text = "Коагулограмма\nАЧТВ 24,56 сек 20,8-28,2\nФибриноген 2 г/л 2-4\nМНО 0,94 0,8-1,4"
        page = PageText(1, text, "ocr", 85.0, alt_text=text,
                        engine_texts={"rapidocr": ["ПТИ 115.1 % 70-130"]})
        extracted = ExtractedDoc("scan.pdf", [page])
        docs = DocumentParser().parse_many("scan.pdf", extracted)
        vals = {f.analyte: f for d in docs for f in d.findings}
        self.assertIn("пти", vals)
        for f in vals.values():
            validate_finding(f)
        verdicts = judge_case(docs, {"scan.pdf": extracted})
        pti = next(v for v in verdicts if v.analyte == "пти")
        self.assertTrue(pti.in_report)
        self.assertEqual(pti.status, CHECK)

    def test_urine_bilirubin_is_not_duplicated_as_blood_bilirubin(self):
        text = "Общий анализ крови\nОбщий анализ мочи\nБилирубин отрицательно\nЛейкоциты 2 кл/мкл 0-20"
        d = DocumentParser().parse("mixed.pdf", ExtractedDoc("mixed.pdf", [
            PageText(1, text, "ocr", 80.0, alt_text=text)]))
        self.assertIn("oam", d.all_types)
        uri = [f for f in d.findings if f.analyte == "моча: билирубин"]
        self.assertEqual(len(uri), 1)
        self.assertEqual(uri[0].qualitative, "отрицательно")
        self.assertFalse([f for f in d.findings if f.analyte == "билирубин"])

    def test_service_items_are_not_in_confirmation_denominator(self):
        report = Verdict("основной", 1, OK)
        service = Verdict("пти", 1, CHECK, ["основной разбор показатель не нашел"],
                          in_report=False)
        s = summary([report, service])
        self.assertEqual((s["total"], s["confirmed"], s["service_total"]), (1, 1, 1))
        text = report_section([report, service])
        self.assertIn("1 из 1 (100%)", text)
        self.assertIn("Служебные показатели вне основной таблицы", text)

    def test_same_engine_twice_is_downgraded(self):
        docs, _ = self.case("Биохимический анализ крови\nКалий 4,5 3,5-5,1", None)
        f = next(f for d in docs for f in d.findings if f.analyte == "калий")
        self.assertTrue(f.recognition.startswith("Проверить"), f.recognition)


if __name__ == "__main__":
    unittest.main()
