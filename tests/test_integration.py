import os
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preop_check"))

from widget import AUDIT_URL, DEFAULT_AUDIT_URL, widget_html  # noqa: E402


class IntegrationTests(unittest.TestCase):
    def test_default_url_is_public_app(self):
        self.assertEqual(DEFAULT_AUDIT_URL, "https://89-108-113-189.sslip.io/")
        self.assertEqual(AUDIT_URL, DEFAULT_AUDIT_URL)

    def test_widget_embeds_public_app_and_not_itself(self):
        html = widget_html()
        self.assertIn('src="https://89-108-113-189.sslip.io/"', html)
        self.assertIn('data-preop-widget="https://89-108-113-189.sslip.io/"', html)
        self.assertNotIn("gurupm.ru/preop-audit", html)
        self.assertIn("preop-frame", html)

    def test_custom_base_url_is_html_escaped(self):
        html = widget_html('https://example.test/?a="x"')
        self.assertIn('src="https://example.test/?a=&quot;x&quot;"', html)
        self.assertNotIn('a="x"', html)

    def test_auto_open_flag(self):
        self.assertIn("if (false)", widget_html(auto_open=False))
        self.assertIn("if (true)", widget_html(auto_open=True))

    def test_integration_template_uses_https_app(self):
        template = (ROOT / "preop_check" / "integration.html").read_text(encoding="utf-8")
        self.assertIn(f'src="{DEFAULT_AUDIT_URL}"', template)
        self.assertNotIn("127.0.0.1:8080", template)
        self.assertNotIn('src="/"', template)


if __name__ == "__main__":
    unittest.main()
