# -*- coding: utf-8 -*-
"""
Оркестратор (модуль М8 ТЗ): последовательная обработка случая.

Конвейер (состояния случая):
ЗАГРУЖЕНО -> ИЗВЛЕЧЕНО ТЕКСТА -> ПРОВЕРЕНО РАСПОЗНАВАНИЕ -> ОБЕЗЛИЧЕНО
-> ПРОАНАЛИЗИРОВАНО -> ОТЧЕТ ГОТОВ

Без внешних вызовов: весь конвейер локальный, LLM не используется (MVP).
"""
import hashlib
import inspect
import json
import re
import time

from version import VERSION, install_check
import logging
import os
from datetime import date, datetime
from typing import Callable, Dict, List, Optional
try:
    import fcntl
except ImportError:  # Windows — блокировка каталога нужна только на Linux/VPS
    fcntl = None

from analyzer import analyze_case
from card_text import build_card_text
from deid import Deidentifier
from ocr_judge import (judge_case, paddle_candidate_pages, easyocr_candidate_pages,
                       report_section, summary)
from parser import DocumentParser, LAB_TYPES, build_patient_card, calc_age
from report import ReportBuilder
from rules import applicable_rules, COMORBIDITIES
from text_extractor import TextExtractor
from validator import validate_doc, validate_finding, attach_ocr_confidence

log = logging.getLogger("preop.orchestrator")


class Orchestrator:
    def __init__(self, settings):
        self.settings = settings
        self.extractor = TextExtractor(settings)
        self.parser = DocumentParser()
        self.reporter = ReportBuilder(settings.protocol_version)
        self.status_log: List[Dict] = []
        self._progress: Optional[Callable[[dict], None]] = None
        self._files_total = 1

    # ------------------------------------------------------------------
    def process(self, files: List[Dict], direction: str = "", operation: str = "",
                anesthesia: str = "", surgery_date_str: str = "",
                comorbidity_keys: Optional[List[str]] = None,
                diagnosis: str = "",
                progress: Optional[Callable[[dict], None]] = None) -> Dict:
        """Выполнить задание и обязательно освободить OCR-процессы после него."""
        self.extractor.reset_stats()
        started = time.perf_counter()
        try:
            result = self._process(
                files, direction, operation, anesthesia, surgery_date_str,
                comorbidity_keys, diagnosis, progress)
            if isinstance(result, dict):
                timings = dict(result.get("timings") or {})
                timings["total_seconds"] = round(time.perf_counter() - started, 3)
                timings.update(self.extractor.timing_summary())
                result["timings"] = timings
            return result
        finally:
            self.extractor.close()

    def _process(self, files: List[Dict], direction: str = "", operation: str = "",
                 anesthesia: str = "", surgery_date_str: str = "",
                 comorbidity_keys: Optional[List[str]] = None,
                 diagnosis: str = "",
                 progress: Optional[Callable[[dict], None]] = None) -> Dict:
        self.status_log = []
        self._progress = progress
        self._files_total = max(1, len(files))
        comorbidity_keys = comorbidity_keys or []
        self._emit_progress(1, "ПОСТАНОВКА ЗАДАЧИ",
                            f"Задача принята: файлов {len(files)}")

        # 1. Прием файлов
        self._log("ЗАГРУЖЕНО", f"{len(files)} файлов")
        self._emit_progress(2, "ЗАГРУЗКА ФАЙЛОВ",
                            "Документы сохраняются во внутреннем хранилище")
        saved = self._save_files(files)
        self._emit("documents", items=[{
            "name": f["name"], "size": f["size"],
            "kind": (os.path.splitext(f["name"])[1].lstrip(".").upper() or "ФАЙЛ"),
            "status": "waiting", "stage": "Ожидает очереди",
            "pages_done": 0, "pages_total": None,
        } for f in saved])

        extraction_started = time.perf_counter()
        # 2. Извлечение текста
        extracted = {}
        try:
            extract_params = inspect.signature(self.extractor.extract).parameters.values()
            pass_progress = any(p.name == "progress" or p.kind == inspect.Parameter.VAR_KEYWORD
                                for p in extract_params)
        except (TypeError, ValueError):
            pass_progress = True
        # Первый проход — только Tesseract. Второй/третий OCR запускаем после
        # разбора и только для страниц с показателями (экономия на 1 vCPU).
        self.extractor.defer_secondary = True
        for index, f in enumerate(saved):
            self._emit("document", index=index, status="processing",
                       stage="Извлечение текста", pages_done=0, pages_total=None,
                       current_page=1, activity_done=None, activity_total=None,
                       message=f"{f['name']}: старт обработки")
            self._log("ИЗВЛЕЧЕНИЕ", f"[{index + 1}/{len(saved)}] {f['name']} — начало")
            self._emit_progress(
                3 + (index / self._files_total) * 70, "ИЗВЛЕЧЕНИЕ ТЕКСТА",
                f"Файл {index + 1} из {len(saved)}: {f['name']}")
            extract_kwargs = {"progress": lambda event, idx=index: self._on_extract_event(idx, event)} \
                if pass_progress else {}
            doc = self.extractor.extract(f["name"], f["data"], **extract_kwargs)
            extracted[f["name"]] = doc
            sources = [page.source for page in doc.pages]
            if doc.error:
                source_label, status, level = "error", "error", "error"
            elif doc.ocr_error:
                source_label, status, level = "mixed", "warning", "warning"
            elif sources and all(source == "text_layer" for source in sources):
                source_label, status, level = "text_layer", "extracted", "success"
            elif sources and all(source == "ocr" for source in sources):
                source_label, status, level = "ocr", "extracted", "info"
            elif sources:
                source_label, status, level = "mixed", "extracted", "info"
            else:
                source_label, status, level = "empty", "warning", "warning"
            chars = len(doc.full_text)
            note = doc.error or doc.ocr_error or ""
            cache_note = " [из локального кэша OCR]" if getattr(doc, "cache_hit", False) else ""
            self._emit("document", index=index, status=status, stage="Текст извлечён",
                       message=(f"{f['name']}: страниц {len(doc.pages)}, символов {chars}"
                                + cache_note + (f"; {note}" if note else "")),
                       pages_done=len(doc.pages), pages_total=len(doc.pages),
                       current_page=None, activity_done=None, activity_total=None,
                       chars=chars, source=source_label, warning=note or None)
            self._log("ИЗВЛЕЧЕНО ТЕКСТА",
                      f"[{index + 1}/{len(saved)}] {f['name']}: страниц {len(doc.pages)}, "
                      f"{source_label}, символов {chars}{cache_note}" + (f"; {note}" if note else ""),
                      level=level)
            self._emit_progress(
                3 + ((index + 1) / self._files_total) * 70, "ИЗВЛЕЧЕНИЕ ТЕКСТА",
                f"Обработано файлов {index + 1} из {len(saved)}")
        self.extractor.defer_secondary = False
        self._log("ИЗВЛЕЧЕНО ТЕКСТА",
                  f"{sum(1 for d in extracted.values() if not d.error and not d.ocr_error)} без ошибок извлечения, "
                  f"{sum(1 for d in extracted.values() if d.error)} ошибок, "
                  f"OCR-сбоев: {sum(1 for d in extracted.values() if d.ocr_error)}")

        # 3. Парсинг документов
        def parse_all():
            all_docs = []
            grouped = {}
            for file_name, extracted_doc in extracted.items():
                parts = self.parser.parse_many(file_name, extracted_doc)
                for part in parts:
                    part.ocr_error = extracted_doc.ocr_error or extracted_doc.error
                grouped[file_name] = parts
                all_docs.extend(parts)
            for index, (file_name, parts) in enumerate(grouped.items()):
                ed = extracted.get(file_name)
                findings = sum(len(part.findings) for part in parts)
                if ed is not None and ed.error:
                    status = "error"
                elif ed is not None and ed.ocr_error:
                    status = "warning"
                else:
                    status = "parsed"
                self._emit("document", index=index, status=status, stage="Текст разобран",
                           message=(f"{file_name}: частей {len(parts)}, "
                                    f"показателей {findings}"),
                           documents=len(parts), findings=findings)
            return all_docs, grouped

        self._emit_progress(75, "РАЗБОР ДОКУМЕНТОВ",
                            "Классификация бланков и разбор показателей")
        docs, docs_by_file = parse_all()
        auto_pages = sum(len(ed.rechecked_pages) for ed in extracted.values())
        if auto_pages:
            self._log("ПЕРЕПРОВЕРЕНО OCR",
                      f"После Tesseract: RapidOCR и OCRmyPDF проверили слабых страниц: {auto_pages}")

        # 3а. Второй эшелон для конкретных данных, которые Tesseract не извлёк.
        # Страница могла быть уверенно прочитана в целом, но отдельный показатель
        # остался без значения или лабораторный бланк не классифицирован.
        raw_by_name = {item["name"]: item["data"] for item in saved}
        pages_to_recheck = {}
        for file_name, parts in docs_by_file.items():
            pages = set()
            for d in parts:
                if d.source != "ocr":
                    continue
                # Второй голос нужен только там, где Tesseract нашёл показатели.
                pages.update(int(f.source_page) for f in d.findings
                             if f.source_kind == "ocr" and f.source_page)
                all_types = set(d.all_types or [])
                # Качественные инфекционные заключения не создают числовых
                # findings, но карточка должна иметь независимую проверку.
                if all_types & {"inf", "sif"}:
                    pages.update(d.source_pages)
                # Tesseract может уверенно прочитать шапку лабораторного
                # бланка, но полностью провалить строки результатов. Если
                # классифицированный лабораторный бланк не дал ни одного
                # показателя, его ещё нельзя считать пустым: отправляем
                # страницу на независимую перепроверку RapidOCR.
                if d.doc_type in LAB_TYPES and not d.findings:
                    pages.update(d.source_pages)
                if d.doc_type is None and not d.findings:
                    pages.update(d.source_pages)
            if pages:
                pages_to_recheck[file_name] = sorted(pages)
        changed_pages = []
        file_index = {f["name"]: i for i, f in enumerate(saved)}
        for step, (file_name, pages) in enumerate(pages_to_recheck.items(), start=1):
            ed = extracted.get(file_name)
            data = raw_by_name.get(file_name)
            idx = file_index.get(file_name)
            if idx is not None:
                self._emit("document", index=idx, status="processing",
                           stage="Повторная проверка OCR", current_page=None,
                           activity_done=0, activity_total=len(pages),
                           message=f"{file_name}: проверяем страницы {', '.join(map(str, pages))}")
            self._log("ПЕРЕПРОВЕРКА OCR",
                      f"[{step}/{len(pages_to_recheck)}] {file_name}: "
                      f"страницы {', '.join(map(str, pages))} — RapidOCR (OCRmyPDF только резерв)")
            self._emit_progress(
                76 + ((step - 1) / max(1, len(pages_to_recheck))) * 4,
                "ПОВТОРНАЯ ПРОВЕРКА OCR",
                f"{file_name}: дополнительная проверка страниц {', '.join(map(str, pages))}")
            changed = self.extractor.recheck_pages(
                ed, data, pages,
                progress=(lambda event, file_idx=idx: self._on_extract_event(file_idx, event))
                if idx is not None else None,
                allow_paddle=False) if ed is not None and data is not None else False
            if changed:
                changed_pages.append(file_name)
                if ed is not None and data is not None:
                    try:
                        self.extractor.save_cache(ed, data)
                    except Exception:
                        log.exception("Не удалось обновить OCR-кэш после перепроверки")
        if changed_pages:
            self._emit_progress(80, "ПОВТОРНЫЙ РАЗБОР",
                                f"Перепроверено файлов: {len(changed_pages)}; обновляем структуру")
            docs, docs_by_file = parse_all()
            retried = sum(len(extracted[name].rechecked_pages) for name in changed_pages)
            self._log("ПЕРЕПРОВЕРЕНО OCR",
                      f"RapidOCR перепроверил страниц: {retried}, файлов: {len(changed_pages)}")

        # 3б. PaddleOCR — только на страницах, где после первого голосования
        # остались неподтверждённые или спорные показатели (обычно 2–4 страницы,
        # а не все сканы). Это главный рычаг времени на 1 vCPU.
        try:
            # До четырёх самых проблемных страниц за задание: PaddleOCR даёт
            # независимое подтверждение и восстанавливает значения, которые
            # Tesseract/RapidOCR прочитали частично или с мусором таблицы.
            paddle_limit = max(0, int(os.getenv("PREOP_PADDLEOCR_MAX_PAGES", "4")))
        except ValueError:
            paddle_limit = 4
        paddle_candidates = paddle_candidate_pages(
            docs_by_file, extracted, max_pages=paddle_limit)
        # Кэш уже содержит результаты своего OCR-прохода. Не добавляем к нему
        # новые страницы PaddleOCR при каждом повторном запуске: иначе шумные
        # чтения накапливаются, а время растёт без пользы.
        paddle_candidates = {
            file_name: pages for file_name, pages in paddle_candidates.items()
            if not getattr(extracted.get(file_name), "cache_hit", False)
        }
        if paddle_candidates:
            paddle_total = sum(len(pages) for pages in paddle_candidates.values())
            paddle_changed = False
            self._log("ТРЕТЬЕ ЧТЕНИЕ OCR",
                      f"PaddleOCR выборочно проверяет спорных страниц: {paddle_total} "
                      f"(лимит {paddle_limit}) из "
                      f"{sum(1 for ed in extracted.values() for p in ed.pages if p.source in ('ocr', 'none'))} "
                      f"сканированных; остальные не отправляются")
            for step, (file_name, pages) in enumerate(paddle_candidates.items(), start=1):
                ed = extracted.get(file_name)
                data = raw_by_name.get(file_name)
                if ed is None or data is None:
                    continue
                idx = file_index.get(file_name)
                if idx is not None:
                    self._emit("document", index=idx, status="processing",
                               stage="Третье чтение OCR", current_page=None,
                               activity_done=0, activity_total=len(pages),
                               message=f"{file_name}: PaddleOCR, спорные страницы {', '.join(map(str, pages))}")
                self._log("ТРЕТЬЕ ЧТЕНИЕ OCR",
                          f"[{step}/{len(paddle_candidates)}] {file_name}: "
                          f"PaddleOCR проверяет только страницы {', '.join(map(str, pages))}")
                self._emit_progress(81, "ТРЕТЬЕ ЧТЕНИЕ OCR",
                                    f"{file_name}: PaddleOCR, страниц {len(pages)}")
                try:
                    enriched = self.extractor.enrich_paddleocr_pages(ed, data, pages)
                except Exception:
                    log.exception("PaddleOCR: ошибка выборочного чтения")
                    enriched = 0
                if enriched:
                    paddle_changed = True
                    try:
                        self.extractor.save_cache(ed, data)
                    except Exception:
                        log.exception("Не удалось обновить OCR-кэш после PaddleOCR")
            if paddle_changed:
                # После PaddleOCR нужен повторный разбор: он может дать второй
                # независимый голос для показателя, пропущенного Tesseract
                # (например, ПТИ: RapidOCR + PaddleOCR согласны по 115.1).
                docs, docs_by_file = parse_all()

        # 3в. EasyOCR — последнее независимое чтение для остаточных споров.
        # Дорогая по памяти CPU-модель (около 1,3 ГБ RSS) получает максимум
        # две страницы и запускается только после остановки Rapid/Paddle.
        # Если после PaddleOCR всё уже подтверждено, модель не загружается.
        try:
            easy_limit = max(0, int(os.getenv("PREOP_EASYOCR_MAX_PAGES", "2")))
        except ValueError:
            easy_limit = 2
        easy_candidates = {}
        if (easy_limit and self.extractor._easyocr_reader_enabled()
                and self.extractor._easyocr_python()):
            easy_candidates = easyocr_candidate_pages(
                docs_by_file, extracted, max_pages=easy_limit)
            # Как и для PaddleOCR, не повторяем проходы для готового кэша:
            # новые страницы EasyOCR добавляются только при свежей обработке.
            easy_candidates = {
                file_name: pages for file_name, pages in easy_candidates.items()
                if not getattr(extracted.get(file_name), "cache_hit", False)
            }
        if easy_candidates:
            easy_total = sum(len(pages) for pages in easy_candidates.values())
            easy_changed = False
            self._log("ЧЕТВЁРТОЕ ЧТЕНИЕ OCR",
                      f"EasyOCR выборочно проверяет спорных страниц: {easy_total} "
                      f"(лимит {easy_limit}); модель только CPU, "
                      f"максимум 2 страницы и только после остановки RapidOCR/PaddleOCR")
            for step, (file_name, pages) in enumerate(easy_candidates.items(), start=1):
                ed = extracted.get(file_name)
                data = raw_by_name.get(file_name)
                if ed is None or data is None:
                    continue
                idx = file_index.get(file_name)
                if idx is not None:
                    self._emit("document", index=idx, status="processing",
                               stage="Четвёртое чтение OCR", current_page=None,
                               activity_done=0, activity_total=len(pages),
                               message=f"{file_name}: EasyOCR, спорные страницы {', '.join(map(str, pages))}")
                self._log("ЧЕТВЁРТОЕ ЧТЕНИЕ OCR",
                          f"[{step}/{len(easy_candidates)}] {file_name}: "
                          f"EasyOCR проверяет только страницы {', '.join(map(str, pages))}")
                self._emit_progress(82, "ЧЕТВЁРТОЕ ЧТЕНИЕ OCR",
                                    f"{file_name}: EasyOCR, страниц {len(pages)}")
                try:
                    enriched = self.extractor.enrich_easyocr_pages(ed, data, pages)
                except Exception:
                    log.exception("EasyOCR: ошибка выборочного чтения")
                    enriched = 0
                if enriched:
                    easy_changed = True
                    try:
                        self.extractor.save_cache(ed, data)
                    except Exception:
                        log.exception("Не удалось обновить OCR-кэш после EasyOCR")
            if easy_changed:
                docs, docs_by_file = parse_all()
        extraction_seconds = time.perf_counter() - extraction_started

        # 4. Карточка пациента и защита дат (до валидации — она зависит от дат)
        card = build_patient_card(docs)
        # дата обследования не может совпадать с датой рождения
        if card.birth_date:
            for d in docs:
                if d.exam_date == card.birth_date:
                    d.exam_date = None
                    d.date_basis = "Совпадение с датой рождения: требуется проверка"

        # 5. Проверка распознавания (М5)
        today = date.today()
        for d in docs:
            validate_doc(d, today)
        attach_ocr_confidence(docs, extracted)
        for d in docs:
            for f in d.findings:
                validate_finding(f, self.settings.ocr_conf_threshold)
        # У частей составного бланка Document.name дополнен номером страницы;
        # judge_case ищет страницу по этому имени, поэтому даём ему алиасы.
        judge_extracted = dict(extracted)
        for d in docs:
            if d.name not in judge_extracted:
                base_name = d.name.split(" [", 1)[0]
                if base_name in extracted:
                    judge_extracted[d.name] = extracted[base_name]
        verdicts = judge_case(docs, judge_extracted)
        self._log("ПРОВЕРЕНО РАСПОЗНАВАНИЕ",
                  f"показателей: {sum(len(d.findings) for d in docs)}")
        self._emit_progress(83, "ПРОВЕРКА РАСПОЗНАВАНИЯ",
                            f"Проверено показателей: {sum(len(d.findings) for d in docs)}")

        # 6. Возраст и дата аудита (в API/БД поле сохранено как surgery_date)
        surgery_date = self._parse_user_date(surgery_date_str)
        surgery_date_auto = surgery_date is None
        if surgery_date_auto:
            # Дата не указана — принимается текущая системная дата
            surgery_date = date.today()
        if surgery_date and card.birth_date:
            card.age = calc_age(card.birth_date, surgery_date)
        if card.age is None and card.age_direct is not None:
            card.age = card.age_direct

        # 6. Обезличивание (аналитическая зона)
        self._emit_progress(85, "ПРОВЕРКА ИДЕНТИФИКАТОРОВ",
                            "Поиск персональных идентификаторов в тексте")
        deid = Deidentifier(card.fio)
        deid_stats = {}
        for d in docs:
            res = deid.scrub(d.text)
            deid_stats[d.name] = res.removed_items
        self._log("ПРОВЕРКА ИДЕНТИФИКАТОРОВ",
                  "Выполнен поиск идентификаторов; исходный текст остается в локальной зоне. "
                  "Автоматическое обезличивание не гарантируется")
        self._emit_progress(87, "ПОДГОТОВКА К АНАЛИЗУ",
                            "Обезличивание и подготовка данных завершены")

        # 7. Анализ по правилам
        comorb_titles = [COMORBIDITIES.get(k, k) for k in comorbidity_keys]
        rules = applicable_rules(direction, card.age, card.sex, comorbidity_keys)
        self._emit_progress(89, "АНАЛИЗ ПО ПРАВИЛАМ",
                            f"Применяется правил: {len(rules)}")
        analysis = analyze_case(docs, rules, surgery_date)
        self._log("ПРОАНАЛИЗИРОВАНО", f"правил применимо: {len(rules)}")
        card_text = build_card_text(docs, extracted, analysis, card, surgery_date, direction,
                                    operation, anesthesia, diagnosis, comorbidity_keys)
        self._emit_progress(94, "АНАЛИЗ ЗАВЕРШЁН",
                            f"Правил применено: {len(rules)}; формируется отчёт")

        # 8. Отчет
        files_meta = [{"name": f["name"], "size": f["size"], "sha256": f["sha256"]}
                      for f in saved]
        self._emit_progress(96, "ФОРМИРОВАНИЕ ОТЧЁТА",
                            "Сборка таблицы, сводки и журнала аудита")
        report_md = self.reporter.build_markdown(
            card, direction, operation, anesthesia, surgery_date,
            comorb_titles, analysis, files_meta,
            surgery_date_auto=surgery_date_auto)
        report_md += report_section(verdicts)
        for index, f in enumerate(saved):
            ed = extracted.get(f["name"])
            parts = docs_by_file.get(f["name"], [])
            findings = sum(len(part.findings) for part in parts)
            has_error = bool(ed and ed.error)
            has_warning = bool(ed and ed.ocr_error)
            self._emit("document", index=index,
                       status="error" if has_error else "warning" if has_warning else "done",
                       stage="Готово" if not (has_error or has_warning) else "Готово с замечаниями",
                       message=(f"{f['name']}: частей {len(parts)}, показателей {findings}"
                                + ("; требуется проверить извлечение" if has_error or has_warning else "")),
                       documents=len(parts), findings=findings)
        self._log("ОТЧЕТ ГОТОВ",
                  f"Документов: {len(docs)}, правил: {len(rules)}", level="success")
        self._emit_progress(99, "ОТЧЕТ ГОТОВ",
                            "Результат сформирован, сохраняется в истории")

        # Итоговый ответ — только аналитическая зона (без ФИО)
        extraction_incomplete = any(ed.error or ed.ocr_error for ed in extracted.values())
        return {
            "success": True,
            "status": "ТРЕБУЕТ ПРОВЕРКИ: НЕПОЛНОЕ РАСПОЗНАВАНИЕ" if extraction_incomplete else "ОТЧЕТ ГОТОВ; ТРЕБУЕТ ПРОВЕРКИ ВРАЧОМ",
            "version": VERSION,
            "patient": card.to_analytic_dict(),
            "docs": [{"name": d.name, "type": d.doc_title,
                      "date": str(d.exam_date) if d.exam_date else None,
                      "source": d.source,
                      "pages": d.source_pages,
                      "date_basis": d.date_basis,
                      "ocr_error": d.ocr_error,
                      "findings": len(d.findings),
                      "recognition": "Проверить по оригиналу" if d.source == "ocr" else "Текстовый слой: не гарантия точности"} for d in docs],
            "report_markdown": report_md,
            "card_text": card_text,
            "ocr_quality": summary(verdicts),
            "timings": {"extraction_seconds": round(extraction_seconds, 3)},
            "audit_log": self.status_log,
            "deid_note": "Оригиналы сохранены локально. Имена файлов могут содержать ПДн; JSON и отчет не предназначены для передачи наружу. Защита папки настраивается администратором.",
        }

    # ------------------------------------------------------------------
    def _save_files(self, files: List[Dict]) -> List[Dict]:
        import base64
        out = []
        os.makedirs(self.settings.storage_dir, exist_ok=True)
        # Тот же flock использует ежедневный очиститель исходников, чтобы
        # не удалить каталог в момент записи только что начатой загрузки.
        lock_file = open(os.path.join(self.settings.storage_dir,
                                     ".preop-storage.lock"), "a+b")
        try:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            case_dir = datetime.now().strftime("%Y%m%d_%H%M%S")
            for f in files:
                name = os.path.basename(f.get("name") or "file")
                raw = f.get("content") or ""
                if isinstance(raw, str):
                    raw = base64.b64decode(raw)
                digest = hashlib.sha256(raw).hexdigest()[:16]
                # Не сохраняем исходное имя пациента/файла на диск: только
                # псевдоним по содержимому и безопасное расширение. Исходное
                # имя остаётся лишь в ответе текущего задания/истории.
                ext = os.path.splitext(name)[1].lower()
                if not re.fullmatch(r"\.[a-z0-9]{1,8}", ext):
                    ext = ".bin"
                stem = digest
                path = os.path.join(self.settings.storage_dir, case_dir, stem + ext)
                serial = 2
                while os.path.exists(path):
                    stem = f"{digest}-{serial}"
                    path = os.path.join(self.settings.storage_dir, case_dir, stem + ext)
                    serial += 1
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as fh:
                    fh.write(raw)
                out.append({"name": name, "data": raw, "size": len(raw),
                            "sha256": digest, "path": path})
            return out
        finally:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            lock_file.close()

    @staticmethod
    def _parse_user_date(s: str) -> Optional[date]:
        s = (s or "").strip()
        for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
            try:
                return datetime.strptime(s, fmt).date()
            except ValueError:
                continue
        return None

    def _emit(self, event_type: str, **data):
        callback = self._progress
        if callback is None:
            return
        try:
            callback({"type": event_type, **data})
        except Exception:
            log.exception("Ошибка обработчика прогресса анализа")

    def _emit_progress(self, percent: float, stage: str, message: str = ""):
        self._emit("progress", percent=round(float(percent), 2), stage=stage,
                   message=message or stage)

    def _on_extract_event(self, index: Optional[int], event: Dict):
        if index is None or not isinstance(event, dict):
            return
        if event.get("type") == "log":
            self._emit("log", level=event.get("level", "info"),
                       stage=event.get("stage", "ИЗВЛЕЧЕНИЕ"),
                       message=event.get("message", ""))
            return
        if event.get("type") != "activity":
            return
        try:
            done = max(0, int(event.get("done", 0)))
            total = max(1, int(event.get("total", 1)))
        except (TypeError, ValueError):
            return
        done = min(done, total)
        message = str(event.get("message") or "")
        stage = str(event.get("stage") or "Извлечение текста")
        update = {"index": index, "status": "processing", "stage": stage,
                  "message": message, "current_page": event.get("current_page")}
        if stage in ("OCR Tesseract", "Текстовый слой PDF"):
            # Это первичное извлечение всего документа: его страницы.
            update.update(pages_done=done, pages_total=total, activity_done=None, activity_total=None)
        else:
            # Второе чтение идёт по подмножеству слабых страниц: не подменяем
            # общее число страниц документа размером этого подмножества.
            update.update(activity_done=done, activity_total=total)
        self._emit("document", **update)
        percent = 3 + ((index + done / total) / self._files_total) * 70
        self._emit_progress(percent, stage, message)

    def _log(self, stage: str, detail: str = "", level: str = "info"):
        self.status_log.append({"stage": stage, "detail": detail,
                               "time": datetime.now().isoformat(timespec="seconds")})
        self._emit("log", level=level, stage=stage, message=detail or stage)
