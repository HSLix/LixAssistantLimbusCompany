"""子会话查询次数与缓存失效。运行 uv run pytest -q tests/test_child_cache.py。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lalc import child_agent as agent
from lalc.focused import WindowsWindowPlatform, WindowError


@pytest.fixture
def desktop(monkeypatch):
    platform = object.__new__(agent.ChildPlatform)
    platform.sid, platform.closed, platform.deadline = 7, False, 0
    state = SimpleNamespace(now=10, pid=42, foreground=8, width=1280)
    monkeypatch.setattr(agent, "time", SimpleNamespace(monotonic=lambda: state.now))
    monkeypatch.setattr(agent, "active_remote", Mock(return_value=True))
    monkeypatch.setattr(agent, "session_id", Mock(return_value=7))
    platform.renew(15)
    platform.user32 = user = Mock()
    user.IsWindow.return_value = True
    user.IsWindowVisible.return_value = True
    user.IsIconic.return_value = False
    user.GetForegroundWindow.side_effect = lambda: state.foreground

    def rect(hwnd, ref):
        ref._obj.right, ref._obj.bottom = state.width, 720
        return True

    user.GetClientRect.side_effect = rect
    user.GetWindowThreadProcessId.side_effect = lambda h, ref: setattr(ref._obj, "value", state.pid)
    identity = Mock(side_effect=lambda h: (platform.TITLE, platform.CLASS, state.pid, platform.EXECUTABLE))
    monkeypatch.setattr(WindowsWindowPlatform, "_identity", identity)
    platform.find_windows = Mock(return_value=[8])
    return platform, state, identity


def test_reuse_and_refresh(desktop):
    platform, state, identity = desktop
    for _ in range(1000):
        assert platform.target()["foreground"]
    identity.assert_called_once()
    agent.session_id.assert_called_once()
    agent.active_remote.assert_called_once()
    platform.find_windows.assert_called_once()
    state.foreground, state.width = 12, 900
    info = platform.window_info(8)
    assert not info["foreground"] and info["width"] == 900
    state.now += 2
    platform.target()
    assert platform.find_windows.call_count == identity.call_count == agent.session_id.call_count == 2


def test_reused_handle_rechecks_session(desktop):
    platform, state, identity = desktop
    platform.target()
    state.pid = 99
    agent.session_id.return_value = 3
    with pytest.raises(WindowError):
        platform.window_info(8)
    assert identity.call_count == 2
    assert platform._binding is None


def test_replacement_and_ambiguous_windows(desktop):
    platform, state, identity = desktop
    platform.target()
    platform.user32.IsWindow.side_effect = lambda h: h != 8
    platform.find_windows.return_value = [9]
    assert platform.target()["hwnd"] == 9
    assert identity.call_count == 2
    state.now += 2
    platform.find_windows.return_value = [9, 10]
    with pytest.raises(WindowError, match="2 个游戏窗口"):
        platform.target()


def test_heartbeat_revokes_cached_session(desktop):
    platform, state, identity = desktop
    platform.target()
    agent.active_remote.return_value = False
    with pytest.raises(WindowError):
        platform.renew(16)
    agent.active_remote.return_value = True
    with pytest.raises(WindowError):
        platform.target()
    with pytest.raises(WindowError):
        platform.renew(17)


def test_expired_heartbeat_cannot_renew(desktop):
    platform, state, identity = desktop
    state.now = 15
    with pytest.raises(WindowError):
        platform.renew(20)
    assert platform.closed
