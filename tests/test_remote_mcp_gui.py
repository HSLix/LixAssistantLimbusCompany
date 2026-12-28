"""覆盖远程 MCP 独立导航页、双窗口门控和真实本地人工审批，不运行模型。

在项目根目录运行：
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/test_remote_mcp_gui.py
"""

import time
import uuid

from test_developer_gui import gui, wait_jobs
from test_user_gui import windows
from test_page_drafts import SOURCE
from test_remote_mcp import wait_operation, perform


def setup_remote(window):
    remote = window.service.remote_mcp
    remote.initialize()
    remote.reset_token()
    remote.enabled = remote.authorized = True
    token = remote.acquire()["control_token"]
    return remote, token


def pump(app, predicate):
    deadline = time.monotonic() + 5
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    assert predicate()


def test_control_toggle_confirms_before_start_and_revokes_on_close(gui, monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtWidgets import QMessageBox
    from lalc.i18n import tr

    app, window = gui
    page = window.remote_mcp_page
    remote = page.remote
    remote.initialize()
    remote.reset_token()
    server = SimpleNamespace(should_exit=False)
    thread = SimpleNamespace(is_alive=lambda: True, join=lambda: None)
    starts = []
    def start(workbench):
        starts.append(workbench)
        return server, thread
    monkeypatch.setattr('lalc.mcp_server.start_server', start)
    answers = iter([QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])
    monkeypatch.setattr(QMessageBox, 'question', lambda *_: next(answers))

    page.toggle.click()
    assert not starts and not window.jobs and not remote.enabled and not remote.authorized
    page.toggle.click()
    wait_jobs(app, window)
    assert starts == [remote] and remote.enabled and remote.authorized
    assert page.toggle.text() == tr('Disable remote HTTP')
    assert not page.stdio_toggle.isEnabled()
    assert remote.saved_transport == "http"
    window.remote_mcp_nav.setCompacted(True)
    window.render_mcp_navigation(remote.snapshot())
    assert not window.remote_mcp_dot.isHidden()
    assert "HTTP" in window.remote_mcp_nav.toolTip()
    window.remote_mcp_nav.setCompacted(False)
    window.render_mcp_navigation(remote.snapshot())
    assert window.remote_mcp_dot.isHidden()
    assert tr("MCP is on") in window.remote_mcp_nav.text()
    remote.acquire()

    page.toggle.click()
    wait_jobs(app, window)
    assert server.should_exit and not remote.enabled and not remote.authorized and remote.owner is None
    assert page.toggle.text() == tr('Enable remote HTTP')
    assert page.stdio_toggle.isEnabled()
    assert remote.saved_transport == "off"
    assert window.remote_mcp_dot.isHidden()
    assert window.remote_mcp_nav.text() == tr("Remote MCP")


def test_separate_page_and_readonly_lab_exception(gui):
    app, window = gui
    remote, token = setup_remote(window)
    try:
        page = window.remote_mcp_page
        assert page.objectName() == "developer-remote-mcp" and window.stackedWidget.indexOf(page) >= 0
        window.render_state(window.service.status)
        assert page.toggle.isEnabled()
        assert not page.initialize.isEnabled() and not window.repair_page.send_button.isEnabled()
        assert window.capture_page.capture_button.isEnabled() and not window.capture_page.resize_button.isEnabled()
        assert window.recognition_page.capture_button.isEnabled()
        state = {**window.service.status, "phase": "running", "run_id": 1,
                 "entry": {"developer_trial": True, "remote_operation_id": str(uuid.uuid4())}}
        window.render_state(state)
        assert not window.recognition_page.capture_button.isEnabled()
        assert window.recognition_page.methods.isEnabled() and window.trial_dialog is None
        assert page.stop.isEnabled() and page.pause.isEnabled()
    finally:
        remote.close()


def test_user_settings_are_locked_and_restore_after_release(windows):
    app, coordinator, user, developer = windows
    remote, token = setup_remote(developer)
    try:
        coordinator.render_state(user.service.status)
        assert not user.start_button.isEnabled() and not user.latest_button.isEnabled()
        assert not user.user_enabled.isEnabled()
        assert all(not p.widget.isEnabled() for p in user.business_pages)
        remote.release(token)
        coordinator.render_state(user.service.status)
        assert user.user_enabled.isEnabled()
    finally:
        remote.close()


def test_remote_feedback_uses_local_dialog_and_returns_actual_answer(gui):
    app, window = gui
    remote, token = setup_remote(window)
    try:
        identity = str(uuid.uuid4())
        (remote.host.candidate / "remove_me.py").write_text("pass\n")
        remote.invoke("delete_component", {"filename": "remove_me.py", "impact": "test"}, token, identity)
        pump(app, lambda: bool(window.remote_mcp_page.dialogs))
        dialog = window.remote_mcp_page.dialogs[0]
        dialog.reply.setPlainText("确认删除 remove_me.py")
        dialog.confirm.click()
        op = wait_operation(remote, identity)
        assert op["result"]["details"]["deleted"] is True
    finally:
        remote.close()


def test_manifest_switch_returns_unseen_changes_without_dialog(gui):
    from PySide6.QtWidgets import QMessageBox

    app, window = gui
    remote, token = setup_remote(window)
    try:
        source = remote.check()["source_manifest_id"]
        draft = remote.host.candidate / "steps.total.py"
        pending = draft.read_bytes() + b"\n# unpublished\n"
        draft.write_bytes(pending)
        identity = str(uuid.uuid4())
        remote.invoke("replace_candidate", {"manifest_id": source, "reason": "重置草稿"}, token, identity)
        result = wait_operation(remote, identity)["result"]["details"]
        assert result["confirmation_required"] and "diff" not in result
        assert not window.remote_mcp_page.dialogs
        assert draft.read_bytes() == pending
    finally:
        remote.close()


def test_remote_page_preview_installs_only_the_locally_approved_snapshot(gui):
    app, window = gui
    remote, token = setup_remote(window)
    try:
        created = perform(remote, token, "page_create", {"filename": "sample.py", "source": SOURCE})
        assert not created["result"].get("isError")
        source = SOURCE.replace('"Sample"', '"Remote update"')
        updated = perform(remote, token, "page_update", {"filename": "sample.py", "source": source})
        assert not updated["result"].get("isError")
        read = remote.invoke("page_read", {"scope": "drafts", "filename": "sample.py"}, token)
        assert read["details"]["source"] == source
        identity = str(uuid.uuid4())
        remote.invoke("page_preview", {"filename": "sample.py", "summary": "Review the new page"}, token, identity)
        pump(app, lambda: bool(window.remote_mcp_page.dialogs))
        dialog = window.remote_mcp_page.dialogs[0]
        assert dialog.ready and not (remote.service.data_root / "pages/sample/page.py").exists()
        dialog.install()
        op = wait_operation(remote, identity)
        assert op["result"]["details"]["status"] == "installed"
        assert (remote.service.data_root / "pages/sample/page.py").read_text() == source
    finally:
        remote.close()


def test_local_settings_switch_confirms_initializes_and_preserves_workspace(windows, monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtWidgets import QMessageBox

    app, _, user, _ = windows
    page = user.remote_mcp_page
    switch = page.stdio_toggle
    remote = page.remote
    answers = iter([QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes,
                    QMessageBox.StandardButton.Yes])
    monkeypatch.setattr(QMessageBox, "question", lambda *_: next(answers))
    monkeypatch.setattr("lalc.mcp_server.start_server", lambda _: (
        SimpleNamespace(should_exit=False), SimpleNamespace(is_alive=lambda: True, join=lambda: None)))

    switch.toggleChecked()
    assert not switch.isChecked() and not remote.path.exists() and not user.jobs
    switch.toggleChecked()
    wait_jobs(app, user)
    assert switch.isChecked() and remote.saved_transport == "stdio" and not page.toggle.isEnabled()
    draft = remote.path / "candidate" / "draft.txt"
    draft.write_text("pending", encoding="utf8")
    switch.toggleChecked()
    wait_jobs(app, user)
    assert not switch.isChecked() and remote.saved_transport == "off" and page.toggle.isEnabled()
    switch.toggleChecked()
    wait_jobs(app, user)
    assert switch.isChecked() and draft.read_text(encoding="utf8") == "pending"
    switch.toggleChecked()
    wait_jobs(app, user)
