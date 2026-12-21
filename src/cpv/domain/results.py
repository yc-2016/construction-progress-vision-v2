"""分析产物的写入与配准质量展示。"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile


def write_bytes(path: str | Path, data: bytes) -> None:
    """同目录写入临时文件，再发布完整产物。"""
    target = Path(path)
    temporary = None
    try:
        with NamedTemporaryFile(mode="wb", dir=target.parent,
                                prefix=f".{target.name}.", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        for attempt in range(4):
            try:
                os.replace(temporary, target)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 3:
                    raise
                time.sleep(0.02 * (attempt + 1))
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_json(path: str | Path, data: dict | list) -> None:
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))


def write_text(path: str | Path, text: str) -> None:
    write_bytes(path, text.encode("utf-8"))


def capture_date(value: str) -> date | None:
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y%m%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except (ValueError, TypeError):
            continue
    return None


def cv_result_dir(vlm_dir: str | Path) -> Path:
    path = Path(vlm_dir)
    return path.with_name(path.name.removesuffix("_vlm"))


def read_cv_result(result_path: str | Path) -> dict:
    directory = cv_result_dir(Path(result_path).parent)
    batch_path = directory / f"{directory.name.lower()}_result.json"
    path = batch_path if batch_path.is_file() else next(iter(sorted(directory.glob("*result.json"))), None)
    if path is None:
        return {}
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
        return report if isinstance(report, dict) else {}
    except (OSError, ValueError):
        return {}


def alignment_quality(stats: dict) -> str:
    if not stats:
        return "—"
    inlier, overlap = stats.get("inlier_ratio") or 0, stats.get("overlap_ratio") or 0
    coverage = stats.get("inlier_coverage", 1) or 0
    error = stats.get("reprojection_error_px") or 0
    if inlier >= 0.60 and overlap >= 0.85 and coverage >= 0.15 and error <= 2:
        return "高"
    if inlier >= 0.35 and overlap >= 0.5 and coverage >= 0.05 and error <= 3:
        return "中"
    return "低"


def review_reasons(record: dict) -> list[str]:
    if "review_reasons" in record:
        return list(record["review_reasons"] or [])
    text = record.get("agreement", {}).get("structure:floors", "")
    match = re.search(r"极差\s*(\d+)", text)
    if match and int(match[1]) > 2:
        return [f"旧报告的楼层采样极差为 {match[1]} 层"]
    return []
