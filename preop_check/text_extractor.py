# -*- coding: utf-8 -*-
"""
Извлечение текста из документов.

Приоритет: текстовый слой PDF (точно) -> OCR Tesseract -> для слабых страниц
RapidOCR и OCRmyPDF как дополнительные/резервные чтения.
Оригиналы не меняются, извлеченный текст хранится с координатной привязкой
к источнику (страница + смещение в тексте).
"""
import logging
import hashlib
import io as _io
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, List, Optional

import paddle_reader
import rapid_reader
import vlm_reader

log = logging.getLogger("preop.text")

try:
    import pymupdf  # PyMuPDF
except ImportError:
    pymupdf = None

try:
    import pytesseract
    from PIL import Image
except ImportError:
    pytesseract = None

try:
    from docx import Document as _WordDocument
    from docx.oxml.ns import qn as _word_qn
    from docx.table import Table as _WordTable
    from docx.text.paragraph import Paragraph as _WordParagraph
except ImportError:
    _WordDocument = None
    _word_qn = None
    _WordTable = None
    _WordParagraph = None

try:
    from pdf2image import convert_from_bytes  # noqa: F401  (резерв)
except ImportError:
    convert_from_bytes = None


@dataclass
class PageText:
    page: int                      # номер страницы (с 1)
    text: str
    source: str                    # "text_layer" | "ocr"
    confidence: Optional[float] = None  # средняя уверенность OCR (0-100)
    alt_text: Optional[str] = None      # второе независимое чтение OCR (другая предобработка)
    skew: Optional[float] = None        # угол выравнивания скана, градусы
    table_text: Optional[str] = None    # третье чтение: таблица, разрезанная по линиям на ячейки
    alt2_text: Optional[str] = None     # еще одно чтение: бинаризация (см. _image_to_page)
    engine_texts: Dict[str, List[str]] = field(default_factory=dict)  # другие OCR-движки


@dataclass
class ExtractedDoc:
    name: str
    pages: List[PageText] = field(default_factory=list)
    error: Optional[str] = None
    ocr_error: Optional[str] = None   # причина сбоя OCR (если был attempted и не удался)
    rechecked_pages: List[int] = field(default_factory=list)
    secondary_changed_pages: List[int] = field(default_factory=list)
    cache_hit: bool = False

    @property
    def full_text(self) -> str:
        return "\n".join(f"[стр. {p.page}]\n{p.text}" for p in self.pages)

    @property
    def source(self) -> str:
        if any(p.source == "ocr" for p in self.pages):
            return "ocr"
        if self.pages and all(p.source == "none" for p in self.pages):
            return "none"
        if self.pages:
            return "text_layer"
        return "none"

    @property
    def avg_confidence(self) -> Optional[float]:
        vals = [p.confidence for p in self.pages if p.confidence is not None]
        return sum(vals) / len(vals) if vals else None


class TextExtractor:
    MIN_TEXT_LAYER_CHARS = 40   # меньше — считаем слой пустым и делаем OCR
    OCR_TIMEOUT = 180           # секунд на одно чтение страницы
    RAPIDOCR_TIMEOUT = 300      # секунд на одну страницу RapidOCR
    PADDLEOCR_TIMEOUT = 600     # секунд на страницу, включая первую загрузку модели
    EASYOCR_TIMEOUT = 300       # секунд на страницу EasyOCR в отдельном CPU-процессе
    OCRMYPDF_TIMEOUT = 900      # общий предохранитель для резервного прохода OCRmyPDF
    CACHE_FORMAT = 1
    LOW_RENDER_SCALE = 2.5       # первый проход ~180 dpi; слабая страница -> 216 dpi
    HIGH_RENDER_SCALE = 3.0
    ESCALATE_BELOW = 80          # ниже этой уверенности первый проход повторяется в 216 dpi
    HIGH_CONFIDENCE = 86         # уверенный первичный текст: хватит одного второго чтения
    HIGH_CONF_CYR = 25
    # Меняется только при изменении состава/настроек OCR-движков, а не при
    # каждом релизе приложения: иначе любой бамп версии стирает весь OCR-кэш.
    OCR_CACHE_VERSION = "1.35-easyocr-v5"

    def __init__(self, settings=None):
        self.settings = settings
        # Оркестратор включает отложенный второй эшелон: после Tesseract он
        # выбирает страницы по показателям, а не гоняет OCR по всем сканам.
        self.defer_secondary = False
        self._last_ocr_error = None
        self._progress: Optional[Callable[[dict], None]] = None
        self._current_name = ""
        # Один поток Tesseract: на одноядерном VPS OpenMP-потоки только тратят
        # время на переключения контекста. OCR-качество от числа потоков не зависит.
        os.environ.setdefault("OMP_THREAD_LIMIT", "1")
        os.environ.setdefault("OMP_NUM_THREADS", "1")
        self._cache_dir = str(getattr(settings, "ocr_cache_dir", "") or "") if settings else ""
        self._osd_rotation = 0
        self._osd_valid = False
        self._min_accept_confidence: Optional[float] = None
        self._rapidocr_inprocess_ok: Optional[bool] = None
        self._rapidocr_worker = None
        self._rapidocr_temp_home: Optional[str] = None
        self._rapidocr_worker_disabled = False
        self._paddleocr_unavailable = False
        self._paddleocr_inprocess_ok: Optional[bool] = None
        self._paddleocr_worker = None
        self._paddleocr_temp_home: Optional[str] = None
        self._paddleocr_worker_disabled = False
        self._easyocr_unavailable = False
        self._easyocr_worker = None
        self._easyocr_temp_home: Optional[str] = None
        self._easyocr_worker_disabled = False
        self._vlm_unavailable = False
        self.reset_stats()
        if pytesseract and settings and settings.tesseract_cmd:
            pytesseract.pytesseract.tesseract_cmd = settings.tesseract_cmd

    def reset_stats(self) -> None:
        """Сбросить счётчики и разрешить повторную проверку движков на новом задании."""
        self._rapidocr_inprocess_ok = None
        self._rapidocr_worker_disabled = False
        self._paddleocr_unavailable = False
        self._paddleocr_inprocess_ok = None
        self._paddleocr_worker_disabled = False
        self._easyocr_unavailable = False
        self._easyocr_worker_disabled = False
        self._vlm_unavailable = False
        self.stats = {
            "rapidocr_seconds": 0.0,
            "paddleocr_seconds": 0.0,
            "easyocr_seconds": 0.0,
            "vlm_seconds": 0.0,
            "ocrmypdf_seconds": 0.0,
            "rapidocr_pages": 0,
            "paddleocr_pages": 0,
            "easyocr_pages": 0,
            "vlm_pages": 0,
            "ocrmypdf_pages": 0,
            "rapidocr_worker_starts": 0,
            "rapidocr_worker_pages": 0,
            "rapidocr_inprocess_pages": 0,
            "rapidocr_cli_pages": 0,
            "tesseract_seconds": 0.0,
            "tesseract_page_calls": 0,
            "tesseract_alt2_calls": 0,
            "tesseract_table_calls": 0,
            "tesseract_rotation_calls": 0,
            "tesseract_psm3_calls": 0,
            "tesseract_plain_calls": 0,
            "paddleocr_worker_starts": 0,
            "paddleocr_worker_pages": 0,
            "paddleocr_inprocess_pages": 0,
            "easyocr_worker_starts": 0,
            "easyocr_worker_pages": 0,
            "cache_hits": 0,
        }

    def timing_summary(self) -> Dict[str, float]:
        return {key: (round(value, 3) if isinstance(value, float) else int(value))
                for key, value in self.stats.items()}

    def _emit(self, event_type: str, **data) -> None:
        """Сообщает наблюдателю о странице/этапе; сбой наблюдателя не критичен."""
        callback = self._progress
        if callback is None:
            return
        try:
            callback({"type": event_type, **data})
        except Exception:
            log.exception("Ошибка обработчика прогресса OCR")

    def _activity(self, stage: str, done: int, total: int, **data) -> None:
        self._emit("activity", stage=stage, done=max(0, int(done)),
                   total=max(1, int(total)), **data)

    def _cache_key(self, data: bytes) -> Optional[str]:
        if not self._cache_dir or not data:
            return None
        lang = self.settings.ocr_lang if self.settings else "rus+eng"
        digest = hashlib.sha256()
        digest.update(b"preop-ocr-cache\0")
        digest.update(self.OCR_CACHE_VERSION.encode("ascii", "ignore"))
        digest.update(b"\0")
        digest.update(lang.encode("utf-8"))
        digest.update(b"\0")
        digest.update(data)
        return digest.hexdigest()

    def _cache_load(self, key: str, name: str) -> Optional[ExtractedDoc]:
        path = os.path.join(self._cache_dir, key + ".json")
        try:
            if not os.path.isfile(path):
                return None
            with open(path, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
            if payload.get("format") != self.CACHE_FORMAT:
                return None
            state = payload.get("doc") or {}
            pages = []
            for item in state.get("pages") or []:
                pages.append(PageText(
                    page=int(item.get("page", len(pages) + 1)),
                    text=str(item.get("text") or ""),
                    source=str(item.get("source") or "none"),
                    confidence=item.get("confidence"),
                    alt_text=item.get("alt_text"),
                    skew=item.get("skew"),
                    table_text=item.get("table_text"),
                    alt2_text=item.get("alt2_text"),
                    engine_texts={str(engine): [str(text) for text in (texts or [])]
                                  for engine, texts in (item.get("engine_texts") or {}).items()},
                ))
            if not pages:
                return None
            doc = ExtractedDoc(
                name=name, pages=pages, error=state.get("error"),
                ocr_error=state.get("ocr_error"),
                rechecked_pages=list(state.get("rechecked_pages") or []),
                secondary_changed_pages=list(state.get("secondary_changed_pages") or []),
            )
            doc.cache_hit = True
            return doc
        except Exception as exc:
            log.warning("OCR-кэш повреждён или не прочитан: %s", type(exc).__name__)
            return None

    def _cache_store(self, key: Optional[str], doc: ExtractedDoc) -> None:
        if not key or doc.error or doc.ocr_error or not doc.pages:
            return
        path = os.path.join(self._cache_dir, key + ".json")
        tmp_path = None
        try:
            os.makedirs(self._cache_dir, mode=0o700, exist_ok=True)
            state = asdict(doc)
            state.pop("name", None)
            state.pop("cache_hit", None)
            payload = {"format": self.CACHE_FORMAT, "doc": state}
            fd, tmp_path = tempfile.mkstemp(prefix=".tmp-", dir=self._cache_dir)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, path)
            tmp_path = None
        except Exception as exc:
            log.warning("OCR-кэш не сохранён: %s", type(exc).__name__)
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def save_cache(self, doc: ExtractedDoc, data: bytes) -> None:
        """Обновляет кэш после повторной проверки слабых страниц."""
        if not self._cache_dir:
            return
        self._cache_store(self._cache_key(data), doc)

    def extract(self, name: str, data: bytes,
                progress: Optional[Callable[[dict], None]] = None) -> ExtractedDoc:
        previous = self._progress
        previous_name = self._current_name
        previous_rotation, previous_valid = self._osd_rotation, self._osd_valid
        previous_gate = self._min_accept_confidence
        self._progress = progress
        self._current_name = name
        self._osd_rotation = 0
        self._osd_valid = False
        self._min_accept_confidence = None
        low = name.lower()
        try:
            cache_key = self._cache_key(data)
            cached = self._cache_load(cache_key, name) if cache_key else None
            if cached is not None:
                self.stats["cache_hits"] += 1
                self._emit("log", level="success", stage="КЭШ OCR",
                           message=f"{name}: текст уже распознан ранее — взят из локального кэша, страниц {len(cached.pages)}")
                self._activity("Кэш OCR", len(cached.pages), len(cached.pages),
                               message=f"{name}: извлечено из кэша без повторного OCR")
                return cached
            if data[:4] == b"%PDF" and pymupdf:
                result = self._from_pdf(name, data)
            elif data[:4] == b"PK\x03\x04" and low.endswith(".docx"):
                result = self._from_docx(name, data)
            elif data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" or low.endswith(".doc"):
                result = ExtractedDoc(
                    name=name,
                    error="Старый бинарный формат Word .doc не поддерживается; "
                          "сохраните документ как .docx или PDF")
            elif data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n":
                result = self._from_image(name, data)
            else:
                result = ExtractedDoc(name=name, error="Неподдерживаемый формат файла")
            if cache_key and not result.error and not result.ocr_error:
                self._cache_store(cache_key, result)
            return result
        except Exception as e:
            log.error("Ошибка извлечения %s: %s", name, e)
            return ExtractedDoc(name=name, error=str(e))
        finally:
            self._progress = previous
            self._current_name = previous_name
            self._osd_rotation, self._osd_valid = previous_rotation, previous_valid
            self._min_accept_confidence = previous_gate

    def _from_docx(self, name: str, data: bytes) -> ExtractedDoc:
        """Текст современного Word (.docx): абзацы и таблицы в порядке тела.

        Word не даёт физических страниц без рендерера, поэтому документ
        считается одной текстовой страницей. Если текста почти нет, а внутри
        есть изображения, они распознаются как OCR-страницы (сканы, вставленные
        в Word). Старый бинарный .doc не открывается python-docx.
        """
        if _WordDocument is None:
            return ExtractedDoc(name=name, error="python-docx не установлен")
        try:
            word = _WordDocument(_io.BytesIO(data))
        except Exception as exc:
            return ExtractedDoc(name=name, error=f"Не удалось прочитать DOCX: {exc}")
        lines = []
        for child in word.element.body.iterchildren():
            if child.tag == _word_qn("w:p"):
                paragraph = _WordParagraph(child, word)
                if paragraph.text.strip():
                    lines.append(paragraph.text)
            elif child.tag == _word_qn("w:tbl"):
                table = _WordTable(child, word)
                for row in table.rows:
                    cells = []
                    seen_cells = set()
                    for cell in row.cells:
                        # Объединённые ячейки python-docx может вернуть
                        # несколько раз; не дублируем их текст.
                        marker = id(cell._tc)
                        if marker in seen_cells:
                            continue
                        seen_cells.add(marker)
                        value = re.sub(r"\s+", " ", cell.text).strip()
                        if value:
                            cells.append(value)
                    if cells:
                        lines.append(" | ".join(cells))
        text = "\n".join(lines).strip()
        doc = ExtractedDoc(name=name)
        if text:
            doc.pages.append(PageText(page=1, text=text, source="text_layer"))
        # DOCX без нормального текста может быть контейнером сканов.
        visible = re.sub(r"[\s\u200b-\u200f\u2060\ufeff\u00ad\x00]", "", text)
        if len(visible) < 20:
            media = []
            try:
                with zipfile.ZipFile(_io.BytesIO(data)) as archive:
                    media = sorted(
                        n for n in archive.namelist()
                        if n.startswith("word/media/")
                        and os.path.splitext(n)[1].lower() in (
                            ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp")
                    )
                    payloads = [(n, archive.read(n)) for n in media]
            except Exception as exc:
                log.warning("%s: не удалось прочитать media DOCX: %s", name, exc)
                payloads = []
            for media_name, payload in payloads:
                page = self._image_to_page(len(doc.pages) + 1, payload)
                if page is not None:
                    doc.pages.append(page)
        if not doc.pages:
            doc.error = "DOCX не содержит извлекаемого текста или изображений"
        return doc

    # ---------- PDF: сначала текстовый слой, OCR только при необходимости ----------
    def _from_pdf(self, name: str, data: bytes) -> ExtractedDoc:
        doc = ExtractedDoc(name=name)
        pdf = pymupdf.open(stream=data, filetype="pdf")
        max_pages = min(len(pdf), self.settings.max_pdf_pages if self.settings else 15)
        self._emit("log", level="info", stage="ИЗВЛЕЧЕНИЕ",
                   message=f"{name}: PDF, страниц в файле {len(pdf)}, к обработке {max_pages}")
        if max_pages < len(pdf):
            doc.ocr_error = f"Обработано только {max_pages} из {len(pdf)} страниц: превышен лимит"
        for i in range(max_pages):
            page = pdf[i]
            layer = (page.get_text() or "").strip()
            # Видимые символы: невидимые слои (нулевая ширина, только пробелы)
            # не считаем текстом -> отправляем страницу на OCR
            visible = re.sub(r"[\s\u200b-\u200f\u2060\ufeff\u00ad\x00]", "", layer)
            if len(visible) >= 20:
                self._activity("Текстовый слой PDF", i, max_pages, current_page=i + 1,
                               message=f"{name}: стр. {i + 1}/{max_pages} — текстовый слой")
                doc.pages.append(PageText(page=i + 1, text=layer, source="text_layer"))
                self._activity("Текстовый слой PDF", i + 1, max_pages, current_page=i + 1,
                               message=f"{name}: стр. {i + 1}/{max_pages} — текст готов")
                continue
            # нет слоя (скан) -> рендерим в картинку и распознаем
            self._activity("OCR Tesseract", i, max_pages, current_page=i + 1,
                           message=f"{name}: стр. {i + 1}/{max_pages} — OCR Tesseract")
            # Первый проход — ~180 dpi и сразу grayscale: меньше пикселей и
            # памяти. Если уверенность ниже порога, страница перечитывается
            # в 216 dpi; качество для сложных/мелких сканов не теряем.
            pix = page.get_pixmap(matrix=pymupdf.Matrix(self.LOW_RENDER_SCALE, self.LOW_RENDER_SCALE),
                                  colorspace=pymupdf.csGRAY)
            img_bytes = pix.tobytes("png")
            self._min_accept_confidence = self.ESCALATE_BELOW
            tesseract_started = time.perf_counter()
            try:
                pt = self._image_to_page(i + 1, img_bytes)
            finally:
                self.stats["tesseract_seconds"] += time.perf_counter() - tesseract_started
                self.stats["tesseract_page_calls"] += 1
                self._min_accept_confidence = None
            del pix, img_bytes
            if pt is None or (pt.confidence or 0) < self.ESCALATE_BELOW:
                low_conf = f"{(pt.confidence or 0):.0f}%" if pt is not None else "нет текста"
                self._emit("log", level="info", stage="OCR TESSERACT",
                           message=(f"{name}: стр. {i + 1}/{max_pages} — первый проход 180 dpi: "
                                    f"{low_conf}, перечитываю в 216 dpi"))
                pix = page.get_pixmap(matrix=pymupdf.Matrix(self.HIGH_RENDER_SCALE, self.HIGH_RENDER_SCALE),
                                      colorspace=pymupdf.csGRAY)
                img_bytes = pix.tobytes("png")
                tesseract_started = time.perf_counter()
                try:
                    high = self._image_to_page(i + 1, img_bytes)
                finally:
                    self.stats["tesseract_seconds"] += time.perf_counter() - tesseract_started
                    self.stats["tesseract_page_calls"] += 1
                del pix, img_bytes
                if high is not None and (pt is None or (high.confidence or 0) >= (pt.confidence or 0)):
                    pt = high
            if pt:
                doc.pages.append(pt)
                conf = (f", уверенность {pt.confidence:.0f}%" if pt.confidence is not None else "")
                self._emit("log", level="warning" if self._is_poor(pt) else "success",
                           stage="OCR TESSERACT",
                           message=f"{name}: стр. {i + 1}/{max_pages} — распознано{conf}")
            else:
                if not doc.ocr_error:
                    doc.ocr_error = self._last_ocr_error or "OCR вернул пустой результат"
                doc.pages.append(PageText(page=i + 1, text="", source="none"))
                self._emit("log", level="warning", stage="OCR TESSERACT",
                           message=f"{name}: стр. {i + 1}/{max_pages} — текст не получен")
            self._activity("OCR Tesseract", i + 1, max_pages, current_page=i + 1,
                           message=f"{name}: стр. {i + 1}/{max_pages} — первичный OCR завершён")
            # Не держим освобождённые Pillow/PyMuPDF-арены до конца файла:
            # на 1 ГБ RAM это запас для RapidOCR/OCRmyPDF и меньше свопа.
            self._release_unused_memory()
        scan_pages = [i for i, page in enumerate(doc.pages)
                      if page.source in ("ocr", "none")]
        if scan_pages and not self.defer_secondary:
            # Строгая последовательность: Tesseract уже завершил работу.
            # RapidOCR запускается на каждой странице-скане, а OCRmyPDF —
            # на слабых; результаты движков хранятся отдельно от Tesseract.
            self._recheck_pdf_pages(doc, pdf, scan_pages)
        sources = [page.source for page in doc.pages]
        self._emit("log", level="info" if not doc.ocr_error else "warning",
                   stage="ИЗВЛЕЧЕНО ТЕКСТА",
                   message=(f"{name}: готово — страниц {len(doc.pages)}, текстовый слой "
                            f"{sources.count('text_layer')}, OCR {sources.count('ocr')}, "
                            f"без текста {sources.count('none')}"))
        pdf.close()
        return doc

    # ---------- Второй эшелон: RapidOCR и OCRmyPDF после Tesseract ----------
    @staticmethod
    def _env_enabled(name: str) -> bool:
        return os.getenv(name, "1").strip().lower() not in (
            "0", "false", "no", "off", ""
        )

    @staticmethod
    def _release_unused_memory():
        """Возвращает освобождённую heap-память ОС перед тяжёлым дочерним OCR.

        На VPS 1 ГБ RAM: Python/glibc после многопроходного Pillow/PyMuPDF OCR
        может держать десятки-сотни МБ в аренах, хотя объекты уже не нужны.
        """
        try:
            import gc
            gc.collect()
            if os.name == "posix":
                import ctypes
                libc = ctypes.CDLL(None)
                trim = getattr(libc, "malloc_trim", None)
                if trim is not None:
                    trim(0)
        except Exception:
            pass

    @staticmethod
    def _ocrmypdf_fallback_enabled() -> bool:
        return TextExtractor._env_enabled("PREOP_OCRMYPDF_FALLBACK")

    @staticmethod
    def _rapidocr_fallback_enabled() -> bool:
        return TextExtractor._env_enabled("PREOP_RAPIDOCR_FALLBACK")

    @staticmethod
    def _paddleocr_reader_enabled() -> bool:
        return TextExtractor._env_enabled("PREOP_PADDLEOCR_READER")

    @staticmethod
    def _easyocr_reader_enabled() -> bool:
        return TextExtractor._env_enabled("PREOP_EASYOCR_READER")

    @staticmethod
    def _vlm_reader_enabled() -> bool:
        return TextExtractor._env_enabled("PREOP_VLM_READER") and vlm_reader.is_configured()

    @staticmethod
    def _secondary_text_ok(text: str) -> bool:
        """Грубая проверка, что кандидат второго эшелона вообще является текстом."""
        value = (text or "").strip()
        return (len(value) >= 20
                and TextExtractor._cyr_count(value) >= 10
                and sum(1 for ch in value if ch.isalnum()) >= 10)

    @staticmethod
    def _secondary_quality(text: str):
        return (TextExtractor._cyr_count(text), len(text.strip()))

    @staticmethod
    def _ocrmypdf_candidate_better(old_text: str, new_text: str) -> bool:
        """Консервативный порог для прежних тестов/ручного сравнения кандидатов."""
        old = (old_text or "").strip()
        new = (new_text or "").strip()
        if len(new) < 20:
            return False
        old_cyr = TextExtractor._cyr_count(old)
        new_cyr = TextExtractor._cyr_count(new)
        old_alnum = sum(1 for ch in old if ch.isalnum())
        new_alnum = sum(1 for ch in new if ch.isalnum())
        if new_cyr < 10:
            return False
        if old_cyr < 10:
            return new_alnum >= max(10, int(old_alnum * 0.8))
        return (new_cyr >= old_cyr * 1.35 + 5
                and new_alnum >= int(old_alnum * 0.8))

    @staticmethod
    def _rapidocr_executable() -> Optional[str]:
        configured = os.getenv("PREOP_RAPIDOCR_CMD", "").strip()
        if configured and os.path.isfile(configured):
            return configured
        found = shutil.which("rapidocr-ru")
        if found:
            return found
        candidate = "/opt/rapidocr-venv/bin/rapidocr-ru"
        return candidate if os.path.isfile(candidate) else None

    def _rapidocr_text_from_file(self, exe: str, image_path: str, tmp: str,
                                 env: dict) -> str:
        try:
            proc = subprocess.run(
                [exe, image_path], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=self.RAPIDOCR_TIMEOUT, env=env, check=False,
            )
        except subprocess.TimeoutExpired:
            log.warning("RapidOCR fallback: превышен таймаут %s сек (%s)",
                        self.RAPIDOCR_TIMEOUT, os.path.basename(image_path))
            return ""
        if proc.returncode != 0:
            detail = (proc.stderr or b"").decode("utf-8", "replace")[-600:]
            log.warning("RapidOCR fallback завершился с кодом %s: %s",
                        proc.returncode, detail)
            return ""
        output = (proc.stdout or b"").decode("utf-8", "replace")
        return "\n".join(line.strip() for line in output.splitlines() if line.strip())

    @staticmethod
    def _rapidocr_clean_text(text: str) -> str:
        return "\n".join(line.strip() for line in (text or "").splitlines() if line.strip())

    def _rapidocr_environment(self) -> dict:
        """Постоянный кэш моделей RapidOCR между заданиями."""
        env = os.environ.copy()
        cache_dir = str(getattr(self.settings, "ocr_cache_dir", "") or "")
        if cache_dir:
            home = os.path.join(cache_dir, "rapidocr-home")
        else:
            if not self._rapidocr_temp_home:
                self._rapidocr_temp_home = tempfile.mkdtemp(prefix="preop-rapidocr-home-")
            home = self._rapidocr_temp_home
        cache_home = os.path.join(home, "cache")
        try:
            os.makedirs(cache_home, mode=0o700, exist_ok=True)
            if os.name == "posix":
                os.chmod(home, 0o700)
                os.chmod(cache_home, 0o700)
        except OSError as exc:
            log.warning("RapidOCR: не удалось создать кэш моделей %s: %s", cache_home, exc)
        env["HOME"] = home
        env["XDG_CACHE_HOME"] = cache_home
        env["PYTHONIOENCODING"] = "utf-8"
        # PaddlePaddle 3.3.1 на CPU с oneDNN падает на PIR-атрибутах
        # (NotImplementedError в onednn_instruction.cc); отключаем MKLDNN.
        env["FLAGS_use_mkldnn"] = "0"
        return env

    @staticmethod
    def _rapidocr_worker_command(exe: str) -> List[str]:
        return [exe, "--worker"]

    def _start_rapidocr_worker(self, exe: str, env: dict):
        if self._rapidocr_worker_disabled:
            return None
        try:
            proc = subprocess.Popen(
                self._rapidocr_worker_command(exe),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
            )
        except Exception as exc:
            log.warning("RapidOCR worker не запущен: %s: %s", type(exc).__name__, exc)
            self._rapidocr_worker_disabled = True
            return None
        self._rapidocr_worker = proc
        self.stats["rapidocr_worker_starts"] += 1
        log.info("RapidOCR: запущен переиспользуемый процесс")
        return proc

    def _stop_rapidocr_worker(self) -> None:
        proc = self._rapidocr_worker
        self._rapidocr_worker = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                try:
                    if proc.stdin is not None:
                        proc.stdin.close()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2)
        except Exception as exc:
            log.debug("RapidOCR worker: ошибка остановки: %s", exc)
        finally:
            for stream in (proc.stdin, proc.stdout):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass

    def close(self) -> None:
        """Освободить OCR-процессы после завершения обработки задания."""
        self._stop_rapidocr_worker()
        self._stop_paddleocr_worker()
        self._stop_easyocr_worker()
        if self._rapidocr_temp_home:
            shutil.rmtree(self._rapidocr_temp_home, ignore_errors=True)
            self._rapidocr_temp_home = None
        if self._paddleocr_temp_home:
            shutil.rmtree(self._paddleocr_temp_home, ignore_errors=True)
            self._paddleocr_temp_home = None
        if self._easyocr_temp_home:
            shutil.rmtree(self._easyocr_temp_home, ignore_errors=True)
            self._easyocr_temp_home = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass

    def _rapidocr_worker_read(self, exe: str, image_path: str, env: dict) -> Optional[str]:
        if self._rapidocr_worker_disabled:
            return None
        proc = self._rapidocr_worker
        if proc is None or proc.poll() is not None:
            proc = self._start_rapidocr_worker(exe, env)
            if proc is None:
                self._rapidocr_worker_disabled = True
                return None
        try:
            proc.stdin.write(os.path.abspath(image_path) + "\n")
            proc.stdin.flush()
            answers: queue.Queue = queue.Queue(maxsize=1)

            def read_answer():
                try:
                    answers.put(("line", proc.stdout.readline()))
                except Exception as exc:
                    answers.put(("error", exc))

            threading.Thread(target=read_answer, name="preop-rapidocr-stdout",
                             daemon=True).start()
            try:
                kind, payload = answers.get(timeout=self.RAPIDOCR_TIMEOUT)
            except queue.Empty:
                log.warning("RapidOCR worker: превышен таймаут %s сек (%s)",
                            self.RAPIDOCR_TIMEOUT, os.path.basename(image_path))
                self._stop_rapidocr_worker()
                self._rapidocr_worker_disabled = True
                return None
            if kind == "error":
                raise payload
            line = payload
            if not line:
                raise RuntimeError("процесс закрыл канал")
            response = json.loads(line)
            if not response.get("ok"):
                log.warning("RapidOCR worker не прочитал %s: %s",
                            os.path.basename(image_path), response.get("error"))
                return None
            self.stats["rapidocr_worker_pages"] += 1
            return self._rapidocr_clean_text(str(response.get("text") or ""))
        except Exception as exc:
            log.warning("RapidOCR worker недоступен: %s: %s", type(exc).__name__, exc)
            self._stop_rapidocr_worker()
            self._rapidocr_worker_disabled = True
            return None

    def _rapidocr_read_page(self, exe: Optional[str], image_path: str,
                            tmp: str, env: dict) -> str:
        """rapid_reader в процессе → переиспользуемый worker → разовый CLI."""
        if self._rapidocr_inprocess_ok is not False:
            try:
                text = self._rapidocr_clean_text(rapid_reader.read_page(image_path))
                self._rapidocr_inprocess_ok = True
                self.stats["rapidocr_inprocess_pages"] += 1
                return text
            except ImportError as exc:
                self._rapidocr_inprocess_ok = False
                log.debug("RapidOCR rapid_reader недоступен: %s", exc)
            except Exception as exc:
                log.warning("RapidOCR rapid_reader, %s: %s: %s",
                            os.path.basename(image_path), type(exc).__name__, exc)
        if exe:
            worker_text = self._rapidocr_worker_read(exe, image_path, env)
            if worker_text is not None:
                return worker_text
            self.stats["rapidocr_cli_pages"] += 1
            return self._rapidocr_text_from_file(exe, image_path, tmp, env)
        return ""

    @staticmethod
    def _limit_rapidocr_image(image_path: str,
                              env_name: str = "PREOP_RAPIDOCR_MAX_SIDE_LEN",
                              default_side: int = 1600) -> None:
        """Ограничить сторону изображения, как это делает боевая обёртка RapidOCR."""
        try:
            raw = os.getenv(env_name, str(default_side)).strip()
            max_side = int(raw) if raw else default_side
        except ValueError:
            max_side = default_side
        image_cls = globals().get("Image")
        if max_side <= 0 or image_cls is None:
            return
        try:
            with image_cls.open(image_path) as image:
                if max(image.size) <= max_side:
                    return
                image.thumbnail((max_side, max_side), image_cls.Resampling.LANCZOS)
                image.convert("RGB").save(image_path, format="PNG")
        except Exception as exc:
            log.debug("Не удалось уменьшить изображение для RapidOCR: %s", exc)

    def _rapidocr_candidates(self, pdf, page_indices: List[int]) -> Dict[int, str]:
        """Запускает RapidOCR по отрендеренным страницам PDF."""
        results: Dict[int, str] = {}
        if not self._rapidocr_fallback_enabled():
            return results
        exe = self._rapidocr_executable()
        total = len(page_indices)
        self._emit("log", level="info", stage="ВТОРОЕ ЧТЕНИЕ OCR",
                   message=f"{self._current_name}: RapidOCR проверяет страниц: {total}")
        try:
            with tempfile.TemporaryDirectory(prefix="preop-rapidocr-") as tmp:
                env = self._rapidocr_environment()
                for position, index in enumerate(page_indices):
                    self._activity("RapidOCR — второе чтение", position, total,
                                   current_page=index + 1,
                                   message=(f"{self._current_name}: RapidOCR, страница "
                                            f"{index + 1} ({position + 1}/{total})"))
                    try:
                        pix = pdf[index].get_pixmap(matrix=pymupdf.Matrix(3, 3))
                        image_path = os.path.join(tmp, "page-{}.png".format(index + 1))
                        pix.save(image_path)
                        del pix
                        self._limit_rapidocr_image(image_path)
                        self._release_unused_memory()
                        text = self._rapidocr_read_page(exe, image_path, tmp, env)
                        if text:
                            results[index] = text
                        self._activity("RapidOCR — второе чтение", position + 1, total,
                                       current_page=index + 1,
                                       message=(f"{self._current_name}: RapidOCR, страница "
                                                f"{index + 1} проверена"))
                    except Exception as exc:
                        log.warning("RapidOCR fallback, страница %s: %s: %s",
                                    index + 1, type(exc).__name__, exc)
        except Exception as exc:
            log.warning("RapidOCR fallback: %s: %s", type(exc).__name__, exc)
        self._emit("log", level="info" if results else "warning", stage="ВТОРОЕ ЧТЕНИЕ OCR",
                   message=f"{self._current_name}: RapidOCR прочитал страниц {len(results)} из {total}")
        return results

    @staticmethod
    def _paddleocr_python() -> Optional[str]:
        configured = os.getenv("PREOP_PADDLEOCR_PYTHON", "").strip()
        candidates = ([configured] if configured else []) + ["/opt/paddleocr-venv/bin/python"]
        for candidate in candidates:
            if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return None

    def _paddleocr_environment(self) -> dict:
        """Кэш моделей PaddleOCR в защищённом OCR-каталоге приложения."""
        env = os.environ.copy()
        if self._cache_dir:
            home = os.path.join(self._cache_dir, "paddleocr-home")
        else:
            if not self._paddleocr_temp_home:
                self._paddleocr_temp_home = tempfile.mkdtemp(prefix="preop-paddleocr-home-")
            home = self._paddleocr_temp_home
        cache_home = os.path.join(home, "cache")
        try:
            os.makedirs(cache_home, mode=0o700, exist_ok=True)
            if os.name == "posix":
                os.chmod(home, 0o700)
                os.chmod(cache_home, 0o700)
        except OSError as exc:
            log.warning("PaddleOCR: не удалось подготовить кэш моделей %s: %s", cache_home, exc)
        env["HOME"] = home
        env["XDG_CACHE_HOME"] = cache_home
        env["PYTHONIOENCODING"] = "utf-8"
        return env

    @staticmethod
    def _paddleocr_worker_command(python: str) -> List[str]:
        return [python, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     "paddle_reader.py"), "--worker"]

    def _start_paddleocr_worker(self, python: str, env: dict):
        if self._paddleocr_worker_disabled:
            return None
        try:
            proc = subprocess.Popen(
                self._paddleocr_worker_command(python),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
            )
        except Exception as exc:
            log.warning("PaddleOCR worker не запущен: %s: %s", type(exc).__name__, exc)
            self._paddleocr_worker_disabled = True
            return None
        self._paddleocr_worker = proc
        self.stats["paddleocr_worker_starts"] += 1
        log.info("PaddleOCR: запущен процесс из отдельного окружения")
        return proc

    def _stop_paddleocr_worker(self) -> None:
        proc = self._paddleocr_worker
        self._paddleocr_worker = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                try:
                    if proc.stdin is not None:
                        proc.stdin.close()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2)
        except Exception as exc:
            log.debug("PaddleOCR worker: ошибка остановки: %s", exc)
        finally:
            for stream in (proc.stdin, proc.stdout):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass

    def _paddleocr_worker_read(self, image_path: str) -> Optional[str]:
        if self._paddleocr_worker_disabled:
            return None
        python = self._paddleocr_python()
        if not python:
            return None
        proc = self._paddleocr_worker
        if proc is None or proc.poll() is not None:
            proc = self._start_paddleocr_worker(python, self._paddleocr_environment())
            if proc is None:
                return None
        try:
            proc.stdin.write(os.path.abspath(image_path) + "\n")
            proc.stdin.flush()
            answers: queue.Queue = queue.Queue(maxsize=1)

            def read_answer():
                try:
                    answers.put(("line", proc.stdout.readline()))
                except Exception as exc:
                    answers.put(("error", exc))

            threading.Thread(target=read_answer, name="preop-paddleocr-stdout",
                             daemon=True).start()
            try:
                kind, payload = answers.get(timeout=self.PADDLEOCR_TIMEOUT)
            except queue.Empty:
                log.warning("PaddleOCR worker: превышен таймаут %s сек (%s)",
                            self.PADDLEOCR_TIMEOUT, os.path.basename(image_path))
                self._stop_paddleocr_worker()
                self._paddleocr_worker_disabled = True
                return None
            if kind == "error":
                raise payload
            line = payload
            if not line:
                raise RuntimeError("процесс закрыл канал")
            response = json.loads(line)
            if not response.get("ok"):
                log.warning("PaddleOCR worker не прочитал %s: %s",
                            os.path.basename(image_path), response.get("error"))
                return ""
            self.stats["paddleocr_worker_pages"] += 1
            return self._rapidocr_clean_text(str(response.get("text") or ""))
        except Exception as exc:
            log.warning("PaddleOCR worker недоступен: %s: %s", type(exc).__name__, exc)
            self._stop_paddleocr_worker()
            self._paddleocr_worker_disabled = True
            return None

    def _paddleocr_read_page(self, image_path: str) -> Optional[str]:
        """Сначала in-process пакет, затем отдельное окружение Python 3.13."""
        if self._paddleocr_inprocess_ok is not False:
            try:
                text = self._rapidocr_clean_text(paddle_reader.read_page(image_path))
                self._paddleocr_inprocess_ok = True
                self.stats["paddleocr_inprocess_pages"] += 1
                return text
            except (ImportError, paddle_reader.PaddleReaderUnavailable) as exc:
                self._paddleocr_inprocess_ok = False
                log.info("PaddleOCR in-process недоступен: %s", exc)
            except Exception as exc:
                log.warning("PaddleOCR in-process, %s: %s: %s",
                            os.path.basename(image_path), type(exc).__name__, exc)
                if not self._paddleocr_python():
                    return ""
        return self._paddleocr_worker_read(image_path)

    def _paddleocr_candidates(self, pdf, page_indices: List[int]) -> Dict[int, str]:
        """Третий независимый OCR-читатель PaddleOCR (если установлен локально)."""
        results: Dict[int, str] = {}
        if (self._paddleocr_unavailable or not page_indices
                or not self._paddleocr_reader_enabled()):
            return results
        total = len(page_indices)
        self._emit("log", level="info", stage="ТРЕТЬЕ ЧТЕНИЕ OCR",
                   message=f"{self._current_name}: PaddleOCR проверяет страниц: {total}")
        try:
            with tempfile.TemporaryDirectory(prefix="preop-paddleocr-") as tmp:
                for position, index in enumerate(page_indices):
                    self._activity("PaddleOCR — третье чтение", position, total,
                                   current_page=index + 1,
                                   message=(f"{self._current_name}: PaddleOCR, страница "
                                            f"{index + 1} ({position + 1}/{total})"))
                    try:
                        # PaddleOCR нужен только как спорный голос: рендерим
                        # легче и ограничиваем сторону 960 px (см. ниже).
                        pix = pdf[index].get_pixmap(matrix=pymupdf.Matrix(2, 2))
                        image_path = os.path.join(tmp, "page-{}.png".format(index + 1))
                        pix.save(image_path)
                        del pix
                        self._limit_rapidocr_image(
                            image_path, "PREOP_PADDLEOCR_MAX_SIDE_LEN", 960)
                        self._release_unused_memory()
                        text = self._paddleocr_read_page(image_path)
                        if text is None:
                            self._paddleocr_unavailable = True
                            log.info("PaddleOCR недоступен — третий читатель пропущен")
                            break
                        if text:
                            results[index] = text
                        self._activity("PaddleOCR — третье чтение", position + 1, total,
                                       current_page=index + 1,
                                       message=(f"{self._current_name}: PaddleOCR, страница "
                                                f"{index + 1} проверена"))
                    except Exception as exc:
                        log.warning("PaddleOCR, страница %s: %s: %s",
                                    index + 1, type(exc).__name__, exc)
        except Exception as exc:
            log.warning("PaddleOCR: %s: %s", type(exc).__name__, exc)
        self._emit("log", level="info" if results else "warning", stage="ТРЕТЬЕ ЧТЕНИЕ OCR",
                   message=f"{self._current_name}: PaddleOCR прочитал страниц {len(results)} из {total}")
        return results

    # ---------- Четвёртое чтение: EasyOCR в отдельном CPU-окружении ----------
    @staticmethod
    def _easyocr_python() -> Optional[str]:
        configured = os.getenv("PREOP_EASYOCR_PYTHON", "").strip()
        candidates = ([configured] if configured else []) + ["/opt/easyocr-venv/bin/python"]
        for candidate in candidates:
            if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return None

    def _easyocr_environment(self) -> dict:
        """Изолированный HOME/Torch-кэш; модели читаются из /opt/easyocr-models."""
        env = os.environ.copy()
        if self._cache_dir:
            home = os.path.join(self._cache_dir, "easyocr-home")
        else:
            if not self._easyocr_temp_home:
                self._easyocr_temp_home = tempfile.mkdtemp(prefix="preop-easyocr-home-")
            home = self._easyocr_temp_home
        torch_home = os.path.join(home, "torch")
        try:
            os.makedirs(torch_home, mode=0o700, exist_ok=True)
            if os.name == "posix":
                os.chmod(home, 0o700)
                os.chmod(torch_home, 0o700)
        except OSError as exc:
            log.warning("EasyOCR: не удалось подготовить кэш %s: %s", torch_home, exc)
        env["HOME"] = home
        env["TORCH_HOME"] = torch_home
        env["XDG_CACHE_HOME"] = torch_home
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env.setdefault("OMP_NUM_THREADS", "1")
        env.setdefault("MKL_NUM_THREADS", "1")
        return env

    @staticmethod
    def _easyocr_worker_command(python: str) -> List[str]:
        return [python, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     "easyocr_reader.py"), "--worker"]

    def _start_easyocr_worker(self, python: str, env: dict):
        if self._easyocr_worker_disabled:
            return None
        try:
            proc = subprocess.Popen(
                self._easyocr_worker_command(python),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
            )
        except Exception as exc:
            log.warning("EasyOCR worker не запущен: %s: %s", type(exc).__name__, exc)
            self._easyocr_worker_disabled = True
            return None
        self._easyocr_worker = proc
        self.stats["easyocr_worker_starts"] += 1
        log.info("EasyOCR: запущен отдельный CPU-процесс (локальные модели)")
        return proc

    def _stop_easyocr_worker(self) -> None:
        proc = self._easyocr_worker
        self._easyocr_worker = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                try:
                    if proc.stdin is not None:
                        proc.stdin.close()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2)
        except Exception as exc:
            log.debug("EasyOCR worker: ошибка остановки: %s", exc)
        finally:
            for stream in (proc.stdin, proc.stdout):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass

    def _easyocr_worker_read(self, image_path: str) -> Optional[str]:
        if self._easyocr_worker_disabled:
            return None
        python = self._easyocr_python()
        if not python:
            return None
        proc = self._easyocr_worker
        if proc is None or proc.poll() is not None:
            proc = self._start_easyocr_worker(python, self._easyocr_environment())
            if proc is None:
                return None
        try:
            proc.stdin.write(os.path.abspath(image_path) + "\n")
            proc.stdin.flush()
            answers: queue.Queue = queue.Queue(maxsize=1)

            def read_answer():
                try:
                    answers.put(("line", proc.stdout.readline()))
                except Exception as exc:
                    answers.put(("error", exc))

            threading.Thread(target=read_answer, name="preop-easyocr-stdout",
                             daemon=True).start()
            try:
                kind, payload = answers.get(timeout=self.EASYOCR_TIMEOUT)
            except queue.Empty:
                log.warning("EasyOCR worker: превышен таймаут %s сек (%s)",
                            self.EASYOCR_TIMEOUT, os.path.basename(image_path))
                self._stop_easyocr_worker()
                self._easyocr_worker_disabled = True
                return None
            if kind == "error":
                raise payload
            line = payload
            if not line:
                raise RuntimeError("процесс закрыл канал")
            response = json.loads(line)
            if not response.get("ok"):
                log.warning("EasyOCR worker не прочитал %s: %s",
                            os.path.basename(image_path), response.get("error"))
                return ""
            self.stats["easyocr_worker_pages"] += 1
            return self._rapidocr_clean_text(str(response.get("text") or ""))
        except Exception as exc:
            log.warning("EasyOCR worker недоступен: %s: %s", type(exc).__name__, exc)
            self._stop_easyocr_worker()
            self._easyocr_worker_disabled = True
            return None

    def _easyocr_candidates(self, pdf, page_indices: List[int]) -> Dict[int, str]:
        """Четвёртое независимое чтение EasyOCR — только для остаточных споров.

        Запускается после PaddleOCR и только когда RapidOCR/Paddle остановлены:
        модель занимает порядка 1,3 ГБ RSS, поэтому одновременно с другими
        тяжёлыми OCR-процессами не работает и получает не более 2 страниц.
        """
        results: Dict[int, str] = {}
        if (self._easyocr_unavailable or not page_indices
                or not self._easyocr_reader_enabled() or not self._easyocr_python()):
            return results
        total = len(page_indices)
        self._emit("log", level="info", stage="ЧЕТВЁРТОЕ ЧТЕНИЕ OCR",
                   message=f"{self._current_name}: EasyOCR проверяет страниц: {total}")
        try:
            with tempfile.TemporaryDirectory(prefix="preop-easyocr-") as tmp:
                for position, index in enumerate(page_indices):
                    self._activity("EasyOCR — четвёртое чтение", position, total,
                                   current_page=index + 1,
                                   message=(f"{self._current_name}: EasyOCR, страница "
                                            f"{index + 1} ({position + 1}/{total})"))
                    text = None
                    try:
                        pix = pdf[index].get_pixmap(matrix=pymupdf.Matrix(2.5, 2.5))
                        image_path = os.path.join(tmp, "page-{}.png".format(index + 1))
                        pix.save(image_path)
                        del pix
                        self._limit_rapidocr_image(
                            image_path, "PREOP_EASYOCR_MAX_SIDE_LEN", 1280)
                        self._release_unused_memory()
                        text = self._easyocr_worker_read(image_path)
                        if text is None:
                            self._easyocr_unavailable = True
                            log.info("EasyOCR недоступен — четвёртый читатель пропущен")
                            break
                        if text:
                            results[index] = text
                        self._activity("EasyOCR — четвёртое чтение", position + 1, total,
                                       current_page=index + 1,
                                       message=(f"{self._current_name}: EasyOCR, страница "
                                                f"{index + 1} проверена"))
                    except Exception as exc:
                        log.warning("EasyOCR, страница %s: %s: %s",
                                    index + 1, type(exc).__name__, exc)
                    finally:
                        if text is not None:
                            # PNG-временник больше не нужен; не держим изображение
                            # 1280 px до конца пачки страниц.
                            try:
                                os.unlink(image_path)
                            except OSError:
                                pass
        except Exception as exc:
            log.warning("EasyOCR: %s: %s", type(exc).__name__, exc)
        self._emit("log", level="info" if results else "warning", stage="ЧЕТВЁРТОЕ ЧТЕНИЕ OCR",
                   message=f"{self._current_name}: EasyOCR прочитал страниц {len(results)} из {total}")
        return results

    def _vlm_candidates(self, pdf, page_indices: List[int]) -> Dict[int, str]:
        """Локальный VLM-аудитор: только при явно настроенном loopback endpoint."""
        results: Dict[int, str] = {}
        if (self._vlm_unavailable or not page_indices
                or not self._vlm_reader_enabled()):
            return results
        total = len(page_indices)
        self._emit("log", level="info", stage="VLM-АУДИТОР",
                   message=f"{self._current_name}: локальный VLM проверяет страниц: {total}")
        try:
            with tempfile.TemporaryDirectory(prefix="preop-vlm-") as tmp:
                for position, index in enumerate(page_indices):
                    self._activity("VLM — локальный аудитор", position, total,
                                   current_page=index + 1,
                                   message=(f"{self._current_name}: VLM, страница "
                                            f"{index + 1} ({position + 1}/{total})"))
                    try:
                        pix = pdf[index].get_pixmap(matrix=pymupdf.Matrix(3, 3))
                        image_path = os.path.join(tmp, "page-{}.png".format(index + 1))
                        pix.save(image_path)
                        del pix
                        self._limit_rapidocr_image(image_path, "PREOP_VLM_MAX_SIDE_LEN", 1600)
                        self._release_unused_memory()
                        text = self._rapidocr_clean_text(vlm_reader.read_page(image_path))
                        if text:
                            results[index] = text
                        self._activity("VLM — локальный аудитор", position + 1, total,
                                       current_page=index + 1,
                                       message=(f"{self._current_name}: VLM, страница "
                                                f"{index + 1} проверена"))
                    except Exception as exc:
                        self._vlm_unavailable = True
                        log.warning("VLM, страница %s: %s: %s",
                                    index + 1, type(exc).__name__, exc)
                        break
        except Exception as exc:
            log.warning("VLM: %s: %s", type(exc).__name__, exc)
        self._emit("log", level="info" if results else "warning", stage="VLM-АУДИТОР",
                   message=f"{self._current_name}: VLM прочитал страниц {len(results)} из {total}")
        return results

    def _ocrmypdf_candidates(self, pdf, page_indices: List[int]) -> Dict[int, str]:
        """Запускает OCRmyPDF по подмножеству страниц и возвращает его текст."""
        results: Dict[int, str] = {}
        if not self._ocrmypdf_fallback_enabled():
            return results
        exe = shutil.which("ocrmypdf")
        if not exe:
            log.info("OCRmyPDF не установлен — резервный проход пропущен")
            return results
        lang = self.settings.ocr_lang if self.settings else "rus+eng"
        timeout = min(3600, max(self.OCRMYPDF_TIMEOUT, 180 * len(page_indices)))
        self._emit("log", level="info", stage="ВТОРОЕ ЧТЕНИЕ OCR",
                   message=(f"{self._current_name}: OCRmyPDF обрабатывает страниц: "
                            f"{len(page_indices)} — это может занять время"))
        self._activity("OCRmyPDF — второе чтение", 0, len(page_indices),
                       message=(f"{self._current_name}: OCRmyPDF обрабатывает "
                                f"страниц: {len(page_indices)}"))
        try:
            with tempfile.TemporaryDirectory(prefix="preop-ocrmypdf-") as tmp:
                source_path = os.path.join(tmp, "pages.pdf")
                output_path = os.path.join(tmp, "ocr.pdf")
                subset = pymupdf.open()
                for index in page_indices:
                    subset.insert_pdf(pdf, from_page=index, to_page=index)
                subset.save(source_path, garbage=3, deflate=True)
                subset.close()
                cmd = [
                    exe, "--quiet", "--force-ocr", "--rotate-pages",
                    "--output-type", "pdf", "--optimize", "0", "--jobs", "1",
                    "--tesseract-timeout", str(self.OCR_TIMEOUT), "-l", lang,
                ]
                if shutil.which("unpaper"):
                    cmd[2:2] = ["--deskew", "--clean"]
                cmd.extend([source_path, output_path])
                env = os.environ.copy()
                env["HOME"] = tmp
                env["XDG_CACHE_HOME"] = os.path.join(tmp, "cache")
                os.makedirs(env["XDG_CACHE_HOME"], exist_ok=True)
                proc = subprocess.run(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    timeout=timeout, env=env, check=False,
                )
                if proc.returncode != 0:
                    detail = (proc.stderr or b"").decode("utf-8", "replace")[-600:]
                    log.warning("OCRmyPDF fallback завершился с кодом %s: %s", proc.returncode, detail)
                    self._emit("log", level="warning", stage="ВТОРОЕ ЧТЕНИЕ OCR",
                               message=f"{self._current_name}: OCRmyPDF завершился с ошибкой")
                    return results
                candidate = pymupdf.open(output_path)
                if len(candidate) != len(page_indices):
                    log.warning("OCRmyPDF fallback вернул %s страниц вместо %s",
                                len(candidate), len(page_indices))
                    candidate.close()
                    return results
                for position, page_index in enumerate(page_indices):
                    text = (candidate[position].get_text("text", sort=True) or "").strip()
                    if text:
                        results[page_index] = text
                candidate.close()
                self._activity("OCRmyPDF — второе чтение", len(page_indices), len(page_indices),
                               message=f"{self._current_name}: OCRmyPDF завершил работу")
                self._emit("log", level="info" if results else "warning",
                           stage="ВТОРОЕ ЧТЕНИЕ OCR",
                           message=(f"{self._current_name}: OCRmyPDF получил текст "
                                    f"со страниц {len(results)} из {len(page_indices)}"))
        except subprocess.TimeoutExpired:
            log.warning("OCRmyPDF fallback: превышен таймаут %s сек", timeout)
            self._emit("log", level="warning", stage="ВТОРОЕ ЧТЕНИЕ OCR",
                       message=f"{self._current_name}: OCRmyPDF превысил таймаут")
        except Exception as exc:
            log.warning("OCRmyPDF fallback: %s: %s", type(exc).__name__, exc)
        return results

    def _record_engine_texts(self, doc: ExtractedDoc, index: int,
                             rapid_text: str = "", ocr_text: str = "",
                             paddle_text: str = "", vlm_text: str = "",
                             mark_rechecked: bool = False, easy_text: str = "") -> bool:
        """Сохраняет чтения всех дополнительных движков отдельно от Tesseract."""
        page = doc.pages[index]
        if page.source == "text_layer":
            return False
        if not isinstance(page.engine_texts, dict):
            page.engine_texts = {}
        changed = False
        for engine, text in (("rapidocr", rapid_text), ("ocrmypdf", ocr_text),
                             ("paddleocr", paddle_text), ("easyocr", easy_text),
                             ("vlm", vlm_text)):
            clean = (text or "").strip()
            if not clean:
                continue
            values = page.engine_texts.setdefault(engine, [])
            if clean not in values:
                values.append(clean)
                changed = True
        if changed and page.page not in doc.secondary_changed_pages:
            doc.secondary_changed_pages.append(page.page)
        if mark_rechecked and page.page not in doc.rechecked_pages:
            doc.rechecked_pages.append(page.page)
        return changed

    def _apply_secondary_page(self, doc: ExtractedDoc, index: int,
                              rapid_text: str, ocr_text: str) -> bool:
        """Устаревший помощник голосования Tesseract; конвейер использует engine_texts."""
        page = doc.pages[index]
        if page.source == "text_layer":
            return False
        if page.page not in doc.rechecked_pages:
            doc.rechecked_pages.append(page.page)
        rapid_ok = self._secondary_text_ok(rapid_text)
        ocr_ok = self._secondary_text_ok(ocr_text)
        if not rapid_ok and not ocr_ok:
            return False
        rapid_text = rapid_text.strip() if rapid_ok else ""
        ocr_text = ocr_text.strip() if ocr_ok else ""
        old_text = (page.text or "").strip()

        # Если Tesseract не дал пригодного основного текста, лучший кандидат
        # второго эшелона становится основным, а Tesseract сохраняется как alt.
        if page.source == "none" or self._cyr_count(old_text) < 10:
            candidates = []
            if rapid_ok:
                candidates.append(("rapid", rapid_text))
            if ocr_ok:
                candidates.append(("ocr", ocr_text))
            source, primary = max(candidates, key=lambda item: self._secondary_quality(item[1]))
            alternatives = []
            for label, value in candidates:
                if label != source and value not in alternatives:
                    alternatives.append(value)
            if old_text and old_text not in alternatives:
                alternatives.append(old_text)
            for previous in (page.alt_text, page.alt2_text):
                if previous and previous not in alternatives and len(alternatives) < 2:
                    alternatives.append(previous)
            doc.pages[index] = PageText(
                page=page.page, text=primary, source="ocr", confidence=None,
                alt_text=alternatives[0] if alternatives else None,
                alt2_text=alternatives[1] if len(alternatives) > 1 else None,
                table_text=page.table_text, skew=page.skew,
                engine_texts=dict(page.engine_texts or {}),
            )
            if all(p.text.strip() for p in doc.pages):
                doc.ocr_error = None
        else:
            # Tesseract что-то прочитал, но уверенность низкая. Оставляем его
            # основным, а оба независимых чтения добавляем для голосования.
            alt, alt2 = page.alt_text, page.alt2_text
            if rapid_ok and ocr_ok:
                if self._secondary_quality(rapid_text) >= self._secondary_quality(ocr_text):
                    alt, alt2 = rapid_text, ocr_text
                else:
                    alt, alt2 = ocr_text, rapid_text
            elif rapid_ok:
                alt = rapid_text
            elif ocr_ok:
                alt2 = ocr_text
            doc.pages[index] = PageText(
                page=page.page, text=page.text, source=page.source,
                confidence=page.confidence, alt_text=alt, alt2_text=alt2,
                table_text=page.table_text, skew=page.skew,
                engine_texts=dict(page.engine_texts or {}),
            )
        doc.secondary_changed_pages.append(page.page)
        log.info("Второй эшелон OCR: страница %s — RapidOCR=%s, OCRmyPDF=%s",
                 page.page, rapid_ok, ocr_ok)
        return True

    def _recheck_pdf_pages(self, doc: ExtractedDoc, pdf, page_indices: List[int],
                           ocr_all: bool = False, allow_paddle: bool = True):
        pending = [i for i in page_indices if (i + 1) not in doc.rechecked_pages]
        if not pending:
            return 0
        self._emit("log", level="info", stage="ПЕРЕПРОВЕРА OCR",
                   message=(f"{doc.name}: независимая проверка страниц — "
                            f"{', '.join(str(i + 1) for i in pending)}"))
        need_rapid = [i for i in pending
                      if not (doc.pages[i].engine_texts or {}).get("rapidocr")]
        self._release_unused_memory()
        if need_rapid:
            rapid_started = time.perf_counter()
            try:
                rapid = self._rapidocr_candidates(pdf, need_rapid)
            finally:
                self.stats["rapidocr_seconds"] += time.perf_counter() - rapid_started
                self.stats["rapidocr_pages"] += len(need_rapid)
        else:
            rapid = {}
        self._release_unused_memory()
        need_paddle = ([i for i in pending
                        if not (doc.pages[i].engine_texts or {}).get("paddleocr")]
                       if (allow_paddle and self._paddleocr_reader_enabled()
                           and not self._paddleocr_unavailable)
                       else [])
        if need_paddle:
            # На VPS 2 ГБ RapidOCR worker и модели PaddleOCR одновременно не
            # помещаются: освобождаем RapidOCR перед запуском PaddleOCR.
            self._stop_rapidocr_worker()
            self._release_unused_memory()
            paddle_started = time.perf_counter()
            try:
                paddle = self._paddleocr_candidates(pdf, need_paddle)
            finally:
                self.stats["paddleocr_seconds"] += time.perf_counter() - paddle_started
                self.stats["paddleocr_pages"] += len(need_paddle)
                self._stop_paddleocr_worker()
                self._release_unused_memory()
        else:
            paddle = {}
        self._release_unused_memory()
        need_vlm = ([i for i in pending
                     if not (doc.pages[i].engine_texts or {}).get("vlm")]
                    if self._vlm_reader_enabled() and not self._vlm_unavailable else [])
        if need_vlm:
            vlm_started = time.perf_counter()
            try:
                vlm = self._vlm_candidates(pdf, need_vlm)
            finally:
                self.stats["vlm_seconds"] += time.perf_counter() - vlm_started
                self.stats["vlm_pages"] += len(need_vlm)
        else:
            vlm = {}
        self._release_unused_memory()
        # OCRmyPDF — только резерв, когда RapidOCR не дал текста: на 1 vCPU
        # полный проход стоит десятки секунд и в рабочем отчёте не добавил
        # ни одного подтверждённого значения.
        ocr_pages = [i for i in pending
                     if not (rapid.get(i) or "").strip()
                     and (ocr_all or doc.pages[i].source == "none"
                          or self._is_poor(doc.pages[i]))]
        if ocr_pages:
            ocr_started = time.perf_counter()
            try:
                ocr = self._ocrmypdf_candidates(pdf, ocr_pages)
            finally:
                self.stats["ocrmypdf_seconds"] += time.perf_counter() - ocr_started
                self.stats["ocrmypdf_pages"] += len(ocr_pages)
        else:
            ocr = {}
        changed = 0
        for index in pending:
            page = doc.pages[index]
            if self._record_engine_texts(
                    doc, index, rapid.get(index, ""), ocr.get(index, ""),
                    paddle.get(index, ""), vlm.get(index, "")):
                changed += 1
            if (ocr_all or page.source == "none" or self._is_poor(page)) \
                    and page.page not in doc.rechecked_pages:
                doc.rechecked_pages.append(page.page)
        self._emit("log", level="success" if changed else "warning",
                   stage="ПЕРЕПРОВЕРА OCR",
                   message=(f"{doc.name}: проверено страниц {len(pending)}, "
                            f"получено независимых чтений для {changed}"))
        return changed

    def recheck_pages(self, doc: ExtractedDoc, data: bytes, pages: List[int],
                      progress: Optional[Callable[[dict], None]] = None,
                      allow_paddle: bool = True) -> bool:
        """Повторно проверяет указанные страницы документа после первого разбора.

        Используется оркестратором, когда Tesseract прочитал страницу с нормальной
        уверенностью, но конкретные показатели остались «Не распознано».
        """
        pending = []
        for number in pages:
            index = int(number) - 1
            if (0 <= index < len(doc.pages)
                    and (index + 1) not in doc.rechecked_pages
                    and doc.pages[index].source == "ocr"):
                pending.append(index)
        if not pending:
            return False
        before = sum(len(values) for page in doc.pages
                     for values in (page.engine_texts or {}).values())
        before_changed = len(doc.secondary_changed_pages)
        previous = self._progress
        if progress is not None:
            self._progress = progress
        try:
            if data[:4] == b"%PDF" and pymupdf:
                pdf = pymupdf.open(stream=data, filetype="pdf")
                self._recheck_pdf_pages(doc, pdf, pending, ocr_all=True,
                                        allow_paddle=allow_paddle)
                pdf.close()
            elif data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n":
                self._recheck_image_pages(doc, data, pending)
        except Exception as exc:
            log.warning("Повторная OCR-проверка: %s: %s", type(exc).__name__, exc)
        finally:
            self._progress = previous
        after = sum(len(values) for page in doc.pages
                    for values in (page.engine_texts or {}).values())
        return after > before or len(doc.secondary_changed_pages) > before_changed

    def enrich_paddleocr_pages(self, doc: ExtractedDoc, data: bytes,
                               pages: List[int]) -> int:
        """Прочитать PaddleOCR только выбранные 1-based страницы PDF.

        Запускается оркестратором после первого разбора, когда уже известно,
        на каких страницах есть неподтверждённые/спорные показатели.
        """
        if (not pages or not self._paddleocr_reader_enabled()
                or self._paddleocr_unavailable or data[:4] != b"%PDF" or not pymupdf):
            return 0
        pending = []
        for number in pages:
            index = int(number) - 1
            if not 0 <= index < len(doc.pages):
                continue
            page = doc.pages[index]
            if (page.source in ("ocr", "none")
                    and not (page.engine_texts or {}).get("paddleocr")):
                pending.append(index)
        if not pending:
            return 0
        pdf = pymupdf.open(stream=data, filetype="pdf")
        # Низкая память: RapidOCR worker не должен жить одновременно с PaddleOCR.
        self._stop_rapidocr_worker()
        self._release_unused_memory()
        started = time.perf_counter()
        try:
            results = self._paddleocr_candidates(pdf, pending)
        finally:
            self.stats["paddleocr_seconds"] += time.perf_counter() - started
            self.stats["paddleocr_pages"] += len(pending)
            self._stop_paddleocr_worker()
            self._release_unused_memory()
            pdf.close()
        changed = 0
        for index, text in results.items():
            if self._record_engine_texts(doc, index, paddle_text=text):
                changed += 1
        return changed

    def enrich_easyocr_pages(self, doc: ExtractedDoc, data: bytes,
                             pages: List[int]) -> int:
        """Четвёртое чтение EasyOCR только для оставшихся спорных страниц.

        Запускается после PaddleOCR. RapidOCR/PaddleOCR worker к этому моменту
        уже остановлены; EasyOCR работает в отдельном процессе и получает
        максимум две страницы. На 1 vCPU это ограничивает и время, и пиковую
        память (около 1,3 ГБ RSS у процесса EasyOCR).
        """
        if (not pages or not self._easyocr_reader_enabled()
                or self._easyocr_unavailable or not self._easyocr_python()):
            return 0
        pending = []
        for number in pages:
            index = int(number) - 1
            if not 0 <= index < len(doc.pages):
                continue
            page = doc.pages[index]
            if (page.source in ("ocr", "none")
                    and not (page.engine_texts or {}).get("easyocr")):
                pending.append(index)
        if not pending:
            return 0
        # Тяжёлые OCR-процессы не должны пересекаться по памяти.
        self._stop_rapidocr_worker()
        self._stop_paddleocr_worker()
        self._release_unused_memory()
        if data[:4] == b"%PDF" and pymupdf:
            pdf = pymupdf.open(stream=data, filetype="pdf")
            started = time.perf_counter()
            try:
                results = self._easyocr_candidates(pdf, pending)
            finally:
                self.stats["easyocr_seconds"] += time.perf_counter() - started
                self.stats["easyocr_pages"] += len(pending)
                self._stop_easyocr_worker()
                self._release_unused_memory()
                pdf.close()
            changed = 0
            for index, text in results.items():
                if self._record_engine_texts(doc, index, easy_text=text):
                    changed += 1
            return changed
        is_jpeg = data[:3] == b"\xff\xd8\xff"
        is_png = data[:8] == b"\x89PNG\r\n\x1a\n"
        if not (is_jpeg or is_png) or pending != [0]:
            return 0
        started = time.perf_counter()
        changed = 0
        try:
            with tempfile.TemporaryDirectory(prefix="preop-easyocr-image-") as tmp:
                try:
                    from PIL import Image as _EasyImage
                    image_path = os.path.join(tmp, "page-1.png")
                    with _EasyImage.open(_io.BytesIO(data)) as image:
                        image = image.convert("RGB")
                        image.thumbnail((1280, 1280), _EasyImage.Resampling.LANCZOS)
                        image.save(image_path, format="PNG")
                    self._release_unused_memory()
                    text = self._easyocr_worker_read(image_path)
                    if text is None:
                        self._easyocr_unavailable = True
                    elif self._record_engine_texts(doc, 0, easy_text=text):
                        changed = 1
                except Exception as exc:
                    log.warning("EasyOCR, изображение: %s: %s", type(exc).__name__, exc)
        finally:
            self.stats["easyocr_seconds"] += time.perf_counter() - started
            self.stats["easyocr_pages"] += 1
            self._stop_easyocr_worker()
            self._release_unused_memory()
        return changed

    def _recheck_image_pages(self, doc: ExtractedDoc, data: bytes, page_indices: List[int]):
        if page_indices != [0]:
            return
        page = doc.pages[0]
        if page.source == "text_layer":
            return
        texts = page.engine_texts or {}
        need_rapid = self._rapidocr_fallback_enabled() and not texts.get("rapidocr")
        need_paddle = (self._paddleocr_reader_enabled() and not self._paddleocr_unavailable
                       and not texts.get("paddleocr"))
        need_vlm = (self._vlm_reader_enabled() and not self._vlm_unavailable
                    and not texts.get("vlm"))
        if not (need_rapid or need_paddle or need_vlm):
            if page.page not in doc.rechecked_pages:
                doc.rechecked_pages.append(page.page)
            return
        rapid_text = paddle_text = vlm_text = ""
        try:
            with tempfile.TemporaryDirectory(prefix="preop-extra-ocr-") as tmp:
                image = Image.open(_io.BytesIO(data)).convert("RGB")
                if need_rapid:
                    rapid_started = time.perf_counter()
                    try:
                        image_path = os.path.join(tmp, "rapid-page-1.png")
                        image.save(image_path, format="PNG")
                        self._limit_rapidocr_image(image_path)
                        env = self._rapidocr_environment()
                        exe = self._rapidocr_executable()
                        rapid_text = self._rapidocr_read_page(exe, image_path, tmp, env)
                    except Exception as exc:
                        log.warning("RapidOCR для изображения: %s: %s", type(exc).__name__, exc)
                    finally:
                        self.stats["rapidocr_seconds"] += time.perf_counter() - rapid_started
                        self.stats["rapidocr_pages"] += 1
                if need_paddle:
                    self._stop_rapidocr_worker()
                    self._release_unused_memory()
                    paddle_started = time.perf_counter()
                    try:
                        image_path = os.path.join(tmp, "paddle-page-1.png")
                        image.save(image_path, format="PNG")
                        self._limit_rapidocr_image(
                            image_path, "PREOP_PADDLEOCR_MAX_SIDE_LEN", 960)
                        text = self._paddleocr_read_page(image_path)
                        if text is None:
                            self._paddleocr_unavailable = True
                            log.info("PaddleOCR недоступен для изображения")
                        else:
                            paddle_text = text
                    except Exception as exc:
                        log.warning("PaddleOCR для изображения: %s: %s",
                                    type(exc).__name__, exc)
                    finally:
                        self.stats["paddleocr_seconds"] += time.perf_counter() - paddle_started
                        self.stats["paddleocr_pages"] += 1
                        self._stop_paddleocr_worker()
                        self._release_unused_memory()
                if need_vlm:
                    vlm_started = time.perf_counter()
                    try:
                        image_path = os.path.join(tmp, "vlm-page-1.png")
                        image.save(image_path, format="PNG")
                        self._limit_rapidocr_image(image_path, "PREOP_VLM_MAX_SIDE_LEN", 1600)
                        vlm_text = self._rapidocr_clean_text(vlm_reader.read_page(image_path))
                    except Exception as exc:
                        self._vlm_unavailable = True
                        log.warning("VLM для изображения: %s: %s", type(exc).__name__, exc)
                    finally:
                        self.stats["vlm_seconds"] += time.perf_counter() - vlm_started
                        self.stats["vlm_pages"] += 1
            self._record_engine_texts(doc, 0, rapid_text=rapid_text,
                                      paddle_text=paddle_text, vlm_text=vlm_text,
                                      mark_rechecked=True)
        except Exception as exc:
            log.warning("Дополнительные OCR-движки для изображения: %s: %s",
                        type(exc).__name__, exc)

    # ---------- Изображение ----------
    def _from_image(self, name: str, data: bytes) -> ExtractedDoc:
        doc = ExtractedDoc(name=name)
        self._emit("log", level="info", stage="ИЗВЛЕЧЕНИЕ",
                   message=f"{name}: изображение, запускаю OCR Tesseract")
        self._activity("OCR Tesseract", 0, 1, current_page=1,
                       message=f"{name}: OCR изображения")
        pt = self._image_to_page(1, data)
        if pt:
            doc.pages.append(pt)
            conf = (f", уверенность {pt.confidence:.0f}%" if pt.confidence is not None else "")
            self._emit("log", level="success", stage="OCR TESSERACT",
                       message=f"{name}: изображение распознано{conf}")
            self._recheck_image_pages(doc, data, [0])
        else:
            doc.error = "Не удалось распознать изображение"
            self._emit("log", level="warning", stage="OCR TESSERACT",
                       message=f"{name}: не удалось распознать изображение")
        self._activity("OCR Tesseract", 1, 1, current_page=1,
                       message=f"{name}: первичный OCR изображения завершён")
        return doc

    def _image_to_page(self, page_num: int, img_bytes: bytes) -> Optional[PageText]:
        self._last_ocr_error = None
        if not pytesseract:
            self._last_ocr_error = "pytesseract не установлен (pip install pytesseract)"
            log.error(self._last_ocr_error)
            return None
        try:
            image = Image.open(_io.BytesIO(img_bytes))
            # Ориентация: снимки часто приходят боком — определяем через OSD
            image = self._auto_orient(image)
            gray = prepare_gray(image)
            clean = remove_table_lines(gray)
            # Основное чтение: страница без линий таблицы, режим psm 6 (таблицы бланков)
            best = self._ocr_pil(clean, page_num, psm=6)
            if (self._min_accept_confidence is not None
                    and (best is None or (best.confidence or 0) < self._min_accept_confidence)):
                # Первый, более быстрый проход 180 dpi: не тратим на него
                # повороты/дополнительные чтения, а сразу перечитываем в 216 dpi.
                return best
            # Слабый результат — пробуем повороты (запасной путь, если OSD не справился)
            if self._is_poor(best) and not self._osd_valid:
                for angle in (90, 180, 270):
                    g2 = prepare_gray(image.rotate(angle, expand=True))
                    c2 = remove_table_lines(g2)
                    self.stats["tesseract_rotation_calls"] += 1
                    cand = self._ocr_pil(c2, page_num, psm=6)
                    if cand is not None and self._better(cand, best):
                        best, gray, clean = cand, g2, c2
            # Нетабличные страницы (лента ЭКГ, заключения): psm 6 дает мусор,
            # автоматическая разметка psm 3 читает их лучше
            if best is None or (best.confidence or 0) < 60:
                self.stats["tesseract_psm3_calls"] += 1
                cand = self._ocr_pil(gray, page_num, psm=3)
                if cand is not None and (best is None or (cand.confidence or 0) > (best.confidence or 0)):
                    best = cand
            if best is not None and not best.text.strip():
                self._last_ocr_error = "OCR выполнен, но текст не получен"
                return None
            if best is not None:
                best.skew = getattr(gray, "_skew", None)
                lang = self.settings.ocr_lang if self.settings else "rus+eng"
                primary_conf = best.confidence or 0
                confident = (primary_conf >= self.HIGH_CONFIDENCE
                             and self._cyr_count(best.text or "") >= self.HIGH_CONF_CYR
                             and len((best.text or "").strip()) >= 80)
                if confident:
                    # Уверенный первичный текст уже содержит основной сигнал.
                    # Для бланка пробуем таблицу как второе независимое чтение;
                    # если таблицы нет — одно чтение без удаления линий.
                    # Третий/четвёртый полные проходы оставляем только слабым
                    # страницам: именно они дают основной выигрыш по времени.
                    table_text = None
                    try:
                        timg = table_rows_image(gray)
                        if timg is not None:
                            self.stats["tesseract_table_calls"] += 1
                            table_text = pytesseract.image_to_string(
                                timg, lang=lang, config="--psm 6", timeout=self.OCR_TIMEOUT)
                            best.table_text = table_text
                    except Exception as e:
                        log.warning("Чтение таблицы по ячейкам не выполнено: %s", e)
                    table_good = (self._secondary_text_ok(table_text or "")
                                  and len((table_text or "").strip()) >= 0.5 * len(best.text.strip()))
                    if not table_good:
                        self.stats["tesseract_plain_calls"] += 1
                        plain = self._ocr_pil(gray, page_num, psm=6)
                        if plain is not None and plain.text.strip():
                            if (plain.confidence or 0) > (best.confidence or 0) + 2:
                                table_text_keep = getattr(best, "table_text", None)
                                plain.skew = best.skew
                                best, plain = plain, best
                                best.table_text = table_text_keep
                            best.alt_text = plain.text
                    return best
                # Чтение без удаления линий. На чистых сканах (например, бланки
                # «Инвитро» с линиями под каждой строкой) стирание линий задевает
                # цифры: «5.2» -> «65.2», «138» -> «BB». Основным становится
                # чтение с большей уверенностью, второе идет в голосование.
                self.stats["tesseract_plain_calls"] += 1
                plain = self._ocr_pil(gray, page_num, psm=6)
                if plain is not None and plain.text.strip():
                    if (plain.confidence or 0) > (best.confidence or 0) + 2:
                        plain.skew = best.skew
                        best, plain = plain, best
                    best.alt_text = plain.text
                # Ещё одно чтение с бинаризацией дорого на 1 vCPU. Оставляем
                # возможность включить его для сложных сканов через env.
                if os.getenv("PREOP_TESSERACT_ALT2", "0").strip().lower() in (
                        "1", "true", "yes", "on"):
                    try:
                        self.stats["tesseract_alt2_calls"] += 1
                        best.alt2_text = pytesseract.image_to_string(
                            clean.point(lambda v: 0 if v < 170 else 255),
                            lang=lang, config="--psm 6", timeout=self.OCR_TIMEOUT)
                    except Exception as e:
                        log.warning("Чтение после бинаризации не выполнено: %s", e)
                # Чтение таблицы по ячейкам: таблицу режем по линиям и собираем
                # строки «показатель  значение  единицы  референс» заново. Так значение
                # не «съезжает» в соседнюю строку, если строки бланка перекошены.
                try:
                    timg = table_rows_image(gray)
                    if timg is not None:
                        self.stats["tesseract_table_calls"] += 1
                        best.table_text = pytesseract.image_to_string(
                            timg, lang=lang, config="--psm 6", timeout=self.OCR_TIMEOUT)
                except Exception as e:
                    log.warning("Чтение таблицы по ячейкам не выполнено: %s", e)
            return best
        except Exception as e:
            self._last_ocr_error = f"{type(e).__name__}: {e}"
            log.error("OCR ошибка: %s", e)
            return None

    def _auto_orient(self, image):
        """Разворот по данным OSD (Tesseract сам определяет угол скана)."""
        try:
            # Пакет сканов обычно имеет одну ориентацию. OSD для каждой страницы
            # — отдельный запуск Tesseract; повторяем его только если первый
            # результат не получен. Страницу с другой ориентацией поймает
            # существующий перебор поворотов для слабого чтения.
            if self._osd_valid:
                rot = self._osd_rotation
            else:
                osd = pytesseract.image_to_osd(image, output_type=pytesseract.Output.DICT, timeout=15)
                rot = int(osd.get("rotate") or 0)
                self._osd_rotation = rot
                self._osd_valid = True
            if rot:
                # OSD дает градусы ПО часовой, PIL крутит ПРОТИВ часовой
                return image.rotate(-rot, expand=True)
        except Exception as e:
            log.debug("OSD недоступен: %s", e)
        return image

    @staticmethod
    def _is_poor(pt: Optional[PageText]) -> bool:
        """Слабое распознавание: мало кириллицы и низкая уверенность.

        Русские документы при верной ориентации дают много кириллицы;
        снятый боком скан читается как бессмыслица (латиница-двойники).
        """
        if pt is None:
            return True
        cyr = TextExtractor._cyr_count(pt.text or "")
        conf = pt.confidence or 0
        # Высокая уверенность без кириллицы (латиница/цифры) — не повод крутить страницу
        return conf < 65 or (cyr < 10 and conf < 80)

    @staticmethod
    def _cyr_count(text: str) -> int:
        return sum(1 for ch in text if "\u0400" <= ch <= "\u04FF")

    @staticmethod
    def _better(a: PageText, b: Optional[PageText]) -> bool:
        """a лучше b: больше кириллицы, при равенстве — выше уверенность."""
        def score(pt):
            return (TextExtractor._cyr_count(pt.text or ""), pt.confidence or 0)
        if b is None:
            return True
        # поворот с заметно меньшей уверенностью — мусор, даже если в нем есть кириллица
        if (a.confidence or 0) + 10 < (b.confidence or 0):
            return False
        return score(a) > score(b)

    def _ocr_pil(self, image, page_num: int, psm: int = 6) -> Optional[PageText]:
        """OCR одного изображения (PIL), с восстановлением строк."""
        try:
            # Данные по словам: текст + уверенность каждого слова
            data = pytesseract.image_to_data(
                image, lang=self.settings.ocr_lang if self.settings else "rus+eng",
                output_type=pytesseract.Output.DICT,
                config=f"--psm {psm}",
                timeout=self.OCR_TIMEOUT,
            )
            words, confs = [], []
            for w, c in zip(data["text"], data["conf"]):
                w = (w or "").strip()
                if not w:
                    continue
                words.append(w)
                try:
                    ci = float(c)
                    if ci >= 0:
                        confs.append(ci)
                except (TypeError, ValueError):
                    pass
            # Восстанавливаем строки по координатам pytesseract (block/par/line)
            lines: Dict[tuple, list] = {}
            for w, b, p, ln, top in zip(data["text"], data["block_num"],
                                        data["par_num"], data["line_num"], data["top"]):
                w = (w or "").strip()
                if not w:
                    continue
                key = (int(b), int(p), int(ln))
                lines.setdefault(key, []).append((int(top), w))
            ordered = sorted(lines.items(), key=lambda kv: kv[1][0][0])
            text = "\n".join(" ".join(w for _, w in ws) for _, ws in ordered)
            conf = sum(confs) / len(confs) if confs else None
            return PageText(page=page_num, text=text, source="ocr", confidence=conf)
        except Exception as e:
            self._last_ocr_error = f"{type(e).__name__}: {e}"
            log.error("OCR ошибка: %s", e)
            return None


# ----------------------------------------------------------------------------
# Предобработка сканов (только Pillow, без OpenCV — работает на любом Python)
# ----------------------------------------------------------------------------
def _dark_profile(img, axis: int):
    """Средняя «темнота» строк (axis=0) или столбцов (axis=1)."""
    from PIL import ImageOps as _ops
    w, h = img.size
    inv = _ops.invert(img)
    return list(inv.resize((1, h) if axis == 0 else (w, 1), Image.BOX).getdata())


def estimate_skew(gray, max_angle: float = 5.0) -> float:
    """Угол наклона скана по линиям таблицы/строк текста (градусы для PIL.rotate)."""
    small = gray.copy()
    small.thumbnail((1200, 1200))
    bw = small.point(lambda v: 0 if v < 160 else 255)
    w, h = bw.size

    def score(a):
        r = bw.rotate(a, fillcolor=255).crop((int(w * .05), int(h * .05), int(w * .95), int(h * .95)))
        p = sorted(_dark_profile(r, 0))
        return sum(p[-10:])

    steps = [a / 2 for a in range(int(-max_angle * 2), int(max_angle * 2) + 1)]
    coarse = max((score(a), -abs(a), a) for a in steps)[2]
    fine = max((score(coarse + d / 10), -abs(coarse + d / 10), coarse + d / 10) for d in range(-5, 6))[2]
    return round(fine, 2)


def prepare_gray(image):
    """Оттенки серого + контраст + выравнивание наклона."""
    from PIL import ImageOps as _ops
    gray = _ops.autocontrast(_ops.grayscale(image))
    try:
        angle = estimate_skew(gray)
    except Exception:
        angle = 0.0
    if abs(angle) >= 0.3:
        gray = gray.rotate(angle, fillcolor=255, resample=Image.BICUBIC)
    gray._skew = angle
    return gray


def remove_table_lines(gray):
    """Стирает длинные горизонтальные и вертикальные линии таблицы."""
    w, h = gray.size
    bw = gray.point(lambda v: 0 if v < 140 else 255)
    out = gray.copy()
    px, bpx = out.load(), bw.load()
    # Нижняя граница длины: на маленьких изображениях не стирать штрихи букв
    for length, horizontal in ((max(int(w * 0.15), 150), True), (max(int(h * 0.04), 60), False)):
        outer, inner = (h, w) if horizontal else (w, h)
        for o in range(outer):
            run = 0
            for i in range(inner + 1):
                dark = i < inner and bpx[(i, o) if horizontal else (o, i)] == 0
                if dark:
                    run += 1
                    continue
                if run >= length:
                    for j in range(i - run, i):
                        px[(j, o) if horizontal else (o, j)] = 255
                run = 0
    return out


# ---------------------------------------------------------------------------
# Чтение таблицы по ячейкам (только PIL)
# ---------------------------------------------------------------------------
def _line_segments(gray, thr: int = 140):
    """Горизонтальные (y, x0, x1) и вертикальные (x, y0, y1) отрезки линий."""
    w, h = gray.size
    b = gray.point(lambda v: 0 if v < thr else 255).load()
    hl, vl = max(int(w * 0.06), 80), max(int(h * 0.012), 25)
    H, V = [], []
    for y in range(h):
        run = 0
        for x in range(w + 1):
            if x < w and b[x, y] == 0:
                run += 1
                continue
            if run >= hl:
                H.append((y, x - run, x - 1))
            run = 0
    for x in range(w):
        run = 0
        for y in range(h + 1):
            if y < h and b[x, y] == 0:
                run += 1
                continue
            if run >= vl:
                V.append((x, y - run, y - 1))
            run = 0
    return H, V


def _cluster(vals, tol):
    out = []
    for v in sorted(vals):
        if out and v - out[-1][-1] <= tol:
            out[-1].append(v)
        else:
            out.append([v])
    return [sum(c) / len(c) for c in out]


def table_rows_image(gray):
    """Собирает изображение, где каждая строка таблицы — одна строка текста.

    Возвращает None, если сетка таблицы не найдена (меньше 3 столбцов или 3 строк).
    """
    w, h = gray.size
    H, V = _line_segments(gray)
    vx = {}
    for x, y0, y1 in V:
        vx[x] = vx.get(x, 0) + (y1 - y0)
    xs = _cluster([x for x, l in vx.items() if l > h * 0.05], 6)
    cols = [(xs[i], xs[i + 1]) for i in range(len(xs) - 1) if xs[i + 1] - xs[i] > 40]
    if len(cols) < 2:
        return None

    def col_lines(a, b):
        xc = (a + b) / 2
        return _cluster([y for y, x0, x1 in H if x0 <= xc <= x1 and x1 - x0 >= (b - a) * 0.6], 5)

    lines = [col_lines(a, b) for a, b in cols]
    ref = lines[0]
    if len(ref) < 4:
        return None

    def near(ys, y):
        c = min(ys, key=lambda v: abs(v - y)) if ys else None
        return c if c is not None and abs(c - y) <= 15 else y

    rows = []
    for k in range(len(ref) - 1):
        y0, y1 = ref[k], ref[k + 1]
        if y1 - y0 < 20:
            continue
        cells = []
        for (a, b), ys in zip(cols, lines):
            cy0, cy1 = near(ys, y0), near(ys, y1)
            if cy1 - cy0 < 15:
                cy0, cy1 = y0, y1
            cells.append(gray.crop((int(a) + 6, int(cy0) + 5, int(b) - 5, int(cy1) - 4)))
        rows.append(cells)
    if len(rows) < 3:
        return None
    gap = 70
    width = sum(c.size[0] for c in rows[0]) + gap * len(cols) + 40
    height = sum(max(c.size[1] for c in r) + 24 for r in rows) + 40
    out = Image.new("L", (width, height), 255)
    y = 20
    for r in rows:
        x, rh = 20, max(c.size[1] for c in r)
        for c in r:
            out.paste(c, (x, y + (rh - c.size[1]) // 2))
            x += c.size[0] + gap
        y += rh + 24
    return remove_table_lines(out)
