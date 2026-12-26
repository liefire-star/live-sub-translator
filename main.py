#!/usr/bin/env python3
"""实时字幕翻译器 —— 程序入口。

用法示例：
    ./run.sh                                   # 打开图形界面
    ./run.sh --region 560,860,800,130          # 直接框定区域并开始翻译（x,y,宽,高）
    ./run.sh --target en --source auto         # 翻译成英语
    ./run.sh --check                           # 不开界面，自检截图/识别/翻译是否正常
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

from lstr import APP_TITLE, __version__
from lstr.translate import BACKEND_CHOICES, ENGINE_CHOICES, SOURCE_CHOICES, TARGET_CHOICES


def parse_region(text: str):
    """解析 'x,y,w,h' 形式的区域字符串。"""
    m = re.fullmatch(r"\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*", text or "")
    if not m:
        raise argparse.ArgumentTypeError("区域格式应为 x,y,宽,高，例如 560,860,800,130")
    x, y, w, h = (int(v) for v in m.groups())
    if w < 24 or h < 16:
        raise argparse.ArgumentTypeError("区域太小了（宽至少 24、高至少 16）")
    return {"x": x, "y": y, "w": w, "h": h}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="live-sub-translator",
        description="框选屏幕区域，实时识别其中的字幕并翻译成悬浮字幕（Linux 桌面，免费）。",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--region", type=parse_region, metavar="x,y,w,h", help="字幕区域，指定后立即开始翻译")
    p.add_argument("--source", choices=SOURCE_CHOICES, help="原文语言（默认读取上次设置）")
    p.add_argument("--target", choices=TARGET_CHOICES, help="目标语言（默认 zh-CN）")
    p.add_argument("--engine", choices=[c for c, _ in ENGINE_CHOICES], help="翻译服务")
    p.add_argument("--backend", choices=[c for c, _ in BACKEND_CHOICES], help="截图方式")
    p.add_argument("--interval", type=float, help="扫描间隔秒数（0.1 – 3.0）")
    p.add_argument("--font-size", type=int, help="叠加层译文字号")
    p.add_argument("--check", action="store_true", help="不开界面，自检截图、OCR 与翻译是否可用")
    return p


def acquire_single_instance_lock() -> bool:
    """用文件锁保证同时只运行一个实例，避免多个叠加窗互相干扰。"""
    try:
        import fcntl

        from lstr.config import cache_dir

        cache_dir().mkdir(parents=True, exist_ok=True)
        fh = open(cache_dir() / "instance.lock", "w")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            return False
        # 保持文件对象存活，进程退出时锁自动释放
        acquire_single_instance_lock._fh = fh  # type: ignore[attr-defined]
        return True
    except Exception:
        return True  # 锁机制不可用时不影响正常使用


def run_check(args: argparse.Namespace) -> int:
    """命令行自检：依次验证 截图 → OCR → 翻译，并打印耗时。"""
    from PIL import Image, ImageDraw, ImageFont

    from lstr.capture import make_capture
    from lstr.translate import translate

    ok = True
    print(f"{APP_TITLE} v{__version__} 自检")
    print(f"会话类型: {os.environ.get('XDG_SESSION_TYPE', '?')}  桌面: {os.environ.get('XDG_CURRENT_DESKTOP', '?')}")

    # 1. 截图
    backend = args.backend or "auto"
    shot = None
    try:
        cap = make_capture(backend)
        t0 = time.monotonic()
        shot = cap.grab_full()
        print(f"[1/3] 截图 ({backend}): 正常，整屏 {shot.width}×{shot.height}，耗时 {time.monotonic() - t0:.2f}s")
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"[1/3] 截图 ({backend}): 失败 —— {exc}")

    # 2. OCR（优先用真实区域截图，否则用程序绘制的文字图）
    try:
        from lstr.ocr import OcrEngine

        test_img = None
        if args.region and shot is not None:
            r = args.region
            test_img = shot.crop((r["x"], r["y"], r["x"] + r["w"], r["y"] + r["h"]))
        if test_img is None:
            test_img = Image.new("RGB", (760, 110), (18, 22, 30))
            draw = ImageDraw.Draw(test_img)
            font = None
            for path in (
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            ):
                if os.path.exists(path):
                    font = ImageFont.truetype(path, 34)
                    break
            if font is None:
                print("[2/3] OCR: 跳过（找不到测试字体）")
                test_img = None
            else:
                draw.text((760 // 2, 36), "Hello world, this is a subtitle test.", font=font, fill="white", anchor="mm")
                draw.text((760 // 2, 78), "Real-time subtitle translation.", font=font, fill="white", anchor="mm")
        if test_img is not None:
            t0 = time.monotonic()
            engine = OcrEngine()
            t_init = time.monotonic() - t0
            t0 = time.monotonic()
            result = engine.recognize(test_img)
            t_ocr = time.monotonic() - t0
            print(f"[2/3] OCR: 加载 {t_init:.2f}s，识别 {t_ocr:.2f}s，结果: {result.text!r}")
            if not result.text:
                print("      （该区域没有识别到文字；若区域里确实有字幕，请检查框选范围）")
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"[2/3] OCR: 失败 —— {exc}")

    # 3. 翻译
    try:
        src = "I never thought it would end like this, but here we are."
        for engine in ("auto", "google", "mymemory"):
            t0 = time.monotonic()
            try:
                tr = translate(src, "auto", "zh-CN", engine)
                print(f"[3/3] 翻译 ({engine}): {time.monotonic() - t0:.2f}s → {tr.text}  [检测: {tr.detected}, 渠道: {tr.engine}]")
            except Exception as exc:  # noqa: BLE001
                print(f"[3/3] 翻译 ({engine}): 失败 —— {exc}")
                if engine == "auto":
                    ok = False
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"[3/3] 翻译: 失败 —— {exc}")

    print("自检结果:", "全部通过" if ok else "存在失败项（见上）")
    return 0 if ok else 1


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.check:
        return run_check(args)

    # 没有图形会话时直接给出提示，而不是悄悄启动一个看不见的窗口
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print("无法打开图形界面：未检测到图形显示（DISPLAY / WAYLAND_DISPLAY），请在桌面会话中运行。", file=sys.stderr)
        return 1

    # 界面基于 GTK3，在 KDE Wayland 会话下走 XWayland（X11 后端）才能自由定位悬浮窗
    if os.environ.get("DISPLAY") and not os.environ.get("GDK_BACKEND"):
        os.environ["GDK_BACKEND"] = "x11"

    if not acquire_single_instance_lock():
        # 已有实例在运行：尽量用弹窗提示（没有图形环境时打印到终端）
        msg = f"{APP_TITLE} 已经在运行了。"
        try:
            import gi

            gi.require_version("Gtk", "3.0")
            from gi.repository import Gtk

            dlg = Gtk.MessageDialog(
                message_type=Gtk.MessageType.INFO,
                buttons=Gtk.ButtonsType.OK,
                text=msg,
            )
            dlg.set_title(APP_TITLE)
            dlg.run()
            dlg.destroy()
        except Exception:
            print(msg, file=sys.stderr)
        return 0

    try:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk

        from lstr.ui import App
    except Exception as exc:  # noqa: BLE001
        print(f"无法加载图形界面（需要系统的 python3-gi 与 GTK3）：{exc}", file=sys.stderr)
        return 1

    try:
        if not Gtk.init_check(sys.argv[:1])[0]:
            print("无法打开图形界面：连接不到显示服务器，请确认在桌面会话中运行（X11 或 XWayland 可用）。", file=sys.stderr)
            return 1
        app = App(args)
    except Exception as exc:  # noqa: BLE001
        print(f"无法打开图形界面（请确认在桌面会话中运行）：{exc}", file=sys.stderr)
        return 1
    Gtk.main()
    del app
    return 0


if __name__ == "__main__":
    sys.exit(main())
