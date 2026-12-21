"""
调用视觉大模型（DeepSeek V4.1 Flash / deepseek-flash）解读两期照片，输出进度报告。

用法：
    # 首次：把 key 填进 .env
    python src/vlm_report.py --before 前期.jpg --after 后期.jpg --out output/A

    # 可选：把 CV 差分结果一起喂进去（推荐，能明显提升定位准确率）
    python src/vlm_report.py --before a.jpg --after b.jpg --out output/A \
        --diff output/A/xxx_07_change_grid.png

    # 只检查提示词和图片负载，不真正调用（不花钱）
    python src/vlm_report.py --before a.jpg --after b.jpg --out output/A --dry-run

设计原则：
    模型只回答"有没有看到某道工序"以及"证据在哪"，
    百分比由 stages.py 用权重算，避免模型随口瞎报数字。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import cv2

from ..config import get_settings
from ..domain.aggregate import aggregate, normalize_sample
from ..cv.cpm_core import _parse_roi
from ..cv.face_crop import make_face_crops, save_crop_pair
from ..cv.image_io import read_image
from ..domain.results import alignment_quality, capture_date, review_reasons, write_json, write_text
from ..domain.stages import STAGES, compute_progress, format_floors, saved_progress, stage_config, structure_count
from ..errors import JobCancelled
from .client import (call_model, call_json, encode_image, provider_config,
                     create_client, detail_for_image, model_from_note)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def load_env(path: str = os.path.join(ROOT, ".env")):
    """兼容旧调用方；配置由 Settings 读取，不写入进程环境。"""
    return get_settings(reload=True)



def _days_between(d1: str, d2: str) -> int | None:
    before, after = capture_date(d1), capture_date(d2)
    return (after - before).days if before is not None and after is not None else None


def build_prompt(before_date: str, after_date: str, has_diff: bool,
                 aligned: bool = True, has_face: bool = False,
                 config: list[dict] = STAGES, tower_ids: tuple[str, ...] = ()) -> str:
    ext = [s for s in config if s.get("visibility") == "exterior"]
    hid = [s for s in config if s.get("visibility") != "exterior"]

    def fmt(items):
        lines = []
        for s in items:
            tag = ("  【计数型：可见时填写楼层】" if s.get("metric") == "count" else "")
            lines.append(f'- id="{s["id"]}"  {s["name"]}（权重{s["weight"]}）  '
                         f'观察要点：{s["hint"]}{tag}')
        return "\n".join(lines)

    stage_lines = (
        "【A. 外露工序 —— 从外部/高位视角通常可以直接看到】\n"
        + fmt(ext)
        + "\n\n【B. 隐蔽工序 —— 多被楼板、脚手架、防护网遮挡，外部视角往往看不到】\n"
        + fmt(hid))

    after_desc = (
        f"【图2】后期现场照片（{after_date}），已由算法透视变换对齐到图1的视角，"
        f"可直接逐区域对比"
        if aligned else
        f"【图2】后期现场照片（{after_date}），拍摄视角可能与图1存在差异，"
        f"请先自行判断两张照片的对应关系再作比较")

    diff_desc = (
        "\n第三张图是算法生成的差分热力图：红色/橙色区块表示两个时期之间像素变化最大的位置。"
        "它只用来帮你定位“哪里变了”，不代表那里一定完成了某道工序，判断仍要以照片本身为准。\n"
        if has_diff else "")

    face_desc = (
        "\n作业面对比图使用前后期同一区域，适合检查顶部新增楼板。绝对层数还需要结合全景的地面基准。\n"
        if has_face else "")
    tower_desc = (
        f"塔楼裁剪图已标记固定编号 {', '.join(tower_ids)}。逐栋输出，并逐字使用这些 tower_id。"
        if tower_ids else
        "从全景按左到右用 T1、T2、T3 标识各塔楼。前后两期同一栋楼使用同一编号，部分遮挡时仍保留它的编号。"
    )
    count_rules = f"""
主体结构计数要求：
- {tower_desc}
- 从地面以上第一层楼板数到最后一块已经浇筑的楼板。模板、支撑和核心筒高出部分不计入。
- 在 count_detail 分别填写每栋塔楼的 before（前期）和 done（后期）。有遮挡、地面基准不明时，对应值填 null。
- 两期层数都能数清时，inc 等于同一塔楼的 done 减 before。如果只能看清两期作业面，直接数新增楼板并说明依据。增量无法确认时填 null。
- 总层数来自明确图纸信息时填 total。仅从画面无法判断最终设计层数时填 null。
- count 摘要可选，包含的 done、inc、total 必须来自同一栋塔楼。summary 概括可见变化，数字集中写在计数字段。
""" if any(stage.get("metric") == "count" for stage in config) else "\n本任务只判工序状态，计数字段填 null。\n"

    return f"""你是建筑工程施工进度评估专家。现在给你同一建筑项目在不同日期的现场照片。

【图1】前期现场照片（{before_date}）
{after_desc}
{diff_desc}
请完成两件事：
1. 判断【后期照片】中下列每道工序的完成状态；
2. 指出从前期到后期，画面里具体新增了什么。

工序清单：
{stage_lines}

status 只能取这四个值之一：
  done         — 该工序已明显完成（例如整栋楼外立面已完工）
  in_progress  — 正在施工中，能看到该工序的作业面/材料/半成品
  not_started  — 画面中明确看不到该工序的痕迹
  unclear      — 视线被遮挡、分辨率不足或不在画面内，无法判断

硬性要求（务必遵守）：
- 只依据画面可见证据，绝对不要推测或编造。
- 判断不了就写 unclear，这是允许的，不要为了凑数硬猜。
- 不要输出任何百分比数字，进度由程序计算。
- evidence 里必须写明画面位置和可见特征，例如"左侧塔楼第12层顶板已完成浇筑，其上方有钢管脚手架和未拆模板"。
- 判断 A 类外露工序时：如果画面里确实看不到该工序应有的完成痕迹（例如外墙通体还是裸露混凝土、
  屋面还是结构层），可以判 not_started，并在 evidence 里说明"看不到什么"作为依据。
- 判断 B 类隐蔽工序时：严禁写 not_started。被遮挡、看不见内部，一律写 unclear。
  不要因为"整体还在结构施工阶段，所以装修应该没开始"这类推测而下结论，那是推测不是观察。
- 如果两张图不是同一建筑或视角差异过大导致无法对应，在 risks 里明确指出。
- done 的判定门槛要严，必须"完成面完整可见"才算：
  · 土方开挖：只有基坑回填到位、场地平整、无明显开挖面时才可判 done；
    只要还能看到裸露土方、碎石垫层、边坡支护未拆，一律 in_progress。
  · 基础与地下室：只有所有塔楼出地面且地下结构无裸露施工面时才可判 done；
    只要还能看到筏板钢筋、柱头外露、模板未拆，一律 in_progress。
  · 判不准就写 unclear，不要往 done 上靠。done 是这四个状态里最容易犯错的。

{count_rules}

只输出一个 JSON 对象，不要任何解释文字、不要 markdown 代码块，格式如下：
{{
  "stages": [
    {{"id": "工序id", "status": "done|in_progress|not_started|unclear",
      "evidence": "画面位置 + 可见特征", "confidence": 0.0,
      "count": null,
      "count_detail": [{{"tower_id": "T1", "part": "塔楼位置与证据", "before": null,
                         "done": null, "total": null, "inc": null}}]}}
  ],
  "changes": [
    {{"where": "画面位置", "what": "新增/变化的具体内容", "stage_id": "对应工序id"}}
  ],
  "risks": ["值得注意的问题，没有就给空数组"],
  "summary": "一句话概括本期进展"
}}

注意：只有计数型工序需要填 count 和 count_detail，其余工序这两个字段填 null 或省略即可。"""


def build_single_photo_prompt(photo_date: str, config: list[dict], tower_ids: tuple[str, ...] = ()) -> str:
    structure = next(stage for stage in config if stage.get("id") == "structure")
    total = structure.get("count_total")
    prior = f"图纸总层数 {total} 层" if total else "没有提供可靠的图纸总层数"
    ids = (f"必须使用编号 {', '.join(tower_ids)}。每个编号对应一张放大的单塔立面 crop。"
           if tower_ids else
           "按照片中每栋塔楼的位置从左至右编号 T1、T2、T3、T4。四栋分别计数，不合并，也不因遮挡而删除编号。")
    return f"""你是现场施工影像识别员。现在只有一张日期为 {photo_date} 的工地照片及可选的逐栋放大 crop。

这是一项单图识别。禁止猜测相邻日期或时间序列的楼层；不得编造两期增量。只从这张照片中可见的结构楼板识别各栋已完成层数。

主体结构逐塔识别要求：
- {ids}
- 识别已经浇筑成型的混凝土楼板。钢筋、模板、脚手架、核心筒高出楼板的部分均不计作一层。
- 每栋用 count_detail 的 done 填已完成楼层。地面基准或楼层边界看不清时填 null，并在 part 和 evidence 说明。
- before 和 inc 必须为 null，因为输入不包含另一时期照片。
- {prior}。仅在能看清足够层高规律时估计各栋总层数，否则 total 填 null 并在证据中说明。
- count.done 可填写最高塔 visible 层数，count.inc 必须为 null。各塔位置描述和 tower_id 在每次采样保持一致。
- 不要把画面中背景已建成的高楼误认为工地结构。

其它工序只能根据这张照片中明确可见的证据判断。遮挡或无法观察的工序使用 unclear。不要报告工期、变化或新增内容。

仅输出 JSON 对象，格式如下：
{{
  "stages": [
    {{"id":"structure","status":"in_progress|unclear",
      "evidence":"逐栋结构层识别的可见线索","confidence":0.0,
      "count":{{"done":null,"total":null,"inc":null}},
      "count_detail":[{{"tower_id":"T1","part":"画面位置与可见楼板线","before":null,"done":null,"total":null,"inc":null}}]}}
  ],
  "changes":[], "risks":[], "summary":"注明单张照片中实际可见的施工状态"
}}"""



def render_report(vlm: dict, prog: dict, meta: dict,
                  agg: dict | None = None) -> str:
    rows = ["| 工序 | 状态 | 折算依据 | 权重 | 证据 | 置信度 |",
            "|---|---|---|---|---|---|"]
    label = {"done": "已完成", "in_progress": "进行中",
             "not_started": "未开始", "unclear": "看不清"}
    for s in prog["stages"]:
        raw = next((x for x in vlm.get("stages", [])
                    if x.get("id") == s.get("id")), {})
        if s.get("factor_source") == "count":
            basis = f"最高塔 {format_floors(s)} 层"
            if s.get("count_site_done") is not None:
                site_total = s.get("count_site_total")
                total = f"/{site_total:g}" if isinstance(site_total, (int, float)) else ""
                basis += f"；{s.get('count_tower_count', 0)} 栋合计 {s['count_site_done']:g}{total} 栋·层"
            if s.get("count_is_estimated") or s.get("count_site_total_is_estimated"):
                basis += "（总层数估计）"
        elif s.get("counted"):
            basis = f"状态折算 ×{s.get('factor')}"
        else:
            basis = "不计入"
        rows.append(
            f"| {s['name']} | {label.get(raw.get('status', 'unclear'), '—')} "
            f"| {basis} | {s['weight']} "
            f"| {str(raw.get('evidence', '')).replace('|', '/')} "
            f"| {raw.get('confidence', '')} |")

    cnt = structure_count(prog)
    count_line = ""
    structure = next((s for s in prog["stages"] if s.get("id") == "structure"), {})
    towers = structure.get("count_detail") or []
    if cnt:
        inc = cnt.get("count_inc")
        days = meta.get("days")
        rate_txt = ""
        if isinstance(inc, (int, float)) and days and days > 0:
            rate_txt = (f"　本期新增 **+{inc:g} 层 / {days} 天**"
                        f"（约 {inc / days * 30:.1f} 层/月）")
        tower = f" {cnt['count_tower']}" if cnt.get("count_tower") else ""
        count_line = (f"\n**主体结构（最高塔{tower}）为 {format_floors(cnt)} 层**"
                      f"{rate_txt}\n")
        if cnt.get("count_site_done") is not None:
            site_increment = cnt.get("count_site_inc")
            site_total = cnt.get("count_site_total")
            site_total_text = f"/{site_total:g}" if isinstance(site_total, (int, float)) else ""
            site_rate = (f"，约 {site_increment / days * 30:.1f} 栋·层/月"
                         if isinstance(site_increment, (int, float)) and days and days > 0 else "")
            site_increment_text = f"+{site_increment:g}" if isinstance(site_increment, (int, float)) else "未可靠判定"
            count_line += (f"**四栋合计：{cnt['count_site_done']:g}{site_total_text} 栋·层，"
                           f"本期新增 {site_increment_text} 栋·层{site_rate}。**\n")

    tower_lines = []
    if towers:
        tower_lines = ["", "| 塔楼 | 前期层数 | 后期层数 | 本期新增 | 证据 |",
                       "|---|---:|---:|---:|---|"]
        for entry in towers:
            values = [f"{entry[key]:g}" if entry.get(key) is not None else "—"
                      for key in ("before", "done", "inc")]
            part = str(entry.get("part", "")).replace("|", "/").replace("\n", " ")
            tower_id = entry.get("tower_id") or "—"
            if entry.get("identity_source") == "ordered_left_to_right":
                tower_id += "（按图中从左至右配对，建议复核）"
            tower_lines.append(f"| {tower_id} | {' | '.join(values)} | {part} |")
        tower_lines.append("")

    changes = "\n".join(
        f"- **{c.get('where', '')}**：{c.get('what', '')}"
        for c in vlm.get("changes", [])) or "- 未识别出明确的新增内容"
    risks = "\n".join(f"- {r}" for r in vlm.get("risks", [])) or "- 无"

    agg = agg or {}
    review = "\n".join(f"- {reason}" for reason in review_reasons(agg))
    review_section = f"\n## 待复核\n\n{review}\n" if review else ""
    samples = meta.get("samples", 1)
    agree = agg.get("agreement", {})
    if samples > 1:
        floors_key = next((k for k in agree if k.endswith(":floors")), None)
        sample_block = (f"**采样**：{samples} 次，状态多数投票、楼层取中位数\n"
                        + (f"**楼层数一致性**：{agree[floors_key]}\n"
                           if floors_key else ""))
    else:
        sample_block = "**采样**：1 次（未投票，结果可能不稳定，建议 --samples 3）\n"

    return f"""# 施工进度影像评估报告

**前期照片**：{meta['before']}（{meta['before_date']}）
**后期照片**：{meta['after']}（{meta['after_date']}）
**模型**：{meta['model']}　**生成时间**：{meta['time']}
{sample_block}
## 结论

**进度（保守口径）：{prog['progress_floor']}%**
分母为全部工序权重。看不清的工序对这一估算的贡献为零。

进度（乐观口径）：{prog['progress_pct']}%（只算可判断的工序，分母会随可见性变化，仅作参考）

本期可判断权重 {prog['counted_weight']} / {prog['total_weight']}，
差额反映有多少工序被遮挡看不出来，差距越大说明这个机位的信息量越少。
{count_line}
{vlm.get('summary', '')}
{chr(10).join(tower_lines)}
{review_section}

## 逐项判断

{chr(10).join(rows)}

## 本期新增内容

{changes}

## 风险与提示

{risks}

---
> 本报告由视觉模型依据照片判断，进度为加权估算值，不能替代现场实测与监理签认。
"""



def prepare_crops(args, after: str, out: str) -> list[dict]:
    if not (args.tower_rois or (args.face_crop and args.change_mask)):
        return []
    before_image = cv2.cvtColor(read_image(args.before), cv2.COLOR_BGR2RGB)
    after_image = cv2.cvtColor(read_image(after), cv2.COLOR_BGR2RGB)
    height, width = after_image.shape[:2]
    if before_image.shape != after_image.shape:
        before_image = cv2.resize(before_image, (width, height), interpolation=cv2.INTER_AREA)
    prefix = f"{args.cache_key[:12]}_" if args.cache_key else ""

    if args.tower_rois:
        regions = json.loads(args.tower_rois.read_text(encoding="utf-8-sig"))
        if not isinstance(regions, dict) or not regions:
            raise ValueError("塔楼 ROI 文件应为非空对象，键为塔楼编号，值为 [x,y,w,h]")
        boxes = {}
        for tower, value in regions.items():
            if not tower or tower.strip() != tower or not isinstance(value, list):
                raise ValueError(f"塔楼 ROI 配置无效：{tower!r}")
            box = _parse_roi(value, width, height)
            if box is None or min(box[2:]) == 0:
                raise ValueError(f"塔楼 {tower} 的 ROI 太小")
            boxes[tower] = box
        result = []
        for index, (tower, box) in enumerate(boxes.items(), start=1):
            first, second = save_crop_pair(before_image, after_image, box, out,
                                           f"{prefix}tower_{index:02d}_before.png", f"{prefix}tower_{index:02d}_after.png")
            result.append({"tower_id": tower, "bbox": box, "before": first, "after": second})
        return result

    mask = read_image(args.change_mask, cv2.IMREAD_GRAYSCALE)
    if mask.shape != (height, width):
        raise ValueError("变化掩膜与对齐图的尺寸不同")
    face = make_face_crops(before_image, after_image, mask, out, prefix=prefix)
    if not face:
        return []
    return [{"tower_id": None, "bbox": face[2], "before": face[0], "after": face[1]}]


def _check_cancel(cancel_check) -> None:
    if cancel_check and cancel_check():
        raise JobCancelled()


def main(argv=None, progress_callback=None, cancel_check=None) -> None:
    if argv is not None:
        argv = [str(arg) for arg in argv]
    ap = argparse.ArgumentParser(description="视觉模型解读施工照片")
    ap.add_argument("--before")
    ap.add_argument("--after")
    ap.add_argument("--out", default=None)
    ap.add_argument("--diff", help="CV 变化网格图")
    ap.add_argument("--after-aligned", help="配准后的后期图，来自 run_compare 的 02_after_aligned.png")
    ap.add_argument("--before-date", default="前期")
    ap.add_argument("--after-date", default="后期")
    ap.add_argument("--max-edge", type=int, default=1536)
    ap.add_argument("--fast", action="store_true", help="关闭思考模式，适合做速度对照")
    ap.add_argument("--change-mask", help="CV 变化掩膜，用于自动裁剪作业面")
    ap.add_argument("--face-crop", action="store_true", help="自动裁剪作业面")
    ap.add_argument("--tower-rois", type=Path, help="固定机位塔楼 ROI JSON，格式为 {塔楼编号: [x,y,w,h]}")
    ap.add_argument("--cv-result", type=Path, help="配准结果 JSON，用于质量复核")
    ap.add_argument("--project", help="用于汇总的项目名称")
    ap.add_argument("--camera", help="固定机位编号")
    ap.add_argument("--no-count", action="store_true", help="只判工序状态")
    ap.add_argument("--total-floors", type=int, help="图纸总层数，0 或留空表示未知")
    ap.add_argument("--samples", type=int, default=1, help="模型采样次数（推荐 3）")
    ap.add_argument("--from-json", help="用保存的 vlm_raw.json 重渲染报告")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--cache-key", help=argparse.SUPPRESS)
    ap.add_argument("--progress-file", type=Path, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    if args.from_json:
        record = json.loads(Path(args.from_json).read_text(encoding="utf-8"))
        progress = saved_progress(record)
        out = Path(args.out) if args.out else Path(args.from_json).parent
        out.mkdir(parents=True, exist_ok=True)
        path = out / "report.md"
        write_text(path, render_report(record["vlm"], progress, record["meta"], record))
        print(f"[重新渲染] 进度 {progress['progress_pct']}%，楼层 {format_floors(structure_count(progress))}，{path}")
        return

    if not args.before or not (args.after or args.after_aligned):
        ap.error("须提供 --before 和 --after 或 --after-aligned")
    if args.samples < 1 or args.max_edge < 1 or (args.total_floors is not None and args.total_floors < 0):
        ap.error("采样次数和图片边长须为正数，总层数须为非负数")
    days = _days_between(args.before_date, args.after_date)
    if days is not None and days < 0:
        ap.error("后期日期早于前期日期")
    if args.tower_rois and not args.after_aligned:
        ap.error("--tower-rois 需要 --after-aligned")
    if args.cache_key and not re.fullmatch(r"[0-9a-f]{64}", args.cache_key):
        ap.error("缓存标识无效")
    load_env()
    provider = provider_config()
    model = provider.model
    if not args.dry_run and not provider.api_key:
        ap.error("请在 .env 中配置 VLM_API_KEY（兼容 DEEPSEEK_API_KEY）")

    prep_start = time.perf_counter()
    out = args.out or "output/vlm"
    config = stage_config(args.total_floors, args.no_count)
    after = args.after_aligned or args.after
    crops = prepare_crops(args, after, out)
    tower_ids = tuple(row["tower_id"] for row in crops if row["tower_id"])
    prompt = build_prompt(args.before_date, args.after_date, bool(args.diff),
                          aligned=bool(args.after_aligned), has_face=bool(crops and not tower_ids),
                          config=config, tower_ids=tower_ids)
    content = [{"type": "text", "text": prompt}]

    def add_photo(label: str, path: str, max_edge: int) -> None:
        content.extend([{"type": "text", "text": label},
                        {"type": "image_url", "image_url": {"url": encode_image(path, max_edge),
                         "detail": detail_for_image("crop" if "塔楼" in label or "作业面" in label else "panorama")}}])

    add_photo("【图1】前期照片", args.before, args.max_edge)
    add_photo("【图2】后期照片", after, args.max_edge)
    if args.diff:
        add_photo("【图3】变化网格（红色标出变化区域）", args.diff, args.max_edge)
    for crop in crops:
        label = f"塔楼 {crop['tower_id']}" if crop["tower_id"] else "作业面"
        add_photo(f"【{label} · 前期】", crop["before"], 1600)
        add_photo(f"【{label} · 后期】", crop["after"], 1600)

    images = [item["image_url"]["url"] for item in content if item["type"] == "image_url"]
    print(f"[准备] 模型={model}  图片={len(images)} 张  base64 负载≈{sum(map(len, images)) / 1024**2:.1f}MB")
    if args.dry_run:
        print(f"[dry-run] 塔楼裁剪 {', '.join(tower_ids) or '—'}。提示词预览\n{prompt[:1200]}\n[dry-run] 未调用 API。")
        return

    cv_record = json.loads(args.cv_result.read_text(encoding="utf-8")) if args.cv_result else {}
    cv_stats = cv_record.get("stats", {})
    prep_time = time.perf_counter() - prep_start
    client = create_client(provider)
    t0 = time.perf_counter()
    raw_samples = []
    total_in = total_out = 0
    used_note = ""
    used_models = []
    known_towers = set(tower_ids)
    for i in range(args.samples):
        _check_cancel(cancel_check)
        resp, sample, used_note = call_json(client, provider.model, content, think=not args.fast, model_call=call_model)
        _check_cancel(cancel_check)
        raw_samples.append(normalize_sample(sample, config, known_towers))
        model = model_from_note(used_note, provider.model)
        if model not in used_models:
            used_models.append(model)
        total_in += getattr(resp.usage, "prompt_tokens", 0) or 0
        total_out += getattr(resp.usage, "completion_tokens", 0) or 0
        if args.progress_file:
            write_json(args.progress_file, {"completed": i + 1})
        if progress_callback:
            progress_callback(i + 1)
        print(f"[采样] 第 {i + 1}/{args.samples} 次完成，累计 {time.perf_counter() - t0:.0f}s", flush=True)
    model_time = time.perf_counter() - t0
    print(f"[调用] 实际生效参数 {used_note}")

    vlm, aggregation = aggregate(raw_samples, known_towers, not args.no_count)
    progress = compute_progress(vlm["stages"], config)
    count = structure_count(progress)
    review = aggregation["review_reasons"]
    if alignment_quality(cv_stats) == "低":
        review.insert(0, "配准质量偏低，请对比原图确认固定参照物")
    if count.get("count_total") and count["count_done"] > count["count_total"]:
        review.append("观测层数超过记录的总层数")
    evidence = [{**crop, "before": os.path.basename(crop["before"]),
                 "after": os.path.basename(crop["after"])} for crop in crops]
    meta = {
        "before": os.path.basename(args.before), "after": os.path.basename(after),
        "before_date": args.before_date, "after_date": args.after_date,
        "project": args.project, "camera": args.camera, "model": model, "models_used": used_models,
        "provider": provider.provider, "provider_base_url": provider.base_url,
        "fallback_model": provider.fallback_model,
        "stage_config": config, "cache_key": args.cache_key, "cv_cache_key": cv_record.get("cache_key"),
        "samples": len(raw_samples),
        "days": days, "time": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    path = Path(out)
    path.mkdir(parents=True, exist_ok=True)
    write_text(path / "report.md", render_report(vlm, progress, meta, aggregation))
    write_json(path / "vlm_samples.json", raw_samples)
    write_json(path / "vlm_raw.json", {"meta": meta, "vlm": vlm, "progress": progress, "evidence": evidence,
                                    "agreement": aggregation["agreement"], "tower_samples": aggregation["tower_samples"],
                                    "review_reasons": review, "alignment": cv_stats,
                                    "metrics": {"preparation_seconds": round(prep_time, 3),
                                                "model_seconds": round(model_time, 3),
                                                "prompt_tokens": total_in, "completion_tokens": total_out}})
    print(f"[完成] 模型耗时 {model_time:.1f}s，tokens 入/出 = {total_in}/{total_out}")
    print(f"[结果] 加权进度 {progress['progress_floor']}%，楼层 {format_floors(count)}，待复核 {len(review)} 项")
    print(f"[报告] {path / 'report.md'}")


if __name__ == "__main__":
    main()
