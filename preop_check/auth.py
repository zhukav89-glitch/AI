# -*- coding: utf-8 -*-
"""Пароли, подписанные сессии и cookie для авторизации посетителей.

Только стандартная библиотека Python: внешние сервисы и секреты в репозитории
не используются. Пользователи хранятся в JSON-файле с PBKDF2-хэшами паролей.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Dict, Optional

COOKIE_NAME = "preop_session"
PBKDF2_ITERATIONS = 600_000
DEFAULT_USERS_FILE = "/etc/preop-check/users.json"


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def hash_password(password: str, iterations: int = PBKDF2_ITERATIONS,
                  salt: Optional[bytes] = None) -> str:
    """Возвращает PBKDF2-HMAC-SHA256 хэш в самодостаточном формате."""
    if not isinstance(password, str) or not password:
        raise ValueError("Пароль не может быть пустым")
    if iterations < 100_000:
        raise ValueError("Слишком мало итераций PBKDF2")
    if salt is None:
        salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "pbkdf2_sha256${}${}${}".format(
        iterations, _b64encode(salt), _b64encode(digest)
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, iterations_s, salt_s, expected_s = encoded.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iterations_s)
        if iterations < 100_000 or iterations > 5_000_000:
            return False
        salt = _b64decode(salt_s)
        expected = _b64decode(expected_s)
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, iterations
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError, AttributeError, binascii.Error):
        return False


# Используется для выравнивания времени ответа при неизвестном логине.
_DUMMY_HASH = hash_password(
    "preop-auth-dummy-password-not-used", salt=b"preop-auth-dummy"
)


def users_file() -> Path:
    return Path(os.getenv("PREOP_USERS_FILE", DEFAULT_USERS_FILE))


def load_users(path: Optional[Path] = None) -> Dict[str, dict]:
    source = path or users_file()
    data = json.loads(source.read_text(encoding="utf-8"))
    users = data.get("users", {})
    if not isinstance(users, dict):
        raise ValueError("Некорректный формат файла пользователей")
    return users


def get_user(username: str, path: Optional[Path] = None) -> Optional[dict]:
    username = (username or "").strip().lower()
    entry = load_users(path).get(username)
    if not isinstance(entry, dict) or not entry.get("password_hash"):
        return None
    return entry


def authenticate(username: str, password: str,
                 path: Optional[Path] = None) -> Optional[dict]:
    """Проверяет логин и пароль. Возвращает запись пользователя или None."""
    normalized = (username or "").strip().lower()
    if not normalized or not isinstance(password, str) or not password:
        return None
    entry = get_user(normalized, path)
    encoded = entry.get("password_hash") if entry else _DUMMY_HASH
    valid = verify_password(password, encoded)
    if not entry or not valid:
        return None
    return {"username": normalized, "display_name": entry.get("display_name") or normalized}


def _secret() -> bytes:
    raw = os.getenv("PREOP_SECRET_KEY", "").strip()
    if len(raw) < 32:
        raise RuntimeError(
            "PREOP_SECRET_KEY не задан или короче 32 символов; "
            "авторизация не может работать"
        )
    return raw.encode("utf-8")


def session_ttl() -> int:
    try:
        ttl = int(os.getenv("PREOP_SESSION_TTL", "43200"))
    except ValueError:
        ttl = 43200
    return max(300, min(ttl, 7 * 24 * 3600))


def cookie_secure() -> bool:
    return os.getenv("PREOP_COOKIE_SECURE", "1").strip().lower() not in (
        "0", "false", "no", "off", ""
    )


def _password_stamp(entry: dict) -> str:
    encoded = str(entry.get("password_hash", ""))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def create_session(username: str, path: Optional[Path] = None) -> str:
    username = (username or "").strip().lower()
    entry = get_user(username, path)
    if not entry:
        raise ValueError("Пользователь не найден")
    now = int(time.time())
    payload = {
        "sub": username,
        "pwv": _password_stamp(entry),
        "iat": now,
        "exp": now + session_ttl(),
    }
    encoded = _b64encode(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    signature = hmac.new(_secret(), encoded.encode("ascii"), hashlib.sha256).digest()
    return encoded + "." + _b64encode(signature)


def verify_session(token: str, path: Optional[Path] = None) -> Optional[str]:
    """Проверяет подпись, срок и актуальность пароля. Возвращает username."""
    try:
        if not token or len(token) > 4096 or token.count(".") != 1:
            return None
        encoded, signature_s = token.split(".", 1)
        expected = hmac.new(_secret(), encoded.encode("ascii"), hashlib.sha256).digest()
        actual = _b64decode(signature_s)
        if not hmac.compare_digest(actual, expected):
            return None
        payload = json.loads(_b64decode(encoded).decode("utf-8"))
        username = str(payload.get("sub") or "").strip().lower()
        now = int(time.time())
        if not username or int(payload.get("exp", 0)) <= now:
            return None
        if int(payload.get("iat", 0)) > now + 300:
            return None
        entry = get_user(username, path)
        if not entry:
            return None
        if not hmac.compare_digest(str(payload.get("pwv") or ""), _password_stamp(entry)):
            return None
        return username
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, binascii.Error):
        return None


def session_cookie(token: str, max_age: Optional[int] = None) -> str:
    """Готовое значение заголовка Set-Cookie для сессии.

    Приложение встроено в iframe на другом сайте (gurupm.ru), поэтому в
    production используется SameSite=None; Secure; Partitioned (CHIPS).
    Это позволяет браузеру хранить отдельную сессию для встраивания, не
    ослабляя SameSite и не завися от сторонних cookie верхнего уровня.
    Для локальной разработки по HTTP остаётся SameSite=Lax без Secure.
    """
    if max_age is None:
        max_age = session_ttl()
    parts = [
        "{}={}".format(COOKIE_NAME, token),
        "Path=/",
        "HttpOnly",
        "Max-Age={}".format(max_age),
    ]
    if cookie_secure():
        parts.extend(["SameSite=None", "Secure", "Partitioned"])
    else:
        parts.append("SameSite=Lax")
    return "; ".join(parts)
