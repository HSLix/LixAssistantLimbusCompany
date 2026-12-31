"""子会话专用的按需 WGC 取帧，输出客户区 BGRA。"""

import ctypes
from ctypes import wintypes
import logging
from threading import Event, Lock
import time

log = logging.getLogger(__name__)


def client_pixels(frame, width, height, origin, bounds):
    """按实际捕获的窗口边界裁掉标题栏和边框，拒绝缩放或错位。"""
    if (frame.width, frame.height) == (width, height):
        return frame.frame_buffer.tobytes()
    for rect in bounds:
        if (rect.right - rect.left, rect.bottom - rect.top) != (frame.width, frame.height):
            continue
        x, y = origin.x - rect.left, origin.y - rect.top
        if 0 <= x <= frame.width - width and 0 <= y <= frame.height - height:
            return frame.frame_buffer[y:y + height, x:x + width].tobytes()
    raise ValueError("捕获窗口边界与客户区不匹配")


class WindowStream:
    """连续捕获，仅在有请求时复制下一帧，不保留原生缓冲区。"""

    def __init__(self, user, hwnd, width, height):
        from windows_capture import WindowsCapture

        self.ready = Event()
        self.request = None
        self.closed = False
        self.result = None
        capture = WindowsCapture(window_hwnd=hwnd, cursor_capture=False)

        @capture.event
        def on_frame_arrived(frame, control):
            request = self.request
            if request is None:
                return
            try:
                origin = wintypes.POINT()
                if not user.ClientToScreen(hwnd, ctypes.byref(origin)):
                    raise OSError("ClientToScreen")
                bounds = []
                rect = wintypes.RECT()
                if ctypes.windll.dwmapi.DwmGetWindowAttribute(
                        wintypes.HWND(hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect)) == 0:
                    bounds.append(rect)
                outer = wintypes.RECT()
                if user.GetWindowRect(hwnd, ctypes.byref(outer)):
                    bounds.append(outer)
                result = client_pixels(frame, width, height, origin, bounds)
            except Exception as exc:
                result = exc
            if self.request is request:
                self.result = result
                self.request = None
                self.ready.set()

        @capture.event
        def on_closed():
            self.closed = True
            self.ready.set()

        self.control = capture.start_free_threaded()

    def read(self):
        self.ready.clear()
        self.request = object()
        if self.closed or not self.ready.wait(1.5) or self.closed:
            raise TimeoutError("WGC 已关闭或没有新帧")
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def close(self):
        self.request = None
        if not self.control.is_finished():
            self.control.stop()


class ChildCapture:
    """窗口变化时重建流，故障期间短暂回退，之后自动恢复。"""

    def __init__(self, user):
        self.user = user
        self.lock = Lock()
        self.stream = self.target = None
        self.retry_at = 0
        self.backend = "WGC"

    def _stop(self):
        stream, self.stream = self.stream, None
        if stream:
            try:
                stream.close()
            except Exception:
                log.warning("关闭子会话截图流失败", exc_info=True)

    def close(self):
        with self.lock:
            self._stop()

    def read(self, hwnd, width, height, fallback):
        with self.lock:
            target = hwnd, width, height
            if self.target != target:
                self._stop()
                self.target = target
                self.retry_at = 0
            if time.monotonic() >= self.retry_at:
                try:
                    if self.stream is None:
                        self.stream = WindowStream(self.user, *target)
                        log.info("子会话 WGC 窗口 %s，客户区 %sx%s", *target)
                    pixels = self.stream.read()
                    if len(pixels) != width * height * 4:
                        raise ValueError("WGC 帧大小异常")
                    self.backend = "WGC"
                    return pixels
                except Exception as exc:
                    self._stop()
                    self.retry_at = time.monotonic() + 30
                    log.warning("子会话 WGC 回退到 PrintWindow，30 秒后重试：%s", exc)
            self.backend = "PrintWindow"
            return fallback(*target)
