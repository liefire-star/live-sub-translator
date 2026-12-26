"""本地 OCR：RapidOCR（PP-OCRv3 中英文模型，onnxruntime CPU 推理）。

识别结果是带坐标的文本行，这里会按版面把它们还原成字幕句子：
- 同一行的多个文本框按从左到右拼接；
- 多行按从上到下拼接（英文行间补空格、中文行间不补空格、处理行尾连字符）；
- 提供文本过滤与相似度比较，用来消除逐帧识别时的抖动。
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import List, Optional, Sequence

import numpy as np
from PIL import Image

# 中日韩文字（含假名、谚文）——这些字符之间不加空格
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]")
_NO_SPACE_BEFORE = set(",.!?;:%)]}>，。！？；：、）》」』】”’…")
_NO_SPACE_AFTER = set("([{<（《「『【“‘")


@dataclass
class OcrResult:
    text: str = ""
    lines: List[str] = field(default_factory=list)
    score: float = 0.0


@dataclass
class _Item:
    x0: float
    x1: float
    y0: float
    y1: float
    text: str
    score: float

    @property
    def yc(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def h(self) -> float:
        return self.y1 - self.y0


@dataclass
class _Line:
    items: List[_Item]

    def __post_init__(self) -> None:
        self.y0 = min(i.y0 for i in self.items)
        self.y1 = max(i.y1 for i in self.items)

    @property
    def yc(self) -> float:
        return (self.y0 + self.y1) / 2

    def add(self, item: _Item) -> None:
        self.items.append(item)
        self.y0 = min(self.y0, item.y0)
        self.y1 = max(self.y1, item.y1)


def is_cjk_char(ch: str) -> bool:
    return bool(ch) and bool(_CJK_RE.match(ch))


def smart_join(left: str, right: str, *, dehyphenate: bool = False) -> str:
    """拼接两段文本：中文之间不加空格，英文之间加空格，并处理标点/连字符。"""
    left = left.rstrip()
    right = right.lstrip()
    if not left:
        return right
    if not right:
        return left
    if dehyphenate and left.endswith("-") and len(left) >= 2 and left[-2].isalpha() and right[0].islower():
        return left[:-1] + right
    if right[0] in _NO_SPACE_BEFORE or left[-1] in _NO_SPACE_AFTER:
        return left + right
    if is_cjk_char(left[-1]) or is_cjk_char(right[0]):
        return left + right
    return left + " " + right


def _group_lines(items: Sequence[_Item]) -> List[_Line]:
    lines: List[_Line] = []
    for it in sorted(items, key=lambda i: i.yc):
        best: Optional[_Line] = None
        for ln in lines:
            overlap = min(ln.y1, it.y1) - max(ln.y0, it.y0)
            if overlap > 0.55 * max(1.0, min(ln.y1 - ln.y0, it.h)):
                best = ln
                break
        if best is None:
            lines.append(_Line([it]))
        else:
            best.add(it)
    lines.sort(key=lambda l: l.yc)
    return lines


def is_meaningful(text: str) -> bool:
    """过滤掉空串、纯标点、单个拉丁字母等明显的识别噪声。"""
    s = (text or "").strip()
    if not s:
        return False
    core = "".join(ch for ch in s if ch.isalnum())
    if not core:
        return False
    if len(core) == 1 and not is_cjk_char(core):
        return False
    if core.isdigit() and len(core) < 3:
        return False
    return True


def normalize_for_compare(text: str) -> str:
    """只保留字母/数字/汉字并转小写，用于判断两帧识别结果是否“同一句”。"""
    return "".join(ch for ch in (text or "").lower() if ch.isalnum())


def text_similarity(a: str, b: str) -> float:
    na, nb = normalize_for_compare(a), normalize_for_compare(b)
    if not na and not nb:
        return 1.0
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def normalize_for_cache(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


class OcrEngine:
    """RapidOCR 的轻量封装。注意：实例只能在创建它的线程里调用。"""

    def __init__(self, min_score: float = 0.5, det_max_side: int = 1280):
        # 延迟导入：启动界面时不必马上加载 onnxruntime
        from rapidocr_onnxruntime import RapidOCR

        # limit_type='max' 非常关键：字幕条通常是“宽而矮”的图片，
        # 默认的 limit_type='min' 会把它放大数倍，又慢又容易把一行字切碎。
        self._ocr = RapidOCR(
            use_angle_cls=False,
            det_limit_type="max",
            det_limit_side_len=det_max_side,
            det_model_path="",
            det_box_thresh=0.5,
            det_thresh=0.3,
            text_score=0.5,
        )
        self.min_score = min_score

    def recognize(self, image: Image.Image) -> OcrResult:
        rgb = np.asarray(image.convert("RGB"))
        if rgb.ndim != 3 or rgb.shape[0] < 4 or rgb.shape[1] < 4:
            return OcrResult()
        bgr = np.ascontiguousarray(rgb[:, :, ::-1])
        try:
            raw, _elapse = self._ocr(bgr)
        except Exception:
            return OcrResult()
        items: List[_Item] = []
        for entry in raw or []:
            try:
                box, text, score = entry[0], str(entry[1]).strip(), float(entry[2])
            except (TypeError, ValueError, IndexError):
                continue
            if not text or score < self.min_score:
                continue
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
            items.append(_Item(min(xs), max(xs), min(ys), max(ys), text, score))
        if not items:
            return OcrResult()

        line_texts: List[str] = []
        scores: List[float] = []
        for ln in _group_lines(items):
            parts = []
            for it in sorted(ln.items, key=lambda i: i.x0):
                parts.append(it)
                scores.append(it.score)
            merged = parts[0].text
            for it in parts[1:]:
                merged = smart_join(merged, it.text)
            merged = merged.strip()
            if merged:
                line_texts.append(merged)

        text = ""
        for line in line_texts:
            text = smart_join(text, line, dehyphenate=True)
        # 清理零宽字符与多余空格
        text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]", "", text)
        text = re.sub(r"[ \t]+", " ", text).strip()
        avg = sum(scores) / len(scores) if scores else 0.0
        if not is_meaningful(text):
            return OcrResult(text="", lines=line_texts, score=avg)
        return OcrResult(text=text, lines=line_texts, score=avg)
