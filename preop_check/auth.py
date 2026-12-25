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
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional

COOKIE_NAME = "preop_session"
PBKDF2_ITERATIONS = 600_000
DEFAULT_USERS_FILE = "/var/lib/preop-check/auth/users.json"
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")
_USERS_LOCK = threading.RLock()

ROLES = ("admin", "doctor", "user", "auditor")
ROLE_LABELS = {
    "admin": "Администратор",
    "doctor": "Врач",
    "user": "Пользователь",
    "auditor": "Аудитор",
}
PERMISSIONS = frozenset({
    "analysis:run",
    "history:own",
    "history:read_all",
    "admin:users",
    "audit:read",
})
ROLE_PERMISSIONS = {
    "admin": frozenset(PERMISSIONS),
    "doctor": frozenset({"analysis:run", "history:own", "history:read_all"}),
    "user": frozenset({"analysis:run", "history:own"}),
    "auditor": frozenset({"history:own", "history:read_all", "audit:read"}),
}


class UsernameTaken(ValueError):
    """Логин уже занят другим пользователем."""


class InvalidPassword(ValueError):
    """Неверный текущий пароль."""


class LastAdminError(ValueError):
    """Операция оставила бы систему без активного администратора."""


class SelfLockoutError(ValueError):
    """Администратор не может заблокировать собственную учётную запись."""


def normalize_role(role: Optional[str]) -> str:
    value = str(role or "user").strip().lower()
    return value if value in ROLE_PERMISSIONS else "user"


def role_of(entry) -> str:
    if isinstance(entry, str):
        return normalize_role(entry)
    if not isinstance(entry, dict):
        return "user"
    return normalize_role(entry.get("role"))


def permissions_for(role_or_entry) -> frozenset:
    return ROLE_PERMISSIONS[role_of(role_or_entry)]


def has_permission(role_or_entry, permission: str) -> bool:
    return permission in permissions_for(role_or_entry)


def is_active(entry) -> bool:
    if not isinstance(entry, dict):
        return False
    return bool(entry.get("active", True)) and not bool(entry.get("disabled", False))


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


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
    if not is_active(entry):
        return None
    return {"username": normalized, "display_name": entry.get("display_name") or normalized,
            "role": role_of(entry)}


def normalize_username(username: str) -> str:
    return (username or "").strip().lower()


def validate_username(username: str) -> str:
    normalized = normalize_username(username)
    if not USERNAME_RE.fullmatch(normalized):
        raise ValueError(
            "Логин: 3–32 символа, латинские буквы в нижнем регистре, цифры, точка, дефис или подчёркивание"
        )
    return normalized


def validate_password(password: str, username: str = "") -> None:
    if not isinstance(password, str) or len(password) < 12:
        raise ValueError("Пароль должен содержать не менее 12 символов")
    if len(password) > 1024:
        raise ValueError("Пароль слишком длинный")
    normalized = normalize_username(username)
    if normalized and normalized in password.lower():
        raise ValueError("Пароль не должен содержать логин")
    classes = sum((
        any(ch.islower() for ch in password),
        any(ch.isupper() for ch in password),
        any(ch.isdigit() for ch in password),
        any(not ch.isalnum() for ch in password),
    ))
    if classes < 3:
        raise ValueError(
            "Пароль должен содержать минимум три типа символов: строчные и заглавные буквы, цифры и спецсимволы"
        )


def registration_enabled() -> bool:
    return os.getenv("PREOP_REGISTRATION_ENABLED", "1").strip().lower() not in (
        "0", "false", "no", "off", ""
    )


def save_users(users: Dict[str, dict], path: Optional[Path] = None) -> None:
    """Атомарно сохраняет пользователей, сохраняя права для сервиса."""
    target = path or users_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(".{}.{}.{}.tmp".format(
        target.name, os.getpid(), threading.get_ident()
    ))
    payload = json.dumps({"users": users}, ensure_ascii=False, indent=2) + "\n"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o660)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(tmp, 0o660)
        except OSError:
            pass
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            try:
                import grp
                os.chown(tmp, 0, grp.getgrnam("preop").gr_gid)
            except (ImportError, KeyError, OSError):
                pass
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def create_user(username: str, password: str, display_name: Optional[str] = None,
                path: Optional[Path] = None, role: str = "user") -> dict:
    """Создаёт пользователя с допустимой ролью. Возвращает безопасные поля."""
    normalized = validate_username(username)
    role_value = str(role or "user").strip().lower()
    if role_value not in ROLES:
        raise ValueError("Неизвестная роль пользователя")
    name = (display_name or "").strip() or normalized
    if len(name) > 100:
        raise ValueError("Имя для отображения не должно превышать 100 символов")
    validate_password(password, normalized)
    with _USERS_LOCK:
        if normalized in load_users(path):
            raise UsernameTaken("Этот логин уже занят")
    encoded = hash_password(password)
    created_at = utc_now_iso()
    entry = {
        "display_name": name,
        "password_hash": encoded,
        "created_at": created_at,
        "role": role_value,
        "active": True,
    }
    with _USERS_LOCK:
        users = load_users(path)
        if normalized in users:
            raise UsernameTaken("Этот логин уже занят")
        users[normalized] = entry
        save_users(users, path)
    return {"username": normalized, "display_name": name,
            "created_at": created_at, "role": role_value, "active": True}


def _safe_user(username: str, entry: dict) -> dict:
    return {
        "username": username,
        "display_name": str(entry.get("display_name") or username),
        "role": role_of(entry),
        "role_label": ROLE_LABELS[role_of(entry)],
        "active": is_active(entry),
        "created_at": entry.get("created_at") or "",
        "last_login_at": entry.get("last_login_at") or "",
        "password_changed_at": entry.get("password_changed_at") or "",
        "password_reset_at": entry.get("password_reset_at") or "",
    }


def list_users_safe(path: Optional[Path] = None) -> list:
    """Список учётных записей без хэшей и прочих секретов."""
    users = load_users(path)
    return [_safe_user(username, entry)
            for username, entry in sorted(users.items())
            if isinstance(entry, dict)]


def get_role(username: str, path: Optional[Path] = None) -> Optional[str]:
    entry = get_user(username, path)
    return role_of(entry) if entry else None


def mark_login(username: str, path: Optional[Path] = None) -> None:
    normalized = normalize_username(username)
    with _USERS_LOCK:
        users = load_users(path)
        entry = users.get(normalized)
        if not isinstance(entry, dict) or not is_active(entry):
            return
        updated = dict(entry)
        updated["last_login_at"] = utc_now_iso()
        users[normalized] = updated
        save_users(users, path)


def _require_admin(actor: str, users: Dict[str, dict]) -> str:
    normalized = normalize_username(actor)
    entry = users.get(normalized)
    if not isinstance(entry, dict) or not is_active(entry) or role_of(entry) != "admin":
        raise PermissionError("Требуются права администратора")
    return normalized


def set_user_role(actor: str, username: str, new_role: str,
                  path: Optional[Path] = None) -> dict:
    """Сменить роль, не допустив исчезновения последнего активного администратора."""
    target = normalize_username(username)
    role_value = str(new_role or "").strip().lower()
    if role_value not in ROLES:
        raise ValueError("Неизвестная роль пользователя")
    with _USERS_LOCK:
        users = load_users(path)
        _require_admin(actor, users)
        entry = users.get(target)
        if not isinstance(entry, dict) or not entry.get("password_hash"):
            raise ValueError("Пользователь не найден")
        old_role = role_of(entry)
        if old_role == role_value:
            return _safe_user(target, entry)
        if old_role == "admin" and is_active(entry) and role_value != "admin":
            active_admins = sum(1 for item in users.values()
                                if isinstance(item, dict) and is_active(item)
                                and role_of(item) == "admin")
            if active_admins <= 1:
                raise LastAdminError("Нельзя понизить последнего активного администратора")
        updated = dict(entry)
        updated["role"] = role_value
        updated["role_changed_at"] = utc_now_iso()
        users[target] = updated
        save_users(users, path)
        return _safe_user(target, updated)


def set_user_active(actor: str, username: str, active: bool,
                    path: Optional[Path] = None) -> dict:
    """Заблокировать или восстановить пользователя с защитой от самоблокировки."""
    target = normalize_username(username)
    desired = bool(active)
    with _USERS_LOCK:
        users = load_users(path)
        actor_name = _require_admin(actor, users)
        entry = users.get(target)
        if not isinstance(entry, dict) or not entry.get("password_hash"):
            raise ValueError("Пользователь не найден")
        if not desired and target == actor_name:
            raise SelfLockoutError("Нельзя заблокировать собственную учётную запись")
        if not desired and is_active(entry) and role_of(entry) == "admin":
            other_admins = sum(1 for name, item in users.items()
                               if name != target and isinstance(item, dict)
                               and is_active(item) and role_of(item) == "admin")
            if other_admins == 0:
                raise LastAdminError("Нельзя заблокировать последнего активного администратора")
        updated = dict(entry)
        updated["active"] = desired
        if desired:
            updated.pop("disabled_at", None)
            updated.pop("disabled_by", None)
        else:
            updated["disabled_at"] = utc_now_iso()
            updated["disabled_by"] = actor_name
        users[target] = updated
        save_users(users, path)
        return _safe_user(target, updated)


def admin_reset_password(actor: str, username: str, new_password: str,
                         path: Optional[Path] = None) -> dict:
    """Сбросить пароль пользователя; прежние сессии становятся недействительны."""
    target = normalize_username(username)
    with _USERS_LOCK:
        users = load_users(path)
        actor_name = _require_admin(actor, users)
        entry = users.get(target)
        if not isinstance(entry, dict) or not entry.get("password_hash"):
            raise ValueError("Пользователь не найден")
        validate_password(new_password, target)
        now = utc_now_iso()
        updated = dict(entry)
        updated["password_hash"] = hash_password(new_password)
        updated["password_changed_at"] = now
        updated["password_reset_at"] = now
        updated["password_reset_by"] = actor_name
        users[target] = updated
        save_users(users, path)
        return _safe_user(target, updated)


def bootstrap_admin_from_env(path: Optional[Path] = None) -> Optional[str]:
    """Явно назначить первого администратора из PREOP_BOOTSTRAP_ADMIN.

    Выполняется только если в файле ещё нет ни одного активного администратора
    и указанный пользователь уже существует и активен.
    """
    username = normalize_username(os.getenv("PREOP_BOOTSTRAP_ADMIN", ""))
    if not username:
        return None
    with _USERS_LOCK:
        users = load_users(path)
        if any(isinstance(item, dict) and is_active(item) and role_of(item) == "admin"
               for item in users.values()):
            return None
        entry = users.get(username)
        if not isinstance(entry, dict) or not entry.get("password_hash") or not is_active(entry):
            return None
        updated = dict(entry)
        updated["role"] = "admin"
        updated["role_changed_at"] = utc_now_iso()
        users[username] = updated
        save_users(users, path)
        return username


def change_password(username: str, current_password: str, new_password: str,
                    path: Optional[Path] = None) -> None:
    """Меняет пароль после проверки текущего. Старые сессии становятся недействительны."""
    normalized = normalize_username(username)
    if not normalized or not isinstance(current_password, str) or not current_password:
        raise InvalidPassword("Введите текущий пароль")
    with _USERS_LOCK:
        users = load_users(path)
        entry = users.get(normalized)
        if not isinstance(entry, dict) or not entry.get("password_hash"):
            raise InvalidPassword("Неверный текущий пароль")
        if not verify_password(current_password, entry["password_hash"]):
            raise InvalidPassword("Неверный текущий пароль")
        validate_password(new_password, normalized)
        if current_password == new_password:
            raise ValueError("Новый пароль должен отличаться от текущего")
        updated = dict(entry)
        updated["password_hash"] = hash_password(new_password)
        updated["password_changed_at"] = utc_now_iso()
        users[normalized] = updated
        save_users(users, path)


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
    if not entry or not is_active(entry):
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
        if not entry or not is_active(entry):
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
