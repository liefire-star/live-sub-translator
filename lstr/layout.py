"""界面用的纯几何/文本小工具（不依赖 GTK，便于单元测试）。"""

from __future__ import annotations

import math
from typing import List, Tuple


def shorten(text: str, limit: int) -> str:
    """把一段文字压成单行并截断到 limit 个字符以内。"""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + "…"


def clamp_pos(x: int, y: int, w: int, h: int, sw: int, sh: int, margin: int = 4) -> Tuple[int, int]:
    """把尺寸为 w×h 的窗口位置钳制在屏幕内。"""
    x = max(margin, min(int(x), int(sw) - int(w) - margin))
    y = max(margin, min(int(y), int(sh) - int(h) - margin))
    return x, y


def rounded_region_rects(w: int, h: int, radius: int, step: int = 4) -> List[Tuple[int, int, int, int]]:
    """把圆角矩形拆成一列完全位于形状内部的小矩形 (x, y, w, h)。

    用于设置 KWin 的 ``_KDE_NET_WM_BLUR_BEHIND_REGION``，让背景模糊区域也呈圆角。
    """
    w, h = int(w), int(h)
    r = int(max(0, min(int(radius), w // 2, h // 2)))
    if w <= 0 or h <= 0:
        return []
    if r <= 0:
        return [(0, 0, w, h)]
    step = max(1, int(step))
    rects: List[Tuple[int, int, int, int]] = []
    # 顶部圆角区：逐行取最靠内的边界（保证矩形不超出圆弧）
    y = 0
    while y < r:
        y2 = min(y + step, r)
        d = r - y
        inset = r - math.sqrt(max(0.0, r * r - d * d))
        xi = int(math.ceil(inset))
        if w - 2 * xi > 0:
            rects.append((xi, y, w - 2 * xi, y2 - y))
        y = y2
    # 中间直边
    if h - 2 * r > 0:
        rects.append((0, r, w, h - 2 * r))
    # 底部圆角区
    y = h - r
    while y < h:
        y2 = min(y + step, h)
        d = y2 - (h - r)
        inset = r - math.sqrt(max(0.0, r * r - d * d))
        xi = int(math.ceil(inset))
        if w - 2 * xi > 0:
            rects.append((xi, y, w - 2 * xi, y2 - y))
        y = y2
    return rects
