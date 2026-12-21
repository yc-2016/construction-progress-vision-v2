"""离线评估楼层判读的重复性和绝对误差。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import mean, median

from .aggregate import highest_count, restore_tower_results
from .results import cv_result_dir, review_reasons, write_json
from .stages import floor_number, saved_progress, structure_count

ROOT = Path(__file__).resolve().parents[3]


def structure(stages: list[dict]) -> dict:
    return next((stage for stage in stages if stage.get("id") == "structure"), {})


def sample_spread(path: Path, record: dict) -> float | None:
    """新结果逐塔比较，历史结果按每次采样的最高塔比较。"""
    rows = record.get("tower_samples") or {}
    if rows:
        spreads = [max(floors) - min(floors) for row in rows.values()
                   if len(floors := row.get("floors", [])) >= 2]
        return max(spreads) if spreads else None
    samples = path.with_name("vlm_samples.json")
    if not samples.is_file():
        return None
    vlms = json.loads(samples.read_text(encoding="utf-8"))
    values = [number for vlm in vlms
              if (number := floor_number(highest_count(structure(vlm.get("stages", []))).get("done"))) is not None]
    return max(values) - min(values) if len(values) >= 2 else None


def _annotation(data: dict, key: str, label: str) -> float | None:
    value = data.get(key)
    if value is None:
        return None
    number = floor_number(value)
    if number is None or not number.is_integer():
        raise ValueError(f"{label}.{key} 需要非负整数或 null")
    return number


def _score(rows: list[dict], metric: str) -> dict:
    references = [row for row in rows if row["metric"] == metric]
    errors = [row["abs_error"] for row in references if row["abs_error"] is not None]
    size, scored = len(references), len(errors)
    return {"labeled": size, "scored": scored, "coverage": scored / size if size else None,
            "mae_floors": round(mean(errors), 3) if errors else None,
            "within_one_floor": sum(error <= 1 for error in errors) / scored if scored else None}


def evaluate(results: Path, truth: dict | None = None) -> dict:
    paths = {cv_result_dir(path.parent).name: path for path in sorted(results.glob("*_vlm/vlm_raw.json"))}
    return evaluate_paths(paths, truth)


def evaluate_paths(paths: dict[str, Path], truth: dict | None = None) -> dict:
    samples, saved = [], {}
    for group, path in paths.items():
        record = json.loads(path.read_text(encoding="utf-8"))
        samples_path = path.with_name("vlm_samples.json")
        if samples_path.is_file():
            record = restore_tower_results(record, json.loads(samples_path.read_text(encoding="utf-8")))
        progress = saved_progress(record)
        count = structure_count(progress)
        spread = sample_spread(path, record)
        meta = record.get("meta", {})
        samples.append({"group": group, "project": meta.get("project") or group.split("_")[0],
                        "after_date": meta.get("after_date"), "sample_count": meta.get("samples", 1),
                        "count_done": count.get("count_done"), "count_inc": count.get("count_inc"),
                        "count_spread_floors": spread, "review_reasons": review_reasons(record),
                        "usage": record.get("metrics", {})})
        saved[group] = progress

    comparisons = []

    def compare(group, tower, metric, actual, predicted):
        if actual is not None:
            number = floor_number(predicted)
            comparisons.append({"group": group, "tower": tower, "metric": metric,
                                "truth": actual, "prediction": number,
                                "abs_error": abs(actual - number) if number is not None else None})

    for group, label in (truth or {}).items():
        if not isinstance(label, dict) or not isinstance(label.get("towers", {}), dict):
            raise ValueError(f"{group} 需要一个含 towers 对象的样本标注")
        progress = saved.get(group, {})
        highest = structure_count(progress)
        compare(group, None, "highest_after", _annotation(label, "highest_after", group), highest.get("count_done"))
        by_tower = {row.get("tower_id"): row for row in structure(progress.get("stages", [])).get("count_detail") or []}
        for tower, counts in label.get("towers", {}).items():
            if not isinstance(counts, dict):
                raise ValueError(f"{group}.{tower} 需要 before 和 after 标注")
            prefix = f"{group}.{tower}"
            before = _annotation(counts, "before", prefix)
            after = _annotation(counts, "after", prefix)
            increment = _annotation(counts, "inc", prefix)
            if before is not None and after is not None:
                if after < before or (increment is not None and increment != after - before):
                    raise ValueError(f"{prefix} 的楼层增量与前后计数不一致")
                increment = after - before
            predicted = by_tower.get(tower, {})
            compare(group, tower, "tower_before", before, predicted.get("before"))
            compare(group, tower, "tower_after", after, predicted.get("done"))
            compare(group, tower, "tower_increment", increment, predicted.get("inc"))

    spreads = [row["count_spread_floors"] for row in samples if row["count_spread_floors"] is not None]
    model_times = [row["usage"]["model_seconds"] for row in samples if "model_seconds" in row["usage"]]
    return {
        "report_count": len(samples),
        "review_count": sum(bool(row["review_reasons"]) for row in samples),
        "review_rate": sum(bool(row["review_reasons"]) for row in samples) / len(samples) if samples else None,
        "repeatability": {"groups_with_repeated_counts": len(spreads),
                          "median_spread_floors": median(spreads) if spreads else None,
                          "max_spread_floors": max(spreads) if spreads else None},
        "model_seconds_median": median(model_times) if model_times else None,
        "truth_available": bool(comparisons),
        "accuracy": {key: _score(comparisons, key)
                     for key in ("highest_after", "tower_before", "tower_after", "tower_increment")},
        "samples": samples,
        "comparisons": comparisons,
    }


def main(argv=None) -> None:
    if argv is not None:
        argv = [str(arg) for arg in argv]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=ROOT / "output", help="包含 <组名>_vlm 的目录")
    parser.add_argument("--truth", type=Path, help="逐塔真值 JSON，格式见 README")
    parser.add_argument("--json", type=Path, help="可选，输出机器可读的评测报告")
    args = parser.parse_args(argv)
    try:
        truth = json.loads(args.truth.read_text(encoding="utf-8-sig")) if args.truth else None
        if args.truth and not isinstance(truth, dict):
            raise ValueError("真值文件应以照片组名为键")
        result = evaluate(args.results, truth)
    except (OSError, ValueError, TypeError) as error:
        parser.error(str(error))
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        write_json(args.json, result)
    repeat = result["repeatability"]
    print(f"读取 {result['report_count']} 组报告，待复核 {result['review_count']} 组。")
    if repeat["groups_with_repeated_counts"]:
        print(f"{repeat['groups_with_repeated_counts']} 组可比较重复判读，极差中位数 "
              f"{repeat['median_spread_floors']:g} 层，最大 {repeat['max_spread_floors']:g} 层。")
    if result["truth_available"]:
        print(json.dumps(result["accuracy"], ensure_ascii=False, indent=2))
    else:
        print("待提供台账或人工独立标注后，可计算楼层绝对误差与命中率。")


if __name__ == "__main__":
    main()
