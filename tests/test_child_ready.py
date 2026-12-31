"""子会话就绪和超时测试。运行 uv run pytest -q tests/test_child_ready.py。"""

from types import SimpleNamespace
from unittest.mock import Mock

from lalc import child_agent
from lalc.child_desktop import ChildDesktop


def test_poll_timeout_no_duplicate_start():
    panel = SimpleNamespace(pending=True, start_deadline=100, poll_deadline=15,
                            command=Mock(), lost_agent=Mock())
    ChildDesktop.poll_status(panel, 14)
    panel.command.assert_not_called()
    panel.lost_agent.assert_not_called()
    ChildDesktop.poll_status(panel, 15)
    panel.lost_agent.assert_called_once_with("子会话状态查询超时")
    panel.poll_deadline = 0
    ChildDesktop.poll_status(panel, 16)
    panel.command.assert_called_once_with("status")
    ChildDesktop.poll_status(panel, 100)
    panel.lost_agent.assert_called_with("子会话任务准备超时")
    panel.command.assert_called_once_with("status")


def test_consecutive_frames(monkeypatch):
    monkeypatch.setattr(child_agent.time, "sleep", lambda _: None)
    platform = Mock()
    platform.window_info.return_value = dict(process_id=7, foreground=True, width=1280, height=720,
                                             visible=True, minimized=False)
    blank = bytes(1280 * 720 * 4)
    valid = b"\x00\xff\x00\x00" + blank[4:]
    platform.capture.side_effect = [valid, blank, valid, valid]
    child_agent.ChildPlatform.wait_for_frames(platform, 42, 7, Mock())
    assert platform.capture.call_count == 4
