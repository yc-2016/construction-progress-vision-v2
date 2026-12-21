"""持久化任务状态机和进程内任务调度。"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from ..errors import AppError, JobCancelled, VLMError

LOGGER = logging.getLogger("cpv.jobs")


class JobState(str, Enum):
    QUEUED = "queued"
    ALIGNING = "aligning"
    READING = "reading"
    AGGREGATING = "aggregating"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


TRANSITIONS: dict[JobState, set[JobState]] = {
    JobState.QUEUED: {JobState.ALIGNING, JobState.READING, JobState.FAILED, JobState.CANCELLED},
    JobState.ALIGNING: {JobState.READING, JobState.FAILED, JobState.CANCELLED},
    JobState.READING: {JobState.AGGREGATING, JobState.FAILED, JobState.CANCELLED},
    JobState.AGGREGATING: {JobState.DONE, JobState.FAILED, JobState.CANCELLED},
    JobState.DONE: set(),
    JobState.FAILED: {JobState.QUEUED},
    JobState.CANCELLED: {JobState.QUEUED},
}

ACTIVE_STATES = {JobState.ALIGNING.value, JobState.READING.value, JobState.AGGREGATING.value}

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    state TEXT NOT NULL,
    status TEXT NOT NULL,
    phase TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    result_json TEXT,
    error_code TEXT,
    error_message TEXT,
    attempt INTEGER NOT NULL DEFAULT 1,
    completed_samples INTEGER NOT NULL DEFAULT 0,
    samples_total INTEGER NOT NULL DEFAULT 0,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    started_at REAL,
    ended_at REAL,
    updated_at REAL NOT NULL,
    camera_id TEXT,
    before_id TEXT,
    after_id TEXT
);
CREATE INDEX IF NOT EXISTS jobs_queue_order ON jobs(state, created_at, id);
CREATE INDEX IF NOT EXISTS jobs_single_active ON jobs(mode, camera_id, after_id, state);
CREATE TABLE IF NOT EXISTS job_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    old_state TEXT,
    new_state TEXT NOT NULL,
    message TEXT,
    data_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS job_events_job ON job_events(job_id, id);
"""


def _now() -> float:
    return time.time()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _state(value: str | JobState) -> JobState:
    return value if isinstance(value, JobState) else JobState(str(value))


def _legacy_status(state: str) -> str:
    return {
        JobState.QUEUED.value: "queued",
        JobState.ALIGNING.value: "running",
        JobState.READING.value: "running",
        JobState.AGGREGATING.value: "running",
        JobState.DONE.value: "done",
        JobState.FAILED.value: "error",
        JobState.CANCELLED.value: "cancelled",
    }[state]


def _phase_for(mode: str, state: str, payload: dict[str, Any], previous: str | None = None) -> str:
    if state == JobState.ALIGNING.value:
        return "align"
    if state == JobState.READING.value:
        return "single_model" if mode == "single_photo" else "model"
    if state == JobState.AGGREGATING.value:
        return "report"
    if state == JobState.DONE.value:
        return "done"
    if state == JobState.QUEUED.value:
        return "queued"
    return str(payload.get("failure_phase") or previous or payload.get("retry_phase") or "queued")


def _legacy_state(job: dict[str, Any]) -> str:
    value = job.get("state")
    if value in {item.value for item in JobState}:
        return str(value)
    return {
        "queued": JobState.QUEUED.value,
        "running": JobState.QUEUED.value,
        "done": JobState.DONE.value,
        "error": JobState.FAILED.value,
        "failed": JobState.FAILED.value,
        "cancelled": JobState.CANCELLED.value,
    }.get(str(job.get("status", "queued")), JobState.QUEUED.value)


def _defaults(job: dict[str, Any], *, job_id: str | None = None) -> dict[str, Any]:
    result = dict(job)
    result["id"] = result.get("id") or job_id or uuid.uuid4().hex
    result["mode"] = result.get("mode") or "pair"
    result["state"] = _legacy_state(result)
    result["status"] = _legacy_status(result["state"])
    result.setdefault("message", "等待分析")
    result.setdefault("result", None)
    result.setdefault("settings", {})
    result.setdefault("pair", {})
    result.setdefault("sources", {})
    result.setdefault("attempt", 1)
    result.setdefault("samples_total", result.get("settings", {}).get("samples", 0))
    result.setdefault("completed_samples", 0)
    result.setdefault("error_code", None)
    result.setdefault("error_message", None)
    result.setdefault("cancel_requested", False)
    result.setdefault("reused_alignment", False)
    result.setdefault("comparison", None)
    result.setdefault("retry_phase", None)
    result["phase"] = _phase_for(result["mode"], result["state"], result, result.get("phase"))
    return result


class JobStore:
    """SQLite-backed job repository. Each operation uses a short-lived connection."""

    def __init__(self, db_path: str | Path):
        path = Path(db_path)
        if path.exists() and path.is_dir():
            path = path / "jobs.sqlite3"
        self.db_path = path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=30000")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def _init_db(self) -> None:
        with self._lock, self._connect() as connection:
            connection.executescript(SCHEMA)

    @staticmethod
    def _row_job(row: sqlite3.Row) -> dict[str, Any]:
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        payload = _defaults(payload, job_id=row["id"])
        payload.update({
            "id": row["id"], "mode": row["mode"], "state": row["state"],
            "status": row["status"], "phase": row["phase"], "message": row["message"],
            "attempt": row["attempt"], "completed_samples": row["completed_samples"],
            "samples_total": row["samples_total"], "cancel_requested": bool(row["cancel_requested"]),
            "created_at": row["created_at"], "updated_at": row["updated_at"],
            "started_at": row["started_at"], "ended_at": row["ended_at"],
            "started": row["started_at"], "ended": row["ended_at"],
            "error_code": row["error_code"], "error_message": row["error_message"],
        })
        if row["result_json"] is not None:
            try:
                payload["result"] = json.loads(row["result_json"])
            except (TypeError, ValueError):
                payload["result"] = None
        return payload

    @staticmethod
    def _column_values(job: dict[str, Any], *, now: float) -> tuple[Any, ...]:
        pair = job.get("pair") or {}
        return (
            job["id"], job.get("mode", "pair"), job["state"], job.get("status", _legacy_status(job["state"])),
            job.get("phase", "queued"), job.get("message", ""), _json(job),
            _json(job.get("result")) if job.get("result") is not None else None,
            job.get("error_code"), job.get("error_message"), int(job.get("attempt", 1)),
            int(job.get("completed_samples", 0)), int(job.get("samples_total", 0)),
            int(bool(job.get("cancel_requested"))), job.get("created_at", now), job.get("started_at", job.get("started")),
            job.get("ended_at", job.get("ended")), job.get("updated_at", now),
            pair.get("camera_id"), pair.get("before_id"), pair.get("after_id"),
        )

    def create(self, job: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._connect() as connection:
            now = _now()
            item = _defaults(dict(job))
            item.setdefault("created_at", now)
            item.setdefault("updated_at", now)
            item["created_at"] = item.get("created_at") or now
            item["updated_at"] = now
            values = self._column_values(item, now=now)
            connection.execute("""
                INSERT INTO jobs (id,mode,state,status,phase,message,payload_json,result_json,error_code,error_message,
                    attempt,completed_samples,samples_total,cancel_requested,created_at,started_at,ended_at,updated_at,
                    camera_id,before_id,after_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, values)
            connection.execute("INSERT INTO job_events(job_id,old_state,new_state,message,data_json,created_at) VALUES(?,?,?,?,?,?)",
                               (item["id"], None, item["state"], item.get("message"), "{}", now))
            return self._row_job(connection.execute("SELECT * FROM jobs WHERE id=?", (item["id"],)).fetchone())

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return self._row_job(row) if row else None

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as connection:
            rows = connection.execute("SELECT * FROM jobs ORDER BY created_at DESC, id DESC").fetchall()
            return [self._row_job(row) for row in rows]

    def find_active_single(self, camera_id: str, photo_id: str, settings: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            rows = connection.execute("""
                SELECT * FROM jobs WHERE mode='single_photo' AND camera_id=? AND after_id=?
                    AND state IN ('queued','aligning','reading','aggregating')
                ORDER BY created_at ASC
            """, (camera_id, photo_id)).fetchall()
            for row in rows:
                item = self._row_job(row)
                if item.get("settings") == settings:
                    return item
            return None

    def _transition_connection(self, connection: sqlite3.Connection, row: sqlite3.Row,
                               new_state: JobState, message: str | None, updates: dict[str, Any]) -> dict[str, Any]:
        old_state = _state(row["state"])
        if new_state != old_state and new_state not in TRANSITIONS[old_state]:
            raise ValueError(f"非法任务状态迁移：{old_state.value} -> {new_state.value}")
        payload = self._row_job(row)
        requested_state = new_state
        if new_state is JobState.DONE and bool(row["cancel_requested"]):
            new_state = JobState.CANCELLED
            updates.setdefault("error_code", "CANCELLED")
            updates.setdefault("message", "任务已取消")
        if old_state in {JobState.FAILED, JobState.CANCELLED, JobState.DONE} and new_state != old_state:
            raise ValueError(f"终态任务不能覆盖：{old_state.value} -> {new_state.value}")
        now = _now()
        if message is not None:
            updates["message"] = message
        if new_state is JobState.FAILED:
            updates.setdefault("error_code", payload.get("error_code") or "UNKNOWN")
            updates.setdefault("error_message", payload.get("error_message") or payload.get("message"))
            updates.setdefault("failure_phase", payload.get("phase"))
        if new_state is JobState.CANCELLED:
            updates.setdefault("error_code", "CANCELLED")
            updates.setdefault("error_message", payload.get("error_message") or "任务已取消")
            updates["cancel_requested"] = True
        if new_state is JobState.QUEUED:
            updates.setdefault("cancel_requested", False)
        payload.update(updates)
        payload["state"] = new_state.value
        payload["status"] = _legacy_status(new_state.value)
        payload["phase"] = _phase_for(payload.get("mode", row["mode"]), new_state.value, payload,
                                       payload.get("phase") if requested_state is new_state else row["phase"])
        payload["message"] = payload.get("message", row["message"])
        payload["updated_at"] = now
        if new_state in {JobState.ALIGNING, JobState.READING} and not row["started_at"]:
            payload["started_at"] = now
        if new_state in {JobState.DONE, JobState.FAILED, JobState.CANCELLED}:
            payload["ended_at"] = now
        if new_state is JobState.QUEUED and updates.get("ended") is None and updates.get("ended_at") is None:
            payload["ended_at"] = None
        payload["started"] = payload.get("started_at")
        payload["ended"] = payload.get("ended_at")
        values = self._column_values(payload, now=now)
        connection.execute("""
            UPDATE jobs SET id=?,mode=?,state=?,status=?,phase=?,message=?,payload_json=?,result_json=?,error_code=?,error_message=?,
                attempt=?,completed_samples=?,samples_total=?,cancel_requested=?,created_at=?,started_at=?,ended_at=?,updated_at=?,
                camera_id=?,before_id=?,after_id=? WHERE id=?
        """, values + (payload["id"],))
        connection.execute("INSERT INTO job_events(job_id,old_state,new_state,message,data_json,created_at) VALUES(?,?,?,?,?,?)",
                           (payload["id"], old_state.value, new_state.value, payload.get("message"), _json(updates), now))
        return self._row_job(connection.execute("SELECT * FROM jobs WHERE id=?", (payload["id"],)).fetchone())

    def transition(self, job_id: str, new_state: str | JobState, message: str | None = None, **updates: Any) -> dict[str, Any]:
        target = _state(new_state)
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            return self._transition_connection(connection, row, target, message, updates)

    def update_progress(self, job_id: str, completed: int) -> dict[str, Any]:
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            if row["state"] not in ACTIVE_STATES:
                return self._row_job(row)
            value = max(0, int(completed))
            now = _now()
            payload = self._row_job(row)
            payload["completed_samples"] = value
            payload["updated_at"] = now
            values = self._column_values(payload, now=now)
            connection.execute("""
                UPDATE jobs SET id=?,mode=?,state=?,status=?,phase=?,message=?,payload_json=?,result_json=?,error_code=?,error_message=?,
                    attempt=?,completed_samples=?,samples_total=?,cancel_requested=?,created_at=?,started_at=?,ended_at=?,updated_at=?,
                    camera_id=?,before_id=?,after_id=? WHERE id=?
            """, values + (job_id,))
            return self._row_job(connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())

    def request_cancel(self, job_id: str) -> dict[str, Any]:
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            state = _state(row["state"])
            if state is JobState.QUEUED:
                return self._transition_connection(connection, row, JobState.CANCELLED, "任务已取消", {"error_code": "CANCELLED"})
            if state in {JobState.ALIGNING, JobState.READING, JobState.AGGREGATING}:
                now = _now()
                payload = self._row_job(row)
                payload["cancel_requested"] = True
                payload["updated_at"] = now
                payload["message"] = "正在取消任务"
                values = self._column_values(payload, now=now)
                connection.execute("""
                    UPDATE jobs SET id=?,mode=?,state=?,status=?,phase=?,message=?,payload_json=?,result_json=?,error_code=?,error_message=?,
                        attempt=?,completed_samples=?,samples_total=?,cancel_requested=?,created_at=?,started_at=?,ended_at=?,updated_at=?,
                        camera_id=?,before_id=?,after_id=? WHERE id=?
                """, values + (job_id,))
                connection.execute("INSERT INTO job_events(job_id,old_state,new_state,message,data_json,created_at) VALUES(?,?,?,?,?,?)",
                                   (job_id, state.value, state.value, "收到取消请求", '{"cancel_requested":true}', now))
                return self._row_job(connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
            raise ValueError(f"任务当前不可取消：{state.value}")

    def claim_next(self) -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY created_at ASC, id ASC LIMIT 1").fetchone()
            if row is None:
                return None
            target = JobState.READING if row["mode"] == "single_photo" else JobState.ALIGNING
            return self._transition_connection(connection, row, target, None, {})

    def recover_orphans(self) -> list[dict[str, Any]]:
        recovered: list[dict[str, Any]] = []
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute("SELECT * FROM jobs WHERE state IN ('aligning','reading','aggregating') ORDER BY created_at").fetchall()
            for row in rows:
                item = self._row_job(row)
                phase = item.get("phase") or row["phase"]
                payload = item
                payload["retry_phase"] = phase
                payload["cancel_requested"] = False
                payload["started_at"] = None
                payload["ended_at"] = None
                payload["message"] = "服务重启后重新排队"
                payload["state"] = JobState.QUEUED.value
                payload["status"] = "queued"
                payload["phase"] = "queued"
                payload["updated_at"] = _now()
                values = self._column_values(payload, now=payload["updated_at"])
                connection.execute("""
                    UPDATE jobs SET id=?,mode=?,state=?,status=?,phase=?,message=?,payload_json=?,result_json=?,error_code=?,error_message=?,
                        attempt=?,completed_samples=?,samples_total=?,cancel_requested=?,created_at=?,started_at=?,ended_at=?,updated_at=?,
                        camera_id=?,before_id=?,after_id=? WHERE id=?
                """, values + (item["id"],))
                connection.execute("INSERT INTO job_events(job_id,old_state,new_state,message,data_json,created_at) VALUES(?,?,?,?,?,?)",
                                   (item["id"], row["state"], "queued", payload["message"], _json({"retry_phase": phase}), payload["updated_at"]))
                recovered.append(self._row_job(connection.execute("SELECT * FROM jobs WHERE id=?", (item["id"],)).fetchone()))
        return recovered

    def import_legacy(self, jobs_dir: str | Path) -> int:
        root = Path(jobs_dir)
        if not root.is_dir():
            return 0
        imported = 0
        for state_path in sorted(root.glob("*/job.json")):
            job_id = state_path.parent.name
            with self._lock, self._connect() as connection:
                if connection.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone():
                    continue
            try:
                legacy = json.loads(state_path.read_text(encoding="utf-8"))
                if not isinstance(legacy, dict):
                    raise ValueError("任务 JSON 不是对象")
            except (OSError, ValueError, TypeError) as error:
                LOGGER.warning("跳过损坏的旧任务文件 %s：%s", state_path, str(error)[:200])
                continue
            legacy["id"] = legacy.get("id") or job_id
            old_status = str(legacy.get("status", "queued"))
            old_phase = legacy.get("phase") or "queued"
            if old_status == "error":
                legacy["state"] = JobState.FAILED.value
                legacy["error_code"] = legacy.get("error_code") or "UNKNOWN"
                legacy["failure_phase"] = old_phase
            elif old_status == "done":
                legacy["state"] = JobState.DONE.value
            elif old_status == "cancelled":
                legacy["state"] = JobState.CANCELLED.value
                legacy["error_code"] = legacy.get("error_code") or "CANCELLED"
            elif old_status in {"running", "queued"}:
                legacy["state"] = JobState.QUEUED.value
                if old_phase not in {"queued", "done"}:
                    legacy["retry_phase"] = old_phase
            else:
                legacy["state"] = JobState.QUEUED.value
            item = _defaults(legacy, job_id=job_id)
            if old_status in {"running", "queued"}:
                item["phase"] = "queued"
                item["status"] = "queued"
                item["started_at"] = None
                item["ended_at"] = None
            try:
                self.create(item)
            except sqlite3.IntegrityError:
                continue
            imported += 1
        return imported


class JobControl:
    def __init__(self, manager: "JobManager", job_id: str, cancel_event: threading.Event):
        self._manager = manager
        self.job_id = job_id
        self._cancel_event = cancel_event

    def transition(self, state: str | JobState, message: str | None = None, **updates: Any) -> dict[str, Any]:
        self.check_cancel() if str(state) not in {JobState.CANCELLED.value, JobState.CANCELLED} else None
        return self._manager._transition(self.job_id, state, message, **updates)

    def progress(self, completed: int) -> dict[str, Any]:
        self.check_cancel()
        return self._manager._progress(self.job_id, completed)

    def cancelled(self) -> bool:
        if self._cancel_event.is_set():
            return True
        job = self._manager.store.get(self.job_id)
        return bool(job and job.get("cancel_requested"))

    def check_cancel(self) -> None:
        if self.cancelled():
            raise JobCancelled()


class JobManager:
    def __init__(self, store: JobStore, runner: Callable[[dict[str, Any], JobControl], Any],
                 concurrency: int = 2, jobs_dir: str | Path | None = None):
        self.store = store
        self.runner = runner
        self.concurrency = max(1, int(concurrency))
        self.jobs_dir = Path(jobs_dir) if jobs_dir is not None else None
        self._lock = threading.RLock()
        self._active: dict[str, tuple[Future[Any], threading.Event]] = {}
        self._executor: ThreadPoolExecutor | None = None
        self._started = False

    @property
    def active_ids(self) -> set[str]:
        with self._lock:
            return set(self._active)

    def _mirror(self, job: dict[str, Any]) -> None:
        if self.jobs_dir is None:
            return
        try:
            path = self.jobs_dir / job["id"] / "job.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(path)
        except OSError as error:
            LOGGER.warning("任务镜像写入失败 %s：%s", job.get("id"), error)

    def _transition(self, job_id: str, state: str | JobState, message: str | None = None, **updates: Any) -> dict[str, Any]:
        item = self.store.transition(job_id, state, message, **updates)
        self._mirror(item)
        return item

    def _progress(self, job_id: str, completed: int) -> dict[str, Any]:
        item = self.store.update_progress(job_id, completed)
        self._mirror(item)
        return item

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            if self.jobs_dir is not None:
                self.store.import_legacy(self.jobs_dir)
            self.store.recover_orphans()
            self._executor = ThreadPoolExecutor(max_workers=self.concurrency, thread_name_prefix="cpv-job")
            self._started = True
            self._dispatch()

    def stop(self, wait: bool = False) -> None:
        with self._lock:
            self._started = False
            for _, event in self._active.values():
                event.set()
            executor, self._executor = self._executor, None
            if executor is not None:
                executor.shutdown(wait=wait, cancel_futures=True)

    def submit(self, job: dict[str, Any]) -> dict[str, Any]:
        item = self.store.create(job)
        self._mirror(item)
        with self._lock:
            if not self._started:
                self.start()
            self._dispatch()
        return item

    def _dispatch(self) -> None:
        if not self._started or self._executor is None:
            return
        while len(self._active) < self.concurrency:
            job = self.store.claim_next()
            if job is None:
                return
            cancel_event = threading.Event()
            future = self._executor.submit(self._run_claimed, job, cancel_event)
            self._active[job["id"]] = (future, cancel_event)

    def _safe_failure(self, job_id: str, code: str, message: str) -> None:
        current = self.store.get(job_id)
        if current is None or current.get("state") in {JobState.DONE.value, JobState.FAILED.value, JobState.CANCELLED.value}:
            return
        try:
            self._transition(job_id, JobState.FAILED, message, error_code=code, error_message=message)
        except (KeyError, ValueError):
            return

    def _run_claimed(self, job: dict[str, Any], cancel_event: threading.Event) -> None:
        job_id = job["id"]
        control = JobControl(self, job_id, cancel_event)
        try:
            self.runner(job, control)
            current = self.store.get(job_id)
            if current and current.get("cancel_requested") and current.get("state") not in {
                    JobState.DONE.value, JobState.FAILED.value, JobState.CANCELLED.value}:
                self._transition(job_id, JobState.CANCELLED, "任务已取消", error_code="CANCELLED")
        except JobCancelled as error:
            current = self.store.get(job_id)
            if current and current.get("state") not in {JobState.DONE.value, JobState.FAILED.value, JobState.CANCELLED.value}:
                self._safe_cancel(job_id, str(error.detail or "任务已取消"))
        except VLMError as error:
            self._safe_failure(job_id, error.code, str(error.detail or error.message))
        except AppError as error:
            self._safe_failure(job_id, error.code, str(error.detail or error.message))
        except TimeoutError:
            self._safe_failure(job_id, "TIMEOUT", "任务执行超时")
        except Exception as error:  # noqa: BLE001
            self._safe_failure(job_id, "INTERNAL", str(error)[:500] or "服务内部错误")
        finally:
            with self._lock:
                self._active.pop(job_id, None)
                self._dispatch()

    def _safe_cancel(self, job_id: str, message: str) -> None:
        try:
            self._transition(job_id, JobState.CANCELLED, message, error_code="CANCELLED", error_message=message)
        except (KeyError, ValueError):
            return

    def cancel(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            item = self.store.get(job_id)
            if item is None:
                raise KeyError(job_id)
            if item["state"] in {JobState.DONE.value, JobState.FAILED.value, JobState.CANCELLED.value}:
                raise ValueError(f"任务当前不可取消：{item['state']}")
            item = self.store.request_cancel(job_id)
            active = self._active.get(job_id)
            if active:
                active[1].set()
            else:
                self._mirror(item)
                self._dispatch()
            return item

    def retry(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            item = self.store.get(job_id)
            if item is None:
                raise KeyError(job_id)
            if item["state"] not in {JobState.FAILED.value, JobState.CANCELLED.value}:
                raise ValueError("该任务当前无需重试")
            phase = item.get("phase") or item.get("retry_phase")
            item = self.store.transition(job_id, JobState.QUEUED, "等待重试", attempt=int(item.get("attempt", 1)) + 1,
                                         started_at=_now(), ended_at=None, ended=None,
                                         cancel_requested=False, error_code=None, error_message=None,
                                         retry_phase=phase, reused_alignment=False, completed_samples=0)
            self._mirror(item)
            self._dispatch()
            return item
