"""python tests/test_report41_regressions.py — разбор нового формата ЛИС."""
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preop_check"))

from analyzer import analyze_case  # noqa: E402
from doc_summary import group_summary, infection_summary  # noqa: E402
from parser import DocumentParser  # noqa: E402
from rules import BASE  # noqa: E402
from text_extractor import ExtractedDoc, PageText  # noqa: E402


def parse_text(name, text, source="text_layer"):
    return DocumentParser().parse_many(
        name, ExtractedDoc(name, [PageText(1, text, source, None)]))


class Report41Regressions(unittest.TestCase):
    def test_gynecology_consult_with_denials_is_not_misclassified_as_therapist(self):
        text = (
            "ООО КЛИНИКА ЭКСПЕРТ ИРКУТСК\n"
            "Прием (осмотр, консультация) врача-акушера-гинеколога первичный/руководителя\n"
            "Дата осмотра:\n30.10.2026\nЖАЛОБЫ:\nмежменструальные выделения\n"
            "АНАМНЕЗ ЗАБОЛЕВАНИЯ:\n"
            "Туберкулез, ВИЧ, гепатиты, венерические заболевания: отрицает\n"
            "ДИАГНОЗ Окончательный:\nОсновной: Код МКБ N84.0, Полип тела матки.\n"
            "РЕКОМЕНДАЦИИ:\nКонсультации специалистов:\n"
            "Прием (осмотр, консультация) врача-терапевта перед оперативным лечением\n"
        )
        docs = parse_text("гинеколог.pdf", text)
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0].doc_type, "gyn")
        ter_rule = next(r for r in BASE if r.rule_id == "BASE_1_10")
        rr = analyze_case(docs, [ter_rule], date(2026, 12, 26)).rule_results[0]
        self.assertEqual(rr.found, "Не найдено")

    def test_hgb_hemoglobin_line_is_extracted_but_mchc_is_not_hemoglobin(self):
        text = (
            "Общий анализ крови\n"
            "HGB - концентрация гемоглобина\n124,00\nг/л\n120-155\n"
            "MCHC - средняя концентрация гемоглобина в эритроците\n"
            "327,00\nг/л\n300-380\n"
            "RBC - количество эритроцитов\n4,15\n10^12/л\n3,80-5,10\n"
        )
        docs = parse_text("ОАК.PDF", text)
        vals = {f.analyte: f for d in docs for f in d.findings}
        self.assertIn("гемоглобин", vals)
        self.assertEqual(vals["гемоглобин"].value_raw, "124,00")
        self.assertEqual(vals["гемоглобин"].unit, "г/л")
        self.assertEqual((vals["гемоглобин"].ref_low, vals["гемоглобин"].ref_high),
                         (120.0, 155.0))

    def test_group_summary_new_lis_format(self):
        text = """Определение группы крови, резус принадлежности и непрямая проба Кумбса (скрининг)
Определение группы крови по
системе АВ0
III (Bα) (третья)
Определение резус фактора
(Rh) (+) положительный
Rh (C,D,E,c,e) - фенотипирование
CcDee
Определение антигенов системы Kell
Kell (-) отрицательный
Проба Кумбса непрямая (скрининг)
отрицательный
"""
        value = group_summary(text)
        self.assertIn("Группа крови: III (Bα) (третья)", value)
        self.assertIn("Резус-фактор: положительный (+)", value)
        self.assertIn("Фенотип: CcDee", value)
        self.assertIn("Kell: отрицательный", value)
        self.assertIn("Проба Кумбса: отрицательный", value)
        self.assertNotIn("Определение", value)

    def test_infection_table_value_after_marker_or_before_description(self):
        hepatitis = """Hbs антиген вируса
гепатита В (HbsAg),
качественное
определение
(венозная
кровь)
Отрицательный
_
01.12.2026
  Отрицательный (тест-система В-1155 "ДС - ИФА - HBsAg")
Антитела суммарные к
вирусу гепатита С
(anti-HCV IgG+IgМ)
(венозная
кровь)
Отрицательный
"""
        value = infection_summary(hepatitis)
        self.assertIn("HBsAg: отрицательно", value)
        self.assertIn("Anti-HCV: отрицательно", value)
        hiv = """Отрицательный
01.12.2026
Тест-система для выявления антител
Антитела к ВИЧ (HIV) 1, 2 типа и
антиген р24
"""
        self.assertIn("ВИЧ: отрицательно", infection_summary(hiv))


if __name__ == "__main__":
    unittest.main()
