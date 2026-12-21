"""聚合工序状态和同一塔楼的多次观测。"""

from __future__ import annotations

from collections import Counter, defaultdict
from statistics import median_low

from .stages import STAGES, compute_progress, floor_number

STATUS_ORDER = ("unclear", "not_started", "in_progress", "done")


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def _count(item: dict) -> dict:
    def whole(key: str) -> float | None:
        value = floor_number(item.get(key))
        return value if value is not None and value.is_integer() else None

    done, before, inc = whole("done"), whole("before"), whole("inc")
    if before is None and done is not None and inc is not None and inc <= done:
        before = done - inc
    if done is not None and before is not None:
        inc = done - before if done >= before else None
    elif done is not None and inc is not None and inc > done:
        inc = None
    return {"done": done, "before": before, "inc": inc, "total": whole("total")}


def normalize_sample(data: dict, config: list[dict], tower_ids: set[str] | None = None) -> dict:
    """校验模型输出的类型、已知工序和塔楼编号。"""
    if not isinstance(data, dict) or not isinstance(data.get("stages"), list):
        raise ValueError("模型结果缺少 stages 数组")
    known = {stage["id"]: stage for stage in config}
    stages = {}
    for item in data["stages"]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        sid = item["id"]
        if sid not in known or sid in stages:
            continue
        status = str(item.get("status", "unclear")).lower()
        if status not in STATUS_ORDER or (status == "not_started" and known[sid]["visibility"] == "interior"):
            status = "unclear"
        evidence = item.get("evidence")
        stage = {"id": sid, "status": status, "evidence": evidence if isinstance(evidence, str) else ""}
        confidence = floor_number(item.get("confidence"))
        if confidence is not None and confidence <= 1:
            stage["confidence"] = confidence
        if known[sid].get("metric") == "count":
            reported = item.get("count")
            stage["count"] = _count(reported) if isinstance(reported, dict) and not tower_ids else None
            detail = []
            seen = set()
            for row in _list(item.get("count_detail")):
                if not isinstance(row, dict):
                    continue
                tower = row.get("tower_id")
                tower = tower.strip() if isinstance(tower, str) else ""
                source = row.get("identity_source") or ("model" if tower else "ordered_left_to_right")
                if not tower:
                    tower = sorted(tower_ids)[len(detail)] if tower_ids and len(detail) < len(tower_ids) else f"T{len(detail) + 1}"
                if (tower_ids and tower not in tower_ids) or tower in seen:
                    continue
                part = row.get("part")
                detail.append({"tower_id": tower, "identity_source": source,
                               "part": part if isinstance(part, str) else "",
                               **_count(row)})
                seen.add(tower)
            stage["count_detail"] = detail
        stages[sid] = stage
    if not stages:
        raise ValueError("模型结果中没有可识别的工序")
    return {
        "stages": list(stages.values()),
        "changes": [{"where": str(row.get("where", "")), "what": str(row.get("what", "")),
                     "stage_id": str(row.get("stage_id", ""))}
                    for row in _list(data.get("changes")) if isinstance(row, dict)],
        "risks": [risk for risk in _list(data.get("risks")) if isinstance(risk, str)],
        "summary": data["summary"] if isinstance(data.get("summary"), str) else "",
    }


def highest_count(sample_stage: dict) -> dict:
    """读取单次最高塔观测，兼容历史没有塔楼编号的模型输出。"""
    towers = [row for row in _list(sample_stage.get("count_detail")) if isinstance(row, dict)
              and floor_number(row.get("done")) is not None]
    if towers:
        return max(towers, key=lambda row: row["done"])
    count = sample_stage.get("count")
    return count if isinstance(count, dict) else {}


def _median(values: list[float], required: int) -> float | None:
    return median_low(values) if len(values) >= required else None


def _values(rows: list[dict], key: str) -> list[float]:
    return [value for row in rows if (value := floor_number(row.get(key))) is not None]


def _consensus(rows: list[dict], required: int) -> dict:
    done = _median(_values(rows, "done"), required)
    before = _median(_values(rows, "before"), required)
    inc = _median(_values(rows, "inc"), required)
    if before is not None and done is not None:
        inc = done - before if done >= before else None
    return {"done": done, "before": before, "inc": inc,
            "total": _median(_values(rows, "total"), required)}


def _merge_counts(entries: list[dict], sample_count: int, tower_ids: set[str]) -> tuple[dict, list[str], dict]:
    required = sample_count // 2 + 1
    observations = defaultdict(list)
    for stage in entries:
        seen = set()
        detail = [row for row in _list(stage.get("count_detail")) if isinstance(row, dict)]
        ordered_ids = sorted(tower_ids) if tower_ids else [f"T{index + 1}" for index in range(len(detail))]
        for index, row in enumerate(detail):
            tower = row.get("tower_id")
            tower = tower.strip() if isinstance(tower, str) else ""
            mapped = tower or (ordered_ids[index] if index < len(ordered_ids) else "")
            if mapped and (not tower_ids or mapped in tower_ids) and mapped not in seen:
                observations[mapped].append({**row, "tower_id": mapped,
                                             "identity_source": row.get("identity_source") or ("model" if tower else "ordered_left_to_right")})
                seen.add(mapped)

    review = []
    tower_results = []
    agreement = {}
    for tower in sorted(tower_ids | observations.keys()):
        rows = observations[tower]
        consensus = _consensus(rows, required)
        part = next((row.get("part") for row in rows if row.get("part")), tower)
        sources = sorted({row.get("identity_source", "model") for row in rows})
        tower_results.append({"tower_id": tower, "part": part,
                              "identity_source": "model" if sources == ["model"] else "ordered_left_to_right",
                              **consensus})
        floors = sorted(_values(rows, "done"))
        agreement[tower] = {"floors": floors, "increments": sorted(_values(rows, "inc"))}
        if consensus["done"] is None:
            review.append(f"塔楼 {tower} 可计数的采样仅 {len(floors)}/{sample_count} 次")
        elif floors[-1] - floors[0] > 2:
            review.append(f"塔楼 {tower} 楼层判读范围为 {floors[0]:g}–{floors[-1]:g} 层")
        if consensus["before"] is not None and consensus["done"] is not None and consensus["done"] < consensus["before"]:
            review.append(f"塔楼 {tower} 后期计数低于前期")

    if tower_results:
        selected = highest_count({"count_detail": tower_results})
    else:
        rows = [highest_count(stage) for stage in entries]
        selected = _consensus(rows, required)
        floors = sorted(_values(rows, "done"))
        agreement["highest"] = {"floors": floors, "increments": []}
        selected["inc"] = None  # 缺少稳定编号时无法关联两期塔楼
        review.append("缺少可匹配的塔楼编号，请复核楼层与增量")
        if floors and floors[-1] - floors[0] > 2:
            review.append(f"最高塔楼层判读范围为 {floors[0]:g}–{floors[-1]:g} 层")
    return {"count": selected or None, "count_detail": tower_results}, review, agreement


def aggregate(vlms: list[dict], tower_ids: set[str] | None = None,
              count_enabled: bool = True) -> tuple[dict, dict]:
    if not vlms:
        raise ValueError("没有可聚合的样本")
    by_stage = defaultdict(list)
    for vlm in vlms:
        seen = set()
        for stage in vlm.get("stages", []):
            sid = stage.get("id")
            if sid and sid not in seen:
                by_stage[sid].append(stage)
                seen.add(sid)

    merged = []
    votes, counts, review = {}, {}, []
    for sid, entries in by_stage.items():
        statuses = Counter(stage.get("status", "unclear") for stage in entries)
        statuses["unclear"] += len(vlms) - len(entries)
        status = max(STATUS_ORDER, key=statuses.__getitem__)
        representative = next((stage for stage in entries if stage.get("status") == status), {"id": sid})
        stage = {**representative, "status": status}
        votes[sid] = f"{statuses[status]}/{len(vlms)}"
        if sid == "structure" and count_enabled:
            data, reasons, counts = _merge_counts(entries, len(vlms), tower_ids or set())
            stage.update(data)
            review.extend(reasons)
        merged.append(stage)
    if count_enabled and "structure" not in by_stage:
        review.append("模型未返回主体结构工序")
    elif count_enabled and len(vlms) == 1:
        review.append("楼层仅有一次判读")

    def votes_matched(vlm: dict) -> int:
        values = {stage.get("id"): stage.get("status") for stage in vlm.get("stages", [])}
        return sum(values.get(stage["id"]) == stage["status"] for stage in merged)

    best = max(vlms, key=votes_matched)
    if counts:
        votes["structure:floors"] = "，".join(
            f"{tower} [{', '.join(f'{value:g}' for value in row['floors'])}]"
            for tower, row in counts.items())
    return {**best, "stages": merged}, {"samples": len(vlms), "agreement": votes,
                                        "tower_samples": counts, "review_reasons": review}


def restore_tower_results(record: dict, raw_samples: list[dict]) -> dict:
    """重建旧报告未持久化的分塔楼层中位数与全场合计。"""
    if not raw_samples:
        return record
    prior_progress = record.get("progress") or {}
    prior_structure = next((stage for stage in prior_progress.get("stages", [])
                            if stage.get("id") == "structure"), {})
    if (record.get("tower_samples") and record.get("tower_samples")
            and isinstance(prior_structure.get("count_detail"), list)
            and prior_structure.get("count_site_done") is not None):
        return record
    config = record.get("meta", {}).get("stage_config") or STAGES
    enabled = any(stage.get("id") == "structure" and stage.get("metric") == "count" for stage in config)
    if not enabled:
        return record
    prior_total = floor_number(prior_structure.get("count_total"))
    estimated_legacy_total = False
    if prior_total is not None:
        config = [dict(stage) for stage in config]
        for stage in config:
            if stage.get("id") == "structure" and not floor_number(stage.get("count_total")):
                stage["count_total"] = int(prior_total)
                estimated_legacy_total = True
    known_towers = {row.get("tower_id") for row in record.get("evidence", [])
                    if isinstance(row, dict) and row.get("tower_id")}
    normalized = [normalize_sample(sample, config, known_towers) for sample in raw_samples]
    vlm, agreement = aggregate(normalized, known_towers, count_enabled=True)
    progress = compute_progress(vlm["stages"], config)
    if estimated_legacy_total:
        structure = next((stage for stage in progress["stages"] if stage.get("id") == "structure"), None)
        if structure:
            structure["count_is_estimated"] = True
            structure["count_site_total_is_estimated"] = True
    review = list(record.get("review_reasons") or [])
    review.extend(reason for reason in agreement["review_reasons"] if reason not in review)
    return {**record, "vlm": vlm, "progress": progress, "agreement": agreement["agreement"],
            "tower_samples": agreement["tower_samples"], "review_reasons": review}
