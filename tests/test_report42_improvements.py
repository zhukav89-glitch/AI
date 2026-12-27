# -*- coding: utf-8 -*-
"""Регресс качества OCR по разбору отчёта 42 (синтетические обезличенные строки)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preop_check"))
from ocr_judge import ERROR, OK, CHECK, judge_case, judge_page, summary
from parser import ANALYTES, URINE_ANALYTES, DocumentParser
from text_extractor import ExtractedDoc, PageText
from validator import validate_finding


class Report42OCRRecallTests(unittest.TestCase):
    def values(self, docs):
        return {f.analyte: f for d in docs for f in d.findings}

    def verdicts(self, docs, extracted):
        for d in docs:
            for f in d.findings:
                validate_finding(f, 90)
        return judge_case(docs, extracted)

    def test_coagulation_full_engines_restore_aptt_fibrinogen_pti_and_inr(self):
        tess = ("Коагулограмма\n"
                "Активированное частичное тромбопластиновое 31,2 сек.\n"
                "Исследование уровня фибриногена в крови\n"
                "Определение международного нормализованного\n"
                "отношения (МНО)\n")
        rapid = ("Коагулограмма\n"
                 "Исследование уровня фибриногена в крови\n4,21 r/л\n(1.8 -4)\n"
                 "31,2сек.\n(22 - 32)\n"
                 "Протромбин (по Квику)\n83,5 %\n(70 - 130)\n"
                 "Определение международного нормализованного\nотношения (МНО)\n"
                 "0,93\nбезразм.\nед.\n(0.85 - 1.3)")
        paddle = ("Коагулограмма (ориентировочное исследование системы гемостаза)\n"
                  "Исследование уровня фибриногена в крови 4.21 r/ (1.8-4)\n"
                  "Активированное частичное тромбопластиновое 31,2 cex. (22 -32)\n"
                  "время\nПротромбин (по Квику) 83.5 % (70 - 130)\n"
                  "Определение международного нормализованного 0, 93берм. (0.85-1.3)\n"
                  "отношения (МНО) e1")
        page = PageText(1, tess, "ocr", 78.0, alt_text=tess,
                        engine_texts={"rapidocr": [rapid], "paddleocr": [paddle]})
        ed = ExtractedDoc("coag.pdf", [page])
        docs = DocumentParser().parse_many("coag.pdf", ed)
        vals = self.values(docs)
        self.assertEqual(set(vals), {"ачтв", "фибриноген", "мно", "пти"})
        self.assertEqual(vals["фибриноген"].value, 4.21)
        self.assertEqual(vals["фибриноген"].unit, "г/л")
        self.assertEqual(vals["ачтв"].value, 31.2)
        self.assertEqual(vals["мно"].value, 0.93)
        self.assertEqual(vals["пти"].value, 83.5)
        verdicts = self.verdicts(docs, {"coag.pdf": ed})
        self.assertTrue(all(v.status == OK for v in verdicts), [(v.analyte, v.status, v.reasons) for v in verdicts])

    def test_mixed_chemistry_sheet_infers_panels_and_recovers_analytes(self):
        # Основной Tesseract потерял таблицу и увидел только серологию.
        tess = ("Результат исследования от 14.12.2026\n"
                "РМП сифилис Отрицательно\n")
        table = ("Глюкоза 5,11 4.6-6.4 ммоль/л\n"
                 "Билирубин общий 9,22 2-21 ммоль/л\n"
                 "Холестерин общий 5,33 0-6.2 ммоль/л\n"
                 "АЛаТ 18,7 0-34 Ед/л\nАСаТ 22,1 0-31 Ед/л\n"
                 "Общий белок 73,1 62-81 г/л\nМочевина 6,2 3.3-8.3 ммоль/л\n"
                 "Креатинин 81 58-110 мкмоль/л\n"
                 "Калий 4,33 3.5-5.3 ммоль/л\nНатрий 139 135-145 ммоль/л\n"
                 "РМП сифилис Отрицательно\n")
        rapid = ("Глюкоза 5.11 4.6-6.4 ммоль/л\n"
                 "Билирубин общий 9.22 2-21 ммоль/л\n"
                 "Холестерин общий 5.33 0-6.2 ммоль/л\n"
                 "АЛаТ 18.7 0-34 Ед/л\nАСаТ 22.1 0-31 Ед/л\n"
                 "Общий белок 73.1 62-81 г/л\nМочевина 6.2 3.3-8.3 ммоль/л\n"
                 "Креатинин 81 58-110 мкмоль/л\n"
                 "Калий 4.33 3.5-5.3 ммоль/л\nНатрий 139 135-145 ммоль/л\n"
                 "РМП сифилис Отрицательно\n")
        paddle = rapid.replace("АЛаТ", "АЛаТ").replace("АСаТ", "АСаТ")
        page = PageText(1, tess, "ocr", 80.0, table_text=table,
                        engine_texts={"rapidocr": [rapid], "paddleocr": [paddle]})
        ed = ExtractedDoc("mixed.pdf", [page])
        docs = DocumentParser().parse_many("mixed.pdf", ed)
        self.assertEqual(len(docs), 1)
        d = docs[0]
        self.assertEqual(d.doc_type, "bio")
        self.assertEqual(set(d.extra_types), {"elec", "sif"})
        vals = {f.analyte: f for f in d.findings}
        for name in ("глюкоза", "билирубин", "холестерин", "алт", "аст",
                     "общий белок", "мочевина", "креатинин", "калий", "натрий"):
            self.assertIn(name, vals, name)
            self.assertIsNotNone(vals[name].value, name)
        verdicts = self.verdicts(docs, {"mixed.pdf": ed})
        self.assertTrue(all(v.status == OK for v in verdicts), [(v.analyte, v.status, v.reasons) for v in verdicts])

    def test_urine_panel_is_classified_from_secondary_ocr_and_not_lost(self):
        # Основной проход Tesseract не сохранил читаемый заголовок и значения.
        tess = "Биоматериал: Моча\nПоказатель Результат Ед. изм.\n"
        rapid = ("Общий (клинический) анализ мочи\n"
                 "Бактерии\nотр\n"
                 "Исследование уровня аскорбиновой кислоты в моче\nотр\n"
                 "Исследование уровня билирубина в моче\nотр\n"
                 "Исследование уровня глюкозы в моче\nОтрицательно\n"
                 "Исследование уровня нитритов в моче\nОтрицательно\n"
                 "Обнаружение кетоновых тел в моче\nотр\n"
                 "Определение белка в моче\nотр\n"
                 "Определение концентрации водородных ионов (pH)\n5,5 pH\n"
                 "Относительная плотность\n1, 015\nбезразм.\nед.\n"
                 "Уробилиноген\nОтрицательно\nЦилиндры\nотр\n"
                 "Эпителиальные клетки\n3-5\nЭритроциты\n8-10 10^3/мл\n"
                 "Лейкоциты\n6-8 10^3/л")
        paddle = ("Общий (клинический) анализ мочи\n"
                  "Бактерии отр\n"
                  "Исследование уровня аскорбиновой кислоты в моче отр (0-0)\n"
                  "Исследование уровня билирубина в моче отр\n"
                  "Исследование уровня глюкозы в моче Отрицательно\n"
                  "Обнаружение кетоновых тел в моче отр (0-0)\n"
                  "Определение белка в моче отр (0-0.1)\n"
                  "Определение концентрации водородных ионов (рН) 5,5 (4.5-8.2)\n"
                  "Относительная плотность 1,015 (1.005-1.025)\n"
                  "Уробилиноген Отрицательно\nЦилиндры отр\n"
                  "Эпителиальные клетки 3-5\nЭритроциты 8-10\nЛейкоциты 6-8")
        page = PageText(1, tess, "ocr", 70.0, engine_texts={"rapidocr": [rapid], "paddleocr": [paddle]})
        ed = ExtractedDoc("urine.pdf", [page])
        docs = DocumentParser().parse_many("urine.pdf", ed)
        self.assertEqual(len(docs), 1)
        d = docs[0]
        self.assertEqual(d.doc_type, "oam")
        vals = {f.analyte: f for f in d.findings}
        self.assertFalse(any(not k.startswith("моча:") for k in vals), vals)
        self.assertEqual(vals["моча: pH"].value, 5.5)
        self.assertEqual(vals["моча: удельный вес"].value, 1.015)
        self.assertEqual(vals["моча: эпителиальные клетки"].range_value, (3, 5))
        self.assertEqual(vals["моча: кетоны"].qualitative, "отрицательно")
        verdicts = self.verdicts(docs, {"urine.pdf": ed})
        by = {v.analyte: v for v in verdicts}
        for name in ("моча: pH", "моча: удельный вес", "моча: эпителиальные клетки",
                     "моча: кетоны", "моча: белок", "моча: бактерии"):
            self.assertEqual(by[name].status, OK, (name, by[name].reasons))
        self.assertGreaterEqual(sum(v.status == OK for v in verdicts), 12)
        self.assertEqual(sum(v.status == ERROR for v in verdicts), 0)

    def test_two_other_engines_resolve_internal_tesseract_split_only_with_three_families(self):
        split = ["Холестерин общий 5,6 ммоль/л 4.43-7.85",
                 "Холестерин общий 6 ммоль/л 4.43-7.85"]
        good = "Холестерин общий 5.6 4.43-7.85"
        three = judge_page({"tesseract": split, "rapidocr": [good],
                            "paddleocr": [good]}, ANALYTES)["холестерин"]
        self.assertEqual(three.status, OK, three.reasons)
        two = judge_page({"tesseract": split, "rapidocr": [good]}, ANALYTES)["холестерин"]
        self.assertEqual(two.status, CHECK, two.reasons)

    def test_infection_letter_does_not_emit_urine_service_candidates(self):
        p = PageText(1, "Анализ крови на ВИЧ\nРезультат отрицательный", "ocr", 90.0,
                     engine_texts={"rapidocr": ["Анализ крови на ВИЧ\npH 20"]})
        ed = ExtractedDoc("hiv.pdf", [p])
        docs = DocumentParser().parse_many("hiv.pdf", ed)
        self.assertEqual(docs[0].doc_type, "inf")
        s = summary(judge_case(docs, {"hiv.pdf": ed}))
        self.assertEqual((s["total"], s["service_total"]), (0, 0))

    def test_ophthalmologist_and_venous_continuation_are_classified(self):
        parser = DocumentParser()
        eye = ExtractedDoc("eye.pdf", [PageText(
            1, "Профиль: Офтальмология\nЖалобы: нет\nНаблюдение офтальмологом", "ocr", 92.0)])
        self.assertEqual(parser.parse_many("eye.pdf", eye)[0].doc_type, "oft")
        cont = ExtractedDoc("veins.pdf", [PageText(
            1, "Клапаны явно состоятельны. Малая подкожная вена проходима. "
               "Глубокие вены проходимы. Явной патологии венозной системы не выявлено.", "ocr", 87.0)])
        self.assertEqual(parser.parse_many("veins.pdf", cont)[0].doc_type, "uzdg")

    def test_easyocr_noisy_labels_are_read_without_silent_confirmation(self):
        # Типичные ошибки кириллической модели: «Капий», «ннтритов»,
        # «Отрннательно». Это реальные OCR-варианты, а не исправление значения.
        easy_bio = ("ГлЮкоза 5.27 4.6-6.4 ммоль/л\n"
                    "Капий 5.44 3.5 5.3\n"
                    "Натрий\n147.8 135-148 ммоль/л")
        parsed = DocumentParser()._parse_lines(easy_bio, ANALYTES, "bio.pdf", 1)
        self.assertEqual(parsed["калий"].value, 5.44)
        self.assertEqual(parsed["глюкоза"].value, 5.27)
        easy_urine = ("Бактернн отр\n"
                      "Исслсцованнс уроння ннтритов Маuв Отрннательна\n"
                      "Эрнтроцнты 8-10 10^3/мл")
        urine = DocumentParser()._parse_lines(easy_urine, URINE_ANALYTES, "urine.pdf", 1)
        self.assertEqual(urine["моча: нитриты"].qualitative, "отрицательно")
        self.assertEqual(urine["моча: бактерии"].qualitative, "отрицательно")

    def test_easyocr_fourth_voice_resolves_majority_and_keeps_dissent_visible(self):
        # Было 3 мнения: Tesseract 5.444 против Rapids/Paddle5.44 -> CHECK.
        # EasyOCR читает5.44: 3 из4 — строгое большинство, строка подтверждена.
        verdict = judge_page({
            "tesseract": ["Калий 5.444 ммоль/л 3.5-5.3"],
            "rapidocr": ["Калий 5.44 3.5-5.3"],
            "paddleocr": ["Калий 5.44 3.5-5.3"],
            "easyocr": ["Капий 5.44 3.5 5.3"],
        }, ANALYTES)["калий"]
        self.assertEqual(verdict.status, OK, verdict.reasons)
        self.assertEqual(verdict.values["easyocr"], "5.44")
        self.assertTrue(any("большинство 3 из 4" in r for r in verdict.reasons), verdict.reasons)
        # При равной ничьей 2:2 большинства нет.
        tie = judge_page({
            "tesseract": ["Калий 5.444 3.5-5.3"],
            "rapidocr": ["Калий 5.44 3.5-5.3"],
            "paddleocr": ["Калий 5.44 3.5-5.3"],
            "easyocr": ["Калий 5.444 3.5-5.3"],
        }, ANALYTES)["калий"]
        self.assertEqual(tie.status, CHECK)

    def test_easyocr_second_voice_confirms_urine_nitrites(self):
        verdict = judge_page({
            "tesseract": ["Биоматериал: Моча"],
            "rapidocr": ["Исследование уровня нитритов в моче\nОтрицательно"],
            "paddleocr": ["Общий анализ мочи\nЛейкоциты 6-8"],
            "easyocr": ["Исслсцованнс уроння ннтритов Маuв Отрннательна"],
        }, URINE_ANALYTES)["моча: нитриты"]
        self.assertEqual(verdict.status, OK, verdict.reasons)
        self.assertEqual(verdict.values["easyocr"], "отрицательно")


if __name__ == "__main__":
    unittest.main()
