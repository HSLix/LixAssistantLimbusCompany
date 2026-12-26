"""内存图像转换、区域校验与局部模板检测；OCR 服务共用图像和区域约定。"""

from __future__ import annotations

from functools import lru_cache
import math
import re

import cv2
import numpy as np


def checked_region(region: dict[str, int] | tuple[float, float, float, float] | None, width: int, height: int) -> dict[str, int]:
    """验证客户区像素矩形，不自动裁边或改变调用者指定的范围。"""

    if region is None:
        return {"x": 0, "y": 0, "width": width, "height": height}
    if type(region) is tuple:
        if len(region) != 4 or any(type(v) not in (int, float) or not 0 <= v <= 1 for v in region):
            raise ValueError("Expected four normalized region edges in [0, 1].")
        left, top, right, bottom = region
        if left >= right or top >= bottom:
            raise ValueError("Normalized region must have positive area.")
        x, y = math.floor(left * width), math.floor(top * height)
        return dict(x=x, y=y, width=math.ceil(right * width) - x, height=math.ceil(bottom * height) - y)
    if type(region) is not dict or set(region) != {"x", "y", "width", "height"}:
        raise ValueError("Region requires x, y, width, height.")
    if any(type(value) is not int for value in region.values()):
        raise ValueError("Region coordinates must be integers.")
    x, y, w, h = (region[key] for key in ("x", "y", "width", "height"))
    if min(x, y) < 0 or min(w, h) <= 0 or x + w > width or y + h > height:
        raise ValueError("Region must be non-empty and inside the client area.")
    return dict(region)


def color_ratio(pixels: bytes, size: tuple[int, int], color: str, region, tolerance: int) -> float:
    """在 BGRA 视图中判断 RGB 各通道，忽略窗口填充字节。"""
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color) or type(tolerance) is not int or not 0 <= tolerance <= 255:
        raise ValueError("Expected #RRGGBB and an integer tolerance from 0 to 255")
    area = checked_region(region, *size)
    x, y, w, h = (area[k] for k in ("x", "y", "width", "height"))
    crop = np.frombuffer(pixels, np.uint8).reshape(size[1], size[0], 4)[y:y+h, x:x+w]
    bgr = bytes.fromhex(color[1:])[::-1]
    low = tuple(max(0, c - tolerance) for c in bgr) + (0,)
    high = tuple(min(255, c + tolerance) for c in bgr) + (255,)
    return cv2.countNonZero(cv2.inRange(crop, low, high)) / (w * h)


def decode_image(content: bytes) -> np.ndarray:
    """从已验哈希的文件字节解码 BGR 图像，失败明确报错。"""

    image = cv2.imdecode(np.frombuffer(content, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("Asset image cannot be decoded.")
    return image


@lru_cache(maxsize=64)
def _cached_template(content: bytes) -> np.ndarray:
    """只共享已校验的小模板，防止调用方修改后影响下一次匹配。"""
    image = decode_image(content)
    image.setflags(write=False)
    return image


def decode_template(content: bytes) -> np.ndarray:
    """按内容复用常用小 PNG，超出大小限制的图像不留在缓存中。"""
    if len(content) <= 256 * 1024 and content.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
        width = int.from_bytes(content[16:20], "big")
        height = int.from_bytes(content[20:24], "big")
        if width * height <= 256 * 256:
            return _cached_template(content)
    return decode_image(content)


def client_image(pixels: bytes, size: tuple[int, int]) -> np.ndarray:
    """将窗口平台的 BGRA 字节转换为识别用 BGR，不经过截图文件。"""

    width, height = size
    if len(pixels) != width * height * 4:
        raise ValueError("Screenshot byte length does not match its client size.")
    bgra = np.frombuffer(pixels, dtype=np.uint8).reshape(height, width, 4)
    return cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)


def detect_template(
    image: np.ndarray, template: np.ndarray, *, region: dict[str, int] | None = None,
    threshold: float = 0.9, nms: bool = True, nms_iou_threshold: float = 0.5, best_only: bool = False,
) -> list[dict[str, int | float]]:
    """返回达标矩形；单结果模式跳过排序和 NMS，同分均取最靠上、再最靠左。"""

    for name, value in (("threshold", threshold), ("nms_iou_threshold", nms_iou_threshold)):
        if type(value) not in {int, float} or not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError(f"{name} must be finite and between 0 and 1.")
    if type(nms) is not bool:
        raise ValueError("nms must be bool.")
    for value in (image, template):
        if value.dtype != np.uint8 or value.ndim != 3 or value.shape[2] != 3 or not value.size:
            raise ValueError("Detection requires non-empty uint8 BGR images.")
    area = checked_region(region, image.shape[1], image.shape[0])
    x, y, w, h = (area[key] for key in ("x", "y", "width", "height"))
    th, tw = template.shape[:2]
    if tw > w or th > h:
        return []
    crop = image[y:y + h, x:x + w]
    # 全黑模板的归一化分母为零，改用按最大像素误差归一化的平方差。
    if not np.any(template):
        errors = cv2.matchTemplate(crop, template, cv2.TM_SQDIFF) / (template.size * 255.0 ** 2)
    else:
        errors = cv2.matchTemplate(crop, template, cv2.TM_SQDIFF_NORMED)
    scores = np.clip(1.0 - errors, 0.0, 1.0)
    if best_only:
        # 行优先 argmax 与全量结果同分时的 y、x 排序一致。
        row, col = np.unravel_index(scores.argmax(), scores.shape)
        if scores[row, col] < np.float32(threshold):
            return []
        return [dict(x=x + int(col), y=y + int(row), width=tw, height=th, score=float(scores[row, col]))]
    rows, columns = np.where(scores >= threshold)
    order = np.lexsort((columns, rows, -scores[rows, columns]))
    kept: list[dict[str, int | float]] = []
    suppressed = np.zeros(scores.shape, dtype=bool) if nms else None
    for index in order:
        row, column = int(rows[index]), int(columns[index])
        if suppressed is not None:
            if suppressed[row, column]:
                continue
            # 同一模板的框等大，只需在可能重叠的局部网格标记，无须逐框两两比较。
            l, r = max(0, column - tw + 1), min(scores.shape[1], column + tw)
            t, b = max(0, row - th + 1), min(scores.shape[0], row + th)
            overlap = (th - np.abs(np.arange(t, b) - row))[:, None] * (
                tw - np.abs(np.arange(l, r) - column))[None, :]
            suppressed[t:b, l:r] |= overlap / (2 * tw * th - overlap) > nms_iou_threshold
        kept.append({"x": column + x, "y": row + y, "width": tw, "height": th,
                     "score": float(scores[row, column])})
    return kept


def suppress_overlaps(detections: list[dict], threshold: float) -> list[dict]:
    """对已按分数排序的跨模板结果统一 NMS，允许模板矩形大小不同。"""
    kept = []
    for candidate in detections:
        for previous in kept:
            width = max(0, min(candidate["x"] + candidate["width"], previous["x"] + previous["width"])
                        - max(candidate["x"], previous["x"]))
            height = max(0, min(candidate["y"] + candidate["height"], previous["y"] + previous["height"])
                         - max(candidate["y"], previous["y"]))
            intersection = width * height
            union = candidate["width"] * candidate["height"] + previous["width"] * previous["height"] - intersection
            if intersection / union > threshold:
                break
        else:
            kept.append(candidate)
    return kept
