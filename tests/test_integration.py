import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "preop_check"))

from widget import AUDIT_URL, widget_html  # noqa: E402


class IntegrationTests(unittest.TestCase):
    def test_default_url(self):
        self.assertEqual(AUDIT_URL, "https://gurupm.ru/preop-audit/")

    def test_widget_embeds_audit_url(self):
        html = widget_html("https://gurupm.ru/preop-audit/")
        self.assertIn('src="https://gurupm.ru/preop-audit/"', html)
        self.assertIn("data-preop-widget", html)
        self.assertIn("preop-frame", html)

    def test_auto_open_flag(self):
        self.assertIn("if (false)", widget_html(auto_open=False))
        self.assertIn("if (true)", widget_html(auto_open=True))


if __name__ == "__main__":
    unittest.main()
