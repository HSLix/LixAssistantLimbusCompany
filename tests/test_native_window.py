"""窗口命中测试。根目录运行 .venv/Scripts/python.exe -m pytest -q tests/test_native_window.py。"""

import sys

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 原生窗口消息")
def test_cursor_access_denied(monkeypatch):
    """使用真实无边框窗口处理链验证权限错误回退及后续边框缩放。"""
    import ctypes
    from ctypes.wintypes import MSG
    import pywintypes
    import win32api
    import win32con
    import win32gui
    from PySide6.QtWidgets import QApplication
    from lalc.gui import FluentWindow, UserWindow

    app = QApplication.instance() or QApplication([])
    window = UserWindow.__new__(UserWindow)
    FluentWindow.__init__(window)
    try:
        window.resize(700, 500)
        hwnd = int(window.winId())
        msg = MSG(hWnd=hwnd, message=win32con.WM_NCHITTEST)
        monkeypatch.setattr(window, "_isHoverMaxBtn", lambda: False, raising=False)

        def hit():
            return window.nativeEvent(b"windows_generic_MSG", ctypes.addressof(msg))

        calls = []

        def denied():
            calls.append(True)
            raise pywintypes.error(5, "GetCursorPos", "拒绝访问。")

        with monkeypatch.context() as patch:
            patch.setattr(win32api, "GetCursorPos", denied)
            assert hit() == (False, 0)
            if app.platformName() == "windows":
                calls.clear()
                errors = []
                with monkeypatch.context() as hook:
                    hook.setattr(sys, "excepthook", lambda *args: errors.append(args))
                    win32gui.SendMessage(hwnd, win32con.WM_NCHITTEST, 0, 0)
                assert calls and not errors, errors
                patch.setattr(win32api, "GetCursorPos", lambda: win32gui.ClientToScreen(hwnd, (1, 150)))
                assert hit() == (True, win32con.HTLEFT)

            def unexpected():
                raise pywintypes.error(87, "GetCursorPos", "参数错误。")

            patch.setattr(win32api, "GetCursorPos", unexpected)
            with pytest.raises(pywintypes.error, match="87"):
                hit()
    finally:
        window.deleteLater()
        app.processEvents()
