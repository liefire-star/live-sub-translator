"""免费在线翻译与结果缓存。

内置两个无需 API Key 的免费翻译渠道：
- Google 翻译网页端公开接口（clients5.google.com/translate_a/t，仅需普通 HTTP 请求）
- MyMemory 翻译 API（匿名每天约 5000 字符，填邮箱可提升到约 50000 字符）

“自动”模式按 Google → MyMemory 的顺序尝试，前一个失败自动换下一个。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, Optional

from .ocr import normalize_for_cache

# 语言代码 -> 显示名称（兼容 Google 与 MyMemory 的代码习惯）
LANGUAGES: Dict[str, str] = {
    "auto": "自动检测",
    "en": "英语",
    "zh-CN": "中文（简体）",
    "zh-TW": "中文（繁体）",
    "ja": "日语",
    "ko": "韩语",
    "fr": "法语",
    "de": "德语",
    "es": "西班牙语",
    "ru": "俄语",
    "pt": "葡萄牙语",
    "it": "意大利语",
    "vi": "越南语",
    "th": "泰语",
    "ar": "阿拉伯语",
    "id": "印尼语",
    "tr": "土耳其语",
}
SOURCE_CHOICES = list(LANGUAGES.keys())
TARGET_CHOICES = [code for code in LANGUAGES if code != "auto"]

# 翻译服务选项：(代码, 显示名称)
ENGINE_CHOICES = [
    ("auto", "自动（Google → MyMemory）"),
    ("google", "Google 翻译"),
    ("mymemory", "MyMemory"),
]

# 截图方式选项：(代码, 显示名称)
BACKEND_CHOICES = [
    ("auto", "自动"),
    ("portal", "Portal（Wayland 通用）"),
    ("spectacle", "Spectacle（KDE）"),
    ("x11", "X11 直接抓屏"),
]

_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


class TranslateError(RuntimeError):
    """翻译失败（网络错误、被限流、返回为空等）。"""


_ZW_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")  # 零宽字符等不可见字符


def clean_text(text: str) -> str:
    """去掉零宽字符、不换行空格，并压缩首尾空白。"""
    return _ZW_RE.sub("", text or "").replace("\u00a0", " ").strip()


@dataclass
class Translation:
    text: str
    detected: str = ""
    engine: str = ""


# ---------------------------------------------------------------- 网络请求


def _get_json(url: str, timeout: float) -> object:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _UA,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise TranslateError(f"HTTP {exc.code}") from exc
    except Exception as exc:  # URLError / TimeoutError / ...
        raise TranslateError(f"网络错误（{exc}）") from exc
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except ValueError as exc:
        raise TranslateError("返回内容不是 JSON") from exc


def google_translate(text: str, source: str, target: str, timeout: float = 6.0) -> Translation:
    url = "https://clients5.google.com/translate_a/t?" + urllib.parse.urlencode(
        {"client": "dict-chrome-ex", "sl": source, "tl": target, "q": text}
    )
    data = _get_json(url, timeout)
    detected = source if source != "auto" else ""
    pieces: list[str] = []
    # 返回格式随参数变化：
    #   sl=auto         -> [["译文", "en"]]
    #   sl=en（显式）   -> ["译文"]
    if isinstance(data, list) and data:
        if isinstance(data[0], list):
            for seg in data:
                if isinstance(seg, list) and seg and isinstance(seg[0], str):
                    pieces.append(seg[0])
                    if source == "auto" and len(seg) > 1 and isinstance(seg[1], str):
                        detected = detected or seg[1]
        else:
            pieces = [x for x in data if isinstance(x, str)]
    out = clean_text("".join(pieces))
    if not out:
        raise TranslateError("Google 返回为空")
    return Translation(text=out, detected=detected, engine="google")


def mymemory_translate(
    text: str, source: str, target: str, timeout: float = 8.0, email: str = ""
) -> Translation:
    if len(text.encode("utf-8")) > 480:
        # MyMemory 单次最多 500 字节，超出部分截断，避免整个请求失败
        text = text.encode("utf-8")[:478].decode("utf-8", "ignore") + "…"
    src = "autodetect" if source == "auto" else source
    params = {"q": text, "langpair": f"{src}|{target}"}
    if email:
        params["de"] = email
    data = _get_json(
        "https://api.mymemory.translated.net/get?" + urllib.parse.urlencode(params), timeout
    )
    if not isinstance(data, dict):
        raise TranslateError("MyMemory 返回格式异常")
    try:
        status = int(data.get("responseStatus", 0))
    except (TypeError, ValueError):
        status = 0
    translated = clean_text(str((data.get("responseData") or {}).get("translatedText") or ""))
    if status != 200 or not translated:
        detail = str(data.get("responseDetails") or "").strip()
        raise TranslateError(f"MyMemory 错误（{status}）{(': ' + detail) if detail else ''}")
    if "MYMEMORY WARNING" in translated.upper():
        raise TranslateError("MyMemory 今日免费额度已用完")
    detected = "" if source == "auto" else source
    return Translation(text=translated, detected=detected, engine="mymemory")


_ENGINES = {
    "google": lambda text, src, tgt, timeout=6.0: google_translate(text, src, tgt, timeout),
    "mymemory": lambda text, src, tgt, timeout=6.0: mymemory_translate(text, src, tgt, timeout),
}


def translate(
    text: str, source: str, target: str, engine: str = "auto", timeout: float = 6.0
) -> Translation:
    """翻译一段文字；engine='auto' 时失败自动切换下一个渠道。"""
    text = (text or "").strip()
    if not text:
        raise TranslateError("没有需要翻译的文字")
    chain = ["google", "mymemory"] if engine == "auto" else [engine]
    errors = []
    for name in chain:
        fn = _ENGINES.get(name)
        if fn is None:
            errors.append(f"未知翻译服务 {name}")
            continue
        try:
            result = fn(text, source, target, timeout)
            if result.text.strip():
                return result
            errors.append(f"{name}: 返回为空")
        except Exception as exc:  # noqa: BLE001 - 汇总所有渠道的错误
            errors.append(f"{name}: {exc}")
    raise TranslateError("；".join(errors) or "翻译失败")


def language_name(code: str) -> str:
    if not code:
        return ""
    if code in LANGUAGES:
        return LANGUAGES[code]
    base = code.split("-")[0].split("_")[0].lower()
    for known, name in LANGUAGES.items():
        if known.split("-")[0] == base:
            return name
    return code


# ---------------------------------------------------------------- 结果缓存


def make_cache_key(source: str, target: str, text: str) -> str:
    return f"{source}|{target}|{normalize_for_cache(text)}"


class TranslationCache:
    """线程安全的 LRU 缓存，可持久化到磁盘，重复出现的字幕不再请求网络。"""

    def __init__(self, path: Optional[Path] = None, maxsize: int = 800):
        self._path = Path(path) if path else None
        self._maxsize = maxsize
        self._data: "OrderedDict[str, Translation]" = OrderedDict()
        self._lock = threading.Lock()
        self._dirty = False
        self._load()

    def _load(self) -> None:
        if not self._path or not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            entries = raw.get("entries", {}) if isinstance(raw, dict) else {}
            for key, val in entries.items():
                if isinstance(val, dict) and isinstance(val.get("text"), str):
                    self._data[key] = Translation(
                        text=clean_text(val["text"]),
                        detected=str(val.get("detected") or ""),
                        engine=str(val.get("engine") or ""),
                    )
            while len(self._data) > self._maxsize:
                self._data.popitem(last=False)
        except Exception:
            self._data.clear()

    def get(self, key: str) -> Optional[Translation]:
        with self._lock:
            tr = self._data.get(key)
            if tr is not None:
                self._data.move_to_end(key)
            return tr

    def put(self, key: str, tr: Translation) -> None:
        with self._lock:
            self._data[key] = tr
            self._data.move_to_end(key)
            while len(self._data) > self._maxsize:
                self._data.popitem(last=False)
            self._dirty = True

    def save(self) -> None:
        if not self._path:
            return
        with self._lock:
            if not self._dirty:
                return
            payload = {
                "version": 1,
                "entries": {k: asdict(v) for k, v in self._data.items()},
            }
            self._dirty = False
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._path)
        except Exception:
            pass
