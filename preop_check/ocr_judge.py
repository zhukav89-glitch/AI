# -*- coding: utf-8 -*-
"""Агент-контролер распознавания: насколько можно доверять значениям OCR.

Работает локально, без LLM и внешних вызовов. Значения НЕ исправляет и не
подставляет: только выносит вердикт и называет причину.

ПОДТВЕРЖДЕНО - одинаковое значение дали два РАЗНЫХ движка, и оно проходит проверки.
ПРОВЕРИТЬ    - движки расходятся, прочитал только один, или есть подозрение.
ОШИБКА       - текст вместо числа, невозможное значение, значение не прочитано.

OCRmyPDF по умолчанию использует Tesseract, поэтому вместе они дают один голос.
Выход за референс ошибкой распознавания НЕ считается: это может быть патология.
"""
import re
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

from parser import ANALYTES, URINE_ANALYTES, LAB_TYPES, DocumentParser, Finding, _is_negative

OK, CHECK, ERROR = "ПОДТВЕРЖДЕНО", "ПРОВЕРИТЬ", "ОШИБКА"

# Если OCRmyPDF запущен с --ocr-engine rapidocr, укажите здесь "rapidocr".
ENGINE_FAMILY = {
    "tesseract": "tesseract",
    "ocrmypdf": "tesseract",
    "rapidocr": "rapidocr",
    "paddleocr": "paddleocr",
    "easyocr": "easyocr",
    "vlm": "vlm",
}
# VLM — совещательный читатель: может привлечь внимание к расхождению,
# но не является независимым детерминированным OCR и сам по себе не подтверждает.
ADVISORY_FAMILIES = {"vlm"}


# Только эти показатели крови могут быть напечатаны в процентах.
PERCENT_OK = {"гематокрит", "пти", "антитромбин", "гликир_гемоглобин"}


@dataclass
class Verdict:
    analyte: str
    page: int
    status: str
    reasons: List[str] = field(default_factory=list)
    values: Dict[str, str] = field(default_factory=dict)   # движок -> что прочитал
    file: str = ""
    in_report: bool = True      # False: основной разбор показатель не нашел


def _key(f: Finding):
    if f.range_value:
        return "r", tuple(f.range_value)
    if f.qualitative:
        return "q", _is_negative(f.qualitative)
    return ("n", round(f.value, 6)) if f.value is not None else None


def _shown(f: Finding) -> str:
    return f.value_raw or f.qualitative or "не прочитано"


def _garbled(f: Finding, spec: Dict) -> Optional[str]:
    """«1О5», «l4,2»: буквы внутри числа сразу после названия показателя."""
    if f.value is not None or f.qualitative:
        return None
    m = re.search(spec["rx"], f.raw_name, re.I)
    for tok in (f.raw_name[m.end():].split() if m else [])[:3]:
        tok = tok.strip("|:;()[]")
        if re.fullmatch(r"[\w.,]{2,8}", tok) and re.search(r"\d", tok) and re.search(r"[^\W\d_]", tok):
            return tok
    return None


def _problems(f: Finding, spec: Dict, numeric_only: bool) -> List[str]:
    bad = _garbled(f, spec)
    if bad:
        return [f"буквы внутри числа: «{bad}»"]
    if numeric_only and f.qualitative:
        return [f"текст вместо числа: «{f.qualitative}»"]
    if f.value is None and not f.qualitative:
        return ["значение не прочитано"]
    raw = (f.value_raw or "").strip()
    if re.fullmatch(r"-?0\d+", raw):
        return [f"потерян десятичный знак: «{raw}»"]
    if f.value is not None and not f.range_value:
        lo, hi = spec["plaus"]
        if not lo <= f.value <= hi:
            return [f"невозможное значение {raw} (допустимо {lo:g}–{hi:g})"]
    return []


def _maybe_lost_comma(f: Finding) -> bool:
    """Целое число при референсе с десятыми, в 10+ раз выше границы (1,5 -> 15)."""
    decs = [float(x.replace(",", ".")) for x in re.findall(r"\d+[.,]\d+", str(f.ref_raw or ""))]
    return bool(f.value is not None and f.value_raw and not re.search(r"[.,]\d", f.value_raw)
                and decs and max(decs) > 0 and f.value > 10 * max(decs))


def _norm_unit(u: Optional[str]) -> str:
    return re.sub(r"[\s.]", "", (u or "").lower())


def judge_page(readings: Dict[str, List[str]], dictionary: Dict = ANALYTES,
               fname: str = "", page: int = 1) -> Dict[str, Verdict]:
    """readings: тексты движков; независимые OCR подтверждают, VLM только советует."""
    parser, families, shown = DocumentParser(), {}, {}
    for engine, texts in readings.items():
        if engine not in ENGINE_FAMILY:
            raise ValueError(f"Неизвестный OCR-движок: {engine}; добавьте его в ENGINE_FAMILY")
        for t in texts:
            if not t:
                continue
            for a, f in parser._parse_lines(t, dictionary, fname, page).items():
                families.setdefault(a, {}).setdefault(ENGINE_FAMILY[engine], []).append(f)
                seen = shown.setdefault(a, {}).setdefault(engine, [])
                if _shown(f) not in seen:
                    seen.append(_shown(f))
    out = {}
    for a, fams in families.items():
        spec, numeric_only = dictionary[a], not a.startswith("моча:")
        votes, advisory, reasons, errors, family_notes = {}, {}, [], [], {}
        for fam, cands in fams.items():
            f = parser._merge_readings(cands, spec["plaus"])
            p = _problems(f, spec, numeric_only)
            if fam in ADVISORY_FAMILIES:
                if not p:
                    advisory[fam] = f
                continue
            if p:
                errors += [f"{fam}: {x}" for x in p]
                continue
            votes[fam] = f
            if len({_key(c) for c in cands if _key(c)}) > 1 and f.readings < 2:
                family_notes[fam] = f"{fam}: собственные чтения расходятся"
        fs = list(votes.values())
        message = []
        if fs:
            keys = [_key(f) for f in fs]
            unique_keys = set(keys)
            winner, winner_key, support, majority = fs[0], keys[0], [fs[0]], False
            info = []
            if len(fs) < 2:
                reasons.append(f"значение дал только {next(iter(votes))}, независимого подтверждения нет")
            elif len(unique_keys) > 1:
                counts = {}
                for key_value in keys:
                    counts[key_value] = counts.get(key_value, 0) + 1
                # При 3+ независимых семействах большинство (строго больше
                # половины) может подтвердить величину, даже если один движок
                # дал иное правдоподобное чтение. Ничья 2:2 и 2 голоса из 4
                # большинством не считаются; два движка из трёх — считаются.
                top_key, top_n = max(counts.items(), key=lambda item: item[1])
                if top_n >= 2 and top_n * 2 > len(fs):
                    winner_key, majority = top_key, True
                    support = [f for f in fs if _key(f) == top_key]
                    winner = support[0]
                    info.append(
                        f"движки расходятся; принято большинство {top_n} из {len(fs)}: "
                        + " / ".join(f"{k} {_shown(f)}" for k, f in votes.items()))
                else:
                    reasons.append("движки расходятся: " + " / ".join(
                        f"{k} {_shown(f)}" for k, f in votes.items()))
            else:
                winner_key, support = keys[0], fs
                # Единогласие считаем подтверждением по прежним правилам.
                majority = len(fs) >= 2
            if majority:
                # Внутреннее расхождение проигравшего семейства уже отражено
                # в «движки расходятся». Для победившего большинства это veto
                # только при 2 голосах из 3; три и более поддерживающих
                # семейства снимают его (например, Tesseract-таблица +
                # RapidOCR + PaddleOCR + EasyOCR против одного Tesseract-шума).
                if len(support) < 3:
                    reasons.extend(note for fam, note in family_notes.items()
                                   if _key(votes[fam]) == winner_key)
            else:
                reasons.extend(family_notes.values())
            if len({_norm_unit(f.unit) for f in support if f.unit}) > 1:
                reasons.append("разные единицы: " + " / ".join(str(f.unit) for f in support))
            if numeric_only and a not in PERCENT_OK and any(_norm_unit(f.unit) == "%" for f in support):
                reasons.append("единица «%» невозможна для этого показателя")
            if any(_maybe_lost_comma(f) for f in support):
                reasons.append("возможна потеря запятой: " + _shown(winner))
            for fam, vlm_finding in advisory.items():
                if _key(vlm_finding) != winner_key:
                    reasons.append(f"{fam}: видит другое — {_shown(vlm_finding)}")
                if (_norm_unit(vlm_finding.unit) and _norm_unit(winner.unit)
                        and _norm_unit(vlm_finding.unit) != _norm_unit(winner.unit)):
                    reasons.append(f"{fam}: другие единицы — {vlm_finding.unit}")
            status = CHECK if reasons else OK
            message = reasons + info + (errors if status != OK else [])
            vote_key = winner_key if status == OK else None
        elif advisory:
            status = CHECK
            reasons.append("значение прочитал только VLM-аудитор; требуется независимое подтверждение")
            message = reasons + errors
            vote_key = None
        else:
            status = ERROR
            message = reasons + errors
            vote_key = None
        out[a] = Verdict(a, page, status, message,
                         {e: " | ".join(v) for e, v in shown[a].items()}, fname)
        out[a]._vote = vote_key
    return out


def judge_case(docs: list, extracted: dict) -> List[Verdict]:
    """Вызывать ПОСЛЕ validate_finding. Обновляет Finding.recognition."""
    result, by_page = [], {}
    auxiliary_pages = set()
    page_types = {}
    for d in docs:
        for page_num in d.source_pages:
            page_types.setdefault((d.name, page_num), set()).update(d.all_types)
        for f in d.findings:
            if f.source_kind == "ocr":
                by_page.setdefault((d.name, f.source_page), []).append(f)
    # Если Tesseract не извлёк на странице ни одного показателя, вердиктов
    # для неё раньше вообще не было: новые чтения RapidOCR/PaddleOCR,
    # полученные при повторной проверке, в отчёт не попадали. Добавляем такую
    # страницу как служебный кандидат (in_report=False), не меняя основной
    # таблицы и знаменатель подтверждения.
    for d in docs:
        if getattr(d, "source", None) != "ocr":
            continue
        ed = extracted.get(d.name)
        if ed is None:
            continue
        for page in ed.pages:
            key = (d.name, page.page)
            if (page.page in d.source_pages and key not in by_page
                    and page.source in ("ocr", "none")):
                by_page[key] = []
                auxiliary_pages.add(key)
    for (name, num), findings in by_page.items():
        page = next((p for p in extracted[name].pages if p.page == num), None)
        if page is None:
            continue
        readings = {"tesseract": [t for t in (page.table_text, page.text, page.alt_text, page.alt2_text) if t]}
        readings.update(getattr(page, "engine_texts", None) or {})
        verdicts = {}
        # На странице инфекционного заключения/осмотра нет числовых
        # лабораторных показателей: не ищем там случайные «pH» или «глюкозу».
        types = page_types.get((name, num), set())
        numeric_page = not types or bool(types & (LAB_TYPES | {"oam"}))
        for urine, dic in ((False, ANALYTES), (True, URINE_ANALYTES)):
            if numeric_page and (not findings or any(f.analyte.startswith("моча:") == urine for f in findings)):
                verdicts.update(judge_page(readings, dic, name, num))
        for f in findings:
            v = verdicts.get(f.analyte) or Verdict(f.analyte, num, CHECK, ["нет данных для сверки"], {}, name)
            if v.status == OK and v._vote != _key(f):
                v.status = CHECK
                v.reasons.append(f"в отчете {_shown(f)}, движки прочитали другое")
            if f.recognition.startswith("Не распознано"):
                v.status = ERROR
                if v.values.get("rapidocr"):
                    f.recognition += f"; RapidOCR прочитал: {v.values['rapidocr']}"
            elif v.status == OK:
                f.recognition = "Подтверждено двумя независимыми OCR"
            else:
                f.recognition = "Проверить (" + "; ".join(v.reasons) + ")"
            if f.conversion and "пересчет единиц" not in f.recognition:
                f.recognition += f" (пересчет единиц: {f.conversion})"
            result.append(v)
        known = {f.analyte for d in docs if d.name == name for f in d.findings}
        for a, v in verdicts.items():
            if a not in known:
                if (name, num) in auxiliary_pages:
                    # На странице без findings Tesseract сохраняем только
                    # реально прочитанные вторичным независимым движком
                    # значения; пустые «не прочитано» — шум, не кандидаты.
                    actual = any(v.values.get(engine) not in
                                 (None, "", "—", "не прочитано")
                                 for engine in ("rapidocr", "paddleocr"))
                    if not actual:
                        continue
                v.in_report, v.status = False, CHECK if v.status == OK else v.status
                v.reasons.insert(0, "основной разбор показатель не нашел")
                result.append(v)
    return result


def _paddle_could_help(verdict: Verdict) -> bool:
    """Нужен ли третий OCR для этого вердикта (а не ошибка парсера единиц)."""
    if verdict.status == OK:
        return False
    text = " | ".join(verdict.reasons)
    if any(marker in text for marker in (
            "независимого подтверждения нет", "движки расходятся",
            "в отчете ", "только VLM")):
        return True
    if verdict.status == ERROR:
        # «отрицательно» вместо числа — согласованное чтение, не повод гонять
        # дорогой третий OCR; остальные ошибки чтения — повод.
        return not (verdict.reasons
                    and all("текст вместо числа" in reason
                            for reason in verdict.reasons))
    return False


def remaining_candidate_pages(docs_by_file: dict, extracted: dict,
                              max_pages: int = 0, engine: str = "paddleocr") -> dict:
    """Выбрать 1-based страницы с неподтверждёнными/спорными показателями.

    ``engine`` — уже имеющаяся колонка, страницы с которой не отправляем
    повторно (paddleocr для третьего чтения, easyocr для четвёртого).
    """
    result = {}
    ranked = []
    for file_name, parts in docs_by_file.items():
        doc = extracted.get(file_name)
        if doc is None:
            continue
        page_numbers = set()
        findings_by_page = {}
        for part in parts:
            for finding in getattr(part, "findings", []):
                if getattr(finding, "source_kind", None) != "ocr":
                    continue
                try:
                    page_num = int(finding.source_page)
                except (AttributeError, TypeError, ValueError):
                    continue
                if page_num > 0:
                    page_numbers.add(page_num)
                    findings_by_page.setdefault(page_num, []).append(finding)
        selected = []
        for page_num in sorted(page_numbers):
            page = next((p for p in doc.pages if p.page == page_num), None)
            if page is None or page.source not in ("ocr", "none"):
                continue
            if (page.engine_texts or {}).get(engine):
                continue
            readings = {
                "tesseract": [text for text in (
                    page.table_text, page.text, page.alt_text, page.alt2_text) if text],
            }
            readings.update(getattr(page, "engine_texts", None) or {})
            verdicts = {}
            findings = findings_by_page.get(page_num) or []
            types = set()
            for part in parts:
                if page_num in getattr(part, "source_pages", []):
                    types.update(getattr(part, "all_types", []) or [])
            numeric_page = not types or bool(types & (LAB_TYPES | {"oam"}))
            for urine, dictionary in ((False, ANALYTES), (True, URINE_ANALYTES)):
                # Как и в judge_case: не ищем «мочу» в крови и «кровь» в ОАМ.
                # Раньше ложные мочевые кандидаты на биохимическом листе
                # заставляли считать страницу нерешённой и слать её в EasyOCR.
                if numeric_page and (not findings or any(
                        str(getattr(f, "analyte", "")).startswith("моча:") == urine
                        for f in findings)):
                    verdicts.update(judge_page(readings, dictionary, file_name, page_num))
            score = sum(1 for v in verdicts.values() if _paddle_could_help(v))
            if score:
                selected.append(page_num)
                # В первую очередь берём страницы с наибольшим числом
                # неразрешённых пунктов: один дорогой проход PaddleOCR закрывает
                # там больше пробелов. При равном счёте порядок стабилен.
                ranked.append((score, file_name, page_num))
        if selected:
            result[file_name] = selected
    if max_pages and max_pages > 0 and len(ranked) > max_pages:
        keep = {(file_name, page_num) for _, file_name, page_num
                in sorted(ranked, key=lambda item: (-item[0], item[1], item[2]))[:max_pages]}
        result = {file_name: [page_num for page_num in pages
                              if (file_name, page_num) in keep]
                  for file_name, pages in result.items()}
        result = {file_name: pages for file_name, pages in result.items() if pages}
    return result


def paddle_candidate_pages(docs_by_file: dict, extracted: dict,
                           max_pages: int = 0) -> dict:
    """Страницы для третьего чтения PaddleOCR среди оставшихся спорных."""
    return remaining_candidate_pages(docs_by_file, extracted, max_pages, "paddleocr")


def easyocr_candidate_pages(docs_by_file: dict, extracted: dict,
                            max_pages: int = 0) -> dict:
    """Страницы для последнего чтения EasyOCR: только остаточные споры.

    Вызывается после PaddleOCR и повторного разбора, поэтому не тратит модель
    на страницы, где значение уже подтверждено. Сортировка — по убыванию
    числа неразрешённых показателей, с детерминированным разрешением равенства.
    """
    return remaining_candidate_pages(docs_by_file, extracted, max_pages, "easyocr")


def summary(verdicts: List[Verdict]) -> Dict:
    # Доля подтверждения считается только по показателям основной таблицы.
    # ПТИ/D-димер, которых основной разбор не нашёл, — служебные кандидаты:
    # показываем их отдельно и не разбавляем ими знаменатель.
    report_verdicts = [v for v in verdicts if v.in_report]
    service_verdicts = [v for v in verdicts if not v.in_report]
    n = {s: sum(v.status == s for v in report_verdicts) for s in (OK, CHECK, ERROR)}
    total = len(report_verdicts)
    return {"total": total, "confirmed": n[OK], "check": n[CHECK], "error": n[ERROR],
            "confirmed_percent": round(100 * n[OK] / total) if total else None,
            "items": [asdict(v) for v in report_verdicts],
            "service_total": len(service_verdicts),
            "service_items": [asdict(v) for v in service_verdicts]}


def report_section(verdicts: List[Verdict]) -> str:
    s = summary(verdicts)
    report_verdicts = [v for v in verdicts if v.in_report]
    service_verdicts = [v for v in verdicts if not v.in_report]
    if not verdicts:
        return ""
    header = ("| Файл, стр. | Показатель | Tesseract | RapidOCR | OCRmyPDF | "
              "PaddleOCR | EasyOCR | VLM | Вердикт | Причина |")
    sep = "|---|---|---|---|---|---|---|---|---|---|"
    order = {ERROR: 0, CHECK: 1, OK: 2}

    def rows(values):
        out = []
        for v in sorted(values, key=lambda x: order[x.status]):
            cells = [f"{v.file}, {v.page}", v.analyte] + \
                    [v.values.get(e, "—") for e in
                     ("tesseract", "rapidocr", "ocrmypdf", "paddleocr", "easyocr", "vlm")] + \
                    [v.status, "; ".join(v.reasons) or "—"]
            out.append("| " + " | ".join(str(c).replace("|", "/") for c in cells) + " |")
        return out

    L = ["", "## Достоверность распознавания", ""]
    if report_verdicts:
        L += [f"Подтверждено двумя независимыми OCR: {s['confirmed']} из {s['total']} "
              f"({s['confirmed_percent']}%). Проверить: {s['check']}. Ошибка чтения: {s['error']}.", "",
              "Это доля подтвержденных значений основной таблицы, а не вероятность того, "
              "что отчет верен.", "", header, sep] + rows(report_verdicts)
    if service_verdicts:
        L += ["", "### Служебные показатели вне основной таблицы", "",
              "Эти кандидаты основной разбор отчёта не нашёл; они не входят в долю "
              "подтверждения и показаны только для ручной проверки.", "", header, sep] + \
             rows(service_verdicts)
    return "\n".join(L) + "\n"
