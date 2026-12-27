# -*- coding: utf-8 -*-
"""Поле контрольной даты называется «Дата аудита» во всех пользовательских местах."""
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preop_check"))
from analyzer import _date_status, CaseAnalysis  # noqa: E402
from parser import PatientCard  # noqa: E402
from report import ReportBuilder  # noqa: E402


class AuditDateLabelTests(unittest.TestCase):
    def test_main_form_label_is_audit_date(self):
        html = (ROOT / "preop_check" / "server.py").read_text(encoding="utf-8")
        self.assertIn('<label>Дата аудита</label><input id="surgeryDate" type="date">', html)
        self.assertNotIn("<label>Дата операции</label>", html)
        # Внутреннее имя API/формы сохранено ради совместимости.
        self.assertIn('surgery_date:$(\'surgeryDate\').value', html)

    def test_history_and_export_use_audit_date(self):
        pages = (ROOT / "preop_check" / "web_pages.py").read_text(encoding="utf-8")
        self.assertIn("<b>Дата аудита:</b>", pages)
        self.assertNotIn("<b>Дата операции:</b>", pages)
        exporters = (ROOT / "preop_check" / "exporters.py").read_text(encoding="utf-8")
        self.assertIn('["Дата аудита", item.get("surgery_date", "")]', exporters)

    def test_report_and_status_wording_use_audit_date(self):
        self.assertEqual(_date_status(date(2026, 12, 1), None, 14),
                         "Не проверен: дата аудита не указана")
        self.assertEqual(_date_status(date(2026, 12, 1), date(2026, 11, 1), 14),
                         "Дата позже даты аудита (30 дн)")
        md = ReportBuilder().build_markdown(
            PatientCard(age=43, sex="Жен"), "", "", "", date(2026, 12, 21), [],
            CaseAnalysis([], [], [], []), [], surgery_date_auto=False,
        )
        self.assertIn("- Возраст на дату аудита: **43**", md)
        self.assertIn("- Дата аудита: **21.12.2026**", md)
        self.assertNotIn("дату операции", md.lower())
        self.assertNotIn("даты операции", md.lower())


if __name__ == "__main__":
    unittest.main()
