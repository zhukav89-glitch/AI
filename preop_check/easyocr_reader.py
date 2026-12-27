# -*- coding: utf-8 -*-
"""Необязательный локальный OCR-читатель EasyOCR (rus+eng), только CPU.

Модуль рассчитан на запуск из отдельного окружения ``/opt/easyocr-venv``:
в основном окружении приложения PyTorch/EasyOCR не устанавливаются. Модели
заранее загружены в ``/opt/easyocr-models``; сетевые вызовы при распознавании
не выполняются.

Использование:
    easyocr_reader.py IMAGE
    easyocr_reader.py --worker   # JSON-строки по stdin/stdout
"""
import json
import os
import sys
import threading

from rapid_reader import group_rows

_engine = None
_engine_lock = threading.Lock()
_worker_lock_fh = None


class EasyReaderUnavailable(RuntimeError):
    """EasyOCR не установлен или не смог загрузить локальные модели."""


def _get_engine():
    global _engine, _worker_lock_fh
    if _engine is not None:
        return _engine
    with _engine_lock:
        if _engine is not None:
            return _engine
        try:
            # Один EasyOCR-процесс на VPS: его модель занимает ~1,3 ГБ RSS.
            # flock автоматически снимается ядром при завершении/падении worker.
            if os.name == "posix":
                import fcntl
                lock_path = os.getenv("PREOP_EASYOCR_LOCK") or os.path.join(
                    os.getenv("HOME", "/tmp"), "easyocr-worker.lock")
                _worker_lock_fh = open(lock_path, "a+", encoding="utf-8")
                fcntl.flock(_worker_lock_fh.fileno(), fcntl.LOCK_EX)
            # На VPS один vCPU и ограниченная память: библиотека не должна
            # создавать соревнующиеся потоки OpenMP/ATen.
            os.environ.setdefault("OMP_NUM_THREADS", "1")
            os.environ.setdefault("MKL_NUM_THREADS", "1")
            import torch
            torch.set_num_threads(max(1, int(os.getenv("PREOP_EASYOCR_THREADS", "1"))))
            try:
                torch.set_num_interop_threads(1)
            except (AttributeError, RuntimeError):
                pass
            import easyocr
            models = os.getenv("PREOP_EASYOCR_MODELS", "/opt/easyocr-models")
            if not os.path.isdir(models):
                raise EasyReaderUnavailable(
                    f"каталог локальных моделей EasyOCR не найден: {models}")
            _engine = easyocr.Reader(
                ["ru", "en"],
                gpu=False,
                model_storage_directory=models,
                download_enabled=False,
                verbose=False,
            )
        except EasyReaderUnavailable:
            raise
        except Exception as exc:
            raise EasyReaderUnavailable(
                f"EasyOCR не инициализирован: {type(exc).__name__}: {exc}") from exc
    return _engine


def _min_confidence() -> float:
    try:
        return max(0.0, min(1.0, float(os.getenv("PREOP_EASYOCR_MIN_CONFIDENCE", "0.30"))))
    except ValueError:
        return 0.30


def read_page(image) -> str:
    """Распознать путь к изображению и собрать боксы в строки по y-координате."""
    engine = _get_engine()
    threshold = _min_confidence()
    try:
        raw = engine.readtext(
            image,
            detail=1,
            paragraph=False,
            batch_size=1,
            workers=0,
            mag_ratio=1.0,
            canvas_size=2560,
            decoder="greedy",
            beamWidth=1,
        )
    except TypeError:
        # На случай изменения сигнатуры readtext в другой версии EasyOCR.
        raw = engine.readtext(image, detail=1, paragraph=False)
    lines = []
    for item in raw or []:
        try:
            box, text, confidence = item
            confidence = float(confidence)
            text = str(text or "").strip()
        except (TypeError, ValueError):
            continue
        if text and confidence >= threshold:
            lines.append((box, text))
    if not lines:
        return ""
    try:
        return group_rows([box for box, _ in lines], [text for _, text in lines])
    except (TypeError, ValueError, IndexError):
        return "\n".join(text for _, text in lines)


def _serve_worker() -> int:
    """Долгоживущий процесс из отдельного окружения Python 3.13."""
    protocol = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1)
    # stdout — только JSON-протокол; вывод модели уходит в stderr.
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    for line in sys.stdin:
        path = line.strip()
        if not path:
            continue
        try:
            payload = {"ok": True, "text": read_page(path) or ""}
        except Exception as exc:
            payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        protocol.write(json.dumps(payload, ensure_ascii=False) + "\n")
        protocol.flush()
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        raise SystemExit(_serve_worker())
    if len(sys.argv) != 2:
        raise SystemExit("usage: easyocr_reader.py IMAGE | easyocr_reader.py --worker")
    print(read_page(sys.argv[1]))
