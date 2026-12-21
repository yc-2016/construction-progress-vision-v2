"""用路径读取字节，兼容 Windows 下包含中文的照片和输出目录。"""

from pathlib import Path

import cv2
import numpy as np

from ..domain.results import write_bytes


def read_image(path: str | Path, flags: int = cv2.IMREAD_COLOR) -> np.ndarray:
    data = np.fromfile(path, dtype=np.uint8)
    image = cv2.imdecode(data, flags) if data.size else None
    if image is None:
        raise ValueError(f"读不到图片：{path}")
    return image


def write_image(path: str | Path, image: np.ndarray, params: list[int] | None = None) -> None:
    ok, encoded = cv2.imencode(Path(path).suffix, image, params or [])
    if not ok:
        raise ValueError(f"图片编码失败：{path}")
    write_bytes(path, encoded.tobytes())
