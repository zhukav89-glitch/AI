# -*- coding: utf-8 -*-
"""История запросов и отчётов пользователей в локальной SQLite-базе."""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

DEFAULT_HISTORY_DB = "/var/lib/preop-check/history/history.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL DEFAULT '',
    operation TEXT NOT NULL DEFAULT '',
    anesthesia TEXT NOT NULL DEFAULT '',
    surgery_date TEXT NOT NULL DEFAULT '',
    file_count INTEGER NOT NULL DEFAULT 0,
    files_json TEXT NOT NULL DEFAULT '[]',
    request_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL
)
"""


def db_path() -> Path:
    return Path(os.getenv("PREOP_HISTORY_DB", DEFAULT_HISTORY_DB))


def _connect(path: Optional[Path] = None) -> sqlite3.Connection:
    target = Path(path) if path is not None else db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(target), timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute(SCHEMA)
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_requests_user_created "
        "ON requests(username, created_at DESC, id DESC)"
    )
    return connection


def _safe_files(files) -> List[dict]:
    safe = []
    for item in files or []:
        if not isinstance(item, dict):
            continue
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        safe.append({
            "name": str(item.get("name") or "file")[:512],
            "type": str(item.get("type") or "application/octet-stream")[:128],
            "size": max(0, size),
        })
    return safe


def add_request(username: str, request_meta: Dict, result: Dict,
                path: Optional[Path] = None) -> int:
    """Сохраняет завершённый запрос и его результат, возвращает id."""
    username = (username or "").strip().lower()
    if not username:
        raise ValueError("Не указан пользователь истории")
    files = _safe_files(request_meta.get("files"))
    meta = {
        "direction": str(request_meta.get("direction") or ""),
        "operation": str(request_meta.get("operation") or ""),
        "anesthesia": str(request_meta.get("anesthesia") or ""),
        "surgery_date": str(request_meta.get("surgery_date") or ""),
        "comorbidities": [str(x) for x in (request_meta.get("comorbidities") or [])],
        "files": files,
    }
    created_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    connection = _connect(path)
    try:
        with connection:
            cursor = connection.execute(
                "INSERT INTO requests("
                "username, created_at, status, direction, operation, anesthesia, "
                "surgery_date, file_count, files_json, request_json, result_json"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    username, created_at, str(result.get("status") or ""),
                    meta["direction"], meta["operation"], meta["anesthesia"],
                    meta["surgery_date"], len(files),
                    json.dumps(files, ensure_ascii=False),
                    json.dumps(meta, ensure_ascii=False),
                    json.dumps(result, ensure_ascii=False, default=str),
                ),
            )
            return int(cursor.lastrowid)
    finally:
        connection.close()


def list_requests(username: str, limit: int = 100,
                  path: Optional[Path] = None) -> List[dict]:
    username = (username or "").strip().lower()
    limit = max(1, min(int(limit), 500))
    connection = _connect(path)
    try:
        rows = connection.execute(
            "SELECT id, created_at, status, direction, operation, anesthesia, "
            "surgery_date, file_count, files_json FROM requests "
            "WHERE username = ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (username, limit),
        ).fetchall()
    finally:
        connection.close()
    result = []
    for row in rows:
        try:
            files = json.loads(row["files_json"] or "[]")
        except (TypeError, json.JSONDecodeError):
            files = []
        result.append({
            "id": row["id"],
            "created_at": row["created_at"],
            "status": row["status"],
            "direction": row["direction"],
            "operation": row["operation"],
            "anesthesia": row["anesthesia"],
            "surgery_date": row["surgery_date"],
            "file_count": row["file_count"],
            "files": files,
        })
    return result


def get_request(username: str, request_id: int,
                path: Optional[Path] = None) -> Optional[dict]:
    username = (username or "").strip().lower()
    try:
        request_id = int(request_id)
    except (TypeError, ValueError):
        return None
    connection = _connect(path)
    try:
        row = connection.execute(
            "SELECT * FROM requests WHERE id = ? AND username = ?",
            (request_id, username),
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        return None
    try:
        request_meta = json.loads(row["request_json"] or "{}")
    except (TypeError, json.JSONDecodeError):
        request_meta = {}
    try:
        result = json.loads(row["result_json"] or "{}")
    except (TypeError, json.JSONDecodeError):
        result = {}
    try:
        files = json.loads(row["files_json"] or "[]")
    except (TypeError, json.JSONDecodeError):
        files = []
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "status": row["status"],
        "direction": row["direction"],
        "operation": row["operation"],
        "anesthesia": row["anesthesia"],
        "surgery_date": row["surgery_date"],
        "file_count": row["file_count"],
        "files": files,
        "request": request_meta,
        "result": result,
    }


def delete_user_history(username: str, path: Optional[Path] = None) -> int:
    username = (username or "").strip().lower()
    target = Path(path) if path is not None else db_path()
    if not target.exists():
        return 0
    connection = _connect(path)
    try:
        with connection:
            cursor = connection.execute(
                "DELETE FROM requests WHERE username = ?", (username,)
            )
            return cursor.rowcount
    finally:
        connection.close()
