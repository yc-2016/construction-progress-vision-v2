"""
工序清单与权重配置。

这是整个方案里唯一需要"按项目定制"的东西：
不同工程（住宅/厂房/市政）的工序和权重完全不同，改这里就行，不用动代码。

weight 是该项在总进度里的占比权重，全部加起来建议 = 100。
"""

from __future__ import annotations

import math

# 状态 -> 折算系数（用于算进度）
STATUS_FACTOR = {
    "done": 1.0,
    "in_progress": 0.5,
    "not_started": 0.0,
    # unclear 不参与分母，避免模型看不清就把进度拉低
}

STAGES: list[dict] = [
    {"id": "earthwork", "name": "土方开挖与基坑支护", "weight": 5,
     "visibility": "exterior",
     "hint": "看基坑轮廓、边坡支护、降水井、土方堆放"},
    {"id": "foundation", "name": "基础与地下室结构", "weight": 12,
     "visibility": "exterior",
     "hint": "看筏板/承台、地下室墙体顶板、地下层数"},
    {"id": "structure", "name": "主体结构（楼板/柱/剪力墙）", "weight": 35,
     "visibility": "exterior", "metric": "count", "unit": "层",
     "count_total": None,  # 已知设计总层数时，按任务配置覆盖
     "hint": "数各塔楼已封顶的楼层数；看模板支撑、钢筋绑扎、混凝土浇筑面"},
    {"id": "masonry", "name": "砌体与二次结构", "weight": 10,
     "visibility": "interior",
     "hint": "看填充墙、构造柱、过梁、圈梁"},
    {"id": "roof", "name": "屋面与防水", "weight": 5,
     "visibility": "exterior",
     "hint": "看屋面找坡层、防水卷材、女儿墙、出屋面结构"},
    {"id": "facade", "name": "外立面（幕墙/门窗/涂料）", "weight": 12,
     "visibility": "exterior",
     "hint": "看玻璃幕墙龙骨与板块、窗框安装、外墙涂料/面砖"},
    {"id": "mep", "name": "机电安装（水/电/暖通）", "weight": 13,
     "visibility": "interior",
     "hint": "看立管、桥架、风管、屋面设备基础、机房"},
    {"id": "finishing", "name": "室内装修", "weight": 6,
     "visibility": "interior",
     "hint": "看隔墙、吊顶、地面找平、公共区域装修"},
    {"id": "landscape", "name": "室外总平与景观", "weight": 2,
     "visibility": "exterior",
     "hint": "看道路硬化、绿化、围挡拆除、场地清理"},
]


def stage_config(total_floors: int | None, no_count: bool) -> list[dict]:
    config = [dict(stage) for stage in STAGES]
    for stage in config:
        if stage.get("metric") == "count":
            if no_count:
                stage["metric"] = "status"
            elif total_floors is not None:
                stage["count_total"] = total_floors or None
    return config


def total_weight(config: list[dict] = STAGES) -> int:
    return sum(s["weight"] for s in config)


def floor_number(value: object) -> float | None:
    """读取 JSON 中有限、非负的楼层值，兼容旧报告的浮点中位数。"""
    if type(value) not in (int, float) or value < 0:
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _count_factor(item: dict, cfg: dict) -> tuple[float | None, dict]:
    """分别保留最高塔指标与全场逐塔平均完成率。"""
    towers = [(n, row) for row in (item.get("count_detail") or [])
              if isinstance(row, dict) and (n := floor_number(row.get("done"))) is not None]
    count = item.get("count")
    if not isinstance(count, dict):
        count = {}
    done = floor_number(count.get("done"))
    selected = count
    if towers:
        done, selected = max(towers, key=lambda tower: tower[0])
    if done is not None:
        design_total = floor_number(cfg.get("count_total")) or None
        tower_totals = [design_total or floor_number(row.get("total")) for _, row in towers]
        tower_factors = [(floor_number(row.get("done")) / total)
                         for (_, row), total in zip(towers, tower_totals)
                         if total and floor_number(row.get("done")) <= total]
        site_factor = sum(tower_factors) / len(tower_factors) if tower_factors else None
        estimated_total = floor_number(selected.get("total")) or None
        total = design_total or estimated_total
        site_done = sum(n for n, _ in towers) if towers and len(towers) == len(tower_factors) else None
        site_total = sum(tower_totals) if tower_totals and len(tower_totals) == len(towers) and all(tower_totals) else None
        site_increments = [floor_number(row.get("inc")) for _, row in towers]
        site_increment = sum(site_increments) if towers and all(value is not None for value in site_increments) else None
        return site_factor if site_factor is not None else (done / total if total and done <= total else None), {
            "factor_source": "count",
            "count_done": done,
            "count_min": min(n for n, _ in towers) if towers else done,
            "count_avg": round(sum(n for n, _ in towers) / len(towers), 1) if towers else done,
            "count_total": total,
            "count_inc": floor_number(selected.get("inc")),
            "count_tower": selected.get("tower_id") or selected.get("part"),
            "count_is_estimated": total is not None and design_total is None,
            "count_site_done": site_done,
            "count_site_total": site_total,
            "count_site_inc": site_increment,
            "count_tower_count": len(towers),
            "count_site_pct": round(site_factor * 100, 1) if site_factor is not None else None,
            "count_site_total_is_estimated": site_total is not None and design_total is None,
            "count_identity_source": "ordered_left_to_right" if any(row.get("identity_source") == "ordered_left_to_right" for _, row in towers) else "model",
        }

    status = str(item.get("status", "unclear")).lower()
    factor = STATUS_FACTOR.get(status)
    return factor, ({"factor_source": "status"} if factor is not None else {})


def compute_progress(vlm_stages: list[dict], config: list[dict] = STAGES) -> dict:
    """
    把模型给出的工序判定折算成加权进度。
    模型只负责"看到什么"，算术由代码做——不让模型直接报百分比。

    同时给出两个数，避免"分母变了进度就跳"的错觉：
      progress_pct   — 只在可判断的工序里算（乐观口径）
      progress_floor — 分母用全部权重，看不清按 0 计（保守口径）

    计数型工序（如主体结构）按"已封顶层数/总层数"折算，比四档状态有分辨率。
    """
    counted = 0.0
    total_w = 0.0
    detail = []
    by_id = {s["id"]: s for s in vlm_stages if isinstance(s, dict) and isinstance(s.get("id"), str)}
    for cfg in config:
        item = by_id.get(cfg["id"], {"id": cfg["id"], "status": "unclear"})
        status = str(item.get("status", "unclear")).lower()
        if cfg.get("metric") == "count":
            factor, extra = _count_factor(item, cfg)
        else:
            factor = STATUS_FACTOR.get(status)
            extra = {"factor_source": "status"} if factor is not None else {}

        base = {**item, "status": status, "name": cfg["name"], "weight": cfg["weight"],
                "visibility": cfg["visibility"], **extra}
        if factor is None:
            detail.append({**base, "counted": False})
            continue
        counted += cfg["weight"] * factor
        total_w += cfg["weight"]
        detail.append({**base, "factor": round(factor, 4), "counted": True})

    tw = total_weight(config)
    return {
        "progress_pct": round(counted / total_w * 100.0, 1) if total_w else 0.0,
        "progress_floor": round(counted / tw * 100.0, 1) if tw else 0.0,
        "counted_weight": round(total_w, 1),
        "total_weight": tw,
        "stages": detail,
    }


def saved_progress(result: dict) -> dict:
    """读取生成报告时保存的进度，旧文件缺少快照时再计算。"""
    progress = result.get("progress")
    required = {"progress_pct", "progress_floor", "counted_weight", "total_weight"}
    if isinstance(progress, dict) and required <= progress.keys() and isinstance(progress.get("stages"), list):
        return progress
    config = result.get("meta", {}).get("stage_config") or STAGES
    return compute_progress(result.get("vlm", {}).get("stages", []), config)


def structure_count(progress: dict) -> dict:
    return next((stage for stage in progress.get("stages", [])
                 if stage.get("id") == "structure" and stage.get("factor_source") == "count"), {})


def structure_pct(count: dict) -> float | None:
    site_pct = floor_number(count.get("count_site_pct"))
    if site_pct is not None:
        return round(site_pct, 1)
    done = floor_number(count.get("count_done"))
    total = floor_number(count.get("count_total"))
    return round(done / total * 100, 1) if done is not None and total and done <= total else None


def format_floors(count: dict) -> str:
    done = floor_number(count.get("count_done"))
    total = floor_number(count.get("count_total"))
    if done is None:
        return "—"
    return f"{done:g}/{total:g}" if total else f"{done:g}"
