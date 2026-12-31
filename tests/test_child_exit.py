"""子桌面退出测试。运行 uv run pytest -q tests/test_child_exit.py，不调用实际注销。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lalc import child_desktop as desktop


@pytest.mark.parametrize("owned, connected, expected", [(11, 1, [11]), (None, 1, []), (11, 0, []), (11, 2, [])])
def test_shutdown(monkeypatch, owned, connected, expected):
    requests = []
    monkeypatch.setattr(desktop, "logoff_child", requests.append)
    panel = Mock(owned_sid=owned)
    panel.rdp.Connected = connected
    desktop.ChildDesktop.shutdown(panel)
    panel.restore_startup.assert_called_once()
    panel.release_control.assert_called_once()
    assert panel.owned_sid is None
    assert requests == expected


def test_logoff_only_current_child(monkeypatch):
    wts = Mock()
    monkeypatch.setattr(desktop, "ctypes", SimpleNamespace(WinDLL=lambda *a, **kw: wts))
    monkeypatch.setattr(desktop, "session_id", lambda: 9)
    monkeypatch.setattr(desktop, "child_id", lambda: 12)
    for sid in (None, 0, 9, 11):
        desktop.logoff_child(sid)
    wts.WTSLogoffSession.assert_not_called()
    desktop.logoff_child(12)
    wts.WTSLogoffSession.assert_called_once_with(None, 12, False)


def test_shutdown_releases_control_when_windows_refuses(monkeypatch):
    monkeypatch.setattr(desktop, "logoff_child", Mock(side_effect=OSError()))
    panel = Mock(owned_sid=11)
    panel.rdp.Connected = 1
    desktop.ChildDesktop.shutdown(panel)
    panel.rdp.Disconnect.assert_called_once()
    panel.release_control.assert_called_once()


@pytest.mark.parametrize("existing", [None, 11])
def test_only_new_connection_is_owned(monkeypatch, existing):
    from PySide6.QtWidgets import QApplication
    from lalc import child_login, child_settings

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(child_login.StartupGuard, "restore", lambda self: None)
    monkeypatch.setattr(child_login, "apply_login", lambda rdp: None)
    monkeypatch.setattr(child_settings, "selection", lambda: [])
    current = [existing]
    monkeypatch.setattr(desktop, "child_id", lambda: current[0])
    monkeypatch.setattr(desktop, "session_id", lambda: 9)
    monkeypatch.setattr(desktop, "session_active", lambda sid: sid == 11)
    monkeypatch.setattr(desktop, "logoff_child", logoff := Mock())
    panel = desktop.ChildDesktop()
    panel.timer.stop()
    panel.rdp = Mock(Connected=0)
    panel.rdp.Connect.side_effect = lambda: setattr(panel.rdp, "Connected", 1)
    monkeypatch.setattr(panel, "release_control", lambda: None)
    panel.toggle()
    current[0] = 11
    panel.refresh()
    panel.close()
    app.processEvents()
    logoff.assert_not_called()
    panel.shutdown()
    panel.shutdown()
    if existing:
        logoff.assert_not_called()
    else:
        logoff.assert_called_once_with(11)
