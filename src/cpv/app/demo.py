"""演示预置结果：随仓库发布的现成对比，打开工作台即可展示，不调用模型。

图片来自仓库 docs/images/（随代码部署，Railway 重部署后仍在），
由 service.py 以 /demo-images 静态挂载。数据结构与 collect() 的
历史分析条目一致，前端滑块/差分/作业面/判读明细直接复用。
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[3]
DEMO_IMAGES_DIR = ROOT / "docs" / "images"

# 文件名 -> 演示用途；缺任一关键图则不种子，避免半成品演示
_FILES = {
    "panorama": "01-前后对照全景.jpg",
    "grid": "02-变化区域网格.jpg",
    "grid_building": "02b-变化区域网格-限定建筑主体.jpg",
    "heatmap": "03-相似度热力图.jpg",
    "face_before": "04-作业面放大-前期.jpg",
    "face_after": "05-作业面放大-后期.jpg",
    "four_periods": "06-四期封顶进度对照.jpg",
}


def _url(filename: str) -> str:
    return "/demo-images/" + quote(filename)


def demo_item() -> dict | None:
    """返回演示预置条目；图片缺失时返回 None（不影响正常工作台）。"""
    if not all((DEMO_IMAGES_DIR / name).is_file() for name in _FILES.values()):
        return None
    images = {
        # 滑块/并排用作业面前后图（同机位放大，最能看清结构变化）
        "before": _url(_FILES["face_before"]),
        "after": _url(_FILES["face_after"]),
        # 变化区域页签用差分网格图
        "grid": _url(_FILES["grid"]),
        "face_before": _url(_FILES["face_before"]),
        "face_after": _url(_FILES["face_after"]),
        "panorama": _url(_FILES["panorama"]),
        "heatmap": _url(_FILES["heatmap"]),
        "four_periods": _url(_FILES["four_periods"]),
    }
    return {
        "key": "demo-preset",
        "demo": True,
        "project": "演示预置结果",
        "camera": "固定机位 · 现成对比（无需等待模型识图）",
        "camera_id": None,
        "before_date": "",
        "after_date": "",
        "days": None,
        "samples": 0,
        "model": "",
        "floors": None,
        "floors_total": None,
        "inc": None,
        "count_tower": None,
        "count_scope": "tower",
        "highest_floors": None,
        "highest_inc": None,
        "count_is_estimated": False,
        "single_photo_job": None,
        "towers": [],
        "struct_pct": None,
        "progress": None,
        "progress_opt": None,
        "counted": None,
        "quality": "—",
        "inlier": None,
        "overlap": None,
        "stages": [
            {"id": "structure", "name": "主体结构", "weight": None, "status": "in_progress",
             "evidence": "塔冠爬模与模板上移，核心筒新浇筑一段混凝土墙体；作业面放大图可见顶部模板整体抬升。",
             "confidence": None, "factor_source": None,
             "count_done": None, "count_total": None, "counted": None},
            {"id": "facade", "name": "外立面", "weight": None, "status": "in_progress",
             "evidence": "下部楼层出现窗框类外立面构件，蓝色防护网随作业面同步上移。",
             "confidence": None, "factor_source": None,
             "count_done": None, "count_total": None, "counted": None},
        ],
        "changes": [
            {"where": "中央塔楼顶部", "what": "爬模与模板上移约一层，核心筒新浇筑混凝土墙体，是本期最明确的结构进展。"},
            {"where": "变化区域网格", "what": "红色网格集中在塔楼顶部作业面与塔吊回转区，地面与周边建筑基本无变化，说明变化来自主体施工而非机位偏移。"},
            {"where": "下部楼层", "what": "局部出现窗框类外立面构件，工序由主体结构向外立面过渡。"},
        ],
        "risks": [
            "演示预置结果为随仓库发布的现成判读，汇报时可直接展示；上传新照片后将切换为实时分析结果。",
        ],
        "summary": "演示预置结果：中央塔楼顶部塔冠爬模与模板上移约一层并新浇筑一段混凝土墙体，是本期唯一明确的结构进展；"
                   "其余楼体仍在柱梁与脚手架施工，下部局部出现窗框类外立面构件。变化差分网格显示变化集中在顶部作业面，"
                   "拖动滑块对比前后影像、切到「变化区域」查看差分网格、切到「作业面」看放大图。",
        "agreement": {},
        "review": [],
        "report_url": None,
        "crops": [{"tower_id": "中央塔楼作业面",
                   "before": images["face_before"], "after": images["face_after"]}],
        "images": images,
    }
