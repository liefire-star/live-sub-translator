"""字幕翻译流水线。

三个后台线程只传“最新”的数据，保证延迟最低：

    截图线程 ──(只保留最新一帧)──▶ OCR 线程 ──(只保留最新一句)──▶ 翻译线程 ──▶ 界面事件队列

界面通过 ``emit`` 回调（线程安全，例如 queue.put）收到以下事件（均为 (事件名, 字典)）：
- ``text``    : 识别到一句新字幕，等待翻译（seq、text、run）
- ``result``  : 翻译完成（seq、src、dst、detected、engine、run）
- ``clear``   : 字幕已消失，应隐藏叠加层（seq、run）
- ``error``   : 截图/OCR/翻译出错（where、message，翻译错误还带 seq、run）
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from PIL import Image

from .capture import Rect, make_capture
from .ocr import OcrEngine, is_meaningful, text_similarity
from .translate import Translation, TranslationCache, make_cache_key, translate

CLEAR_DELAY = 0.9        # 连续这么久没有识别到文字，就清空叠加层（秒）
SIMILAR_THRESHOLD = 0.92  # 两帧识别结果相似度高于此值视为同一句字幕


class _Slot:
    """单元素邮箱：写入新值会覆盖尚未取走的旧值（只处理最新数据）。"""

    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._item: Any = None
        self._has_item = False
        self._closed = False

    def put(self, item: Any) -> None:
        with self._cv:
            if self._closed:
                return
            self._item = item
            self._has_item = True
            self._cv.notify_all()

    def get(self, cancel: Optional[threading.Event] = None):
        """阻塞等待一个元素；邮箱关闭或 cancel 被置位时返回 None。"""
        with self._cv:
            while not self._has_item and not self._closed:
                if cancel is not None:
                    if cancel.is_set():
                        return None
                    self._cv.wait(timeout=0.1)
                else:
                    self._cv.wait()
            if self._closed or (cancel is not None and cancel.is_set()):
                return None
            item = self._item
            self._item = None
            self._has_item = False
            return item

    def take(self) -> Any:
        """非阻塞取出当前值（没有则返回 None）。"""
        with self._cv:
            if not self._has_item:
                return None
            item = self._item
            self._item = None
            self._has_item = False
            return item

    def close(self) -> None:
        with self._cv:
            self._closed = True
            self._cv.notify_all()


class Pipeline:
    """管理三个后台线程的生命周期。线程内只读取配置快照，不接触 Tk 控件。"""

    def __init__(
        self,
        get_settings: Callable[[], Dict[str, Any]],
        emit: Callable[[str, Dict[str, Any]], None],
        cache_file: Optional[Path] = None,
    ) -> None:
        self._get_settings = get_settings
        self._emit = emit
        self._cache = TranslationCache(cache_file)
        self._lock = threading.Lock()
        self._running = False
        self._cancel = threading.Event()
        self._threads: list[threading.Thread] = []
        self._frame_slot = _Slot()
        self._job_slot = _Slot()
        self._run_id = 0
        self._next_run_id = 0

    # ------------------------------------------------------------ 生命周期

    @property
    def running(self) -> bool:
        return self._running

    @property
    def run_id(self) -> int:
        return self._run_id

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._next_run_id += 1
            self._run_id = self._next_run_id
            run = self._run_id
            self._cancel = threading.Event()
            self._frame_slot = _Slot()
            self._job_slot = _Slot()
            self._running = True
            self._threads = [
                threading.Thread(
                    target=self._capture_loop, args=(run,), name="lst-capture", daemon=True
                ),
                threading.Thread(
                    target=self._ocr_loop, args=(run,), name="lst-ocr", daemon=True
                ),
                threading.Thread(
                    target=self._translate_loop, args=(run,), name="lst-translate", daemon=True
                ),
            ]
            for t in self._threads:
                t.start()

    def stop(self, timeout: float = 2.5) -> None:
        with self._lock:
            if not self._running:
                return
            self._running = False
            cancel = self._cancel
            threads = list(self._threads)
        cancel.set()
        self._frame_slot.close()
        self._job_slot.close()
        deadline = time.monotonic() + timeout
        for t in threads:
            t.join(timeout=max(0.05, deadline - time.monotonic()))
        self._cache.save()

    def save_cache(self) -> None:
        self._cache.save()

    # ------------------------------------------------------------ 截图线程

    def _capture_loop(self, run: int) -> None:
        cancel = self._cancel
        capturer = None
        backend = None
        last_err_emit = 0.0
        while not cancel.is_set():
            s = self._get_settings()
            try:
                if capturer is None or backend != s["backend"]:
                    if capturer is not None:
                        capturer.close()
                    capturer = make_capture(s["backend"])
                    backend = s["backend"]
                t0 = time.monotonic()
                img: Image.Image = capturer.grab_region(s["region"], s["screen"])
                self._frame_slot.put((img, s))
            except Exception as exc:  # noqa: BLE001 - 截图失败不能让线程退出
                if time.monotonic() - last_err_emit > 2.0:
                    last_err_emit = time.monotonic()
                    self._emit(
                        "error",
                        {"run": run, "where": "capture", "message": str(exc)},
                    )
                if capturer is not None:
                    try:
                        capturer.close()
                    except Exception:
                        pass
                capturer = None  # 下一轮重建后端（同时重置连接）
                cancel.wait(0.8)
                continue
            elapsed = time.monotonic() - t0
            wait = max(0.03, float(s.get("interval", 0.25)) - elapsed)
            cancel.wait(wait)
        if capturer is not None:
            try:
                capturer.close()
            except Exception:
                pass

    # ------------------------------------------------------------ OCR 线程

    def _ocr_loop(self, run: int) -> None:
        cancel = self._cancel
        try:
            engine: Optional[OcrEngine] = OcrEngine()
        except Exception as exc:  # noqa: BLE001
            self._emit(
                "error",
                {"run": run, "where": "ocr", "message": f"OCR 引擎加载失败：{exc}"},
            )
            return
        self._emit("ocr_ready", {"run": run})

        seq = 0
        current_text = ""          # 当前正在显示/翻译的字幕原文
        empty_since: Optional[float] = None
        last_lang_key = None
        last_ocr_err = 0.0

        while not cancel.is_set():
            item = self._frame_slot.get(cancel)
            if item is None:
                break
            # 丢掉排队中的旧帧，只处理最新一帧
            while True:
                newer = self._frame_slot.take()
                if newer is None:
                    break
                item = newer
            img, s = item
            try:
                result = engine.recognize(img)
            except Exception as exc:  # noqa: BLE001
                if time.monotonic() - last_ocr_err > 3.0:
                    last_ocr_err = time.monotonic()
                    self._emit("error", {"run": run, "where": "ocr", "message": str(exc)})
                continue
            now = time.monotonic()
            text = result.text

            # 用户切换了语言/翻译服务：作废当前这句，下一帧按新设置重新翻译
            lang_key = (s["source"], s["target"], s["engine"])
            if lang_key != last_lang_key:
                last_lang_key = lang_key
                if current_text:
                    current_text = ""
                    empty_since = None
                    seq += 1
                    self._emit("clear", {"run": run, "seq": seq})

            if not is_meaningful(text):
                if current_text:
                    if empty_since is None:
                        empty_since = now
                    elif now - empty_since >= CLEAR_DELAY:
                        current_text = ""
                        empty_since = None
                        seq += 1
                        self._emit("clear", {"run": run, "seq": seq})
                continue

            empty_since = None
            if current_text and text_similarity(text, current_text) >= SIMILAR_THRESHOLD:
                continue  # 同一句字幕的识别抖动，忽略

            # 新字幕：先通知界面“翻译中”，再把任务交给翻译线程
            seq += 1
            current_text = text
            self._emit("text", {"run": run, "seq": seq, "text": text})
            self._job_slot.put(
                {
                    "run": run,
                    "seq": seq,
                    "text": text,
                    "source": s["source"],
                    "target": s["target"],
                    "engine": s["engine"],
                }
            )

    # ------------------------------------------------------------ 翻译线程

    def _translate_loop(self, run: int) -> None:
        cancel = self._cancel
        while not cancel.is_set():
            job = self._job_slot.get(cancel)
            if job is None:
                break
            # 若排队中已有更新的一句，直接丢弃这一句，不浪费请求
            newer = self._job_slot.take()
            while newer is not None:
                job = newer
                newer = self._job_slot.take()

            key = make_cache_key(job["source"], job["target"], job["text"])
            tr: Optional[Translation] = self._cache.get(key)
            if tr is None:
                try:
                    tr = translate(job["text"], job["source"], job["target"], job["engine"])
                except Exception as exc:  # noqa: BLE001
                    if not cancel.is_set():
                        self._emit(
                            "error",
                            {
                                "run": run,
                                "where": "translate",
                                "seq": job["seq"],
                                "message": str(exc),
                            },
                        )
                    continue
                self._cache.put(key, tr)
            if cancel.is_set():
                break
            self._emit(
                "result",
                {
                    "run": run,
                    "seq": job["seq"],
                    "src": job["text"],
                    "dst": tr.text,
                    "detected": tr.detected,
                    "engine": tr.engine,
                    "source": job["source"],
                },
            )
