"""用配置的视觉模型独立识别一张现场照片的逐塔层数。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import cv2

from ..domain.aggregate import aggregate, normalize_sample
from ..cv.face_crop import save_crop_pair
from ..cv.image_io import read_image
from ..domain.results import write_json, write_text
from ..domain.stages import STAGES, compute_progress, format_floors, stage_config, structure_count
from ..errors import JobCancelled
from .report import call_model, build_single_photo_prompt, encode_image, load_env
from .client import provider_config, create_client, call_json, detail_for_image, model_from_note, VLMError

ROOT = Path(__file__).resolve().parents[3]


def _fingerprint(path: Path, config: list[dict], towers: dict, samples: int, model: str, endpoint: str) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    settings = {"config": config, "towers": towers, "samples": samples, "model": model, "endpoint": endpoint,
                "version": "single-photo-v1"}
    digest.update(json.dumps(settings, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    return digest.hexdigest()


def _tower_crops(image: Path, tower_rois: dict, out: Path, prefix: str) -> tuple[list[dict], tuple[str, ...]]:
    if not isinstance(tower_rois, dict) or not tower_rois:
        return [], ()
    rgb = cv2.cvtColor(read_image(image), cv2.COLOR_BGR2RGB)
    height, width = rgb.shape[:2]
    result, normalized = [], {}
    for index, (tower_id, ratios) in enumerate(tower_rois.items(), start=1):
        if not isinstance(tower_id, str) or not tower_id.strip() or tower_id.strip() != tower_id:
            raise ValueError("塔楼模板的编号无效")
        if not isinstance(ratios, list) or len(ratios) != 4 or not all(isinstance(n, (int, float)) for n in ratios):
            raise ValueError(f"塔楼 {tower_id} 的区域格式须为 [x,y,w,h]")
        x, y, box_width, box_height = ratios
        if min(x, y, box_width, box_height) < 0 or min(box_width, box_height) == 0 or x + box_width > 1.000001 or y + box_height > 1.000001:
            raise ValueError(f"塔楼 {tower_id} 的区域超出照片范围")
        box = (round(x * width), round(y * height), round(box_width * width), round(box_height * height))
        first, second = save_crop_pair(rgb, rgb, box, str(out), f"{prefix}{index:02d}_before.png",
                                       f"{prefix}{index:02d}_after.png", target_edge=1600)
        result.append({"tower_id": tower_id, "part": f"已固定的 {tower_id} 区域", "image": first})
        normalized[tower_id] = ratios
    return result, tuple(normalized)


def analyze(image: Path, *, photo_date: str, project: str, camera: str, out: Path,
            tower_rois: dict | None = None, total_floors: int | None = None,
            samples: int = 3, force: bool = False, progress_file: Path | None = None,
            progress_callback=None, cancel_check=None) -> dict:
    if samples < 1 or samples > 5 or (total_floors is not None and total_floors < 0):
        raise ValueError("采样次数应为 1–5，总层数应为非负数")
    if not image.is_file():
        raise FileNotFoundError(f"照片不存在：{image}")
    out.mkdir(parents=True, exist_ok=True)
    tower_rois = tower_rois or {}
    config = stage_config(total_floors, False)
    load_env()
    provider = provider_config()
    model = provider.model
    if not provider.api_key:
        raise ValueError("请在 .env 中配置 VLM_API_KEY（兼容 DEEPSEEK_API_KEY）")
    provider_identity = json.dumps({"provider": provider.provider, "base_url": provider.base_url,
                                    "model": provider.model, "fallback_provider": provider.fallback_provider,
                                    "fallback_base_url": provider.fallback_base_url,
                                    "fallback_model": provider.fallback_model}, sort_keys=True)
    cache_key = _fingerprint(image, config, tower_rois, samples, model, provider_identity)
    raw_path = out / "vlm_raw.json"
    if not force and raw_path.is_file():
        previous = json.loads(raw_path.read_text(encoding="utf-8"))
        if previous.get("meta", {}).get("cache_key") == cache_key:
            return previous

    crop_dir = out / "crops"
    crops, tower_ids = _tower_crops(image, tower_rois, crop_dir, cache_key[:12] + "_")
    prompt = build_single_photo_prompt(photo_date, config, tower_ids)
    content = [{"type": "text", "text": prompt},
               {"type": "text", "text": f"【唯一输入现场照片，拍摄日期 {photo_date}】"},
               {"type": "image_url", "image_url": {"url": encode_image(str(image), 2048), "detail": detail_for_image("panorama")}}]
    for crop in crops:
        content.extend([{"type": "text", "text": f"【单图局部，固定塔楼编号 {crop['tower_id']}】"},
                        {"type": "image_url", "image_url": {"url": encode_image(crop["image"], 1600), "detail": detail_for_image("crop")}}])

    client = create_client(provider)
    raw_samples = []
    prompt_tokens = completion_tokens = 0
    started = time.perf_counter()
    write_json(progress_file, {"completed": 0}) if progress_file else None
    attempts = 0
    used_models = []
    while len(raw_samples) < samples:
        if cancel_check and cancel_check():
            raise JobCancelled()
        attempts += 1
        if attempts > samples * 3:
            raise ValueError(f"单图模型连续返回无效 JSON，已尝试 {attempts} 次")
        try:
            response, sample, used_note = call_json(client, provider.model, content, think=True, max_tokens=3000,
                                                    model_call=call_model)
            if cancel_check and cancel_check():
                raise JobCancelled()
            model = model_from_note(used_note, provider.model)
            if model not in used_models:
                used_models.append(model)
            sample = normalize_sample(sample, config, set(tower_ids))
        except VLMError as error:
            if error.code != "JSON_INVALID":
                raise
            if progress_file:
                write_json(progress_file, {"completed": len(raw_samples), "attempts": attempts,
                                           "message": f"第 {len(raw_samples) + 1} 次采样解析失败，正在重试：{error}"})
            continue
        except (json.JSONDecodeError, ValueError) as error:
            if progress_file:
                write_json(progress_file, {"completed": len(raw_samples), "attempts": attempts,
                                           "message": f"第 {len(raw_samples) + 1} 次采样解析失败，正在重试：{error}"})
            continue
        structure = next((stage for stage in sample["stages"] if stage["id"] == "structure"), None)
        if structure is None:
            raise ValueError("模型没有返回主体结构计数")
        structure["count"] = {"done": None, "total": None, "inc": None}
        for tower in structure.get("count_detail", []):
            tower["before"] = None
            tower["inc"] = None
        raw_samples.append(sample)
        prompt_tokens += getattr(response.usage, "prompt_tokens", 0) or 0
        completion_tokens += getattr(response.usage, "completion_tokens", 0) or 0
        if progress_file:
            write_json(progress_file, {"completed": len(raw_samples), "attempts": attempts})
        if progress_callback:
            progress_callback(len(raw_samples))

    vlm, aggregation = aggregate(raw_samples, set(tower_ids), count_enabled=True)
    for stage in vlm["stages"]:
        if stage.get("id") == "structure":
            stage["status"] = "in_progress" if stage.get("count_detail") else "unclear"
            for tower in stage.get("count_detail") or []:
                tower["before"] = None
                tower["inc"] = None
    progress = compute_progress(vlm["stages"], config)
    count = structure_count(progress)
    structure = next(stage for stage in progress["stages"] if stage.get("id") == "structure")
    towers = structure.get("count_detail") or []
    complete = [tower for tower in towers if tower.get("done") is not None and tower.get("total")]
    site_total = sum(tower["total"] for tower in complete) if complete and len(complete) == len(towers) else None
    site_done = sum(tower["done"] for tower in towers) if len(towers) > 1 and len(complete) == len(towers) else None
    site_percent = (round(sum(tower["done"] / tower["total"] for tower in complete) / len(complete) * 100, 1)
                    if complete and len(complete) == len(towers) else None)
    with image.open("rb") as photo_file:
        photo_digest_hash = hashlib.sha256()
        for photo_chunk in iter(lambda: photo_file.read(1024 * 1024), b""):
            photo_digest_hash.update(photo_chunk)
    photo_digest = photo_digest_hash.hexdigest()
    meta = {"project": project, "camera": camera, "after_date": photo_date,
            "photo": image.name, "photo_id": image.stem, "photo_digest": photo_digest,
            "tower_rois": tower_rois, "total_floors": total_floors or None,
            "model": model, "models_used": used_models, "provider": provider.provider,
            "provider_base_url": provider.base_url, "fallback_model": provider.fallback_model,
            "samples": samples, "cache_key": cache_key,
            "time": time.strftime("%Y-%m-%d %H:%M:%S")}
    result = {"meta": meta, "vlm": vlm, "progress": progress, "agreement": aggregation["agreement"],
              "tower_samples": aggregation["tower_samples"],
              "review_reasons": aggregation["review_reasons"],
              "metrics": {"model_seconds": round(time.perf_counter() - started, 3),
                          "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
              "single_photo": {"photo_id": image.stem, "floors": site_done, "floors_total": site_total,
                               "tower_count": len(complete), "count_tower": f"{len(complete)} 栋合计",
                               "count_scope": "site", "count_is_estimated": True,
                               "structure_pct": site_percent, "highest_floors": count.get("count_done"),
                               "towers": towers, "status": "model_single_photo", "identity_source": "model" if tower_ids else "ordered_left_to_right",
                               "scope_label": f"单张照片，{model} 独立识别"},
              "evidence": [{"tower_id": crop["tower_id"], "part": crop["part"], "image": Path(crop["image"]).name}
                           for crop in crops]}
    write_json(raw_path, result)
    write_json(out / "vlm_samples.json", raw_samples)
    report = [f"# 单张施工照片楼层识别", "", f"拍摄日期：{photo_date}",
              f"模型：{model}，重复识别 {samples} 次。", "",
              "本报告仅分析这一张照片，未使用相邻日期的楼层数或前后层差。", "",
              f"四栋合计：{site_done if site_done is not None else '无法完整识别'} 栋·层。", "",
              "| 塔楼 | 单图识别层数 | 总层数估计 | 位置描述 |", "|---|---:|---:|---|"]
    for tower in towers:
        report.append(f"| {tower.get('tower_id') or '—'} | {tower.get('done') if tower.get('done') is not None else '—'} | "
                      f"{tower.get('total') if tower.get('total') is not None else '—'} | {str(tower.get('part', '')).replace('|', '/') } |")
    review = aggregation["review_reasons"]
    if review:
        report.extend(["", "需要复核：" + "；".join(review)])
    write_text(out / "report.md", "\n".join(report) + "\n")
    return result


def main(argv=None, progress_callback=None, cancel_check=None) -> None:
    if argv is not None:
        argv = [str(arg) for arg in argv]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--camera", default="历史档案机位")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tower-rois", type=Path)
    parser.add_argument("--total-floors", type=int)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--progress-file", type=Path)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    tower_rois = json.loads(args.tower_rois.read_text(encoding="utf-8-sig")) if args.tower_rois else {}
    result = analyze(args.image.resolve(), photo_date=args.date, project=args.project,
                     camera=args.camera, out=args.out, tower_rois=tower_rois,
                     total_floors=args.total_floors, samples=args.samples,
                     force=args.force, progress_file=args.progress_file,
                     progress_callback=progress_callback, cancel_check=cancel_check)
    photo = result["single_photo"]
    print(f"[单图识别] {photo.get('floors')} 栋·层；T1–T4 逐塔模型结果已保存至 {args.out}")


if __name__ == "__main__":
    main()
