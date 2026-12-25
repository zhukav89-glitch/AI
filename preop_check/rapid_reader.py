# -*- coding: utf-8 -*-
"""RapidOCR с русской моделью: изображение страницы -> текст по строкам таблицы.

Модель по умолчанию кириллицу не читает, поэтому eslav указан явно.
При первом запуске модель скачивается; изображения наружу не отправляются.
"""
_engine = None


def _get_engine():
    global _engine
    if _engine is None:
        from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR
        _engine = RapidOCR(params={"Rec.lang_type": LangRec.ESLAV,
                                   "Rec.ocr_version": OCRVersion.PPOCRV5,
                                   "Rec.model_type": ModelType.MOBILE})
    return _engine


def group_rows(boxes, txts) -> str:
    """Собирает отдельные ячейки в строки: «Калий 4,5 ммоль/л 3,5 - 5,1»."""
    cells = []
    for box, t in zip(boxes, txts):
        ys, xs = [float(p[1]) for p in box], [float(p[0]) for p in box]
        cells.append(((min(ys) + max(ys)) / 2, min(xs), max(ys) - min(ys), t))
    rows = []
    for c in sorted(cells):
        if rows and abs(c[0] - rows[-1][0][0]) < 0.5 * min(c[2], rows[-1][0][2]):
            rows[-1].append(c)
        else:
            rows.append([c])
    return "\n".join(" ".join(c[3] for c in sorted(r, key=lambda c: c[1])) for r in rows)


def read_page(image) -> str:
    """image: путь, bytes или numpy-массив уже выровненной страницы."""
    r = _get_engine()(image)
    return group_rows(r.boxes, r.txts) if r.txts else ""
