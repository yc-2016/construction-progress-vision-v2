"""本地施工影像工作台，包括档案、分析和人工复核。"""

from __future__ import annotations

import json
import math
import re
import shutil
import time
import uuid
import zipfile
from contextlib import asynccontextmanager
from concurrent.futures import ProcessPoolExecutor, TimeoutError as FutureTimeoutError
from pathlib import Path
from tempfile import TemporaryFile
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..config import ConfigError, get_settings
from ..domain.evaluate import evaluate_paths
from ..domain.results import alignment_quality, capture_date, read_cv_result, write_json
from ..domain.stages import saved_progress, structure_count, structure_pct
from ..errors import AppError, JobCancelled, error_payload
from ..structured_logging import configure_logging, get_logger
from ..vlm import report as vlm_report
from ..vlm import single_photo as single_photo_module
from ..vlm.client import provider_config
from .archive import Archive, pair_name, photo_suffix
from .demo import DEMO_IMAGES_DIR, demo_item
from .jobs import JobManager, JobState, JobStore
from .workbench import collect, render_workbench

LOGGER = get_logger("cpv.app")
ROOT = Path(__file__).resolve().parents[3]
SETTINGS = get_settings()


def _path(value: str | Path) -> Path:
    candidate = Path(value)
    return candidate if candidate.is_absolute() else ROOT / candidate


RESULTS_DIR = _path(SETTINGS.CPV_OUTPUT_DIR)
WORKBENCH_DIR = _path(SETTINGS.CPV_WORKBENCH_DIR)
JOBS_DIR = _path(SETTINGS.CPV_JOBS_DIR)
ARCHIVE = Archive(_path(SETTINGS.CPV_ARCHIVE_DIR))
for _directory in (RESULTS_DIR, JOBS_DIR, WORKBENCH_DIR / "assets", RESULTS_DIR / "_photo_estimates"):
    _directory.mkdir(parents=True, exist_ok=True)

_STORE: JobStore | None = None
_MANAGER: JobManager | None = None
_MANAGER_KEY: tuple[str, int] | None = None


def _job_store() -> JobStore:
    global _STORE, _MANAGER, _MANAGER_KEY
    jobs_path = Path(JOBS_DIR).resolve()
    key = (str(jobs_path), int(SETTINGS.CPV_JOB_CONCURRENCY))
    if _MANAGER is not None and _MANAGER_KEY != key:
        _MANAGER.stop(wait=False)
        _MANAGER = None
        _STORE = None
    if _STORE is None:
        jobs_path.mkdir(parents=True, exist_ok=True)
        _STORE = JobStore(jobs_path / "jobs.sqlite3")
    return _STORE


def _job_manager() -> JobManager:
    global _MANAGER, _MANAGER_KEY
    store = _job_store()
    jobs_path = Path(JOBS_DIR).resolve()
    key = (str(jobs_path), int(SETTINGS.CPV_JOB_CONCURRENCY))
    if _MANAGER is None or _MANAGER_KEY != key:
        if _MANAGER is not None:
            _MANAGER.stop(wait=False)
        _MANAGER = JobManager(store, _execute_job, SETTINGS.CPV_JOB_CONCURRENCY, jobs_path)
        _MANAGER_KEY = key
    _MANAGER.start()
    return _MANAGER


def _ensure_writable(path: Path, label: str) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".cpv-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as error:
        raise ConfigError(label, "可创建且可写的目录", path) from error


@asynccontextmanager
async def lifespan(_app: FastAPI):
    configure_logging(SETTINGS)
    for directory, label in ((RESULTS_DIR, "CPV_OUTPUT_DIR"), (JOBS_DIR, "CPV_JOBS_DIR"),
                             (ARCHIVE.images.parent, "CPV_ARCHIVE_DIR")):
        _ensure_writable(Path(directory), label)
    manager = _job_manager()
    try:
        yield
    finally:
        manager.stop(wait=False)


app = FastAPI(title="施工进度影像工作台", lifespan=lifespan)


class CameraInput(BaseModel):
    project: str = Field(max_length=80)
    name: str = Field(max_length=80)


class TemplateInput(BaseModel):
    towers: dict[str, list[float]]


class PairInput(BaseModel):
    before_id: str
    after_id: str
    samples: int = Field(default=3, ge=1, le=5)
    total_floors: int = Field(default=0, ge=0)
    no_count: bool = False
    rerun: bool = False


class ReviewInput(BaseModel):
    before_id: str
    after_id: str
    tower: str = Field(max_length=80)
    before_count: int | None = Field(default=None, ge=0)
    after_count: int | None = Field(default=None, ge=0)
    note: str = Field(default="", max_length=1500)
    source_job_id: str | None = None


class SinglePhotoInput(BaseModel):
    samples: int = Field(default=3, ge=1, le=5)
    total_floors: int = Field(default=0, ge=0)
    force: bool = False


def _photo_estimate_dir(photo_id: str) -> Path:
    return RESULTS_DIR / "_photo_estimates" / photo_id


def file_url(path: Path) -> str:
    return "/files/" + quote(path.relative_to(Path(JOBS_DIR)).as_posix(), safe="/")


def _compare_process(argv: list[str]) -> None:
    from ..cli.run_compare import main

    try:
        main(argv)
    except SystemExit as error:
        if error.code not in (None, 0):
            raise RuntimeError(f"配准命令退出码 {error.code}") from error


def _run_compare(argv, timeout: float, control) -> None:
    executor = ProcessPoolExecutor(max_workers=1)
    future = executor.submit(_compare_process, [str(value) for value in argv])
    deadline = time.monotonic() + float(timeout)
    try:
        while True:
            control.check_cancel()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("配准任务超时")
            try:
                future.result(timeout=min(0.2, remaining))
                return
            except FutureTimeoutError:
                continue
    except JobCancelled:
        future.cancel()
        raise
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def _run_vlm_report(argv, progress, cancel_check) -> None:
    vlm_report.main([str(arg) for arg in argv], progress_callback=progress, cancel_check=cancel_check)


def _run_single_photo(argv, progress, cancel_check) -> None:
    single_photo_module.main([str(arg) for arg in argv], progress_callback=progress, cancel_check=cancel_check)


def _alignment(path: Path) -> dict | None:
    try:
        comparison = json.loads(path.read_text(encoding="utf-8"))
        outputs = comparison["outputs"]
        if all(Path(outputs[key]).is_file() for key in ("before", "after_aligned", "change_grid", "change_mask")):
            return comparison
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _source_paths(job: dict[str, Any]) -> tuple[Path | None, Path]:
    pair = job.get("pair") or {}
    if job.get("mode") == "single_photo":
        return None, ARCHIVE.photo_path(_photo(pair["camera_id"], pair["after_id"]))
    if pair.get("camera_id"):
        before = ARCHIVE.photo_path(_photo(pair["camera_id"], pair["before_id"]))
        after = ARCHIVE.photo_path(_photo(pair["camera_id"], pair["after_id"]))
        return before, after
    folder = Path(JOBS_DIR) / job["id"]
    sources = job.get("sources") or {}
    before = folder / Path(sources.get("before", "before.jpg")).name
    after = folder / Path(sources.get("after", "after.jpg")).name
    return before, after


def _require_sources(before: Path | None, after: Path) -> None:
    paths = [path for path in (before, after) if path is not None]
    if not all(path.is_file() for path in paths):
        missing = next((str(path) for path in paths if not path.is_file()), "输入源")
        raise AppError("SOURCE_MISSING", f"源文件不存在：{missing}")


def _report_result(job: dict, comparison: dict, report_dir: Path, report: Path, raw_report: Path,
                   images: dict[str, str], samples: int) -> dict[str, Any]:
    try:
        data = json.loads(raw_report.read_text(encoding="utf-8"))
        progress = saved_progress(data)
        count = structure_count(progress)
        structure = next((item for item in progress["stages"] if item.get("id") == "structure"), {})
        tower_rows = structure.get("count_detail") or []
        counted_towers = [row for row in tower_rows if isinstance(row.get("done"), (int, float))]
        site_scope = len(counted_towers) > 1 and len(counted_towers) == len(tower_rows)
        site_done = count.get("count_site_done") if site_scope else None
        site_total = count.get("count_site_total") if site_scope else None
        site_inc = count.get("count_site_inc") if site_scope else None
        crops = [{**crop, "before": file_url(report_dir / Path(crop["before"]).name),
                  "after": file_url(report_dir / Path(crop["after"]).name)} for crop in data.get("evidence", [])]
        review = data.get("review_reasons", [])
        if crops and not crops[0].get("tower_id"):
            images["face_after"] = crops[0]["after"]
        return {
            "floors": site_done if site_scope else count.get("count_done"),
            "total": site_total if site_scope else count.get("count_total"),
            "inc": site_inc if site_scope else count.get("count_inc"),
            "count_scope": "site" if site_scope else "tower",
            "count_tower": f"{len(counted_towers)} 栋合计" if site_scope else count.get("count_tower"),
            "highest_floors": count.get("count_done"), "highest_inc": count.get("count_inc"),
            "count_is_estimated": count.get("count_site_total_is_estimated", False) if site_scope else count.get("count_is_estimated", False),
            "structure_pct": count.get("count_site_pct") if site_scope else structure_pct(count),
            "progress": progress.get("progress_floor"), "days": data["meta"].get("days"), "samples": samples,
            "quality": alignment_quality(comparison.get("stats", {})), "stages": progress["stages"],
            "towers": structure.get("count_detail") or [], "summary": data["vlm"].get("summary", ""),
            "changes": data["vlm"].get("changes", []), "risks": data["vlm"].get("risks", []),
            "images": images, "crops": crops, "review": review, "report": report.read_text(encoding="utf-8"),
            "report_url": file_url(report), "metrics": data.get("metrics", {}),
        }
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise AppError("INTERNAL", f"报告产物无效：{error}") from error


def _execute_pair(job: dict[str, Any], control) -> None:
    before, after = _source_paths(job)
    _require_sources(before, after)
    folder = Path(JOBS_DIR) / job["id"]
    cv_dir, report_dir = folder / "cv", folder / "vlm"
    cv_result = cv_dir / "run_result.json"
    sampling = folder / "sampling.json"
    settings, pair = job.get("settings", {}), job.get("pair", {})
    samples = int(settings.get("samples", job.get("samples_total", 1)))
    retry_phase = job.get("retry_phase")
    comparison = _alignment(cv_result) if retry_phase else None
    reused_alignment = comparison is not None
    control.check_cancel()
    if comparison is None:
        control.transition(JobState.ALIGNING, "正在配准并定位变化")
        args = ["--before", before, "--after", after, "--out", cv_dir, "--tag", "run"]
        _run_compare(args, SETTINGS.CPV_CV_TIMEOUT, control)
        comparison = _alignment(cv_result)
        if comparison is None:
            raise AppError("ALIGNMENT_FAILED", "配准输出不完整")
    cv = comparison["outputs"]
    images = {"before": file_url(Path(cv["before"])), "after": file_url(Path(cv["after_aligned"])),
              "grid": file_url(Path(cv["change_grid"]))}
    control.transition(JobState.READING, "已复用配准，正在重新判读" if reused_alignment else "正在判读施工进度",
                       reused_alignment=reused_alignment, comparison=images)
    report = report_dir / "report.md"
    raw_report = report_dir / "vlm_raw.json"
    use_existing_report = bool(retry_phase == "report" and report.is_file() and raw_report.is_file())
    if not use_existing_report:
        write_json(sampling, {"completed": 0})
        args = ["--before", before, "--after", after, "--after-aligned", cv["after_aligned"],
                "--diff", cv["change_grid"], "--change-mask", cv["change_mask"], "--cv-result", cv_result,
                "--out", report_dir, "--before-date", pair.get("before_date", "前期"),
                "--after-date", pair.get("after_date", "后期"), "--samples", str(samples),
                "--total-floors", str(settings.get("total_floors", 0)), "--face-crop", "--progress-file", sampling]
        if pair.get("camera_id"):
            args.extend(["--project", pair["project"], "--camera", pair["camera"]])
        if settings.get("towers") and not settings.get("no_count"):
            template = folder / "towers.json"
            write_json(template, settings["towers"])
            args.extend(["--tower-rois", template])
        if settings.get("no_count"):
            args.append("--no-count")
        _run_vlm_report(args, control.progress, control.check_cancel)
    control.check_cancel()
    control.transition(JobState.AGGREGATING, "正在整理报告")
    result = _report_result(job, comparison, report_dir, report, raw_report, images, samples)
    control.check_cancel()
    control.transition(JobState.DONE, "分析完成，有待复核项" if result["review"] else "分析完成", result=result,
                       ended=time.time())


def _execute_single(job: dict[str, Any], control) -> None:
    before, image = _source_paths(job)
    _require_sources(before, image)
    folder = Path(JOBS_DIR) / job["id"]
    pair, settings = job.get("pair", {}), job.get("settings", {})
    camera = {**pair, "id": pair["camera_id"], "name": pair["camera"]}
    photo = pair["photo"]
    estimate_dir = _photo_estimate_dir(photo["id"])
    control.transition(JobState.READING, "模型正在独立识别这张现场照片")
    args = ["--image", image, "--date", photo["date"], "--project", camera["project"], "--camera", camera["name"],
            "--out", estimate_dir, "--samples", str(settings["samples"]), "--progress-file", folder / "sampling.json"]
    if settings.get("total_floors"):
        args.extend(["--total-floors", str(settings["total_floors"])])
    if camera.get("tower_rois"):
        template = folder / "tower_rois.json"
        write_json(template, camera["tower_rois"])
        args.extend(["--tower-rois", template])
    if settings.get("force"):
        args.append("--force")
    _run_single_photo(args, control.progress, control.check_cancel)
    control.check_cancel()
    try:
        record = json.loads((estimate_dir / "vlm_raw.json").read_text(encoding="utf-8"))
        item = _single_photo_item(camera, photo, record)
        item["report_url"] = f"/photo-reports/{photo['id']}/report.md"
        item["photo_source"] = image.name
        result = {"photo": item, "report": (estimate_dir / "report.md").read_text(encoding="utf-8"),
                  "metrics": record.get("metrics", {}), "report_url": item["report_url"]}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise AppError("INTERNAL", f"单图报告产物无效：{error}") from error
    control.transition(JobState.AGGREGATING, "正在整理单图报告")
    control.check_cancel()
    control.transition(JobState.DONE, "单图识别完成，有待复核项" if item["review"] else "单图识别完成", result=result,
                       ended=time.time())


def _execute_job(job: dict[str, Any], control) -> None:
    if job.get("mode") == "single_photo":
        _execute_single(job, control)
    else:
        _execute_pair(job, control)


def _job(job_id: str) -> dict[str, Any]:
    job = _job_store().get(job_id)
    if job is None:
        raise HTTPException(404, detail={"error_code": "NOT_FOUND", "message": "未找到该任务", "action": "检查任务编号"})
    return job


def _settings(samples: int, total_floors: int, no_count: bool) -> dict[str, Any]:
    return {"samples": samples, "total_floors": total_floors, "no_count": no_count}


def _start(before: Path | None, after: Path, pair: dict[str, Any], settings: dict[str, Any], mode: str = "pair",
           job_id: str | None = None) -> str:
    job_id = job_id or uuid.uuid4().hex
    folder = Path(JOBS_DIR) / job_id
    folder.mkdir(parents=True, exist_ok=True)
    job = {"id": job_id, "mode": mode, "state": JobState.QUEUED.value, "status": "queued", "phase": "queued",
           "message": "等待分析", "result": None, "samples_total": settings.get("samples", 0),
           "completed_samples": 0, "pair": pair, "settings": settings, "attempt": 1,
           "sources": {"before": before.name, "after": after.name} if before else {"after": after.name},
           "cancel_requested": False, "reused_alignment": False, "comparison": None}
    _job_manager().submit(job)
    return job_id


def _camera(camera_id: str) -> dict:
    camera = ARCHIVE.camera(camera_id)
    if not camera:
        raise HTTPException(404, "未找到机位")
    return camera


def _photo(camera_id: str, photo_id: str) -> dict:
    photo = ARCHIVE.photo(camera_id, photo_id)
    if not photo:
        raise HTTPException(404, "未找到该机位的照片")
    return photo


_HISTORY_IMPORTED = False


def _ensure_history_archive() -> None:
    global _HISTORY_IMPORTED
    if _HISTORY_IMPORTED:
        return
    for report_path in sorted(RESULTS_DIR.glob("*_vlm/vlm_raw.json")):
        try:
            record = json.loads(report_path.read_text(encoding="utf-8"))
            meta = record["meta"]
            project = meta.get("project") or report_path.parent.name.split("_")[0]
            camera_name = meta.get("camera") or "历史档案机位"
            comparison = read_cv_result(report_path)
            sources = comparison.get("inputs", {})
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not sources:
            continue
        camera = ARCHIVE.add_camera(project, camera_name)
        for period in ("before", "after"):
            captured = capture_date(meta.get(period + "_date"))
            source = Path(sources.get(period, ""))
            if captured is None or not source.is_file():
                continue
            try:
                with source.open("rb") as stream:
                    ARCHIVE.add_photo(camera["id"], captured.isoformat(), source.name, stream)
            except (OSError, ValueError):
                continue
    image_dir = ROOT / "baseline-terrsoshi" / "Resources"
    dates_path = ROOT / "dates.json"
    if image_dir.is_dir() and dates_path.is_file():
        try:
            date_map = json.loads(dates_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            date_map = {}
        groups: dict[str, dict[str, Path]] = {}
        for image_path in sorted(image_dir.iterdir()):
            matched = re.fullmatch(r"(.+)_([12])", image_path.stem, re.IGNORECASE)
            if image_path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"} or not matched:
                continue
            groups.setdefault(matched.group(1), {})[matched.group(2)] = image_path
        for group, paths in groups.items():
            if not all(slot in paths for slot in ("1", "2")):
                continue
            group_dates = date_map.get(group)
            if not isinstance(group_dates, list) or len(group_dates) != 2:
                continue
            camera = ARCHIVE.add_camera(group.split("_")[0], "历史档案机位")
            for slot, captured in zip(("1", "2"), group_dates):
                parsed = capture_date(captured)
                if parsed is None:
                    continue
                try:
                    with paths[slot].open("rb") as stream:
                        ARCHIVE.add_photo(camera["id"], parsed.isoformat(), paths[slot].name, stream)
                except (OSError, ValueError):
                    continue
    _HISTORY_IMPORTED = True


def _single_photo_item(camera: dict, photo: dict, record: dict) -> dict:
    result = record.get("single_photo") or {}
    return {"key": f"{camera['project']}_capture_{photo['date'].replace('-', '')}",
            "project": camera["project"], "camera": camera["name"], "camera_id": camera["id"],
            "photo_id": photo["id"], "before_date": "", "after_date": photo["date"], "days": None,
            "samples": record.get("meta", {}).get("samples", 0), "floors": result.get("floors"),
            "floors_total": result.get("floors_total"), "inc": None, "count_tower": result.get("count_tower"),
            "count_scope": result.get("count_scope", "site"), "count_is_estimated": result.get("count_is_estimated", True),
            "single_photo_analysis": result.get("status") == "model_single_photo", "identity_source": result.get("identity_source"),
            "snapshot_towers": result.get("towers") or [], "struct_pct": result.get("structure_pct"),
            "progress": None, "progress_opt": None, "counted": None, "quality": "—", "inlier": None,
            "overlap": None, "stages": [], "changes": [], "risks": [],
            "summary": "该照片已由模型独立识别。" if result.get("status") == "model_single_photo" else "该照片尚未单图识别。",
            "agreement": record.get("agreement", {}), "review": record.get("review_reasons", []),
            "crops": [{"tower_id": evidence.get("tower_id"),
                       "after": f"/photo-reports/{photo['id']}/crops/{evidence['image']}"}
                      for evidence in record.get("evidence", [])],
            "report_url": f"/photo-reports/{photo['id']}/report.md", "capture_only": True,
            "single_photo_model": record.get("meta", {}).get("model"), "images": {"after": photo["url"]}}


def _ordered(before: dict, after: dict) -> None:
    if before["id"] == after["id"]:
        raise HTTPException(422, "请选择两张不同的照片")
    if before["date"] > after["date"]:
        raise HTTPException(422, "后期拍摄日期应在前期日期之后或同一天")


def _compare(camera: dict, before: dict, after: dict, settings: dict, *, rerun: bool = False) -> str:
    _ordered(before, after)
    store = _job_store()
    active = {JobState.QUEUED.value, JobState.ALIGNING.value, JobState.READING.value, JobState.AGGREGATING.value}
    for row in ARCHIVE.comparisons(camera["id"]):
        if (row["before_id"], row["after_id"]) != (before["id"], after["id"]):
            continue
        previous = store.get(row["job_id"])
        if previous is None:
            continue
        expected = {**settings, "towers": camera["towers"]}
        if previous["state"] in active or (not rerun and previous.get("settings") == expected):
            return previous["id"]
    pair = {"camera_id": camera["id"], "project": camera["project"], "camera": camera["name"],
            "before_id": before["id"], "after_id": after["id"], "before_date": before["date"],
            "after_date": after["date"], "images": {"before": before["url"], "after": after["url"]}}
    job_id = _start(ARCHIVE.photo_path(before), ARCHIVE.photo_path(after), pair, {**settings, "towers": camera["towers"]})
    ARCHIVE.remember_comparison(job_id, before["id"], after["id"])
    return job_id


@app.get("/api/config/status")
def config_status():
    return get_settings(reload=True).public_status()


@app.post("/api/analyze")
def analyze(after: UploadFile = File(...), before: UploadFile | None = File(None), before_date: str = Form("前期"),
            after_date: str = Form("后期"), samples: int = Form(3, ge=1, le=5), total_floors: int = Form(0, ge=0),
            no_count: bool = Form(False), camera_id: str = Form(""), before_photo_id: str = Form("")):
    first_date, last_date = capture_date(before_date), capture_date(after_date)
    if first_date and last_date and last_date < first_date:
        raise HTTPException(422, "后期拍摄日期应在前期日期之后或同一天")
    settings = _settings(samples, total_floors, no_count)
    if camera_id:
        camera = _camera(camera_id)
        if last_date is None or (before and first_date is None):
            raise HTTPException(422, "请填写归档照片的拍摄日期")
        if before and before_photo_id:
            raise HTTPException(422, "请从档案选择前期照片，或上传一张新的前期照片")
        captured = last_date.isoformat()
        previous = _photo(camera_id, before_photo_id) if before_photo_id else ARCHIVE.predecessor(camera_id, captured)
        if previous and not before and previous["date"] > captured:
            raise HTTPException(422, "后期拍摄日期应在所选前期之后或同一天")
        try:
            if before:
                previous = ARCHIVE.add_photo(camera_id, first_date.isoformat(), before.filename, before.file)
            incoming = ARCHIVE.add_photo(camera_id, captured, after.filename, after.file)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        job_id = _compare(camera, previous, incoming, settings) if previous else None
        return {"job_id": job_id, "before": previous, "photo": incoming}
    if before is None:
        raise HTTPException(422, "请上传前期照片，或选择归档机位")
    job_id = uuid.uuid4().hex
    folder = Path(JOBS_DIR) / job_id
    folder.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for name, upload in (("before", before), ("after", after)):
        path = folder / (name + photo_suffix(upload.filename))
        with path.open("wb") as stream:
            shutil.copyfileobj(upload.file, stream)
        paths[name] = path
    pair = {"before_date": before_date, "after_date": after_date,
            "images": {key: file_url(path) for key, path in paths.items()}}
    return {"job_id": _start(paths["before"], paths["after"], pair, settings, job_id=job_id)}


def _status_payload(job: dict[str, Any]) -> dict[str, Any]:
    started = job.get("started") or job.get("created_at") or time.time()
    ended = job.get("ended")
    state = job["state"]
    error = None
    if job.get("error_code"):
        error = error_payload(job["error_code"], job.get("error_message"))
        error.pop("detail", None)
    return {"status": job["status"], "state": state, "message": job["message"], "result": job.get("result"),
            "elapsed": round((ended or time.time()) - started, 1), "mode": job.get("mode", "pair"),
            "pair": job.get("pair"), "comparison": job.get("comparison"), "attempt": job.get("attempt", 1),
            "error_code": job.get("error_code"), "error": error, "cancel_requested": bool(job.get("cancel_requested")),
            "retry_available": state in {JobState.FAILED.value, JobState.CANCELLED.value},
            "cancel_available": state in {JobState.QUEUED.value, JobState.ALIGNING.value, JobState.READING.value, JobState.AGGREGATING.value},
            "reused_alignment": job.get("reused_alignment", False), "tower_template": job.get("settings", {}).get("towers", {}),
            "analysis": {"phase": job.get("phase", state), "completed_samples": job.get("completed_samples", 0),
                         "total_samples": job.get("samples_total", 0)}}


@app.get("/api/job/{job_id}")
def job_status(job_id: str):
    return _status_payload(_job(job_id))


@app.post("/api/job/{job_id}/cancel")
def cancel(job_id: str):
    try:
        item = _job_manager().cancel(job_id)
    except KeyError as error:
        raise HTTPException(404, detail={"error_code": "NOT_FOUND", "message": "未找到该任务", "action": "检查任务编号"}) from error
    except ValueError as error:
        raise HTTPException(409, detail={"error_code": "JOB_CONFLICT", "message": str(error), "action": "只能取消排队中或运行中的任务"}) from error
    return _status_payload(item)


@app.post("/api/job/{job_id}/retry")
def retry(job_id: str):
    job = _job(job_id)
    if job["state"] not in {JobState.FAILED.value, JobState.CANCELLED.value}:
        raise HTTPException(409, detail={"error_code": "JOB_CONFLICT", "message": "该任务当前无需重试", "action": "仅失败或取消的任务可重试"})
    try:
        before, after = _source_paths(job)
        _require_sources(before, after)
    except AppError as error:
        raise HTTPException(409, detail=error_payload(error.code, error.detail)) from error
    except (KeyError, HTTPException) as error:
        raise HTTPException(409, detail=error_payload("SOURCE_MISSING", "原始照片已缺失，请重新上传")) from error
    try:
        item = _job_manager().retry(job_id)
    except ValueError as error:
        raise HTTPException(409, detail={"error_code": "JOB_CONFLICT", "message": str(error), "action": "稍后重试"}) from error
    return {"job_id": item["id"]}


@app.get("/api/archive")
def archive_index():
    _ensure_history_archive()
    return {"cameras": ARCHIVE.cameras()}


@app.post("/api/archive/cameras")
def create_camera(body: CameraInput):
    project, name = body.project.strip(), body.name.strip()
    if not project or not name:
        raise HTTPException(422, "请输入项目名称和机位名称")
    return ARCHIVE.add_camera(project, name)


@app.get("/api/archive/cameras/{camera_id}")
def camera_details(camera_id: str):
    _ensure_history_archive()
    camera = _camera(camera_id)
    store = _job_store()
    comparisons = []
    for comparison in ARCHIVE.comparisons(camera_id):
        job = store.get(comparison["job_id"])
        if job is None:
            continue
        result = job.get("result") or {}
        comparisons.append({**comparison, "status": job["status"], "started": job.get("started"),
                            "floors": result.get("floors"), "count_tower": result.get("count_tower"),
                            "inc": result.get("inc"), "count_scope": result.get("count_scope"), "single_photo": False})
    for job in store.list_jobs():
        if job.get("mode") != "single_photo" or job.get("pair", {}).get("camera_id") != camera_id:
            continue
        result = job.get("result") or {}
        item = result.get("photo")
        if item:
            comparisons.append({"job_id": job["id"], "before_id": "", "after_id": job["pair"].get("after_id"),
                                "status": job["status"], "started": job.get("started"), "floors": item.get("floors"),
                                "count_tower": item.get("count_tower"), "inc": None, "count_scope": "site",
                                "single_photo": True, "samples": item.get("samples", 0), "photo": item})
    return {"camera": camera, "photos": ARCHIVE.photos(camera_id), "comparisons": comparisons}


@app.post("/api/archive/cameras/{camera_id}/photos/{photo_id}/analyze")
def analyze_single_photo(camera_id: str, photo_id: str, request: SinglePhotoInput):
    camera = _camera(camera_id)
    photo = _photo(camera_id, photo_id)
    report_path = _photo_estimate_dir(photo_id) / "vlm_raw.json"
    if report_path.is_file() and not request.force:
        try:
            record = json.loads(report_path.read_text(encoding="utf-8"))
            meta = record.get("meta", {})
            load_provider = provider_config()
            if (meta.get("photo_id") == photo_id and meta.get("photo_digest") == photo.get("digest")
                    and meta.get("samples") == request.samples and meta.get("total_floors") == (request.total_floors or None)
                    and meta.get("tower_rois") == camera["towers"] and meta.get("model") == load_provider.model
                    and meta.get("provider_base_url") == load_provider.base_url
                    and meta.get("fallback_model", "") == load_provider.fallback_model):
                return {"cached": True, "photo": _single_photo_item(camera, photo, record), "metrics": record.get("metrics", {})}
        except (OSError, ValueError, TypeError):
            pass
    settings = {"samples": request.samples, "total_floors": request.total_floors, "towers": camera["towers"], "force": request.force}
    previous = _job_store().find_active_single(camera_id, photo_id, settings)
    if previous:
        return {"job_id": previous["id"], "cached": False}
    pair = {"camera_id": camera_id, "project": camera["project"], "camera": camera["name"], "after_id": photo_id,
            "before_date": "", "after_date": photo["date"], "photo": photo, "images": {"after": photo["url"]}}
    job_id = _start(None, ARCHIVE.photo_path(photo), pair, settings, mode="single_photo")
    return {"job_id": job_id, "cached": False}


@app.put("/api/archive/cameras/{camera_id}/template")
def save_template(camera_id: str, body: TemplateInput):
    _camera(camera_id)
    towers = {}
    for tower, box in body.towers.items():
        name = tower.strip()
        if not name or len(name) > 80 or name in towers or len(box) != 4 or not all(math.isfinite(n) for n in box):
            raise HTTPException(422, "请为每个塔楼填写唯一编号和有效区域")
        x, y, w, h = box
        if min(x, y) < 0 or min(w, h) <= 0 or x + w > 1.0000001 or y + h > 1.0000001:
            raise HTTPException(422, "塔楼区域须位于照片内")
        towers[name] = box
    return ARCHIVE.save_template(camera_id, towers)


@app.post("/api/archive/cameras/{camera_id}/compare")
def archive_compare(camera_id: str, body: PairInput):
    job_id = _compare(_camera(camera_id), _photo(camera_id, body.before_id), _photo(camera_id, body.after_id),
                      _settings(body.samples, body.total_floors, body.no_count), rerun=body.rerun)
    return {"job_id": job_id}


@app.get("/api/archive/cameras/{camera_id}/reviews")
def photo_reviews(camera_id: str, before_id: str, after_id: str):
    _ordered(_photo(camera_id, before_id), _photo(camera_id, after_id))
    return {"reviews": [row for row in ARCHIVE.reviews(camera_id) if row["before_id"] == before_id and row["after_id"] == after_id]}


@app.post("/api/archive/cameras/{camera_id}/reviews")
def add_review(camera_id: str, body: ReviewInput):
    _ordered(_photo(camera_id, body.before_id), _photo(camera_id, body.after_id))
    tower = body.tower.strip()
    if not tower or (body.before_count is None and body.after_count is None):
        raise HTTPException(422, "请输入塔楼编号和至少一期已完成层数")
    if body.before_count is not None and body.after_count is not None and body.after_count < body.before_count:
        raise HTTPException(422, "请核对前后楼层数，后期应不少于前期")
    if body.source_job_id and not any((row["job_id"], row["before_id"], row["after_id"]) ==
                                      (body.source_job_id, body.before_id, body.after_id)
                                      for row in ARCHIVE.comparisons(camera_id)):
        raise HTTPException(422, "分析任务与所选照片不匹配")
    return ARCHIVE.add_review(body.before_id, body.after_id, tower, body.before_count, body.after_count,
                              body.note.strip(), body.source_job_id)


def _evaluation(camera_id: str) -> tuple[dict, dict, dict[str, Path]]:
    camera = _camera(camera_id)
    truth, pairs, outputs = {}, {}, {}
    for review in ARCHIVE.reviews(camera_id):
        before_id, after_id = review["before_id"], review["after_id"]
        key = pair_name(before_id, after_id)
        pairs[key] = (before_id, after_id)
        truth.setdefault(key, {"towers": {}})["towers"].setdefault(review["tower"],
                                                                    {"before": review["before_count"], "after": review["after_count"]})
    store = _job_store()
    for run in ARCHIVE.comparisons(camera_id):
        key = pair_name(run["before_id"], run["after_id"])
        if key not in truth or key in outputs:
            continue
        report = Path(JOBS_DIR) / run["job_id"] / "vlm" / "vlm_raw.json"
        job = store.get(run["job_id"])
        if job and report.is_file() and job["state"] == JobState.DONE.value:
            outputs[key] = report
    return truth, {"camera": camera, "pairs": pairs}, outputs


@app.get("/api/archive/cameras/{camera_id}/evaluation")
def evaluation(camera_id: str):
    truth, _, outputs = _evaluation(camera_id)
    scores = evaluate_paths(outputs, truth)
    return {"pairs": len(truth), "towers": sum(len(label["towers"]) for label in truth.values()), "accuracy": scores["accuracy"]}


@app.get("/api/archive/cameras/{camera_id}/evaluation.zip")
def evaluation_zip(camera_id: str):
    truth, manifest, outputs = _evaluation(camera_id)

    def pack():
        with TemporaryFile(mode="w+b", dir=JOBS_DIR) as contents:
            with zipfile.ZipFile(contents, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr("labels.json", json.dumps(truth, ensure_ascii=False, indent=2))
                processed = set()
                pairs = {}
                for group, (before_id, after_id) in manifest["pairs"].items():
                    photos = {period: _photo(camera_id, photo_id) for period, photo_id in (("before", before_id), ("after", after_id))}
                    pairs[group] = {"dates": {period: photo["date"] for period, photo in photos.items()}}
                    for period, photo in photos.items():
                        path = ARCHIVE.photo_path(photo)
                        relative = f"photos/{path.name}"
                        pairs[group][period] = relative
                        if path not in processed:
                            bundle.write(path, relative, compress_type=zipfile.ZIP_STORED)
                            processed.add(path)
                bundle.writestr("manifest.json", json.dumps({**manifest, "pairs": pairs}, ensure_ascii=False, indent=2))
                for group, report in outputs.items():
                    for path in (report, report.with_name("vlm_samples.json")):
                        if path.is_file():
                            bundle.write(path, f"results/{group}_vlm/{path.name}")
            contents.seek(0)
            yield from iter(lambda: contents.read(256 * 1024), b"")

    return StreamingResponse(pack(), media_type="application/zip",
                             headers={"Content-Disposition": f"attachment; filename=evaluation-{camera_id}.zip"})


@app.get("/", response_class=HTMLResponse)
def index():
    _ensure_history_archive()
    items = collect(RESULTS_DIR, WORKBENCH_DIR)
    demo = demo_item()
    if demo is not None:
        # 演示预置结果排在最前，首页默认展示，不等模型识图
        items = [demo, *items]
    return render_workbench(items, live=True)


app.mount("/files", StaticFiles(directory=JOBS_DIR), name="files")
app.mount("/archive-photos", StaticFiles(directory=ARCHIVE.images), name="archive-photos")
app.mount("/assets", StaticFiles(directory=WORKBENCH_DIR / "assets"), name="assets")
app.mount("/photo-reports", StaticFiles(directory=RESULTS_DIR / "_photo_estimates"), name="photo-reports")
if DEMO_IMAGES_DIR.is_dir():
    # 演示图片随仓库走（docs/images），重部署后仍在，不依赖 output/ 临时盘
    app.mount("/demo-images", StaticFiles(directory=DEMO_IMAGES_DIR), name="demo-images")
