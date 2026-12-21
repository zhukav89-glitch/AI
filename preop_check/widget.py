# -*- coding: utf-8 -*-
"""Виджет «ПреОпКонтроль» для встраивания на gurupm.ru/preop-audit/."""
import os

AUDIT_URL = os.getenv("PREOP_AUDIT_URL", "https://gurupm.ru/preop-audit/")
AUDIT_IFRAME_TITLE = "ПреОпКонтроль — проверка предоперационного обследования"


def widget_html(base_url: str = AUDIT_URL, auto_open: bool = True) -> str:
    """HTML-вставка для страницы gurupm.ru/preop-audit/ (кнопка + iframe)."""
    open_js = "true" if auto_open else "false"
    return f"""<div data-preop-widget="{base_url}">
  <button type="button" class="preop-open" style="padding:10px 16px;border:0;border-radius:10px;background:#1e3c72;color:#fff;cursor:pointer">
    Открыть проверку обследования
  </button>
  <iframe class="preop-frame" title="{AUDIT_IFRAME_TITLE}" src="{base_url}"
    style="display:none;width:100%;height:900px;border:1px solid #cbd5e1;border-radius:12px;margin-top:12px"></iframe>
</div>
<script>
(() => {{
  const root = document.currentScript.previousElementSibling;
  const btn = root.querySelector('.preop-open');
  const frame = root.querySelector('.preop-frame');
  const open = () => {{ frame.style.display = 'block'; frame.focus(); }};
  btn.addEventListener('click', open);
  if ({open_js}) open();
}})();
</script>"""
