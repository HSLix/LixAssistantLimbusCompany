"""Developer GUI 的远程 MCP 管理页；审批复用现有本地对话框。"""

import json

from PySide6.QtCore import QObject, QSignalBlocker, Signal, Qt
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QMessageBox, QApplication
from qfluentwidgets import CaptionLabel, SwitchButton, BodyLabel, SubtitleLabel, PushButton, LineEdit, SpinBox, ComboBox, PlainTextEdit

from .i18n import tr
from .mcp_clients import CLIENTS, HTTP_CLIENTS, client_configuration


class RemoteMcpController(QObject):
    """窗口创建时接管审批和传输恢复，不依赖调试页是否打开。"""

    feedback_requested = Signal(object)
    page_preview_requested = Signal(object)
    manifest_switch_requested = Signal(object)

    def __init__(self, window):
        super().__init__(window)
        self.host_window = window
        self.remote = window.service.remote_mcp
        self.remote.on_feedback = self.feedback_requested.emit
        self.remote.on_page_preview = self.page_preview_requested.emit
        self.remote.on_manifest_switch = self.manifest_switch_requested.emit
        self.feedback_requested.connect(self.show_feedback)
        self.page_preview_requested.connect(self.show_page_preview)
        self.manifest_switch_requested.connect(self.show_manifest_switch)
        self.dialogs = []
        self.stdio_toggle = SwitchButton()
        self.stdio_toggle.setOnText(tr("On"))
        self.stdio_toggle.setOffText(tr("Off"))
        self.stdio_toggle.checkedChanged.connect(self.toggle_local)
        self.local_status = CaptionLabel()

    def refresh_local(self, snapshot):
        """本地开关和侧栏可在 HTTP 设置未创建时独立刷新。"""
        owner = snapshot["controller"]
        selected = self.remote.transport or self.remote.saved_transport
        available = not self.host_window.jobs and not snapshot["revoking"]
        from .run_editor import label
        with QSignalBlocker(self.stdio_toggle):
            self.stdio_toggle.setChecked(selected == "stdio")
        if selected == "http":
            note = label("请先在开发调试中关闭远程 HTTP。", "Turn off remote HTTP in Development and debugging first.")
        elif selected == "stdio" and not snapshot["enabled"] and available:
            note = label("启动失败，请关闭后重试。", "Startup failed. Turn off and retry.")
        elif selected == "stdio" and owner:
            note = label("MCP 控制中", "MCP in control")
        else:
            note = label("允许本机 AI 客户端通过 stdio 连接。", "Allow local AI clients to connect via stdio.")
        self.local_status.setText(note)
        self.stdio_toggle.setEnabled(available and selected in {"off", "stdio"})

    def restore_control(self):
        """注册审批回调后，恢复上一次已确认的接入方式。"""
        transport = self.remote.saved_transport
        if transport != "off":
            self.host_window.launch(lambda: self.remote.open(transport))

    def toggle_local(self, checked):
        """授权确认期间维持实际状态，取消或启动失败时不留下假开关。"""
        with QSignalBlocker(self.stdio_toggle):
            self.stdio_toggle.setChecked(not checked)
        self.toggle_control("stdio")

    def toggle_control(self, transport, port=None, url=None):
        """开启即授权该入口，关闭或切换前须完整收尾。"""
        if self.remote.saved_transport == transport or self.remote.transport == transport:
            self.host_window.launch(lambda: self.remote.set_transport("off"))
            return
        message = tr("Enable MCP control and restore this setting when LALC restarts? An authorized client can publish and run Python with this Windows user's permissions.")
        if QMessageBox.question(self.host_window, tr("Enable MCP control"), message) != QMessageBox.StandardButton.Yes:
            return
        def start():
            if transport == "http":
                self.remote.configure(port, url)
            self.remote.set_transport(transport)
        self.host_window.launch(start)

    def _valid_request(self, request):
        if self.host_window.closing or not self.remote.authorized or self.remote.pending_request is not request or request.done.is_set():
            request.close()
            return False
        return True

    def show_feedback(self, request):
        if not self._valid_request(request):
            return
        from .developer_gui import FeedbackDialog
        dialog = FeedbackDialog(request, self.host_window)
        self.dialogs.append(dialog)
        dialog.finished.connect(lambda: self.dialogs.remove(dialog) if dialog in self.dialogs else None)
        dialog.show()

    def show_manifest_switch(self, request):
        """每次替换均以当前目标与丢失提示取得本地答复。"""
        if not self._valid_request(request):
            return
        dialog = QMessageBox(QMessageBox.Icon.Warning, tr("Replace MCP Candidate"), request.message,
                             QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self.host_window)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        self.dialogs.append(dialog)
        def finished(result):
            request.finish("confirmed" if result == QMessageBox.StandardButton.Yes else "skipped")
            self.dialogs.remove(dialog)
        dialog.finished.connect(finished)
        dialog.show()

    def show_page_preview(self, request):
        if not self._valid_request(request):
            return
        from .page_preview import PagePreviewDialog, PageAvailabilityDialog, PageInstalledDialog
        dialog = (PageAvailabilityDialog if hasattr(request, "enabled") else PagePreviewDialog)(request, self.host_window)
        if not dialog.ready:
            request.close()
            dialog.deleteLater()
            return
        self.dialogs.append(dialog)
        def finished():
            if dialog in self.dialogs:
                self.dialogs.remove(dialog)
            if request.result and request.result.get("status") in {"installed", "availability_changed"}:
                self.host_window.page_installed_dialog = PageInstalledDialog(self.host_window)
                self.host_window.page_installed_dialog.show()
        dialog.finished.connect(finished)
        dialog.show()


class RemoteMcpPage(QWidget):
    """管理 HTTP 配置和工作台，复用窗口已注册的审批回调。"""

    def __init__(self, window, *, local_in_settings=False):
        super().__init__()
        self.host_window = window
        self.controller = window.mcp_controller
        self.remote = self.controller.remote
        self.dialogs = self.controller.dialogs
        self.feedback_requested = self.controller.feedback_requested
        self.stdio_toggle = self.controller.stdio_toggle
        self.local_status = self.controller.local_status
        self.signature = None
        self.publish_revision = None
        layout = QVBoxLayout(self)
        layout.addWidget(SubtitleLabel(tr("Remote MCP")))
        hint = BodyLabel(tr("Any MCP client → LALC workbench. Remote clients use the Tailscale HTTPS address; local clients spawn LALC's stdio entry."))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.state = BodyLabel()
        self.state.setWordWrap(True)
        self.state.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.state)
        row = QHBoxLayout()
        self.toggle = PushButton(tr("Enable MCP control"))
        self.toggle.clicked.connect(lambda: self.controller.toggle_control("http", self.port.value(), self.url.text().strip()))
        row.addWidget(self.toggle)
        if not local_in_settings:
            row.addWidget(BodyLabel(tr("Enable local stdio")))
            row.addWidget(self.stdio_toggle)
            row.addWidget(self.local_status)
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(SubtitleLabel(tr("Connection")))
        form = QFormLayout()
        self.port = SpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(self.remote.config["port"])
        self.url = LineEdit()
        self.url.setText(self.remote.config["url"])
        self.url.setPlaceholderText("https://windows.example.ts.net/mcp")
        form.addRow(tr("Local port"), self.port)
        form.addRow(tr("Tailscale HTTPS address"), self.url)
        layout.addLayout(form)
        row = QHBoxLayout()
        self.save = PushButton(tr("Save connection"))
        self.save.clicked.connect(lambda: window._interact(lambda: self.remote.configure(self.port.value(), self.url.text().strip())))
        self.token = PushButton(tr("Generate / reset connection token"))
        self.token.clicked.connect(self.reset_token)
        self.copy = PushButton(tr("Copy client configuration"))
        self.copy.clicked.connect(lambda: window._interact(self.copy_configuration))
        self.client = ComboBox()
        for key, text in CLIENTS:
            self.client.addItem(tr(text), userData=key)
        for button in (self.save, self.token, self.copy):
            row.addWidget(button)
        row.addWidget(self.client)
        row.addStretch()
        layout.addLayout(row)
        note = BodyLabel(tr("Configure Tailscale Serve once to forward HTTPS to http://127.0.0.1:<port>. The token is shown only when generated."))
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addWidget(SubtitleLabel(tr("Persistent MCP workbench")))
        self.workspace = BodyLabel()
        self.workspace.setWordWrap(True)
        self.workspace.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.workspace)
        row = QHBoxLayout()
        self.source = ComboBox()
        self.initialize = PushButton(tr("Initialize / replace Candidate"))
        self.initialize.clicked.connect(lambda: window._interact(self.initialize_workspace))
        row.addWidget(self.source, 1)
        row.addWidget(self.initialize)
        layout.addLayout(row)
        row = QHBoxLayout()
        self.pause = PushButton(tr("Pause"))
        self.pause.clicked.connect(lambda: window._interact(self.pause_run))
        self.stop = PushButton(tr("Stop"))
        self.stop.clicked.connect(lambda: window._interact(self.remote.cancel_active))
        row.addWidget(self.pause)
        row.addWidget(self.stop)
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(SubtitleLabel(tr("Recent remote operations")))
        self.records = PlainTextEdit()
        self.records.setReadOnly(True)
        layout.addWidget(self.records, 1)
        self.refresh_sources()
        self.refresh_state(window.service.status)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh_sources()

    def reset_token(self):
        if QMessageBox.question(self, tr("Reset connection token"), tr("Invalidate the old token, turn off MCP control and stop related operations?")) != QMessageBox.StandardButton.Yes:
            return
        self.host_window.launch(self.remote.reset_token, self.show_token)

    def show_token(self, token):
        # 凭据仅在显式本地对话框显示，不发送到运行日志或错误详情。
        from PySide6.QtWidgets import QDialog, QVBoxLayout
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("Connection token — shown once"))
        body = QVBoxLayout(dialog)
        field = LineEdit()
        field.setReadOnly(True)
        field.setText(token)
        body.addWidget(field)
        copy = PushButton(tr("Copy token"))
        copy.clicked.connect(lambda: QApplication.clipboard().setText(token))
        body.addWidget(copy)
        dialog.resize(620, 110)
        dialog.exec()
        field.clear()

    def copy_configuration(self):
        """按下拉选择生成片段；HTTP 客户端缺地址时报错，不落到半成品配置。"""
        client = self.client.currentData()
        url = self.remote.config["url"]
        if client in HTTP_CLIENTS and not url:
            raise ValueError(tr("Save the connection address first for HTTP clients."))
        QApplication.clipboard().setText(client_configuration(client, url=url))

    def initialize_workspace(self):
        exists = self.remote.path.exists()
        if exists and QMessageBox.question(self, tr("Replace MCP Candidate"),
                tr("Replace the unpublished Candidate and its baseline? Page drafts, published versions, Assets and operation history are retained.")) != QMessageBox.StandardButton.Yes:
            return
        identity = self.source.currentData()
        self.host_window.launch(lambda: self.remote.initialize(identity, replace=exists))

    def pause_run(self):
        service = self.host_window.service
        service.resume() if service.status["paused"] else service.pause()

    def refresh_state(self, state):
        snapshot = self.remote.snapshot()
        owner = snapshot["controller"]
        run_status = tr("Paused") if state["paused"] else tr("Running") if state["phase"] == "running" else tr("Stopped")
        self.state.setText(tr("MCP control: {0} · Controller: {1}\nRun: {2} · Operation: {3}").format(
            tr("On") if snapshot["enabled"] and snapshot["authorized"] else tr("Off"),
            (owner["label"] + " · " + owner["id"]) if owner else tr("None"),
            (str(state["run_id"]) + " · " + run_status) if state["run_id"] else tr("None"), snapshot["operation_id"] or tr("None")))
        if snapshot["failure"]:
            self.state.setText(self.state.text() + "\n" + snapshot["failure"])
        metadata = snapshot["workspace"] or {}
        from .run_log_gui import log_time
        self.workspace.setText(tr("Source Manifest: {0}\nLast published by this workbench: {1}\nCandidate may have unpublished changes.\nLast used: {2}").format(
            metadata.get("source_manifest_id", tr("Not initialized")),
            metadata.get("last_published_manifest_id") or tr("None"),
            log_time(metadata["last_used_at"]) if metadata.get("last_used_at") else tr("Never used")))
        revision = next((row.get("operation_id") for row in reversed(snapshot["recent"])
                         if row.get("tool") == "validate_and_publish"), None)
        if revision != self.publish_revision:
            self.refresh_sources()
            self.publish_revision = revision
        busy = bool(self.host_window.jobs) or bool(state.get("activity")) or state["phase"] == "running"
        selected = self.remote.transport or self.remote.saved_transport
        available = not self.host_window.jobs and not snapshot["revoking"]
        self.toggle.setText(tr("Disable remote HTTP") if selected == "http" else tr("Enable remote HTTP"))
        self.controller.refresh_local(snapshot)
        self.toggle.setEnabled(available and selected in {"off", "http"})
        for control in (self.port, self.url, self.save):
            control.setEnabled(not snapshot["enabled"] and not owner and not self.host_window.jobs)
        self.token.setEnabled(not self.host_window.jobs)
        self.source.setEnabled(not owner and not busy)
        self.initialize.setEnabled(not owner and not busy and self.source.count() > 1)
        self.pause.setText(tr("Resume") if state["paused"] else tr("Pause"))
        self.pause.setEnabled(bool(owner) and state["phase"] == "running")
        self.stop.setEnabled(bool(owner) and (state["phase"] == "running" or bool(snapshot["operation_id"])))
        self.records.setPlainText("\n".join(json.dumps(row, ensure_ascii=False) for row in snapshot["recent"][-10:]))
        return snapshot

    def refresh_sources(self):
        """只在打开页面或实际发布后刷新，运行日志通知不扫描版本目录。"""
        values = self.remote.host.manager.list_manifests()
        signature = [(row["manifest_id"], row["saved_at"]) for row in values]
        if signature != self.signature:
            selected = self.source.currentData()
            self.source.clear()
            self.source.addItem(tr("Latest published Manifest"), userData=None)
            for value in values:
                self.source.addItem(value["manifest_id"], userData=value["manifest_id"])
            self.source.setCurrentIndex(max(0, self.source.findData(selected)))
            self.signature = signature
