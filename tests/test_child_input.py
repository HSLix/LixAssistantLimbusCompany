"""子会话输入测试。运行 uv run pytest -q tests/test_child_input.py。"""

import ctypes
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lalc.child_input import ChildInput, WindowError, system_error


def test_click_waits_at_release_point_before_next_move():
    backend = object.__new__(ChildInput)
    events = []
    backend.land = lambda session, pos: events.append(pos)
    backend.button = lambda up: events.append("up" if up else "down")
    session = SimpleNamespace(check=Mock(), emit=Mock(),
                              _release=lambda release, kind: release(),
                              _wait=lambda seconds, move=None: events.append((seconds, move)))
    for point in [(10, 10), (20, 30)]:
        backend.pointer_action(session, point, point, .08, "click")
    assert events == [
        (10, 10), "down", (.08, None), "up", (.15, None),
        (20, 30), "down", (.08, None), "up", (.15, None),
    ]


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


def test_child_activation():
    from lalc.child_agent import ChildPlatform
    from lalc.windows_input import INPUT_EXTRA_INFO
    platform = object.__new__(ChildPlatform)
    platform.check_link = Mock()
    platform.window_info = Mock(return_value={"process_id": 7})
    platform._text = Mock(return_value="Shell_TrayWnd")
    platform._process_path = Mock(return_value="explorer.exe")
    user = platform.user32 = Mock()
    user.GetForegroundWindow.return_value = 11
    user.GetAsyncKeyState.return_value = 0
    events = []

    def send(count, keys, size):
        events.extend((key.ki.wVk, key.ki.dwFlags, key.ki.dwExtraInfo) for key in keys)
        return count

    user.SendInput.side_effect = send
    user.SetForegroundWindow.return_value = True
    assert not platform.try_attached_focus(42, 7, 11, lambda: False)
    assert not platform.try_attached_focus(42, 8, 11, lambda: True)
    assert not platform.try_attached_focus(42, 7, 12, lambda: True)
    assert not events
    assert platform.try_attached_focus(42, 7, 11, lambda: True)
    assert events == [(18, 0, INPUT_EXTRA_INFO), (18, 2, INPUT_EXTRA_INFO)]
    user.SetForegroundWindow.assert_called_once_with(42)


@pytest.mark.skipif(not hasattr(ctypes, "WINFUNCTYPE"), reason="Windows")
def test_background_system_dialog(monkeypatch):
    from lalc.child_input import dismiss_system_error
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    platform = Mock()
    user = platform.user32
    user.EnumWindows.side_effect = lambda visit, arg: [visit(h, arg) for h in (11, 12, 13)]
    user.IsWindowVisible.side_effect = lambda h: h != 13
    platform._text.side_effect = lambda h, fn: ("#32770" if fn is user.GetClassNameW else
        "Steam" if h == 11 else r"C:\Windows\SystemApps\Shell\CrossDeviceResume.exe")
    dismiss_system_error(platform)
    user.PostMessageW.assert_called_once_with(12, 0x10, 0, 0)
