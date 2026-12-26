# -*- coding: utf-8 -*-
"""python tests/test_card_text.py (без файлов пациентов)."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preop_check"))
from orchestrator import Orchestrator
from settings import Settings
from text_extractor import ExtractedDoc, PageText

DT = "\nДата взятия материала: 19.12.2026\n"
TER = "Прием (осмотр, консультация) врача-терапевта первичный\nДата осмотра: 22.12.2026\n"
GYN = "Прием (осмотр, консультация) врача-акушера-гинеколога\nДата осмотра: 21.12.2026\n"


def run(files, rapid=None, **kw):
    return o_run(files, {}, rapid, **kw)


def o_run(files, keep, rapid=None, **kw):
    o = Orchestrator(Settings(storage_dir=tempfile.mkdtemp()))

    def extract(name, data):
        kind, text = files[name]
        ocr = kind == "ocr"
        return ExtractedDoc(name, [PageText(1, text, kind, 90 if ocr else None, alt_text=text if ocr else None,
                                            engine_texts={"rapidocr": [rapid]} if rapid else {})])
    o.extractor.extract = extract
    kw.setdefault("surgery_date_str", "24.12.2026")
    res = o.process([{"name": n, "content": "QQ=="} for n in files], **kw)
    keep["report"], r = res["report_markdown"], res["card_text"]
    return r["text"], "\n".join(r["checks"])


def audit(files, name, **kw):
    """Строка таблицы аудита: колонки даты, срока и значений."""
    keep = {}
    o_run(files, keep, **kw)
    row = next(l for l in keep["report"].splitlines() if l.startswith("| ") and f"| {name}" in l)
    return [c.strip() for c in row.split("|")][5:8]


def line(text, start):
    return next(l for l in text.splitlines() if l.startswith(start))


class CardTextTests(unittest.TestCase):
    def test_missing_is_marked_and_ordered(self):
        t, _ = run({"c.pdf": ("text_layer", "Коагулограмма" + DT + "АЧТВ 27 сек 25-37\nФибриноген 3 г/л 2-4\nМНО 1,0 0,8-1,2")})
        self.assertIn("ПТИ - НЕ ПРЕДСТАВЛЕН", line(t, "- Коагулограмма"))
        self.assertIn("(норма 2–4)", line(t, "- Коагулограмма"))
        self.assertIn("ОАК", line(t, "- ОАК"))
        self.assertIn("Коагулограмма: ПТИ", t.split("Назначения:")[1])

    def test_newest_blank_wins(self):
        oak = "Общий анализ крови\nДата взятия материала: %s\nГемоглобин %s г/л 117-155"
        t, _ = run({"a.pdf": ("text_layer", oak % ("03.12.2026", 144)), "b.pdf": ("text_layer", oak % ("19.12.2026", 131))})
        self.assertIn("19.12.2026: Гемоглобин 131", line(t, "- ОАК"))
        self.assertNotIn("144", line(t, "- ОАК"))

    def test_audit_uses_latest_blank(self):
        full = "Электролиты крови\nДата взятия материала: %s\nКалий %s ммоль/л 3,5-5,1\nНатрий %s ммоль/л 136-145"
        f = {"a.pdf": ("text_layer", full % ("03.12.2026", "4,9", 140)), "b.pdf": ("text_layer", full % ("19.12.2026", "4,2", 138))}
        when, status, vals = audit(f, "Электролиты")
        self.assertEqual(when, "19.12.2026")
        self.assertTrue(status.startswith("Действует (5/14"), status)
        self.assertIn("4.2", vals.replace(",", "."))
        self.assertNotIn("4.9", vals.replace(",", "."))
        self.assertNotIn("повторить", run(f)[0])

    def test_latest_unsure_value_beats_older_confirmed(self):
        full = "Электролиты крови\nДата взятия материала: %s\nКалий %s ммоль/л 3,5-5,1\nНатрий 140 ммоль/л 136-145"
        f = {"a.pdf": ("text_layer", full % ("03.12.2026", "4,9")), "b.pdf": ("ocr", full % ("19.12.2026", "4,2"))}
        self.assertNotIn("4.9", audit(f, "Электролиты")[2].replace(",", "."))
        self.assertIn("Калий 4,2 ммоль/л (норма 3,5–5,1) [СВЕРИТЬ]", run(f)[0])

    def test_old_component_is_not_hidden_by_new_date(self):
        f = {"a.pdf": ("text_layer", "Электролиты крови\nДата взятия материала: 03.12.2026\nНатрий 140 ммоль/л 136-145"),
             "b.pdf": ("text_layer", "Электролиты крови\nДата взятия материала: 19.12.2026\nКалий 4,2 ммоль/л 3,5-5,1")}
        when, status, _ = audit(f, "Электролиты")
        self.assertEqual(when, "19.12.2026")
        self.assertIn("Просрочено частично: натрий от 03.12.2026 (21 дн > 14)", status)

    def test_old_infection_marker_is_not_hidden(self):
        f = {"a.pdf": ("text_layer", "Анализ крови на ВИЧ\nДата взятия материала: 20.09.2026\nАнтитела к ВИЧ не обнаружено"),
             "b.pdf": ("text_layer", "Анализ крови: гепатит\nДата взятия материала: 15.10.2026\nHBsAg не обнаружено\nAnti-HCV не обнаружено")}
        when, status, _ = audit(f, "Антитела к гепатиту")
        self.assertEqual(when, "15.10.2026")
        self.assertIn("Просрочено частично: ВИЧ от 20.09.2026", status)

    def test_expired_is_ordered_again(self):
        t, _ = run({"a.pdf": ("text_layer", "ЭЛЕКТРОКАРДИОГРАФИЯ\nДата исследования: 01.12.2026\nЗаключение: Ритм синусовый.")})
        self.assertIn("ЭКГ: повторить", t.split("Назначения:")[1])

    def test_ocr_value_without_second_engine(self):
        t, _ = run({"a.pdf": ("ocr", "Общий анализ крови" + DT + "Гемоглобин 131 г/л 117-155")})
        self.assertIn("[СВЕРИТЬ]", line(t, "- ОАК"))

    def test_urine(self):
        base = "Общий анализ мочи" + DT + "Глюкоза отрицательно\nЛейкоциты отрицательно\nЭритроциты 1 <2\n"
        t, _ = run({"a.pdf": ("text_layer", base + "Белок отрицательно")})
        self.assertTrue(line(t, "- ОАМ").endswith("без патологии"))
        t, _ = run({"a.pdf": ("text_layer", base + "Белок положительно")})
        self.assertIn("выявлено: белок", line(t, "- ОАМ"))
        t, _ = run({"a.pdf": ("text_layer", base)})
        self.assertNotIn("без патологии", line(t, "- ОАМ"))

    def test_infections(self):
        inf = "Анализ крови: гепатит, ВИЧ" + DT + "HBsAg не обнаружено\nAnti-HCV %s\nАнтитела к ВИЧ не обнаружено"
        t, _ = run({"a.pdf": ("text_layer", inf % "не обнаружено")})
        self.assertIn("- ВИЧ, Гепатит В, Гепатит С от 19.12.2026: не обнаружены", t)
        self.assertIn("- RW: НЕ ПРЕДСТАВЛЕН", t)
        t, c = run({"a.pdf": ("text_layer", inf % "ОБНАРУЖЕНО")})
        self.assertIn("ОБНАРУЖЕНЫ [СВЕРИТЬ]", line(t, "- Гепатит С"))
        self.assertIn("обязательно сверить", c)

    def test_infection_scan_needs_two_engines(self):
        s = "Анализ крови на ВИЧ" + DT + "Антитела к ВИЧ не обнаружено"
        self.assertIn("[СВЕРИТЬ]", line(run({"a.pdf": ("ocr", s)})[0], "- ВИЧ"))
        self.assertNotIn("[СВЕРИТЬ]", line(run({"a.pdf": ("ocr", s)}, rapid=s)[0], "- ВИЧ"))

    def test_infection_negative_wrapped_across_lines_is_not_positive(self):
        s = ("Анализ крови: сифилис, ВИЧ, гепатиты" + DT
             + "АТ к Treponema pallidum (IgG+IgM)(38812)\nне\nобнаружено\n"
             + "ВИЧ-Комбо (АТ к HIV1/HIV2 + антиген)(59092) не\nобнаружено\n"
             + "HBsAg (антиген вируса гепатита В) не\nобнаружено\n")
        text, checks = run({"text-layer.pdf": ("text_layer", s)})
        row = line(text, "- RW, ВИЧ, Гепатит В")
        self.assertIn("не обнаружены", row)
        self.assertNotIn("ОБНАРУЖЕНЫ", row)
        self.assertNotIn("ОБНАРУЖЕНО", checks)

    def test_found_blood_group_is_copied_to_card(self):
        grp = ("Группа крови\nB(III)\nРезус-фактор: D- положительный\n"
               "Фенотип: C;c;e;e; Kell: -\n"
               "Аллоиммунные антиэритроцитарные антитела: не обнаружены\n"
               "Дата взятия материала: 24.04.2026\n")
        text, _ = run({"grp.pdf": ("text_layer", grp)})
        row = line(text, "- Группа крови, резус-фактор")
        self.assertIn("Группа крови: B(III)", row)
        self.assertIn("Резус-фактор: D- положительный", row)
        self.assertIn("Аллоиммунные антитела: не обнаружены", row)
        self.assertNotIn("[ВНЕСТИ ВРУЧНУЮ]", row)

    def test_card_merges_phenotype_from_older_blood_group_blank(self):
        old = ("Группа крови\nГруппа крови B(III)\nРезус-фактор: положительный (+)\n"
               "Определение фенотипа эритроцитов по антигенам С, с, Е, e, К\n"
               "ФЕНОТИПИРОВАНИЕ ЭРИТРОЦИТОВ\nФенотип ССее K(-\n"
               "Аллоиммунные антиэритроцитарные антитела не обнаружено\n"
               "Дата взятия материала: 16.04.2026\n")
        new = ("Группа крови(38767)\nB(III)\nРезус фактор RH1(D)(38768)\nположительный (+)\n"
               "Дата взятия материала: 20.04.2026\n")
        text, checks = run({"old.pdf": ("ocr", old), "new.pdf": ("text_layer", new)})
        row = line(text, "- Группа крови, резус-фактор")
        self.assertIn("Группа крови: B(III)", row)
        self.assertIn("Резус-фактор: положительный (+)", row)
        self.assertIn("Фенотип: ССее K(-", row)
        self.assertNotIn("по антигенам", row)
        self.assertIn("Аллоиммунные антитела: не обнаружено", row)
        self.assertIn("[СВЕРИТЬ]", row)
        warning = next(x for x in checks.splitlines() if "Группа крови и резус:" in x)
        self.assertIn("old.pdf", warning)
        self.assertNotIn("new.pdf", warning)

    def test_bca_conclusion_from_continuation_page_goes_to_card(self):
        first = ("УЗИ (дуплекс) брахиоцефальных артерий\nДата исследования: 17.04.2026\n"
                 "Описание: Стеноз правой ОСА.\n")
        continuation = ("Заключение: Атеросклероз БЦА. ACB в синусе правой ОСА "
                        "(стеноз 21-25 % по ECST). Скоростные показатели в норме.")
        o = Orchestrator(Settings(storage_dir=tempfile.mkdtemp()))
        o.extractor.extract = lambda name, data: ExtractedDoc(name, [
            PageText(1, first, "ocr", 90, alt_text=first),
            PageText(2, continuation, "ocr", 90, alt_text=continuation),
        ])
        result = o.process([{"name": "duplex.pdf", "content": "QQ=="}],
                           surgery_date_str="26.12.2026")
        row = line(result["card_text"]["text"], "- УЗИ (дуплекс)")
        self.assertIn("Атеросклероз БЦА", row)
        self.assertIn("ACB", row)
        self.assertIn("ECST", row)
        self.assertNotIn("[ВНЕСТИ ВРУЧНУЮ]", row)

    def test_ecg_rhythm_and_hr_are_copied_without_conclusion(self):
        ecg = ("ЭЛЕКТРОКАРДИОГРАФИЯ\nДата исследования: 24.04.2026\n"
               "Ритм: синусовый.\nЧастота сокращений: 84 уд/мин.\n")
        text, checks = run({"ecg.pdf": ("text_layer", ecg)})
        row = line(text, "- ЭКГ от 24.04.2026")
        self.assertIn("Ритм: синусовый", row)
        self.assertIn("ЧСС: 84", row)
        self.assertNotIn("[ВНЕСТИ ВРУЧНУЮ]", row)
        self.assertFalse(any("раздел «Заключение» не найден" in c for c in checks.splitlines()))

    def test_therapist_conclusion_has_no_service_plan(self):
        ter = ("Прием (осмотр, консультация) врача-терапевта первичный\n"
               "Дата осмотра: 24.04.2026\n"
               "Толерантность к оперативному лечению: противопоказаний не выявлено, мазок в работе.\n"
               "Заключение: ) Определение фенотипа по антигенам.\n"
               "Лечение: Немедикаментозное лечение: Режим: Амбулаторный.\n")
        text, _ = run({"ter.pdf": ("text_layer", ter)})
        row = line(text, "- Осмотр терапевта от 24.04.2026")
        self.assertIn("Толерантность к оперативному лечению", row)
        self.assertIn("мазок в работе", row)
        self.assertNotIn("Определение фенотипа", row)
        self.assertNotIn("Амбулаторный", row)

    def test_hiv_in_anamnesis_is_not_a_result(self):
        t, _ = run({"a.pdf": ("text_layer", TER + "АНАМНЕЗ ЖИЗНИ: ВИЧ, гепатит В отрицательно")})
        self.assertIn("- ВИЧ: НЕ ПРЕДСТАВЛЕН", t)

    def test_unread_file_is_not_missing(self):
        t, _ = run({"Рентген ОГК.pdf": ("ocr", "нечитаемо")}, direction="гинекология")
        self.assertIn("[ВНЕСТИ ВРУЧНУЮ]", line(t, "- Рентгенография"))
        self.assertNotIn("грудной клетки", t.split("Назначения:")[1])

    def test_allergy_silence_and_conflict(self):
        t, _ = run({"a.pdf": ("text_layer", TER + "Диагноз: Здорова")})
        self.assertIn("Аллергоанамнез: НЕ УКАЗАНО", t)
        t, _ = run({"a.pdf": ("text_layer", TER + "Аллергоанамнез: не отягощен"),
                    "b.pdf": ("text_layer", GYN + "Аллергоанамнез: отек Квинке на лидокаин")})
        self.assertIn("ПРОТИВОРЕЧИЕ", line(t, "Аллергоанамнез"))
        self.assertIn("лидокаин", line(t, "Аллергоанамнез"))

    def test_allergy_line_does_not_include_gynecological_history(self):
        ter = (TER + "Аллергоанамнез: Наличие аллергии: Нет\n"
               "ГИНЕКОЛОГИЧЕСКИЙ АНАМНЕЗ: Менархе с 13 лет. Менструальный цикл регулярный.\n"
               "Состояние пациента: Удовлетворительное.\n"
               "Диагноз: Здорова\n")
        text, _ = run({"a.pdf": ("text_layer", ter)})
        row = line(text, "Аллергоанамнез:")
        self.assertIn("Наличие аллергии: Нет", row)
        self.assertNotIn("ГИНЕКОЛОГИЧЕСКИЙ", row)
        self.assertNotIn("Менархе", row)
        self.assertNotIn("Состояние пациента", row)

    def test_operation_diagnosis_first(self):
        f = {"a.pdf": ("text_layer", TER + "Диагноз: Гипертоническая болезнь"),
             "b.pdf": ("text_layer", GYN + "Диагноз: Миома матки")}
        t, c = run(f, direction="гинекология")
        self.assertIn("Диагноз: Миома матки.\nСопутствующие: Гипертоническая болезнь.", t)
        self.assertIn("«Гипертоническая», но патология «ИБС/АГ/ХСН» не выбрана", c)
        self.assertIn("ЭКГ: НЕ ПРЕДСТАВЛЕНА", t)
        self.assertIn("Диагноз: Полип эндометрия.", run(f, diagnosis="Полип эндометрия")[0])

    def test_therapist_does_not_set_operation_diagnosis(self):
        self.assertIn("[УКАЖИТЕ ДИАГНОЗ]", run({"a.pdf": ("text_layer", TER + "Диагноз: ОРВИ в анамнезе")})[0])

    def test_structured_therapist_diagnosis_chronic_and_therapy_are_extracted(self):
        text = (TER
                + "АНАМНЕЗ ЖИЗНИ:\n"
                + "Хронические/перенесенные заболевания: Хр холецистит. ЖКБ, гипертоническая болезнь\n"
                + "Получает базисную терапию: Тромбитал. Лозартан 50 мг 1 раз в сутки.\n"
                + "Туберкулез, ВИЧ, гепатиты, венерические заболевания: отрицает\n"
                + "Злокачественные образования: отрицает\n"
                + "Операции/травмы: отрицает\n"
                + "Отягощенная наследственность: Отец - гипертоническая болезнь\n"
                + "Курение: не курит\n"
                + "ДИАГНОЗ Окончательный:\n"
                + "(установлен на основании жалоб, анамнеза заболевания и осмотра)\n"
                + "Основной: Код МКБ I11.9, Гипертоническая болезнь II стадии. Риск 3.\n"
                + "Сопутствующий: Код МКБ I70.0, Атеросклероз ВСЕ; Код МКБ E66.9, Ожирение 2 степени.\n"
                + "РЕКОМЕНДАЦИИ: контроль давления.\n")
        card, checks = run({"therapist.pdf": ("text_layer", text)})
        # Терапевт по-прежнему не назначает диагноз операции, но его
        # окончательный основной диагноз не должен теряться.
        self.assertIn("Диагноз: [УКАЖИТЕ ДИАГНОЗ]", card)
        self.assertIn("Гипертоническая болезнь II стадии", line(card, "Сопутствующие:"))
        self.assertIn("Атеросклероз ВСЕ", line(card, "Сопутствующие:"))
        chronic = line(card, "Хронические заболевания:")
        self.assertIn("Хр холецистит", chronic)
        self.assertIn("гипертоническая болезнь", chronic)
        self.assertNotIn("НЕ УКАЗАНО", chronic)
        therapy = line(card, "Принимаемая терапия:")
        self.assertIn("Тромбитал", therapy)
        self.assertIn("Лозартан", therapy)
        self.assertNotIn("НЕ УКАЗАНО", therapy)
        for unrelated in ("Туберкулез", "Злокачественные", "Отягощенная", "Курение"):
            self.assertNotIn(unrelated, therapy)
        self.assertIn("ИБС/АГ/ХСН", checks)

    def test_denied_disease_is_not_suggested(self):
        _, c = run({"a.pdf": ("text_layer", TER + "Хронические заболевания: Сахарный диабет отрицает")})
        self.assertNotIn("диабет", c.lower())

    def test_no_name_in_text(self):
        t, _ = run({"a.pdf": ("text_layer", TER + "Ф.И.О. Иванова Анна Петровна\nПол: Жен\nДиагноз: Миома")})
        self.assertNotIn("Иванова", t)


if __name__ == "__main__":
    unittest.main()
