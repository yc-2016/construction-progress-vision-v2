import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cpv.app.jobs import JobState, JobStore


class Stage4JobStateTests(unittest.TestCase):
    def test_normal_pair_lifecycle_and_invalid_transition(self):
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / "jobs.sqlite3")
            job = store.create({"id": "job-1", "mode": "pair", "samples_total": 3})
            aligning = store.transition(job["id"], JobState.ALIGNING)
            reading = store.transition(job["id"], JobState.READING)
            aggregating = store.transition(job["id"], JobState.AGGREGATING)
            done = store.transition(job["id"], JobState.DONE, result={"ok": True})

            self.assertEqual((aligning["state"], aligning["phase"]), ("aligning", "align"))
            self.assertEqual((reading["state"], reading["phase"]), ("reading", "model"))
            self.assertEqual(aggregating["phase"], "report")
            self.assertEqual(done["status"], "done")
            self.assertEqual(done["result"], {"ok": True})
            with self.assertRaises(ValueError):
                store.transition(job["id"], JobState.READING)

    def test_cancel_request_and_done_race_end_as_cancelled(self):
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / "jobs.sqlite3")
            job = store.create({"id": "job-2", "mode": "single_photo"})
            reading = store.transition(job["id"], JobState.READING)
            self.assertEqual(reading["phase"], "single_model")
            requested = store.request_cancel(job["id"])
            self.assertTrue(requested["cancel_requested"])
            final = store.transition(job["id"], JobState.AGGREGATING)
            final = store.transition(job["id"], JobState.DONE)

            self.assertEqual(final["state"], "cancelled")
            self.assertEqual(final["error_code"], "CANCELLED")

    def test_terminal_jobs_preserve_error_metadata_and_cannot_be_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / "jobs.sqlite3")
            failed = store.create({"id": "job-3"})
            failed = store.transition(failed["id"], JobState.FAILED, message="network", error_message="network")

            self.assertEqual(failed["state"], "failed")
            self.assertEqual(failed["error_code"], "UNKNOWN")
            self.assertEqual(failed["error_message"], "network")
            with self.assertRaises(ValueError):
                store.transition(failed["id"], JobState.DONE)
            retried = store.transition(failed["id"], JobState.QUEUED)
            self.assertEqual(retried["state"], "queued")
            done = store.create({"id": "job-4"})
            done = store.transition(done["id"], JobState.ALIGNING)
            done = store.transition(done["id"], JobState.READING)
            done = store.transition(done["id"], JobState.AGGREGATING)
            done = store.transition(done["id"], JobState.DONE)
            with self.assertRaises(ValueError):
                store.transition(done["id"], JobState.QUEUED)


if __name__ == "__main__":
    unittest.main()
