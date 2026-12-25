# -*- coding: utf-8 -*-
"""Необязательный третий OCR-читатель: PaddleOCR, только локальный запуск.

Модуль не входит в обязательные зависимости приложения. Если пакет
``paddleocr`` не установлен, импорт модуля безопасен, а ``read_page`` явно
сообщает об отсутствии движка. Поддерживаются ветки PaddleOCR 2.x (``ocr``)
и 3.x (``predict``); оба варианта возвращают строки бланка, собранные по
координатам ячеек тем же способом, что и RapidOCR.
"""
import json
import os
import sys
import threading

from rapid_reader import group_rows

_engine = None
_engine_lock = threading.Lock()


class PaddleReaderUnavailable(RuntimeError):
    """PaddleOCR установлен, но не смог инициализировать движок."""


def _get_engine():
    global _engine
    if _engine is not None:
        return _engine
    with _engine_lock:
        if _engine is not None:
            return _engine
        from paddleocr import PaddleOCR
        attempts = (
            {"lang": "ru", "use_angle_cls": True, "show_log": False,
             "enable_mkldnn": False, "cpu_threads": 1},
            {"text_detection_model_name": "PP-OCRv5_mobile_det",
             "text_recognition_model_name": "cyrillic_PP-OCRv5_mobile_rec",
             "use_doc_orientation_classify": False, "use_doc_unwarping": False,
             "use_textline_orientation": False,
             "enable_mkldnn": False, "cpu_threads": 1},
            {"lang": "ru", "enable_mkldnn": False, "cpu_threads": 1},
        )
        last_error = None
        for kwargs in attempts:
            try:
                _engine = PaddleOCR(**kwargs)
                break
            except (TypeError, ValueError) as exc:
                last_error = exc
        if _engine is None:
            raise PaddleReaderUnavailable(
                "PaddleOCR не инициализирован: {}".format(last_error or "нет подходящего конструктора"))
    return _engine


def _collect_legacy(node, out):
    """Собрать (box, text) из вложенного результата PaddleOCR 2.x."""
    if isinstance(node, (list, tuple)) and len(node) == 2:
        box, info = node
        if isinstance(info, (list, tuple)) and info and isinstance(info[0], str):
            out.append((box, info[0]))
            return
    if isinstance(node, (list, tuple)):
        for child in node:
            _collect_legacy(child, out)


def _legacy_read(engine, image):
    for call in (lambda: engine.ocr(image, cls=True), lambda: engine.ocr(image)):
        try:
            raw = call()
            break
        except TypeError:
            continue
    else:
        return []
    lines = []
    _collect_legacy(raw, lines)
    return lines


def _box_points(box):
    """Привести прямоугольник [x1,y1,x2,y2] или полигон к четырём точкам."""
    values = list(box)
    if len(values) == 4:
        try:
            x1, y1, x2, y2 = (float(value) for value in values)
            return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]
        except (TypeError, ValueError):
            pass
    if len(values) >= 4:
        try:
            return [[float(point[0]), float(point[1])] for point in values[:4]]
        except (TypeError, ValueError, IndexError):
            pass
    return None


def _result_mapping(result):
    data = result
    if not isinstance(data, dict):
        data = getattr(result, "json", None)
        if callable(data):
            data = data()
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except (TypeError, ValueError):
                data = None
        if not isinstance(data, dict):
            data = getattr(result, "res", None)
    if isinstance(data, dict) and isinstance(data.get("res"), dict):
        data = data["res"]
    return data if isinstance(data, dict) else {}


def _modern_read(engine, image):
    try:
        raw = engine.predict(image)
    except TypeError:
        raw = engine.predict(input=image)
    results = []
    if raw is None:
        return results
    for item in raw:
        data = _result_mapping(item)
        texts = next((data.get(key) for key in ("rec_texts", "rec_text")
                      if data.get(key) is not None), [])
        boxes = next((data.get(key) for key in ("rec_boxes", "rec_polys", "dt_polys", "dt_boxes")
                      if data.get(key) is not None), [])
        boxes, texts = list(boxes), list(texts)
        if not texts:
            continue
        points = []
        for box in boxes[:len(texts)]:
            normalized = _box_points(box)
            if normalized is None:
                points = []
                break
            points.append(normalized)
        if len(points) != len(texts):
            results.extend((None, text) for text in texts)
        else:
            results.extend(zip(points, texts))
    return results


def read_page(image) -> str:
    """Распознать путь/bytes/изображение и вернуть строки, собранные по y-координате."""
    engine = _get_engine()
    lines = []
    if hasattr(engine, "ocr"):
        lines = _legacy_read(engine, image)
    if not lines and hasattr(engine, "predict"):
        lines = _modern_read(engine, image)
    if not lines:
        return ""
    texts = [text for _, text in lines]
    boxes = [box for box, _ in lines]
    if all(box is not None for box in boxes):
        try:
            return group_rows(boxes, texts)
        except (TypeError, ValueError, IndexError):
            pass
    return "\n".join(str(text).strip() for text in texts if str(text).strip())


def _serve_worker() -> int:
    """Долгоживущий процесс для отдельного окружения Python 3.13."""
    protocol = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1)
    # stdout — только JSON-протокол; логи модели уводим в stderr.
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
        raise SystemExit("usage: paddle_reader.py IMAGE | paddle_reader.py --worker")
    print(read_page(sys.argv[1]))
