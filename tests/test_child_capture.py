"""子会话取帧测试。运行 uv run pytest -q tests/test_child_capture.py。"""

from types import SimpleNamespace
import numpy as np
import pytest

from lalc import child_capture as capture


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
    reader = capture.ChildCapture(None)
    def read(hwnd):
        return reader.read(hwnd, 1, 1, lambda *args: b"gdi!")

    assert read(1) == read(1) == read(2) == b"bgra"
    now[0] = 1
    assert read(2) == read(2) == b"gdi!"
    now[0] = 32
    assert read(2) == b"bgra"
    reader.close()
    assert events == [1, "stop", 2, "stop", 2, "stop"]
