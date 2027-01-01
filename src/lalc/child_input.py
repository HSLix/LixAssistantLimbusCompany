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
    """检查子桌面所有可见对话框，仅关闭已知系统组件的错误框。"""
    user = platform.user32
    dialogs = []

    def visit(hwnd, unused):
        if user.IsWindowVisible(hwnd) and platform._text(hwnd, user.GetClassNameW) == "#32770":
            dialogs.append(hwnd)
        return True

    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(visit)
    user.EnumWindows(callback, 0)
    for hwnd in dialogs:
        title = platform._text(hwnd, user.GetWindowTextW)
        if system_error(title):
            user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            if user.PostMessageW(hwnd, 0x0010, 0, 0):
                logging.getLogger(__name__).info("关闭子会话系统错误框 %s %s", hwnd, title)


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
        if operation == "click":
            # 留给游戏时间在原落点处理松开事件，避免下一次移鼠与松开落在同一帧。
            session._wait(0.15)


def activate_game(platform, hwnd, foreground, still_idle):
    """只在已核验的子桌面尝试激活，不向被遮挡的窗口发送鼠标点击。"""
    from .windows_input import KEYBDINPUT

    user = platform.user32
    owner = wintypes.DWORD()
    user.GetWindowThreadProcessId(foreground, ctypes.byref(owner))
    name = PureWindowsPath(platform._process_path(owner.value)).name
    kind = platform._text(foreground, user.GetClassNameW)
    log = logging.getLogger(__name__)
    log.info("子会话置前受阻：游戏=%s 前台=%s PID=%s 进程=%s 类=%s",
             hwnd, foreground, owner.value, name, kind)
    platform.check_link()
    if not still_idle() or user.GetForegroundWindow() != foreground:
        return False
    if any(user.GetAsyncKeyState(key) & 0x8000 for key in (0x10, 0x11, 0x12, 0x5B, 0x5C)):
        return False

    # 在同一次 SendInput 内完成按下和释放，避免与用户按键交错。
    keys = (INPUT * 2)()
    for item, flags in zip(keys, (0, 2)):
        item.type = 1
        item.ki = KEYBDINPUT(0x12, 0x38, flags, 0, INPUT_EXTRA_INFO)
    count = user.SendInput(2, keys, ctypes.sizeof(INPUT))
    if count == 1 and user.SendInput(1, ctypes.byref(keys[1]), ctypes.sizeof(INPUT)) != 1:
        raise WindowError("子会话 Alt 键释放失败")
    platform.check_link()
    # Alt 本身会刷新系统空闲计时，改为核验前台是否仍是同一窗口。
    if user.GetForegroundWindow() not in (foreground, hwnd):
        return False
    # HWND_TOP + ASYNCWINDOWPOS，不修改置顶属性，也不等待外部线程处理消息。
    user.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x4000 | 0x0001 | 0x0002)
    accepted = bool(user.SetForegroundWindow(hwnd))
    log.info("子会话重新激活游戏：Alt 事件数=%s，置前请求=%s", count, accepted)
    return accepted or user.GetForegroundWindow() == hwnd
