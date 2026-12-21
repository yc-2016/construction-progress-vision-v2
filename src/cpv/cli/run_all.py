"""
批量跑：自动发现照片对，逐组做对齐差分 + 视觉模型判读，支持失败重试与断点续跑。

照片命名约定（满足任一）：
    TNB_1_1.jpg / TNB_1_2.jpg          -> 组名 TNB_1，第 1/2 张
    site-a_before.jpg / site-a_after.jpg -> 组名 site-a

日期从清单文件读取，也可配置项目、机位、ROI 和图纸总层数。

用法：
    python src/run_all.py --dir baseline-terrsoshi/Resources --dates dates.json
    python src/run_all.py --dir ./新照片 --dates dates.json --samples 3 --force
    python src/run_all.py --dir ./新照片 --only-cv          # 只跑对齐差分，不调模型

照片和选项相同时复用完整产物，--force 可强制重跑。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from ..structured_logging import get_logger, log_event

LOGGER = get_logger("cpv.cli.run_all")

ROOT = Path(__file__).resolve().parents[3]

PAT_NUM = re.compile(r"^(?P<name>.+)_(?P<slot>[12])\.(?P<ext>jpe?g|png)$", re.I)
PAT_WORD = re.compile(r"^(?P<name>.+)_(?P<slot>before|after)\.(?P<ext>jpe?g|png)$", re.I)
SLOT = {"1": "1", "2": "2", "before": "1", "after": "2"}


def discover(img_dir: str) -> list[tuple[str, str, str]]:
    """返回 [(组名, 前期路径, 后期路径)]，按组名排序。"""
    found: dict[str, dict[str, str]] = {}
    for fn in sorted(os.listdir(img_dir)):
        m = PAT_NUM.match(fn) or PAT_WORD.match(fn)
        path = os.path.join(img_dir, fn)
        if not m or not os.path.isfile(path):
            continue
        name = m.group("name")
        if name in {".", ".."}:
            continue
        slot = SLOT[m.group("slot").lower()]
        found.setdefault(name, {})[slot] = path
    out = []
    for name, slots in sorted(found.items()):
        if "1" in slots and "2" in slots:
            out.append((name, slots["1"], slots["2"]))
    return out


def run(script: str, args: list, timeout: int) -> tuple[int, str, str | None]:
    output = StringIO()
    try:
        if script == "run_compare.py":
            from .run_compare import main
        elif script == "vlm_report.py":
            from ..vlm.report import main
        else:
            raise ValueError(f"未知批处理阶段：{script}")
        with redirect_stdout(output), redirect_stderr(output):
            main(args)
    except SystemExit as error:
        return (0 if error.code in (None, 0) else 1), output.getvalue(), "ALIGNMENT_FAILED" if script == "run_compare.py" else "INTERNAL"
    except TimeoutError:
        return 1, output.getvalue() + f"{script} 超时（{timeout} 秒）", "TIMEOUT"
    except Exception as error:  # noqa: BLE001
        code = getattr(error, "code", None) or ("ALIGNMENT_FAILED" if script == "run_compare.py" else "INTERNAL")
        return 1, output.getvalue() + str(error), code
    return 0, output.getvalue(), None


def fingerprint(options: dict, *files: Path) -> str:
    digest = hashlib.sha256(json.dumps(options, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    for file in files:
        content = hashlib.sha256()
        with file.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                content.update(block)
        digest.update(content.digest())
    return digest.hexdigest()


def read_result(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


def run_group(name: str, before: Path, after: Path, settings: dict, args, versions: dict, provider: dict) -> dict:
    cv_dir = args.out / name
    vlm_dir = args.out / f"{name}_vlm"
    cv_path = cv_dir / f"{name.lower()}_result.json"
    vlm_path = vlm_dir / "vlm_raw.json"
    cv_seconds = 0.0
    record = {"group": name, "dates": settings["dates"], "ok": False, "cv_cached": False,
              "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": "run_group",
              "error_code": None}
    cv_key = fingerprint({"version": versions["cv"], "roi": settings["roi"],
                          "names": [before.name, after.name]}, before, after)
    vlm_key = None
    if not args.only_cv:
        vlm_key = fingerprint({"cv_key": cv_key, "version": versions["vlm"], "provider": provider,
                               "dates": settings["dates"], "project": settings["project"], "camera": settings["camera"],
                               "samples": args.samples, "total": settings["total_floors"],
                               "no_count": settings["no_count"], "face_crop": args.face_crop},
                              *([settings["tower_rois"]] if settings["tower_rois"] else []))
    cv = read_result(cv_path)
    outputs = cv.get("outputs") or {}
    if (not args.force and cv.get("cache_key") == cv_key and outputs
            and all(Path(path).is_file() for path in outputs.values())):
        record["cv_cached"] = True
    else:
        cv_args = ["--before", before, "--after", after, "--out", cv_dir, "--tag", name.lower(), "--cache-key", cv_key]
        if settings["roi"]:
            cv_args.extend(["--roi", settings["roi"]])
        started = time.perf_counter()
        rc, log, error_code = run("run_compare.py", cv_args, 240)
        cv_seconds = time.perf_counter() - started
        if rc:
            return {**record, "status": "failed", "stage": "cv", "error_code": error_code or "ALIGNMENT_FAILED", "cv_seconds": round(cv_seconds, 3),
                    "error": log.strip().splitlines()[-1] if log.strip() else f"exit={rc}"}
        cv = read_result(cv_path)
        outputs = cv.get("outputs") or {}
        if cv.get("cache_key") != cv_key or not outputs:
            return {**record, "status": "failed", "stage": "cv", "error_code": "ALIGNMENT_FAILED", "error": "缺少完整配准产物"}
    record["cv_seconds"] = round(cv_seconds, 3)
    record["cv_stats"] = cv.get("stats", {})
    if args.only_cv:
        return {**record, "ok": True, "status": "cached" if record["cv_cached"] else "done"}

    previous = read_result(vlm_path)
    if (not args.force and previous.get("meta", {}).get("cache_key") == vlm_key
            and (vlm_dir / "report.md").is_file() and (vlm_dir / "vlm_samples.json").is_file()
            and all((vlm_dir / crop[key]).is_file() for crop in previous.get("evidence", []) for key in ("before", "after"))):
        return {**record, "ok": True, "status": "cached", "metrics": previous.get("metrics", {})}

    d1, d2 = settings["dates"]
    vlm_args = ["--before", before, "--after", after, "--after-aligned", outputs["after_aligned"],
                "--diff", outputs["change_grid"], "--change-mask", outputs["change_mask"], "--cv-result", cv_path,
                "--out", vlm_dir, "--before-date", d1, "--after-date", d2, "--project", settings["project"],
                "--samples", args.samples, "--cache-key", vlm_key]
    if settings["camera"]:
        vlm_args.extend(["--camera", settings["camera"]])
    if settings["total_floors"] is not None:
        vlm_args.extend(["--total-floors", settings["total_floors"]])
    if settings["no_count"]:
        vlm_args.append("--no-count")
    if settings["tower_rois"]:
        vlm_args.extend(["--tower-rois", settings["tower_rois"]])
    elif args.face_crop:
        vlm_args.append("--face-crop")

    started = time.perf_counter()
    error = "缺少完整报告"
    for attempt in range(1, args.retries + 1):
        rc, log, error_code = run("vlm_report.py", vlm_args, 1800)
        if not rc:
            data = read_result(vlm_path)
            if data.get("meta", {}).get("cache_key") == vlm_key and (vlm_dir / "report.md").is_file():
                return {**record, "ok": True, "status": "done", "attempts": attempt,
                        "vlm_seconds": round(time.perf_counter() - started, 3), "metrics": data.get("metrics", {})}
        elif log.strip():
            last_error_code = error_code or "INTERNAL"
            error = log.strip().splitlines()[-1][:250]
        print(f"  [尝试 {attempt}/{args.retries}] {error}", flush=True)
        if attempt < args.retries:
            time.sleep(5 * attempt)
    vlm_seconds = time.perf_counter() - started
    return {**record, "status": "failed", "stage": "vlm", "error_code": locals().get("last_error_code", "INTERNAL"), "attempts": args.retries,
            "vlm_seconds": round(vlm_seconds, 3), "error": error}


def group_settings(name: str, entry: dict | list, args) -> dict:
    if isinstance(entry, list):
        entry = {"dates": entry}
    if not isinstance(entry, dict):
        raise ValueError(f"{name} 的日期配置应为数组或对象")
    dates = entry.get("dates", ["前期", "后期"])
    if not isinstance(dates, list) or len(dates) != 2 or any(not isinstance(value, str) for value in dates):
        raise ValueError(f"{name} 的 dates 需要两个日期字符串")
    total = args.total_floors if args.total_floors is not None else entry.get("total_floors")
    if total is not None and (type(total) is not int or total < 0):
        raise ValueError(f"{name} 的 total_floors 需要非负整数")
    roi = args.roi or entry.get("roi")
    if isinstance(roi, list):
        roi = ",".join(map(str, roi))
    rois = args.tower_rois
    if not rois and entry.get("tower_rois") and not args.only_cv:
        rois = args.dates.parent / entry["tower_rois"]
    return {"dates": dates, "project": entry.get("project") or name.split("_")[0],
            "camera": entry.get("camera"), "total_floors": total, "roi": roi,
            "tower_rois": rois, "no_count": args.no_count or entry.get("no_count", False)}


def main(argv=None) -> None:
    if argv is not None:
        argv = [str(arg) for arg in argv]
    ap = argparse.ArgumentParser(description="批量分析照片对")
    ap.add_argument("--dir", type=Path, required=True, help="照片目录")
    ap.add_argument("--dates", type=Path, help="日期与项目配置 JSON")
    ap.add_argument("--out", type=Path, default=ROOT / "output")
    ap.add_argument("--samples", type=int, default=3)
    ap.add_argument("--total-floors", type=int, help="统一覆盖图纸总层数")
    ap.add_argument("--no-count", action="store_true")
    ap.add_argument("--face-crop", action=argparse.BooleanOptionalAction, default=True)
    ap.add_argument("--roi", help="全批次比较区域，格式为 x,y,w,h")
    ap.add_argument("--tower-rois", type=Path, help="全批次使用的塔楼 ROI JSON")
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument("--force", action="store_true", help="忽略缓存")
    ap.add_argument("--only-cv", action="store_true", help="只跑配准差分")
    ap.add_argument("--only", help="只跑指定组，组名用逗号分隔")
    args = ap.parse_args(argv)
    if args.samples < 1 or args.retries < 1:
        ap.error("--samples 和 --retries 须为正数")
    try:
        dates = json.loads(args.dates.read_text(encoding="utf-8-sig")) if args.dates else {}
        if not isinstance(dates, dict):
            raise ValueError("日期清单应以组名为键")
        groups = discover(args.dir)
    except (OSError, ValueError) as error:
        ap.error(str(error))
    if args.only:
        pick = {s.strip() for s in args.only.split(",")}
        groups = [g for g in groups if g[0] in pick]
    if not groups:
        ap.error(f"在 {args.dir} 下没有找到符合筛选的照片对")

    provider = {}
    versions = {"cv": fingerprint({}, *(ROOT / name for name in (
        "src/cpv/cv/cpm_core.py", "src/cpv/cli/run_compare.py", "src/cpv/cv/image_io.py",
        "src/cpv/config.py", "src/cpv/errors.py", "src/cpv/app/jobs.py")))}
    if not args.only_cv:
        from ..vlm.report import load_env
        load_env()
        from ..vlm.client import provider_config
        vlm_settings = provider_config()
        provider = {"model": vlm_settings.model, "endpoint": vlm_settings.base_url,
                    "fallback_model": vlm_settings.fallback_model,
                    "fallback_endpoint": vlm_settings.fallback_base_url}
        versions["vlm"] = fingerprint({}, *(ROOT / name for name in (
            "src/cpv/config.py", "src/cpv/errors.py", "src/cpv/app/jobs.py",
            "src/cpv/vlm/report.py", "src/cpv/vlm/client.py", "src/cpv/domain/stages.py",
            "src/cpv/domain/aggregate.py", "src/cpv/cv/face_crop.py")))
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)

    counters = {"done": 0, "failed": 0, "cached": 0}
    for name, before, after in groups:
        start = time.perf_counter()
        print(f"[{name}] {Path(before).name} → {Path(after).name}", flush=True)
        try:
            settings = group_settings(name, dates.get(name, {}), args)
            record = run_group(name, Path(before).resolve(), Path(after).resolve(), settings, args, versions, provider)
        except (OSError, ValueError, KeyError, TypeError) as error:
            record = {"group": name, "ok": False, "status": "failed", "error_code": "UNKNOWN", "event": "run_group",
                      "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "error": str(error)}
            log_event(LOGGER, "run_group_failed", str(error), group=name, error_code="UNKNOWN")
        counters[record["status"]] += 1
        record["seconds"] = round(time.perf_counter() - start, 3)
        with (args.out / "run_log.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        print(f"  {record.get('error') or ('复用完整结果' if record['status'] == 'cached' else '完成')}", flush=True)

    print(f"完成 {counters['done']} 组，复用 {counters['cached']} 组，失败 {counters['failed']} 组")
    if counters["failed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
