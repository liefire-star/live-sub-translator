"""GTK3 毛玻璃界面：主控制窗口（磁贴风格）、全屏框选界面、悬浮译文窗。

在 KDE Wayland 会话下通过 XWayland（GDK_BACKEND=x11）运行：
- 窗口使用 RGBA 透明视觉 + cairo 绘制圆角玻璃底板；
- 通过 X11 属性 ``_KDE_NET_WM_BLUR_BEHIND_REGION`` 请求 KWin 对窗口背后的桌面做
  高斯模糊，得到真正的“毛玻璃”效果（属性设置失败时退化为半透明玻璃，不影响使用）。
"""

from __future__ import annotations

import math
import os
import queue
import shutil
import subprocess
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango, PangoCairo  # noqa: E402

from PIL import Image, ImageEnhance  # noqa: E402

from . import APP_TITLE, __version__  # noqa: E402
from .capture import Rect, make_capture  # noqa: E402
from .config import cache_path, load_config, sanitize_config, save_config  # noqa: E402
from .layout import clamp_pos, rounded_region_rects, shorten  # noqa: E402
from .ocr import normalize_for_compare  # noqa: E402
from .pipeline import Pipeline  # noqa: E402
from .translate import (  # noqa: E402
    BACKEND_CHOICES,
    ENGINE_CHOICES,
    LANGUAGES,
    SOURCE_CHOICES,
    TARGET_CHOICES,
    language_name,
)

UI_FONT_FAMILY = "Noto Sans CJK SC"

STATE_COLORS = {
    "muted": "#94a3b8",
    "ok": "#4ade80",
    "warn": "#fbbf24",
    "err": "#f87171",
    "accent": "#60a5fa",
}

MAIN_RADIUS = 20
MAIN_WIDTH = 860

# ---------------------------------------------------------------- 样式表

CSS = r"""
* {
    font-family: "Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC", "WenQuanYi Micro Hei", "DejaVu Sans", sans-serif;
}

.title { font-size: 21px; font-weight: bold; color: #f8fafc; }
.version { font-size: 11px; color: rgba(165,180,200,0.95); }
.subtitle { font-size: 12px; color: rgba(178,191,209,0.96); }

.tile {
    background-color: rgba(255,255,255,0.07);
    border: 1px solid rgba(255,255,255,0.11);
    border-radius: 16px;
    padding: 11px 13px;
}
.tile.region {
    background-color: rgba(96,165,250,0.10);
    border-color: rgba(147,197,253,0.24);
}
.tile-title { font-size: 11px; font-weight: bold; color: rgba(147,197,253,0.95); }
.tile-value { font-size: 12px; font-weight: bold; color: #e8eef6; }
.hint { font-size: 11px; color: rgba(180,193,210,0.95); }
.footer { font-size: 11px; color: rgba(168,183,203,0.90); }

.step-value { font-size: 16px; font-weight: bold; color: #f8fafc; }
.status-text { font-size: 12px; font-weight: bold; }
.line { font-size: 12px; color: #dbe6f3; }

button.primary {
    background-image: none;
    background-color: #3b82f6;
    color: #ffffff;
    border: 1px solid rgba(191,219,254,0.45);
    border-radius: 11px;
    padding: 6px 16px;
    font-size: 13px;
    font-weight: bold;
    box-shadow: none;
    text-shadow: none;
}
button.primary:hover { background-color: #2563eb; }
button.primary:active { background-color: #1d4ed8; }
button.primary:disabled {
    background-color: rgba(59,130,246,0.22);
    border-color: rgba(147,197,253,0.14);
    color: rgba(255,255,255,0.42);
}

button.ghost {
    background-image: none;
    background-color: rgba(255,255,255,0.08);
    color: #e8eef6;
    border: 1px solid rgba(255,255,255,0.14);
    border-radius: 11px;
    padding: 6px 16px;
    font-size: 13px;
    font-weight: bold;
    box-shadow: none;
    text-shadow: none;
}
button.ghost:hover { background-color: rgba(255,255,255,0.15); }
button.ghost:active { background-color: rgba(255,255,255,0.20); }
button.ghost:disabled {
    background-color: rgba(255,255,255,0.03);
    border-color: rgba(255,255,255,0.06);
    color: rgba(232,238,246,0.35);
}

button.big { padding: 9px 26px; font-size: 14px; border-radius: 13px; }

button.step {
    background-image: none;
    background-color: rgba(255,255,255,0.09);
    color: #e8eef6;
    border: 1px solid rgba(255,255,255,0.13);
    border-radius: 9px;
    min-width: 28px;
    min-height: 28px;
    padding: 0;
    font-size: 16px;
    font-weight: bold;
    box-shadow: none;
    text-shadow: none;
}
button.step:hover { background-color: rgba(59,130,246,0.72); border-color: rgba(147,197,253,0.55); }
button.step:active { background-color: #2563eb; }
button.step:disabled {
    background-color: rgba(255,255,255,0.03);
    color: rgba(232,238,246,0.30);
    border-color: rgba(255,255,255,0.06);
}

button.icon {
    background-image: none;
    background-color: transparent;
    color: rgba(203,213,225,0.88);
    border: none;
    box-shadow: none;
    text-shadow: none;
    border-radius: 8px;
    min-width: 28px;
    min-height: 26px;
    padding: 0 6px;
    font-size: 14px;
    font-weight: bold;
}
button.icon:hover { background-color: rgba(255,255,255,0.12); color: #ffffff; }
button.icon.close:hover { background-color: rgba(239,68,68,0.82); color: #ffffff; }

combobox { background: none; }
combobox button {
    background-image: none;
    background-color: rgba(8,13,24,0.52);
    color: #e8eef6;
    border: 1px solid rgba(255,255,255,0.12);
    border-radius: 10px;
    padding: 5px 10px;
    min-height: 20px;
    font-size: 12px;
    box-shadow: none;
    text-shadow: none;
}
combobox button:hover { border-color: rgba(147,197,253,0.45); background-color: rgba(8,13,24,0.66); }
combobox button:checked, combobox button:active {
    background-color: rgba(8,13,24,0.72);
    border-color: rgba(147,197,253,0.60);
}
combobox arrow {
    color: rgba(203,213,225,0.90);
    -gtk-icon-source: -gtk-icontheme("pan-down-symbolic");
    min-width: 14px;
    min-height: 14px;
}
combobox window.popup { background-color: transparent; }
combobox window.popup > decoration {
    margin: 0;
    padding: 0;
    border: none;
    border-radius: 10px;
    box-shadow: none;
    background-color: transparent;
}
combobox window.popup menu,
combobox window.popup .menu {
    margin: 0;
    padding: 5px;
    background-color: rgb(15,22,36);
    border: 1px solid rgba(147,197,253,0.28);
    border-radius: 10px;
    color: #e8eef6;
}
combobox window.popup menu menuitem {
    min-height: 22px;
    padding: 5px 12px;
    border-radius: 6px;
    color: #e8eef6;
    font-size: 12px;
}
combobox window.popup menu menuitem:hover { background-color: #3b82f6; color: #ffffff; }

switch {
    background-image: none;
    background-color: rgba(8,13,24,0.60);
    border: 1px solid rgba(255,255,255,0.14);
    border-radius: 999px;
    min-width: 40px;
    min-height: 22px;
}
switch:checked { background-color: #3b82f6; border-color: rgba(147,197,253,0.65); }
switch slider {
    background-image: none;
    background-color: #f1f5f9;
    border: none;
    border-radius: 999px;
    min-width: 16px;
    min-height: 16px;
    margin: 2px;
    box-shadow: none;
}

.ov-src { color: rgba(214,226,240,0.86); }
.ov-dst { color: #ffffff; }
.ov-dst.pending { color: rgba(228,234,244,0.86); }
.ov-dst.error { color: #fecaca; }
"""

# ---------------------------------------------------------------- 通用工具


def set_label_color(label: Gtk.Label, color: str) -> None:
    rgba = Gdk.RGBA()
    if rgba.parse(color):
        label.override_color(Gtk.StateFlags.NORMAL, rgba)


def screen_size() -> Tuple[int, int]:
    try:
        screen = Gdk.Screen.get_default()
        return int(screen.get_width()), int(screen.get_height())
    except Exception:
        return 1920, 1080


def _window_xid(widget: Gtk.Widget) -> Optional[int]:
    gw = widget.get_window()
    if gw is None:
        return None
    try:
        return int(gw.get_xid())
    except Exception:
        return None


def enable_blur_behind(widget: Gtk.Widget, w: int, h: int, radius: int) -> None:
    """请求 KWin 模糊窗口背后的内容（KDE 毛玻璃）；非 KDE/X11 环境静默跳过。"""
    xid = _window_xid(widget)
    if xid is None or not shutil.which("xprop"):
        return
    rects = rounded_region_rects(w, h, radius)
    if not rects:
        return
    value = ", ".join(f"{x}, {y}, {rw}, {rh}" for x, y, rw, rh in rects)
    try:
        subprocess.run(
            [
                "xprop", "-id", hex(xid),
                "-f", "_KDE_NET_WM_BLUR_BEHIND_REGION", "32c",
                "-set", "_KDE_NET_WM_BLUR_BEHIND_REGION", value,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
    except Exception:
        pass


# KWin 的分层（低 → 高）：Normal < Above < Notification < Active（活动全屏）< CriticalNotification < OnScreenDisplay。
# “关键通知”层级高于活动全屏窗口，且与普通窗口一样可自由定位、拖动、改变大小
# （OnScreenDisplay 类型会被 KWin 在每次尺寸变化时强制重排到屏幕中下部，无法用于可拖动的字幕窗）。
KDE_CRITICAL_WINDOW_TYPE = "_KDE_NET_WM_WINDOW_TYPE_CRITICAL_NOTIFICATION"


def is_kde_desktop() -> bool:
    """当前是否运行在 KDE Plasma 桌面（KWin）。"""
    if "KDE" in (os.environ.get("XDG_CURRENT_DESKTOP") or "").upper():
        return True
    return bool(os.environ.get("KDE_FULL_SESSION"))


def set_kde_window_type(widget: Gtk.Widget, topmost: bool) -> None:
    """在 KDE（X11 / XWayland）下设置悬浮窗的窗口类型。

    置顶时写成 ``_KDE_NET_WM_WINDOW_TYPE_CRITICAL_NOTIFICATION``，KWin 会把它放进
    CriticalNotificationLayer（高于活动全屏窗口所在的 ActiveLayer），这样别的程序全屏
    播放时悬浮字幕仍然显示在最上层；非置顶时写成普通的 ``_NET_WM_WINDOW_TYPE_NORMAL``。

    注意：KWin 只在窗口首次映射（map）时读取窗口类型并确定层级，所以必须在窗口显示前
    调用（先 realize 拿到 X11 窗口 ID，再在首次 show 之前写入属性）。
    """
    if not is_kde_desktop():
        return
    xid = _window_xid(widget)
    if xid is None or not shutil.which("xprop"):
        return
    atom = KDE_CRITICAL_WINDOW_TYPE if topmost else "_NET_WM_WINDOW_TYPE_NORMAL"
    try:
        subprocess.run(
            [
                "xprop", "-id", hex(xid),
                "-f", "_NET_WM_WINDOW_TYPE", "32a",
                "-set", "_NET_WM_WINDOW_TYPE", atom,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
    except Exception:
        pass


def pil_to_pixbuf(img: Image.Image) -> GdkPixbuf.Pixbuf:
    if img.mode == "RGBA":
        data = img.tobytes()
        return GdkPixbuf.Pixbuf.new_from_bytes(
            GLib.Bytes.new(data), GdkPixbuf.Colorspace.RGB, True, 8,
            img.width, img.height, img.width * 4,
        )
    img = img.convert("RGB")
    data = img.tobytes()
    return GdkPixbuf.Pixbuf.new_from_bytes(
        GLib.Bytes.new(data), GdkPixbuf.Colorspace.RGB, False, 8,
        img.width, img.height, img.width * 3,
    )


def rounded_path(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    r = max(0.0, min(r, w / 2.0, h / 2.0))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def draw_glass(
    cr: cairo.Context,
    w: int,
    h: int,
    radius: float,
    fill: Tuple[float, float, float, float],
    border: Tuple[float, float, float, float],
    border_width: float = 1.0,
    sheen: bool = True,
) -> None:
    """绘制圆角毛玻璃底板：半透明底色 + 顶部高光 + 1px 描边。"""
    x, y, ww, hh = 0.5, 0.5, w - 1.0, h - 1.0
    r = max(0.0, min(radius, ww / 2.0, hh / 2.0))
    rounded_path(cr, x, y, ww, hh, r)
    cr.set_source_rgba(*fill)
    cr.fill_preserve()
    if sheen:
        cr.save()
        cr.clip_preserve()
        grad = cairo.LinearGradient(0, 0, 0, h)
        grad.add_color_stop_rgba(0.0, 1, 1, 1, 0.075)
        grad.add_color_stop_rgba(0.28, 1, 1, 1, 0.0)
        grad.add_color_stop_rgba(1.0, 0, 0, 0, 0.10)
        cr.set_source(grad)
        cr.paint()
        cr.restore()
    rounded_path(cr, x, y, ww, hh, r)
    cr.set_source_rgba(*border)
    cr.set_line_width(border_width)
    cr.stroke()


# ---------------------------------------------------------------- 数值步进器


class Stepper(Gtk.Box):
    """带 − / + 按钮的数值步进器（磁贴里的数值调节控件）。"""

    def __init__(
        self,
        minimum: float,
        maximum: float,
        step: float,
        value: float,
        fmt: Callable[[float], str],
        on_changed: Callable[[], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.minimum = minimum
        self.maximum = maximum
        self.step = step
        self.fmt = fmt
        self.on_changed = on_changed
        self.value = float(value)

        self.btn_minus = Gtk.Button(label="−")
        self.btn_minus.get_style_context().add_class("step")
        self.btn_minus.set_tooltip_text("减小")
        self.btn_minus.connect("clicked", lambda *_: self._bump(-1))

        self.lbl = Gtk.Label()
        self.lbl.get_style_context().add_class("step-value")
        self.lbl.set_hexpand(True)
        self.lbl.set_halign(Gtk.Align.CENTER)

        self.btn_plus = Gtk.Button(label="+")
        self.btn_plus.get_style_context().add_class("step")
        self.btn_plus.set_tooltip_text("增大")
        self.btn_plus.connect("clicked", lambda *_: self._bump(1))

        self.pack_start(self.btn_minus, False, False, 0)
        self.pack_start(self.lbl, True, True, 0)
        self.pack_start(self.btn_plus, False, False, 0)
        self._refresh()

    def _bump(self, direction: int) -> None:
        new = round(self.value + direction * self.step, 4)
        new = max(self.minimum, min(self.maximum, new))
        if abs(new - self.value) < 1e-9:
            return
        self.value = new
        self._refresh()
        self.on_changed()

    def set_value(self, value: float) -> None:
        self.value = max(self.minimum, min(self.maximum, float(value)))
        self._refresh()

    def _refresh(self) -> None:
        self.lbl.set_text(self.fmt(self.value))
        self.btn_minus.set_sensitive(self.value > self.minimum + 1e-9)
        self.btn_plus.set_sensitive(self.value < self.maximum - 1e-9)


# ---------------------------------------------------------------- 悬浮译文窗


class Overlay:
    """无边框毛玻璃悬浮窗：显示“原文 + 译文”，可按住拖动，位置可被记住。"""

    RADIUS = 16
    PAD_X = 20
    PAD_Y = 12
    SPACING = 4

    def __init__(self, get_opts: Callable[[], Dict[str, Any]], on_move: Callable[[int, int], None]) -> None:
        self.get_opts = get_opts
        self.on_move = on_move
        self._current: Optional[Tuple[str, str, str]] = None  # (src, dst, kind)
        self._visible = False
        self._w, self._h = 420, 80
        self._x, self._y = 0, 0
        self._drag: Optional[Tuple[int, int]] = None
        self._topmost = bool(get_opts().get("overlay_topmost", True))
        self._blur_size: Optional[Tuple[int, int]] = None
        self._destroyed = False
        self._rendering = False
        self._building = False
        self._build_window()

    def _build_window(self) -> None:
        """创建悬浮窗及其子控件（首次创建以及切换置顶状态需要重建窗口时调用）。"""
        self.win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        self.win.set_decorated(False)
        self.win.set_app_paintable(True)
        self.win.set_resizable(False)
        self.win.set_skip_taskbar_hint(True)
        self.win.set_skip_pager_hint(True)
        self.win.set_keep_above(bool(self._topmost))
        self.win.set_accept_focus(False)
        self.win.set_focus_on_map(False)
        visual = self.win.get_screen().get_rgba_visual()
        if visual is not None:
            self.win.set_visual(visual)
        self.win.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON1_MOTION_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
        )
        self.win.connect("draw", self._on_draw)
        self.win.connect("size-allocate", self._on_allocate)
        self.win.connect("button-press-event", self._on_press)
        self.win.connect("motion-notify-event", self._on_motion)
        self.win.connect("button-release-event", self._on_release)

        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=self.SPACING)
        self.box.set_margin_start(self.PAD_X)
        self.box.set_margin_end(self.PAD_X)
        self.box.set_margin_top(self.PAD_Y)
        self.box.set_margin_bottom(self.PAD_Y)

        self.src_lbl = Gtk.Label()
        self.src_lbl.set_xalign(0.0)
        self.src_lbl.set_line_wrap(True)
        self.src_lbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.src_lbl.set_max_width_chars(1)
        self.src_lbl.get_style_context().add_class("ov-src")

        self.dst_lbl = Gtk.Label()
        self.dst_lbl.set_xalign(0.0)
        self.dst_lbl.set_line_wrap(True)
        self.dst_lbl.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.dst_lbl.set_max_width_chars(1)
        ctx = self.dst_lbl.get_style_context()
        ctx.add_class("ov-dst")
        ctx.add_class("pending")

        self.box.pack_start(self.src_lbl, False, True, 0)
        self.box.pack_start(self.dst_lbl, False, True, 0)
        self.win.add(self.box)

        # 先 realize 生成 X11 窗口，再在首次映射前写入窗口类型（KWin 只在映射时确定层级）
        self.win.realize()
        set_kde_window_type(self.win, bool(self._topmost))

    def _rebuild_window(self) -> None:
        """销毁旧窗口并按当前置顶状态新建窗口（KWin 不会动态更新已映射窗口的层级）。"""
        if self._destroyed:
            return
        self._building = True
        try:
            try:
                self.win.destroy()
            except Exception:
                pass
            self._blur_size = None
            self._drag = None
            self._build_window()
        finally:
            self._building = False
        self._visible = False

    def _apply_topmost(self, topmost: bool) -> None:
        """切换“始终置顶”：KDE 下重建窗口以切换窗口类型，其它环境直接 set_keep_above。"""
        if topmost == self._topmost:
            return
        self._topmost = topmost
        if is_kde_desktop() and _window_xid(self.win) is not None:
            self._rebuild_window()
        else:
            try:
                self.win.set_keep_above(topmost)
            except Exception:
                pass

    # ---- 对外接口

    @property
    def visible(self) -> bool:
        return self._visible

    @property
    def size(self) -> Tuple[int, int]:
        return self._w, self._h

    @property
    def position(self) -> Tuple[int, int]:
        return self._x, self._y

    def current_src(self) -> str:
        return self._current[0] if self._current else ""

    def show_pending(self, src: str = "") -> None:
        if src:
            self._set(src, "翻译中…", "pending")
        else:
            self._set("", "正在识别字幕…", "pending")

    def show_result(self, src: str, dst: str) -> None:
        self._set(src, dst, "result")

    def show_error(self, src: str, message: str) -> None:
        self._set(src, message, "error")

    def hide(self) -> None:
        if self._destroyed:
            return
        if self._visible:
            self.win.hide()
        self._visible = False
        self._current = None
        self._drag = None

    def refresh(self) -> None:
        """字号、是否显示原文、是否置顶等设置变化后重绘。"""
        if self._destroyed:
            return
        topmost = bool(self.get_opts().get("overlay_topmost", True))
        if self._current is not None:
            self._render(*self._current)
        elif topmost != self._topmost:
            self._apply_topmost(topmost)

    def move_to(self, x: int, y: int) -> None:
        self._x, self._y = int(x), int(y)
        if not self._destroyed:
            try:
                self.win.move(self._x, self._y)
            except Exception:
                pass

    def overlaps(self, rect: Rect, x: Optional[int] = None, y: Optional[int] = None) -> bool:
        if x is None:
            x = self._x
        if y is None:
            y = self._y
        return x < rect.right and x + self._w > rect.x and y < rect.bottom and y + self._h > rect.y

    def destroy(self) -> None:
        self._destroyed = True
        try:
            self.win.destroy()
        except Exception:
            pass

    # ---- 内部实现

    def _set(self, src: str, dst: str, kind: str) -> None:
        self._current = (src, dst, kind)
        self._render(src, dst, kind)

    def _render(self, src: str, dst: str, kind: str) -> None:
        if self._destroyed:
            return
        opts = self.get_opts()
        topmost = bool(opts.get("overlay_topmost", True))
        if topmost != self._topmost:
            # 切换置顶可能需要重建窗口（新标签控件），因此必须在取用标签前完成
            self._apply_topmost(topmost)
            opts = self.get_opts()
            topmost = bool(opts.get("overlay_topmost", True))
        region = opts.get("region")
        screen = opts.get("screen") or screen_size()
        sw = int(screen[0])
        font_size = int(opts.get("font_size", 22))
        show_src = bool(opts.get("show_source", True)) and bool(src.strip())
        width = int(max(420, min(region.w if region is not None else 760, sw - 24)))
        inner = width - 2 * self.PAD_X

        # 字体
        src_fd = Pango.FontDescription()
        src_fd.set_family(UI_FONT_FAMILY)
        src_fd.set_size(max(9, int(round(font_size * 0.56))) * Pango.SCALE)
        dst_fd = Pango.FontDescription()
        dst_fd.set_family(UI_FONT_FAMILY)
        dst_fd.set_size(font_size * Pango.SCALE)
        dst_fd.set_weight(Pango.Weight.BOLD if kind == "result" else Pango.Weight.NORMAL)
        self.src_lbl.override_font(src_fd)
        self.dst_lbl.override_font(dst_fd)

        # 文案与配色
        ctx = self.dst_lbl.get_style_context()
        for cls in ("pending", "result", "error"):
            ctx.remove_class(cls)
        ctx.add_class(kind)

        self.src_lbl.set_text(src)
        self.src_lbl.set_size_request(inner, -1)
        self.dst_lbl.set_text(dst)
        self.dst_lbl.set_size_request(inner, -1)
        # 先确定原文标签是否参与布局，再估算高度，避免首次显示时多出一行空白
        self.src_lbl.set_visible(show_src)

        # 估算高度（与 GTK 实际换行保持一致；_settle 会按实际分配尺寸再校正一次）
        _min_h, dst_h = self.dst_lbl.get_preferred_height_for_width(inner)
        src_h = 0
        if show_src:
            _min_h2, src_h = self.src_lbl.get_preferred_height_for_width(inner)
        height = self.PAD_Y * 2 + dst_h + (src_h + self.SPACING if show_src else 0) + 2
        self._w, self._h = width, int(height)

        self._reposition()

        # 先确定尺寸/位置再显示，避免闪动
        first_show = not self._visible
        self._visible = True
        self._rendering = True
        try:
            if first_show:
                self.win.show_all()
                self.src_lbl.set_visible(show_src)
            self.win.resize(self._w, self._h)
            self.win.move(self._x, self._y)
        finally:
            self._rendering = False
        self.win.queue_draw()
        # 让 KWin 模糊区域与新的窗口尺寸保持一致；实际分配尺寸由 size-allocate 与 _sync_size 同步
        GLib.idle_add(self._sync_size)
        GLib.idle_add(self._refresh_blur)
        if first_show:
            # KWin 映射时可能先按默认位置摆放窗口，映射后立刻再校正一次位置
            GLib.idle_add(self._ensure_position)
            GLib.timeout_add(40, self._ensure_position)

    def _ensure_position(self) -> bool:
        """首次映射 / 重建窗口后，把窗口拉回我们计算的位置（防止被窗口管理器默认摆放）。"""
        if self._destroyed or not self._visible or self._drag is not None:
            return False
        try:
            self.win.move(self._x, self._y)
        except Exception:
            pass
        return False

    def _overlaps_rect(self, rect: Rect, x: int, y: int, w: int, h: int) -> bool:
        return x < rect.right and x + w > rect.x and y < rect.bottom and y + h > rect.y

    def _auto_outside(self, region: Rect, w: int, h: int, sw: int, sh: int) -> Tuple[int, int]:
        """自动放置：优先贴在字幕区下方；放不下（会超出屏幕）则放到上方。"""
        y = region.bottom + 10
        if y + h <= sh - 6:
            return region.x, y
        y = region.y - h - 10
        if y >= 6:
            return region.x, y
        # 字幕区几乎占满整屏，没有完全不重叠的位置：尽量贴在下沿
        return clamp_pos(region.x, region.bottom + 10, w, h, sw, sh)

    def _reposition(self) -> None:
        """根据当前尺寸、保存的位置与字幕区计算窗口位置。"""
        opts = self.get_opts()
        region = opts.get("region")
        sw, sh = (int(v) for v in (opts.get("screen") or screen_size()))
        pos = None if self._drag is not None else opts.get("overlay_pos")
        w, h = self._w, self._h

        if self._drag is not None:
            x, y = self._x, self._y
        elif pos is not None:
            x, y = int(pos[0]), int(pos[1])
        elif region is not None:
            x, y = self._auto_outside(region, w, h, sw, sh)
        else:
            x, y = (sw - w) // 2, int(sh * 0.82)
        x, y = clamp_pos(x, y, w, h, sw, sh)

        # 兜底：位置（例如被屏幕边缘钳制后）如果落进了字幕识别区，就挪到字幕区外侧，
        # 避免悬浮窗里的“正在识别字幕…”等文字被自己识别进去。
        if self._drag is None and region is not None and self._overlaps_rect(region, x, y, w, h):
            ax, ay = self._auto_outside(region, w, h, sw, sh)
            if not self._overlaps_rect(region, ax, ay, w, h):
                x, y = ax, ay
        self._x, self._y = x, y

    def _refresh_blur(self) -> bool:
        if self._destroyed or not self._visible:
            return False
        w, h = self.win.get_size()
        if w > 1 and h > 1:
            enable_blur_behind(self.win, w, h, self.RADIUS)
        return False

    def _apply_actual_size(self, aw: int, ah: int) -> None:
        """用窗口实际分配到的尺寸校正 _w/_h（字体行高取整后可能与估算差几像素）。"""
        if self._destroyed or not self._visible or aw <= 1 or ah <= 1:
            return
        size = (int(aw), int(ah))
        if size != (self._w, self._h):
            self._w, self._h = size
            if self._current is not None:
                GLib.idle_add(self._reposition_after_allocate)

    def _sync_size(self) -> bool:
        if self._destroyed or not self._visible:
            return False
        alloc = self.win.get_allocation()
        self._apply_actual_size(alloc.width, alloc.height)
        return False

    def _on_allocate(self, _widget: Gtk.Widget, alloc: Gdk.Rectangle) -> None:
        if self._destroyed or self._building or not self._visible or getattr(self, "_rendering", False):
            return
        aw, ah = int(alloc.width), int(alloc.height)
        if aw <= 1 or ah <= 1:
            return
        size = (aw, ah)
        if size != self._blur_size:
            self._blur_size = size
            enable_blur_behind(self.win, aw, ah, self.RADIUS)
        self._apply_actual_size(aw, ah)

    def _reposition_after_allocate(self) -> bool:
        if self._destroyed or not self._visible or self._current is None:
            return False
        old = (self._x, self._y)
        self._reposition()
        if (self._x, self._y) != old:
            try:
                self.win.move(self._x, self._y)
            except Exception:
                pass
        return False

    def _on_draw(self, widget: Gtk.Widget, cr: cairo.Context) -> bool:
        alloc = widget.get_allocation()
        kind = self._current[2] if self._current else "pending"
        if kind == "result":
            border = (0.576, 0.773, 0.980, 0.46)
        elif kind == "error":
            border = (0.972, 0.443, 0.443, 0.58)
        else:
            border = (1.0, 1.0, 1.0, 0.18)
        draw_glass(cr, alloc.width, alloc.height, self.RADIUS, (9 / 255, 13 / 255, 22 / 255, 0.72), border)
        return False

    # ---- 拖动

    def _on_press(self, _widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if self._visible and not self._building and event.button == 1:
            # 用窗口内的相对坐标作拖动偏移，避免窗口被 WM 挪动后（self._x/_y 与实际位置
            # 有偏差，或刚刚重建窗口）按下瞬间发生跳动
            self._x = int(event.x_root) - int(event.x)
            self._y = int(event.y_root) - int(event.y)
            self._drag = (int(event.x), int(event.y))
            return True
        return False

    def _on_motion(self, _widget: Gtk.Widget, event: Gdk.EventMotion) -> bool:
        if self._drag is None:
            return False
        dx, dy = self._drag
        opts = self.get_opts()
        sw, sh = opts.get("screen") or screen_size()
        x, y = clamp_pos(int(event.x_root) - dx, int(event.y_root) - dy, self._w, self._h, int(sw), int(sh), margin=0)
        self._x, self._y = x, y
        self.win.move(x, y)
        return True

    def _on_release(self, _widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if self._drag is None or event.button != 1:
            return False
        self._drag = None
        self.on_move(self._x, self._y)
        return True

    def cancel_drag(self) -> None:
        self._drag = None


# ---------------------------------------------------------------- 全屏框选界面


class RegionSelector:
    """全屏框选界面：显示压暗的整屏截图，拖拽区域恢复高亮并显示尺寸。"""

    MIN_W = 24
    MIN_H = 16

    def __init__(
        self,
        screenshot: Image.Image,
        logical_screen: Tuple[int, int],
        on_done: Callable[[Optional[Rect]], None],
    ) -> None:
        self.on_done = on_done
        self.sw, self.sh = int(logical_screen[0]), int(logical_screen[1])
        rgb = screenshot.convert("RGB")
        if rgb.size != (self.sw, self.sh):
            rgb = rgb.resize((self.sw, self.sh), Image.LANCZOS)
        self.base = rgb
        dim = ImageEnhance.Brightness(rgb).enhance(0.42)
        self._dim_bytes = GLib.Bytes.new(dim.tobytes())
        self._dim_pb = GdkPixbuf.Pixbuf.new_from_bytes(
            self._dim_bytes, GdkPixbuf.Colorspace.RGB, False, 8,
            dim.width, dim.height, dim.width * 3,
        )
        self._bright_key: Optional[Tuple[int, int, int, int]] = None
        self._bright_pb: Optional[GdkPixbuf.Pixbuf] = None

        self.x0 = self.y0 = self.x1 = self.y1 = 0
        self._dragging = False
        self._done = False
        self.result: Optional[Rect] = None

        self.win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        self.win.set_decorated(False)
        self.win.set_default_size(self.sw, self.sh)
        self.win.set_keep_above(True)
        self.win.set_skip_taskbar_hint(True)
        self.win.set_skip_pager_hint(True)
        self.win.set_accept_focus(True)
        self.win.set_focus_on_map(True)
        self.win.connect("key-press-event", self._on_key)
        self.win.connect("button-press-event", self._on_press_win)

        self.area = Gtk.DrawingArea()
        self.area.set_size_request(self.sw, self.sh)
        self.area.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON1_MOTION_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
        )
        self.area.connect("draw", self._on_draw)
        self.area.connect("button-press-event", self._on_press)
        self.area.connect("motion-notify-event", self._on_motion)
        self.area.connect("button-release-event", self._on_release)
        self.win.add(self.area)

        self._fd_hint = Pango.FontDescription()
        self._fd_hint.set_family(UI_FONT_FAMILY)
        self._fd_hint.set_size(12 * Pango.SCALE)
        self._fd_hint.set_weight(Pango.Weight.BOLD)
        self._fd_size = Pango.FontDescription()
        self._fd_size.set_family(UI_FONT_FAMILY)
        self._fd_size.set_size(11 * Pango.SCALE)
        self._fd_size.set_weight(Pango.Weight.BOLD)

        self.win.move(0, 0)
        self.win.show_all()
        self.win.fullscreen()
        self.win.present()
        self._cursor = None
        try:
            self._cursor = Gdk.Cursor.new_from_name(Gdk.Display.get_default(), "crosshair")
            gw = self.win.get_window()
            if gw is not None and self._cursor is not None:
                gw.set_cursor(self._cursor)
        except Exception:
            pass
        GLib.timeout_add(120, self._focus)

    # ---- 焦点 / 取消

    def _focus(self) -> bool:
        if self._done:
            return False
        try:
            self.win.present()
            gw = self.win.get_window()
            if gw is not None:
                gw.focus(Gdk.CURRENT_TIME)
        except Exception:
            pass
        return False

    def _on_key(self, _widget: Gtk.Widget, event: Gdk.EventKey) -> bool:
        if event.keyval == Gdk.KEY_Escape:
            self._finish(None)
            return True
        return False

    def _on_press_win(self, _widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.button == 3:
            self._finish(None)
            return True
        return False

    # ---- 鼠标

    def _clamp(self, x: float, y: float) -> Tuple[int, int]:
        return (
            min(max(0, int(x)), max(0, self.sw - 1)),
            min(max(0, int(y)), max(0, self.sh - 1)),
        )

    def _current_box(self) -> Tuple[int, int, int, int]:
        xa, xb = sorted((self.x0, self.x1))
        ya, yb = sorted((self.y0, self.y1))
        xa = max(0, min(xa, self.sw))
        xb = max(0, min(xb, self.sw))
        ya = max(0, min(ya, self.sh))
        yb = max(0, min(yb, self.sh))
        return xa, ya, xb, yb

    def _on_press(self, _widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.button == 3:
            self._finish(None)
            return True
        if event.button != 1:
            return False
        self._dragging = True
        self.x0, self.y0 = self._clamp(event.x, event.y)
        self.x1, self.y1 = self.x0, self.y0
        self.area.queue_draw()
        return True

    def _on_motion(self, _widget: Gtk.Widget, event: Gdk.EventMotion) -> bool:
        if not self._dragging:
            return False
        self.x1, self.y1 = self._clamp(event.x, event.y)
        self.area.queue_draw()
        return True

    def _on_release(self, _widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if not self._dragging or event.button != 1:
            return False
        self._dragging = False
        self.x1, self.y1 = self._clamp(event.x, event.y)
        xa, ya, xb, yb = self._current_box()
        w, h = xb - xa, yb - ya
        if w >= self.MIN_W and h >= self.MIN_H:
            self._finish(Rect(xa, ya, w, h))
        else:
            self._finish(None)
        return True

    def _finish(self, result: Optional[Rect]) -> None:
        if self._done:
            return
        self._done = True
        self.result = result
        try:
            self.win.destroy()
        except Exception:
            pass
        callback, self.on_done = self.on_done, None
        if callback is not None:
            GLib.idle_add(callback, result)

    def abort(self) -> None:
        """关闭应用时静默终止框选（不触发回调）。"""
        if self._done:
            return
        self._done = True
        self.on_done = None
        try:
            self.win.destroy()
        except Exception:
            pass

    # ---- 绘制

    def _draw_text_pill(
        self,
        cr: cairo.Context,
        text: str,
        cx: float,
        top: float,
        fd: Pango.FontDescription,
        bg: Tuple[float, float, float, float],
        border: Tuple[float, float, float, float],
        fg: Tuple[float, float, float, float],
        pad_x: int = 16,
        pad_y: int = 8,
    ) -> Tuple[float, float, float, float]:
        layout = PangoCairo.create_layout(cr)
        layout.set_font_description(fd)
        layout.set_text(text, -1)
        tw, th = layout.get_pixel_size()
        w = tw + pad_x * 2
        h = th + pad_y * 2
        x = cx - w / 2.0
        y = top
        rounded_path(cr, x, y, w, h, min(14.0, h / 2.0))
        cr.set_source_rgba(*bg)
        cr.fill_preserve()
        cr.set_source_rgba(*border)
        cr.set_line_width(1.0)
        cr.stroke()
        cr.set_source_rgba(*fg)
        cr.move_to(round(x + pad_x), round(y + pad_y))
        PangoCairo.show_layout(cr, layout)
        return x, y, w, h

    def _on_draw(self, _widget: Gtk.Widget, cr: cairo.Context) -> bool:
        # 背景：压暗的整屏截图
        cr.set_source_rgb(0, 0, 0)
        cr.paint()
        Gdk.cairo_set_source_pixbuf(cr, self._dim_pb, 0, 0)
        cr.paint()

        xa, ya, xb, yb = self._current_box()
        w, h = xb - xa, yb - ya

        if self._dragging and w >= 2 and h >= 2:
            key = (xa, ya, xb, yb)
            if key != self._bright_key:
                self._bright_key = key
                crop = self.base.crop(key)
                self._bright_pb = pil_to_pixbuf(crop)
            if self._bright_pb is not None:
                Gdk.cairo_set_source_pixbuf(cr, self._bright_pb, xa, ya)
                cr.rectangle(xa, ya, w, h)
                cr.fill()

            # 绿色选区边框
            cr.set_source_rgba(34 / 255, 197 / 255, 94 / 255, 1.0)
            cr.set_line_width(3.0)
            cr.rectangle(xa + 1.5, ya + 1.5, max(0, w - 3), max(0, h - 3))
            cr.stroke()

            # 尺寸标签：优先显示在上方，放不下则放到下方
            label = f"{w} × {h}"
            layout = PangoCairo.create_layout(cr)
            layout.set_font_description(self._fd_size)
            layout.set_text(label, -1)
            tw, th = layout.get_pixel_size()
            bw, bh = tw + 18, th + 8
            bx = min(max(4.0, float(xa)), max(4.0, self.sw - bw - 4.0))
            by = ya - bh - 6.0
            if by < 4:
                by = min(float(self.sh - bh - 4), yb + 6.0)
            rounded_path(cr, bx, by, bw, bh, 7.0)
            cr.set_source_rgba(11 / 255, 15 / 255, 20 / 255, 0.90)
            cr.fill_preserve()
            cr.set_source_rgba(34 / 255, 197 / 255, 94 / 255, 0.9)
            cr.set_line_width(1.0)
            cr.stroke()
            cr.set_source_rgba(0.93, 0.96, 0.98, 1.0)
            cr.move_to(round(bx + 9), round(by + 4))
            PangoCairo.show_layout(cr, layout)

        # 顶部提示
        self._draw_text_pill(
            cr,
            "拖动鼠标框选字幕区域   ·   ESC 或右键取消",
            self.sw / 2.0,
            22.0,
            self._fd_hint,
            (11 / 255, 15 / 255, 20 / 255, 0.88),
            (59 / 255, 130 / 255, 246 / 255, 0.80),
            (0.97, 0.98, 0.99, 0.97),
            pad_x=20,
            pad_y=10,
        )
        return True


# ---------------------------------------------------------------- 主界面


class App:
    def __init__(self, args: Any = None) -> None:
        GLib.set_prgname("live-sub-translator")
        GLib.set_application_name(APP_TITLE)
        try:
            Gdk.set_program_class("live-sub-translator")  # 与桌面入口的 StartupWMClass 对应
        except Exception:
            pass

        self.cfg = load_config()
        self.ui_q: "queue.Queue[Tuple[str, Dict[str, Any]]]" = queue.Queue()
        self._running = False
        self._selecting = False
        self._alive = True
        self._selector: Optional[RegionSelector] = None
        self._run_id = -1
        self._latest_seq = -1
        self._loading = True

        # 命令行参数覆盖本次会话配置（不写入配置文件，--region 除外）
        if args is not None:
            if getattr(args, "source", None):
                self.cfg["source"] = args.source
            if getattr(args, "target", None):
                self.cfg["target"] = args.target
            if getattr(args, "engine", None):
                self.cfg["engine"] = args.engine
            if getattr(args, "backend", None):
                self.cfg["backend"] = args.backend
            if getattr(args, "interval", None):
                self.cfg["interval"] = args.interval
            if getattr(args, "font_size", None):
                self.cfg["font_size"] = args.font_size
            if getattr(args, "region", None):
                self.cfg["region"] = args.region
                self.cfg["overlay_pos"] = None

        self.cfg = sanitize_config(self.cfg)
        self.region: Optional[Rect] = Rect.from_dict(self.cfg.get("region"))
        self._runtime: Dict[str, Any] = {}

        self._install_css()
        self._build_ui()
        self._apply_cfg_to_widgets()
        self._loading = False
        self._update_runtime()
        self._refresh_region_label()
        self._update_buttons()

        self.overlay = Overlay(get_opts=self._get_runtime, on_move=self._on_overlay_move)
        self.pipeline = Pipeline(self._get_runtime, self._emit, cache_file=cache_path())

        self.win.show_all()
        GLib.idle_add(self._place_initial)
        GLib.timeout_add(30, self._poll)

        if args is not None and getattr(args, "region", None):
            GLib.timeout_add(400, self._autostart)

    # ------------------------------------------------------------ 外观

    def _install_css(self) -> None:
        provider = Gtk.CssProvider()
        try:
            provider.load_from_data(CSS.encode("utf-8"))
        except Exception:
            traceback.print_exc()
        self._css_provider = provider
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1
        )

    def _set_window_icon(self) -> None:
        icon = Path(__file__).resolve().parent.parent / "assets" / "icon.png"
        try:
            self.win.set_icon_from_file(str(icon))
        except Exception:
            pass

    def _build_ui(self) -> None:
        self.win = Gtk.Window(title=APP_TITLE)
        self.win.set_decorated(False)
        self.win.set_app_paintable(True)
        self.win.set_resizable(False)
        self.win.set_skip_taskbar_hint(False)
        self.win.set_skip_pager_hint(False)
        visual = self.win.get_screen().get_rgba_visual()
        if visual is not None:
            self.win.set_visual(visual)
        self.win.connect("draw", self._on_window_draw)
        self.win.connect("size-allocate", self._on_window_allocate)
        self.win.connect("delete-event", self._on_delete_event)
        self._set_window_icon()

        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        root_box.set_size_request(MAIN_WIDTH, -1)
        root_box.set_margin_start(24)
        root_box.set_margin_end(24)
        root_box.set_margin_top(16)
        root_box.set_margin_bottom(18)
        self.win.add(root_box)

        # ---- 标题栏（可拖动）
        header_ev = Gtk.EventBox()
        header_ev.set_visible_window(False)
        header_ev.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        header_ev.connect("button-press-event", self._on_header_press)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = Gtk.Label(label=APP_TITLE)
        title.get_style_context().add_class("title")
        title.set_xalign(0.0)
        ver = Gtk.Label(label=f"v{__version__}")
        ver.get_style_context().add_class("version")
        ver.set_valign(Gtk.Align.END)
        ver.set_margin_bottom(3)
        title_row.pack_start(title, False, False, 0)
        title_row.pack_start(ver, False, False, 0)
        subtitle = Gtk.Label(label="框选屏幕任意区域 · 实时识别其中的字幕 · 免费翻译成你的语言")
        subtitle.get_style_context().add_class("subtitle")
        subtitle.set_xalign(0.0)
        left.pack_start(title_row, False, False, 0)
        left.pack_start(subtitle, False, False, 0)
        header.pack_start(left, True, True, 0)

        btn_min = Gtk.Button(label="—")
        btn_min.get_style_context().add_class("icon")
        btn_min.set_tooltip_text("最小化")
        btn_min.set_valign(Gtk.Align.START)
        btn_min.connect("clicked", lambda *_: self.win.iconify())
        btn_close = Gtk.Button(label="×")
        ctx_close = btn_close.get_style_context()
        ctx_close.add_class("icon")
        ctx_close.add_class("close")
        btn_close.set_tooltip_text("退出")
        btn_close.set_valign(Gtk.Align.START)
        btn_close.connect("clicked", lambda *_: self.on_close())
        header.pack_end(btn_close, False, False, 0)
        header.pack_end(btn_min, False, False, 0)
        self.btn_min = btn_min
        self.btn_close = btn_close
        header_ev.add(header)
        root_box.pack_start(header_ev, False, False, 0)

        # ---- 字幕区域磁贴
        region_tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        rctx = region_tile.get_style_context()
        rctx.add_class("tile")
        rctx.add_class("region")
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        rtitle = Gtk.Label(label="字幕区域")
        rtitle.get_style_context().add_class("tile-title")
        rtitle.set_xalign(0.0)
        self.lbl_region = Gtk.Label(label="尚未选择")
        self.lbl_region.get_style_context().add_class("tile-value")
        self.lbl_region.set_xalign(1.0)
        top.pack_start(rtitle, False, False, 0)
        top.pack_end(self.lbl_region, False, False, 0)
        region_tile.pack_start(top, False, False, 0)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.btn_region = Gtk.Button(label="框选字幕区域")
        self.btn_region.get_style_context().add_class("primary")
        self.btn_region.set_tooltip_text("在屏幕上拖出字幕所在位置，松开鼠标即自动开始翻译")
        self.btn_region.connect("clicked", lambda *_: self.select_region())
        row.pack_start(self.btn_region, False, False, 0)
        rhint = Gtk.Label(label="在屏幕上拖出字幕所在位置，松开鼠标即自动开始")
        rhint.get_style_context().add_class("hint")
        rhint.set_xalign(0.0)
        rhint.set_hexpand(True)
        rhint.set_ellipsize(Pango.EllipsizeMode.END)
        row.pack_start(rhint, True, True, 0)
        region_tile.pack_start(row, False, False, 0)
        root_box.pack_start(region_tile, False, False, 0)

        # ---- 设置磁贴网格
        grid = Gtk.Grid()
        grid.set_column_spacing(10)
        grid.set_row_spacing(10)
        grid.set_column_homogeneous(True)

        tile, self.box_source = self._combo_tile("原文语言", [LANGUAGES[c] for c in SOURCE_CHOICES])
        grid.attach(tile, 0, 0, 1, 1)
        tile, self.box_target = self._combo_tile("目标语言", [LANGUAGES[c] for c in TARGET_CHOICES])
        grid.attach(tile, 1, 0, 1, 1)
        tile, self.box_engine = self._combo_tile("翻译服务", [label for _, label in ENGINE_CHOICES])
        grid.attach(tile, 2, 0, 1, 1)

        tile, self.box_backend = self._combo_tile("截图方式", [label for _, label in BACKEND_CHOICES])
        grid.attach(tile, 0, 1, 1, 1)

        tile, self.step_interval = self._stepper_tile(
            "扫描间隔", 0.10, 3.00, 0.05, 0.25, lambda v: f"{v:.2f} 秒",
            "两次截图之间的间隔；越小越灵敏，推荐 0.20–0.40 秒",
        )
        grid.attach(tile, 1, 1, 1, 1)
        tile, self.step_font = self._stepper_tile(
            "叠加层字号", 10, 48, 1, 22, lambda v: f"{int(round(v))} 磅",
            "悬浮字幕译文的字号（10–48 磅），推荐 18–28",
        )
        grid.attach(tile, 2, 1, 1, 1)

        # 叠加层开关磁贴（占满一行）
        toggles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        toggles.get_style_context().add_class("tile")
        ttitle = Gtk.Label(label="叠加层")
        ttitle.get_style_context().add_class("tile-title")
        ttitle.set_xalign(0.0)
        toggles.pack_start(ttitle, False, False, 0)
        trow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=28)
        self.sw_source = Gtk.Switch()
        self.sw_source.set_valign(Gtk.Align.CENTER)
        self.sw_source.set_tooltip_text("在悬浮字幕中同时显示识别出的原文")
        lbl_sw1 = Gtk.Label(label="显示原文")
        lbl_sw1.get_style_context().add_class("tile-value")
        self.sw_top = Gtk.Switch()
        self.sw_top.set_valign(Gtk.Align.CENTER)
        self.sw_top.set_tooltip_text("让悬浮字幕始终显示在其他窗口之上")
        lbl_sw2 = Gtk.Label(label="始终置顶")
        lbl_sw2.get_style_context().add_class("tile-value")
        for pair in ((self.sw_source, lbl_sw1), (self.sw_top, lbl_sw2)):
            item = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
            item.pack_start(pair[0], False, False, 0)
            item.pack_start(pair[1], False, False, 0)
            trow.pack_start(item, False, False, 0)
        tip = Gtk.Label(label="悬浮字幕可按住拖动，位置会自动记住")
        tip.get_style_context().add_class("hint")
        tip.set_halign(Gtk.Align.END)
        tip.set_hexpand(True)
        trow.pack_end(tip, False, False, 0)
        toggles.pack_start(trow, False, False, 2)
        grid.attach(toggles, 0, 2, 3, 1)
        root_box.pack_start(grid, False, False, 0)

        # ---- 操作按钮
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.btn_start = Gtk.Button(label="开始翻译")
        for cls in ("primary", "big"):
            self.btn_start.get_style_context().add_class(cls)
        self.btn_start.set_tooltip_text("开始识别并翻译字幕")
        self.btn_start.connect("clicked", lambda *_: self.start())
        self.btn_stop = Gtk.Button(label="停止")
        for cls in ("ghost", "big"):
            self.btn_stop.get_style_context().add_class(cls)
        self.btn_stop.set_tooltip_text("停止翻译并隐藏悬浮字幕")
        self.btn_stop.connect("clicked", lambda *_: self.stop())
        actions.pack_start(self.btn_start, False, False, 0)
        actions.pack_start(self.btn_stop, False, False, 0)
        root_box.pack_start(actions, False, False, 0)

        # ---- 状态磁贴
        status = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        status.get_style_context().add_class("tile")
        srow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_dot = Gtk.Label(label="●")
        self.lbl_dot.get_style_context().add_class("status-text")
        self.lbl_state = Gtk.Label(label="就绪")
        self.lbl_state.get_style_context().add_class("status-text")
        self.lbl_state.set_xalign(0.0)
        self.lbl_state.set_hexpand(True)
        self.lbl_state.set_ellipsize(Pango.EllipsizeMode.END)
        srow.pack_start(self.lbl_dot, False, False, 0)
        srow.pack_start(self.lbl_state, True, True, 0)
        status.pack_start(srow, False, False, 0)

        self.lbl_ocr = Gtk.Label(label="识别：—")
        self.lbl_ocr.get_style_context().add_class("line")
        self.lbl_ocr.set_xalign(0.0)
        self.lbl_ocr.set_hexpand(True)
        self.lbl_ocr.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_ocr.set_max_width_chars(55)
        status.pack_start(self.lbl_ocr, False, False, 0)

        self.lbl_dst = Gtk.Label(label="译文：—")
        self.lbl_dst.get_style_context().add_class("line")
        self.lbl_dst.set_xalign(0.0)
        self.lbl_dst.set_hexpand(True)
        self.lbl_dst.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_dst.set_max_width_chars(55)
        set_label_color(self.lbl_dst, "#a7c7ff")
        status.pack_start(self.lbl_dst, False, False, 0)
        root_box.pack_start(status, False, False, 0)

        footer = Gtk.Label(
            label="识别模型在本机离线运行；翻译调用 Google / MyMemory 的免费公开接口，无需 API Key，也不会上传截图。"
        )
        footer.get_style_context().add_class("footer")
        footer.set_xalign(0.0)
        footer.set_line_wrap(True)
        footer.set_max_width_chars(75)
        root_box.pack_start(footer, False, False, 0)

        self._set_state("就绪", "muted")

    def _make_tile(self, title: str) -> Gtk.Box:
        tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        tile.get_style_context().add_class("tile")
        tile.set_hexpand(True)
        lbl = Gtk.Label(label=title)
        lbl.get_style_context().add_class("tile-title")
        lbl.set_xalign(0.0)
        tile.pack_start(lbl, False, False, 0)
        return tile

    def _combo_tile(self, title: str, items: List[str]) -> Tuple[Gtk.Box, Gtk.ComboBoxText]:
        tile = self._make_tile(title)
        combo = Gtk.ComboBoxText()
        for item in items:
            combo.append_text(item)
        combo.set_hexpand(True)
        combo.connect("changed", lambda *_: self._on_option_changed())
        tile.pack_start(combo, False, False, 0)
        return tile, combo

    def _stepper_tile(
        self,
        title: str,
        minimum: float,
        maximum: float,
        step: float,
        value: float,
        fmt: Callable[[float], str],
        tooltip: str,
    ) -> Tuple[Gtk.Box, Stepper]:
        tile = self._make_tile(title)
        stepper = Stepper(minimum, maximum, step, value, fmt, self._on_option_changed)
        stepper.set_tooltip_text(tooltip)
        tile.pack_start(stepper, False, False, 0)
        return tile, stepper

    # ---- 毛玻璃底板

    def _on_window_draw(self, widget: Gtk.Widget, cr: cairo.Context) -> bool:
        alloc = widget.get_allocation()
        draw_glass(
            cr, alloc.width, alloc.height, MAIN_RADIUS,
            (10 / 255, 14 / 255, 24 / 255, 0.66),
            (1.0, 1.0, 1.0, 0.18),
        )
        return False

    def _on_window_allocate(self, _widget: Gtk.Widget, alloc: Gdk.Rectangle) -> None:
        self._blur_size = (int(alloc.width), int(alloc.height))
        GLib.idle_add(self._apply_main_blur)

    def _apply_main_blur(self) -> bool:
        if not getattr(self, "_blur_size", None):
            return False
        w, h = self._blur_size
        if w > 1 and h > 1:
            enable_blur_behind(self.win, w, h, MAIN_RADIUS)
        return False

    def _place_initial(self) -> bool:
        try:
            w, h = self.win.get_size()
            sw, sh = screen_size()
            x = max(20, (sw - w) // 2)
            y = max(20, (sh - h) // 2 - 30)
            self.win.move(x, y)
        except Exception:
            pass
        return False

    def _on_header_press(self, _widget: Gtk.Widget, event: Gdk.EventButton) -> bool:
        if event.type == Gdk.EventType.BUTTON_PRESS and event.button == 1:
            try:
                self.win.begin_move_drag(int(event.button), int(event.x_root), int(event.y_root), int(event.time))
            except Exception:
                pass
            return True
        return False

    # ------------------------------------------------------------ 设置读写

    _SOURCE_CODES = SOURCE_CHOICES
    _SOURCE_LABELS = [LANGUAGES[c] for c in SOURCE_CHOICES]
    _TARGET_CODES = TARGET_CHOICES
    _TARGET_LABELS = [LANGUAGES[c] for c in TARGET_CHOICES]
    _ENGINE_CODES = [c for c, _ in ENGINE_CHOICES]
    _ENGINE_LABELS = [label for _, label in ENGINE_CHOICES]
    _BACKEND_CODES = [c for c, _ in BACKEND_CHOICES]
    _BACKEND_LABELS = [label for _, label in BACKEND_CHOICES]

    def _apply_cfg_to_widgets(self) -> None:
        self.box_source.set_active(self._SOURCE_CODES.index(self.cfg["source"]))
        self.box_target.set_active(self._TARGET_CODES.index(self.cfg["target"]))
        self.box_engine.set_active(self._ENGINE_CODES.index(self.cfg["engine"]))
        self.box_backend.set_active(self._BACKEND_CODES.index(self.cfg["backend"]))
        self.step_interval.set_value(float(self.cfg["interval"]))
        self.step_font.set_value(float(self.cfg["font_size"]))
        self.sw_source.set_active(bool(self.cfg["show_source"]))
        self.sw_top.set_active(bool(self.cfg["overlay_topmost"]))
        self.sw_source.connect("notify::active", lambda *_: self._on_option_changed())
        self.sw_top.connect("notify::active", lambda *_: self._on_option_changed())

    def _code_of(self, combo: Gtk.ComboBoxText, codes: List[str]) -> str:
        idx = combo.get_active()
        if 0 <= idx < len(codes):
            return codes[idx]
        return codes[0]

    def _on_option_changed(self) -> None:
        if self._loading:
            return
        self._update_runtime()
        self._save_cfg()
        if hasattr(self, "overlay"):
            self.overlay.refresh()

    def _on_overlay_move(self, x: int, y: int) -> None:
        x, y = int(x), int(y)
        r = self.region
        if r is not None and self.overlay.overlaps(r, x, y):
            # 不允许叠加层停在被识别的字幕区里，否则会把自己的文字也识别进去
            sw, sh = self._runtime["screen"]
            width, height = self.overlay.size
            candidates = [(r.x, r.bottom + 10), (r.x, r.y - height - 10)]
            old = self.cfg.get("overlay_pos")
            placed: Optional[Tuple[int, int]] = None
            for cx, cy in candidates:
                cx, cy = clamp_pos(cx, cy, width, height, int(sw), int(sh))
                if not self.overlay.overlaps(r, cx, cy):
                    placed = (cx, cy)
                    break
            if placed is None:
                if not old:
                    return
                placed = (int(old[0]), int(old[1]))
            x, y = placed
            self.overlay.move_to(x, y)
        self.cfg["overlay_pos"] = [x, y]
        new_runtime = dict(self._runtime)
        new_runtime["overlay_pos"] = (x, y)
        self._runtime = new_runtime
        save_config(self.cfg)

    def _get_runtime(self) -> Dict[str, Any]:
        return self._runtime

    def _update_runtime(self) -> None:
        """把界面上的选择整理成后台线程可安全读取的普通字典快照。"""
        pos = self.cfg.get("overlay_pos")
        sw, sh = screen_size()
        self._runtime = {
            "region": self.region,
            "screen": (sw, sh),
            "source": self._code_of(self.box_source, self._SOURCE_CODES),
            "target": self._code_of(self.box_target, self._TARGET_CODES),
            "engine": self._code_of(self.box_engine, self._ENGINE_CODES),
            "backend": self._code_of(self.box_backend, self._BACKEND_CODES),
            "interval": float(self.step_interval.value),
            "font_size": int(round(self.step_font.value)),
            "show_source": bool(self.sw_source.get_active()),
            "overlay_topmost": bool(self.sw_top.get_active()),
            "overlay_pos": (int(pos[0]), int(pos[1])) if isinstance(pos, (list, tuple)) and len(pos) == 2 else None,
        }

    def _save_cfg(self) -> None:
        r = self._runtime
        if not r:
            return
        self.cfg.update(
            {
                "region": self.region.to_dict() if self.region else None,
                "source": r["source"],
                "target": r["target"],
                "engine": r["engine"],
                "backend": r["backend"],
                "interval": r["interval"],
                "font_size": r["font_size"],
                "show_source": r["show_source"],
                "overlay_topmost": r["overlay_topmost"],
            }
        )
        save_config(self.cfg)

    # ------------------------------------------------------------ 状态显示

    def _set_state(self, text: str, kind: str = "muted") -> None:
        color = STATE_COLORS.get(kind, STATE_COLORS["muted"])
        self.lbl_state.set_text(text)
        self.lbl_state.set_tooltip_text(text)
        set_label_color(self.lbl_state, color)
        set_label_color(self.lbl_dot, color)

    def _refresh_region_label(self) -> None:
        if self.region is None:
            self.lbl_region.set_text("尚未选择")
            set_label_color(self.lbl_region, "#94a3b8")
        else:
            self.lbl_region.set_text(str(self.region))
            set_label_color(self.lbl_region, "#e8eef6")

    def _update_buttons(self) -> None:
        self.btn_start.set_sensitive(not self._running)
        self.btn_stop.set_sensitive(self._running)

    def _set_status_text(self, ocr_text: Optional[str] = None, dst_text: Optional[str] = None) -> None:
        if ocr_text is not None:
            full = "识别：" + (ocr_text or "—")
            self.lbl_ocr.set_text(full)
            self.lbl_ocr.set_tooltip_text(full)
        if dst_text is not None:
            full = "译文：" + (dst_text or "—")
            self.lbl_dst.set_text(full)
            self.lbl_dst.set_tooltip_text(full)

    # ------------------------------------------------------------ 开始 / 停止

    def _autostart(self) -> bool:
        self.start()
        return False

    def start(self) -> None:
        if self._selecting or self._running or not self._alive:
            return
        if self.region is None:
            self.select_region()
            return
        self._update_runtime()
        self._save_cfg()
        self._running = True
        self.pipeline.start()
        self._run_id = self.pipeline.run_id
        self._latest_seq = -1
        self._update_buttons()
        self._set_state("运行中 · 正在加载识别模型并等待字幕…", "warn")
        self._set_status_text("—", "—")
        self.overlay.show_pending("")

    def stop(self, quiet: bool = False) -> None:
        if not self._running:
            return
        self._running = False
        self._run_id = -1
        self._latest_seq = -1
        self.pipeline.stop()
        self.overlay.hide()
        self._update_buttons()
        if not quiet:
            self._set_state("已停止", "muted")
            self._set_status_text("—", "—")

    # ------------------------------------------------------------ 框选区域

    def select_region(self) -> None:
        if self._selecting:
            return
        self._selecting = True
        was_running = self._running
        if was_running:
            self.stop(quiet=True)
        self.overlay.hide()
        self._update_runtime()
        self._set_state("正在截取屏幕…", "accent")
        self.win.hide()
        GLib.timeout_add(220, self._delayed_selector, was_running)

    def _delayed_selector(self, was_running: bool) -> bool:
        if not self._alive or not self._selecting:
            return False
        self._open_selector(was_running)
        return False

    def _open_selector(self, was_running: bool) -> None:
        if not self._alive or not self._selecting:
            return
        try:
            shot = make_capture(self._runtime["backend"]).grab_full()
        except Exception as exc:  # noqa: BLE001
            self._selecting = False
            self._restore_main()
            self._set_state(f"截图失败：{shorten(str(exc), 56)}", "err")
            if was_running:
                self.start()
            return
        self._selector = RegionSelector(
            shot, self._runtime["screen"], lambda rect: self._on_region_done(rect, was_running)
        )

    def _restore_main(self) -> None:
        try:
            self.win.show_all()
            self.win.present()
        except Exception:
            pass

    def _on_region_done(self, rect: Optional[Rect], was_running: bool) -> None:
        self._selector = None
        self._selecting = False
        self._restore_main()
        if rect is None:
            self._set_state("已取消框选", "muted")
            if was_running:
                self.start()
            return
        sw, sh = self._runtime["screen"]
        clamped = rect.clamp(sw, sh)
        if clamped is None:
            self._set_state("框选区域无效", "err")
            return
        self.region = clamped
        self.cfg["overlay_pos"] = None  # 新区域：叠加层重新贴到字幕区下方
        self._update_runtime()
        self._save_cfg()
        self._refresh_region_label()
        self.start()

    # ------------------------------------------------------------ 事件循环

    def _emit(self, kind: str, data: Dict[str, Any]) -> None:
        # 由后台线程调用：只往队列里投递普通字典，不触碰任何 GTK 对象
        self.ui_q.put((kind, data))

    def _poll(self) -> bool:
        if not self._alive:
            return False
        try:
            while True:
                kind, data = self.ui_q.get_nowait()
                try:
                    self._handle(kind, data)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
        except queue.Empty:
            pass
        return True

    def _handle(self, kind: str, data: Dict[str, Any]) -> None:
        if not self._running or data.get("run") != self._run_id:
            return  # 上一次运行遗留的事件，忽略
        if kind == "ocr_ready":
            self._set_state("运行中 · 等待字幕", "ok")
        elif kind == "text":
            seq = int(data["seq"])
            text = str(data["text"])
            if seq > self._latest_seq:
                self._latest_seq = seq
                self.overlay.show_pending(text)
            self._set_status_text(shorten(text, 92), "翻译中…")
            self._set_state("运行中 · 正在翻译…", "ok")
        elif kind == "result":
            seq = int(data["seq"])
            src = str(data["src"])
            dst = str(data["dst"])
            detected = str(data.get("detected") or "")
            engine = str(data.get("engine") or "")
            source = str(data.get("source") or "")
            notes = []
            if engine:
                notes.append({"google": "Google", "mymemory": "MyMemory"}.get(engine, engine))
            if detected and source == "auto":
                notes.append("检测到" + language_name(detected))
            note = f"　（{' · '.join(notes)}）" if notes else ""
            self._set_status_text(shorten(src, 92), shorten(dst, 112) + note)
            if seq != self._latest_seq:
                return
            target = self._runtime["target"]
            same = normalize_for_compare(dst) == normalize_for_compare(src)
            detected_base = detected.split("-")[0].split("_")[0].lower()
            target_base = target.split("-")[0].lower()
            if same and detected_base and detected_base == target_base:
                self.overlay.hide()
                self._set_state("运行中 · 原文已是目标语言", "ok")
            else:
                self.overlay.show_result(src, dst)
                self._set_state("运行中", "ok")
        elif kind == "clear":
            seq = int(data["seq"])
            if seq > self._latest_seq:
                self._latest_seq = seq
            self.overlay.hide()
            self._set_status_text("—", "—")
            self._set_state("运行中 · 等待字幕", "ok")
        elif kind == "error":
            where = str(data.get("where") or "")
            message = str(data.get("message") or "")
            prefix = {"capture": "截图失败", "ocr": "识别出错", "translate": "翻译失败"}.get(where, "出错")
            self._set_state(f"{prefix}：{shorten(message, 44)}", "err")
            if where == "translate" and data.get("seq") == self._latest_seq:
                self.overlay.show_error(self.overlay.current_src(), "翻译失败，请检查网络后重试")
                self._set_status_text(dst_text="翻译失败，请检查网络")

    # ------------------------------------------------------------ 退出

    def _on_delete_event(self, *_args: Any) -> bool:
        self.on_close()
        return True

    def on_close(self) -> None:
        if not self._alive:
            return
        self._alive = False
        self._selecting = False
        if self._selector is not None:
            self._selector.abort()
            self._selector = None
        try:
            if self._running:
                self.stop(quiet=True)
            self.pipeline.save_cache()
            self._save_cfg()
        except Exception:
            traceback.print_exc()
        try:
            self.overlay.destroy()
        except Exception:
            pass
        try:
            self.win.destroy()
        except Exception:
            pass
        try:
            Gtk.main_quit()
        except Exception:
            pass
