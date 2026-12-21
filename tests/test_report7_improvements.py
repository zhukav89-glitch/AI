import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

from doc_summary import infection_summary, group_summary, syphilis_summary  # noqa: E402
from parser import DocumentParser  # noqa: E402
from settings import Settings  # noqa: E402
from text_extractor import ExtractedDoc, PageText  # noqa: E402


def page(number, text, source="text_layer"):
    return PageText(number, text, source)


class Report7ImprovementsTests(unittest.TestCase):
    def test_default_page_limit_covers_25_page_scan(self):
        self.assertGreaterEqual(Settings().max_pdf_pages, 25)
        self.assertGreaterEqual(Settings().max_pdf_pages, 30)

    def test_urine_abbreviated_qualitative_results_are_recognized(self):
        text = """Общий анализ мочи
Глюкоза (GLU) норм. ммоль/л норм. Норм 20.04.2026
Билирубин (BIL) отриц. мкмоль/л отриц. Норм 20.04.2026
Эритроциты (BLD) отриц. эритр./мкл отриц. Норм 20.04.2026
Кетоны (КЕТ) отриц. ммоль/л отриц. Норм 20.04.2026
Нитрит (NIT) отриц. _ отриц. Норм 20.04.2026
Лейкоциты (LEU) отриц. лейк./мкл отриц. Норм 20.04.2026
"""
        doc = DocumentParser().parse("urine.pdf", ExtractedDoc("urine.pdf", [page(1, text, "ocr")]))
        values = {f.analyte: f for f in doc.findings}
        self.assertEqual(values["моча: глюкоза"].qualitative, "норма")
        for name in ("билирубин", "эритроциты", "кетоны", "нитриты", "лейкоциты"):
            self.assertEqual(values["моча: " + name].qualitative, "отрицательно", name)

    def test_anamnesis_denial_does_not_classify_consult_as_infection(self):
        text = """Прием (осмотр, консультация) врача-уролога первичный
Жалобы: нет.
АНАМНЕЗ ЖИЗНИ:
Туберкулез, ВИЧ, гепатиты, венерические заболевания: отрицает
        """
        doc = DocumentParser().parse("urolog.pdf", ExtractedDoc("urolog.pdf", [page(1, text)]))
        self.assertEqual(doc.doc_type, "urol")
        self.assertNotEqual(doc.doc_type, "ter")

    def test_consultation_keeps_embedded_lab_attachments(self):
        marker = "ООО «КЛИНИКА ЭКСПЕРТ НОВОСИБИРСК»\nАдрес юридический: тест\n"
        p1 = page(1, "Прием (осмотр, консультация) врача-терапевта первичный\nЖалобы: нет.\nДата осмотра: 24.04.2026\n")
        bio = marker + ("Биохимические исследования\nНаименование\nРезультат\nЕд.изм.\nНорма\nФлаг\nДата\n"
                        "АСТ (ACT)\n34.70\nЕ/л\n0-35\nНорм\n16.04.2026 14:29:26\n")
        oak = marker + ("Общий анализ крови\nНаименование\nРезультат\nЕд.изм.\nНорма\nФлаг\nДата\n"
                        "Лейкоциты (WBC)\n7.10\n10*9/л\n4-10\nНорм\n16.04.2026 12:56:34\n"
                        "Гемоглобин (HGB)\n149.00\nг/л\n130-160\nНорм\n16.04.2026 12:56:34\n")
        oam = marker + ("Общий анализ мочи\nНаименование\nРезультат\nЕд.изм.\nНорма\nФлаг\nДата\n"
                        "Глюкоза (GLU) норм. ммоль/л норм. Норм 20.04.2026\n"
                        "Кетоны (КЕТ) отриц. ммоль/л отриц. Норм 20.04.2026\n")
        ed = ExtractedDoc("consult-with-labs.pdf",
                          [p1, page(2, bio), page(3, oak), page(4, oam)])
        parts = DocumentParser().parse_many("consult-with-labs.pdf", ed)
        types = [p.doc_type for p in parts]
        self.assertEqual(types[0], "ter")
        self.assertIn("bio", types)
        self.assertIn("oak", types)
        self.assertIn("oam", types)
        oak_doc = next(p for p in parts if p.doc_type == "oak")
        self.assertGreaterEqual(len(oak_doc.findings), 2)
        self.assertTrue(any("вложение" in p.name for p in parts[1:]))
        self.assertEqual(next(p for p in parts if p.doc_type == "oak").exam_date.strftime("%d.%m.%Y"), "16.04.2026")

    def test_infection_summary_handles_wrapped_cyrillic_latin_marker_and_no_denial(self):
        text = """ВИЧ-Комбо (АТ к HIV1/HIV2 + антиген)(59092) не
обнаружено
HВsAg (антиген "s" вируса гепатита
В)(59070)
не
обнаружено
АТ к Treponema pallidum (IgG+IgM)(38812)
не
обнаружено
Врач: Иванов
АНАМНЕЗ ЖИЗНИ:
Туберкулез, ВИЧ, гепатиты, венерические заболевания: отрицает
РЕКОМЕНДАЦИИ:
Определение суммарных антител anti-HCV к вирусу гепатита С
"""
        value = infection_summary(text)
        self.assertIn("ВИЧ: отрицательно", value)
        self.assertIn("HBsAg: отрицательно", value)
        self.assertNotIn("Anti-HCV", value)
        self.assertEqual(syphilis_summary(text), "Treponema pallidum: отрицательно")
        self.assertEqual(infection_summary("Туберкулез, ВИЧ, гепатиты: отрицает"), "")

    def test_group_summary_with_lab_codes(self):
        text = """Группа крови(38767)
B(III)
Норм 20.04.2026
Резус фактор RH1(D)(38768)
положительный (+)
Норм 20.04.2026
"""
        value = group_summary(text)
        self.assertIn("Группа крови: B(III)", value)
        self.assertIn("Резус-фактор: положительный (+)", value)
        self.assertNotIn("RH1", value)

    def test_summary_continues_across_page_marker(self):
        from doc_summary import therapist_summary
        text = """Толерантность к оперативному лечению: на момент осмотра к оперативному лечению
толерантен, необходимо предоставить анализ
[стр. 10]
врачу/врачу приемного покоя, контроль фибриногена и МНО
Врач:
"""
        value = therapist_summary(text)
        self.assertIn("врачу/врачу приемного покоя", value)
        self.assertNotIn("[стр.", value)


if __name__ == "__main__":
    unittest.main()
