"""真实后台截图实验。项目根目录运行 .venv/Scripts/python.exe tests/windows_wgc_experiment.py。

短暂显示两个不激活的测试窗，不连接游戏或发送输入。要求 Windows 图形桌面。
"""

from concurrent.futures import ThreadPoolExecutor
import argparse
import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import time

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from lalc.focused import WindowsWindowPlatform


def main():
    """交替变色并调整大小，验证取到的是被遮挡的客户区。"""
    platform = WindowsWindowPlatform()
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", choices=("auto", "WGC", "PrintWindow"), default="auto")
    from lalc.window_capture import select_backend
    platform.capture_backend = select_backend(parser.parse_args().backend)
    user = platform.user32
    user.WindowFromPoint.argtypes = [wintypes.POINT]
    user.WindowFromPoint.restype = wintypes.HWND
    app = QApplication([])
    target, cover = QWidget(), QWidget()
    for window in (target, cover):
        window.setAttribute(Qt.WA_ShowWithoutActivating)
        window.setWindowFlag(Qt.WindowDoesNotAcceptFocus)
    cover.setWindowFlag(Qt.WindowStaysOnTopHint)
    cover.setWindowFlag(Qt.FramelessWindowHint)
    cover.setStyleSheet("background: black")
    target.setWindowTitle("LALC WGC")
    target.resize(320, 180)
    target.show()
    hwnd = int(target.winId())
    try:
        with ThreadPoolExecutor(1) as pool:
            for index in range(8):
                if index == 4:
                    target.resize(400, 220)
                color = "ee4422" if index % 2 == 0 else "1166dd"
                target.setStyleSheet(f"background: #{color}")
                target.repaint()
                if index >= 2:
                    cover.setGeometry(target.frameGeometry().adjusted(-10, -10, 10, 10))
                    cover.show()
                QTest.qWait(90)
                rect = wintypes.RECT()
                assert user.GetClientRect(hwnd, ctypes.byref(rect))
                width, height = rect.right, rect.bottom
                start = time.perf_counter()
                future = pool.submit(platform.capture, hwnd, width, height)
                while not future.done():
                    app.processEvents()
                    time.sleep(.005)
                pixels = future.result()
                elapsed = round((time.perf_counter() - start) * 1000)
                assert user.GetForegroundWindow() != hwnd
                for x, y in ((8, 8), (width // 2, height // 2), (width - 9, height - 9)):
                    offset = (y * width + x) * 4
                    actual = pixels[offset:offset + 3][::-1].hex()
                    assert actual == color, (x, y, actual, color)
                    if index >= 2:
                        point = wintypes.POINT(x, y)
                        assert user.ClientToScreen(hwnd, ctypes.byref(point))
                        assert user.WindowFromPoint(point) == int(cover.winId())
                print(f"{index + 1}/8 {platform.capture_backend} {width}x{height} #{color} covered={index >= 2} {elapsed}ms")
    finally:
        platform.frames.close()
        cover.close()
        target.close()
        app.processEvents()


if __name__ == "__main__":
    main()
