# -*- coding: utf-8 -*-
"""Краткие клинические данные из документов без лабораторных показателей.

Нужны для столбца «Результат»: группа крови, инфекционные маркеры, заключения
ЭКГ, терапевта и анестезиолога должны быть видны и у просроченных, и у
нерегламентированных обследований.
"""
import re
from typing import Iterable, List, Optional


def _clean(value) -> str:
    text = str(value or "").replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text).strip(" ;:-,.\t")
    text = re.sub(r"\s+([.,;:])", r"\1", text)
    return text.replace("|", "/")


_LATIN_KEEP = {
    "d", "rh", "kell", "asa", "bi", "rads", "ct", "mri", "ekg",
    "igg", "iga", "igm", "hbsag", "anti", "hcv", "hbv", "hiv",
    "ca", "he4", "roma", "psa", "c", "e", "k", "acb", "ecst",
}


def _scrub_conclusion(text: str) -> str:
    """Убрать обрывки OCR-мусора из заключения, сохранив клинический смысл."""
    text = _clean(text)
    # В тот же абзац OCR часто склеивает направление на дообследование.
    text = re.split(
        r"\b(?:УЗИ\s+молочн\w*|дообслед\w*|рекоменд\w*|консультац\w*|"
        r"Определение\s+фенотипа|Цитологическое\s+исследован\w*|"
        r"Микроскопическое\s+исследован\w*|Инструментальная\s+диагностика|"
        r"Манипуляции|Немедикаментозное\s+лечение|Важно(?=\s*:))\b",
        text, maxsplit=1, flags=re.I,
    )[0]
    # Короткие чисто латинские токены в русском заключении — обычно мусор
    # («eT '», «iE | “A», «MEE oa», «fro >»). Аббревиатуры/маркеры оставляем.
    text = text.replace("\\", "/")
    text = re.sub(
        r"[A-Za-z]+",
        lambda m: m.group(0) if (m.group(0).lower() in _LATIN_KEEP
                                or len(m.group(0)) >= 5) else " ",
        text,
    )
    text = re.sub(r"[\"'“”‘’|]+", " ", text)
    text = re.sub(r"(?<!\w)/(?!\w)", " ", text)
    text = re.sub(r"([А-Яа-яЁё])\1{2,}", r"\1\1", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s+([.,;:])", r"\1", text)
    text = re.sub(r"\bЗаключение\s*:\s*[).\s]*$", "", text, flags=re.I)
    text = re.sub(r",\s*$", "", text)
    return _clean(text)


def _lines(text: str) -> List[str]:
    result = []
    for raw in (text or "").splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        if line:
            if re.fullmatch(r"\[стр\.\s*\d+\]", line):
                continue  # служебный маркер страницы не является границей текста
            result.append(line)
    return result


def _shorten(text: str, limit: int = 1400) -> str:
    text = _clean(text)
    if len(text) <= limit:
        return text
    raw = text[:limit]
    # Не обрывать заключение посередине фразы, если перед лимитом есть конец
    # предложения. Иначе — по границе слова.
    ends = list(re.finditer(r"[.!?](?=\s)", raw))
    if ends and ends[-1].end() >= int(limit * 0.55):
        return raw[:ends[-1].end()].rstrip()
    cut = raw.rsplit(" ", 1)[0].rstrip(" ,;:-")
    return cut + "…"


def _clinical_prefix(text: str) -> str:
    """Только часть до анамнеза/рекомендаций/диагноза — без бытовых отрицаний."""
    kept = []
    for line in _lines(text):
        if re.match(r"^(?:АНАМНЕЗ|РЕКОМЕНДАЦИИ|ДИАГНОЗ\b)", line, re.I):
            break
        kept.append(line)
    return "\n".join(kept)


def _status_value(raw: str) -> str:
    low = raw.lower().replace("ё", "е")
    if low.startswith("отриц") or "не обнаруж" in low:
        return "отрицательно"
    if low.startswith("полож"):
        return "положительно"
    if low.startswith("не реактив") or low.startswith("нереактив"):
        return "не реактивно"
    if "реактив" in low:
        return "реактивно"
    if "обнаруж" in low:
        return "обнаружено"
    return _clean(raw)


STATUS_RX = re.compile(
    r"(не\s+обнаруж\w*|отрицательн\w*|отриц\.|положительн\w*|положит\.|"
    r"не\s*реактив\w*|реактивн?\w*|обнаружен[оы]?)",
    re.I,
)


def _marker_status(lines: List[str], marker_rx: str) -> Optional[str]:
    """Ищет значение теста в строке маркера или следующих строках (переносы OCR)."""
    rx = re.compile(marker_rx, re.I)
    for index, line in enumerate(lines):
        if not rx.search(line):
            continue
        # В таблицах ЛИС название теста и его результат могут разделять
        # несколько строк единиц/референсов/даты. Смотрим шире вперёд.
        window = " ".join(lines[index:index + 12])
        match = STATUS_RX.search(window)
        if match:
            value = _status_value(match.group(1))
            if value:
                return value
        # Иногда OCR-порядок обратный: сначала «Отрицательный», затем
        # описание тест-системы с названием маркера. Берём ближайший
        # статус выше, но только в пределах небольшого блока строк.
        for previous in reversed(lines[max(0, index - 8):index]):
            match = STATUS_RX.search(previous)
            if match:
                value = _status_value(match.group(1))
                if value:
                    return value
    return None


def group_summary(text: str) -> str:
    """Группа крови, Rh, фенотип/Kell и аллоиммунные антитела."""
    parts: List[str] = []
    group_lines = _lines(text)
    group = re.search(
        r"Группа\s+крови(?:\s*\(\d+\))?\s*(?:[:\-–—]\s*)?"
        r"([ABАВ0ОO]{1,3}\s*\(\s*[0IVXА-ЯA-Za-zivx]{1,5}\s*\))",
        text, re.I,
    )
    if not group:
        # Формат «Определение группы крови по системе АВ0» →
        # «III (Bα) (третья)»: это строка результата, а не название услуги.
        for index, line in enumerate(group_lines):
            if not re.search(r"Определени\w*\s+группы\s+крови", line, re.I):
                continue
            for following in group_lines[index + 1:index + 4]:
                match = re.search(
                    r"\b([IVX]{1,4}\s*\(\s*[ABАВ][^)]{0,12}\)(?:\s*\([^)]{1,30}\))?)",
                    following,
                )
                if match:
                    parts.append("Группа крови: " + _clean(match.group(1)))
                    break
            if any(p.startswith("Группа крови:") for p in parts):
                break
    if group:
        parts.append("Группа крови: " + _clean(group.group(1)))
    for index, line in enumerate(group_lines):
        match = re.match(r"Резус(?:\s*[- ]?\s*фактор|\s+принадлежность)?\b(.*)$", line, re.I)
        if not match:
            continue
        tail = re.sub(r"^\s*[:\-–—]*\s*RH\d+[^\s]*", "", match.group(1), flags=re.I)
        tail = _clean(tail).lstrip(" :-–—")
        if not tail and index + 1 < len(group_lines):
            tail = _clean(group_lines[index + 1])
        if tail and len(tail) <= 70 and not re.search(r"^(?:фактор|принадлежность)$", tail, re.I):
            parts.append("Резус-фактор: " + tail)
        break
    if not any(p.startswith("Резус-фактор:") for p in parts):
        for index, line in enumerate(group_lines):
            if not re.search(r"Определени\w*\s+резус\w*\s+фактор", line, re.I):
                continue
            for following in group_lines[index + 1:index + 3]:
                value = _clean(following)
                if re.search(r"положит|\(\s*\+\s*\)", value, re.I):
                    parts.append("Резус-фактор: положительный (+)")
                    break
                if re.search(r"отрицат|\(\s*[-−]\s*\)", value, re.I):
                    parts.append("Резус-фактор: отрицательный (-)")
                    break
            if any(p.startswith("Резус-фактор:") for p in parts):
                break
    # В бланке сначала идёт название услуги «Определение фенотипа
    # эритроцитов по антигенам C,c,E,e,K», а уже ниже — сам результат.
    # Нельзя выдавать перечень антигенов из названия за фенотип пациента.
    phenotype_value = ""
    for line in group_lines:
        if re.search(r"определени\w*\s+фенотип\w*\s+эритроцитов", line, re.I):
            continue
        match = re.match(r"^\s*Фенотип(?!\w)\s*(?:эритроцитов\s*)?[:\-–—]?\s*(.+)$", line, re.I)
        if not match:
            continue
        raw_value = match.group(1).rstrip()
        value = _clean(raw_value)
        value = re.sub(r"^Фенотип\w*\s*[:\-–—]?\s*", "", value, flags=re.I).strip()
        # У фенотипа конечный минус — клинический результат K(-, а не мусор.
        # _clean срезает дефис на конце, поэтому возвращаем его явно.
        if re.search(r"\(\s*[-−]\s*$", raw_value):
            value += "-"
        if not value or re.match(r"по\s+антигенам\b", value, re.I):
            continue
        phenotype_value = value
        break
    if not phenotype_value:
        # Некоторые бланки печатают заголовок «Фенотипирование эритроцитов»,
        # а значение — следующей строкой (иногда после строк «Антиген …»).
        for index, line in enumerate(group_lines):
            if not re.fullmatch(r"\s*Фенотипирование\s+эритроцитов\s*[:\-–—]?\s*", line, re.I):
                continue
            tail = group_lines[index + 1:index + 6]
            for position, following in enumerate(tail):
                value = re.sub(r"\s+", " ", following).strip(" ,.;")
                if not value or value.startswith("Антиген "):
                    continue
                # Сохраняем значимый конечный минус и пояснение в скобках.
                if position + 1 < len(tail) and tail[position + 1].lstrip().startswith("("):
                    value += " " + tail[position + 1].strip()
                phenotype_value = value
                break
            if phenotype_value:
                break
    if not phenotype_value:
        # ЛИС: «Rh (C,D,E,c,e) - фенотипирование» → следующая строка CcDee.
        for index, line in enumerate(group_lines):
            if not re.search(r"фенотипирован\w*", line, re.I):
                continue
            if index + 1 >= len(group_lines):
                continue
            value = _clean(group_lines[index + 1])
            if value and len(value) <= 40 and re.fullmatch(r"[A-Za-zА-Яа-я0-9;,\- ]+", value):
                phenotype_value = value
                break
    if phenotype_value:
        parts.append("Фенотип: " + phenotype_value)
    antibodies = re.search(
        r"Аллоиммунн\w*\s+(?:антиэритроцитарн\w*\s+)?антител\w*\s*[:\-–—]?\s*"
        r"([^\n]{1,70})",
        text, re.I,
    )
    if not antibodies:
        antibodies = re.search(
            r"Антиэритроцитарн\w*\s+антител\w*\s*[:\-–—]?\s*([^\n]{1,70})",
            text, re.I,
        )
    if antibodies:
        antibody_value = _clean(antibodies.group(1))
        if re.search(r"не\s+обнаруж", antibody_value, re.I):
            antibody_value = ("не обнаружены"
                              if re.search(r"не\s+обнаружены", antibody_value, re.I)
                              else "не обнаружено")
        parts.append("Аллоиммунные антитела: " + antibody_value)
    if not any(p.startswith("Аллоиммунные антитела:") for p in parts) and "kell" not in (phenotype_value or "").lower():
        for line in group_lines:
            match = re.match(r"^\s*Kell\b\s*[:\-–—]?\s*(.*)$", line, re.I)
            if not match:
                continue
            value = _clean(match.group(1))
            if re.search(r"отрицат|\(\s*[-−]\s*\)", value, re.I):
                value = "отрицательный"
            elif re.search(r"положит|\(\s*\+\s*\)", value, re.I):
                value = "положительный"
            if value:
                parts.append("Kell: " + value)
            break
    if not any(p.startswith("Аллоиммунные антитела:") for p in parts):
        for index, line in enumerate(group_lines):
            if not re.search(r"проб\w*\s+кумбса|антиэритроцитарн\w*\s+антител", line, re.I):
                continue
            window = " ".join(group_lines[index:index + 4])
            match = STATUS_RX.search(window)
            if match:
                parts.append("Проба Кумбса: " + _clean(match.group(1)))
                break
    return "; ".join(parts)


def infection_summary(text: str) -> str:
    """Качественные результаты ВИЧ, HBsAg и anti-HCV (в т.ч. из OCR-строк)."""
    lines = _lines(_clinical_prefix(text))
    parts: List[str] = []
    hiv = _marker_status(lines, r"(?:\bВИЧ\b|HIV)")
    if hiv:
        parts.append("ВИЧ: " + hiv)
    hbsag = _marker_status(
        lines,
        r"(?:H[ВB]sAg|HBs\s*Ag|HBs-?антиген|Гепатит\s*[ВB]\b|антиген\w*\s+гепатита\s*[ВB])",
    )
    if hbsag:
        parts.append("HBsAg: " + hbsag)
    hbcore = _marker_status(
        lines,
        r"(?:Anti-?HBcor|Anti-?HBc|HBcore|HBcAg|Анти-?\s*[НH][®ВB]?[сc][оo][гg][еe])",
    )
    if hbcore:
        parts.append("Anti-HBcore IgG: " + hbcore)
    hcv = _marker_status(lines, r"(?:Anti-?HCV|Анти-?HCV|Гепатит\s*[СC]\b|антител\w*[^\n]{0,35}гепатита\s*[СC]|HCV)")
    if hcv:
        parts.append("Anti-HCV: " + hcv)
    return "; ".join(parts)


def urine_culture_summary(text: str) -> str:
    """Посев мочи: рост/отсутствие роста микрофлоры (без антибиотикограммы)."""
    lines = _lines(text)
    for index, line in enumerate(lines):
        if not re.search(r"\bрост[ауе]?\b", line, re.I):
            continue
        block = " ".join(lines[index:index + 3])
        if not re.search(r"обнаруж|выдел|выявлен|микроорганизм", block, re.I):
            continue
        value = re.sub(r"^\s*\[\s*\d+\s*\]\s*", "", line)
        if re.search(r"не\s+(?:обнаруж|выявл|выдел)", block, re.I):
            return "Посев мочи: " + _clean(value or block)
        return "Посев мочи: " + _clean(value or block) + " (оценить по оригиналу)"
    return ""


def syphilis_summary(text: str) -> str:
    lines = _lines(_clinical_prefix(text))
    parts: List[str] = []
    trep = _marker_status(
        lines,
        r"(?:Treponema|бледной\s+трепонем|трепонем\w*\s+pallidum|Антитела\s+к\s+Treponema)",
    )
    if trep:
        parts.append("Treponema pallidum: " + trep)
    rpr = _marker_status(
        lines,
        r"(?:RPR|РМП|РПР|реакц\w*\s+микропреципитац\w*|реакц\w*\s+на\s+сифилис)",
    )
    if rpr:
        parts.append("RPR/РМП: " + rpr)
    return "; ".join(parts)


_SECTION_STOP = re.compile(
    r"^(?:Врач(?=\s*[:.]|\s|$)|Подпис|ДОКУМЕНТ|Данное\s+заключение|Рекомендаци|"
    r"Уважаемые|Узнавайте|Наведите|С\s+диагнозом|Исследование\s+(?:проводил|выполнил)|"
    r"Ответственный|Заведующий|Дата\s+выдачи|\[стр\.|\(подпись|"
    r"Примечание|Заключение\s+не\s+является|"
    r"Эластичное|Противопоказания\s+для|Степень\s+операционно|Планируется|"
    r"Группа\s+информирован|Группа\s+информированное)"
    r"|^(?:Определение\s+фенотипа|Цитологическое\s+исследован|"
    r"Микроскопическое\s+исследован|Инструментальная\s+диагностика|"
    r"Консультации\s+специалистов|Манипуляции|Лечение\b|Немедикаментозное\s+лечение|"
    r"Режим\s*:|Комплексное\s+предоперац|УЗИ\s+молочн|Дообследован)",
    re.I,
)


def _conclusion_lines(lines: List[str]) -> str:
    head = re.compile(
        r"^(?:(?:Инструментальное|Клиническое|Предварительное|Окончательное)\s+)?"
        r"Заключ[её]ние\s*(?:[:\-–—;]\s*)?(.*)$",
        re.I,
    )
    for index, line in enumerate(lines):
        match = head.match(line)
        if not match:
            continue
        rest = match.group(1).strip()
        if rest.lower().startswith("не является"):
            continue
        block = [rest] if rest else []
        for following in lines[index + 1:index + 80]:
            if _SECTION_STOP.match(following) or head.match(following):
                break
            block.append(following)
            if sum(len(part) for part in block) > 2500:
                break
        result = _clean(" ".join(block))
        if result:
            return _scrub_conclusion(result)
    return ""


def ecg_summary(text: str) -> str:
    lines = _lines(text)
    conclusion = _conclusion_lines(lines)
    if conclusion:
        return "Заключение: " + _shorten(conclusion, 1000)
    parts = []
    rhythm = re.search(r"\bРитм\s*[:\-–—]?\s*([^\n.;]+)", text, re.I)
    if rhythm:
        parts.append("Ритм: " + _clean(rhythm.group(1)))
    hr = re.search(r"(?:ЧСС|Частота\s+сокращений)\s*[:\-–—]?\s*(\d{2,3}\s*(?:уд[^\n.;]*)?)", text, re.I)
    if hr:
        parts.append("ЧСС: " + _clean(hr.group(1)))
    eos = re.search(r"(?:ЭОС|[ЭE]лектрическая\s+ось)\s*[:\-–—]?\s*([^\n.;]+)", text, re.I)
    if eos:
        parts.append("ЭОС: " + _clean(eos.group(1)))
    return "; ".join(parts)


def therapist_summary(text: str) -> str:
    lines = _lines(text)
    label = re.compile(r"Толерантность\s+к\s+оперативному\s+лечению\s*[:\-–—]?\s*(.*)$", re.I)
    for index, line in enumerate(lines):
        match = label.search(line)
        if not match:
            continue
        block = [match.group(1)] if match.group(1).strip() else []
        for following in lines[index + 1:index + 8]:
            if _SECTION_STOP.match(following):
                break
            block.append(following)
        value = _clean(" ".join(block))
        if value:
            value = _scrub_conclusion(value)
            return ("Толерантность к оперативному лечению: "
                    + _shorten(value, 1600))
    return ""


def anesthesia_summary(text: str) -> str:
    lines = _lines(text)
    parts: List[str] = []
    conclusion = _conclusion_lines(lines)
    if conclusion:
        parts.append("Заключение: " + _clean(conclusion))

    for label, title in (
        (r"Противопоказания\s+для\s+анестезии", "Противопоказания для анестезии"),
        (r"Планируется", "Планируется"),
    ):
        rx = re.compile(label, re.I)
        for index, line in enumerate(lines):
            match = rx.search(line)
            if not match:
                continue
            value = _clean(line[match.end():]).lstrip(" :-–—")
            if not value and index + 1 < len(lines):
                value = _clean(lines[index + 1])
            if value and len(value) <= 100:
                parts.append(title + ": " + value)
            break
    asa = re.search(r"(?:по\s+)?ASA\s*[:\-–—]?\s*([IVX]{1,4}|\d)\b", text, re.I)
    if asa:
        parts.append("ASA: " + _clean(asa.group(1)).upper())
    result = "; ".join(dict.fromkeys(part for part in parts if part))
    return _shorten(result, 1200)


def generic_summary(text: str) -> str:
    lines = _lines(text)
    conclusion = _conclusion_lines(lines)
    if conclusion:
        return "Заключение: " + _shorten(_scrub_conclusion(conclusion), 1400)
    for index, line in enumerate(lines):
        match = re.match(
            r"^(?:Результат\s+(?:цитологического\s+)?исследования|Цитограмма)\s*[:\-–—]?\s*(.*)$",
            line, re.I,
        )
        if match:
            block = ([match.group(1)] if match.group(1).strip() else [])
            for following in lines[index + 1:index + 5]:
                if _SECTION_STOP.match(following):
                    break
                block.append(following)
            value = _clean(" ".join(block))
            if value:
                return _shorten(_scrub_conclusion(value), 1200)
    return ""


SUMMARY_BY_TYPE = {
    "grp": group_summary,
    "inf": infection_summary,
    "urine_culture": urine_culture_summary,
    "sif": syphilis_summary,
    "ekg": ecg_summary,
    "ter": therapist_summary,
    "anes": anesthesia_summary,
}


def summarize_document(doc_type: str, text: str) -> str:
    fn = SUMMARY_BY_TYPE.get(doc_type)
    if fn is not None:
        value = fn(text or "")
        if value:
            return value
    return generic_summary(text or "")


def summarize_documents(docs: Iterable, doc_types: Iterable[str]) -> str:
    """Собирает краткие данные из подходящих документов без дублей."""
    types = list(doc_types or [])
    parts: List[str] = []
    seen_text = set()
    for doc in docs:
        if not (set(doc.all_types) & set(types)):
            continue
        text = doc.text or ""
        if text in seen_text:
            continue
        seen_text.add(text)
        before = len(parts)
        for doc_type in types:
            if doc_type not in doc.all_types:
                continue
            value = summarize_document(doc_type, text)
            if value and value not in parts:
                parts.append(value)
        if len(parts) == before:
            value = generic_summary(text)
            if value and value not in parts:
                parts.append(value)
    return "; ".join(parts)
