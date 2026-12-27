import pathlib
import sys
import unittest
from datetime import date

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

from analyzer import analyze_case  # noqa: E402
from doc_summary import (  # noqa: E402
    anesthesia_summary, ecg_summary, group_summary, infection_summary,
    summarize_document, syphilis_summary, therapist_summary,
)
from parser import Document, PatientCard  # noqa: E402
from report import ReportBuilder  # noqa: E402
from rules import BASE  # noqa: E402

GRP = """Биохимические исследования
Группа крови
B(III)
Резус фактор
D- положительный
Фенотипирование эритроцитов
С;с;e;е; Kell: -
(отрицательный)
Аллоиммунные
антиэритроцитарные антитела
не обнаружены
"""

INF = """Анализ крови на сифилис
Антитела к Treponema отрицательно =
pallidum (суммарные.)
Анализ крови на ВИЧ
Антиген к ВИЧ (методом ИФА) |отрицательный ~ отрицательно
Анализ крови на гепатиты
Гепатит В (HBsAg) отрицательный. не обнаружен
Анти-Н®соге IgG отрицательный не обнаружен
(антитела класса G к ядерному антигену гепатита В)
Гепатит С (anti-HCV) отрицательный не обнаружен
"""

ECG = """ЭКГ
Ритм: синусовый.
Частота сокращений: 84 уд./мин.
ЭОС: отклонена влево.
ЗАКЛЮЧЕНИЕ;
Ритм синусовый, 84 уд/мин.
Незначительные изменения миокарда.
Врач ФД И.И.
Уважаемые пациенты! Результаты исследования не являются диагнозом.
"""

THERAPIST = """Прием (осмотр, консультация) врача-терапевта первичный
Дата осмотра:
24.04.2026
Толерантность к оперативному лечению: на момент осмотра противопоказаний к
оперативному лечению не выявлено, предоставить результат мазка на флору лечащему
врачу, забор от 24.04.26 - в работе
Врач:
Иванова И.И.
"""

ANES = """Первичный осмотр анестезиолога
Заключение
К проведению анестезиологического пособия противопоказаний нет . Риск развития
ВТЭО 4 балла (отеки, возраст. ИМТ., объем оперативного вмешательства).
Эластичное бинтование нижних конечностей: Да
Противопоказания для анестезии: Нет
Степень операционно-анестезиологического риска по ASA: II
Планируется: ТВА.
Врач
анестезиолог:
"""


class DocSummaryTests(unittest.TestCase):
    def test_group_blood(self):
        value = group_summary(GRP)
        self.assertIn("Группа крови: B(III)", value)
        self.assertIn("Резус-фактор: D- положительный", value)
        self.assertIn("Kell: -", value)
        self.assertIn("(отрицательный)", value)
        self.assertIn("Аллоиммунные антитела: не обнаружены", value)

    def test_group_phenotype_uses_result_not_service_antigen_list(self):
        text = ("A12.05.007.001.01 Определение фенотипа эритроцитов по антигенам "
                "С, с, Е, e, К\nФЕНОТИПИРОВАНИЕ ЭРИТРОЦИТОВ\nФенотип ССее K(-\n"
                "Аллоиммунные антиэритроцитарные антитела (в не обнаружено")
        value = group_summary(text)
        self.assertIn("Фенотип: ССее K(-", value)
        self.assertNotIn("по антигенам", value)

    def test_group_phenotype_skips_per_antigen_lines(self):
        text = ("Определение фенотипа эритроцитов по антигенам С, с, Е, e, К\n"
                "ФЕНОТИПИРОВАНИЕ ЭРИТРОЦИТОВ\nАнтиген С ОБНАРУЖЕНО\n"
                "Антиген е ОБНАРУЖЕНО\nФенотип ССее K(-\n")
        value = group_summary(text)
        self.assertEqual(value, "Фенотип: ССее K(-")

    def test_infections(self):
        value = infection_summary(INF)
        self.assertIn("ВИЧ: отрицательно", value)
        self.assertIn("HBsAg: отрицательно", value)
        self.assertIn("Anti-HBcore IgG: отрицательно", value)
        self.assertIn("Anti-HCV: отрицательно", value)

    def test_syphilis_split_ocr_line(self):
        value = syphilis_summary(INF)
        self.assertIn("Treponema pallidum: отрицательно", value)

    def test_ecg_conclusion(self):
        value = ecg_summary(ECG)
        self.assertIn("Ритм синусовый, 84 уд/мин", value)
        self.assertIn("Незначительные изменения миокарда", value)
        self.assertNotIn("Уважаемые", value)

    def test_therapist_conclusion_not_cut_at_lowercase_vrachu(self):
        value = therapist_summary(THERAPIST)
        self.assertIn("противопоказаний к оперативному лечению не выявлено", value)
        self.assertIn("врачу, забор от 24.04.26 - в работе", value)
        self.assertNotIn("Иванова", value)

    def test_anesthesia_conclusion_and_fields(self):
        value = anesthesia_summary(ANES)
        self.assertIn("противопоказаний нет", value)
        self.assertIn("Риск развития ВТЭО 4 балла", value)
        self.assertIn("Противопоказания для анестезии: Нет", value)
        self.assertIn("ASA: II", value)
        self.assertIn("Планируется: ТВА", value)
        self.assertNotIn("анестезиолог:", value)

    def test_generic_document_summary(self):
        text = "Ультразвуковое исследование\nИнструментальное заключение: Без патологии.\nРекомендации: наблюдение"
        value = summarize_document("uzi", text)
        self.assertIn("Без патологии", value)
        self.assertNotIn("наблюдение", value)

    def test_generic_conclusion_drops_ocr_noise_and_referral_tail(self):
        text = ("Маммография\nЗаключение: Выраженный дифффузный фиброаденоматоз. "
                "Категория по BI-RADS- 0. Плотность по АСВ: тип D. "
                "MEE oa | УЗИ молочных желёз (дообследование) fro >, и BE Mew of")
        value = summarize_document("mammo", text)
        self.assertIn("BI-RADS", value)
        self.assertIn("тип D", value)
        self.assertIn("диффузный фиброаденоматоз", value)
        self.assertNotIn(" /", value)
        for noise in ("MEE", "fro", "Mew", "УЗИ молочных желёз", "дообследование"):
            self.assertNotIn(noise, value)

    def test_generic_conclusion_drops_appended_ultrasound_disclaimer(self):
        text = ("УЗДС вен нижних конечностей\n"
                "Заключение: Начальные проявления варикозной болезни н\\к в бассейне БПВ на голени.\n"
                "Важно: Заключение УЗИ не является диагнозом и требует консультации врача.\n")
        value = summarize_document("uzdg", text)
        self.assertIn("варикозной болезни н/к", value)
        self.assertNotIn("Важно", value)
        self.assertNotIn("не является диагнозом", value)

    def test_therapist_summary_stops_before_service_plan(self):
        text = (THERAPIST
                + "\nЗаключение: ) Определение фенотипа по антигенам.\n"
                + "Цитологическое исследование микропрепарата шейки матки.\n"
                + "Инструментальная диагностика: Расшифровка электрокардиограммы.\n"
                + "Лечение: Немедикаментозное лечение: Режим: Амбулаторный.\n")
        value = therapist_summary(text)
        self.assertIn("Толерантность к оперативному лечению", value)
        self.assertIn("забор от 24.04.26 - в работе", value)
        for noise in ("Определение фенотипа", "Цитологическое исследование",
                      "Инструментальная диагностика", "Амбулаторный"):
            self.assertNotIn(noise, value)

    def test_bca_conclusion_keeps_acb_and_ecst_abbreviations(self):
        text = ("Дуплекс БЦА\nЗаключение: Атеросклероз БЦА. ACB в синусе правой ОСА "
                "(стеноз 21-25 % по ECST). Скоростные показатели в пределах нормы.")
        value = summarize_document("bca", text)
        self.assertIn("ACB", value)
        self.assertIn("ECST", value)
        self.assertIn("стеноз 21-25 %", value)


class TableShowsDocumentDataTests(unittest.TestCase):
    def test_data_present_even_if_expired_or_not_regulated(self):
        docs = [
            Document("grp.pdf", doc_type="grp", text=GRP, source="text_layer",
                     exam_date=date(2026, 4, 24)),
            Document("inf.pdf", doc_type="inf", text=INF, source="ocr",
                     exam_date=date(2026, 4, 10)),
            Document("sif.pdf", doc_type="sif", text=INF, source="ocr",
                     exam_date=date(2026, 4, 10)),
            Document("ekg.pdf", doc_type="ekg", text=ECG, source="ocr",
                     exam_date=date(2026, 4, 21)),
            Document("ter.pdf", doc_type="ter", text=THERAPIST, source="text_layer",
                     exam_date=date(2026, 4, 24)),
            Document("anes.pdf", doc_type="anes", text=ANES, source="text_layer",
                     exam_date=date(2026, 4, 24)),
        ]
        orders = {"1.6", "1.7", "1.8", "1.9", "1.10", "1.11"}
        rules = [rule for rule in BASE if rule.order in orders]
        analysis = analyze_case(docs, rules, date(2026, 12, 21))
        by_order = {rr.rule.order: rr for rr in analysis.rule_results}
        self.assertTrue(all(rr.summary for rr in analysis.rule_results))
        self.assertEqual(by_order["1.6"].date_status, "Не регламентирован")
        self.assertTrue(by_order["1.7"].date_status.startswith("Просрочено"))

        md = ReportBuilder().build_markdown(
            PatientCard(age=43, sex="Жен"), "", "", "", date(2026, 12, 21), [],
            analysis, [], surgery_date_auto=False,
        )
        rows = {line.split("|")[1].strip(): line for line in md.splitlines()
                if line.startswith("| ") and line.count("|") >= 11}
        for order in sorted(orders):
            self.assertIn(order, rows)
        self.assertIn("Не регламентирован", rows["1.6"])
        self.assertIn("Группа крови: B(III)", rows["1.6"])
        self.assertIn("ВИЧ: отрицательно", rows["1.7"])
        self.assertIn("Просрочено", rows["1.7"])
        self.assertIn("Treponema pallidum: отрицательно", rows["1.8"])
        self.assertIn("Ритм синусовый, 84 уд/мин", rows["1.9"])
        self.assertIn("противопоказаний к оперативному лечению не выявлено", rows["1.10"])
        self.assertIn("ASA: II", rows["1.11"])
        # В столбце «Распознавание» теперь есть источник, а не просто «—».
        self.assertIn("Текстовый слой: не гарантия точности", rows["1.10"])
        self.assertIn("OCR: проверить по оригиналу", rows["1.9"])
        self.assertIn("- Возраст на дату аудита:", md)
        self.assertIn("- Дата аудита: **21.12.2026**", md)
        self.assertIn("**3. Просрочено к дате аудита", md)
        self.assertNotIn("Дата операции", md)

    def test_infection_requirement_partial_when_anti_hcv_not_found(self):
        doc = Document("inf.pdf", doc_type="inf", text=(
            "Анализ крови на ВИЧ\nДата взятия материала: 20.04.2026\n"
            "Антитела к ВИЧ не обнаружено\nHBsAg не обнаружено\n"),
            source="text_layer", exam_date=date(2026, 4, 20))
        rule = next(r for r in BASE if r.rule_id == "BASE_1_7")
        analysis = analyze_case([doc], [rule], date(2026, 12, 26))
        rr = analysis.rule_results[0]
        self.assertEqual(rr.found, "Частично (нет: Anti-HCV)")
        self.assertIn("Anti-HCV: не найден", rr.summary)


if __name__ == "__main__":
    unittest.main()
