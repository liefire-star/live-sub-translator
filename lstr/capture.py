"""屏幕截图后端。

Linux 桌面（尤其是 Wayland）不允许普通程序直接读取屏幕，因此这里按桌面环境选择可用方式：

- ``portal``   : XDG Desktop Portal 的 Screenshot 接口（KDE / GNOME 等 Wayland 桌面通用），
                 系统会把截图存到「图片」目录，程序读取后立即删除自己生成的那张临时截图。
- ``spectacle``: 调用 KDE 自带的 Spectacle 截全屏再裁剪（KDE 下最稳，稍慢）。
- ``x11``      : X11 会话下用 Pillow 的 ImageGrab 直接抓屏。

所有后端对外的接口一致：``grab_full()`` 返回整屏 PIL.Image(RGB)，
``grab_region(rect, logical_screen)`` 返回裁剪后的区域。
"""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import tempfile
import time
import urllib.parse
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional, Sequence, Set, Tuple

from PIL import Image, ImageGrab

# Portal 截图会先落到「图片」目录再由本程序删除；登记未删除的文件，
# 这样即使程序在截图刚完成时退出（后台线程来不及收尾），退出阶段也会清掉。
_PENDING_SHOTS: Set[Path] = set()


def _cleanup_pending_shots() -> None:
    for path in list(_PENDING_SHOTS):
        try:
            path.unlink()
        except OSError:
            pass
        _PENDING_SHOTS.discard(path)


atexit.register(_cleanup_pending_shots)


class CaptureError(RuntimeError):
    """截图失败（权限、超时、后端不可用等）。"""


@dataclass(frozen=True)
class Rect:
    """屏幕上的矩形区域（逻辑像素，坐标原点为屏幕左上角）。"""

    x: int
    y: int
    w: int
    h: int

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Optional[dict]) -> Optional["Rect"]:
        if not isinstance(data, dict):
            return None
        try:
            rect = cls(int(data["x"]), int(data["y"]), int(data["w"]), int(data["h"]))
        except (KeyError, TypeError, ValueError):
            return None
        if rect.w < 8 or rect.h < 8:
            return None
        return rect

    def clamp(self, screen_w: int, screen_h: int) -> Optional["Rect"]:
        x0, y0 = max(0, self.x), max(0, self.y)
        x1, y1 = min(screen_w, self.right), min(screen_h, self.bottom)
        if x1 - x0 < 8 or y1 - y0 < 8:
            return None
        return Rect(x0, y0, x1 - x0, y1 - y0)

    def __str__(self) -> str:
        return f"x={self.x}, y={self.y}, 宽 {self.w} × 高 {self.h}"


def _crop_for_rect(img: Image.Image, rect: Rect, logical_screen: Tuple[int, int]) -> Image.Image:
    """把逻辑坐标区域映射到截图像素后裁剪（兼容 125%/150% 缩放）。"""
    sw, sh = logical_screen
    if sw <= 0 or sh <= 0:
        raise CaptureError("屏幕尺寸无效")
    sx, sy = img.width / sw, img.height / sh
    if abs(sx - 1.0) < 1e-6 and abs(sy - 1.0) < 1e-6:
        box = (rect.x, rect.y, rect.right, rect.bottom)
    elif abs(sx - sy) <= 0.02 * max(sx, sy):
        # 整屏截图（含缩放），按比例映射
        box = (
            round(rect.x * sx),
            round(rect.y * sy),
            round(rect.right * sx),
            round(rect.bottom * sy),
        )
    else:
        # 长宽比不一致：可能是只截到了某一块屏幕，按原始像素裁剪
        box = (rect.x, rect.y, rect.right, rect.bottom)
    x0, y0 = max(0, box[0]), max(0, box[1])
    x1, y1 = min(img.width, box[2]), min(img.height, box[3])
    if x1 - x0 < 2 or y1 - y0 < 2:
        raise CaptureError(
            f"截图像素 {img.width}×{img.height} 与屏幕坐标不匹配，"
            "请把「截图方式」改为 Spectacle 或 Portal 后重试"
        )
    return img.crop((x0, y0, x1, y1))


class BaseCapture:
    name = "base"

    def grab_full(self) -> Image.Image:
        raise NotImplementedError

    def grab_region(self, rect: Rect, logical_screen: Tuple[int, int]) -> Image.Image:
        img = self.grab_full()
        return _crop_for_rect(img, rect, logical_screen)

    def close(self) -> None:
        pass


class PortalCapture(BaseCapture):
    """通过 org.freedesktop.portal.Screenshot 截取整屏。"""

    name = "portal"

    def __init__(self, timeout: float = 10.0):
        self.timeout = timeout
        self._conn = None
        self._seq = 0
        self._addr = None

    def _reset(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def close(self) -> None:
        self._reset()

    def _ensure_conn(self):
        if self._conn is None:
            from jeepney import DBusAddress
            from jeepney.io.blocking import open_dbus_connection

            self._conn = open_dbus_connection(bus="SESSION")
            self._addr = DBusAddress(
                "/org/freedesktop/portal/desktop",
                bus_name="org.freedesktop.portal.Desktop",
                interface="org.freedesktop.portal.Screenshot",
            )
        return self._conn

    def grab_full(self) -> Image.Image:
        try:
            return self._screenshot()
        except CaptureError:
            self._reset()
            raise
        except Exception as exc:  # DBus / 解析等意外错误统一转换为 CaptureError
            self._reset()
            raise CaptureError(f"Portal 截图失败：{exc}") from exc

    def _screenshot(self) -> Image.Image:
        from jeepney import MessageType, new_method_call
        from jeepney.low_level import HeaderFields

        conn = self._ensure_conn()
        self._seq += 1
        token = f"lst{os.getpid()}x{self._seq}"
        opts = {
            "handle_token": ("s", token),
            "interactive": ("b", False),
            "modal": ("b", False),
        }
        msg = new_method_call(self._addr, "Screenshot", "sa{sv}", ("", opts))
        reply = conn.send_and_get_reply(msg, timeout=self.timeout)
        if reply.header.message_type == MessageType.error:
            detail = reply.body[0] if reply.body else "unknown"
            raise CaptureError(f"Portal 拒绝了截图请求：{detail}")
        request_path = reply.body[0]

        deadline = time.monotonic() + self.timeout
        response = None
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CaptureError("Portal 截图超时")
            try:
                incoming = conn.receive(timeout=remaining)
            except TimeoutError as exc:
                raise CaptureError("Portal 截图超时") from exc
            if (
                incoming.header.message_type == MessageType.signal
                and incoming.header.fields.get(HeaderFields.path) == request_path
                and incoming.header.fields.get(HeaderFields.member) == "Response"
            ):
                response = incoming
                break

        code, results = response.body[0], response.body[1]
        if code != 0:
            raise CaptureError(f"Portal 截图被取消或拒绝 (code={code})")
        uri = results.get("uri") if isinstance(results, dict) else None
        if isinstance(uri, tuple):  # jeepney 把 variant 解析成 (签名, 值)
            uri = uri[1]
        if not uri:
            raise CaptureError("Portal 没有返回截图文件")

        path = Path(urllib.parse.unquote(urllib.parse.urlparse(uri).path))
        _PENDING_SHOTS.add(path)
        try:
            with Image.open(path) as im:
                im.load()
                img = im.convert("RGB")
        finally:
            try:
                path.unlink()  # 这是本次请求生成的临时截图，用完即删
            except OSError:
                pass
            _PENDING_SHOTS.discard(path)
        return img


class SpectacleCapture(BaseCapture):
    """调用 KDE Spectacle 后台截图到临时文件再读取。"""

    name = "spectacle"

    def __init__(self, timeout: float = 8.0):
        self.timeout = timeout

    def grab_full(self) -> Image.Image:
        exe = shutil.which("spectacle")
        if not exe:
            raise CaptureError("未找到 spectacle 命令（仅 KDE 桌面可用）")
        fd, tmp_path = tempfile.mkstemp(prefix="lst_shot_", suffix=".png")
        os.close(fd)
        try:
            os.unlink(tmp_path)  # 让 Spectacle 自己创建，避免空文件干扰
        except OSError:
            pass
        try:
            proc = subprocess.run(
                [exe, "-b", "-n", "-f", "-o", tmp_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=self.timeout,
            )
            if proc.returncode != 0:
                raise CaptureError(f"Spectacle 退出码 {proc.returncode}")
            if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
                raise CaptureError("Spectacle 没有生成截图文件")
            with Image.open(tmp_path) as im:
                im.load()
                return im.convert("RGB")
        except subprocess.TimeoutExpired as exc:
            raise CaptureError("Spectacle 截图超时") from exc
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


class X11Capture(BaseCapture):
    """X11 会话直接抓屏（Wayland 下通过 XWayland 只能看到 X 窗口）。"""

    name = "x11"

    def grab_full(self) -> Image.Image:
        try:
            return ImageGrab.grab().convert("RGB")
        except Exception as exc:
            raise CaptureError(f"X11 抓屏失败：{exc}") from exc


class AutoCapture(BaseCapture):
    """依次尝试 portal → spectacle → x11，哪个能用用哪个。"""

    name = "auto"

    def __init__(self):
        self._backend: Optional[BaseCapture] = None

    def _candidates(self) -> Sequence[BaseCapture]:
        items: list[BaseCapture] = []
        if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            items.append(PortalCapture())
        if shutil.which("spectacle"):
            items.append(SpectacleCapture())
        if os.environ.get("DISPLAY") and os.environ.get("XDG_SESSION_TYPE", "").lower() != "wayland":
            items.append(X11Capture())
        return items

    def grab_full(self) -> Image.Image:
        if self._backend is not None:
            try:
                return self._backend.grab_full()
            except CaptureError:
                self._backend.close()
                self._backend = None
        errors = []
        for cand in self._candidates():
            try:
                img = cand.grab_full()
            except CaptureError as exc:
                errors.append(f"{cand.name}: {exc}")
                cand.close()
                continue
            self._backend = cand
            return img
        detail = "；".join(errors) if errors else "当前桌面没有可用的截图方式"
        raise CaptureError(f"截图失败（{detail}）")

    def close(self) -> None:
        if self._backend is not None:
            self._backend.close()
            self._backend = None


_BACKENDS = {
    "auto": AutoCapture,
    "portal": PortalCapture,
    "spectacle": SpectacleCapture,
    "x11": X11Capture,
}


def make_capture(backend: str = "auto") -> BaseCapture:
    cls = _BACKENDS.get(backend or "auto", AutoCapture)
    return cls()
