#!/usr/bin/env python3
"""不依赖桌面的单元测试：纯逻辑 + 用假后端驱动整条翻译流水线。

运行：  .venv/bin/python tests/test_units.py
"""

from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

import lstr.pipeline as pipeline_mod  # noqa: E402
from lstr.capture import CaptureError, Rect, _crop_for_rect  # noqa: E402
from lstr.config import DEFAULTS, sanitize_config  # noqa: E402
from lstr.ocr import (  # noqa: E402
    OcrResult,
    is_meaningful,
    normalize_for_compare,
    smart_join,
    text_similarity,
)
from lstr.pipeline import Pipeline  # noqa: E402
from lstr.translate import (  # noqa: E402
    TranslateError,
    Translation,
    TranslationCache,
    language_name,
    make_cache_key,
    translate,
)


class RectTests(unittest.TestCase):
    def test_dict_roundtrip_and_validation(self):
        r = Rect(10, 20, 300, 120)
        self.assertEqual(Rect.from_dict(r.to_dict()), r)
        self.assertIsNone(Rect.from_dict({"x": 0, "y": 0, "w": 2, "h": 2}))
        self.assertIsNone(Rect.from_dict({"x": 0, "y": 0}))
        self.assertIsNone(Rect.from_dict("bad"))
        self.assertEqual(Rect(-10, -10, 100, 100).clamp(1920, 1080), Rect(0, 0, 90, 90))
        self.assertIsNone(Rect(5000, 5000, 100, 100).clamp(1920, 1080))


class CropTests(unittest.TestCase):
    def test_scaled_screen(self):
        img = Image.new("RGB", (2400, 1350))  # 1920x1080 逻辑屏幕 @125%
        crop = _crop_for_rect(img, Rect(80, 400, 800, 120), (1920, 1080))
        self.assertEqual(crop.size, (1000, 150))

    def test_unscaled(self):
        img = Image.new("RGB", (1920, 1080))
        crop = _crop_for_rect(img, Rect(100, 200, 50, 20), (1920, 1080))
        self.assertEqual(crop.size, (50, 20))

    def test_out_of_bounds(self):
        img = Image.new("RGB", (1920, 1080))  # 例如双屏时 Portal 只截到了主屏
        with self.assertRaises(CaptureError):
            _crop_for_rect(img, Rect(2200, 300, 200, 80), (3840, 1080))


class TextTests(unittest.TestCase):
    def test_smart_join(self):
        self.assertEqual(smart_join("hello", "world"), "hello world")
        self.assertEqual(smart_join("你好", "世界"), "你好世界")
        self.assertEqual(smart_join("hello", ", world"), "hello, world")
        self.assertEqual(smart_join("(", "hello)"), "(hello)")
        self.assertEqual(smart_join("wonder-", "ful day", dehyphenate=True), "wonderful day")
        self.assertEqual(smart_join("well-", "Known", dehyphenate=True), "well- Known")
        self.assertEqual(smart_join("第一行", "第二行"), "第一行第二行")
        self.assertEqual(smart_join("第一行。", "Second line"), "第一行。 Second line")

    def test_is_meaningful(self):
        for good in ("Hello", "你好", "OK", "2025", "I am here."):
            self.assertTrue(is_meaningful(good), good)
        for bad in ("", "   ", "...", "—", "|", "x", "12", "\n"):
            self.assertFalse(is_meaningful(bad), repr(bad))

    def test_similarity_ignores_case_and_punctuation(self):
        self.assertEqual(normalize_for_compare("Hello, World!"), "helloworld")
        self.assertEqual(text_similarity("I never thought it would end like this,", "i never thought it would end like this"), 1.0)
        self.assertLess(text_similarity("Hello world", "Goodbye moon"), 0.5)

    def test_language_name(self):
        self.assertEqual(language_name("en"), "英语")
        self.assertEqual(language_name("zh-CN"), "中文（简体）")
        self.assertEqual(language_name("zh-TW"), "中文（繁体）")
        self.assertEqual(language_name("xx-YY"), "xx-YY")


class LayoutTests(unittest.TestCase):
    def test_clamp_pos(self):
        from lstr.layout import clamp_pos

        self.assertEqual(clamp_pos(-50, -10, 400, 100, 1920, 1080), (4, 4))
        self.assertEqual(clamp_pos(3000, 3000, 400, 100, 1920, 1080), (1516, 976))
        self.assertEqual(clamp_pos(640, 291, 640, 166, 1920, 1080), (640, 291))
        # margin=0 时允许贴边
        self.assertEqual(clamp_pos(-5, 1070, 400, 100, 1920, 1080, margin=0), (0, 980))

    def test_rounded_region_rects_inside_rounded_rect(self):
        from lstr.layout import rounded_region_rects

        w, h, r = 860, 640, 20
        rects = rounded_region_rects(w, h, r)
        self.assertGreater(len(rects), 10)

        def inside_rounded(x, y):
            # 四个角：点到对应圆心的距离不能超过半径
            cx = min(max(x, r), w - r)
            cy = min(max(y, r), h - r)
            return (x - cx) ** 2 + (y - cy) ** 2 <= r * r + 1e-6

        for x, y, rw, rh in rects:
            self.assertGreater(rw, 0)
            self.assertGreater(rh, 0)
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(y, 0)
            self.assertLessEqual(x + rw, w)
            self.assertLessEqual(y + rh, h)
            for px, py in ((x, y), (x + rw - 1, y), (x, y + rh - 1), (x + rw - 1, y + rh - 1)):
                self.assertTrue(inside_rounded(px, py), (px, py, rects))

        # 高度方向必须完全覆盖（中间点都在某条矩形带内）
        covered = [False] * h
        for _x, y, _rw, rh in rects:
            for yy in range(y, y + rh):
                covered[yy] = True
        self.assertTrue(all(covered))

    def test_rounded_region_degenerate(self):
        from lstr.layout import rounded_region_rects

        self.assertEqual(rounded_region_rects(0, 10, 5), [])
        self.assertEqual(rounded_region_rects(100, 50, 0), [(0, 0, 100, 50)])
        # 半径超过一半时按短边截断
        rects = rounded_region_rects(30, 20, 50)
        self.assertTrue(all(0 <= x and x + rw <= 30 and 0 <= y and y + rh <= 20 for x, y, rw, rh in rects))

    def test_shorten(self):
        from lstr.layout import shorten

        self.assertEqual(shorten("  hello   world  ", 20), "hello world")
        self.assertEqual(shorten("abcdefghij", 5), "abcd…")
        self.assertEqual(shorten("", 5), "")


class CacheAndConfigTests(unittest.TestCase):
    def test_cache_lru_and_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.json"
            cache = TranslationCache(path, maxsize=2)
            cache.put("a", Translation("甲", "en", "google"))
            cache.put("b", Translation("乙", "en", "google"))
            self.assertIsNotNone(cache.get("a"))  # a 变成最近使用
            cache.put("c", Translation("丙", "en", "google"))  # 淘汰 b
            self.assertIsNone(cache.get("b"))
            cache.save()
            again = TranslationCache(path, maxsize=2)
            self.assertEqual(again.get("a").text, "甲")
            self.assertEqual(again.get("c").text, "丙")
            self.assertIsNone(again.get("b"))

    def test_cache_key(self):
        self.assertEqual(make_cache_key("auto", "zh-CN", "Hello   world"), "auto|zh-CN|Hello world")

    def test_sanitize_config(self):
        bad = {
            "source": "nope",
            "target": "xx",
            "engine": "bad",
            "backend": "bad",
            "interval": 99,
            "font_size": 5,
            "show_source": "yes",
            "overlay_pos": [1],
            "region": {"x": 1, "y": 2, "w": 3, "h": 4},
        }
        cfg = sanitize_config(bad)
        self.assertEqual(cfg["source"], DEFAULTS["source"])
        self.assertEqual(cfg["target"], DEFAULTS["target"])
        self.assertEqual(cfg["interval"], 3.0)
        self.assertEqual(cfg["font_size"], 10)
        self.assertIs(cfg["show_source"], DEFAULTS["show_source"])
        self.assertIsNone(cfg["overlay_pos"])
        self.assertIsNone(cfg["region"])  # 太小的区域被丢弃
        ok = sanitize_config({"interval": 0.4, "font_size": 26, "overlay_pos": [10, 20], "show_source": False})
        self.assertEqual(ok["interval"], 0.4)
        self.assertEqual(ok["font_size"], 26)
        self.assertEqual(ok["overlay_pos"], [10, 20])
        self.assertIs(ok["show_source"], False)

    def test_translate_bad_input(self):
        with self.assertRaises(TranslateError):
            translate("   ", "en", "zh-CN")
        with self.assertRaises(TranslateError):
            translate("hello", "en", "zh-CN", engine="nonexistent")


class PortalCleanupTests(unittest.TestCase):
    def test_pending_shot_is_removed_on_cleanup(self):
        from lstr.capture import _PENDING_SHOTS, _cleanup_pending_shots

        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / "Screenshot_x.png"
            p2 = Path(tmp) / "keep.png"
            p1.write_bytes(b"x")
            p2.write_bytes(b"y")
            _PENDING_SHOTS.add(p1)
            try:
                _cleanup_pending_shots()
            finally:
                _PENDING_SHOTS.discard(p1)
            self.assertFalse(p1.exists())
            self.assertTrue(p2.exists())  # 不在待清理集合里的文件绝不碰


class _FakeCapture:
    def grab_region(self, rect, screen):
        return Image.new("RGB", (8, 8))

    def close(self):
        pass


class _FakeOcr:
    current = ""

    def recognize(self, img):
        return OcrResult(text=_FakeOcr.current, lines=[_FakeOcr.current] if _FakeOcr.current else [])


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self._orig = (pipeline_mod.make_capture, pipeline_mod.OcrEngine, pipeline_mod.translate)
        pipeline_mod.make_capture = lambda backend="auto": _FakeCapture()
        pipeline_mod.OcrEngine = lambda: _FakeOcr()
        self.translated = []

        def fake_translate(text, source, target, engine="auto"):
            self.translated.append((text, target))
            return Translation(text=f"<{target}:{text}>", detected="en", engine="google")

        pipeline_mod.translate = fake_translate
        _FakeOcr.current = ""
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = {
            "region": Rect(0, 0, 8, 8),
            "screen": (100, 100),
            "source": "auto",
            "target": "zh-CN",
            "engine": "auto",
            "backend": "auto",
            "interval": 0.04,
        }
        self.events = []
        self.lock = threading.Lock()

    def tearDown(self):
        pipeline_mod.make_capture, pipeline_mod.OcrEngine, pipeline_mod.translate = self._orig
        self.tmp.cleanup()

    def emit(self, kind, data):
        with self.lock:
            self.events.append((time.monotonic(), kind, data))

    def kinds(self, kind=None):
        with self.lock:
            return [(k, d) for _, k, d in self.events if kind is None or k == kind]

    def wait_for(self, predicate, timeout=3.0, what="event"):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                snapshot = list(self.events)
            if predicate(snapshot):
                return snapshot
            time.sleep(0.02)
        self.fail(f"等待 {what} 超时，已有事件：{[(k, d.get('text') or d.get('dst') or d.get('src')) for _, k, d in self.events]}")

    def test_full_flow(self):
        p = Pipeline(lambda: self.settings, self.emit, cache_file=Path(self.tmp.name) / "c.json")
        p.start()
        run = p.run_id

        # 1. 第一句字幕 → text + result
        _FakeOcr.current = "Hello world"
        snap = self.wait_for(lambda ev: any(k == "result" for _, k, _ in ev), what="第一句译文")
        results = [d for _, k, d in snap if k == "result"]
        self.assertEqual(results[0]["dst"], "<zh-CN:Hello world>")
        self.assertEqual(results[0]["src"], "Hello world")
        self.assertEqual(results[0]["detected"], "en")
        self.assertTrue(all(d["run"] == run for _, k, d in snap if k not in ("ocr_ready",)))

        # 2. 仅标点/大小写抖动 → 不应产生新的 text 事件
        n_text = len(self.kinds("text"))
        _FakeOcr.current = "hello world!"
        time.sleep(0.35)
        self.assertEqual(len(self.kinds("text")), n_text)
        self.assertEqual(self.translated, [("Hello world", "zh-CN")])

        # 3. 新字幕 → 再翻译一次
        _FakeOcr.current = "Second line"
        snap = self.wait_for(lambda ev: any(k == "result" and d["src"] == "Second line" for _, k, d in ev), what="第二句译文")

        # 4. 字幕消失 → CLEAR_DELAY 之后收到 clear
        _FakeOcr.current = ""
        t_clear = time.monotonic()
        snap = self.wait_for(lambda ev: any(k == "clear" for _, k, _ in ev), timeout=2.5, what="clear 事件")
        clear_evt = [e for e in snap if e[1] == "clear"][-1]
        self.assertGreaterEqual(clear_evt[0] - t_clear, 0.75)

        # 5. 同一句再次出现 → 用缓存，不再调用翻译接口
        calls = len(self.translated)
        _FakeOcr.current = "Second line"
        self.wait_for(lambda ev: sum(1 for _, k, d in ev if k == "result" and d["src"] == "Second line") >= 2, what="缓存命中的译文")
        self.assertEqual(len(self.translated), calls)

        # 6. 运行中切换目标语言 → clear 旧内容，并按新语言重新翻译
        self.settings = dict(self.settings, target="en")
        _FakeOcr.current = "Third line"
        snap = self.wait_for(
            lambda ev: any(k == "result" and d["dst"] == "<en:Third line>" for _, k, d in ev), what="新语言译文"
        )
        self.assertIn(("Third line", "en"), self.translated)

        # 7. 停止后不再有事件
        p.stop()
        self.assertFalse(p.running)
        n_events = len(self.kinds())
        time.sleep(0.3)
        self.assertEqual(len(self.kinds()), n_events)


if __name__ == "__main__":
    unittest.main(verbosity=2)
