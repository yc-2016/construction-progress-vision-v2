"""按项目与机位汇总已有报告。用法：python src/summarize.py [output 目录]"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean, pstdev

from .aggregate import restore_tower_results
from .results import alignment_quality, capture_date, cv_result_dir, read_cv_result, review_reasons, write_text
from .stages import format_floors, saved_progress, structure_count, structure_pct

ROOT = Path(__file__).resolve().parents[3]


def collect(out_root: Path) -> list[dict]:
    rows = []
    for path in sorted(out_root.glob("*/vlm_raw.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            meta = record["meta"]
            sample_path = path.with_name("vlm_samples.json")
            if sample_path.is_file():
                record = restore_tower_results(record, json.loads(sample_path.read_text(encoding="utf-8")))
                meta = record["meta"]
            after = capture_date(meta["after_date"])
            if after is None:
                raise ValueError("后期日期缺失或无法解析")
            progress = saved_progress(record)
        except (OSError, ValueError, TypeError, KeyError) as error:
            print(f"[跳过] {path.parent.name}：{error}")
            continue
        count = structure_count(progress)
        structure = next((stage for stage in progress.get("stages", []) if stage.get("id") == "structure"), {})
        towers = structure.get("count_detail") or []
        complete = [tower for tower in towers if isinstance(tower.get("done"), (int, float))]
        site_total = count.get("count_site_total") if len(complete) > 1 else None
        site_done = count.get("count_site_done") if site_total else None
        site_inc = count.get("count_site_inc") if site_total else None
        group = cv_result_dir(path.parent).name
        stats = record.get("alignment") or read_cv_result(path).get("stats", {})
        inc, days = count.get("count_inc"), meta.get("days")
        rows.append({
            "group": group,
            "project": meta.get("project") or group.split("_")[0],
            "camera": meta.get("camera") or "未指定机位",
            "before_date": meta.get("before_date", "—"),
            "after_date": after,
            "count": count,
            "towers": towers,
            "site_total": site_total,
            "site_done": site_done,
            "site_inc": site_inc,
            "rate": site_inc / days * 30 if isinstance(site_inc, (int, float)) and days and days > 0 else None,
            "structure_pct": count.get("count_site_pct") if site_total else structure_pct(count),
            "progress_floor": progress.get("progress_floor"),
            "counted_weight": progress.get("counted_weight"),
            "quality": alignment_quality(stats),
            "review": review_reasons(record),
            "summary": record.get("vlm", {}).get("summary", ""),
        })
    return sorted(rows, key=lambda row: (row["project"], row["camera"], row["after_date"], row["group"]))


def _timeline(rows: list[dict]) -> list[str]:
    lines = []
    towers = defaultdict(list)
    for row in rows:
        details = [tower for tower in row["towers"] if isinstance(tower.get("done"), (int, float))]
        if details:
            for detail in details:
                towers[detail.get("tower_id") or "未分配塔楼"].append({**row, "observed_floors": detail["done"]})
        elif row["count"].get("count_done") is not None:
            towers[row["count"].get("count_tower") or "最高塔（旧报告未记录塔楼编号）"].append(
                {**row, "observed_floors": row["count"]["count_done"]})
    for tower, observations in towers.items():
        observations_by_date = defaultdict(list)
        for row in observations:
            observations_by_date[row["after_date"]].append(row["observed_floors"])
        dated = sorted(observations_by_date.items())
        if len(dated) < 2:
            continue
        declines = [f"{previous_date} → {current_date}"
                    for (previous_date, previous), (current_date, current) in zip(dated, dated[1:])
                    if min(current) < max(previous)]
        state = "待复核（" + "、".join(declines) + "）" if declines else "各日期未见下降"
        lines.append(f"- {tower}的层数时序检查为{state}。")
    rates = [row["rate"] for row in rows if row["rate"] is not None]
    if rates:
        lines.append(f"- 全场在 {len(rates)} 个区间的平均速率为 {mean(rates):.1f} 栋·层/月，"
                     f"区间间标准差为 {pstdev(rates):.1f} 栋·层/月。")
    return lines


def _number(value: float | int | None, unit: str = "") -> str:
    return f"{value:g}{unit}" if value is not None else "—"


def _cell(value: str) -> str:
    return str(value).replace("|", r"\|").replace("\n", " ").replace("\r", " ")


def render(rows: list[dict]) -> str:
    groups = defaultdict(list)
    for row in rows:
        groups[row["project"], row["camera"]].append(row)
    lines = ["# 多组样本验证汇总", "",
             "全场栋层为各塔已完成楼层数之和。它表示结构量，不是楼栋间可互换的单一高度。", "",
             "| 项目 | 后期日期 | 样本 | 最高塔楼层 | 四栋逐塔前期→后期（新增） | 全场新增 | 速率（栋·层/月） |", "|---|---|---|---|---|---:|---:|"]
    for row in rows:
        tower_counts = "；".join(f"{tower.get('tower_id', '塔楼')} {tower.get('before', '—')}→{tower.get('done', '—')}（+{tower.get('inc', '—')}）"
                                 for tower in row["towers"])
        lines.append(f"| {row['project']} | {row['after_date']} | {row['group']} | "
                     f"{format_floors(row['count']) if row['count'].get('count_done') is not None else '—'} | "
                     f"{tower_counts or '—'} | {_number(row['site_inc'])} | {_number(round(row['rate'], 2) if row['rate'] is not None else None)} |")
    lines.append("")
    for (project, camera), batch in groups.items():
        lines.extend([f"## {project} · {camera}", ""])
        for row in batch:
            count = row["count"]
            floors = format_floors(count)
            if count.get("count_is_estimated"):
                floors += "（总层数估计）"
            lines.append(f"### {row['after_date']} · {row['group']}，{row['before_date']} → {row['after_date']}")
            lines.append("")
            lines.extend(["| 塔楼 | 前期已完成 | 后期已完成 | 本塔新增 | 参照位置 |", "|---|---:|---:|---:|---|"])
            for tower in row["towers"]:
                lines.append(f"| {_cell(tower.get('tower_id') or '未分配')} | {_number(tower.get('before'))} | "
                             f"{_number(tower.get('done'))} | {_number(tower.get('inc'))} | {_cell(tower.get('part', ''))} |")
            if row["site_done"] is not None:
                lines.append(f"| **全场合计** | — | **{row['site_done']:.0f} 栋·层** | "
                             f"**+{row['site_inc']:.0f} 栋·层** | 逐塔楼层相加 |")
            lines.extend(["", f"最高塔为 {floors} 层；结构楼层均值完成度 { _number(row['structure_pct'], '%') }。",
                          f"加权进度（保守） {_number(row['progress_floor'], '%')}；可判权重 {_number(row['counted_weight'])}；配准质量 {row['quality']}。", ""])
        lines.extend(_timeline(batch))
        lines.append("")
        for row in batch:
            if row["review"]:
                lines.append(f"- **{row['group']}待复核**。" + "。".join(row["review"]))
            if row["summary"]:
                lines.append(f"- **{row['group']}**。{row['summary']}")
        lines.append("")
    return "\n".join(lines)


def main(argv=None) -> None:
    if argv is not None:
        argv = [str(arg) for arg in argv]
    parser = argparse.ArgumentParser(description="按项目与机位汇总分析结果")
    parser.add_argument("results", type=Path, nargs="?", default=ROOT / "output")
    args = parser.parse_args(argv)
    rows = collect(args.results)
    if not rows:
        print("未找到含有效后期日期的分析报告。")
        return
    markdown = render(rows)
    path = args.results / "summary.md"
    write_text(path, markdown)
    print(markdown)
    print(f"汇总已写入 {path}")


if __name__ == "__main__":
    main()
