"""配置与缓存路径管理。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

from . import APP_NAME

DEFAULTS: Dict[str, Any] = {
    "region": None,             # {"x":..,"y":..,"w":..,"h":..}
    "source": "auto",           # 原文语言
    "target": "zh-CN",          # 目标语言
    "engine": "auto",           # auto / google / mymemory
    "backend": "auto",          # auto / portal / spectacle / x11
    "interval": 0.25,           # 截图扫描间隔（秒）
    "font_size": 22,            # 叠加层译文点大小
    "show_source": True,        # 叠加层是否显示原文
    "overlay_topmost": True,    # 叠加层是否始终置顶
    "overlay_pos": None,        # 用户拖动叠加层后的位置 [x, y]；None 表示自动贴在字幕区下方
}


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")
    return Path(base) / APP_NAME


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")
    return Path(base) / APP_NAME


def config_path() -> Path:
    return config_dir() / "config.json"


def cache_path() -> Path:
    return cache_dir() / "translations.json"


def load_config() -> Dict[str, Any]:
    cfg = dict(DEFAULTS)
    path = config_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for key in DEFAULTS:
                if key in raw:
                    cfg[key] = raw[key]
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return sanitize_config(cfg)


def save_config(cfg: Dict[str, Any]) -> None:
    path = config_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def sanitize_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """把配置文件里不合法的值改回默认值，避免界面启动时报错。"""
    from .translate import BACKEND_CHOICES, ENGINE_CHOICES, SOURCE_CHOICES, TARGET_CHOICES

    out = dict(DEFAULTS)
    region = cfg.get("region")
    if isinstance(region, dict):
        try:
            r = {k: int(region[k]) for k in ("x", "y", "w", "h")}
            if r["w"] >= 8 and r["h"] >= 8:
                out["region"] = r
        except (KeyError, TypeError, ValueError):
            pass
    if cfg.get("source") in SOURCE_CHOICES:
        out["source"] = cfg["source"]
    if cfg.get("target") in TARGET_CHOICES:
        out["target"] = cfg["target"]
    if cfg.get("engine") in {c for c, _ in ENGINE_CHOICES}:
        out["engine"] = cfg["engine"]
    if cfg.get("backend") in {c for c, _ in BACKEND_CHOICES}:
        out["backend"] = cfg["backend"]
    try:
        out["interval"] = min(3.0, max(0.1, float(cfg.get("interval", 0.25))))
    except (TypeError, ValueError):
        pass
    try:
        out["font_size"] = min(64, max(10, int(cfg.get("font_size", 22))))
    except (TypeError, ValueError):
        pass
    for key in ("show_source", "overlay_topmost"):
        if isinstance(cfg.get(key), bool):
            out[key] = cfg[key]
    pos = cfg.get("overlay_pos")
    if (
        isinstance(pos, (list, tuple))
        and len(pos) == 2
        and all(isinstance(v, (int, float)) for v in pos)
    ):
        out["overlay_pos"] = [int(pos[0]), int(pos[1])]
    return out
