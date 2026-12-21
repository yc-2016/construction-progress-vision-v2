"""
几何法数楼层：不依赖大模型，直接从图像里数水平楼板线。

原理：楼板/梁在立面上表现为一排等间距的水平边缘。把塔楼区域按行求
水平方向的梯度能量，会得到一条周期信号，峰就是楼板。层高（像素）
用峰间距的中位数估计，层数用"结构区间高度 / 层高"折算。

为什么值得做：视觉模型数楼层是"看图说话"，误差 ±1~2 层且不可解释；
几何法是可直接复核的测量，两者一致才叫"双重证据"。
"""

from __future__ import annotations

import cv2
import numpy as np


def floor_profile(gray: np.ndarray, x0: int, x1: int) -> np.ndarray:
    """在 x0..x1 列范围内，按行求水平边缘强度。"""
    roi = gray[:, max(0, x0):max(1, x1)]
    if roi.size == 0:
        return np.zeros(gray.shape[0])
    # 垂直方向梯度 = 水平边缘（楼板）
    gy = np.abs(cv2.Sobel(cv2.GaussianBlur(roi, (3, 3), 0), cv2.CV_32F, 0, 1, ksize=3))
    prof = gy.mean(axis=1)
    # 去掉极低频起伏（光照、阴影）
    k = max(9, int(len(prof) * 0.04) | 1)
    base = cv2.GaussianBlur(prof.reshape(-1, 1), (1, k), 0).ravel()
    return np.maximum(prof - base, 0)


def estimate_floor_height(prof: np.ndarray, y_from: int, y_to: int,
                          min_px: int = 6, max_px: int = 120) -> float | None:
    """
    用自相关估计层高（像素）。只在 y_from..y_to 这段结构范围内算，
    避免地面杂物和天空干扰。
    """
    seg = prof[y_from:y_to]
    if len(seg) < min_px * 3 or seg.max() <= 0:
        return None
    s = seg - seg.mean()
    ac = np.correlate(s, s, mode="full")[len(s) - 1:]
    ac /= (ac[0] + 1e-6)

    lo, hi = min_px, min(max_px, len(seg) // 3)
    if hi <= lo + 2:
        return None
    lag = lo + int(np.argmax(ac[lo:hi]))
    # 抛物线插值，拿到亚像素周期
    if 0 < lag < len(ac) - 1:
        a, b, c = ac[lag - 1], ac[lag], ac[lag + 1]
        denom = (a - 2 * b + c)
        if abs(denom) > 1e-6:
            lag = lag + 0.5 * (a - c) / denom
    return float(lag) if lag > 0 else None


def find_peaks(prof: np.ndarray, min_dist: int, thresh_ratio: float = 0.35) -> list[int]:
    """等间距找峰：在给定最小间距下取局部极大。"""
    if prof.max() <= 0:
        return []
    th = prof.max() * thresh_ratio
    peaks = []
    i = 0
    n = len(prof)
    while i < n:
        if prof[i] >= th:
            j = i
            while j + 1 < n and prof[j + 1] >= th:
                j += 1
            peaks.append(i + int(np.argmax(prof[i:j + 1])))
            i = j + min_dist
        else:
            i += 1
    return peaks


def analyze(aligned_bgr: np.ndarray, x0: int, x1: int,
            y_top: int | None = None, y_bottom: int | None = None) -> dict:
    """
    返回几何法估计结果：层高（像素）、峰数、以及"结构高度 / 层高"折算的层数。
    y_top / y_bottom 是结构的上边界和下边界（不给就用整幅图的强度范围推断）。
    """
    gray = cv2.cvtColor(aligned_bgr, cv2.COLOR_BGR2GRAY)
    prof = floor_profile(gray, x0, x1)
    h = len(prof)

    if y_top is None or y_bottom is None:
        strong = np.where(prof > prof.max() * 0.15)[0]
        if len(strong) == 0:
            return {"ok": False, "reason": "没有明显水平边缘"}
        y_top = int(strong.min()) if y_top is None else y_top
        y_bottom = int(strong.max()) if y_bottom is None else y_bottom

    height = max(0, y_bottom - y_top)
    period = estimate_floor_height(prof, y_top, y_bottom)
    peaks = find_peaks(prof[y_top:y_bottom], int(max(4, (period or 20) * 0.5)))
    floors_by_height = round(height / period, 1) if period else None

    return {
        "ok": period is not None,
        "floor_height_px": round(period, 2) if period else None,
        "struct_height_px": int(height),
        "floors_by_height": floors_by_height,
        "peak_count": len(peaks),
        "y_top": int(y_top), "y_bottom": int(y_bottom),
    }
