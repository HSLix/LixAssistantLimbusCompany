"""子会话取帧测试。运行 uv run pytest -q tests/test_child_capture.py。"""

from types import SimpleNamespace
import numpy as np
import pytest

from lalc import window_capture as capture


def test_crop_client():
    data = np.arange(80, dtype=np.uint8).reshape(4, 5, 4)
    frame = SimpleNamespace(width=5, height=4, frame_buffer=data)
    rect = SimpleNamespace(left=-10, top=10, right=-5, bottom=14)
    origin = SimpleNamespace(x=-9, y=12)
    assert capture.client_pixels(frame, 3, 2, origin, [rect]) == data[2:, 1:4].tobytes()
    with pytest.raises(ValueError):
        capture.client_pixels(frame, 4, 3, origin, [rect])


def test_reuse_rebind_and_retry(monkeypatch):
    events = []
    now = [0]
    monkeypatch.setattr(capture.time, "monotonic", lambda: now[0])

    class Stream:
        def __init__(self, user, hwnd, width, height):
            events.append(hwnd)

        def read(self):
            if now[0] == 1:
                raise TimeoutError()
            return b"bgra"

        def close(self):
            events.append("stop")

    monkeypatch.setattr(capture, "WindowStream", Stream)
    reader = capture.WindowCapture(None)
    def read(hwnd):
        return reader.read(hwnd, 1, 1)

    assert read(1) == read(1) == read(2) == b"bgra"
    now[0] = 1
    with pytest.raises(TimeoutError):
        read(2)
    now[0] = 32
    assert read(2) == b"bgra"
    reader.close()
    assert events == [1, "stop", 2, "stop", 2, "stop", 2, "stop"]


def test_static_frame_and_stale_stream(monkeypatch):
    from threading import Condition
    stream = object.__new__(capture.WindowStream)
    stream.changed = Condition()
    stream.closed = False
    stream.updated = 1
    stream.result = b"static"
    monkeypatch.setattr(capture, "time", SimpleNamespace(monotonic=lambda: 1.1))
    assert stream.read() == b"static"
    stream.updated = .1
    with pytest.raises(TimeoutError):
        stream.read()


def test_background_capture_does_not_focus():
    from lalc.focused import WindowsWindowPlatform, WindowError
    platform = object.__new__(WindowsWindowPlatform)
    platform.user32 = SimpleNamespace(IsIconic=lambda hwnd: hwnd == 2, IsWindowVisible=lambda hwnd: True)
    platform.frames = SimpleNamespace(read=lambda hwnd, w, h: b"bgra")
    assert platform.capture(1, 1, 1) == b"bgra"
    with pytest.raises(WindowError, match="最小化"):
        platform.capture(2, 1, 1)


@pytest.mark.parametrize("build,cursor,border", [
    (18362, None, None), (19041, False, None), (20347, False, None), (20348, False, False),
])
def test_window_capture_options(monkeypatch, build, cursor, border):
    from unittest.mock import Mock

    factory = Mock()
    monkeypatch.setitem(capture.sys.modules, "windows_capture", SimpleNamespace(WindowsCapture=factory))
    monkeypatch.setattr(capture.sys, "getwindowsversion", lambda: SimpleNamespace(build=build), raising=False)
    capture.WindowStream(None, 42, 1280, 720)
    factory.assert_called_once_with(window_hwnd=42, cursor_capture=cursor, draw_border=border)
