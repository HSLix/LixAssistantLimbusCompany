"""验证截图模式及设置。运行 uv run pytest -q tests/test_capture_settings.py。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lalc import window_capture as capture
from lalc.application_settings import load_application_settings, save_application_setting
from lalc.focused import WindowsWindowPlatform, WindowError


def test_auto_support(monkeypatch):
    query = Mock(return_value=True)
    monkeypatch.setattr(capture, "_session_supported", query)
    version = SimpleNamespace(build=18361)
    monkeypatch.setattr(capture, "sys", SimpleNamespace(platform="win32", getwindowsversion=lambda: version))
    check = capture.wgc_supported.__wrapped__
    assert not check()
    query.assert_not_called()
    version.build = 18362
    assert check()
    query.return_value = False
    assert not check()


def test_backend_fixed_for_run(tmp_path, monkeypatch):
    monkeypatch.setattr(capture, "wgc_supported", lambda: True)
    platform = object.__new__(WindowsWindowPlatform)
    platform.frames = Mock()
    platform.frames.read.side_effect = TimeoutError("timeout")
    platform.user32 = SimpleNamespace(IsIconic=lambda _: False, IsWindowVisible=lambda _: True)
    platform._print_window = Mock(return_value=b"bgra")
    platform.configure_capture(tmp_path)
    save_application_setting(tmp_path, "capture_backend", "PrintWindow")
    with pytest.raises(WindowError, match="WGC"):
        platform.capture(1, 1, 1)
    platform._print_window.assert_not_called()
    platform.configure_capture(tmp_path)
    assert platform.capture(1, 1, 1) == b"bgra"
    platform.frames.close.assert_called_once()
    monkeypatch.setattr(capture, "wgc_supported", lambda: False)
    assert capture.select_backend("auto") == "PrintWindow"
    assert capture.select_backend("WGC") == "WGC"
    with pytest.raises(ValueError):
        save_application_setting(tmp_path, "capture_backend", "invalid")
    assert load_application_settings(tmp_path)["capture_backend"] == "PrintWindow"
