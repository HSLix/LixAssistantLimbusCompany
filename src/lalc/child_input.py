"""子桌面鼠标输入与已知系统错误框处理。"""

import ctypes
from ctypes import wintypes
import logging
import os
from pathlib import PureWindowsPath

from .focused import WindowError
from .windows_input import INPUT, INPUT_EXTRA_INFO, MOUSEINPUT, WindowsInputBackend


def system_error(title):
    """只匹配系统目录下无法在子桌面运行的已知组件。"""
    path = PureWindowsPath(title)
    root = PureWindowsPath(os.environ.get("SystemRoot", r"C:\Windows"), "SystemApps")
    return path.is_relative_to(root) and path.name.lower() in {
        "crossdeviceresume.exe", "clicktodo.exe", "aixhost.exe"}


def dismiss_system_error(platform):
    """仅关掉当前子桌面的已知前台错误对话框，不动 Steam 或普通弹窗。"""
    user = platform.user32
    hwnd = user.GetForegroundWindow()
    if not hwnd or platform._text(hwnd, user.GetClassNameW) != "#32770":
        return
    title = platform._text(hwnd, user.GetWindowTextW)
    if system_error(title):
        user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        if user.PostMessageW(hwnd, 0x0010, 0, 0):
            logging.getLogger(__name__).info("关闭子会话系统错误框 %s", title)


class ChildInput(WindowsInputBackend):
    """使用子桌面独立光标，释放已按下的键和按钮不依赖焦点。"""

    def guard(self, point=None):
        hwnd = self.monitor.target_hwnd
        if not hwnd or not self.platform.window_info(hwnd)["foreground"]:
            raise WindowError("子会话游戏不在前台")
        if point is not None:
            hit = self.user32.WindowFromPoint(wintypes.POINT(*point))
            if hit != hwnd and self.user32.GetAncestor(hit, 2) != hwnd:
                raise WindowError(f"子会话点击位置被遮挡，窗口 {hit}")
        return hwnd

    def key(self, virtual_key, up):
        if not up:
            self.guard()
        super().key(virtual_key, up)

    def move_cursor(self, x, y):
        self.guard()
        super().move_cursor(x, y)

    def park_cursor(self, hwnd):
        self.guard()
        return super().park_cursor(hwnd)

    def wheel(self, delta):
        self.guard(self.cursor())
        super().wheel(delta)

    def cursor(self):
        point = wintypes.POINT()
        if not self.user32.GetCursorPos(ctypes.byref(point)):
            raise ctypes.WinError(ctypes.get_last_error())
        return point.x, point.y

    def button(self, up):
        item = INPUT()
        item.type = 0
        item.mi = MOUSEINPUT(0, 0, 0, 0x0004 if up else 0x0002, 0, INPUT_EXTRA_INFO)
        if self.user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(item)) != 1:
            raise ctypes.WinError(ctypes.get_last_error())

    def land(self, session, start):
        """先让游戏处理悬停，再验证实际落点。遮挡时只提升游戏窗口一次。"""
        hwnd = self.guard()
        for attempt in range(2):
            self.move_cursor(*start)
            session._wait(0.06)
            actual = self.cursor()
            if max(abs(a - b) for a, b in zip(actual, start)) > 2:
                raise WindowError("子会话鼠标未到达目标位置")
            try:
                self.guard(actual)
                return
            except WindowError:
                if attempt:
                    raise
                self.platform.check_link()
                self.user32.BringWindowToTop(wintypes.HWND(hwnd))
                self.platform.focus(hwnd, max_attempts=2)

    def pointer_action(self, session, start, end, duration, operation):
        """沿用任务的暂停检查、拖动节奏和输入释放失败处理。"""
        def move(ratio):
            self.move_cursor(*(round(a + (b - a) * ratio) for a, b in zip(start, end)))

        session.check()
        self.land(session, start)
        self.button(False)
        try:
            session.holding = True
            session.emit("input_pressed", {"kind": "mouse", "operation": operation})
            session._wait(duration, move if operation == "drag" else None)
            if operation == "drag":
                session.check()
                self.move_cursor(*end)
        finally:
            session.holding = False
            session._release(lambda: self.button(True), "mouse")
