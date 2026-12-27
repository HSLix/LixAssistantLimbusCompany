"""子会话内的独立测试靶窗。只对本进程验证取帧、键盘和鼠标。"""

import ctypes
from ctypes import wintypes
import os
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QWidget, QLabel, QPushButton, QVBoxLayout

from .focused import WindowsWindowPlatform, WindowError


class InputProbe(QWidget):
    """必须由用户点击测试，失焦即停止，不向其他窗口注入。"""

    def __init__(self, platform, report):
        super().__init__()
        self.platform = platform
        self.report = report
        self.setWindowTitle("LALC · 子会话代理")
        self.resize(480, 280)
        layout = QVBoxLayout(self)
        self.info = QLabel(f"子会话 {platform.sid} 已连接。请保持代理运行。")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.target = QLabel("按下测试后，保持此窗口在前台约 2 秒。")
        self.target.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.target.setMouseTracking(True)
        self.target.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self.target, 1)
        self.button = QPushButton("测试 5 帧画面、鼠标移动和 F15 键")
        layout.addWidget(self.button)
        self.button.clicked.connect(self.begin)
        self.setMouseTracking(True)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.sample)
        self.backend = None
        self.key_seen = self.moved = False

    def begin(self):
        self.key_seen = self.moved = False
        self.button.setEnabled(False)
        self.setFocus()
        self.frames = []
        self.info.setText("正在验证子桌面输入，请勿切换窗口。")
        self.paint_frame()
        self.timer.start(200)

    def paint_frame(self):
        color = ("#164959", "#267968", "#294267", "#4b4687", "#803d67")[len(self.frames)]
        self.target.setStyleSheet(f"background:{color};color:white")
        self.target.setText(f"画面 {len(self.frames)+1} / 5")

    def verify(self):
        self.platform.check_link()
        hwnd = int(self.winId())
        user = self.platform.user32
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if (pid.value != os.getpid() or user.GetForegroundWindow() != hwnd or
                not self.isActiveWindow() or not self.isVisible()):
            raise WindowError("靶窗已失焦，测试停止")
        return hwnd

    def probe_point(self):
        """只转换已核验的本进程靶窗坐标，游戏窗口继续走独立的身份检查。"""
        hwnd = self.verify()
        user = self.platform.user32
        rect = wintypes.RECT()
        if not user.GetClientRect(hwnd, ctypes.byref(rect)) or rect.right <= 60 or rect.bottom <= 0:
            raise WindowError("测试窗口尺寸无效")
        point = wintypes.POINT(60, rect.bottom // 2)
        if not user.ClientToScreen(hwnd, ctypes.byref(point)):
            raise WindowError("无法转换测试窗口坐标")
        if self.verify() != hwnd:
            raise WindowError("测试窗口已更换")
        return point.x, point.y

    def sample(self):
        try:
            hwnd = self.verify()
            if len(self.frames) < 5:
                rect = wintypes.RECT()
                if not self.platform.user32.GetClientRect(hwnd, ctypes.byref(rect)):
                    raise WindowError("无法获取测试窗口尺寸")
                pixels = WindowsWindowPlatform.capture(self.platform, hwnd, rect.right, rect.bottom)
                offset = 4 * ((rect.bottom // 2) * rect.right + rect.right // 6)
                self.frames.append(pixels[offset:offset+3])
                if len(self.frames) < 5:
                    self.paint_frame()
                    return
                if len(set(self.frames)) != 5:
                    raise WindowError("画面没有连续更新，请检查子桌面显示")
                from .windows_input import WindowsInputBackend
                self.backend = WindowsInputBackend(self.platform)
                self.key_seen = self.moved = False
                self.backend.move_cursor(*self.probe_point())
                self.verify()
                self.backend.key(0x7e, False)
                self.backend.key(0x7e, True)
                self.until = time.monotonic() + 1
            elif self.moved and self.key_seen:
                self.finish("子会话已收到鼠标移动和 F15，5 帧画面均有变化。")
            elif time.monotonic() > self.until:
                self.finish(f"5 帧通过，鼠标接收 {self.moved}，键盘接收 {self.key_seen}")
        except Exception as exc:
            self.finish(f"隔离测试停止：{exc}")

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_F15 and self.backend:
            self.key_seen = True
        super().keyPressEvent(event)

    def mouseMoveEvent(self, event):
        if self.backend:
            self.moved = abs(event.position().x()*self.devicePixelRatioF()-60) < 4
        super().mouseMoveEvent(event)

    def finish(self, result):
        self.timer.stop()
        if self.backend:
            self.backend.close()
            self.backend = None
        self.button.setEnabled(True)
        self.info.setText(result)
        self.report(result)
