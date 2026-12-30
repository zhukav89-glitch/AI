# -*- coding: utf-8 -*-
"""Агент «Текст для карты»: анамнез, диагноз и назначения для копирования в карту.

Работает локально, без LLM. Только переносит найденное, ничего не додумывает:
* НЕ ПРЕДСТАВЛЕН(А/Ы) - в загруженных документах не найдено;
* [СВЕРИТЬ] - найдено, но распознавание не подтверждено;
* [ВНЕСТИ ВРУЧНУЮ] - файл есть, но программа не смогла его разобрать;
* молчание протокола об аллергии не превращается в «не отягощен».
"""
import re
from datetime import date
from typing import Dict, List, Optional

from doc_summary import group_summary, summarize_document, summarize_documents
from parser import CONSULT_RX, Document

VERIFY, MANUAL = "[СВЕРИТЬ]", "[ВНЕСТИ ВРУЧНУЮ]"

NAMES = {"гемоглобин": "Гемоглобин", "эритроциты": "Эритроциты", "тромбоциты": "Тромбоциты",
         "лейкоциты": "Лейкоциты", "соэ": "СОЭ", "алт": "АЛТ", "аст": "АСТ", "ачтв": "АЧТВ",
         "пти": "ПТИ", "мно": "МНО", "пса": "ПСА", "ттг": "ТТГ", "d_димер": "D-димер",
         "протромбин_время": "Протромбиновое время", "гликир_гемоглобин": "Гликированный гемоглобин"}

# Строка карты -> (тип бланка, показатели приказа, дополнительные, если есть в бланке)
LABS = [
    ("ОАК", "oak", ["гемоглобин", "эритроциты", "тромбоциты", "лейкоциты", "соэ"], ["гематокрит"]),
    ("ОАМ", "oam", [], []),
    ("Б/х анализ крови", "bio", ["глюкоза", "мочевина", "креатинин", "билирубин", "алт", "аст", "общий белок"],
     ["холестерин"]),
    ("Электролиты крови", "elec", ["калий", "натрий"], ["хлор"]),
    ("Коагулограмма", "coag", ["ачтв", "фибриноген", "пти", "мно"], ["протромбин_время", "антитромбин"]),
]
OTHER_LABS = {"psa": ("ПСА", "пса"), "ddim": ("D-димер", "d_димер"),
              "hba1c": ("Гликированный гемоглобин", "гликир_гемоглобин"), "ttg": ("ТТГ", "ттг")}
URINE_CORE = ["моча: белок", "моча: глюкоза", "моча: лейкоциты", "моча: эритроциты"]

INFECTIONS = [
    ("RW", "sif", r"сифилис|трепонем|treponema|pallidum|\bRPR\b|\bРМП\b|\bRW\b"),
    ("ВИЧ", "inf", r"\bВИЧ\b|\bHIV\b|иммунодефицит"),
    ("Гепатит В", "inf", r"HBs\s*-?\s*Ag|гепатит\w*\s+[BВ](?![\w])"),
    ("Гепатит С", "inf", r"anti-?\s*HCV|\bHCV\b|гепатит\w*\s+[CС](?![\w])"),
]
_NEG = (r"[нh][еe]\s*[оoсc0]б\w{1,3}р(?:\w{0,3}ж\w*|\b)|не\s+выявл\w*|отрицат\w*|нереактивн\w*|"
        r"не\s*реактивн\w*|negative|non-?reactive")
_POS = r"обнаруж\w*|выявл\w*|положит\w*|реактивн\w*|positive|reactive"
_RESULT_RX = re.compile(rf"(?P<neg>{_NEG})|(?P<pos>{_POS})", re.I)

ENDINGS = [(r"узи|уздс|узи-|дуплекс", "О"), (r"флюорогр|рентгеногр|маммогр|эхокардиогр|эхо-?кг|экг|фгдс|эгдс|коагулогр", "А"),
           (r"электролиты|онкомаркеры", "Ы")]

STUDY_ORDER = ["ekg", "flg", "uzdg", "uzi", "echo", "bca", "egds", "mammo", "breast_us", "flora", "cyto",
               "tumor", "stool", "ter", "anes", "gyn"]
# Файл не классифицирован, но название или текст подсказывает, что это за обследование.
HINTS = {
    "oak": r"\bоак\b|общий анализ крови", "oam": r"\bоам\b|анализ мочи", "bio": r"биохим",
    "elec": r"электролит", "coag": r"коагул", "grp": r"групп\w*\s+крови",
    "sif": r"сифилис|\brw\b", "inf": r"гепатит|\bвич\b|hbs|hcv",
    "ekg": r"\bэкг\b|электрокардиогр", "flg": r"\bогк\b|флюорогр|\bфлг\b|рентген\w*\s+(?:груд|л[её]гк)",
    "uzdg": r"уздс|вен\s+н", "uzi": r"узи\s+(?:обп|омт|брюш|мало)", "egds": r"фгдс|гастроскоп",
    "echo": r"эхо-?кг", "bca": r"\bбца\b", "breast_us": r"узи\s+м(?:ж\b|олочн)", "flora": r"флор",
    "cyto": r"цитолог", "ter": r"терапевт", "anes": r"анестезиол", "gyn": r"гинеколог",
}
SECTIONS = {
    "chronic": r"хронические\s+заболевания|хроническ\w*\s*/\s*перенес[её]нн\w*\s+заболевания|"
               r"(?:имеет\s+)?сопутствующие\s+заболевания|сопутствующая\s+патология|"
               r"перенес[её]нные(?:\s+и\s+хронические)?\s+заболевания",
    "therapy": r"принимаемая\s+терапия|постоянная\s+терапия|постоянная\s+лекарственная\s+терапия|"
               r"принимаемые\s+(?:лекарственные\s+)?препараты|лекарственная\s+терапия|"
               r"получает\s+(?:базисную\s+)?терапию|при[её]м\s+медикаментов(?:,\s*пищевых\s+добавок)?|"
               r"постоянный\s+при[её]м\s+(?:лекарств\w*|препаратов)|постоянно\s+принимает|принимает\s+постоянно",
    "allergy": r"аллергоанамнез|аллергологический\s+анамнез|аллергические\s+реакции|аллергия|"
               r"непереносимость\s+лекарств\w*(?:\s+\w+)?",
    "diag_extra": r"сопутствующий(?:\s+диагноз)?|сопутствующие\s+диагнозы|осложнения(?:\s+основного(?:\s+\w+)?)?",
    "diagnosis": r"(?:основной|клинический|предварительный|заключительный|окончательный|направительный)\s+диагноз|"
                 r"диагноз(?:\s+(?:основной|клинический|предварительный|заключительный|окончательный|при\s+направлении))?|"
                 r"основное\s+заболевание",
    "operation": r"планируем(?:ая\s+операция|ое\s+(?:оперативное\s+)?вмешательство)|"
                 r"планируется\s+(?:операция|оперативное\s+вмешательство|проведение)|название\s+операции",
    "anesthesia": r"планируется|вид\s+анестезии|планируем(?:ая\s+анестезия|ое\s+анестезиологическое\s+пособие)",
    "conclusion": r"заключение",
    "stop": r"жалобы|(?:гинеколог\w*\s+)?анамнез(?:\s+\w+){0,2}|состояние\s+пациента|"
            r"объективн\w+(?:\s+\w+){0,2}|физикальн\w+\s+обследован\w*|"
            r"рекомендации|рекомендовано|назначения|"
            r"status\s+\w+|наследственность|вредные\s+привычки|общее\s+состояние|кожные\s+покровы|\bасa\b|asa|"
            r"противопоказания(?:\s+\w+){0,3}|шкала\s+\w+|план\s+(?:обследования|лечения)|осмотр|"
            r"перенес[её]нные\s+операции|операции|травмы|гемотрансфузии|эпид\w*(?:\s+\w+)?|"
            r"туберкул[её]з[^:\n]{0,80}|злокачественн\w*\s+образован\w*|операции\s*/\s*травмы|"
            r"отягощ[её]нн\w*\s+наследственность|курение|употребление\s+алкоголя|"
            r"контакт\s+с\s+профессиональн\w*[^:\n]{0,80}|гемотрансфузионн\w*\s+анамнез|"
            r"врач|подпись|дата|пациент|лист\s+нетрудоспособности|описание|протокол|оборудование|аппарат",
}
_HEAD_RX = re.compile(
    r"(?im)(?:^[ \t\d.)•*–-]*|(?<=[.;]\s))(?:" + "|".join(f"(?P<{k}>{v})" for k, v in SECTIONS.items()) +
    r")[ \t]*(?::|[ \t]+[–—-][ \t]|(?=\n)|$)")
_SIGN_RX = re.compile(r"(?im)^\s*(?:врач\b|подпись|дата\b|исследование\s+(?:провел|выполнил)|\(подпись|М\.\s?П\.)")
_NO_ALLERGY = re.compile(r"не\s+отягощ|отриц|отсутств|\bнет\b|не\s+было|спокоен|не\s+отмеча|без\s+особенност", re.I)
COMORB_RX = {
    "сд": r"сахарн\w*\s+диабет", "ибс": r"\bИБС\b|ишемическ\w*\s+болезн|гипертон|гипертенз|\bХСН\b|\bГБ\b",
    "аритмия": r"аритми|фибрилляц|экстрасистол", "хобл": r"\bХОБЛ\b|бронхиальн\w*\s+астм",
    "язва": r"язвенн\w*\s+болезн|язва\s+(?:желуд|двенадц)",
    "щитовидка": r"гипотире|гипертире|тиреоидит|щитовидн|\bзоб\b", "анемия": r"анеми",
    "тромбозы": r"тромбоз|варикоз|тромбофлеб|\bВБНК\b", "неврология": r"\bОНМК\b|инсульт|эпилепс",
}


def _d(x: Optional[date]) -> str:
    return x.strftime("%d.%m.%Y") if x else "[ДАТА НЕ НАЙДЕНА]"


def _clean(t: str) -> str:
    t = re.sub(r"\[стр\. \d+\]", " ", t or "")
    return re.sub(r"\s+", " ", t).strip(" \t:;–—-")


def _dot(t: str) -> str:
    return t if t.endswith((".", "!", "?", "]")) else t + "."


def sections(text: str) -> Dict[str, List[str]]:
    """Разделы протокола по известным заголовкам, дословно."""
    out: Dict[str, List[str]] = {}
    heads = list(_HEAD_RX.finditer(text or ""))
    for i, m in enumerate(heads):
        if m.lastgroup == "stop":
            continue
        body = text[m.end(): heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        sign = _SIGN_RX.search(body)
        body = _clean(body[:sign.start()] if sign else body)
        if body and body not in out.setdefault(m.lastgroup, []):
            out[m.lastgroup].append(body)
    return {k: v for k, v in out.items() if v}


def _is_consult(d: Document) -> bool:
    if d.doc_type in ("ter", "anes", "gyn"):
        return True
    return d.doc_type is None and bool(CONSULT_RX.search((d.text or "")[:1500]))


def _specialty(d: Document) -> str:
    known = {"ter": "терапевт", "anes": "анестезиолог", "gyn": "гинеколог"}
    if d.doc_type in known:
        return known[d.doc_type]
    m = re.search(r"врача?\s*-?\s*([а-яё]+(?:-[а-яё]+)*)", (d.text or "")[:1500], re.I)
    return m.group(1).lower() if m else "врач"


def _unsure(f) -> bool:
    return not (f.recognition or "").startswith(("Подтверждено", "Исправлено"))


def _norm(f) -> str:
    n = lambda v: f"{v:g}".replace(".", ",")
    if f.ref_low is not None and f.ref_high is not None:
        return f"норма {n(f.ref_low)}–{n(f.ref_high)}"
    if f.ref_high is not None:
        return f"норма до {n(f.ref_high)}"
    if f.ref_low is not None:
        return f"норма от {n(f.ref_low)}"
    return "норма на бланке не распознана"


def _rank(f) -> int:
    r = f.recognition or ""
    return 2 if r.startswith("Не распознано") else 1 if _unsure(f) else 0


class CardTextBuilder:
    """build() -> {"text": текст для карты, "checks": [что проверить до вставки]}"""

    def __init__(self, docs, extracted, analysis, card, surgery_date, direction="", operation="",
                 anesthesia="", diagnosis="", comorbidity_keys=None):
        self.docs, self.extracted, self.analysis = docs, extracted or {}, analysis
        self.card, self.surgery = card, surgery_date
        self.direction, self.operation = direction.strip(), operation.strip()
        self.anesthesia, self.diagnosis = anesthesia.strip(), diagnosis.strip()
        self.comorb = set(comorbidity_keys or [])
        self.rules = [r.rule for r in analysis.rule_results]
        self.consults = [d for d in docs if _is_consult(d)]
        self.sect = [(d, sections(d.text)) for d in self.consults]
        self.checks: List[str] = []
        self.todo: List[str] = []
        self.done_types = set()

    # --- служебное -------------------------------------------------------
    def _check(self, s):
        if s not in self.checks:
            self.checks.append(s)

    def _order(self, s):
        if s not in self.todo:
            self.todo.append(s)

    def _rule(self, *types):
        return next((r for r in self.rules if set(types) & set(r.doc_types)), None)

    def _unread(self, *types) -> List[Document]:
        """Загружен, но не классифицирован, а имя файла или начало текста похоже на нужный."""
        rx = "|".join(HINTS[t] for t in types if t in HINTS)
        return [d for d in self.docs if d.doc_type is None and not _is_consult(d) and rx
                and (re.search(rx, d.name, re.I) or re.search(rx, (d.text or "")[:600], re.I))]

    def _absent(self, title, types, word="НЕ ПРЕДСТАВЛЕН") -> str:
        files = self._unread(*types)
        if files:
            self._check(f"{title}: файл загружен, но не разобран ({', '.join(d.name for d in files)})")
            return f"- {title}: {MANUAL} (файл загружен, программа его не разобрала)"
        rule = self._rule(*types)
        self._order(rule.name if rule else title)
        if word == "НЕ ПРЕДСТАВЛЕН":  # согласование по первому слову названия
            word += next((end for rx, end in ENDINGS if re.match(rx, title, re.I)), "")
        return f"- {title}: {word}"

    def _expired(self, title, when, *types):
        rule = self._rule(*types)
        if not rule or rule.validity_days is None or not self.surgery:
            return
        if when is None:
            self._check(f"{title}: дата не найдена, срок годности не проверен")
            return
        days = (self.surgery - when).days
        if days > rule.validity_days:
            self._order(f"{title}: повторить (от {_d(when)}, срок годности {rule.validity_days} дн., прошло {days})")
        elif days < 0:
            self._check(f"{title}: дата {_d(when)} позже даты аудита")

    def _date_check(self, title, d):
        if d.exam_date and re.search(r"провер|нескольким чтениям|соседн", d.date_basis or "", re.I):
            self._check(f"{title}: дата {_d(d.exam_date)} определена неуверенно ({d.name})")

    # --- лаборатория -----------------------------------------------------
    def _value(self, f, title) -> str:
        name = NAMES.get(f.analyte, f.analyte.replace("моча: ", "").capitalize())
        rec = f.recognition or ""
        if rec.startswith("Не распознано") or (f.value is None and not f.qualitative):
            self._check(f"{title}, {name}: {rec or 'не распознано'}")
            return f"{name} {MANUAL}"
        s = f"{name} {f.fmt()} ({_norm(f)})"
        if _unsure(f):
            self._check(f"{title}, {name}: {rec}")
            s += f" {VERIFY}"
        return s

    def _blanks(self, analytes):
        """Бланки с показателями группы, от свежего к старому, без повторов одного листа."""
        out, seen = [], set()
        for d in sorted(self.docs, key=lambda d: d.exam_date or date.min, reverse=True):
            vals = {}
            for f in d.findings:
                k = (f.source_file or d.name, f.source_page, f.analyte, f.value_raw or f.qualitative)
                if f.analyte in analytes and k not in seen:
                    seen.add(k)
                    vals[f.analyte] = f
            if vals:
                out.append((d, vals))
        return out

    def _lab(self, title, typ, required, extra) -> Optional[str]:
        self.done_types.add(typ)
        blanks = self._blanks(required + extra)
        if not any(set(v) & set(required) for _, v in blanks):
            present = [d for d in self.docs if typ in d.all_types]
            if present:
                self._check(f"{title}: бланк есть, показатели не распознаны ({present[0].name})")
                return f"- {title} от {_d(present[0].exam_date)}: {MANUAL}"
            return self._absent(title, [typ])
        # Показатели берутся из самого свежего бланка; недостающие - из старого со своей датой.
        parts, have = [], set()
        for d, vals in blanks:
            names = [a for a in required + extra if a in vals and a not in have
                     and not any(o is not d and o.exam_date == d.exam_date and a in v
                                 and _rank(v[a]) < _rank(vals[a]) for o, v in blanks)]
            if not names:
                continue
            have.update(names)
            parts.append(f"от {_d(d.exam_date)}: " + ", ".join(self._value(vals[a], title) for a in names))
            self._date_check(title, d)
            need = [NAMES.get(a, a.capitalize()) for a in names if a in required]
            if need:
                self._expired(title if len(parts) == 1 else f"{title} ({', '.join(need)})", d.exam_date, typ)
        missing = [NAMES.get(a, a.capitalize()) for a in required if a not in have]
        line = f"- {title} " + "; ".join(parts)
        if missing:
            line += f"; {', '.join(missing)} - НЕ ПРЕДСТАВЛЕН{'Ы' if len(missing) > 1 else ''}"
            self._order(f"{title}: {', '.join(missing)}")
        return line

    def _urine(self) -> str:
        self.done_types.add("oam")
        names = {f.analyte for d in self.docs for f in d.findings if f.analyte.startswith("моча:")}
        blanks = self._blanks(names)
        if not blanks:
            present = [d for d in self.docs if "oam" in d.all_types]
            if present:
                self._check(f"ОАМ: бланк есть, показатели не распознаны ({present[0].name})")
                return f"- ОАМ от {_d(present[0].exam_date)}: {MANUAL}"
            return self._absent("ОАМ", ["oam"])
        d, vals = blanks[0]
        self._date_check("ОАМ", d)
        self._expired("ОАМ", d.exam_date, "oam")
        bad, unsure = [], []
        for a, f in vals.items():
            short = a.replace("моча: ", "")
            negative = bool(f.qualitative and re.match(_NEG + r"|отр|норма", f.qualitative, re.I))
            if _unsure(f) or (f.value is None and not f.qualitative):
                unsure.append(short)
            elif getattr(f, "comparator", None):
                # Порог «>1,030» нельзя трактовать как точное значение нормы.
                unsure.append(short)
            elif f.in_range is False or (f.qualitative and not f.range_value and not negative):
                bad.append(f"{short} {f.fmt()} ({_norm(f)})")
            elif f.in_range is None and not negative and not f.value == 0:
                unsure.append(short)
        unsure += [a.replace("моча: ", "") for a in URINE_CORE if a not in vals]
        head = f"- ОАМ от {_d(d.exam_date)}: "
        if unsure:
            self._check("ОАМ: не подтверждены " + ", ".join(unsure))
            tail = f"{VERIFY} (не подтверждены: {', '.join(unsure)})"
            return head + (f"выявлено: {', '.join(bad)}; " if bad else "") + tail
        return head + (f"выявлено: {', '.join(bad)}" if bad else "без патологии")

    # --- инфекции ---------------------------------------------------------
    @staticmethod
    def _marker(text, rx) -> Optional[str]:
        """neg | pos | mixed | None по строкам рядом с названием маркера."""
        lines = [l for l in (text or "").splitlines() if l.strip()]
        others = "|".join(r for _, _, r in INFECTIONS if r != rx)
        got = set()
        for i, line in enumerate(lines):
            m = re.search(rx, line, re.I)
            if not m:
                continue
            # Результат может быть перенесён на следующую строку, в том числе
            # «не» на одной строке и «обнаружено» на другой. Склеиваем окно
            # до следующего маркера и ищем отрицание/положительность в нём.
            window = [line[m.end():]]
            for following in lines[i + 1: i + 4]:
                if re.search(others, following, re.I) or re.search(rx, following, re.I):
                    break
                window.append(following)
            r = _RESULT_RX.search(" ".join(window))
            if r:
                got.add(r.lastgroup)
        return None if not got else got.pop() if len(got) == 1 else "mixed"

    def _infections(self) -> List[str]:
        self.done_types |= {"sif", "inf"}
        groups, extra = {}, []
        pool = sorted((d for d in self.docs if not _is_consult(d)
                       and (d.doc_type is None or {"sif", "inf"} & set(d.all_types))),
                      key=lambda d: d.exam_date or date.min, reverse=True)
        for title, typ, rx in INFECTIONS:
            hit = next(((d, r) for d in pool for r in [self._marker(d.text, rx)] if r), None)
            if hit is None:
                seen = [d for d in pool if re.search(rx, d.text or "", re.I) or re.search(rx, d.name, re.I)]
                if seen:
                    self._check(f"{title}: бланк есть, результат не распознан ({seen[0].name})")
                    extra.append(f"- {title} от {_d(seen[0].exam_date)}: {MANUAL}")
                else:
                    self._order(title)
                    extra.append(f"- {title}: НЕ ПРЕДСТАВЛЕН")
                continue
            d, res = hit
            sure = (d.source == "text_layer" or self._rapid(d, rx) == res
                    or self._paddle(d, rx) == res)
            self._date_check(title, d)
            self._expired(title, d.exam_date, typ)
            if res == "pos":
                self._check(f"{title}: ОБНАРУЖЕНО, обязательно сверить с оригиналом ({d.name})")
            elif res == "mixed":
                self._check(f"{title}: в бланке есть и отрицательный, и положительный результат ({d.name})")
            elif not sure:
                self._check(f"{title}: отрицательный результат прочитан одним OCR ({d.name})")
            word = {"neg": "не обнаружены", "pos": "ОБНАРУЖЕНЫ", "mixed": "результат неоднозначен"}[res]
            mark = "" if sure and res == "neg" else f" {VERIFY}"
            groups.setdefault((d.exam_date, word + mark), []).append(title)
        return [f"- {', '.join(t)} от {_d(when)}: {word}" for (when, word), t in groups.items()] + extra

    def _rapid(self, d, rx) -> Optional[str]:
        return self._engine_marker(d, rx, "rapidocr")

    def _paddle(self, d, rx) -> Optional[str]:
        return self._engine_marker(d, rx, "paddleocr")

    def _engine_marker(self, d, rx, engine: str) -> Optional[str]:
        ed = self.extracted.get(d.name.split(" [стр.")[0])
        texts = [t for p in (ed.pages if ed else []) if p.page in d.source_pages
                 for t in (getattr(p, "engine_texts", None) or {}).get(engine, [])]
        return self._marker("\n".join(texts), rx) if texts else None

    # --- группа крови, протоколы ------------------------------------------
    def _blood_group(self) -> Optional[str]:
        self.done_types.add("grp")
        ds = [d for d in self.docs if "grp" in d.all_types]
        if not ds:
            return self._absent("Группа крови, резус-фактор, фенотип, антитела, Kell", ["grp"], "НЕ ПРЕДСТАВЛЕНЫ") \
                if self._rule("grp") else None
        d = max(ds, key=lambda d: d.exam_date or date.min)
        # Последний бланк может содержать только группу/Rh, а фенотип и
        # антитела — быть в другом бланке того же комплекта (в пределах30дн).
        # Собираем их так же, как основной отчёт, иначе карта теряет данные.
        group = [x for x in ds if x.exam_date is None or d.exam_date is None
                 or (d.exam_date - x.exam_date).days <= 30]
        ordered = sorted(group, key=lambda x: x.exam_date or date.min, reverse=True)
        summary = summarize_documents(ordered, ["grp"])
        if not summary:
            summary = group_summary(d.text)
        if summary:
            ocr_sources = [x.name for x in group if x.source == "ocr"]
            if ocr_sources:
                self._check("Группа крови и резус: данные прочитаны со скана, сверить ("
                            + ", ".join(ocr_sources) + ")")
                summary += f" {VERIFY}"
            return f"- Группа крови, резус-фактор, фенотип, антитела, Kell от {_d(d.exam_date)}: {summary}"
        self._check(f"Группа крови и резус: внести по оригиналу, программа их не подтверждает ({d.name})")
        return f"- Группа крови, резус-фактор, фенотип, антитела, Kell от {_d(d.exam_date)}: {MANUAL}"

    def _study_title(self, typ, d) -> str:
        if typ == "flg":
            t = (d.text if d else "") or ""
            if re.search(r"\bМСКТ\b|\bКТ\b|компьютерн\w*\s+томогр", t, re.I):
                return "МСКТ ОГК"
            return "Флюорография ОГК" if re.search(r"флюорогр|\bФЛГ\b", t, re.I) else "Рентгенография ОГК"
        fixed = {"uzdg": "УЗДС вен нижних конечностей", "ekg": "ЭКГ"}
        return fixed.get(typ) or (d.doc_title.split(" + ")[0] if d else typ)

    def _study(self, typ) -> List[str]:
        self.done_types.add(typ)
        rule = self._rule(typ)
        ds = [d for d in self.docs if typ in d.all_types]
        if not ds:
            title = {"flg": "Рентгенография/МСКТ ОГК", "uzdg": "УЗДС вен нижних конечностей"}.get(typ) or \
                (rule.name if rule else None)
            if not title or (not rule and not self._unread(typ)):
                return []
            return [self._absent(title, rule.doc_types if rule else [typ])]
        ds.sort(key=lambda d: d.exam_date or date.min, reverse=True)
        out = []
        # ЭКГ и осмотры: только последний; разные УЗИ - каждое отдельной строкой.
        for i, d in enumerate(ds if typ == "uzi" else ds[:1]):
            title = self._study_title(typ, d)
            self._date_check(title, d)
            if i == 0:
                self._expired(title, d.exam_date, typ)
            # Используем те же очищенные краткие данные, что и в таблице
            # отчёта: ЭКГ без раздела «Заключение» переносит ритм/ЧСС, а
            # терапевт — только толерантность, без плана и служебных списков.
            summary_text = summarize_document(typ, d.text)
            if not summary_text and typ == "bca":
                # Заключение дуплекса может быть на следующей странице-продолжении
                # без даты/заголовка. Основной отчёт уже склеивает такой комплект.
                recent = [x for x in ds if x.exam_date is None or d.exam_date is None
                          or (d.exam_date - x.exam_date).days <= 30]
                summary_text = summarize_documents(recent, [typ])
            if not summary_text and typ in ("ter", "anes", "gyn"):
                out.append(f"- {title} от {_d(d.exam_date)}")
                continue
            if not summary_text:
                self._check(f"{title}: раздел «Заключение» не найден ({d.name})")
                out.append(f"- {title} от {_d(d.exam_date)}: {MANUAL}")
                continue
            line = f"- {title} от {_d(d.exam_date)}: {summary_text}"
            if d.source == "ocr":
                self._check(f"{title}: данные прочитаны со скана, сверить текст ({d.name})")
                line += f" {VERIFY}"
            out.append(line)
        if len(ds) > 1 and typ != "uzi":
            self._check(f"{self._study_title(typ, ds[0])}: загружено бланков: {len(ds)}, в карту взят от {_d(ds[0].exam_date)}")
        return out

    # --- протоколы врачей --------------------------------------------------
    def _collect(self, key, empty) -> str:
        items, seen = [], set()
        for d, s in self.sect:
            for t in s.get(key, []):
                k = re.sub(r"\W+", "", t.lower())
                if k and k not in seen:
                    seen.add(k)
                    items.append((d, t))
        if not items:
            self._check(empty)
            return "НЕ УКАЗАНО В ПРОТОКОЛАХ, уточнить у пациента"
        if key == "allergy" and len({bool(_NO_ALLERGY.search(t)) for _, t in items}) > 1:
            self._check("Аллергоанамнез: протоколы врачей противоречат друг другу")
            return "[ПРОТИВОРЕЧИЕ В ПРОТОКОЛАХ] " + " ".join(
                _dot(f"{_specialty(d)} от {_d(d.exam_date)}: {t}") for d, t in items)
        text = " ".join(_dot(t) for _, t in items)
        if key == "allergy":
            text = re.split(r"ГИНЕКОЛОГИЧЕСКИЙ\s+АНАМНЕЗ|Состояние\s+пациента",
                            text, maxsplit=1, flags=re.I)[0].strip()
        if any(d.source == "ocr" for d, _ in items):
            self._check(f"{key_title(key)}: текст прочитан со скана, сверить")
            text += f" {VERIFY}"
        return text

    def _diagnoses(self):
        """(диагноз операции, остальные). Терапевт сам по себе диагноз операции не задает."""
        raw_cands = [(d, t) for d, s in self.sect for t in s.get("diagnosis", [])]
        cands = []
        for d, text in raw_cands:
            # Структурированный блок «ДИАГНОЗ Окончательный: … Основной: …
            # Сопутствующий: …»: берём основной диагноз без служебного
            # пояснения в скобках и без перечня сопутствующих (он приходит
            # отдельно через раздел diag_extra).
            primary = re.search(r"\bОсновной\s*:\s*(.+)$", text, re.I | re.S)
            if primary:
                value = primary.group(1)
                tail = re.search(
                    r"\b(?:Сопутствующий|Сопутствующие|Осложнения)\s*:", value, re.I)
                if tail:
                    value = value[:tail.start()]
                value = value.strip()
                if value:
                    cands.append((d, value))
            else:
                cands.append((d, text))
        extra = [t for _, s in self.sect for t in s.get("diag_extra", [])]
        main = self.diagnosis
        if not main:
            want = {"гинекология": "гинеколог", "урология": "уролог", "хирургия": "хирург",
                    "пластика": "хирург"}.get(self.direction.lower())
            pick = next((c for c in cands if want and want in _specialty(c[0])), None) or \
                next((c for c in cands if "анестезиолог" in _specialty(c[0])), None)
            if pick:
                main = pick[1]
                self._check(f"Диагноз операции взят из протокола ({_specialty(pick[0])}, {_d(pick[0].exam_date)}): подтвердите")
                if pick[0].source == "ocr":
                    main += f" {VERIFY}"
            else:
                self._check("Диагноз операции не определен: укажите его")
        rest, seen = [], {re.sub(r"\W+", "", (main or "").replace(VERIFY, "").lower())}
        for t in [t for _, t in cands] + extra:
            k = re.sub(r"\W+", "", t.lower())
            if k not in seen:
                seen.add(k)
                rest.append(t)
        return main, rest

    def _first(self, key, only=None):
        for d, s in self.sect:
            if s.get(key) and (only is None or d.doc_type == only):
                return s[key][0]
        return ""

    def _suggest_comorbidities(self, text):
        from rules import COMORBIDITIES
        for k, rx in COMORB_RX.items():
            if k in self.comorb:
                continue
            for m in re.finditer(rx, text, re.I):
                if not re.search(r"(?:\bнет\b|отрица\w*|не\s+\w+|без)\s*(?:\w+\s*){0,2}$", text[max(0, m.start() - 30):m.start()], re.I) \
                        and not re.match(r"\w*\s*[-–—:]?\s*(?:отрица|нет\b|не\s+выявл|исключ)", text[m.end():], re.I):
                    word = m.group(0) + re.match(r"\w*", text[m.end():]).group(0)
                    self._check(f"В протоколах упомянуто «{word}», но патология «{COMORBIDITIES[k]}» не выбрана: "
                                "ее обследования по приказу не проверялись")
                    break

    # --- сборка -------------------------------------------------------------
    def build(self) -> Dict:
        main, rest = self._diagnoses()
        operation = self.operation or self._first("operation")
        anesthesia = self.anesthesia or self._first("anesthesia", "anes")
        if operation and not self.operation:
            self._check("Вид вмешательства взят из протокола врача: подтвердите")
        if anesthesia and not self.anesthesia:
            self._check("Вид анестезии взят из протокола анестезиолога: подтвердите")
        if not operation:
            self._check("Вид вмешательства не указан")
        if not anesthesia:
            self._check("Вид анестезии не указан")
        if not self.direction:
            self._check("Направление не выбрано: обследования раздела 2 приказа в назначения не включены")
        sex = (self.card.sex or "").lower()[:1]
        who = {"ж": "Пациентка направлена", "м": "Пациент направлен"}.get(sex, "Пациент(ка) направлен(а)")
        L = ["Анамнез",
             f"{who} на госпитализацию с диагнозом: {_dot(main or '[УКАЖИТЕ ДИАГНОЗ]')} "
             f"Планируется проведение: {operation or '[УКАЖИТЕ ВМЕШАТЕЛЬСТВО]'}. "
             f"Анестезия: {anesthesia or '[УКАЖИТЕ АНЕСТЕЗИЮ]'}."]
        for title, typ, req, extra in LABS:
            L.append(self._urine() if typ == "oam" else self._lab(title, typ, req, extra))
        L += self._infections()
        L += [x for x in [self._blood_group()] if x]
        for typ in STUDY_ORDER:
            L += self._study(typ)
        for typ, (title, analyte) in OTHER_LABS.items():
            if self._rule(typ) or self._blanks([analyte]):
                L.append(self._lab(title, typ, [analyte], []))
        for r in self.rules:                       # остальные требования приказа
            if not set(r.doc_types) & self.done_types:
                ds = [d for d in self.docs if set(d.all_types) & set(r.doc_types)]
                L.append(f"- {r.name} от {_d(ds[0].exam_date)}: {MANUAL}" if ds else self._absent(r.name, r.doc_types))
        for d in self.docs:
            if d.doc_type is None and not _is_consult(d):
                self._check(f"Файл не разобран, внесите данные вручную: {d.name}")
        chronic = self._collect("chronic", "Хронические заболевания: в протоколах раздел не найден")
        therapy = self._collect("therapy", "Принимаемая терапия: в протоколах раздел не найден")
        allergy = self._collect("allergy", "Аллергоанамнез: в протоколах раздел не найден, обязательно уточнить")
        self._suggest_comorbidities(" ".join([chronic, main or ""] + rest))
        L += ["", "Хронические заболевания: " + chronic, "", "Принимаемая терапия: " + therapy,
              "", "Аллергоанамнез: " + allergy, "",
              "Диагноз: " + _dot(main or "[УКАЖИТЕ ДИАГНОЗ]") + ("\nСопутствующие: " + " ".join(map(_dot, rest)) if rest else ""),
              "", "Назначения:"]
        L += [f"{i}. {t}" for i, t in enumerate(self.todo, 1)] or \
            ["По загруженным документам недостающих обследований не выявлено."]
        return {"text": "\n".join(L), "checks": self.checks, "ready": not self.checks}


def key_title(key):
    return {"chronic": "Хронические заболевания", "therapy": "Принимаемая терапия",
            "allergy": "Аллергоанамнез"}[key]


def build_card_text(*args, **kw) -> Dict:
    return CardTextBuilder(*args, **kw).build()
