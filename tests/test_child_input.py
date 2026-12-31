"""子会话输入测试。运行 uv run pytest -q tests/test_child_input.py。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lalc.child_input import ChildInput, WindowError, system_error


def test_known_dialog_only(monkeypatch):
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    assert system_error(r"C:\Windows\SystemApps\Shell\CrossDeviceResume.exe")
    assert not system_error(r"C:\Other\SystemApps\Shell\CrossDeviceResume.exe")
    assert not system_error(r"C:\Windows\SystemApps\Shell\Steam.exe")


@pytest.mark.parametrize("interrupt", [False, True])
def test_drag_release(interrupt):
    backend = object.__new__(ChildInput)
    events = []
    backend.button = events.append
    backend.land = lambda session, pos: events.append(pos)
    backend.move_cursor = lambda x, y: events.append((x, y))

    def wait(duration, move):
        move(.5)
        if interrupt:
            raise WindowError("lost focus")

    session = SimpleNamespace(check=Mock(), emit=Mock(), _wait=wait,
                              _release=lambda release, kind: release())
    def drag():
        backend.pointer_action(session, (10, 10), (20, 30), .2, "drag")
    if interrupt:
        with pytest.raises(WindowError):
            drag()
    else:
        drag()
    assert events == [(10, 10), False, (15, 20)] + ([] if interrupt else [(20, 30)]) + [True]
    assert not session.holding


def test_covered_target():
    backend = object.__new__(ChildInput)
    backend.platform = Mock()
    backend.platform.window_info.return_value = {"foreground": True}
    backend.monitor = SimpleNamespace(target_hwnd=42)
    backend.user32 = Mock()
    backend.user32.WindowFromPoint.return_value = 7
    backend.user32.GetAncestor.return_value = 7
    with pytest.raises(WindowError, match="遮挡"):
        backend.guard((23, 25))
    backend.user32.GetAncestor.return_value = 42
    assert backend.guard((23, 25)) == 42
