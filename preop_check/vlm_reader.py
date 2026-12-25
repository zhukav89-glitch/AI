# -*- coding: utf-8 -*-
"""Необязательный локальный VLM-аудитор третьего чтения.

Поддерживается только OpenAI-совместимый endpoint на loopback-адресе
(llama.cpp server, vLLM, LM Studio, Ollama и т.п.). Облачные адреса
отклоняются: изображения пациентов не должны покидать хост.
"""
import base64
import ipaddress
import json
import os
import socket
import urllib.error
import urllib.request
from urllib.parse import urlsplit

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

SYSTEM_PROMPT = (
    "Ты — локальный OCR-транскрибатор медицинского бланка. "
    "Перепиши только видимый текст и числа с изображения. "
    "Не додумывай, не нормализуй и не исправляй значения, единицы и даты. "
    "Если символ или строка неразборчивы — пропусти их, не угадывай. "
    "Сохраняй названия показателей, значения, единицы и референсы в одной строке. "
    "Верни только распознанный текст без комментариев и без Markdown."
)


class VLMConfigurationError(ValueError):
    """Некорректная или нелокальная конфигурация VLM."""


def _settings():
    url = os.getenv("PREOP_VLM_URL", "").strip()
    model = os.getenv("PREOP_VLM_MODEL", "").strip()
    try:
        timeout = float(os.getenv("PREOP_VLM_TIMEOUT", "180"))
    except ValueError:
        timeout = 180.0
    timeout = max(1.0, min(timeout, 1800.0))
    return url, model, timeout


def is_configured() -> bool:
    url, model, _ = _settings()
    return bool(url and model)


def _validate_local_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise VLMConfigurationError("VLM URL должен использовать http:// или https://")
    if parsed.username or parsed.password:
        raise VLMConfigurationError("Не передавайте логин/пароль в URL VLM")
    if (parsed.hostname or "").lower() not in _LOCAL_HOSTS:
        raise VLMConfigurationError(
            "VLM должен работать локально (localhost/127.0.0.1/::1); облачный endpoint запрещён")
    if not parsed.path or parsed.path == "/":
        raise VLMConfigurationError("Укажите полный путь OpenAI-совместимого endpoint")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = {info[4][0] for info in socket.getaddrinfo(
            parsed.hostname, port, type=socket.SOCK_STREAM)}
    except (OSError, socket.gaierror) as exc:
        raise VLMConfigurationError("Не удалось разрешить локальный VLM host") from exc
    if not addresses or not all(
            ipaddress.ip_address(address.split("%", 1)[0]).is_loopback
            for address in addresses):
        raise VLMConfigurationError("VLM host разрешается не в loopback-адрес")
    return url


def _response_text(payload) -> str:
    try:
        content = payload["choices"][0]["message"]["content"]
    except (TypeError, KeyError, IndexError):
        raise ValueError("VLM вернул неожиданный формат ответа")
    if isinstance(content, list):
        content = "\n".join(str(part.get("text") or "") for part in content
                            if isinstance(part, dict))
    text = str(content or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def read_page(image) -> str:
    """Отправить изображение локальному VLM и вернуть текстовую расшифровку."""
    if not isinstance(image, (bytes, bytearray)):
        with open(image, "rb") as fh:
            image = fh.read()
    url, model, timeout = _settings()
    if not url or not model:
        raise VLMConfigurationError("VLM не настроен: нужны PREOP_VLM_URL и PREOP_VLM_MODEL")
    url = _validate_local_url(url)
    encoded = base64.b64encode(bytes(image)).decode("ascii")
    payload = {
        "model": model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": [
                {"type": "text", "text": "Распознай этот бланк и верни только текст."},
                {"type": "image_url", "image_url": {
                    "url": "data:image/png;base64," + encoded}},
            ]},
        ],
    }
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    api_key = os.getenv("PREOP_VLM_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    request = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers, method="POST")
    # Не позволяем системным HTTP(S)_PROXY увести локальное изображение наружу.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise RuntimeError("VLM HTTP {}".format(exc.code)) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError("VLM недоступен: {}".format(exc.reason)) from exc
    if len(raw) > MAX_RESPONSE_BYTES:
        raise RuntimeError("VLM вернул слишком большой ответ")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("VLM вернул некорректный JSON") from exc
    return _response_text(data)
