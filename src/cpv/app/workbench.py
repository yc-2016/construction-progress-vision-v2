"""
把 output/ 里的分析结果打包成一个可视化工作台（单页 HTML + 本地图片）。

设计取舍：
- 不依赖任何 CDN / 后端，双击 index.html 就能看，方便发给别人
- 图片统一压成 1400px 宽的 JPEG，整个工作台控制在几 MB
- 数据内联进 HTML，避免 file:// 下的跨域限制

用法：python src/build_workbench.py
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

import cv2
from ..domain.aggregate import restore_tower_results
from ..cv.image_io import read_image, write_image
from ..domain.results import alignment_quality, cv_result_dir, read_cv_result, review_reasons, write_text
from ..domain.stages import saved_progress, structure_count, structure_pct
from ..vlm.report import render_report

ROOT = Path(__file__).resolve().parents[3]


def save_jpg(src: Path, dst: Path, max_w: int = 1400, q: int = 86) -> bool:
    try:
        source_mtime = src.stat().st_mtime_ns
        if dst.is_file() and dst.stat().st_mtime_ns >= source_mtime:
            return True
        img = read_image(src)
    except (OSError, ValueError):
        return False
    h, w = img.shape[:2]
    if w > max_w:
        s = max_w / w
        img = cv2.resize(img, (max_w, int(h * s)), interpolation=cv2.INTER_AREA)
    dst.parent.mkdir(parents=True, exist_ok=True)
    write_image(dst, img, [cv2.IMWRITE_JPEG_QUALITY, q])
    return True


def collect(results: Path, workbench: Path) -> list[dict]:
    items = []
    archive_camera_ids = {}
    archive_photo_ids = {}
    archive_db = results / "_archive" / "archive.sqlite3"
    if archive_db.is_file():
        with closing(sqlite3.connect(archive_db, timeout=5)) as connection:
            archive_camera_ids = {(project, camera): camera_id
                                  for camera_id, project, camera in connection.execute(
                                      "SELECT id, project, name FROM camera")}
            archive_photo_ids = {(project, camera, captured): {"id": photo_id, "filename": filename}
                                 for photo_id, project, camera, captured, filename in connection.execute(
                                     "SELECT photo.id, camera.project, camera.name, photo.captured, photo.filename "
                                     "FROM photo JOIN camera ON camera.id=photo.camera_id")}
    for path in sorted(results.glob("*_vlm/vlm_raw.json")):
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            print(f"[跳过] {path.parent.name}：{error}")
            continue
        samples_path = path.with_name("vlm_samples.json")
        try:
            samples = json.loads(samples_path.read_text(encoding="utf-8")) if samples_path.is_file() else []
            d = restore_tower_results(d, samples)
        except (OSError, ValueError, TypeError) as error:
            print(f"[提示] {path.parent.name} 保留已保存的汇总：{error}")
        meta, vlm = d.get("meta", {}), d.get("vlm", {})
        prog = saved_progress(d)
        key = path.parent.name
        project = meta.get("project") or key.split("_")[0]
        camera = meta.get("camera") or "历史档案机位"
        cv = read_cv_result(path)
        st = d.get("alignment") or cv.get("stats", {})
        inl = st.get("inlier_ratio", 0) or 0
        ov = st.get("overlap_ratio", 0) or 0
        cnt = structure_count(prog)
        structure = next((s for s in prog["stages"] if s.get("id") == "structure"), {})
        towers = structure.get("count_detail") or []
        counted_towers = [tower for tower in towers if isinstance(tower.get("done"), (int, float))]
        is_site_total = len(counted_towers) > 1 and len(counted_towers) == len(towers)
        site_done = cnt.get("count_site_done") if is_site_total else None
        site_total = cnt.get("count_site_total") if is_site_total else None
        site_inc = cnt.get("count_site_inc") if is_site_total else None
        review = review_reasons(d)
        report_path = workbench / "assets" / key / "report.md"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        write_text(report_path, render_report(vlm, prog, meta, d))
        # 图片：优先用同组 CV 目录和 vlm 目录里的产物
        cmp_dir = cv_result_dir(path.parent)
        candidates = {}
        for name, field, pattern in (("before", "before", "*01_before.png"),
                                     ("after", "after_aligned", "*02_after_aligned.png"),
                                     ("grid", "change_grid", "*07_change_grid.png")):
            recorded = cv.get("outputs", {}).get(field)
            candidate = cmp_dir / Path(recorded.replace("\\", "/")).name if recorded else None
            candidates[name] = candidate if candidate and candidate.is_file() else next(iter(sorted(cmp_dir.glob(pattern))), None)
        if "evidence" not in d:
            candidates.update(face_before=path.parent / "10_face_before.png",
                              face_after=path.parent / "11_face_after.png")
        imgs = {}
        if meta.get("cv_cache_key") and meta["cv_cache_key"] != cv.get("cache_key"):
            for key_name in ("before", "after", "grid"):
                candidates.pop(key_name)
            review.append("配准已重跑，当前全景图与保存的判读记录属于不同批次")
        for name, src in candidates.items():
            dest = workbench / "assets" / key / f"{name}.jpg"
            if src and save_jpg(src, dest):
                imgs[name] = dest.relative_to(workbench).as_posix()

        crops = []
        for index, crop in enumerate(d.get("evidence", []), start=1):
            urls = {}
            for period in ("before", "after"):
                src = path.parent / Path(crop[period]).name
                dest = workbench / "assets" / key / f"crop_{index:02d}_{period}.jpg"
                if save_jpg(src, dest):
                    urls[period] = dest.relative_to(workbench).as_posix()
            if len(urls) == 2:
                crops.append({"tower_id": crop.get("tower_id"), **urls})

        items.append({
            "key": key,
            "project": project,
            "camera": camera,
            "camera_id": archive_camera_ids.get((project, camera)),
            "before_date": meta.get("before_date", ""),
            "after_date": meta.get("after_date", ""),
            "days": meta.get("days"),
            "samples": meta.get("samples", 1),
            "model": meta.get("model", ""),
            "floors": site_done if is_site_total else cnt.get("count_done"),
            "floors_total": site_total if is_site_total else cnt.get("count_total"),
            "inc": site_inc if is_site_total else cnt.get("count_inc"),
            "count_tower": f"{len(counted_towers)} 栋合计" if is_site_total else cnt.get("count_tower"),
            "count_scope": "site" if is_site_total else "tower",
            "highest_floors": cnt.get("count_done"),
            "highest_inc": cnt.get("count_inc"),
            "count_is_estimated": (cnt.get("count_site_total_is_estimated", False) if is_site_total
                                   else cnt.get("count_is_estimated", False)),
            "single_photo_job": None,
            "towers": towers,
            "struct_pct": structure_pct(cnt),
            "progress": prog.get("progress_floor"),
            "progress_opt": prog.get("progress_pct"),
            "counted": prog.get("counted_weight"),
            "quality": alignment_quality(st),
            "inlier": round(inl * 100, 1) if st else None,
            "overlap": round(ov * 100, 1) if st else None,
            "stages": [{
                "id": s.get("id"), "name": s.get("name"), "weight": s.get("weight"),
                "status": s.get("status"), "evidence": s.get("evidence", ""),
                "confidence": s.get("confidence"),
                "factor_source": s.get("factor_source"),
                "count_done": s.get("count_done"), "count_total": s.get("count_total"),
                "counted": s.get("counted"),
            } for s in prog["stages"]],
            "changes": vlm.get("changes", []),
            "risks": vlm.get("risks", []),
            "summary": vlm.get("summary", ""),
            "agreement": d.get("agreement", {}),
            "review": review,
            "report_url": report_path.relative_to(workbench).as_posix(),
            "crops": crops,
            "images": imgs,
            "_photo_sources": cv.get("inputs", {}),
        })
    single_photo_estimates = {}
    for estimate_path in sorted((results / "_photo_estimates").glob("*/vlm_raw.json")):
        try:
            estimate = json.loads(estimate_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        photo_result = estimate.get("single_photo") or {}
        meta = estimate.get("meta") or {}
        if meta.get("photo_id") and photo_result.get("status") == "model_single_photo":
            single_photo_estimates[meta["photo_id"]] = (estimate, estimate_path.parent)
    captures = {}
    for (project, camera, captured), photo in archive_photo_ids.items():
        source = results / "_archive" / "photos" / photo["filename"]
        if source.is_file():
            captures[(project, camera, captured)] = ({"project": project, "camera": camera}, source)
    for item in items:
        for period, field in (("before", "before_date"), ("after", "after_date")):
            captured = item[field]
            if not captured:
                continue
            source = Path(item["_photo_sources"].get(period, "")) if item.get("_photo_sources") else None
            if not source or not source.is_file():
                fallback = item["images"].get("before" if period == "before" else "after")
                source = workbench / fallback if fallback else None
            capture_key = (item["project"], item["camera"], captured)
            if source and source.is_file():
                captures.setdefault(capture_key, (item, source))
    for (project, camera, captured), (source_item, source) in sorted(captures.items(), key=lambda row: (row[0][0], row[0][2])):
        safe_project = re.sub(r"[^\w.-]+", "_", project, flags=re.UNICODE).strip("._") or "project"
        key = f"{safe_project}_capture_{captured.replace('-', '')}"
        destination = workbench / "assets" / key / "capture.jpg"
        if not save_jpg(source, destination):
            continue
        photo = archive_photo_ids.get((project, camera, captured))
        photo_id = photo["id"] if photo else None
        estimate, estimate_dir = single_photo_estimates.get(photo_id, ({}, None)) if photo else ({}, None)
        if estimate_dir is None:
            legacy_key = next((name for name in single_photo_estimates
                               if (single_photo_estimates[name][0].get("meta", {}).get("project"),
                                   single_photo_estimates[name][0].get("meta", {}).get("camera"),
                                   single_photo_estimates[name][0].get("meta", {}).get("after_date"))
                               == (project, camera, captured)), None)
            if legacy_key:
                estimate, estimate_dir = single_photo_estimates[legacy_key]
        photo_result = estimate.get("single_photo") or {}
        snapshot_towers = photo_result.get("towers") or []
        snapshot_crops = []
        for index, crop in enumerate(estimate.get("evidence", []), start=1):
            source_crop = estimate_dir / Path(crop["image"]).name if estimate_dir else None
            target_crop = workbench / "assets" / key / f"tower_{index:02d}.jpg"
            if source_crop and save_jpg(source_crop, target_crop):
                snapshot_crops.append({"tower_id": crop.get("tower_id"),
                                       "after": target_crop.relative_to(workbench).as_posix()})
        report_path = estimate_dir / "report.md" if estimate_dir else None
        items.append({"key": key, "project": project, "camera": camera,
                      "camera_id": archive_camera_ids.get((project, camera)),
                      "photo_id": estimate.get("meta", {}).get("photo_id") or (photo["id"] if photo else None),
                      "before_date": "", "after_date": captured, "days": None,
                      "samples": estimate.get("meta", {}).get("samples", 0),
                      "floors": photo_result.get("floors"), "floors_total": photo_result.get("floors_total"),
                      "inc": None, "count_tower": photo_result.get("count_tower"),
                      "count_scope": photo_result.get("count_scope"),
                      "count_is_estimated": photo_result.get("count_is_estimated", False),
                      "single_photo_analysis": photo_result.get("status") == "model_single_photo",
                      "single_photo_job": source_item.get("single_photo_job"),
                      "identity_source": photo_result.get("identity_source"),
                      "snapshot_source": None, "snapshot_towers": snapshot_towers,
                      "single_photo_report_url": ("/photo-reports/" + estimate_dir.name + "/report.md") if estimate_dir else None,
                      "count_detail": [], "towers": [], "struct_pct": photo_result.get("structure_pct"),
                      "progress": None, "progress_opt": None, "counted": None, "quality": "—",
                      "inlier": None, "overlap": None, "stages": [], "changes": [], "risks": [],
                      "summary": ("该日期现场照片已由 DeepSeek 独立识别。" if snapshot_towers
                                  else "该日期现场照片尚未完成单图识别。"),
                      "agreement": {},
                      "single_photo_report_url": ("/photo-reports/" + estimate_dir.name + "/report.md") if estimate_dir else None,
                      "review": estimate.get("review_reasons", []), "crops": snapshot_crops,
                      "report_url": ("/photo-reports/" + estimate_dir.name + "/report.md")
                          if report_path and report_path.is_file() else None,
                      "capture_only": True,
                      "images": {"after": (workbench / "assets" / key / "capture.jpg").relative_to(workbench).as_posix()}})
    # 主项目排前面，跨项目样本放最后（避免首屏落在不可计数的样本上）
    prio = {"TNB": 0}
    for item in items:
        item.pop("_photo_sources", None)
    capture_by_date = {}
    paired_items = []
    for item in items:
        if not item.get("capture_only"):
            paired_items.append(item)
            continue
        key = (item["project"], item["after_date"])
        current = capture_by_date.get(key)
        if current is None or (item.get("single_photo_analysis") and not current.get("single_photo_analysis")):
            capture_by_date[key] = item
    items = paired_items + list(capture_by_date.values())
    items.sort(key=lambda x: (prio.get(x["project"], 1), x["project"], x["after_date"], bool(x.get("capture_only"))))
    return items


def render_workbench(items: list[dict], *, live: bool = False) -> str:
    template = Path(__file__).with_name("assets") / "workbench.html"
    parts = {
        "__STYLE__": template.with_name("workbench.css").read_text(encoding="utf-8"),
        "__SCRIPT__": "\n".join(template.with_name(name).read_text(encoding="utf-8")
                                  for name in ("workbench_archive.js", "workbench.js")),
        "__WORKBENCH__": json.dumps({"live": live, "examples": items}, ensure_ascii=False).replace("<", "\\u003c"),
    }
    return re.sub(r"__STYLE__|__SCRIPT__|__WORKBENCH__", lambda match: parts[match[0]],
                  template.read_text(encoding="utf-8"))


def main(argv=None) -> None:
    if argv is not None:
        argv = [str(arg) for arg in argv]
    parser = argparse.ArgumentParser(description="打包本地静态工作台")
    parser.add_argument("--results", type=Path, default=ROOT / "output")
    parser.add_argument("--out", type=Path, default=ROOT / "workbench")
    args = parser.parse_args(argv)
    data = collect(args.results, args.out)
    args.out.mkdir(parents=True, exist_ok=True)
    out = args.out / "index.html"
    write_text(out, render_workbench(data))
    print(f"已生成 {out}，样本 {len(data)} 组")


if __name__ == "__main__":
    main()
