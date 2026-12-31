"""按窗口句柄进行 WGC 取帧，输出客户区 BGRA。"""

import ctypes
from ctypes import wintypes
import logging
from threading import Condition, Lock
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
    """保留最近一次更新，静止窗口可能只在重绘时送帧。"""

    def __init__(self, user, hwnd, width, height):
        from windows_capture import WindowsCapture

        self.changed = Condition()
        self.last_read = time.monotonic()
        self.updated = 0
        self.closed = False
        self.result = None
        capture = WindowsCapture(window_hwnd=hwnd, cursor_capture=False)

        @capture.event
        def on_frame_arrived(frame, control):
            arrived = time.monotonic()
            if arrived - self.last_read > 1:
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
            with self.changed:
                self.result = result
                self.updated = arrived
                self.changed.notify()

        @capture.event
        def on_closed():
            with self.changed:
                self.closed = True
                self.changed.notify()

        self.control = capture.start_free_threaded()

    def read(self):
        with self.changed:
            self.last_read = time.monotonic()
            # 动态画面优先等下一帧。静态画面允许使用刚刚送达的最后一帧。
            wait = .08 if self.updated else 1.5
            self.changed.wait_for(lambda: self.closed or self.updated >= self.last_read, wait)
            if self.closed or not self.updated:
                raise TimeoutError("WGC 已关闭或没有首帧")
            if isinstance(self.result, Exception):
                raise self.result
            if time.monotonic() - self.updated > .5:
                raise TimeoutError("WGC 没有新帧")
            return self.result

    def close(self):
        if not self.control.is_finished():
            self.control.stop()


class WindowCapture:
    """主桌面和子会话各自持有捕获流，失效时重新绑定一次。"""

    def __init__(self, user):
        self.user = user
        self.lock = Lock()
        self.stream = self.target = None

    def _stop(self):
        stream, self.stream = self.stream, None
        if stream:
            try:
                stream.close()
            except Exception:
                log.warning("关闭 WGC 流失败", exc_info=True)

    def close(self):
        with self.lock:
            self._stop()

    def read(self, hwnd, width, height):
        with self.lock:
            target = hwnd, width, height
            if self.target != target:
                self._stop()
                self.target = target
            for attempt in range(2):
                try:
                    if self.stream is None:
                        self.stream = WindowStream(self.user, *target)
                        log.debug("WGC 窗口 %s，客户区 %sx%s", *target)
                    pixels = self.stream.read()
                    if len(pixels) != width * height * 4:
                        raise ValueError("WGC 帧大小异常")
                    return pixels
                except Exception:
                    self._stop()
                    if attempt:
                        raise
                    log.debug("重建 WGC 流 %s", target, exc_info=True)
