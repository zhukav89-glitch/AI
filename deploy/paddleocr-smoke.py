# -*- coding: utf-8 -*-
"""Проверка реального CPU-инференса PaddleOCR во время деплоя."""
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preop_check"))
import paddle_reader  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("usage: paddleocr-smoke.py OUTPUT.png")
    image = np.full((180, 760, 3), 255, dtype=np.uint8)
    cv2.putText(image, "TEST 12345", (24, 118), cv2.FONT_HERSHEY_SIMPLEX,
                2.2, (0, 0, 0), 5, cv2.LINE_AA)
    if not cv2.imwrite(sys.argv[1], image):
        raise SystemExit("could not write smoke image")
    text = paddle_reader.read_page(sys.argv[1])
    print("PaddleOCR smoke text:", " | ".join(text.splitlines()))
    if not text.strip():
        raise SystemExit("PaddleOCR returned empty text")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
