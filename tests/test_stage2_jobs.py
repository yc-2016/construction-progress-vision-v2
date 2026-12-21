import json
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cpv.app import service
from cpv.app.jobs import JobManager, JobState, JobStore
from fastapi import HTTPException


def make_job(job_id: str, state: str = "queued") -> dict:
    return {"id": job_id, "mode": "pair", "state": state, "status": "queued", "phase": "queued",
            "message": "等待分析", "pair": {}, "settings": {"samples": 1}, "samples_total": 1,
            "result": None}


class Stage2JobTests(unittest.TestCase):
    def test_store_migration_and_persistence_reopen(self):
        with TemporaryDirectory() as temporary:
            database = Path(temporary) / "jobs.sqlite3"
            store = JobStore(database)
            created = store.create(make_job("job-1"))
            self.assertEqual(store.transition("job-1", JobState.ALIGNING)["state"], "aligning")
            self.assertEqual(JobStore(database).get("job-1")["state"], "aligning")
            with self.assertRaises(ValueError):
                store.transition(created["id"], JobState.DONE)

    def test_manager_concurrency_queue_and_cancel_queued(self):
        with TemporaryDirectory() as temporary:
            store = JobStore(Path(temporary) / "jobs.sqlite3")
            entered = threading.Event()
            release = threading.Event()
            calls = []

            def runner(job, control):
                calls.append(job["id"])
                entered.set()
                release.wait(5)
                control.check_cancel()
                control.transition(JobState.READING)
                control.transition(JobState.AGGREGATING)
                control.transition(JobState.DONE, result={"ok": True})

            manager = JobManager(store, runner, concurrency=1)
            try:
                manager.submit(make_job("first"))
                self.assertTrue(entered.wait(2))
                manager.submit(make_job("second"))
                self.assertEqual(store.get("second")["state"], "queued")
                cancelled = manager.cancel("second")
                self.assertEqual(cancelled["state"], "cancelled")
                release.set()
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and store.get("first")["state"] != "done":
                    time.sleep(.02)
                self.assertEqual(store.get("first")["state"], "done")
                self.assertEqual(calls, ["first"])
            finally:
                release.set()
                manager.stop(wait=True)

    def test_cancel_running_stops_at_boundary_not_done(self):
        with TemporaryDirectory() as temporary:
            store = JobStore(Path(temporary) / "jobs.sqlite3")
            reached = threading.Event()
            proceed = threading.Event()

            def runner(job, control):
                control.transition(JobState.READING)
                reached.set()
                proceed.wait(3)
                control.check_cancel()
                control.transition(JobState.DONE)

            manager = JobManager(store, runner, concurrency=1)
            try:
                manager.submit(make_job("running"))
                self.assertTrue(reached.wait(2))
                self.assertTrue(manager.cancel("running")["cancel_requested"])
                proceed.set()
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and store.get("running")["state"] not in {"cancelled", "done"}:
                    time.sleep(.02)
                self.assertEqual(store.get("running")["state"], "cancelled")
            finally:
                proceed.set()
                manager.stop(wait=True)

    def test_recover_reading_orphan_and_legacy_import_is_idempotent(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = JobStore(root / "jobs.sqlite3")
            item = make_job("orphan", "reading")
            item.update({"status": "running", "phase": "model"})
            store.create(item)
            recovered = store.recover_orphans()
            self.assertEqual((len(recovered), recovered[0]["state"], recovered[0]["retry_phase"]), (1, "queued", "model"))

            legacy_dir = root / "legacy" / "old"
            legacy_dir.mkdir(parents=True)
            (legacy_dir / "job.json").write_text(json.dumps({"status": "running", "phase": "model"}), encoding="utf-8")
            broken = root / "legacy" / "broken"
            broken.mkdir()
            (broken / "job.json").write_text("{broken", encoding="utf-8")
            self.assertEqual(store.import_legacy(root / "legacy"), 1)
            self.assertEqual(store.import_legacy(root / "legacy"), 0)
            self.assertEqual(store.get("old")["state"], "queued")

    def test_cancel_route_returns_conflict_for_terminal_job(self):
        with TemporaryDirectory() as temporary:
            store = JobStore(Path(temporary) / "jobs.sqlite3")
            store.create(make_job("done", "done"))
            manager = JobManager(store, lambda *_: None, concurrency=1)
            try:
                with patch.object(service, "_job_manager", return_value=manager):
                    with self.assertRaises(HTTPException) as raised:
                        service.cancel("done")
                self.assertEqual(raised.exception.status_code, 409)
            finally:
                manager.stop(wait=True)


if __name__ == "__main__":
    unittest.main()
