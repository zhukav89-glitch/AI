# -*- coding: utf-8 -*-
"""Регрессии отчёта 46: цифровые PDF, составной инфекционный бланк, ОАМ, правила."""
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preop_check"))
from analyzer import analyze_case
from doc_summary import infection_summary, urine_culture_summary
from parser import DocumentParser, PatientCard  # noqa: E402
from report import ReportBuilder  # noqa: E402
from rules import BASE, DIRECTION, applicable_rules
from text_extractor import ExtractedDoc, PageText
from validator import validate_doc, validate_finding


class Report46ImprovementsTests(unittest.TestCase):
    def setUp(self):
        self.parser = DocumentParser()

    def doc(self, text, source="text_layer"):
        return self.parser.parse("doc.pdf", ExtractedDoc("doc.pdf", [PageText(1, text, source)]))

    def test_digital_reports_classified_and_dates_extracted(self):
        culture = self.doc(
            "22.12.2026 13:54\nСВЕДЕНИЯ О ПАЦИЕНТЕ\n"
            "НАИМЕНОВАНИЕ ИССЛЕДОВАНИЯ\nПосев мочи на стерильность с определением "
            "чувствительности к антибиотикам\nРЕЗУЛЬТАТ:\n"
            "Дата готовности результата: 24.12.2026\n"
            "[1] Роста аэробных и факультативно-анаэробных микроорганизмов не обнаружено\n")
        self.assertEqual((culture.doc_type, culture.exam_date), ("urine_culture", date(2026, 12, 24)))
        self.assertEqual(urine_culture_summary(culture.text), "Посев мочи: Роста аэробных и факультативно-анаэробных микроорганизмов не обнаружено")

        ferro = self.doc(
            "Дата забора: 21.12.2026 11:15:10\nРЕЗУЛЬТАТЫ ИССЛЕДОВАНИЙ\n"
            "Вид исследования: ИХЛА\nУровень ферритина в крови\n210,64\nНг/мл\n22 - 346\n"
            "Витамин B12\n486,66\nпг/мл\n180-916\nФолиевая кислота\n9,12\nНг/мл\n3,20-19,60\n")
        self.assertEqual(ferro.doc_type, "ferritin")
        self.assertIn("b12", ferro.extra_types)
        self.assertEqual(ferro.exam_date, date(2026, 12, 21))

        xray = self.doc(
            "Дата и время проведения исследования: 22.12.2026 11:22\n"
            "Вид исследования: Рентгенография легких цифровая/1 проекция\n"
            "ЗАКЛЮЧЕНИЕ:\nНа момент исследования легкие без очаговых изменений.\n")
        self.assertEqual((xray.doc_type, xray.exam_date), ("flg", date(2026, 12, 22)))

    def test_ct_two_pages_one_document_and_not_uzi_but_shown_as_alternative(self):
        p1 = PageText(
            1, "Дата и время проведения исследования: 16.12.2026 16:00\n"
               "Вид исследования: Компьютерная томография забрюшинного пространства\n"
               "ЗАКЛЮЧЕНИЕ:\nконкремент верхней трети стентированного левого мочеточника.\n",
            "text_layer")
        p2 = PageText(2, "ДОКУМЕНТ ПОДПИСАН ЭЛЕКТРОННОЙ ПОДПИСЬЮ\nВладелец: Врач\n"
                         "Действителен: с 21.10.2026 по 21.10.2027\n"
                         "ООО Клиника Эксперт Иркутск, улица Кожова, телефон регистратуры\n"
                         "Лицензия на медицинскую деятельность, онлайн консультации\n"
                         "Заключение является предварительным и интерпретируется врачом\n", "text_layer")
        ed = ExtractedDoc("ct.pdf", [p1, p2])
        docs = self.parser.parse_many("ct.pdf", ed)
        self.assertEqual(len(docs), 1)
        ct = docs[0]
        self.assertEqual((ct.doc_type, ct.exam_date, ct.source_pages), ("kt", date(2026, 12, 16), [1, 2]))
        rule = next(r for r in DIRECTION if r.order == "2.1.5")
        result = analyze_case([ct], [rule], date(2026, 12, 30)).rule_results[0]
        self.assertEqual(result.found, "Не найдено")  # КТ не равно УЗИ
        self.assertIn("КТ забрюшинного пространства от 16.12.2026", result.date_status)
        self.assertIn("решает врач", result.date_status)

    def test_text_layer_infection_page_gives_both_syphilis_and_viral_markers(self):
        page1 = (
            "\n21.12.2026 14:01\nСВЕДЕНИЯ О ПАЦИЕНТЕ\nРЕЗУЛЬТАТЫ ИССЛЕДОВАНИЙ\n"
            "Диагностика сифилиса\nАнтитела к Treponema pallidum суммарные\nОтрицательный\n"
            "22.12.2026\nВирусные гепатиты\n"
            "Hbs антиген вируса гепатита В (HbsAg), качественное определение\nОтрицательный\n"
            "Антитела суммарные к вирусу гепатита С (anti-HCV IgG+IgM)\nОтрицательный\n22.12.2026\n")
        page2 = (
            "\n21.12.2026 14:01\nСВЕДЕНИЯ О ПАЦИЕНТЕ\nРЕЗУЛЬТАТЫ ИССЛЕДОВАНИЙ\n"
            "Отрицательный\n22.12.2026\nТест-система для выявления антигена\n"
            "Дата выдачи: 22.12.2026\nАнтитела к ВИЧ (HIV) 1, 2 типа и антиген р24\n")
        ed = ExtractedDoc("infections.pdf", [PageText(1, page1, "text_layer"), PageText(2, page2, "text_layer")])
        docs = self.parser.parse_many("infections.pdf", ed)
        self.assertEqual([(d.doc_type, d.extra_types, d.exam_date) for d in docs],
                         [("sif", ["inf"], date(2026, 12, 21)), ("inf", [], date(2026, 12, 21))])
        summary = infection_summary(page1)
        self.assertIn("HBsAg: отрицательно", summary)
        self.assertIn("Anti-HCV: отрицательно", summary)
        rule = next(r for r in BASE if r.order == "1.7")
        result = analyze_case(docs, [rule], date(2026, 12, 30)).rule_results[0]
        self.assertEqual(result.found, "Найдено")
        self.assertEqual(result.exam_date, date(2026, 12, 21))
        self.assertIn("ВИЧ: отрицательно", result.summary)
        self.assertNotIn("не найден", result.summary)

    def test_digital_urine_all_missing_values_and_microscopy_visible(self):
        text = (
            "Дата забора: 22.12.2026 10:28:21\nОбщий анализ мочи\n"
            "Глюкоза\n0,00\nммоль/л\n<2.8\nБелок\n0,20\nг/л\n0.00-0.11\n"
            "Билирубин\n0\nмкмоль/л\n0,00-0,02\nУробилиноген\n0\nмкмоль/л\nменее 34\n"
            "Кислотность\n5,50\nед\n5.0-8.0\nУдельный вес\n>1.030\nед\n1.002-1.035\n"
            "Эритроциты\n10,00\nмг/л\n0\nКетоновые тела\n0,00\nммоль/л\nменее 1\n"
            "Нитриты\nотсутствуют\nотсутствуют\n"
            "Микроскопия осадка мочи\nЭпителий плоский\n2\nв п/зр\n0-3\n"
            "Лейкоциты (визуально)\n8\nв п/зр\n0-6\n"
            "Эритроциты неизмененные\n450\nв п/зр\n0-1\n"
            "Эритроциты измененные\n50\nв п/зр\n<0\n"
            "Слизь\nнебольшое\nв п/зр\nне обнаружено\n"
            "Соли\nне обнаружено\nв п/зр\nне обнаружено\n"
            "Бактерии\nнебольшое\nв п/зр\nне обнаружено\n")
        d = self.doc(text)
        validate_doc(d, date(2026, 12, 30))
        vals = {f.analyte: f for f in d.findings}
        for f in d.findings:
            validate_finding(f, 90)
        self.assertEqual(vals["моча: pH"].value, 5.5)
        self.assertEqual(vals["моча: удельный вес"].comparator, ">")
        self.assertEqual(vals["моча: удельный вес"].fmt(), ">1,03")
        self.assertEqual(vals["моча: нитриты"].qualitative, "отрицательно")
        self.assertEqual(vals["моча: уробилиноген"].ref_high, 34)
        self.assertEqual(vals["моча: кетоны"].ref_high, 1)
        self.assertEqual(vals["моча: эпителиальные клетки"].value, 2)
        self.assertEqual(vals["моча: эритроциты"].unit, "мг/л")
        self.assertEqual(vals["моча: эритроциты неизменённые"].value, 450)
        self.assertEqual(vals["моча: эритроциты изменённые"].value, 50)
        self.assertEqual(vals["моча: бактерии"].qualitative, "небольшое")
        self.assertEqual(vals["моча: слизь"].qualitative, "небольшое")
        rule = next(r for r in BASE if r.order == "1.2")
        analysis = analyze_case([d], [rule], date(2026, 12, 30))
        rr = analysis.rule_results[0]
        deviations = "\n".join(rr.deviations)
        self.assertIn("эритроциты неизменённые: 450 ВЫШЕ нормы 0–1", deviations)
        self.assertIn("эритроциты изменённые: 50 ВЫШЕ верхней границы 0", deviations)
        self.assertIn("бактерии: небольшое", deviations)
        self.assertNotIn("бактерии: не обнаружено", deviations)
        no_ref = "\n".join(rr.no_reference)
        self.assertIn("удельный вес: >1,03 (пороговое значение", no_ref)
        self.assertNotIn("удельный вес: норма", deviations)
        md = ReportBuilder().build_markdown(
            PatientCard(age=38, sex="Муж"), "урология", "", "", date(2026, 12, 30), [],
            analysis, [], surgery_date_auto=False,
        )
        self.assertIn("моча: удельный вес: сверить (пороговое значение)", md)
        self.assertNotIn("удельный вес: норма", md)

    def test_psa_rule_not_applied_to_man_under_45(self):
        young = {r.order for r in applicable_rules("урология", 38, "Муж", ["тромбозы"])}
        older = {r.order for r in applicable_rules("урология", 46, "Муж", ["тромбозы"])}
        self.assertNotIn("2.2.1", young)
        self.assertIn("2.2.2", young)
        self.assertIn("2.2.1", older)
        self.assertNotIn("3.1", young)
        self.assertIn("3.1", {r.order for r in applicable_rules("урология", 61, "Муж", [])})


if __name__ == "__main__":
    unittest.main()
