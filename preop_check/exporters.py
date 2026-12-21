# -*- coding: utf-8 -*-
"""Экспорт сохранённого отчёта «ПреОпКонтроль» в PDF, CSV, XLS и DOCX."""
from __future__ import annotations

import csv
import io
import os
import re
from pathlib import Path
from typing import Iterable, List, Sequence, Tuple
from xml.sax.saxutils import escape as xml_escape

TABLE_SEPARATOR_RE = re.compile(r"^:?-{2,}:?$")


def _clean_inline(text, pdf: bool = False) -> str:
    value = str(text if text is not None else "")
    value = value.replace("\r", "").replace("\n", " ").replace("\u00a0", " ")
    value = value.replace("**", "").replace("__", "").replace("`", "")
    if value.startswith("*") and value.endswith("*") and len(value) > 2:
        value = value[1:-1]
    if pdf:
        for source, target in (
            ("✅", "[+]"), ("❌", "[-]"), ("⚠️", "!"), ("⚠", "!"), ("🚩", "!"),
            ("\ufe0f", ""),
        ):
            value = value.replace(source, target)
    return re.sub(r"[ \t]+", " ", value).strip()


def parse_markdown_blocks(markdown: str) -> List[tuple]:
    """Разбирает markdown отчёта на заголовки, абзацы, списки и таблицы."""
    lines = (markdown or "").splitlines()
    blocks: List[tuple] = []
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if not s:
            i += 1
            continue
        if s.startswith("|"):
            raw_rows: List[List[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                raw = lines[i].strip()
                if raw.startswith("|"):
                    raw = raw[1:]
                if raw.endswith("|"):
                    raw = raw[:-1]
                raw_rows.append([cell.strip() for cell in raw.split("|")])
                i += 1
            rows: List[List[str]] = []
            for index, row in enumerate(raw_rows):
                compact = [cell.replace(" ", "") for cell in row if cell]
                if index == 1 and compact and all(TABLE_SEPARATOR_RE.fullmatch(c) for c in compact):
                    continue
                rows.append(row)
            if rows:
                blocks.append(("table", rows))
            continue
        if s.startswith("### "):
            blocks.append(("heading", 3, s[4:].strip()))
        elif s.startswith("## "):
            blocks.append(("heading", 2, s[3:].strip()))
        elif s.startswith("# "):
            blocks.append(("heading", 1, s[2:].strip()))
        elif s.startswith("> "):
            blocks.append(("quote", s[2:].strip()))
        elif s.startswith("- "):
            blocks.append(("bullet", s[2:].strip()))
        elif s in ("---", "***", "___"):
            blocks.append(("divider", None))
        else:
            blocks.append(("paragraph", s))
        i += 1
    return blocks


def _main_table(blocks: Sequence[tuple]) -> List[List[str]]:
    for block in blocks:
        if block[0] == "table":
            rows = block[1]
            if rows and len(rows[0]) >= 5:
                return [[_clean_inline(cell) for cell in row] for row in rows]
    for block in blocks:
        if block[0] == "table":
            rows = block[1]
            return [[_clean_inline(cell) for cell in row] for row in rows]
    return []


def _csv_delimiter() -> str:
    # Точка с запятой — привычный разделитель для русскоязычного Excel/LibreOffice.
    return ";"


def export_csv(item: dict) -> bytes:
    blocks = parse_markdown_blocks((item.get("result") or {}).get("report_markdown") or "")
    rows = _main_table(blocks)
    if not rows:
        rows = [["Отчёт"], [str((item.get("result") or {}).get("report_markdown") or "")]]
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter=_csv_delimiter(), quotechar='"', quoting=csv.QUOTE_MINIMAL,
                        lineterminator="\r\n")
    for row in rows:
        writer.writerow(row)
    # BOM нужен Excel для правильной кодировки кириллицы.
    return ("\ufeff" + stream.getvalue()).encode("utf-8")


def _xls_escape(value) -> str:
    text = str(value if value is not None else "")
    text = "".join(ch for ch in text if ch in "\t\n\r" or ord(ch) >= 32)
    return xml_escape(text)


def _xls_sheet(name: str, rows: Iterable[Sequence[object]], header: bool = True,
               widths: Sequence[int] | None = None) -> str:
    rows = [[str(cell if cell is not None else "") for cell in row] for row in rows]
    parts = ['<Worksheet ss:Name="{}"><Table>'.format(xml_escape(name))]
    if widths:
        for width in widths:
            parts.append('<Column ss:AutoFitWidth="0" ss:Width="{}"/>'.format(int(width)))
    for row_index, row in enumerate(rows):
        style = "Header" if (header and row_index == 0) else "Default"
        parts.append('<Row ss:AutoFitHeight="1">')
        for cell in row:
            parts.append(
                '<Cell ss:StyleID="{}"><Data ss:Type="String">{}</Data></Cell>'.format(
                    style, _xls_escape(cell)
                )
            )
        parts.append("</Row>")
    parts.append("</Table></Worksheet>")
    return "".join(parts)


def export_xls(item: dict) -> bytes:
    """Excel 2003 XML Spreadsheet (.xls), открывается Excel/LibreOffice без макросов."""
    result = item.get("result") or {}
    request_meta = item.get("request") or {}
    blocks = parse_markdown_blocks(result.get("report_markdown") or "")
    report_markdown = result.get("report_markdown") or ""

    summary_rows = [
        ["Параметр", "Значение"],
        ["Отчёт №", item.get("id", "")],
        ["Сформирован (UTC)", item.get("created_at", "")],
        ["Статус", item.get("status", "")],
        ["Версия", result.get("version", "")],
        ["Направление", item.get("direction", "")],
        ["Операция", item.get("operation", "")],
        ["Анестезия", item.get("anesthesia", "")],
        ["Дата операции", item.get("surgery_date", "")],
        ["Сопутствующие патологии", ", ".join(str(x) for x in (request_meta.get("comorbidities") or []))],
        ["Файлов обработано", item.get("file_count", "")],
    ]
    check_rows = _main_table(blocks) or [["Проверка", "Нет табличных данных"]]
    document_rows: List[List[str]] = [[
        "Файл", "Тип документа", "Дата исследования", "Источник", "Страницы",
        "Показателей", "Распознавание", "Ошибка OCR",
    ]]
    for doc in result.get("docs") or []:
        if not isinstance(doc, dict):
            continue
        pages = doc.get("pages") or []
        document_rows.append([
            str(doc.get("name") or ""), str(doc.get("type") or ""), str(doc.get("date") or "—"),
            str(doc.get("source") or ""), ", ".join(str(p) for p in pages),
            str(doc.get("findings") if doc.get("findings") is not None else ""),
            str(doc.get("recognition") or ""), str(doc.get("ocr_error") or ""),
        ])
    report_rows = [[line] for line in report_markdown.splitlines()] or [[""]]

    sheets = [
        _xls_sheet("Сводка", summary_rows, True, [170, 460]),
        _xls_sheet("Проверка", check_rows, True, [42, 180, 105, 115, 70, 62, 170, 115, 155, 150]),
        _xls_sheet("Документы", document_rows, True, [210, 190, 100, 90, 70, 75, 170, 150]),
        _xls_sheet("Отчёт", report_rows, False, [820]),
    ]
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<?mso-application progid="Excel.Sheet"?>\n'
        '<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet" '
        'xmlns:o="urn:schemas-microsoft-com:office:office" '
        'xmlns:x="urn:schemas-microsoft-com:office:excel" '
        'xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">'
        '<Styles>'
        '<Style ss:ID="Default" ss:Name="Normal"><Alignment ss:Vertical="Top" ss:WrapText="1"/>'
        '<Font ss:FontName="Calibri" ss:Size="10"/></Style>'
        '<Style ss:ID="Header"><Alignment ss:Vertical="Center" ss:WrapText="1"/>'
        '<Font ss:FontName="Calibri" ss:Size="10" ss:Bold="1" ss:Color="#FFFFFF"/>'
        '<Interior ss:Color="#1E3C72" ss:Pattern="Solid"/></Style>'
        '</Styles>' + "".join(sheets) + '</Workbook>'
    )
    return xml.encode("utf-8")


def export_docx(item: dict) -> bytes:
    try:
        from docx import Document
        from docx.enum.section import WD_ORIENT
        from docx.shared import Cm, Pt
    except ImportError as exc:
        raise RuntimeError("python-docx не установлен") from exc

    result = item.get("result") or {}
    blocks = parse_markdown_blocks(result.get("report_markdown") or "")
    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    width, height = section.page_width, section.page_height
    section.page_width, section.page_height = max(width, height), min(width, height)
    section.left_margin = section.right_margin = Cm(1.3)
    section.top_margin = section.bottom_margin = Cm(1.2)
    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(9.5)
    doc.core_properties.title = "Предоперационный аудит «ПреОпКонтроль» — отчёт №{}".format(item.get("id", ""))
    doc.core_properties.author = "ПреОпКонтроль"
    doc.core_properties.subject = str(item.get("status") or "")

    for block in blocks:
        kind = block[0]
        if kind == "heading":
            level = block[1]
            doc.add_heading(_clean_inline(block[2]), level=1 if level == 1 else 2 if level == 2 else 3)
        elif kind == "paragraph":
            text = _clean_inline(block[1])
            if text:
                doc.add_paragraph(text)
        elif kind == "bullet":
            try:
                doc.add_paragraph(_clean_inline(block[1]), style="List Bullet")
            except KeyError:
                doc.add_paragraph("• " + _clean_inline(block[1]))
        elif kind == "quote":
            paragraph = doc.add_paragraph()
            run = paragraph.add_run("! " + _clean_inline(block[1]))
            run.italic = True
        elif kind == "divider":
            doc.add_paragraph("")
        elif kind == "table":
            rows = block[1]
            if not rows:
                continue
            columns = max(len(row) for row in rows)
            table = doc.add_table(rows=len(rows), cols=columns)
            table.style = "Table Grid"
            for row_index, row in enumerate(rows):
                for col_index in range(columns):
                    value = _clean_inline(row[col_index]) if col_index < len(row) else ""
                    cell = table.cell(row_index, col_index)
                    cell.text = value
                    for paragraph in cell.paragraphs:
                        for run in paragraph.runs:
                            run.font.size = Pt(7.2 if row_index else 7.6)
                            if row_index == 0:
                                run.bold = True
            doc.add_paragraph("")
    stream = io.BytesIO()
    doc.save(stream)
    return stream.getvalue()


def _pdf_fonts() -> Tuple[str, str]:
    candidates_regular = [
        os.getenv("PREOP_PDF_FONT", ""),
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ]
    candidates_bold = [
        os.getenv("PREOP_PDF_FONT_BOLD", ""),
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
    ]
    regular = next((path for path in candidates_regular if path and Path(path).is_file()), None)
    if not regular:
        raise RuntimeError("Не найден Unicode TTF-шрифт для PDF")
    bold = next((path for path in candidates_bold if path and Path(path).is_file()), regular)
    return regular, bold


class _PdfLayout:
    WIDTH = 842.0
    HEIGHT = 595.0
    MARGIN = 28.0
    TOP = 28.0
    BOTTOM = 36.0

    def __init__(self):
        import pymupdf

        self.pymupdf = pymupdf
        self.regular_path, self.bold_path = _pdf_fonts()
        self.regular = pymupdf.Font(fontfile=self.regular_path)
        self.bold = pymupdf.Font(fontfile=self.bold_path)
        self.doc = pymupdf.open()
        self.page = None
        self.y = self.TOP
        self._new_page()

    def _new_page(self):
        self.page = self.doc.new_page(width=self.WIDTH, height=self.HEIGHT)
        self.page.insert_font(fontname="F0", fontfile=self.regular_path)
        self.page.insert_font(fontname="F1", fontfile=self.bold_path)
        self.y = self.TOP

    def _ensure(self, height: float):
        if self.y + height > self.HEIGHT - self.BOTTOM:
            self._new_page()

    def _wrap(self, text: str, font, size: float, width: float) -> List[str]:
        result: List[str] = []
        for paragraph in str(text).split("\n"):
            words = paragraph.split()
            if not words:
                result.append("")
                continue
            line = ""
            for word in words:
                candidate = word if not line else line + " " + word
                if font.text_length(candidate, fontsize=size) <= width:
                    line = candidate
                    continue
                if line:
                    result.append(line)
                    line = ""
                if font.text_length(word, fontsize=size) <= width:
                    line = word
                    continue
                chunk = ""
                for char in word:
                    if font.text_length(chunk + char, fontsize=size) <= width:
                        chunk += char
                    else:
                        if chunk:
                            result.append(chunk)
                        chunk = char
                line = chunk
            if line:
                result.append(line)
        return result or [""]

    def _draw_lines(self, text: str, size: float, bold: bool = False,
                    color=(0.043, 0.169, 0.239), leading_factor: float = 1.32,
                    left_indent: float = 0.0, space_after: float = 3.0):
        font = self.bold if bold else self.regular
        fontname = "F1" if bold else "F0"
        leading = size * leading_factor
        width = self.WIDTH - 2 * self.MARGIN - left_indent
        for line in self._wrap(text, font, size, width):
            self._ensure(leading)
            if line:
                self.page.insert_text((self.MARGIN + left_indent, self.y + size),
                                      line, fontname=fontname, fontsize=size, color=color)
            self.y += leading
        self.y += space_after

    def _draw_table(self, rows: List[List[str]]):
        if not rows:
            return
        columns = max(len(row) for row in rows)
        rows = [[str(cell or "") for cell in row] + [""] * (columns - len(row)) for row in rows]
        total_width = self.WIDTH - 2 * self.MARGIN
        if columns == 10:
            weights = [0.045, 0.155, 0.085, 0.115, 0.06, 0.055, 0.165, 0.09, 0.14, 0.12]
        else:
            weights = [1.0] * columns
        weight_sum = sum(weights)
        widths = [total_width * weight / weight_sum for weight in weights]
        pad = 3.0
        header_size = 6.9
        body_size = 6.7
        header_leading = header_size * 1.25
        body_leading = body_size * 1.24

        def row_layout(cells, size, font, leading):
            wrapped = [self._wrap(_clean_inline(cell, pdf=True), font, size, max(widths[i] - 2 * pad, 5))
                       for i, cell in enumerate(cells)]
            height = max(len(lines) for lines in wrapped) * leading + 2 * pad
            return wrapped, height

        def draw_row(cells, wrapped, height, header=False, fill=None):
            x = self.MARGIN
            top = self.y
            for i, lines in enumerate(wrapped):
                rect = self.pymupdf.Rect(x, top, x + widths[i], top + height)
                if fill is not None:
                    self.page.draw_rect(rect, color=None, fill=fill, width=0.35, overlay=True)
                self.page.draw_rect(rect, color=(0.62, 0.68, 0.75), fill=None, width=0.35, overlay=True)
                font = self.bold if header else self.regular
                fontname = "F1" if header else "F0"
                size = header_size if header else body_size
                leading = header_leading if header else body_leading
                for j, line in enumerate(lines):
                    self.page.insert_text(
                        (x + pad, top + pad + size + j * leading), line,
                        fontname=fontname, fontsize=size,
                        color=(1, 1, 1) if header else (0.043, 0.169, 0.239),
                    )
                x += widths[i]
            self.y += height

        header_wrapped, header_height = row_layout(rows[0], header_size, self.bold, header_leading)
        self._ensure(header_height + body_leading + 2 * pad)
        draw_row(rows[0], header_wrapped, header_height, header=True, fill=(0.118, 0.235, 0.447))
        for index, row in enumerate(rows[1:], start=1):
            wrapped, height = row_layout(row, body_size, self.regular, body_leading)
            if self.y + height > self.HEIGHT - self.BOTTOM:
                self._new_page()
                header_wrapped, header_height = row_layout(rows[0], header_size, self.bold, header_leading)
                draw_row(rows[0], header_wrapped, header_height, header=True, fill=(0.118, 0.235, 0.447))
            fill = (0.965, 0.976, 0.992) if index % 2 == 0 else None
            draw_row(row, wrapped, height, header=False, fill=fill)
        self.y += 8

    def render(self, blocks: Sequence[tuple]):
        for index, block in enumerate(blocks):
            kind = block[0]
            if kind == "heading":
                level = block[1]
                size = {1: 18.0, 2: 13.5, 3: 11.0}.get(level, 11.0)
                if index == 0:
                    self.y += 4
                else:
                    self.y += 5 if level == 1 else 3
                self._draw_lines(_clean_inline(block[2], pdf=True), size, bold=True,
                                 color=(0.118, 0.235, 0.447), space_after=4)
            elif kind == "paragraph":
                self._draw_lines(_clean_inline(block[1], pdf=True), 9.2)
            elif kind == "bullet":
                self._draw_lines("• " + _clean_inline(block[1], pdf=True), 8.9,
                                 left_indent=8, leading_factor=1.27, space_after=1.5)
            elif kind == "quote":
                quote_text = _clean_inline(block[1], pdf=True).lstrip("! ").strip()
                self._draw_lines("! " + quote_text, 8.9,
                                 color=(0.505, 0.306, 0.071), left_indent=4, space_after=3)
            elif kind == "divider":
                self._ensure(10)
                self.page.draw_line(
                    (self.MARGIN, self.y + 4), (self.WIDTH - self.MARGIN, self.y + 4),
                    color=(0.75, 0.80, 0.87), width=0.7,
                )
                self.y += 11
            elif kind == "table":
                self._draw_table(block[1])
        footer = "ПреОпКонтроль - отчёт сформирован автоматически - не заменяет заключение врача"
        total = self.doc.page_count
        for number, page in enumerate(self.doc, start=1):
            page.insert_text((self.MARGIN, self.HEIGHT - 17), footer,
                             fontname="F0", fontsize=7.0, color=(0.36, 0.43, 0.52))
            right = "стр. {} из {}".format(number, total)
            width = self.regular.text_length(right, fontsize=7.0)
            page.insert_text((self.WIDTH - self.MARGIN - width, self.HEIGHT - 17), right,
                             fontname="F0", fontsize=7.0, color=(0.36, 0.43, 0.52))
        return self.doc


def export_pdf(item: dict) -> bytes:
    try:
        import pymupdf  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("PyMuPDF не установлен") from exc
    result = item.get("result") or {}
    blocks = parse_markdown_blocks(result.get("report_markdown") or "")
    layout = _PdfLayout()
    try:
        layout.render(blocks)
        layout.doc.set_metadata({
            "title": "Предоперационный аудит «ПреОпКонтроль» — отчёт №{}".format(item.get("id", "")),
            "author": "ПреОпКонтроль",
            "subject": str(item.get("status") or ""),
            "creator": "ПреОпКонтроль",
            "producer": "PyMuPDF",
        })
        return layout.doc.tobytes(garbage=3, deflate=True)
    finally:
        layout.doc.close()


def export_report(item: dict, fmt: str) -> Tuple[bytes, str, str]:
    """Возвращает (содержимое, MIME-тип, расширение) для формата pdf/csv/xls/docx."""
    fmt = (fmt or "").lower()
    if fmt == "pdf":
        return export_pdf(item), "application/pdf", "pdf"
    if fmt == "csv":
        return export_csv(item), "text/csv; charset=utf-8", "csv"
    if fmt == "xls":
        return export_xls(item), "application/vnd.ms-excel", "xls"
    if fmt in ("docx", "word"):
        return export_docx(item), "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"
    raise ValueError("Неподдерживаемый формат экспорта")
