import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

from doc_summary import group_summary, summarize_document  # noqa: E402
from parser import DocumentParser  # noqa: E402
from text_extractor import ExtractedDoc, PageText  # noqa: E402


class Report8ImprovementsTests(unittest.TestCase):
    def setUp(self):
        self.parser = DocumentParser()

    def _parse(self, text):
        return self.parser.parse("lab.pdf", ExtractedDoc("lab.pdf", [PageText(1, text, "text_layer")]))

    def test_colon_reference_ranges_in_lab_table(self):
        text = """Общий анализ крови
Лейкоциты (WBC)
7.10
10*9/л
4:10
Норм
Гемоглобин (HGB)
149.00
г/л
130:160
Норм
Биохимические исследования
АЛТ (ALT)
47.80
Е/л
0:45
Повыш
Креатинин
133.56
мкмоль/л
61,6:114,4
Повыш
"""
        # каждый показатель начинается собственным заголовком/именем;
        # для теста достаточно одного анализа, но проверим несколько типов
        oak = self._parse("Общий анализ крови\n" + text.split("Общий анализ крови\n", 1)[1])
        values = {f.analyte: f for f in oak.findings}
        self.assertEqual(values["лейкоциты"].value, 7.1)
        self.assertEqual((values["лейкоциты"].ref_low, values["лейкоциты"].ref_high), (4.0, 10.0))
        self.assertTrue(values["лейкоциты"].in_range)

    def test_colon_reference_above_range_flags_deviation(self):
        text = """Биохимические исследования
АЛТ (ALT)
47.80
Е/л
0:45
Повыш
Креатинин
133.56
мкмоль/л
61,6:114,4
Повыш
"""
        doc = self._parse(text)
        values = {f.analyte: f for f in doc.findings}
        self.assertEqual((values["алт"].ref_low, values["алт"].ref_high), (0.0, 45.0))
        self.assertFalse(values["алт"].in_range)
        self.assertEqual((values["креатинин"].ref_low, values["креатинин"].ref_high), (61.6, 114.4))
        self.assertFalse(values["креатинин"].in_range)

    def test_time_is_not_reference_range(self):
        self.assertEqual(self.parser._parse_ref("Норм 16.04.2026 14:29:26"), (None, None))
        self.assertEqual(self.parser._parse_ref("Норм 16.04.2026 14:29"), (None, None))
        self.assertEqual(self.parser._parse_ref("4:10"), (4.0, 10.0))
        self.assertEqual(self.parser._parse_ref("61,6:114,4"), (61.6, 114.4))

    def test_group_antibody_fragment_cleaned(self):
        text = """Группа крови: B(III)
Резус-фактор: положительный (+)
Фенотип: по антигенам С, с, Е, e, К;
Аллоиммунные антиэритроцитарные антитела
(в непрямом антиглобулиновом тесте) не обнаружено
"""
        value = group_summary(text)
        self.assertIn("Аллоиммунные антитела: не обнаружено", value)
        self.assertNotIn("(в", value)

    def test_long_conclusion_kept_beyond_900_chars(self):
        # заключение длиннее прежнего ограничения; последняя фраза должна остаться
        line = "Описание структур сердца и клапанов без существенных изменений. "
        text = "Заключение:\n" + "\n".join([line.strip()] * 18) + "\nИТОГОВАЯ_ФРАЗА\nРекомендации: наблюдение"
        value = summarize_document("echo", text)
        self.assertIn("ИТОГОВАЯ_ФРАЗА", value)
        self.assertNotIn("наблюдение", value)
        self.assertLessEqual(len(value), 2505)


if __name__ == "__main__":
    unittest.main()
