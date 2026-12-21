import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from cpv.vlm import report as vlm_report
from cpv.cli import run_compare as run_compare_cli
from cpv.domain.aggregate import aggregate, normalize_sample, restore_tower_results
from cpv.app.workbench import collect as collect_workbench
from cpv.domain.evaluate import evaluate
from cpv.cv.image_io import write_image
from cpv.app import service
from cpv.app.archive import Archive
from cpv.vlm import single_photo
from cpv.domain.stages import compute_progress, stage_config, structure_count
from cpv.domain.summarize import collect as collect_summary, render as render_summary


def setUpModule():
    os.environ["CPV_ENV_FILE"] = ""
    try:
        from cpv.config import clear_settings_cache
        clear_settings_cache()
    except Exception:
        pass


def returned_sample(a_before=14, a_after=16):
    return {"stages": [
        {"id": "structure", "status": "in_progress", "count_detail": [
            {"tower_id": "B", "before": 7, "done": 12, "part": "右塔"},
            {"tower_id": "A", "before": a_before, "done": a_after, "inc": 99, "part": "左塔"}]},
        {"id": "masonry", "status": "not_started"},
    ], "changes": [], "risks": [], "summary": "测试判读"}


def fake_model(*args, **kwargs):
    usage = SimpleNamespace(prompt_tokens=120, completion_tokens=12)
    message = SimpleNamespace(content=json.dumps(returned_sample(), ensure_ascii=False))
    return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage), "测试"


def finished_job(client, job_id):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        response = client.get(f"/api/job/{job_id}")
        response.raise_for_status()
        job = response.json()
        if job["status"] in ("done", "error"):
            return job
        time.sleep(.1)
    raise AssertionError(f"分析任务超时 {job_id}")


class PipelineTests(unittest.TestCase):
    def invoke_model(self, args, model=fake_model):
        with (patch.object(vlm_report, "create_client", return_value=object()), patch.object(vlm_report, "call_model", side_effect=model),
              patch.dict(os.environ, {"DEEPSEEK_API_KEY": "offline-test"}),
              patch.object(sys, "argv", ["vlm_report.py", *map(str, args)]), redirect_stdout(io.StringIO())):
            vlm_report.main()

    def test_count_and_increment_belong_to_same_tower(self):
        config = stage_config(48, False)
        inputs = [normalize_sample(returned_sample(12, n), config) for n in (14, 17, 24)]
        vlm, meta = aggregate(inputs)
        count = structure_count(compute_progress(vlm["stages"], config))
        self.assertEqual((count["count_tower"], count["count_done"], count["count_inc"]), ("A", 17, 5))
        self.assertEqual((count["count_site_done"], count["count_site_inc"], count["count_site_total"]), (29, 10, 96))
        self.assertEqual(count["count_site_pct"], round((17 / 48 + 12 / 48) * 50, 1))
        self.assertTrue(meta["review_reasons"])
        self.assertEqual(next(stage for stage in vlm["stages"] if stage["id"] == "masonry")["status"], "unclear")
        unknown = structure_count(compute_progress(vlm["stages"], stage_config(None, False)))
        self.assertIsNone(unknown["count_total"])
        self.assertFalse(unknown["counted"])
        self.assertEqual(structure_count(compute_progress(vlm["stages"], stage_config(48, True))), {})

    def test_saved_total_is_shared_and_benchmark_counts_missing_predictions(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            image = root / "前期.png"
            write_image(image, np.full((128, 192, 3), 125, np.uint8))
            roi = root / "towers.json"
            roi.write_text(json.dumps({"A": [0, 0, 0.5, 1], "B": [0.5, 0, 0.5, 1]}), encoding="utf-8")
            output = root / "SITE_1_vlm"
            self.invoke_model(["--before", image, "--after-aligned", image, "--tower-rois", roi,
                               "--out", output, "--before-date", "2025/11/01", "--after-date", "2025-12-01",
                               "--total-floors", 48, "--samples", 3, "--project", "测试工程", "--camera", "东侧"])
            record = json.loads((output / "vlm_raw.json").read_text(encoding="utf-8"))
            self.assertEqual(record["meta"]["days"], 30)
            self.assertEqual(record["metrics"]["prompt_tokens"], 360)
            count = structure_count(record["progress"])
            self.assertEqual((count["count_done"], count["count_inc"], count["count_total"]), (16, 2, 48))
            report = (output / "report.md").read_text(encoding="utf-8")
            self.assertIn("16/48", report)
            self.assertIn("+2 层 / 30 天", report)

            rerendered = root / "rerendered"
            with patch.object(sys, "argv", ["vlm_report.py", "--from-json", str(output / "vlm_raw.json"),
                                            "--out", str(rerendered)]), redirect_stdout(io.StringIO()):
                vlm_report.main()
            self.assertEqual(report, (rerendered / "report.md").read_text(encoding="utf-8"))
            workbench = collect_workbench(root, root / "workbench")[0]
            self.assertEqual((workbench["floors_total"], workbench["inc"], workbench["count_scope"],
                              len(workbench["crops"])), (96, 7, "site", 2))
            self.assertIn("16/48", render_summary(collect_summary(root)))
            truth = {"SITE_1": {"towers": {"A": {"before": 14, "after": 17}}},
                     "missing_result": {"towers": {"A": {"before": 10, "after": 11}}}}
            score = evaluate(root, truth)["accuracy"]["tower_increment"]
            self.assertEqual((score["labeled"], score["scored"], score["coverage"], score["mae_floors"]), (2, 1, 0.5, 1))

    def test_legacy_four_tower_samples_restore_site_counts_and_missing_capture_dates(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            results, workbench = root / "output", root / "workbench"
            results.mkdir()
            config = stage_config(48, False)
            image = root / "photo.png"
            write_image(image, np.full((96, 128, 3), 125, np.uint8))
            cases = (("TNB_3", "2020-07-25", "2020-08-14"),
                     ("TNB_2", "2020-09-02", "2020-10-07"))
            for group, before_date, after_date in cases:
                cv_dir, vlm_dir = results / group, results / f"{group}_vlm"
                cv_dir.mkdir()
                vlm_dir.mkdir()
                outputs = {}
                for field, suffix in (("before", "01_before"), ("after_aligned", "02_after_aligned"),
                                      ("change_grid", "07_change_grid")):
                    output = cv_dir / f"{group.lower()}_{suffix}.png"
                    write_image(output, np.full((96, 128, 3), 125, np.uint8))
                    outputs[field] = str(output)
                record = {"meta": {"project": "TNB", "camera": None, "before": image.name, "after": image.name,
                                   "before_date": before_date, "after_date": after_date, "days": 20,
                                   "samples": 3, "stage_config": config, "model": "test", "time": "test"},
                          "vlm": {"stages": [{"id": "structure", "status": "in_progress", "count": {"done": 11, "total": 48, "inc": 1}, "count_detail": None}],
                                  "summary": "四栋塔楼持续施工"},
                          "progress": {"stages": [{"id": "structure", "factor_source": "count", "count_done": 11,
                                                     "count_total": 48, "count_inc": 1, "counted": True}],
                                       "progress_pct": 8.0, "progress_floor": 8.0, "counted_weight": 35, "total_weight": 100},
                          "agreement": {}}
                (vlm_dir / "vlm_raw.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
                samples = []
                values = ((10, 8, 7, 7), (11, 9, 8, 8), (12, 10, 9, 9))
                for row in values:
                    samples.append({"stages": [{"id": "structure", "status": "in_progress",
                        "count_detail": [{"part": f"旧模型位置描述 {index + 1}", "done": floor, "inc": 1, "total": 48}
                                         for index, floor in enumerate(row)]}]})
                (vlm_dir / "vlm_samples.json").write_text(json.dumps(samples, ensure_ascii=False), encoding="utf-8")
                (cv_dir / f"{group.lower()}_result.json").write_text(json.dumps({"inputs": {"before": str(image), "after": str(image)},
                                                                                   "outputs": outputs, "stats": {}}), encoding="utf-8")
            saved = json.loads((results / "TNB_3_vlm" / "vlm_raw.json").read_text(encoding="utf-8"))
            samples = json.loads((results / "TNB_3_vlm" / "vlm_samples.json").read_text(encoding="utf-8"))
            fixed = restore_tower_results(saved, samples)
            site = structure_count(fixed["progress"])
            self.assertEqual((site["count_site_done"], site["count_site_inc"], site["count_site_total"]), (36, 4, 192))
            structure = next(stage for stage in fixed["progress"]["stages"] if stage["id"] == "structure")
            self.assertEqual([tower["done"] for tower in structure["count_detail"]], [11, 9, 8, 8])
            entries = collect_workbench(results, workbench)
            capture_dates = sorted(entry["after_date"] for entry in entries if entry.get("capture_only"))
            self.assertEqual(capture_dates, ["2020-07-25", "2020-08-14", "2020-09-02", "2020-10-07"])
            self.assertEqual([entry["after_date"] for entry in entries if not entry.get("capture_only")],
                             ["2020-08-14", "2020-10-07"])
            sep2 = next(entry for entry in entries if entry["after_date"] == "2020-09-02")
            self.assertTrue(sep2["capture_only"])
            self.assertIsNone(sep2["progress"])
            self.assertIsNone(sep2["floors"])
            self.assertFalse(sep2["single_photo_analysis"])
            aug = next(entry for entry in entries if entry["after_date"] == "2020-08-14")
            self.assertEqual((aug["floors"], aug["inc"], aug["count_scope"], len(aug["towers"])), (36, 4, "site", 4))

    def test_upload_route_persists_completed_result(self):
        with tempfile.TemporaryDirectory() as temporary:
            jobs = Path(temporary)
            random = np.random.default_rng(11).integers(0, 256, (440, 560, 3), dtype=np.uint8)
            _, encoded = cv2.imencode(".jpg", cv2.GaussianBlur(random, (5, 5), 0))
            photo = encoded.tobytes()
            second_sample = threading.Event()
            resume_analysis = threading.Event()
            sample_count = 0

            def model(*args, **kwargs):
                nonlocal sample_count
                sample_count += 1
                if sample_count == 2:
                    second_sample.set()
                    if not resume_analysis.wait(timeout=20):
                        raise RuntimeError("未验证采样进度")
                return fake_model(*args, **kwargs)

            def run_report(args, progress, cancel_check):
                with (patch.object(vlm_report, "create_client", return_value=object()),
                      patch.object(vlm_report, "call_model", side_effect=model),
                      patch.dict(os.environ, {"DEEPSEEK_API_KEY": "offline-test"}),
                      redirect_stdout(io.StringIO())):
                    vlm_report.main(args, progress_callback=progress, cancel_check=cancel_check)

            with patch.object(service, "JOBS_DIR", jobs), patch.object(service, "_run_vlm_report", side_effect=run_report), TestClient(service.app) as client:
                response = client.post("/api/analyze", data={"total_floors": 48, "samples": 3}, files={
                    "before": ("前期.jpg", photo, "image/jpeg"), "after": ("后期.jpg", photo, "image/jpeg")})
                self.assertEqual(response.status_code, 200, response.text)
                job = response.json()["job_id"]
                try:
                    self.assertTrue(second_sample.wait(timeout=20))
                    running = client.get(f"/api/job/{job}").json()
                    self.assertEqual(running["analysis"], {"phase": "model", "completed_samples": 1, "total_samples": 3})
                    self.assertTrue(running["comparison"]["after"].endswith("run_02_after_aligned.png"))
                    self.assertTrue(running["pair"]["images"]["before"].endswith("before.jpg"))
                finally:
                    resume_analysis.set()
                for _ in range(150):
                    status = client.get(f"/api/job/{job}").json()
                    if status["status"] in {"done", "error"}:
                        break
                    time.sleep(0.1)
                self.assertEqual(status["status"], "done", status)
                self.assertEqual(status["analysis"], {"phase": "done", "completed_samples": 3, "total_samples": 3})
                result = status["result"]
                self.assertEqual((result["floors"], result["total"], result["inc"], result["count_scope"]),
                                 (28, 96, 7, "site"))
                self.assertIn("16/48", result["report"])
                persisted = json.loads((jobs / job / "job.json").read_text(encoding="utf-8"))
                self.assertEqual(persisted["result"], result)
                workbench = client.get("/")
                self.assertEqual(workbench.status_code, 200)
                self.assertIn('"live": true', workbench.text)
                self.assertIn("上传两期照片", workbench.text)

    def test_single_photo_route_runs_configured_model_on_only_one_photo(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            jobs = root / "jobs"
            jobs.mkdir()
            output = root / "output"
            archive = Archive(output / "_archive")
            camera = archive.add_camera("四栋现场", "固定机位")
            pixels = np.random.default_rng(827).integers(0, 256, (340, 480, 3), dtype=np.uint8)
            photo_bytes = cv2.imencode(".jpg", cv2.GaussianBlur(pixels, (5, 5), 0))[1].tobytes()
            photo = archive.add_photo(camera["id"], "2026-11-15", "one-photo.jpg", io.BytesIO(photo_bytes))
            calls = []

            def model(client, model_name, content, think, max_tokens=None):
                images = [part for part in content if part["type"] == "image_url"]
                calls.append((model_name, len(images), content[0]["text"]))
                values = (12, 9, 7, 6)
                answer = {"stages": [{"id": "structure", "status": "in_progress",
                    "evidence": "从左至右四栋楼可见混凝土楼板线",
                    "count": {"done": 12, "total": None, "inc": 0},
                    "count_detail": [{"tower_id": f"T{index + 1}", "part": f"左起第 {index + 1} 栋",
                                      "before": 0, "done": floors, "total": 32, "inc": 0}
                                     for index, floors in enumerate(values)]}],
                    "changes": [], "risks": [], "summary": "只依据当前照片识别。"}
                usage = SimpleNamespace(prompt_tokens=120, completion_tokens=24)
                response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                    content=json.dumps(answer, ensure_ascii=False)))], usage=usage)
                return response, "single-photo-test"

            def run_single(args, progress, cancel_check):
                with (patch.object(single_photo, "create_client", return_value=object()), patch.object(single_photo, "call_model", side_effect=model),
                      patch.dict(os.environ, {"DEEPSEEK_API_KEY": "offline-test"}),
                      redirect_stdout(io.StringIO())):
                    single_photo.main(args, progress_callback=progress, cancel_check=cancel_check)

            with (patch.object(service, "JOBS_DIR", jobs), patch.object(service, "RESULTS_DIR", output),
                  patch.object(service, "ARCHIVE", archive), patch.object(service, "_run_single_photo", side_effect=run_single),
                  TestClient(service.app) as client):
                endpoint = f"/api/archive/cameras/{camera['id']}/photos/{photo['id']}/analyze"
                response = client.post(endpoint, json={"samples": 3, "total_floors": 32})
                self.assertEqual(response.status_code, 200, response.text)
                job = finished_job(client, response.json()["job_id"])
                self.assertEqual(job["status"], "done", job)
                self.assertEqual(len(calls), 3)
                self.assertTrue(all(model_name == "deepseek-flash" and image_count == 1
                                    and "单张照片" in prompt for model_name, image_count, prompt in calls))
                result = job["result"]["photo"]
                self.assertEqual((result["floors"], result["floors_total"], result["inc"]), (34, 128, None))
                self.assertEqual([tower["done"] for tower in result["snapshot_towers"]], [12, 9, 7, 6])
                samples = json.loads((output / "_photo_estimates" / photo["id"] / "vlm_samples.json").read_text(encoding="utf-8"))
                self.assertEqual(len(samples), 3)
                self.assertTrue(all(stage.get("before") is None and stage.get("inc") is None
                                    for sample in samples for stage in sample.get("stages", [])
                                    if stage.get("id") == "structure"))
                details = client.get(f"/api/archive/cameras/{camera['id']}").json()
                self.assertTrue(any(run.get("single_photo") and run["photo"]["single_photo_analysis"]
                                    for run in details["comparisons"]))
                display = next(item for item in collect_workbench(output, root / "workbench")
                               if item.get("photo_id") == photo["id"])
                self.assertTrue(display["single_photo_analysis"])
                self.assertIn("/photo-reports/", display["single_photo_report_url"])
                cached = client.post(endpoint, json={"samples": 3, "total_floors": 32})
                self.assertTrue(cached.json()["cached"])
                self.assertEqual(len(calls), 3)

    def test_dashboard_history_collects_photos_outside_assessed_ranges(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output, workbench = root / "output", root / "workbench"
            output.mkdir()
            store = Archive(output / "_archive")
            camera = store.add_camera("Project", "Camera")
            pixels = np.full((80, 120, 3), 93, np.uint8)
            for day in ("2026-01-01", "2026-01-10", "2026-01-20"):
                payload = cv2.imencode(".jpg", pixels)[1].tobytes()
                with io.BytesIO(payload) as stream:
                    store.add_photo(camera["id"], day, day + ".jpg", stream)
            rows = collect_workbench(output, workbench)
            self.assertEqual([row["after_date"] for row in rows], ["2026-01-01", "2026-01-10", "2026-01-20"])
            self.assertTrue(all(row["camera_id"] == camera["id"] and row["photo_id"] for row in rows))
            self.assertTrue(all(not row["single_photo_analysis"] and row["floors"] is None for row in rows))

    def test_camera_archive_reuses_alignment_and_exports_reviewed_pairs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            jobs = root / "jobs"
            jobs.mkdir()
            store_path = root / "archive"
            store = Archive(store_path)
            noise = np.random.default_rng(17).integers(0, 256, (420, 540, 3), dtype=np.uint8)
            photo = cv2.imencode(".jpg", cv2.GaussianBlur(noise, (5, 5), 0))[1].tobytes()
            invocations = []
            def run_compare(args, timeout, control):
                invocations.append("run_compare.py")
                try:
                    run_compare_cli.main(args)
                except SystemExit as error:
                    if error.code not in (None, 0):
                        raise RuntimeError(f"配准命令退出码 {error.code}") from error

            def run_report(args, progress, cancel_check):
                invocations.append("vlm_report.py")
                if invocations.count("vlm_report.py") == 1:
                    raise TimeoutError("测试超时")
                else:
                    template = Path(args[args.index("--tower-rois") + 1])
                    self.assertEqual(json.loads(template.read_text(encoding="utf-8")), {"A": [0.1, 0.1, 0.65, 0.8]})
                    with (patch.object(vlm_report, "create_client", return_value=object()),
                          patch.object(vlm_report, "call_model", side_effect=fake_model),
                          patch.dict(os.environ, {"DEEPSEEK_API_KEY": "offline-test"}),
                          redirect_stdout(io.StringIO())):
                        vlm_report.main(args, progress_callback=progress, cancel_check=cancel_check)

            with (patch.object(service, "JOBS_DIR", jobs), patch.object(service, "ARCHIVE", store),
                  patch.object(service, "_run_compare", side_effect=run_compare),
                  patch.object(service, "_run_vlm_report", side_effect=run_report), TestClient(service.app) as client):
                def post(path, **fields):
                    response = client.post(path, json=fields)
                    response.raise_for_status()
                    return response.json()

                camera = post("/api/archive/cameras", project="东区工程", name="东南角")
                route = "/api/archive/cameras/" + camera["id"]

                def upload(date):
                    response = client.post("/api/analyze", data={"camera_id": camera["id"], "after_date": date, "total_floors": 48},
                                           files={"after": ("现场.jpg", photo, "image/jpeg")})
                    response.raise_for_status()
                    return response.json()

                first = upload("2026-11-01")
                self.assertIsNone(first["job_id"])
                self.assertEqual(upload("2026-11-01")["photo"]["id"], first["photo"]["id"])
                client.put(route + "/template", json={"towers": {"A": [0.1, 0.1, 0.65, 0.8]}}).raise_for_status()
                invalid = client.put(route + "/template", json={"towers": {"A": [0.8, 0, .5, 1]}})
                self.assertEqual(invalid.status_code, 422)
                second = upload("2026-11-13")
                self.assertEqual(second["before"]["id"], first["photo"]["id"])
                job_id = second["job_id"]
                failed = finished_job(client, job_id)
                self.assertEqual((failed["status"], failed["analysis"]["phase"], failed["retry_available"]), ("error", "model", True))
                client.post(f"/api/job/{job_id}/retry").raise_for_status()
                result = finished_job(client, job_id)
                self.assertEqual((result["status"], result["attempt"], result["reused_alignment"]), ("done", 2, True))
                self.assertEqual(invocations, ["run_compare.py", "vlm_report.py", "vlm_report.py"])
                self.assertEqual(result["result"]["floors"], 16)
                self.assertEqual(result["result"]["crops"][0]["tower_id"], "A")
                pair = {"before_id": first["photo"]["id"], "after_id": second["photo"]["id"]}
                self.assertEqual(post(route + "/compare", **pair, total_floors=48)["job_id"], job_id)

                for count in (17, 18):
                    post(route + "/reviews", **pair, tower="A", before_count=14, after_count=count,
                         note=f"复核版本 {count}", source_job_id=job_id)
                post(route + "/reviews", **pair, tower="C", before_count=5, after_count=8)
                reviews = client.get(route + "/reviews", params=pair).json()["reviews"]
                self.assertEqual([row["after_count"] for row in reviews if row["tower"] == "A"], [18, 17])
                metrics = client.get(route + "/evaluation").json()
                self.assertEqual((metrics["pairs"], metrics["towers"]), (1, 2))
                self.assertEqual(metrics["accuracy"]["tower_increment"]["mae_floors"], 2)
                self.assertEqual(metrics["accuracy"]["tower_increment"]["coverage"], 0.5)
                self.assertEqual(client.get(f"/api/job/{job_id}").json()["result"]["floors"], 16)

                response = client.get(route + "/evaluation.zip")
                response.raise_for_status()
                with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
                    labels = json.loads(bundle.read("labels.json"))
                    group = next(iter(labels))
                    self.assertEqual(labels[group]["towers"]["A"]["after"], 18)
                    self.assertEqual(len([path for path in bundle.namelist() if path.startswith("photos/")]), 2)
                    self.assertIn(f"results/{group}_vlm/vlm_raw.json", bundle.namelist())
                third = upload("2026-11-24")
                self.assertEqual(third["before"]["id"], second["photo"]["id"])
                self.assertEqual(finished_job(client, third["job_id"])["status"], "done")
                alternate = post(route + "/compare", before_id=first["photo"]["id"], after_id=third["photo"]["id"], total_floors=48)
                alternative = finished_job(client, alternate["job_id"])
                self.assertEqual((alternative["status"], alternative["pair"]["before_date"], alternative["pair"]["after_date"]),
                                 ("done", "2026-11-01", "2026-11-24"))
                reopened = Archive(store_path)
                self.assertEqual(len(reopened.photos(camera["id"])), 3)
                self.assertEqual({item["job_id"] for item in reopened.comparisons(camera["id"])},
                                 {job_id, third["job_id"], alternate["job_id"]})
                self.assertEqual(len(reopened.reviews(camera["id"])), 3)
