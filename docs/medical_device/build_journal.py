# -*- coding: utf-8 -*-
"""Генерация XLSX-журнала проверок (ПМИ + ПСИ + дефекты + сводка)."""
from __future__ import annotations

import content_data as C
from build_docs import (
    OUT, NAVY, TEAL, PALE_YELLOW, PALE_RED, PALE_GREEN, LIGHT_BLUE, MID_GRAY,
    WHITE,
)

from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule, FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.utils import get_column_letter

STATUSES = ["НЕ НАЧАТО", "В РАБОТЕ", "ПРОЙДЕНО", "НЕ ПРОЙДЕНО", "ЗАБЛОКИРОВАНО", "НЕ ПРИМЕНИМО"]
STATUS_COLORS = {
    "ПРОЙДЕНО": ("C6EFCE", "006100"),
    "НЕ ПРОЙДЕНО": ("FFC7CE", "9C0006"),
    "В РАБОТЕ": ("D9EAF7", "1F4E78"),
    "ЗАБЛОКИРОВАНО": ("FFEB9C", "9C6500"),
    "НЕ ПРИМЕНИМО": ("E2E3E5", "41464B"),
    "НЕ НАЧАТО": ("F2F2F2", "666666"),
}


def _fill(hex_color):
    return PatternFill("solid", fgColor=hex_color)


def _font(size=10, bold=False, color="1F2937", italic=False, name="Calibri"):
    return Font(name=name, size=size, bold=bold, color=color, italic=italic)


def _align(wrap=True, horizontal="left", vertical="top"):
    return Alignment(wrap_text=wrap, horizontal=horizontal, vertical=vertical)


def _thin_border():
    side = Side(style="thin", color="CBD5E1")
    return Border(left=side, right=side, top=side, bottom=side)


def _merged_banner(ws, row, text, *, last_col=17, fill=NAVY, color=WHITE,
                   size=16, height=32, bold=True):
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=last_col)
    c = ws.cell(row, 1, text)
    c.font = _font(size, bold=bold, color=color)
    c.fill = _fill(fill)
    c.alignment = Alignment(wrap_text=True, vertical="center", horizontal="left")
    ws.row_dimensions[row].height = height

REGISTER_HEADERS = [
    ("№", 5), ("ID проверки", 17), ("Блок / раздел", 24), ("Приоритет", 14),
    ("Проверяемое требование", 50), ("Метод / проведение", 58),
    ("Исходные данные / среда", 30), ("Ожидаемый результат / критерий", 47),
    ("Фактический результат (заполняет испытатель)", 42), ("Статус", 18),
    ("Дата проверки", 13), ("Испытатель (ФИО)", 23), ("Версия ПО / стенд", 22),
    ("Доказательство (файл, ссылка, страница)", 38), ("ID дефекта", 14),
    ("Комментарий / отклонение", 33), ("Повторная проверка (дата, результат, кто)", 31),
]


def _build_register(wb, sheet_name, checks, *, kind, section_map):
    ws = wb.create_sheet(sheet_name)
    ws.sheet_view.showGridLines = False
    _merged_banner(ws, 1, f"ЖУРНАЛ ПРОВЕРОК · {kind} · «{C.PRODUCT}» {C.RELEASE}", size=17, height=34)
    _merged_banner(ws, 2, f"{C.JOURNAL_CODE} · редакция {C.DOC_VERSION} · дата {C.DOC_DATE} · сборка {C.BUILD}",
                   fill="E8EEF6", color=NAVY, size=10, height=22, bold=False)
    _merged_banner(ws, 3,
                   "ПРОЕКТ. Не утверждён. Заполнять только по фактически выполненным проверкам на замороженной сборке. "
                   "Результат без даты, исполнителя и доказательства не считается подтверждённым.",
                   fill=PALE_YELLOW, color="7F1D1D", size=9.5, height=30)
    _merged_banner(ws, 4,
                   "Заполняйте столбцы I–Q. Ожидаемые требования, методы и критерии (E–H) не изменять под фактический результат. "
                   "Для FAIL/BLOCKED обязательны ID дефекта или причина; для N/A — обоснование и решение комиссии. "
                   "Повторная проверка сохраняет историю первоначального результата.",
                   fill="EEF4FB", color="334155", size=9, height=35)
    header_row = 5
    for col, (name, width) in enumerate(REGISTER_HEADERS, 1):
        c = ws.cell(header_row, col, name)
        c.font = _font(9, True, WHITE); c.fill = _fill(NAVY)
        c.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
        c.border = _thin_border()
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.row_dimensions[header_row].height = 46
    first = header_row + 1
    for i, c in enumerate(checks, 1):
        row = first + i - 1
        vals = [
            i, c["id"], section_map(c.get("group", "")), c["priority"],
            c["requirement"], c["method"], c["data"], c["expected"], "", "НЕ НАЧАТО",
            None, "", "", "", "", "", "",
        ]
        for col, val in enumerate(vals, 1):
            cell = ws.cell(row, col, val)
            cell.font = _font(9, bold=(col in (2, 4)))
            cell.alignment = _align(True, "center" if col in (1, 2, 4, 10, 11, 15) else "left", "top")
            cell.border = _thin_border()
            if i % 2 == 0 and col not in (9, 10):
                cell.fill = _fill("F8FAFC")
        pr_fill = {"Блокирующая": PALE_RED, "Высокая": PALE_YELLOW, "Средняя": PALE_GREEN}.get(c["priority"], MID_GRAY)
        ws.cell(row, 4).fill = _fill(pr_fill)
        for col in range(9, 18):
            ws.cell(row, col).fill = _fill("FFFDF0")
        ws.cell(row, 10).fill = _fill(STATUS_COLORS["НЕ НАЧАТО"][0])
        ws.cell(row, 11).number_format = "DD.MM.YYYY"
        ws.row_dimensions[row].height = 82
    last = first + len(checks) - 1
    ws.auto_filter.ref = f"A{header_row}:Q{last}"
    ws.freeze_panes = f"C{first}"
    dv_status = DataValidation(type="list", formula1='"' + ",".join(STATUSES) + '"', allow_blank=False)
    dv_status.error = "Выберите статус из списка"
    dv_status.errorTitle = "Недопустимый статус"
    dv_status.prompt = "ПРОЙДЕНО / НЕ ПРОЙДЕНО / ЗАБЛОКИРОВАНО / НЕ ПРИМЕНИМО; НЕ НАЧАТО и В РАБОТЕ — не результат"
    dv_status.promptTitle = "Статус проверки"
    dv_status.showErrorMessage = True
    dv_status.showInputMessage = True
    ws.add_data_validation(dv_status)
    dv_status.add(f"J{first}:J{last}")
    dv_pri = DataValidation(type="list", formula1='"Блокирующая,Высокая,Средняя"', allow_blank=False)
    ws.add_data_validation(dv_pri); dv_pri.add(f"D{first}:D{last}")
    for status, (bg, fg) in STATUS_COLORS.items():
        ws.conditional_formatting.add(
            f"J{first}:J{last}",
            CellIsRule(operator="equal", formula=[f'"{status}"'], fill=_fill(bg),
                       font=Font(name="Calibri", size=9, bold=True, color=fg)),
        )
    ws.conditional_formatting.add(
        f"O{first}:P{last}",
        FormulaRule(
            formula=[f'AND(OR($J{first}="НЕ ПРОЙДЕНО",$J{first}="ЗАБЛОКИРОВАНО"),LEN(TRIM($O{first}&$P{first}))=0)'],
            fill=_fill(PALE_RED)),
    )
    ws.print_title_rows = f"1:{header_row}"
    ws.print_area = f"A1:Q{last}"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A3
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.page_margins.left = ws.page_margins.right = 0.25
    ws.page_margins.top = ws.page_margins.bottom = 0.4
    return ws, first, last


def build_journal():
    wb = Workbook()
    wb.remove(wb.active)
    wb.properties.title = f"Журнал проверок {C.PRODUCT} {C.RELEASE} (проект)"
    wb.properties.creator = "Проект документа"
    wb.properties.subject = "Журнал проверок ПМИ и ПСИ, реестр дефектов и сводка"
    wb.properties.keywords = f"{C.JOURNAL_CODE}; {C.PMI_CODE}; {C.PSI_CODE}; проект"
    wb.properties.description = "Не утверждён. Заполняется по фактически выполненным проверкам."
    pmi_labels = dict(C.GROUPS)
    ws_pmi, pmi_first, pmi_last = _build_register(
        wb, "Журнал ПМИ", C.PMI_CHECKS, kind="ПМИ", section_map=lambda g: pmi_labels.get(g, g))
    ws_psi, psi_first, psi_last = _build_register(
        wb, "Журнал ПСИ", C.PSI_CHECKS, kind="ПСИ", section_map=lambda g: C.PSI_SECTIONS.get(g, g))

    # ------------------------- Дефекты -------------------------
    ws = wb.create_sheet("Дефекты")
    ws.sheet_view.showGridLines = False
    defects_headers = [
        ("ID дефекта", 13), ("Дата обнаружения", 15), ("ID проверки", 17), ("Версия / сборка", 22),
        ("Тяжесть", 20), ("Краткое описание", 38), ("Шаги воспроизведения / факт", 48),
        ("Ожидаемое поведение", 38), ("Влияние / риск", 38), ("Ответственный", 22),
        ("Срок устранения", 15), ("Статус", 25), ("Исправлено в сборке", 20),
        ("Дата повторной проверки", 17), ("Результат повторной проверки", 22),
        ("Доказательство", 34), ("Примечание / решение комиссии", 35),
    ]
    ncol = len(defects_headers)
    _merged_banner(ws, 1, f"РЕЕСТР ДЕФЕКТОВ И ОТКЛОНЕНИЙ · «{C.PRODUCT}» {C.RELEASE}", last_col=ncol, size=17, height=34)
    _merged_banner(ws, 2, f"{C.JOURNAL_CODE} · редакция {C.DOC_VERSION} · дата {C.DOC_DATE}", last_col=ncol,
                   fill="E8EEF6", color=NAVY, size=10, height=22, bold=False)
    _merged_banner(ws, 3, "Заполняется на каждый НЕ ПРОЙДЕНО/ЗАБЛОКИРОВАНО или выявленное несоответствие. Исходный FAIL сохраняется; после исправления заполняется повторная проверка. Блокирующие/критические дефекты не закрываются устным заверением.",
                   last_col=ncol, fill=PALE_YELLOW, color="7F1D1D", size=9.5, height=32)
    _merged_banner(ws, 4, "Образец формата (не фактическая запись): DEF-001 | 26.12.2026 | PSI-07 | 1.50 / сборка | Высокий | краткое описание | шаги | ожидание | влияние | ФИО | дата | ОТКРЫТ | сборка | дата | ПРОЙДЕНО/НЕ ПРОЙДЕНО | ссылка | решение.",
                   last_col=ncol, fill="EEF4FB", color="334155", size=9, height=28)
    hr = 5
    for col, (name, width) in enumerate(defects_headers, 1):
        c = ws.cell(hr, col, name)
        c.font = _font(9, True, WHITE); c.fill = _fill(NAVY); c.border = _thin_border()
        c.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.row_dimensions[hr].height = 42
    d_first, d_last = 6, 205
    for r in range(d_first, d_last + 1):
        for c in range(1, ncol + 1):
            cell = ws.cell(r, c, None)
            cell.font = _font(9); cell.border = _thin_border()
            cell.alignment = _align(True, "center" if c in (1, 2, 3, 11, 14) else "left", "top")
            cell.fill = _fill("FFFDF0" if r <= d_first + 49 else WHITE)
        ws.cell(r, 2).number_format = "DD.MM.YYYY"
        ws.cell(r, 11).number_format = "DD.MM.YYYY"
        ws.cell(r, 14).number_format = "DD.MM.YYYY"
        ws.row_dimensions[r].height = 36
    ws.freeze_panes = "C6"
    ws.auto_filter.ref = f"A5:Q{d_last}"
    dv_sev = DataValidation(type="list", formula1='"Блокирующий,Критический,Высокий,Средний,Низкий,Примечание"', allow_blank=True)
    ws.add_data_validation(dv_sev); dv_sev.add(f"E{d_first}:E{d_last}")
    dv_def_status = DataValidation(type="list", formula1='"ОТКРЫТ,В РАБОТЕ,ИСПРАВЛЕН,ПРОЙДЕНА ПОВТОРНАЯ ПРОВЕРКА,ОТКЛОНЁН,ДУБЛЬ"', allow_blank=True)
    ws.add_data_validation(dv_def_status); dv_def_status.add(f"L{d_first}:L{d_last}")
    dv_retest = DataValidation(type="list", formula1='"ПРОЙДЕНО,НЕ ПРОЙДЕНО,НЕ ПРОВОДИЛАСЬ"', allow_blank=True)
    ws.add_data_validation(dv_retest); dv_retest.add(f"O{d_first}:O{d_last}")
    for st, col in [("ОТКРЫТ", "FFC7CE"), ("В РАБОТЕ", "D9EAF7"), ("ИСПРАВЛЕН", "FFEB9C"),
                    ("ПРОЙДЕНА ПОВТОРНАЯ ПРОВЕРКА", "C6EFCE"), ("ОТКЛОНЁН", "E2E3E5"), ("ДУБЛЬ", "E2E3E5")]:
        ws.conditional_formatting.add(
            f"L{d_first}:L{d_last}",
            CellIsRule(operator="equal", formula=[f'"{st}"'], fill=_fill(col), font=_font(9, True, "1F2937")),
        )
    ws.print_title_rows = "1:5"; ws.print_area = f"A1:Q{d_last}"
    ws.page_setup.orientation = "landscape"; ws.page_setup.paperSize = ws.PAPERSIZE_A3
    ws.sheet_properties.pageSetUpPr.fitToPage = True; ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0

    # ------------------------- Сводка -------------------------
    ws = wb.create_sheet("Сводка")
    ws.sheet_view.showGridLines = False
    for col, w in {"A": 51, "B": 21, "C": 21, "D": 62}.items():
        ws.column_dimensions[col].width = w
    _merged_banner(ws, 1, f"СВОДКА ЖУРНАЛА ПРОВЕРОК · «{C.PRODUCT}» {C.RELEASE}", last_col=4, size=17, height=34)
    _merged_banner(ws, 2, f"{C.JOURNAL_CODE} · {C.DOC_DATE} · проект · формулы пересчитываются при изменении статусов в журналах",
                   last_col=4, fill="E8EEF6", color=NAVY, size=10, height=24, bold=False)
    for c, name in enumerate(["Показатель", "ПМИ", "ПСИ", "Как читать"], 1):
        ws.cell(4, c, name).fill = _fill(NAVY); ws.cell(4, c).font = _font(10, True, WHITE)
        ws.cell(4, c).border = _thin_border(); ws.cell(4, c).alignment = _align(True, "center", "center")
    specs = [
        (5, "Всего проверок", "COUNTA", None, "Общее число запланированных ID; не является числом выполненных."),
        (6, "НЕ НАЧАТО", "COUNTIF", "НЕ НАЧАТО", "Ещё не приступали."),
        (7, "В РАБОТЕ", "COUNTIF", "В РАБОТЕ", "Начато, но результата нет."),
        (8, "ПРОЙДЕНО", "COUNTIF", "ПРОЙДЕНО", "Критерий выполнен, есть доказательство и подпись."),
        (9, "НЕ ПРОЙДЕНО", "COUNTIF", "НЕ ПРОЙДЕНО", "Есть зарегистрированный дефект."),
        (10, "ЗАБЛОКИРОВАНО", "COUNTIF", "ЗАБЛОКИРОВАНО", "Нет условий; не PASS."),
        (11, "НЕ ПРИМЕНИМО", "COUNTIF", "НЕ ПРИМЕНИМО", "Нужно обоснование/решение комиссии."),
        (12, "Блокирующие: не ПРОЙДЕНО", "BLOCK", None, "Критично: при значении > 0 положительная приёмка невозможна."),
        (13, "Высокие: не ПРОЙДЕНО", "HIGH", None, "Требует устранения либо письменного отклонения с оценкой риска."),
    ]
    for row, label, kind, status, note in specs:
        ws.cell(row, 1, label); ws.cell(row, 4, note)
        for col, ws_reg, first, last in [(2, ws_pmi, pmi_first, pmi_last), (3, ws_psi, psi_first, psi_last)]:
            rng = f"$B${first}:$B${last}"
            jrng = f"$J${first}:$J${last}"
            prng = f"$D${first}:$D${last}"
            if kind == "COUNTA":
                formula = f"=COUNTA('{ws_reg.title}'!{rng})"
            elif kind == "COUNTIF":
                formula = f"=COUNTIF('{ws_reg.title}'!{jrng},\"{status}\")"
            elif kind == "BLOCK":
                formula = f"=COUNTIFS('{ws_reg.title}'!{prng},\"Блокирующая\",'{ws_reg.title}'!{jrng},\"<>ПРОЙДЕНО\")"
            else:
                formula = f"=COUNTIFS('{ws_reg.title}'!{prng},\"Высокая\",'{ws_reg.title}'!{jrng},\"<>ПРОЙДЕНО\")"
            ws.cell(row, col, formula)
    ws.cell(14, 1, "Доля PASS среди завершённых (PASS + FAIL)")
    ws.cell(14, 4, "Диагностический показатель; 0% при отсутствии завершённых.")
    for col in (2, 3):
        L = get_column_letter(col)
        ws.cell(14, col, f"=IF(({L}8+{L}9)=0,0,{L}8/({L}8+{L}9))")
        ws.cell(14, col).number_format = "0%"
    ws.cell(16, 1, "Формальная готовность к рассмотрению итога")
    ws.cell(16, 4, "ДА только если все строки завершены PASS/N/A, нет FAIL/BLOCKED/IN WORK/НЕ НАЧАТО и блокирующих не PASS. Отклонения и решение комиссии проверяются отдельно.")
    for col in (2, 3):
        L = get_column_letter(col)
        ws.cell(16, col, f'=IF(AND({L}6=0,{L}7=0,{L}9=0,{L}10=0,{L}12=0),"ДА — рассмотреть комиссии","НЕ ГОТОВО")')
    for r in list(range(5, 15)) + [16]:
        for c in range(1, 5):
            cell = ws.cell(r, c)
            cell.border = _thin_border()
            cell.font = _font(10, bold=(c in (2, 3) and r in (12, 16)), color="9C0006" if r == 12 else "1F2937")
            cell.alignment = _align(True, "center" if c in (2, 3) else "left", "center")
            if r == 8:
                cell.fill = _fill("E2EFDA")
            elif r in (9, 10, 12):
                cell.fill = _fill("FCE4D6")
            elif r == 16:
                cell.fill = _fill("FFF2CC")
            elif r % 2 == 0:
                cell.fill = _fill("F8FAFC")
    for r in (14, 16):
        ws.row_dimensions[r].height = 34
    ws.cell(19, 1, "РЕЕСТР ДЕФЕКТОВ").font = _font(12, True, NAVY)
    defect_rows = [
        (20, "Всего записей с ID дефекта", f"=COUNTA('Дефекты'!$A${d_first}:$A${d_last})", ""),
        (21, "Пройдено повторно (закрыто успешно)", f"=COUNTIF('Дефекты'!$L${d_first}:$L${d_last},\"ПРОЙДЕНА ПОВТОРНАЯ ПРОВЕРКА\")", ""),
        (22, "Отклонено / дубль", f"=COUNTIF('Дефекты'!$L${d_first}:$L${d_last},\"ОТКЛОНЁН\")+COUNTIF('Дефекты'!$L${d_first}:$L${d_last},\"ДУБЛЬ\")", ""),
        (23, "Не закрыто (открыто/в работе/исправлено, но не проверено)", f"=COUNTA('Дефекты'!$A${d_first}:$A${d_last})-COUNTIF('Дефекты'!$L${d_first}:$L${d_last},\"ПРОЙДЕНА ПОВТОРНАЯ ПРОВЕРКА\")-COUNTIF('Дефекты'!$L${d_first}:$L${d_last},\"ОТКЛОНЁН\")-COUNTIF('Дефекты'!$L${d_first}:$L${d_last},\"ДУБЛЬ\")", "Проверить, что все записи с ID имеют статус и открытых блокирующих нет"),
    ]
    for r, label, formula, note in defect_rows:
        ws.cell(r, 1, label); ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=3)
        ws.cell(r, 2, formula); ws.cell(r, 4, note)
        for c in range(1, 5):
            ws.cell(r, c).border = _thin_border(); ws.cell(r, c).font = _font(10)
            ws.cell(r, c).alignment = _align(True, "left", "center")
        ws.cell(r, 2).alignment = _align(True, "center", "center")
        ws.row_dimensions[r].height = 30
    _merged_banner(ws, 25, "Сводка не является решением комиссии. Юридически значимый результат — подписанный акт с приложениями. Не изменяйте формулы и не подменяйте статус фактическим пожеланием. При наличии блокирующих НЕ ПРОЙДЕНО/ЗАБЛОКИРОВАНО положительное решение не подписывается.",
                   last_col=4, fill=PALE_YELLOW, color="7F1D1D", size=10, height=44, bold=True)
    ws.cell(28, 1, "Председатель комиссии"); ws.cell(28, 2, "________________ / [Ф.И.О.] /"); ws.cell(28, 4, "Дата: ____________")
    ws.cell(29, 1, "Секретарь / QA"); ws.cell(29, 2, "________________ / [Ф.И.О.] /"); ws.cell(29, 4, "Дата: ____________")
    for r in (28, 29):
        for c in (1, 2, 4):
            ws.cell(r, c).font = _font(10); ws.cell(r, c).alignment = _align(False, "left", "center")
    ws.page_setup.orientation = "portrait"; ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True; ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0

    # ------------------------- Инструкция -------------------------
    ws = wb.create_sheet("Инструкция", 0)
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 5
    ws.column_dimensions["B"].width = 28
    ws.column_dimensions["C"].width = 92
    ws.column_dimensions["D"].width = 28
    _merged_banner(ws, 1, "ЖУРНАЛ ПРОВЕРОК ПРЕОПКОНТРОЛЬ", last_col=4, size=20, height=38)
    _merged_banner(ws, 2, f"{C.JOURNAL_CODE} · редакция {C.DOC_VERSION} · дата {C.DOC_DATE} · релиз ПО {C.RELEASE} · сборка {C.BUILD}",
                   last_col=4, fill="E8EEF6", color=NAVY, size=11, height=25, bold=False)
    _merged_banner(ws, 3, C.WARNING, last_col=4, fill=PALE_YELLOW, color="7F1D1D", size=10, height=45)
    _merged_banner(ws, 5, "НАЗНАЧЕНИЕ", last_col=4, fill=TEAL, color=NAVY, size=11, height=23)
    for r, val in [(6, "Единая учётная книга для 48 проверок ПМИ и 24 приёмочных проверок ПСИ. Она фиксирует ПЛАН, фактические результаты, доказательства, дефекты и повторные проверки. Это не протокол сам по себе: результат без доказательства/подписи не считается подтверждённым."),
                   (7, "«Журнал ПМИ» — 48 проверок всесторонней верификации. «Журнал ПСИ» — 24 приёмочные проверки. «Дефекты» — все FAIL/BLOCKED/несоответствия. «Сводка» — автоматические счётчики и формальная готовность; не заменяет решение комиссии.")]:
        ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=4)
        ws.cell(r, 2, val).alignment = _align(True); ws.cell(r, 2).font = _font(10.5)
        ws.row_dimensions[r].height = 36 if r == 6 else 42
    ws.cell(9, 2, "КАК ЗАПОЛНЯТЬ").font = _font(12, True, NAVY); ws.merge_cells("B9:D9")
    steps = [
        "1. Утвердить ПМИ/ПСИ, состав комиссии, заморозить сборку. Зафиксировать версию книги; не вносить фактические результаты задним числом без пометки.",
        "2. На листе ПМИ/ПСИ заполнять только столбцы I–Q: фактический результат, Статус из выпадающего списка, дата, ФИО/подпись, стенд, доказательство, ID дефекта/отклонение, комментарий, повторная проверка.",
        "3. Требования, методы, исходные данные, ожидаемые критерии и приоритеты — контролируемые поля. Их изменение допускается только новой редакцией документа с сохранением истории.",
        "4. При ПРОЙДЕНО обязательны доказательство и дата. При НЕ ПРОЙДЕНО создайте запись в «Дефекты» и укажите её ID. При ЗАБЛОКИРОВАНО укажите причину, владельца и срок. НЕ ПРИМЕНИМО — только с обоснованием/утверждением.",
        "5. После исправления повторить проверку на новой сборке. В столбце Q записать дату, результат, исполнителя и новое доказательство; в реестре дефектов — статус повторной проверки. Первоначальный FAIL не удалять и не переписывать.",
        "6. В «Сводке» проверить, что блокирующие проверки не ПРОЙДЕНО = 0, незавершённых строк нет, открытые критические дефекты отсутствуют. Сводка не является подписанным решением.",
        "7. Комиссия оценивает доказательства, ограничения, отклонения и подписывает акт/заключение. Для официальной регистрации МИ привлекаются уполномоченные испытатели и оформляются отдельные протоколы.",
    ]
    for i, text in enumerate(steps, 10):
        ws.merge_cells(start_row=i, start_column=2, end_row=i, end_column=4)
        ws.cell(i, 2, text).alignment = _align(True); ws.cell(i, 2).font = _font(10)
        ws.row_dimensions[i].height = 38
    ws.cell(19, 2, "ЛЕГЕНДА СТАТУСОВ").font = _font(12, True, NAVY)
    legend = [
        ("ПРОЙДЕНО", "Критерий достигнут; есть результат, дата, исполнитель и доказательство."),
        ("НЕ ПРОЙДЕНО", "Критерий не достигнут; обязателен ID дефекта."),
        ("ЗАБЛОКИРОВАНО", "Проверка не выполнена из-за препятствия; не PASS."),
        ("НЕ ПРИМЕНИМО", "Не относится к данной поставке; нужно обоснование комиссии."),
        ("В РАБОТЕ", "Проверка начата, результат не зафиксирован."),
        ("НЕ НАЧАТО", "Исходное состояние; не результат."),
    ]
    for i, (st, desc) in enumerate(legend, 20):
        c = ws.cell(i, 2, st); c.fill = _fill(STATUS_COLORS[st][0]); c.font = _font(10, True, STATUS_COLORS[st][1]); c.alignment = _align(True, "center", "center")
        ws.cell(i, 3, desc).font = _font(10); ws.merge_cells(start_row=i, start_column=3, end_row=i, end_column=4)
    ws.cell(27, 2, "ОСОБЕННОСТИ ДОКАЗАТЕЛЬСТВ").font = _font(12, True, NAVY)
    notes = [
        "В столбец N вносить имя файла/путь в защищённом хранилище, SHA-256, страницу/раздел либо ID протокола. Сырые реальные ПДн не вкладывать в журнал/исходный код.",
        "Даты в K — дата фактического выполнения. Для повторной проверки обязательно указать новую сборку; старые доказательства сохраняются как история.",
        "Формулы «Сводки» рассчитаны на диапазоны строк 6–53 (ПМИ), 6–29 (ПСИ), 6–205 (дефекты). Не вставлять строки внутри таблиц без проверки диапазонов; новые проверки — только утверждённой редакцией.",
        "Строки с НЕ ПРИМЕНИМО не считаются PASS, но не входят в числитель доли PASS; блокирующая N/A допустима только по письменному решению комиссии.",
        "Цветовая заливка статусов и красное выделение пустого ID дефекта при FAIL/BLOCKED — вспомогательные; итог оценивает комиссия.",
        "Источники требований к процессу: ГОСТ 19.301-79, ГОСТ 34.603-92; медицинский контур — ГОСТ IEC 62304-2022, ГОСТ ISO 13485-2017, ГОСТ ISO 14971-2021; регистрация — актуальная редакция ПП РФ №1684. Перед официальным применением проверить актуальность.",
    ]
    for i, text in enumerate(notes, 28):
        ws.merge_cells(start_row=i, start_column=2, end_row=i, end_column=4)
        ws.cell(i, 2, text).alignment = _align(True); ws.cell(i, 2).font = _font(10); ws.row_dimensions[i].height = 34
    ws.merge_cells("B35:D35")
    ws.cell(35, 2, "Статус: проект для заполнения. Пересчёт сводки выполняется в Excel/LibreOffice; на момент генерации все проверки — НЕ НАЧАТО.").font = _font(10, True, "9C0006")
    ws.cell(35, 2).alignment = _align(True); ws.row_dimensions[35].height = 34
    wb._sheets = [ws, ws_pmi, ws_psi, wb["Дефекты"], wb["Сводка"]]
    wb.active = 0
    out = OUT / f"Журнал_проверок_ПреОпКонтроль_v{C.RELEASE}.xlsx"
    wb.save(out)
    return out


if __name__ == "__main__":
    print(build_journal())
