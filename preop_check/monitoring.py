# -*- coding: utf-8 -*-
"""Потокобезопасный журнал фоновых задач анализа для онлайн-мониторинга.

Задачи живут только в памяти процесса: это интерфейс наблюдения за текущей
обработкой, а не замена аудиту и истории запросов. Результат и audit_log
по-прежнему сохраняются в history.sqlite3.
"""
from __future__ import annotations

import copy
import secrets
import threading
import time
from typing import Any, Dict, List, Optional


class JobRegistry:
    TERMINAL = ("done", "error")
    DOC_FIELDS = (
        "name", "status", "stage", "message", "size", "kind", "source",
        "pages_done", "pages_total", "documents", "findings", "chars", "warning",
        "current_page", "activity_done", "activity_total",
    )

    def __init__(self, max_jobs: int = 80, ttl_seconds: int = 6 * 3600):
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._max_jobs = max_jobs
        self._ttl = ttl_seconds

    def _prune(self, now: float) -> None:
        for job_id, job in list(self._jobs.items()):
            finished = job.get("finished_at")
            if (job["status"] in self.TERMINAL and finished is not None
                    and now - finished > self._ttl):
                self._jobs.pop(job_id, None)
        if len(self._jobs) <= self._max_jobs:
            return
        finished_jobs = sorted(
            (job for job in self._jobs.values() if job["status"] in self.TERMINAL),
            key=lambda item: item.get("finished_at") or 0,
        )
        for job in finished_jobs:
            if len(self._jobs) <= self._max_jobs:
                break
            self._jobs.pop(job["id"], None)

    def create(self, username: str) -> str:
        now = time.time()
        with self._lock:
            self._prune(now)
            job_id = secrets.token_urlsafe(18)
            self._jobs[job_id] = {
                "id": job_id,
                "username": username,
                "status": "queued",
                "created_at": now,
                "started_at": None,
                "finished_at": None,
                "stage": "Задача создана",
                "message": "Ожидает запуска",
                "percent": 0.0,
                "logs": [],
                "next_seq": 1,
                "documents": [],
                "result": None,
                "error": None,
            }
            return job_id

    def start(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job and job["status"] == "queued":
                job["status"] = "running"
                job["started_at"] = time.time()
                job["stage"] = "Запуск"
                job["message"] = "Задача поступила на обработку"

    def set_documents(self, job_id: str, items: List[Dict[str, Any]]) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job["status"] in self.TERMINAL:
                return
            docs = []
            for index, item in enumerate(items):
                entry = {"index": index, "status": "waiting", "stage": "Ожидает очереди",
                         "pages_done": 0, "pages_total": None}
                for field in self.DOC_FIELDS:
                    if field in item:
                        entry[field] = item[field]
                docs.append(entry)
            job["documents"] = docs

    def emit(self, job_id: str, event: Dict[str, Any]) -> None:
        """Применяет событие оркестратора. Ошибки наблюдаемости не ломают анализ."""
        if not isinstance(event, dict):
            return
        try:
            with self._lock:
                job = self._jobs.get(job_id)
                if not job or job["status"] in self.TERMINAL:
                    return
                kind = event.get("type")
                now = time.time()
                if kind == "log":
                    message = str(event.get("message") or "")[:3000]
                    stage = str(event.get("stage") or "")[:160]
                    level = str(event.get("level") or "info")
                    if level not in ("info", "success", "warning", "error"):
                        level = "info"
                    job["logs"].append({
                        "seq": job["next_seq"], "ts": now, "level": level,
                        "stage": stage, "message": message,
                    })
                    job["next_seq"] += 1
                    if message:
                        job["message"] = message
                    if stage:
                        job["stage"] = stage
                elif kind == "progress":
                    try:
                        value = float(event.get("percent", job["percent"]))
                    except (TypeError, ValueError):
                        value = job["percent"]
                    job["percent"] = max(job["percent"], min(100.0, max(0.0, value)))
                    if event.get("stage"):
                        job["stage"] = str(event["stage"])[:160]
                    if event.get("message"):
                        job["message"] = str(event["message"])[:3000]
                elif kind == "documents":
                    docs = event.get("items") or []
                    job["documents"] = [
                        {"index": idx, **{field: item[field] for field in self.DOC_FIELDS
                                          if field in item}}
                        for idx, item in enumerate(docs) if isinstance(item, dict)
                    ]
                elif kind == "document":
                    try:
                        index = int(event.get("index"))
                    except (TypeError, ValueError):
                        return
                    target = next((doc for doc in job["documents"]
                                   if doc.get("index") == index), None)
                    if target is None:
                        return
                    for field in self.DOC_FIELDS:
                        if field in event:
                            target[field] = event[field]
        except Exception:
            # Наблюдаемость не должна прерывать медицинский документ.
            import logging
            logging.getLogger("preop.monitoring").exception(
                "monitor event handling error job=%s", job_id)

    def snapshot(self, job_id: str, username: str,
                 allow_any: bool = False) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or (not allow_any and job["username"] != username):
                return None
            now = time.time()
            end = job["finished_at"] or now
            snap = {key: copy.deepcopy(job[key]) for key in (
                "id", "status", "created_at", "started_at", "finished_at",
                "stage", "message", "percent", "logs", "documents",
            )}
            snap["elapsed_seconds"] = round(max(0.0, end - job["created_at"]), 2)
            if job["status"] in self.TERMINAL:
                if job["result"] is not None:
                    snap["result"] = job["result"]
                snap["error"] = job["error"]
            return snap

    def finish(self, job_id: str, result: Dict[str, Any]) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job["status"] = "done"
            job["finished_at"] = time.time()
            job["percent"] = 100.0
            job["stage"] = "ГОТОВО"
            job["result"] = result
            job["message"] = "Обработка завершена, отчёт сформирован"

    def fail(self, job_id: str, message: str = "Ошибка обработки документа") -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job["status"] = "error"
            job["finished_at"] = time.time()
            job["error"] = message
            job["stage"] = "ОШИБКА"
            job["message"] = message
            job["logs"].append({
                "seq": job["next_seq"], "ts": time.time(), "level": "error",
                "stage": "ОШИБКА", "message": message,
            })
            job["next_seq"] += 1

    def active_for(self, username: str) -> int:
        with self._lock:
            return sum(1 for job in self._jobs.values()
                       if job["username"] == username and job["status"] not in self.TERMINAL)
