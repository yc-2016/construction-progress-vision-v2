"""离线验证配准、拒绝错配和变化定位，支持 Oxford VGG 已知单应矩阵。"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

from ..cv.cpm_core import _align, _check_registration, _difference, _load, _odd, _wanchor
from ..cv.image_io import read_image
from ..domain.results import alignment_quality, write_json
from .run_all import discover


def evaluate(ref: np.ndarray, mov: np.ndarray, expected: np.ndarray | None = None,
             patch: np.ndarray | None = None) -> dict:
    started = time.perf_counter()
    ref_gray = cv2.cvtColor(ref, cv2.COLOR_RGB2GRAY)
    mov_gray = cv2.cvtColor(mov, cv2.COLOR_RGB2GRAY)
    try:
        reg = _align(ref_gray, mov_gray, 6000, 0.15, 3.0)
        _check_registration(reg, ref.shape, mov.shape)
        height, width = ref.shape[:2]
        valid = _wanchor(mov.shape, reg.matrix, (width, height))
        overlap = np.count_nonzero(valid) / valid.size
        if overlap < 0.15:
            raise RuntimeError("有效重叠不足")
        win = _odd(int(0.0017 * max(width, mov.shape[1]) + 13.7))
        _, calc, _, mask, similarity, _, _ = _difference(ref_gray, mov_gray, reg.matrix, valid, None, win)
    except RuntimeError as error:
        return {"accepted": False, "reason": str(error), "seconds": round(time.perf_counter() - started, 3)}
    except cv2.error as error:
        return {"accepted": False, "reason": f"OpenCV：{error.err}",
                "seconds": round(time.perf_counter() - started, 3)}

    record = {
        "accepted": True,
        "inlier_ratio": round(reg.inlier_ratio, 4),
        "inlier_coverage": round(reg.coverage, 4),
        "reprojection_error_px": round(reg.median_error_px, 3),
        "overlap_ratio": round(overlap, 4),
        "ssim": round(similarity, 4),
        "changed_fraction": round(np.count_nonzero(mask) / np.count_nonzero(calc), 5),
        "seconds": round(time.perf_counter() - started, 3),
    }
    record["quality"] = alignment_quality(record)
    if expected is not None:
        h, w = mov.shape[:2]
        points = np.float32([(x, y) for x in np.linspace(0.05 * w, 0.95 * w, 11)
                             for y in np.linspace(0.05 * h, 0.95 * h, 11)]).reshape(-1, 1, 2)
        truth = cv2.perspectiveTransform(points, expected)[:, 0]
        inside = ((truth[:, 0] >= 0) & (truth[:, 0] < width)
                  & (truth[:, 1] >= 0) & (truth[:, 1] < height))
        estimated = cv2.perspectiveTransform(points, reg.matrix)[:, 0]
        if inside.any():
            err = np.linalg.norm((estimated - truth)[inside], axis=1)
            record["ref_error_median_px"] = round(float(np.median(err)), 3)
            record["ref_error_p95_px"] = round(float(np.percentile(err, 95)), 3)
    if patch is not None:
        truth_mask = patch.astype(bool) & (calc > 0)
        detected = mask > 0
        true_positive = np.count_nonzero(truth_mask & detected)
        union = np.count_nonzero(truth_mask | detected)
        visible = np.count_nonzero(truth_mask)
        labeled = np.count_nonzero(patch)
        record["change_iou"] = round(true_positive / union, 4) if union else None
        record["change_recall"] = round(true_positive / visible, 4) if visible else None
        record["label_coverage"] = round(visible / labeled, 4) if labeled else None
    return record


def synthetic(ref: np.ndarray):
    """固定的扰动允许各版本在同一图像和真值下对比。"""
    h, w = ref.shape[:2]
    identity = np.eye(3)
    shift = np.array([[1, 0, w * 0.20], [0, 1, -h * 0.08], [0, 0, 1]])
    zoom = np.vstack([cv2.getRotationMatrix2D((w / 2, h / 2), 7, 0.78), [0, 0, 1]])
    corners = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
    offset = np.float32([[0.10, 0.06], [-0.09, -0.04], [0.08, -0.05], [-0.07, 0.09]])
    perspective = cv2.getPerspectiveTransform(corners, corners + offset * np.float32([w, h]))

    for name, matrix, gain, bias in (("same", identity, 1.0, 0), ("light", identity, 0.75, 28),
                                     ("shift_light", shift, 0.8, 19), ("zoom", zoom, 1.0, 0),
                                     ("perspective", perspective, 1.0, 0)):
        mov = cv2.warpPerspective(ref, matrix, (w, h), borderMode=cv2.BORDER_REFLECT101)
        mov = np.clip(mov.astype(np.float32) * gain + bias, 0, 255).astype(np.uint8)
        yield name, mov, np.linalg.inv(matrix), None

    changed = ref.copy()
    x1, x2 = int(w * 0.43), int(w * 0.56)
    y1, y2 = int(h * 0.34), int(h * 0.50)
    patch = np.zeros((h, w), bool)
    patch[y1:y2, x1:x2] = True
    changed[patch] = 12 if float(ref[patch].mean()) > 128 else 244
    for name, matrix in (("patch", identity), ("shift_patch", shift)):
        mov = cv2.warpPerspective(changed, matrix, (w, h), borderMode=cv2.BORDER_REFLECT101)
        yield name, mov, np.linalg.inv(matrix), patch


def oxford(root: Path, max_width: int):
    first_images = []
    for folder in sorted(root.iterdir()):
        first = folder / "img1.ppm"
        if not first.is_file():
            continue
        ref_original = _load(str(first), 0)
        ref = _load(str(first), max_width)
        first_images.append((folder.name, ref))
        ref_scale = np.diag([ref.shape[1] / ref_original.shape[1], ref.shape[0] / ref_original.shape[0], 1])
        for homography in sorted(folder.glob("H1to*p")):
            idx = homography.name.removeprefix("H1to").removesuffix("p")
            image = str(folder / f"img{idx}.ppm")
            original = _load(image, 0)
            mov = _load(image, max_width)
            mov_scale = np.diag([mov.shape[1] / original.shape[1], mov.shape[0] / original.shape[0], 1])
            expected = ref_scale @ np.linalg.inv(np.loadtxt(homography)) @ np.linalg.inv(mov_scale)
            yield f"{folder.name}/1→{idx}", ref, mov, expected, "公开单应矩阵"
    for (name_a, ref), (name_b, mov) in zip(first_images, first_images[1:]):
        yield f"{name_a}×{name_b}", ref, mov, None, "错配"


def labeled_pairs(manifest: Path, max_width: int):
    pairs = json.loads(manifest.read_text(encoding="utf-8-sig"))
    if not isinstance(pairs, dict):
        raise ValueError("变化标注清单需要以样本名为键的 JSON 对象")
    for name, entry in pairs.items():
        paths = {key: manifest.parent / entry[key] for key in ("before", "after", "mask")}
        original = _load(str(paths["before"]), 0)
        mask = read_image(paths["mask"], cv2.IMREAD_GRAYSCALE)
        if mask.shape != original.shape[:2]:
            raise ValueError(f"{name} 的变化标注尺寸必须与前期照片一致")
        ref = _load(str(paths["before"]), max_width)
        mov = _load(str(paths["after"]), max_width)
        mask = cv2.resize(mask, ref.shape[1::-1], interpolation=cv2.INTER_NEAREST)
        yield name, ref, mov, mask > 127


def main(argv=None) -> None:
    if argv is not None:
        argv = [str(arg) for arg in argv]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, help="生成已知真值扰动的基准图")
    parser.add_argument("--after", type=Path, help="可选，同场景另一期照片，用于记录真实对观测")
    parser.add_argument("--pairs", type=Path, help="可选，按批量命名规则读取真实照片对")
    parser.add_argument("--oxford", type=Path, help="可选，含 graf/leuven 等解包目录的 Oxford VGG 数据")
    parser.add_argument("--change-manifest", type=Path, help="含 before、after、mask 路径的变化标注清单")
    parser.add_argument("--max-width", type=int, default=1100)
    parser.add_argument("--json", type=Path, help="可选，保存逐项结果")
    args = parser.parse_args(argv)
    if not (args.before or args.oxford or args.pairs or args.change_manifest) or (args.after and not args.before):
        parser.error("至少提供一种评测数据来源。--after 需要 --before")
    if args.max_width < 0:
        parser.error("--max-width 不能为负数")
    records = []

    def record(name, kind, ref, mov, expected=None, patch=None):
        row = {"case": name, "kind": kind, **evaluate(ref, mov, expected, patch)}
        print(json.dumps(row, ensure_ascii=False), flush=True)
        records.append(row)

    if args.before:
        ref = _load(str(args.before), args.max_width)
        for name, mov, expected, patch in synthetic(ref):
            record(name, "合成变化" if patch is not None else "合成无变化", ref, mov, expected, patch)
        if args.after:
            record("before→after", "真实照片对", ref, _load(str(args.after), args.max_width))
    if args.pairs:
        for name, before, after in discover(str(args.pairs)):
            record(name, "真实照片对", _load(before, args.max_width), _load(after, args.max_width))
    if args.oxford:
        for name, ref, mov, expected, kind in oxford(args.oxford, args.max_width):
            record(name, kind, ref, mov, expected)
    if args.change_manifest:
        for name, ref, mov, mask in labeled_pairs(args.change_manifest, args.max_width):
            record(name, "像素级变化标注", ref, mov, patch=mask)
    if not records:
        print("未发现评测样本", file=sys.stderr)
        sys.exit(1)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        write_json(args.json, {"max_width": args.max_width, "cases": records})


if __name__ == "__main__":
    main()
