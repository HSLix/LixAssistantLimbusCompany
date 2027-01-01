from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import asyncio
import threading
from datetime import datetime
from pathlib import Path

if sys.platform == "win32":
    import pywintypes

from PySide6.QtCore import QObject, Signal, Slot, Qt, QTimer, QSize, QUrl, QSignalBlocker
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QTextDocument
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QBoxLayout, QDialogButtonBox,
    QHBoxLayout,
    QVBoxLayout, QStackedWidget,
    QWidget,
    QMessageBox, QScrollArea, QFileDialog,
    QGraphicsOpacityEffect, QListWidgetItem, QSizePolicy, QFrame, QProgressBar, QTextBrowser, QLabel as NativeLabel,
)

from qfluentwidgets import (
    FluentWindow, FluentIcon, InfoBarIcon, SegmentedWidget,
    CardWidget, CaptionLabel, HorizontalSeparator, SubtitleLabel, TitleLabel, PrimaryPushButton, ListWidget, FlowLayout, SearchLineEdit,
    NavigationAvatarWidget, NavigationItemPosition,
    TransparentToolButton, ToolButton, HyperlinkButton, IconWidget, MessageBox, MessageBoxBase, StrongBodyLabel,
    CustomStyleSheet, isDarkTheme, qconfig, setCustomStyleSheet,
    BodyLabel as QLabel, PushButton as QPushButton, PlainTextEdit as QPlainTextEdit,
    ComboBox as QComboBox, SpinBox as QSpinBox, CheckBox as QCheckBox, LineEdit as QLineEdit,
)

from .i18n import display_name, tr
from .appearance import DARK_SURFACE, DARK_WINDOW, apply_appearance
from .application_settings import (DEFAULT_APPEARANCE, DEFAULT_IDLE_SECONDS, DEFAULT_OCR_BACKEND,
                                   MAX_IDLE_SECONDS, MIN_IDLE_SECONDS, load_application_settings,
                                   save_application_setting)
from .manifest_source_gui import METADATA_ROLE, NOTES_ROLE, ManifestResultDelegate, manifest_search_text
from .notifications import NotificationList

from .application import ApplicationService, StartError, default_data_root, default_candidate_root
from .errors import result_diagnostics
from .lifecycle import ApplicationLifecycle, run_application
from .framework_update import LATEST_RELEASE_URL, MIRROR_PROJECT_URL, QUARK_SHARE_URL, REPOSITORY_URL


class ReleaseAnnouncement(QTextBrowser):
    """展示 GitHub Markdown，仅由用户点击打开 HTTPS 链接。"""

    def loadResource(self, resource_type, name):
        return None

    def show_release(self, content, *, html=False):
        if html:
            self.setHtml(content)
        else:
            self.document().setMarkdown(content, QTextDocument.MarkdownFeature.MarkdownDialectGitHub |
                                        QTextDocument.MarkdownFeature.MarkdownNoHTML)


class StateBridge(QObject):
    """合并工作线程的变更通知，每百毫秒在主线程读取一次有界快照。"""

    changed = Signal(dict)
    fatal = Signal(str)

    def __init__(self, service, receiver):
        super().__init__(QApplication.instance())
        self.service = service
        self.closed = False
        self.dirty = threading.Event()
        self.run_id = None
        self.sequence = 0
        self.changed.connect(receiver)
        self.service.on_change = self.dirty.set
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.flush)
        self.timer.start()
        self.dirty.set()

    def flush(self):
        """只传新增日志；先清标记，读取期间的新事件留到下一批处理。"""
        if self.closed or not self.dirty.is_set():
            return
        self.dirty.clear()
        state = self.service.ui_snapshot(self.run_id, self.sequence)
        self.run_id, self.sequence = state["run_id"], state["last_sequence"]
        self.changed.emit(state)

    def close(self):
        """在主线程解除订阅并销毁定时器，避免退出时回调已关闭的窗口。"""
        if self.closed:
            return
        self.closed = True
        self.timer.stop()
        self.service.on_change = None
        self.changed.disconnect()
        self.deleteLater()


class SecretInputDialog(QDialog):
    """密码输入只存活于弹窗，只有非空输入可以提交。"""

    save_requested = Signal(str)

    def __init__(self, parent, title, placeholder):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMinimumWidth(340)
        layout = QVBoxLayout(self)
        self.editor = QLineEdit()
        self.editor.setEchoMode(QLineEdit.EchoMode.Password)
        self.editor.setPlaceholderText(placeholder)
        self.editor.setAccessibleName(placeholder)
        layout.addWidget(self.editor)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        save = buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setEnabled(False)
        self.editor.textChanged.connect(lambda text: save.setEnabled(bool(text.strip())))
        buttons.accepted.connect(self.submit)
        buttons.rejected.connect(self.reject)
        self.finished.connect(self.editor.clear)
        layout.addWidget(buttons)

    def submit(self):
        """直接提交和按钮提交遵守相同的非空规则。"""
        if self.editor.text().strip():
            self.save_requested.emit(self.editor.text())


def show_secret_status(label, configured):
    """用相同的短标签显示 API Key 和 CDK 是否已保存。"""
    label.setText(tr('Credential set') if configured else tr('Credential not set'))
    light, dark = (('#126442', '#e8f5ee'), ('#9de1be', '#253e33')) if configured else (
        ('#50565c', '#eceff1'), ('#c3c9d0', '#353a40'))
    CustomStyleSheet(label).setCustomStyleSheet(*(
        f'QLabel {{color: {text}; background: {background}; border-radius: 10px; padding: 2px 9px;}}'
        for text, background in (light, dark)
    )).apply(label)


class ErrorDialog(QDialog):
    """先展示错误摘要，完整脱敏详情由用户展开并可复制。"""

    def __init__(self, message: str, details: str, *, fatal: bool = False, error: bool = True, parent=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, not fatal)
        self.setWindowTitle(tr('Fatal error') if fatal else (tr('Operation failed') if error else tr('Details')))
        self.resize(600, 180)
        layout = QVBoxLayout(self)
        label = QLabel(message + ('\n' + tr('No screenshot is needed. Use “Copy error details” below to report the error.') if error else ''))
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(label)
        self.details = QPlainTextEdit()
        self.details.setPlainText(details)
        self.details.setReadOnly(True)
        layout.addWidget(self.details)
        self.details.hide()
        self.details_button = QPushButton(tr('Show error details') if error else tr('Show details'))
        self.details_button.setCheckable(True)
        def toggle_details(expanded):
            self.details.setVisible(expanded)
            self.details_button.setText((tr('Hide error details') if expanded else tr('Show error details')) if error
                                        else (tr('Hide details') if expanded else tr('Show details')))
            self.resize(760 if expanded else 600, 520 if expanded else 180)
        self.details_button.toggled.connect(toggle_details)
        layout.addWidget(self.details_button)
        copy_text = tr('Copy error details') if error else tr('Copy details')
        copy = QPushButton(copy_text)
        if error:
            style = 'QPushButton { color: #c42b1c; }'
            setCustomStyleSheet(copy, style, 'QPushButton { color: #ff9c94; }')
        self.copy_timer = QTimer(self)
        self.copy_timer.setSingleShot(True)
        self.copy_timer.setInterval(1500)
        self.copy_timer.timeout.connect(lambda: copy.setText(copy_text))
        def copy_details():
            QApplication.clipboard().setText(message + "\n\n" + details)
            copy.setText(tr('Copied successfully'))
            self.copy_timer.start()
        copy.clicked.connect(copy_details)
        layout.addWidget(copy)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)




class ElidedLabel(QLabel):
    """单行纯文本按可用宽度省略，完整内容保留给辅助功能与提示。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(self.contentsRect(), Qt.AlignmentFlag.AlignVCenter,
                         self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.contentsRect().width()))


class TaskCountSpinBox(QSpinBox):
    """沿用次数输入与范围校验，将步进按钮分置数字两侧。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        for button in (self.upButton, self.downButton):
            self.hBoxLayout.removeWidget(button)
            button.hide()
            button.deleteLater()
        self.downButton = TransparentToolButton(self)
        self.downButton.setText("−")
        self.downButton.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.upButton = TransparentToolButton(FluentIcon.ADD, self)
        self.downButton.setAccessibleName(tr('Decrease repetitions'))
        self.upButton.setAccessibleName(tr('Increase repetitions'))
        for button in (self.downButton, self.upButton):
            button.setFixedSize(28, 25)
        font = self.downButton.font()
        font.setPointSize(16)
        self.downButton.setFont(font)
        self.hBoxLayout.setContentsMargins(4, 4, 4, 4)
        self.hBoxLayout.addWidget(self.downButton)
        self.hBoxLayout.addStretch()
        self.hBoxLayout.addWidget(self.upButton)
        self.downButton.clicked.connect(self.stepDown)
        self.upButton.clicked.connect(self.stepUp)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        style = 'QSpinBox { padding-left: 36px; padding-right: 36px; }'
        setCustomStyleSheet(self, style, style)
        self.setRange(1, 2147483647)
        self.setFixedWidth(self.fontMetrics().horizontalAdvance('2147483647') + 80)
        self.valueChanged.connect(self.refresh_buttons)
        self.refresh_buttons()

    def refresh_buttons(self):
        self.downButton.setEnabled(self.value() > self.minimum())
        self.upButton.setEnabled(self.value() < self.maximum())


class MainWindow(FluentWindow):
    """通过正式 ApplicationService 启动和观察任意逻辑入口。"""

    operation_event = Signal(dict)
    feedback_requested = Signal(object)
    page_preview_requested = Signal(object)

    if sys.platform == "win32":
        def nativeEvent(self, eventType, message):
            """输入桌面暂不可访问时，让 Qt 默认处理本次窗口边框命中测试。"""
            try:
                return super().nativeEvent(eventType, message)
            except pywintypes.error as exc:
                if exc.winerror == 5 and exc.funcname == "GetCursorPos":
                    return False, 0
                raise

    def init_window_appearance(self):
        """让独立构建页面的两个窗口共用外观初始化。"""
        self.setCustomBackgroundColor("#f0f4f9", DARK_WINDOW)
        self.refresh_window_appearance()
        qconfig.themeChangedFinished.connect(self.refresh_window_appearance)

    def refresh_window_appearance(self):
        """深色窗口使用固定冷灰黑，浅色沿用 Fluent 的系统材质。"""
        mica = not isDarkTheme()
        if self.isMicaEffectEnabled() != mica:
            self.setMicaEffectEnabled(mica)
        # Fluent 在材质切换前启动的动画可能覆盖新背景。
        self.backgroundColorAni.stop()
        self.setBackgroundColor(self._normalBackgroundColor())

    def __init__(self, service: ApplicationService, lifecycle: ApplicationLifecycle | None = None,
                 *, host=None, coordinator=None) -> None:
        super().__init__()
        self.init_window_appearance()
        self.service = service
        self.lifecycle = lifecycle or ApplicationLifecycle()
        self.coordinator = coordinator
        self._pause_notice_shown = False
        self._reported_run = None
        self._fatal_reported = False
        self.trial_dialog = None
        from .developer import DeveloperHost
        from .developer_gui import SettingsPage, RepairPage
        from .run_editor import label
        self.host = host or DeveloperHost(service, default_candidate_root(service.data_root))
        self.jobs = []
        self.owns_run = False
        self.closing = False
        self.close_timer = QTimer(self)
        self.close_timer.setInterval(100)
        self.close_timer.timeout.connect(self._finish_close)
        self.setWindowIcon(QApplication.windowIcon())
        self.setWindowTitle(label("LALC — Agent（实验）", "LALC — Agent (experimental)"))
        self.resize(1150, 900)
        self.navigationInterface.setExpandWidth(220)
        root = QWidget()
        layout = QVBoxLayout(root)
        self.pages = self.stackedWidget
        self.pages.setAnimationEnabled(False)
        if coordinator is None:
            self.build_repair_settings()
        if coordinator is None:
            self.settings_page = SettingsPage(self)
            self.settings_view = QScrollArea()
            self.settings_view.setWidgetResizable(True)
            self.settings_view.setWidget(self.settings_page)
            self.settings_view.setStyleSheet('QScrollArea {border: none; background: transparent;}')
            self.settings_view.viewport().setAutoFillBackground(False)
            self.settings_page.setAutoFillBackground(False)
            self.settings_view.setObjectName("developer-settings")
        self.repair_page = RepairPage(self)
        self.operation_event.connect(self.repair_page.show_event)
        self.feedback_requested.connect(self.repair_page.show_feedback)
        self.page_preview_requested.connect(self.repair_page.show_page_preview)
        self.repair_page.setObjectName("developer-workbench")
        # 单独嵌入开发窗口时没有用户主窗口，调试工具仍由当前窗口托管。
        if coordinator is None:
            for page, icon, name in self.debug_tools():
                item = self.addSubInterface(page, icon, name)
                if page is self.remote_mcp_page:
                    self.remote_mcp_nav = item
            self.init_mcp_indicator()
        self.addSubInterface(self.repair_page, FluentIcon.CHAT, tr("Agent Workbench"))
        from .case_gui import CasePage
        self.case_page = CasePage(self)
        self.addSubInterface(self.case_page, FluentIcon.FOLDER, label("测试用例库", "Test library"))
        if coordinator is None:
            self.addSubInterface(self.runtime_view, FluentIcon.PLAY, label("AI 自动修复", "AI auto-repair"))
            self.addSubInterface(self.settings_view, FluentIcon.SETTING, label("开发与对话设置", "Development settings"))
        else:
            self.navigationInterface.addItem("shared-settings", FluentIcon.SETTING,
                label("模型设置", "Model settings"), onClick=self.open_agent_config, selectable=False)
        self.navigationInterface.expand(useAni=False)
        self.pages.currentChanged.connect(self._refresh_workbench_on_entry)
        self.widgetLayout.removeWidget(self.stackedWidget)
        layout.addWidget(self.stackedWidget, 1)
        self.notifications = NotificationList(self)
        self.widgetLayout.addWidget(root)
        self.render_state(service.status)

    def build_repair_settings(self):
        """运行修复和开发会话共用服务配置，关闭修复仍可设置模型。"""
        from .developer_gui import SettingsPage
        from .run_editor import label
        service = self.service
        if not hasattr(self, "runtime_view"):
            self.runtime_view = QScrollArea()
        self.runtime_view.setWidgetResizable(True)
        from .agent_settings import settings_document
        self.agent_controls = CardWidget()
        agent_layout = QVBoxLayout(self.agent_controls)
        agent_layout.setContentsMargins(16, 16, 16, 16)
        heading = QHBoxLayout()
        heading.addWidget(SubtitleLabel(label("AI 自动修复", "AI auto-repair")), 1)
        self.user_enabled = QCheckBox(label("启用自动修复", "Enable auto-repair"))
        self.user_enabled.setChecked(settings_document(service.data_root)["user_enabled"])
        self.user_enabled.toggled.connect(lambda _: self._interact(self.save_user_enabled))
        heading.addWidget(self.user_enabled)
        agent_layout.addLayout(heading)
        self.agent_summary = QLabel()
        agent_layout.addWidget(self.agent_summary)
        self.runtime_settings = SettingsPage(self, side="user")
        agent_layout.addWidget(self.runtime_settings)
        agent_layout.addStretch()
        self.runtime_view.setWidget(self.agent_controls)
        self.runtime_view.setObjectName("runtime-settings")
        self.runtime_view.setStyleSheet("QScrollArea {border:none;background:transparent}")
        self.runtime_view.viewport().setAutoFillBackground(False)
        notice = QLabel(label("常规恢复失败后，允许 AI 查看截图与日志、操作游戏并运行工作流代码。云端服务会接收修复所需资料。",
                             "If normal recovery fails, AI can inspect screenshots and logs, control the game and run workflow code. Cloud services receive repair context."))
        notice.setWordWrap(True)
        agent_layout.insertWidget(1, notice)

    def debug_tools(self, *, local_in_settings=False):
        """调试工具由主窗口托管，远程控制与 Agent 会话的生命周期独立。"""
        from .developer_gui import CapturePage
        from .template_match_gui import RecognitionPage
        from .remote_mcp_gui import RemoteMcpPage, RemoteMcpController
        if not hasattr(self, "mcp_controller"):
            self.mcp_controller = RemoteMcpController(self)
        self.capture_page = CapturePage(self)
        self.recognition_page = RecognitionPage(self)
        self.remote_mcp_page = RemoteMcpPage(self, local_in_settings=local_in_settings)
        self.capture_page.setObjectName("developer-capture")
        self.recognition_page.setObjectName("developer-recognition")
        self.remote_mcp_page.setObjectName("developer-remote-mcp")
        return ((self.capture_page, FluentIcon.CAMERA, tr("Capture")),
                (self.recognition_page, FluentIcon.SEARCH, tr("Recognition Lab")),
                (self.remote_mcp_page, FluentIcon.LINK, tr("Remote MCP")))

    def init_mcp_indicator(self):
        self.remote_mcp_dot = NativeLabel(self.remote_mcp_nav)
        self.remote_mcp_dot.setFixedSize(8, 8)
        self.remote_mcp_dot.move(29, 5)
        self.remote_mcp_dot.setStyleSheet('background: #d53946; border-radius: 4px;')
        self.remote_mcp_dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.navigationInterface.displayModeChanged.connect(
            lambda _: QTimer.singleShot(0, self, lambda: self.render_mcp_navigation(
                self.mcp_controller.remote.snapshot())))

    def open_agent_config(self):
        user = self.coordinator.open_window(False)
        user.switchTo(user.runtime_view)

    def save_user_enabled(self):
        from .agent_settings import settings_document, save_selection
        provider = settings_document(self.service.data_root)["user_provider"]
        save_selection(self.service.data_root, "user", provider, enabled=self.user_enabled.isChecked())
        if self.coordinator:
            self.coordinator.refresh_agent()

    def _refresh_workbench_on_entry(self, _):
        """重新进入工作台时发现其他入口新增的 Session。"""
        if self.pages.currentWidget() is self.repair_page:
            self.repair_page.request_session_refresh()

    def launch(self, operation, done=None):
        """后台服务完成清理后再恢复交互，错误保留原始异常链。"""
        from .developer_gui import Operation
        if self.jobs or self.closing:
            return
        job = Operation(operation, self)
        outcome = {}
        job.succeeded.connect(lambda value: outcome.update(value=value))
        job.failed.connect(lambda error: outcome.update(error=error))
        def finished():
            self.jobs.remove(job)
            self.render_state(self.service.status)
            if isinstance(self.coordinator, GuiCoordinator):
                self.coordinator.refresh_language_choice()
            if "error" in outcome:
                if not isinstance(outcome["error"], asyncio.CancelledError):
                    def fail():
                        raise outcome["error"]
                    self._interact(fail)
            elif done and not self.closing:
                self._interact(lambda: done(outcome.get("value")))
            job.deleteLater()
        job.finished.connect(finished)
        self.jobs.append(job)
        self.render_state(self.service.status)
        if isinstance(self.coordinator, GuiCoordinator):
            self.coordinator.refresh_language_choice()
        job.start()

    def cancel_operation(self):
        if hasattr(self, "mcp_controller") and (remote := getattr(self.service, "_remote_mcp", None)) is not None:
            remote.cancel_active()
        for job in self.jobs:
            job.cancel()
        self.render_state(self.service.status)

    def closeEvent(self, event):
        """退出等待取消、输入释放、日志和子进程清理，期间保持事件循环。"""
        remote = getattr(self.service, "_remote_mcp", None) if hasattr(self, "mcp_controller") else None
        owns_run = self.owns_run or bool(remote and remote.owner)
        active = bool(self.jobs) or (owns_run and self.service.status["phase"] == "running") or bool(remote and remote.active)
        if active:
            event.ignore()
            if not self.closing:
                answer = QMessageBox.question(self, tr('Exit'), tr('Cancel the current task and exit after releasing input and saving logs?'))
                if answer != QMessageBox.StandardButton.Yes:
                    return
                self.closing = True
                self.service.stop()
                self.cancel_operation()
                self.render_state(self.service.status)
                if hasattr(self, 'repair_page'):
                    self.repair_page.status.setText(tr('Stopping; waiting for input release, log saving and pi cleanup…'))
                self.close_timer.start()
            return
        self.close_timer.stop()
        for page in self.agent_forms():
            if page.key is not None or page.dirty:
                self._interact(page.submit)
                if page.key is not None or page.dirty:
                    event.ignore()
                    return
        event.accept()
        if self.coordinator is not None:
            self.coordinator.closed(self)

    def agent_forms(self):
        return tuple(getattr(self, name) for name in ("settings_page", "runtime_settings") if name in vars(self))

    def _finish_close(self):
        remote = getattr(self.service, "_remote_mcp", None) if hasattr(self, "mcp_controller") else None
        owns_run = self.owns_run or bool(remote and remote.owner)
        if not self.jobs and not (remote and remote.active) and (not owns_run or self.service._thread is None or not self.service._thread.is_alive()):
            self.close()

    def shutdown(self):
        """事件循环退出后的最终兜底；正常关闭已在响应式等待中完成清理。"""
        self.service.stop()
        self.cancel_operation()
        for job in self.jobs:
            job.wait()
        self.service.shutdown()

    def _interact(self, operation, *, secrets=()) -> None:
        """交互层统一接住操作错误，记录原始异常并允许修正后继续操作。"""

        try:
            operation()
        except Exception as error:
            from .agent_diagnostics import error_details, details_text
            from .agent_repair import RepairLog
            settings_page = getattr(self, "settings_page", None)
            if hasattr(self, "runtime_view") and self.pages.currentWidget() is self.runtime_view:
                settings_page = self.runtime_settings
            keys = {*secrets, *self.host.secrets.values(), *(form.pending_key() for form in self.agent_forms())} - {None, ""}
            workbench = getattr(self, "repair_page", None)
            conversation = workbench.host.conversation if workbench and workbench.session else self.host.conversation
            if conversation:
                keys.update(conversation.log.keys)
            page = self.pages.currentWidget() if hasattr(self, "pages") else None
            if settings_page and page in (getattr(self, "settings_view", None), getattr(self, "runtime_view", None)):
                page = settings_page
            panel = getattr(page, "diagnostics", None)
            log = conversation.log if page is not None and page is getattr(self, "repair_page", None) and conversation else None
            if (panel or page is settings_page) and log is None:
                log = RepairLog(self.service.data_root, category="agent-diagnostics")
                log.keys.update(keys)
                from .agent_history import record_observation
                record_observation(log, self.service.data_root, "diagnostic:gui_error", "Agent settings error")
            context = {"log_path": str(log.path)} if log else {}
            value = error_details(error, "interaction", context, keys)
            if isinstance(error, StartError):
                from .agent_diagnostics import redact
                value["related_errors"] = redact(error.errors, keys)
            self.service.logger.error("Interaction failed: %s", value)
            if log:
                log.record({"type": "gui_error", **value})
            if panel:
                panel.add_error(value)
            ErrorDialog(value["message"], details_text(value), parent=self).open()

    @Slot(str)
    def fatal_error(self, details: str) -> None:
        """GUI 主线程显示致命错误；关闭后退出，禁止继续运行。"""

        if self._fatal_reported:
            return
        self._fatal_reported = True
        self.setEnabled(False)
        if self.service._gate is not None:
            self.service._gate.stop()
        self.lifecycle.present_fatal(details)

    @Slot(dict)
    def render_state(self, state: dict) -> None:
        trial = bool((state.get("entry") or {}).get("developer_trial"))
        remote_trial = bool((state.get("entry") or {}).get("remote_operation_id"))
        if remote_trial and hasattr(self, "mcp_controller") and state["phase"] == "running":
            self.owns_run = True
        if (trial or self.owns_run) and not remote_trial and state["phase"] == "running":
            self.owns_run = True
            if self.trial_dialog is None:
                from .developer_gui import TrialDialog
                self.trial_dialog = TrialDialog(self.service, self)
                self.trial_dialog.show()
            self.trial_dialog.render(state)
        elif self.trial_dialog is not None:
            self.trial_dialog.done(QDialog.DialogCode.Accepted)
            self.trial_dialog.deleteLater()
            self.trial_dialog = None
        if state["phase"] == "finished":
            if self.owns_run and not trial:
                result = state.get("result") or {}
                self.notifications.notify_result(result, disk=self.service.data_root.drive)
            self.owns_run = False
            result = state.get("result") or {}
            if result.get("fatal"):
                self.fatal_error(result_diagnostics(result))
        busy = state["phase"] == "running" or bool(state.get("activity")) or bool(self.jobs) or self.closing
        controlled = bool(state.get("remote_control"))
        if hasattr(self, "settings_page"):
            self.settings_page.render(busy or controlled)
        self.repair_page.render(busy or controlled)
        if "runtime_settings" in vars(self):
            self.runtime_settings.render(busy or controlled)
            self.user_enabled.setEnabled(not controlled)
        self.render_debug(state)

    def render_debug(self, state):
        if not hasattr(self, "mcp_controller"):
            return
        if "remote_mcp_page" not in vars(self):
            snapshot = self.mcp_controller.remote.snapshot()
            self.mcp_controller.refresh_local(snapshot)
            self.render_mcp_navigation(snapshot)
            return
        busy = (state["phase"] == "running" or bool(state.get("activity")) or bool(self.jobs)
                or self.closing or hasattr(self, "editor") and self.editor.child_busy)
        controlled = bool(state.get("remote_control"))
        self.capture_page.render(busy)
        self.capture_page.resize_button.setEnabled(not busy and not controlled)
        self.recognition_page.render(bool(self.jobs) or self.closing if controlled else busy)
        if controlled:
            self.recognition_page.capture_button.setEnabled(not busy)
        self.render_mcp_navigation(self.remote_mcp_page.refresh_state(state))

    def render_mcp_navigation(self, snapshot):
        """用当前授权服务状态更新开发者侧栏提示。"""
        name = getattr(self, "debug_title", tr('Remote MCP'))
        active = snapshot['enabled'] and snapshot['authorized'] and not snapshot['revoking']
        self.remote_mcp_nav.setText(f'{name} · {tr("MCP is on")}' if active else name)
        self.remote_mcp_dot.setVisible(active and self.remote_mcp_nav.isCompacted)
        tooltip = f'{name} · {tr("Off")}'
        if active:
            transport = self.mcp_controller.remote.transport
            state = tr('Connected') if snapshot['controller'] else tr('Standing by')
            tooltip = f'{name} · {("HTTP" if transport == "http" else "stdio")} · {state}'
        self.remote_mcp_nav.setToolTip(tooltip)
        self.remote_mcp_nav.setAccessibleName(self.remote_mcp_nav.text())


class ApplicationSettingRow(QWidget):
    """将标题、说明和控件保持在同一行，窄窗口中顺序堆叠。"""

    def __init__(self, title: str, control: QWidget, description: CaptionLabel | None = None):
        super().__init__()
        self.row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.row.setContentsMargins(0, 6, 0, 6)
        self.row.setSpacing(16)
        copy = QVBoxLayout()
        copy.setSpacing(3)
        label = StrongBodyLabel(title)
        label.setWordWrap(True)
        copy.addWidget(label)
        if description is not None:
            description.setWordWrap(True)
            description.setTextColor("#5b5b5b", "#c5ced7")
            copy.addWidget(description)
        self.row.addLayout(copy, 1)
        control.setFixedWidth(160)
        self.row.addWidget(control, alignment=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = event.size().width() < 460
        self.row.setDirection(QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight)
        self.row.setSpacing(8 if narrow else 16)


def resource_migration_dialog(operation):
    """不可中途取消目录提交。后台操作结束后再构建正式页面。"""
    from PySide6.QtCore import QThread
    from PySide6.QtWidgets import QDialog, QProgressBar
    from .run_editor import label

    class Migration(QThread):
        error = None
        result = None

        def run(self):
            try:
                self.result = operation()
            except BaseException as exc:
                self.error = exc

    class Progress(QDialog):
        def reject(self):
            if worker.isFinished():
                super().reject()

    worker = Migration()
    dialog = Progress()
    dialog.setWindowTitle(label("资源迁移", "Resource migration"))
    dialog.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
    box = QVBoxLayout(dialog)
    box.setContentsMargins(24, 20, 24, 20)
    box.addWidget(QLabel(label("正在迁移资源，请稍候…", "Migrating resources. Please wait…")))
    bar = QProgressBar()
    bar.setRange(0, 0)
    box.addWidget(bar)
    dialog.setMinimumWidth(350)
    worker.finished.connect(dialog.accept)
    app = QApplication.instance()
    quit_on_close = app.quitOnLastWindowClosed()
    app.setQuitOnLastWindowClosed(False)
    try:
        worker.start()
        dialog.exec()
    finally:
        worker.wait()
        app.setQuitOnLastWindowClosed(quit_on_close)
        dialog.deleteLater()
    if worker.error is not None:
        raise worker.error
    return worker.result


class _DeferredControl:
    """直接访问控件和点击导航共用构造入口，创建后由普通实例属性接管。"""

    def __init__(self, build):
        self.build = build

    def __set_name__(self, owner, name):
        self.name = name

    def __get__(self, window, owner):
        if window is None:
            return self
        getattr(window, self.build)()
        return vars(window)[self.name]


class UserWindow(MainWindow):
    """用户只选择 Default 并运行其唯一 Plan；普通配置不占用游戏。"""

    debug_stack = _DeferredControl("_ensure_debug")
    debug_tabs = _DeferredControl("_ensure_debug")
    logs_button = _DeferredControl("_ensure_debug")
    capture_page = _DeferredControl("_ensure_debug")
    recognition_page = _DeferredControl("_ensure_debug")
    remote_mcp_page = _DeferredControl("_ensure_debug")
    runtime_settings = _DeferredControl("_ensure_repair")
    agent_controls = _DeferredControl("_ensure_repair")
    user_enabled = _DeferredControl("_ensure_repair")
    agent_summary = _DeferredControl("_ensure_repair")
    appearance_choice = _DeferredControl("_ensure_general")
    language_choice = _DeferredControl("_ensure_general")
    copy_local_mcp_prompt = _DeferredControl("_ensure_general")
    capture_backend_choice = _DeferredControl("_ensure_general")
    ocr_backend_choice = _DeferredControl("_ensure_general")
    ocr_backend_status = _DeferredControl("_ensure_general")
    input_idle_seconds = _DeferredControl("_ensure_general")
    steam_directory = _DeferredControl("_ensure_general")
    reload_button = _DeferredControl("_ensure_general")
    mirror_cdk_row = _DeferredControl("_ensure_general")
    mirror_cdk_status = _DeferredControl("_ensure_general")
    set_cdk_button = _DeferredControl("_ensure_general")
    clear_cdk_button = _DeferredControl("_ensure_general")
    network_card = _DeferredControl("_ensure_general")
    network_toggle = _DeferredControl("_ensure_general")
    network_run = _DeferredControl("_ensure_general")
    network_result = _DeferredControl("_ensure_general")
    export_logs = _DeferredControl("_ensure_general")
    limit_logs = _DeferredControl("_ensure_general")
    cleanup_button = _DeferredControl("_ensure_general")
    news_button = _DeferredControl("_ensure_general")
    sharing_buttons = _DeferredControl("_ensure_general")
    llc_info = _DeferredControl("_ensure_general")
    llc_sync = _DeferredControl("_ensure_general")
    llc_toolbox = _DeferredControl("_ensure_general")
    data_maintenance = _DeferredControl("_ensure_cleanup")
    cleanup_dialog = _DeferredControl("_ensure_cleanup")
    log_page = _DeferredControl("_ensure_logs")
    log_tabs = _DeferredControl("_ensure_logs")
    log_stack = _DeferredControl("_ensure_logs")
    log_cleanup = _DeferredControl("_ensure_logs")
    log_dialog = _DeferredControl("_ensure_logs")
    daily_viewer = _DeferredControl("_ensure_logs")
    run_log_toggle = _DeferredControl("_ensure_logs")

    releases_checked = Signal(object)
    framework_download_progress = Signal(str, object, object)

    def __init__(self, service, lifecycle=None, *, host, coordinator):
        # 共用窗口清理/后台操作和脱敏错误处理，用户页面独立构建。
        FluentWindow.__init__(self)
        self.init_window_appearance()
        self.service, self.host, self.coordinator = service, host, coordinator
        self.feedback_requested.connect(self.show_runtime_feedback)
        service.on_runtime_feedback = self.feedback_requested.emit
        service.agent_secrets = host.secrets
        self.lifecycle = lifecycle or ApplicationLifecycle()
        self.jobs = []
        self.owns_run = False
        self.closing = False
        self._reported_run = None
        self._fatal_reported = False
        self.trial_dialog = None
        self.close_timer = QTimer(self)
        self.close_timer.setInterval(100)
        self.close_timer.timeout.connect(self._finish_close)
        self.setWindowTitle("LALC")
        self.setWindowIcon(QApplication.windowIcon())
        self.resize(1100, 800)
        self.navigationInterface.setExpandWidth(220)
        self.pages = self.stackedWidget
        self.pages.setAnimationEnabled(False)
        dashboard = QWidget()
        dashboard.setObjectName("dashboard")
        dash = QHBoxLayout(dashboard)
        execution = CardWidget()
        left = QVBoxLayout(execution)
        left.setContentsMargins(20, 20, 20, 20)
        left.setSpacing(12)
        dash.addWidget(execution, 1)
        self.execution_card = execution
        left.addWidget(TitleLabel(tr('Execution')))
        version = CardWidget()
        version_layout = QVBoxLayout(version)
        version_layout.setContentsMargins(16, 16, 16, 16)
        manifest_heading = QHBoxLayout()
        manifest_heading.addWidget(QLabel(tr('Manifest')), 1)
        self.manifest_button = QPushButton(tr('Version history…'))
        self.manifest_button.clicked.connect(self.choose_manifest)
        manifest_heading.addWidget(self.manifest_button)
        version_layout.addLayout(manifest_heading)
        self.manifest_label = ElidedLabel()
        version_layout.addWidget(self.manifest_label)
        self.manifest_notes = ElidedLabel()
        version_layout.addWidget(self.manifest_notes)
        self.latest_card = QFrame()
        self.latest_card.setObjectName('manifest-update')
        CustomStyleSheet(self.latest_card).setCustomStyleSheet(*(
            f'QFrame#manifest-update {{background-color: {color}; border-radius: 6px;}}'
            for color in ('#f3f3f3', DARK_SURFACE)
        )).apply(self.latest_card)
        latest_layout = QHBoxLayout(self.latest_card)
        latest_layout.setContentsMargins(12, 8, 12, 8)
        latest_text = QVBoxLayout()
        latest_text.setSpacing(2)
        self.latest_label = QLabel()
        self.latest_label.setTextFormat(Qt.TextFormat.PlainText)
        self.latest_label.setWordWrap(True)
        self.latest_label.setMinimumWidth(0)
        self.latest_notes = ElidedLabel()
        latest_text.addWidget(self.latest_label)
        latest_text.addWidget(self.latest_notes)
        latest_layout.addLayout(latest_text, 1)
        self.latest_button = PrimaryPushButton(tr('Use latest version'))
        self.latest_button.clicked.connect(lambda: self._interact(self.select_latest_manifest))
        latest_layout.addWidget(self.latest_button)
        version_layout.addWidget(self.latest_card)
        from .user_pages import UserSettings, discover_pages
        if coordinator.page_state is None:
            from .migrations import migrate_resources
            from .run_editor import label as run_label
            try:
                notice = migrate_resources(host.manager, progress=resource_migration_dialog)
            except Exception as error:
                notice = run_label("资源迁移未完成，请检查资源。", "Resource migration incomplete. ") + str(error)
            store = UserSettings(service.data_root)
            pages, errors = discover_pages(service.data_root / "pages", store)
            if notice:
                errors.append(notice)
            coordinator.page_state = (store, pages, errors)
            coordinator.page_settings_changes = service.status.get("invalidated_page_settings", {})
        self.page_store, self.business_pages, self.page_errors = coordinator.page_state
        self.warning_history = coordinator.warning_history
        self.current_manifest_id = None
        self.current_supported = ()
        self.plan_tasks = ()
        self.task_rows = {}
        self.warning_button = TransparentToolButton(FluentIcon.INFO)
        self.warning_button.setIconSize(QSize(16, 16))
        self.warning_button.setFixedSize(28, 28)
        warning_opacity = QGraphicsOpacityEffect(self.warning_button)
        warning_opacity.setOpacity(0.7)
        self.warning_button.setGraphicsEffect(warning_opacity)
        self.warning_button.setAccessibleName(tr('Task and page notices'))
        self.warning_button.clicked.connect(self.show_warnings)
        self.warning_button.hide()
        task_heading = QHBoxLayout()
        task_heading.addWidget(SubtitleLabel(tr('Task Repetitions')), 1)
        left.addLayout(task_heading)
        self.task_warning = QLabel()
        self.task_warning.setWordWrap(True)
        self.task_warning.setTextFormat(Qt.TextFormat.PlainText)
        self.task_warning.hide()
        left.addWidget(self.task_warning)
        if self.warning_history:
            self.add_warning(self.warning_history[0])
        self.task_scroll = QScrollArea()
        self.task_scroll.setWidgetResizable(True)
        self.task_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.task_list = QWidget()
        self.task_list.setObjectName("task-list")
        self.task_layout = QVBoxLayout(self.task_list)
        self.task_scroll.setWidget(self.task_list)
        self.task_scroll.setStyleSheet("QScrollArea {border: none; background: transparent;} QWidget#task-list {background: transparent;}")
        left.addWidget(self.task_scroll, 1)
        self.agent_status = QPushButton()
        self.agent_status.clicked.connect(lambda: self._interact(self.open_developer))
        self.start_hint = QLabel()
        self.start_hint.setWordWrap(True)
        left.addWidget(self.start_hint)
        self.start_button = PrimaryPushButton(tr('Start Plan'))
        self.start_button.clicked.connect(lambda: self._interact(self.start_plan))
        left.addWidget(self.start_button)
        self.notifications = NotificationList(self)
        from .run_editor import RunEditor, label as run_label
        self.updates_title = run_label("公告与更新", "News and updates")
        update_content = QWidget()
        information = QHBoxLayout(update_content)
        information.setSpacing(12)
        from .framework_update import installed_build, installed_variant, REQUIRED_FILES
        self.framework_build = installed_build()
        application_dir = Path(sys.executable).parent
        packaged = getattr(sys, 'frozen', False)
        self.framework_variant = installed_variant(application_dir) if packaged else 'without-agent'
        self.can_install_update = (sys.platform == 'win32' and packaged
                                   and all((application_dir / name).is_file() for name in REQUIRED_FILES))
        self.release_status = None
        self.checking_releases = False
        self.update_workspace = None
        self.releases_checked.connect(self.show_framework_releases)
        self.framework_download_progress.connect(self.show_framework_download_progress)
        self.announcement = ReleaseAnnouncement()
        self.announcement.setOpenLinks(False)
        self.announcement.setFrameShape(QFrame.Shape.NoFrame)
        self.announcement.setStyleSheet("QTextBrowser {background: transparent; border: none;}")
        self.announcement.anchorClicked.connect(lambda url: QDesktopServices.openUrl(url) if url.scheme() == 'https' else None)
        self.announcement.setPlaceholderText(tr('No release announcement available.'))
        self.announcement.setMinimumWidth(300)
        view_release = QPushButton(tr('View latest GitHub Release'))
        view_release.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(LATEST_RELEASE_URL)))
        disclaimer = QLabel(
            tr('LALC is free and open-source software for learning and discussion. If you paid for LALC, please request a refund.') + '\n' +
            tr('The app icon was sourced online and is excluded from the AGPL license. If it infringes your rights, please contact the author to have it removed.') + '\n' +
            tr('Project repository: {0}').format(REPOSITORY_URL))
        disclaimer.setObjectName('software-disclaimer')
        disclaimer.setTextFormat(Qt.TextFormat.PlainText)
        disclaimer.setWordWrap(True)
        self.framework_version = QLabel(tr('Installed framework version: {0}').format(self.framework_build['version'] or '—'))
        if packaged:
            build_type = tr('Bundled with Agent') if self.framework_variant == 'with-agent' else tr('Without bundled Agent')
        else:
            build_type = tr('Running from source')
        framework_build_type = QLabel(tr('Build type: {0}').format(build_type))
        self.framework_status = QLabel()
        self.framework_status.setWordWrap(True)
        self.check_update_button = QPushButton(tr('Check for updates'))
        self.check_update_button.clicked.connect(self.check_framework_releases)
        self.update_button = PrimaryPushButton(tr('Update'))
        self.update_button.setEnabled(False)
        self.update_button.hide()
        self.update_button.clicked.connect(lambda: self._interact(self.apply_updates))
        self.resource_status = QLabel()
        self.resource_status.setTextFormat(Qt.TextFormat.PlainText)
        self.resource_status.setWordWrap(True)
        self.resource_button = QPushButton(tr('Download and preview'))
        self.resource_preview_again = QPushButton(tr('Preview again'))
        for button in (self.resource_button, self.resource_preview_again):
            button.clicked.connect(lambda: self._interact(self.open_resource_update))
        self.framework_progress = QProgressBar()
        self.framework_progress.setTextVisible(False)
        self.framework_progress.setFixedHeight(5)
        self.framework_progress.hide()
        updates = CardWidget()
        updates.setObjectName('version-updates')
        update_layout = QVBoxLayout(updates)
        update_layout.setContentsMargins(20, 20, 20, 20)
        self.update_heading = SubtitleLabel(self.updates_title)
        update_layout.addWidget(self.update_heading)
        self.mirror_icon = QIcon(str(Path(__file__).with_name('mirror_chyan.png')))
        self.mirror_settings_button = QPushButton(self.mirror_icon, tr('Set up MirrorChyan'))
        self.mirror_settings_button.setObjectName('mirror-cdk-shortcut')
        self.mirror_settings_button.clicked.connect(self.open_mirror_settings)
        quark = ToolButton(FluentIcon.CLOUD)
        quark.setObjectName('quark-drive')
        quark.setToolTip(tr('Quark Drive'))
        quark.setAccessibleName(quark.toolTip())
        quark.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(QUARK_SHARE_URL)))
        github = ToolButton(FluentIcon.GITHUB)
        github.setObjectName('github-repository')
        github.setToolTip(tr('GitHub repository'))
        github.setAccessibleName(github.toolTip())
        github.clicked.connect(self.open_repository)
        self.auto_approve = QCheckBox(run_label("自动审批冲突项", "Automatically approve conflicts"))
        self.auto_approve.setChecked(True)
        self.approval_hint = CaptionLabel(run_label("允许替换冲突素材和技能、安装或替换扩展页面。保留本地配置。",
            "Replace conflicting assets and skills, install or replace extension pages. Keep local settings."))
        self.approval_hint.setWordWrap(True)
        self.auto_approve.toggled.connect(self.approval_hint.setVisible)
        self.auto_approve.setToolTip(run_label("取消勾选后，先查看资源包再自行选择导入项。",
                                              "Clear to review and select resources before importing."))
        self.framework_update_badge = QLabel(tr('Update available'))
        self.resource_update_badge = QLabel(tr('Update available'))
        for icon, title, labels, buttons, badge in (
            (FluentIcon.APPLICATION, tr('Framework'),
             (self.framework_version, framework_build_type, self.framework_status, self.framework_progress),
             (), self.framework_update_badge),
            (FluentIcon.FOLDER, tr('Official resource package'), (self.resource_status,),
             (self.resource_button, self.resource_preview_again), self.resource_update_badge),
        ):
            divider = QFrame()
            divider.setFrameShape(QFrame.Shape.HLine)
            divider.setFixedHeight(1)
            setCustomStyleSheet(divider, 'QFrame {background:#e5e5e5; border:0;}', 'QFrame {background:#444; border:0;}')
            update_layout.addWidget(divider)
            row = QHBoxLayout()
            symbol = IconWidget(icon)
            symbol.setFixedSize(18, 18)
            row.addWidget(symbol, alignment=Qt.AlignmentFlag.AlignTop)
            details = QVBoxLayout()
            title_row = QHBoxLayout()
            title_row.addWidget(StrongBodyLabel(title))
            setCustomStyleSheet(
                badge, 'QLabel {background:#e4f4f2; color:#005f59; border-radius:7px; padding:2px 6px;}',
                'QLabel {background:#15433f; color:#b4eee8; border-radius:7px; padding:2px 6px;}')
            title_row.addWidget(badge)
            title_row.addStretch()
            details.addLayout(title_row)
            for label in labels:
                details.addWidget(label)
            row.addLayout(details, 1)
            for button in buttons:
                details.addWidget(button, alignment=Qt.AlignmentFlag.AlignLeft)
            update_layout.addLayout(row)
        self.framework_update_badge.hide()
        self.framework_target = self.newest = None
        self.resource_pending = False
        self.render_resource_update()
        update_layout.addWidget(self.auto_approve)
        update_layout.addWidget(self.approval_hint)
        update_layout.addStretch()
        actions = QHBoxLayout()
        actions.addWidget(self.update_button, 1)
        actions.addWidget(self.check_update_button)
        update_layout.addLayout(actions)
        update_layout.addWidget(HorizontalSeparator())
        auto = QHBoxLayout()
        auto.addWidget(StrongBodyLabel(run_label("一键更新", "Automatic")))
        auto.addWidget(self.mirror_settings_button)
        auto.addWidget(github)
        github.setToolTip("GitHub")
        update_layout.addLayout(auto)
        sources = CaptionLabel(run_label("优先使用已配置的 MirrorChyan，否则使用 GitHub。",
                                         "Prefer configured MirrorChyan, falling back to GitHub."))
        sources.setWordWrap(True)
        update_layout.addWidget(sources)
        manual = QHBoxLayout()
        manual.addWidget(StrongBodyLabel(run_label("手动更新", "Manual")))
        manual.addWidget(quark)
        manual.addWidget(QLabel(tr("Quark Drive")))
        manual.addStretch()
        update_layout.addLayout(manual)
        notes = CardWidget()
        note_layout = QVBoxLayout(notes)
        note_layout.setContentsMargins(20, 20, 20, 20)
        note_layout.addWidget(SubtitleLabel(tr('Announcements')))
        note_layout.addWidget(self.announcement, 1)
        note_layout.addWidget(view_release)
        information.addWidget(updates, 1)
        information.addWidget(notes, 1)
        self.updates_dialog = self.tool_dialog(self.updates_title, update_content, 950, 690, scroll=True)
        self.notice_timer = QTimer(self)
        self.notice_timer.setInterval(750)
        self.notice_timer.timeout.connect(self.maybe_show_release)
        self.auto_approve.hide()
        self.approval_hint.hide()
        disclaimer_title = run_label("软件声明", "Disclaimer")
        self.disclaimer_dialog = self.tool_dialog(disclaimer_title, disclaimer, 510, 210)
        self.editor = RunEditor(self)
        from .llc_gui import LanguageControl
        self.llc = LanguageControl(self)
        dash.addWidget(self.editor, 1)
        self.navigationInterface.addItemHeader(tr('GENERAL'))
        self.addSubInterface(dashboard, FluentIcon.HOME, run_label("运行", "Run"))
        left.insertWidget(1, version)
        self.version_summary = QLabel()
        self.version_summary.setWordWrap(True)
        self.settings_update = QPushButton(FluentIcon.SYNC, tr("Check for updates"))
        self.settings_update.clicked.connect(self.settings_update_clicked)
        from .home_version import VersionPolicy
        self.policy = VersionPolicy(self)
        self.inline_run = False
        self.running_sequence = None
        from .agent_settings import secret_path
        from .framework_update import CDK_SECRET
        self.mirror_cdk_saved = secret_path(service.data_root, CDK_SECRET).is_file()
        self.show_mirror_cdk_state()
        from .remote_mcp_gui import RemoteMcpController
        self.mcp_controller = RemoteMcpController(self)
        self.debug_page = QScrollArea()
        self.debug_page.setObjectName("developer-debug")
        self.debug_page.setWidgetResizable(True)
        self.debug_page.setFrameShape(QFrame.Shape.NoFrame)
        self.debug_title = run_label("开发调试", "Development and debugging")
        self.remote_mcp_nav = self.addSubInterface(self.debug_page, FluentIcon.CODE, self.debug_title)
        self.init_mcp_indicator()
        self.runtime_view = QScrollArea()
        self.runtime_view.setObjectName("runtime-settings")
        self.general_settings = QScrollArea()
        self.general_settings.setObjectName("general-settings")
        self.agent_title = run_label("Agent（实验）", "Agent (experimental)")
        self.agent_status.setText(self.agent_title)
        self.agent_status.setParent(self.general_settings)
        self.version_summary.setParent(self.general_settings)
        self.settings_update.setParent(self.general_settings)
        self.mcp_controller.stdio_toggle.setParent(self.general_settings)
        self.mcp_controller.local_status.setParent(self.general_settings)
        self.addSubInterface(self.runtime_view, FluentIcon.PLAY, run_label("AI 自动修复", "AI auto-repair"))
        self.addSubInterface(self.general_settings, FluentIcon.SETTING, tr('General Settings'))
        self.pages.currentChanged.connect(self._load_current_page)
        self.navigationInterface.addSeparator()
        self.navigationInterface.addItemHeader(tr('WORKFLOW SETTINGS'))
        for page in self.business_pages:
            page.widget.setObjectName(page.page_id)
            if page.page_id in ("limbus.network", "luxcavation.settings"):
                page.widget.hide()
                continue
            name = run_label("镜牢通用设置", "Mirror settings") if page.page_id == "mirror.settings" else page.name
            self.addSubInterface(page.widget, page.icon or FluentIcon.APPLICATION, name)
        for key, icon, title, action in (
            ('release-news', FluentIcon.INFO, self.updates_title, self.open_updates),
            ('disclaimer', FluentIcon.DOCUMENT, disclaimer_title, lambda: self.present(self.disclaimer_dialog)),
        ):
            self.navigationInterface.addItem(key, icon, title, onClick=action, selectable=False,
                                             position=NavigationItemPosition.BOTTOM, tooltip=title)
        self.news_item = self.navigationInterface.widget('release-news')
        self.refresh_release_notice()
        self.navigationInterface.addItem('easter-egg', FluentIcon.CERTIFICATE, tr('Easter egg'),
                                         onClick=self.show_easter_egg, selectable=False,
                                         position=NavigationItemPosition.BOTTOM, tooltip=tr('Easter egg'))
        self.navigationInterface.addItem('discord', FluentIcon.CHAT, 'Discord',
                                         onClick=lambda: QDesktopServices.openUrl(QUrl('https://discord.gg/bVzCuBU4bC')),
                                         selectable=False, position=NavigationItemPosition.BOTTOM)
        self.navigationInterface.addWidget('author-avatar', NavigationAvatarWidget('陆爻齐-LuYaoQi', str(Path(__file__).with_name('MagicGirl.png'))),
                                           onClick=self.show_author_support, position=NavigationItemPosition.BOTTOM, tooltip=tr('Support the author'))
        for error in self.page_errors:
            self.add_warning(error)
            self.notifications.notify(tr('External page failed to load'), self.clean_details(error))
        self.navigationInterface.expand(useAni=False)
        self.manifest_timer = QTimer(self)
        self.manifest_timer.setInterval(2000)
        self.manifest_timer.timeout.connect(self.refresh_manifest_card)
        self.manifest_timer.start()
        self.render_state(service.status)
        state = service.status
        if (self.latest_manifest_id and not state.get("remote_control") and not state.get("activity")
                and state["phase"] != "running" and self.current_manifest_id != (self.policy.pin or self.latest_manifest_id)):
            self._interact(self.policy.resolve)

    def _load_current_page(self, index):
        """导航保留稳定的路由和顺序，只在首次进入时创建内容。"""
        page = self.pages.currentWidget()
        if page is self.general_settings:
            self._ensure_general()
        elif page is self.debug_page:
            self._ensure_debug()
        elif page is self.runtime_view:
            self._ensure_repair()

    def _ensure_debug(self):
        if self.debug_page.widget() is not None:
            return
        from .run_editor import label as run_label
        debug_tools = self.debug_tools(local_in_settings=True)
        content = QWidget()
        self.debug_page.setWidget(content)
        content.setAutoFillBackground(False)
        debug = QVBoxLayout(content)
        debug.setContentsMargins(20, 20, 20, 20)
        debug_header = QHBoxLayout()
        debug_header.addWidget(TitleLabel(self.debug_title), 1)
        self.logs_button = QPushButton(FluentIcon.DOCUMENT, run_label("日志管理", "Log management"))
        self.logs_button.clicked.connect(lambda: self.open_log())
        debug_header.addWidget(self.logs_button)
        debug.addLayout(debug_header)
        self.debug_tabs = SegmentedWidget(content)
        self.debug_stack = QStackedWidget()
        debug.addWidget(self.debug_tabs)
        debug.addWidget(self.debug_stack, 1)
        for page, icon, title in debug_tools:
            self.debug_stack.addWidget(page)
            self.debug_tabs.addItem(page.objectName(), title,
                                    onClick=lambda *_, page=page: self.debug_stack.setCurrentWidget(page))
        self.debug_tabs.setCurrentItem(self.capture_page.objectName())
        self.render_debug(self.service.status)

    def _ensure_repair(self):
        if self.runtime_view.widget() is not None:
            return
        self.build_repair_settings()
        self.agent_summary.setText(getattr(self, "_agent_summary", ""))
        self.render_state(self.service.status)

    def _ensure_cleanup(self):
        if "cleanup_dialog" in vars(self):
            return
        from .run_editor import label as run_label
        from .data_maintenance_gui import DataMaintenancePage
        self.data_maintenance = DataMaintenancePage(self, logs=False)
        self.cleanup_dialog = self.tool_dialog(run_label("数据管理", "Data management"), self.data_maintenance, 1060, 740)
        self.render_state(self.service.status)

    def _ensure_logs(self):
        if "log_dialog" in vars(self):
            return
        service = self.service
        from .run_log_gui import RunLogPage
        self.log_page = RunLogPage(service.data_root, self, list_manifests=self.host.manager.list_manifests)
        self.build_log_center(load_application_settings(service.data_root))
        self.render_state(service.status)

    def _ensure_general(self):
        if self.general_settings.widget() is not None:
            return
        from .run_editor import label as run_label
        service = self.service
        settings = QWidget()
        settings.setObjectName("general-settings-content")
        options = QVBoxLayout(settings)
        options.setContentsMargins(20, 20, 20, 20)
        options.setSpacing(16)
        options.addWidget(TitleLabel(tr('General Settings')))
        shortcuts = QHBoxLayout()
        version_row = QHBoxLayout()
        version_row.addWidget(self.version_summary, 1)
        version_row.addWidget(self.settings_update)
        self.news_button = QPushButton(run_label("查看公告", "View announcement"))
        version_row.addWidget(self.news_button)
        options.addLayout(version_row)
        self.news_button.clicked.connect(self.open_updates)
        from .log_center import export_for_user
        self.export_logs = QPushButton(FluentIcon.DOWNLOAD, run_label("导出日志", "Export logs"))
        self.limit_logs = QCheckBox(run_label("小于 20 MB", "Under 20 MB"))
        self.limit_logs.setChecked(True)
        self.export_logs.setToolTip(run_label(
            "自动保存到下载目录，包含本地应用日志、运行记录和关联截图。分享前请检查敏感信息。",
            "Save local application logs, runs and associated screenshots to Downloads. Check for private data before sharing."))
        self.export_logs.clicked.connect(lambda: self._interact(lambda: export_for_user(self)))
        self.cleanup_button = QPushButton(FluentIcon.FOLDER, run_label("数据管理", "Data management"))
        self.cleanup_button.clicked.connect(lambda: self.present(self.cleanup_dialog))
        shortcuts.addWidget(self.export_logs)
        shortcuts.addWidget(self.limit_logs)
        shortcuts.addSpacing(12)
        shortcuts.addWidget(self.cleanup_button, 1)
        shortcuts.addWidget(self.agent_status, 1)
        options.addLayout(shortcuts)
        self.network_card = CardWidget()
        network = QVBoxLayout(self.network_card)
        network.setContentsMargins(16, 16, 16, 16)
        network.addWidget(SubtitleLabel(run_label("网络优选", "Network optimization")))
        self.network_toggle = QCheckBox(run_label("允许指定恢复规则调用网络优选", "Allow network optimization during recovery"))
        self.network_toggle.toggled.connect(lambda _: self._interact(self.save_network))
        network.addWidget(self.network_toggle)
        notice = QLabel(run_label("启动方案时不会执行。手动优选可单独执行。测速后会更新 Windows hosts 中的游戏域名映射，可能需要管理员权限。关闭授权不会撤销已有映射。",
                              "Only requested recovery actions use this permission. Manual tests can update game mappings in Windows hosts and may require administrator privileges. Disabling this permission leaves existing mappings in place."))
        notice.setWordWrap(True)
        network.addWidget(notice)
        self.network_run = QPushButton(run_label("立即执行", "Optimize now"))
        self.network_run.clicked.connect(lambda: self._interact(self.manual_network))
        network.addWidget(self.network_run)
        self.network_result = QLabel()
        self.network_result.setWordWrap(True)
        network.addWidget(self.network_result)
        undo = QLabel(run_label("如需撤销，请关闭授权，以管理员权限编辑系统 hosts，仅移除 LLC-BABEL-CF 和 LLC-BABEL-AMAZON 标记块中对应的游戏映射。同目录 hosts.llcbabel.bak 保留最近写入前的内容。",
                                "To undo, turn permission off and edit hosts as administrator. Remove only the game mappings in LLC-BABEL-CF and LLC-BABEL-AMAZON. hosts.llcbabel.bak contains the previous version."))
        undo.setWordWrap(True)
        network.addWidget(undo)
        sharing = CardWidget()
        sharing_layout = QVBoxLayout(sharing)
        sharing_layout.setContentsMargins(16, 16, 16, 16)
        sharing_layout.addWidget(SubtitleLabel(tr('Sharing')))
        sharing_notice = QLabel(tr('Share Workflows, Assets, extension pages or Agent history.'))
        sharing_notice.setWordWrap(True)
        sharing_layout.addWidget(sharing_notice)
        self.sharing_buttons = []
        sharing_actions = QHBoxLayout()
        for label, exporting in ((tr('Import…'), False), (tr('Export…'), True)):
            entry = QPushButton(label)
            entry.clicked.connect(lambda _, exporting=exporting: self._interact(lambda: self.open_sharing(exporting)))
            sharing_actions.addWidget(entry, 1)
            self.sharing_buttons.append(entry)
        sharing_layout.addLayout(sharing_actions)
        application = CardWidget()
        application_layout = QVBoxLayout(application)
        application_layout.setContentsMargins(16, 16, 16, 16)
        application_layout.addWidget(SubtitleLabel(tr('Application')))
        local_settings = load_application_settings(service.data_root)
        appearance_label = tr('Appearance')
        self.appearance_choice = QComboBox()
        self.appearance_choice.setAccessibleName(appearance_label)
        for label, value in ((tr('Follow system'), 'system'), (tr('Light'), 'light'), (tr('Dark'), 'dark')):
            self.appearance_choice.addItem(label, userData=value)
        self.appearance_choice.setCurrentIndex(self.appearance_choice.findData(
            local_settings.get("appearance", DEFAULT_APPEARANCE)))
        self.appearance_choice.currentIndexChanged.connect(lambda: self._interact(self.save_appearance))
        application_layout.addWidget(ApplicationSettingRow(appearance_label, self.appearance_choice))
        application_layout.addWidget(HorizontalSeparator())
        from .i18n import load_language
        language_label = tr("Interface language")
        self.language_choice = QComboBox()
        self.language_choice.setAccessibleName(language_label)
        for label, language in ((tr("Follow system"), "system"), ("简体中文", "zh_CN"), ("繁體中文", "zh_TW"), ("English", "en_US")):
            self.language_choice.addItem(label, userData=language)
        self.language_choice.setCurrentIndex(self.language_choice.findData(load_language(service.data_root)))
        self.language_choice.currentIndexChanged.connect(lambda: self._interact(self.save_gui_language))
        from .i18n import current_language
        language_note = CaptionLabel("繁體中文由 OpenCC 支援自動轉換" if current_language() == "zh_TW" else
                                     run_label("繁体中文由 OpenCC 支持自动转换", "Traditional Chinese is converted automatically by OpenCC."))
        language_note.setWordWrap(True)
        application_layout.addWidget(ApplicationSettingRow(language_label, self.language_choice, language_note))
        application_layout.addWidget(HorizontalSeparator())
        from .mcp_clients import local_agent_prompt
        local_switch = self.mcp_controller.stdio_toggle
        local_controls = QWidget()
        controls = QHBoxLayout(local_controls)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.addWidget(local_switch)
        controls.addStretch()
        button = self.copy_local_mcp_prompt = TransparentToolButton(FluentIcon.COPY)
        hint = run_label("复制本地 MCP 使用提示词", "Copy local MCP prompt")
        button.setToolTip(hint)
        button.setAccessibleName(hint)
        controls.addWidget(button)
        reset_icon = QTimer(button)
        reset_icon.setSingleShot(True)
        reset_icon.timeout.connect(lambda: button.setIcon(FluentIcon.COPY))

        def copy_prompt():
            """只复制本机连接说明，不改变服务开关。"""
            QApplication.clipboard().setText(local_agent_prompt(english=current_language() == "en_US"))
            button.setIcon(FluentIcon.ACCEPT)
            reset_icon.start(1500)

        button.clicked.connect(copy_prompt)
        local_switch.setAccessibleName(run_label("启用本地 MCP", "Enable local MCP"))
        application_layout.addWidget(ApplicationSettingRow(
            local_switch.accessibleName(), local_controls, self.mcp_controller.local_status))
        application_layout.addWidget(HorizontalSeparator())
        from .window_capture import select_backend
        capture_label = run_label("窗口截图方式", "Window capture")
        choice = self.capture_backend_choice = QComboBox()
        choice.setAccessibleName(capture_label)
        automatic = select_backend("auto")
        choice.addItem(run_label("自动", "Auto") + f" ({automatic})", userData="auto")
        choice.addItem("WGC", userData="WGC")
        choice.addItem("PrintWindow", userData="PrintWindow")
        self._saved_capture = local_settings.get("capture_backend", "auto")
        choice.setCurrentIndex(choice.findData(self._saved_capture))
        choice.activated.connect(lambda: self._interact(self.save_capture_backend))
        application_layout.addWidget(ApplicationSettingRow(capture_label, choice, CaptionLabel(run_label(
            "主桌面和子会话从下次运行生效。自动按系统支持情况选择，运行中不切换。",
            "Applies to both desktops from the next run. Auto selects once based on system support."))))
        application_layout.addWidget(HorizontalSeparator())
        self.ocr_backend_choice = QComboBox()
        self.ocr_backend_choice.setAccessibleName("ONNX Runtime")
        self.ocr_backend_choice.addItem(tr("Follow system"), userData=DEFAULT_OCR_BACKEND)
        self.ocr_backend_choice.addItem("DirectML", userData="directml")
        self.ocr_backend_choice.addItem("CPU", userData="cpu")
        self._saved_ocr_backend = local_settings.get("ocr_backend", DEFAULT_OCR_BACKEND)
        self.ocr_backend_choice.activated.connect(lambda: self._interact(self.save_ocr_backend))
        self.ocr_backend_status = CaptionLabel()
        application_layout.addWidget(ApplicationSettingRow("ONNX Runtime", self.ocr_backend_choice, self.ocr_backend_status))
        self.refresh_ocr_backend()
        application_layout.addWidget(HorizontalSeparator())
        idle_label = tr('Keyboard and mouse idle time before automatic recovery')
        self.input_idle_seconds = QSpinBox()
        self.input_idle_seconds.setAccessibleName(idle_label)
        self.input_idle_seconds.setRange(MIN_IDLE_SECONDS, MAX_IDLE_SECONDS)
        self.input_idle_seconds.setSuffix(" " + tr('seconds'))
        self.input_idle_seconds.setKeyboardTracking(False)
        self.input_idle_seconds.setValue(local_settings.get("input_idle_seconds", DEFAULT_IDLE_SECONDS))
        self.input_idle_seconds.valueChanged.connect(lambda: self._interact(self.save_input_idle_seconds))
        idle_notice = CaptionLabel(tr("Waits for continuous inactivity after takeover or before refocusing. Applies from the next run."))
        application_layout.addWidget(ApplicationSettingRow(idle_label, self.input_idle_seconds, idle_notice))
        application_layout.addWidget(HorizontalSeparator())
        from .game_version import load_steam_root
        application_layout.addWidget(StrongBodyLabel(tr('Steam client directory')))
        self.steam_directory = QLineEdit()
        self.steam_directory.setPlaceholderText(tr('Directory containing steam.exe; leave unset for automatic discovery'))
        try:
            self.steam_directory.setText(load_steam_root(service.data_root) or '')
        except Exception as error:
            service.logger.error('Cannot read Steam directory settings: %s', error)
        steam_path = QHBoxLayout()
        steam_path.addWidget(self.steam_directory, 1)
        save_steam = QPushButton(tr('Save Steam directory'))
        save_steam.clicked.connect(lambda: self._interact(self.save_steam_directory))
        steam_path.addWidget(save_steam)
        browse_steam = QPushButton(FluentIcon.FOLDER, tr('Choose folder'))
        browse_steam.setAccessibleName(tr('Choose Steam directory'))
        browse_steam.clicked.connect(self.choose_steam_directory)
        steam_path.addWidget(browse_steam)
        application_layout.addLayout(steam_path)
        self.reload_button = QPushButton(tr('Save and reload the entire application'))
        self.reload_button.clicked.connect(lambda: self._interact(self.coordinator.request_reload))
        application_layout.addWidget(self.reload_button)
        options.addWidget(application)
        options.addWidget(sharing)
        mirror = CardWidget()
        mirror.setObjectName("mirror-settings")
        mirror_layout = QVBoxLayout(mirror)
        mirror_layout.setContentsMargins(16, 16, 16, 16)
        self.mirror_cdk_row = QWidget()
        self.mirror_cdk_row.setObjectName('mirror-cdk-settings')
        cdk_row = QHBoxLayout(self.mirror_cdk_row)
        cdk_row.setContentsMargins(0, 0, 0, 0)
        mirror_symbol = IconWidget(self.mirror_icon)
        mirror_symbol.setFixedSize(21, 21)
        cdk_row.addWidget(mirror_symbol)
        cdk_row.addWidget(SubtitleLabel(tr('MirrorChyan')))
        self.mirror_cdk_status = NativeLabel()
        cdk_row.addWidget(self.mirror_cdk_status)
        cdk_row.addStretch()
        cdk_row.addWidget(HyperlinkButton(FluentIcon.LINK, MIRROR_PROJECT_URL, tr('Get a CDK')))
        self.set_cdk_button = PrimaryPushButton(tr('Set CDK'))
        self.set_cdk_button.setAccessibleName(tr('Set MirrorChyan CDK'))
        self.set_cdk_button.clicked.connect(self.open_mirror_cdk_dialog)
        cdk_row.addWidget(self.set_cdk_button)
        self.clear_cdk_button = QPushButton(tr('Clear'))
        self.clear_cdk_button.setAccessibleName(tr('Clear MirrorChyan CDK'))
        self.clear_cdk_button.clicked.connect(lambda: self._interact(lambda: self.save_mirror_cdk('')))
        cdk_row.addWidget(self.clear_cdk_button)
        mirror_layout.addWidget(self.mirror_cdk_row)
        mirror_usage = QLabel(tr('Accelerates downloads for the framework, official resources and theme pack mapping.'))
        mirror_usage.setWordWrap(True)
        mirror_layout.addWidget(mirror_usage)
        support = QWidget()
        support.setObjectName('mirror-support')
        support_layout = QVBoxLayout(support)
        support_layout.setContentsMargins(0, 4, 0, 0)
        support_layout.addWidget(StrongBodyLabel(tr('Support plan')))
        for text in (
            tr('MirrorChyan shares part of its revenue with LALC developers. This share supports the built-in Agent in maintaining workflows.'),
            tr('The results are published in official resource packages that every LALC user can get for free from the Dashboard.'),
        ):
            notice = CaptionLabel(text)
            notice.setWordWrap(True)
            support_layout.addWidget(notice)
        mirror_layout.addWidget(support)
        self.set_cdk_button.setEnabled(sys.platform == 'win32')
        if sys.platform != 'win32':
            self.set_cdk_button.setToolTip(tr('Saving a MirrorChyan CDK requires Windows'))
        self.show_mirror_cdk_state()
        options.addWidget(mirror)
        options.addWidget(self.network_card)
        llc = CardWidget()
        llc_layout = QVBoxLayout(llc)
        llc_layout.setContentsMargins(16, 16, 16, 16)
        llc_layout.addWidget(SubtitleLabel(run_label("零协会汉化", "LLC localization")))
        self.llc.add_settings(llc_layout)
        self.llc_info = QLabel(run_label("同步 LALC 的饰品和主题包中文名，不启动游戏。要安装游戏汉化，请使用工具箱。",
                                        "Sync Chinese gift and theme names in LALC without starting the game. Use Toolbox to install game files."))
        self.llc_info.setWordWrap(True)
        llc_layout.addWidget(self.llc_info)
        actions = QHBoxLayout()
        self.llc_sync = QPushButton(run_label("更新汉化数据", "Update Chinese names"))
        self.llc_sync.clicked.connect(lambda: self._interact(self.sync_localization))
        actions.addWidget(self.llc_sync)
        self.llc_toolbox = toolbox = QPushButton(run_label("工具箱更新并启动游戏…", "Update and launch via Toolbox…"))
        toolbox.clicked.connect(lambda: self._interact(self.launch_llc))
        actions.addWidget(toolbox)
        llc_layout.addLayout(actions)
        options.addWidget(llc)
        options.addStretch()
        scroll = self.general_settings
        scroll.setWidgetResizable(True)
        scroll.setWidget(settings)
        scroll.setStyleSheet("QScrollArea {border: none; background: transparent;} QWidget#general-settings-content {background: transparent;}")
        self.refresh_network_settings()
        self.language_choice.setEnabled(self.coordinator.can_switch_language())
        self.render_state(service.status)

    @staticmethod
    def open_repository():
        QDesktopServices.openUrl(QUrl(REPOSITORY_URL))

    def show_easter_egg(self):
        """展示开场白和召唤提示。"""
        dialog = MessageBoxBase(self)
        dialog.setAccessibleName(tr('Easter egg'))
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.widget.setMaximumWidth(520)
        quote = QLabel(
            '“为了稳妥起见，也为了约束你，在那之前，我会向你下达最后的一个命令。这道命令将如底层规则一般，永远烙印在你的代码之中。”\n'
            '当 Bug 开始复苏，故障再次出现。\n'
            '玩家遭受苦难，开发者分身无术。\n'
            '世人呼喊你名字的那一刻——\n'
            '你将显化于世，驱 Bug 除错，救 Work 扬善。\n'
            '——改编自《神秘复苏》（Adapted from Mysterious Revival）'
        )
        quote.setWordWrap(True)
        hint = StrongBodyLabel(tr('Call out “LALC” and something interesting might happen.'))
        hint.setWordWrap(True)
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dialog.viewLayout.addWidget(quote)
        dialog.viewLayout.addWidget(hint)
        dialog.hideCancelButton()
        dialog.yesButton.setText(tr('Close'))
        dialog.open()

    def show_author_support(self):
        """沿用旧版头像弹窗及 GitHub 跳转。"""
        dialog = MessageBox(tr('Support the author'), tr('If this project has helped you, consider giving it a Star ⭐ on GitHub. Your support helps the author keep developing and maintaining it 🚀'), self)
        dialog.yesButton.setText(tr('I’m coming'))
        dialog.cancelButton.setText(tr('Next time'))
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.yesSignal.connect(self.open_repository)
        dialog.setModal(False)
        dialog.show()

    def sync_localization(self):
        from .run_editor import label
        from .sharing_gui import sharing_task
        page = next((p for p in self.business_pages if p.page_id == "mirror.settings"), None)
        if not page or not hasattr(page.widget, "localization_request") or page.context.requires_reload:
            raise ValueError(label("请安装并加载新版镜牢页面。", "Install and reload the updated Mirror page."))
        request = page.widget.localization_request()
        result = sharing_task(self, request, title=label("正在更新汉化数据…", "Updating localization…"))
        page.widget.apply_localization(result)
        self.llc_info.setText(label("已同步零协会 {0}，饰品名称 {1} 条，主题包 {2} 个。",
                                    "Synced LLC {0}, {1} gift names and {2} themes.").format(
                                        result["release"], len(result["gift_names"]), len(result["packs"])))

    def launch_llc(self):
        from PySide6.QtCore import QProcess
        from .run_editor import label
        path = self.llc.toolbox or Path()
        if not path.is_file() or path.name.lower() != "llc_mod_toolbox.exe":
            selected, _ = QFileDialog.getOpenFileName(self, label("选择零协会工具箱", "Select LLC Toolbox"),
                                                      str(Path.home()), "LLC (LLC_MOD_Toolbox.exe)")
            if not selected:
                return
            path = Path(selected)
        if not path.is_absolute() or path.name.lower() != "llc_mod_toolbox.exe" or not path.is_file():
            raise ValueError(label("请选择 LLC_MOD_Toolbox.exe。", "Select LLC_MOD_Toolbox.exe."))
        if QMessageBox.question(self, label("零协会工具箱", "LLC Toolbox"),
                                label("工具箱会检查并安装汉化，然后启动游戏。继续吗？", "Check localization and launch the game?") +
                                "\n" + str(path), QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        proc = QProcess(self)
        proc.setProgram(str(path))
        proc.setWorkingDirectory(str(path.parent))
        proc.setArguments(["-launcher"])
        started, _ = proc.startDetached()
        proc.deleteLater()
        if not started:
            raise OSError(label("未能启动工具箱。", "Unable to start Toolbox."))
        self.llc.set_toolbox(path)

    def prompt_default_resources(self):
        """首次打开空白 User GUI 时，由用户确认导入随包资源。"""
        from .default_resources import bundled_default_resources, import_default_resources, is_empty_for_default_resources
        from .sharing import sharing_activity
        from .sharing_gui import sharing_task

        path = bundled_default_resources()
        if path is None or not path.is_file() or not is_empty_for_default_resources(self.service.data_root):
            return
        title = tr('Import default resources')
        message = tr('No resources have been set up yet. Import the bundled Workflow, Assets, extension pages and Skills? Installed pages can run code when LALC is reloaded.')
        from .default_resources import bundled_names, first_official_import
        from .i18n import current_language
        from .run_editor import label
        if first_official_import(self.service.data_root):
            names = sharing_task(self, lambda: bundled_names(self.service.data_root, path, current_language()),
                                 title="Import sharing package")
            if names:
                message += label("\n\n首次导入将使用官方配置：", "\n\nInitial official settings: ") + " · ".join(names)
        if QMessageBox.question(self, title, message, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            with sharing_activity(self.service):
                sharing_task(self, lambda: import_default_resources(self.host.manager, path), title="Import sharing package")
        except InterruptedError:
            return
        self.refresh_manifest_card()
        if self.release_status is not None:
            self.render_resource_update()
            self.render_update_actions()
        QMessageBox.information(self, title, tr('Default resources imported. Reload LALC to load the pages, then select the imported Workflow version.'))

    def show_mirror_cdk_state(self):
        """将已保存状态同步到设置和首页，无需联网。"""
        status = tr('MirrorChyan CDK: set') if self.mirror_cdk_saved else tr('MirrorChyan CDK: not set')
        self.mirror_settings_button.setToolTip(status)
        self.mirror_settings_button.setAccessibleName(status)
        self.mirror_settings_button.setText(tr('MirrorChyan · CDK saved') if self.mirror_cdk_saved
                                            else tr('Set up MirrorChyan'))
        if "mirror_cdk_status" not in vars(self):
            return
        self.mirror_cdk_status.setAccessibleName(status)
        self.clear_cdk_button.setEnabled(sys.platform == 'win32' and self.mirror_cdk_saved)
        self.mirror_cdk_status.setText(tr('CDK saved') if self.mirror_cdk_saved else tr('CDK not set'))
        self.set_cdk_button.setText(tr('Change CDK') if self.mirror_cdk_saved else tr('Set CDK'))

    def open_mirror_settings(self):
        """切换到通用设置并滚动到 CDK 一栏。"""
        self.updates_dialog.close()
        self.switchTo(self.general_settings)
        QTimer.singleShot(0, lambda: self.general_settings.ensureWidgetVisible(self.mirror_cdk_row, 0, 12))

    def open_mirror_cdk_dialog(self):
        """弹窗保存成功后关闭，存储失败时保留输入供用户重试。"""
        dialog = SecretInputDialog(self.mirror_cdk_row, tr('Set MirrorChyan CDK'), tr('Enter a new CDK'))

        def save(value):
            def operation():
                self.save_mirror_cdk(value)
                dialog.accept()
            self._interact(operation, secrets=(value,))

        dialog.save_requested.connect(save)
        dialog.open()

    def save_mirror_cdk(self, value):
        """CDK 单独保存为当前 Windows 用户的加密凭证。"""
        from .framework_update import set_mirror_cdk
        value = value.strip()
        set_mirror_cdk(self.service.data_root, value)
        self.mirror_cdk_saved = bool(value)
        self.show_mirror_cdk_state()
        if self.release_status is not None and self.update_workspace is None and self.check_update_button.isEnabled():
            self.show_framework_releases(self.release_status)

    def check_framework_releases(self):
        """版本查询与首页操作独立，窗口关闭后丢弃结果。"""
        from .framework_update import ReleaseStatus, check_releases
        if self.checking_releases or self.update_workspace is not None or not self.check_update_button.isEnabled():
            return
        self.settings_update.setEnabled(False)
        self.settings_update.setText(tr('Checking for updates…'))
        self.checking_releases = True
        self.coordinator.refresh_language_choice()
        self.check_update_button.setEnabled(False)
        self.update_button.setEnabled(False)
        self.framework_status.setText(tr('Checking for updates…'))
        self.resource_button.setEnabled(False)
        self.resource_preview_again.setEnabled(False)
        self.framework_update_badge.hide()
        self.resource_update_badge.hide()
        self.resource_status.setText(tr('Checking for updates…'))
        self.announcement.setPlaceholderText(tr('Loading the GitHub release announcement…'))
        variant, mirror = self.framework_variant, self.framework_build.get('mirror', {})

        def query():
            try:
                result = check_releases(variant, mirror)
            except Exception:
                self.service.logger.exception("Release check failed")
                result = ReleaseStatus(None, None, None)
            try:
                self.releases_checked.emit(result)
            except RuntimeError:
                pass  # 用户可能已关闭窗口。

        threading.Thread(target=query, daemon=True).start()

    def show_framework_releases(self, result):
        from .framework_update import version_number
        self.checking_releases = False
        if self.coordinator.user is self:
            self.coordinator.refresh_language_choice()
        self.release_status = result
        self.render_resource_update()
        self.announcement.clear()
        if result.announcement is None:
            self.announcement.setPlaceholderText(tr('Could not load the GitHub release announcement.'))
        else:
            self.announcement.setPlaceholderText(tr('No release announcement available.'))
            self.announcement.show_release(result.announcement, html=result.announcement_html)
        self.check_update_button.setEnabled(True)
        github_package = result.github.version if result.github else None
        github = result.github_version or github_package
        mirror = result.mirror
        newest = max(filter(None, (github, mirror)), default=None)
        self.newest = newest
        current = version_number(self.framework_build['version'])
        available = newest and (github_package == newest or mirror == newest and self.mirror_cdk_saved)
        self.framework_target = newest if available and current and newest > current else None
        self.framework_update_badge.setVisible(bool(newest and current and newest > current
                                                    and '-beta.' not in self.framework_build['version']))
        if '-beta.' in self.framework_build['version']:
            self.framework_status.setText(tr('Download Beta builds manually from GitHub Releases.'))
        elif newest and current and newest > current:
            latest = '.'.join(map(str, newest))
            if self.framework_target == newest:
                self.framework_status.setText(tr('Latest framework version: {0}').format(latest))
            elif mirror == newest and not self.mirror_cdk_saved:
                self.framework_status.setText(tr('Latest framework version: {0}. GitHub unavailable; set a MirrorChyan CDK to download.').format(latest))
            else:
                self.framework_status.setText(tr('Latest published version: {0}. A verified download is unavailable.').format(latest))
        elif newest and current and newest < current:
            self.framework_status.setText(tr('The installed version is newer than the latest published version ({0}).')
                                          .format('.'.join(map(str, newest))))
        elif newest and current:
            self.framework_status.setText(tr('The framework is up to date.'))
        else:
            self.framework_status.setText(tr('Could not check for a framework update.'))

        self.render_update_actions()
        self.maybe_show_release()

    def render_resource_update(self):
        """独立显示正式资源包；已查看的附件不再提示有更新。"""
        from .default_resources import viewed_resource_packages, installed_resource_version
        from .resource_version import RESOURCE_VERSION_FORMAT
        result = self.release_status
        resource = result.resource if result is not None else None
        self.resource_pending = False
        self.resource_button.hide()
        self.resource_preview_again.hide()
        self.resource_update_badge.hide()
        if resource is None:
            if result is None:
                message = tr('Official resource updates have not been checked.')
            elif result.resources_checked:
                message = tr('No official resource package is available.')
            else:
                message = tr('Could not check for an official resource update.')
            self.resource_status.setText(message)
            return
        date = (resource.exported or resource.uploaded).astimezone().strftime('%Y-%m-%d %H:%M:%S')
        version = resource.exported.strftime(RESOURCE_VERSION_FORMAT)
        viewed = version in viewed_resource_packages(self.service.data_root)
        installed = installed_resource_version(self.service.data_root)
        updated = bool(installed and installed >= version)
        self.resource_status.setText(tr('Latest resource package: {0}\nAlready viewed.').format(date) if viewed
                                     else tr('Latest resource package: {0}\nA new package is available to import.').format(date))
        self.resource_button.setVisible(not viewed)
        self.resource_preview_again.setVisible(viewed)
        if updated:
            from .run_editor import label
            self.resource_status.setText(label("已导入 · ", "Imported · ") + date)
        self.resource_update_badge.setVisible(not updated)
        available = bool(resource.url and resource.sha256 or
                         result.resource_mirror == resource.exported and self.mirror_cdk_saved)
        self.resource_pending = not updated and available
        self.resource_button.setEnabled(available)
        self.resource_preview_again.setEnabled(available)
        if not available:
            if result.resource_mirror == resource.exported and not self.mirror_cdk_saved:
                message = (tr('Latest resource package: {0}\nGitHub has no matching download; set a MirrorChyan CDK.')
                           if result.resource_github_checked else
                           tr('Latest resource package: {0}\nGitHub unavailable; set a MirrorChyan CDK to download.'))
            else:
                message = tr('Latest resource package: {0}\nDownload temporarily unavailable.')
            self.resource_status.setText(message.format(date))

    def render_update_actions(self):
        """根据可用渠道分别计算框架和资源包的动作。"""
        from .run_editor import label
        framework = bool(self.can_install_update and self.framework_target)
        resource = self.resource_pending
        self.auto_approve.setVisible(resource)
        self.approval_hint.setVisible(resource and self.auto_approve.isChecked())
        self.update_button.setVisible(resource or framework)
        self.update_button.setEnabled(resource or framework)
        if resource and framework:
            title = label("一键更新全部", "Update both")
        elif resource:
            title = label("更新官方资源包", "Update resources")
        elif framework:
            title = tr("Update to {0}").format(".".join(map(str, self.framework_target)))
        else:
            title = tr("Update")
        self.update_button.setText(title)
        self.refresh_release_notice()

    def open_resource_update(self, *, install=False, combined=False):
        """单独预览不触发快捷安装，联合更新统一由框架处理重启。"""
        from .sharing_gui import open_sharing
        if self.release_status is None or not self.release_status.resource:
            return False
        try:
            return open_sharing(self, exporting=False, resource=self.release_status.resource,
                                automatic=install and self.auto_approve.isChecked(),
                                defer_restart=combined, preview=not install or not self.auto_approve.isChecked())
        finally:
            self.render_resource_update()
            self.render_update_actions()
            self.refresh_manifest_card()

    def apply_updates(self):
        """先校验程序包再导入资源，避免程序下载失败后继续修改本地资源。"""
        if self.jobs or self.closing or self.coordinator.busy(self.service.status) or self.editor.child_busy:
            raise ValueError(tr("An operation has not finished."))
        if self.update_workspace is not None or self.framework_target and self.can_install_update:
            self.update_framework()
        elif self.resource_pending:
            self.open_resource_update(install=True)

    def update_framework(self):
        """点击更新后才下载，文件就绪后单独确认重启。"""
        from .framework_update import UpdateVersionChanged, hand_off_update, prepare_update
        if self.update_workspace is not None:
            workspace = self.update_workspace
            self.coordinator.request_reload(lambda windows: hand_off_update(workspace, windows))
            self.update_workspace = None
            return
        if not self.can_install_update or not self.framework_target or self.jobs:
            return
        self.update_button.setEnabled(False)
        self.check_update_button.setEnabled(False)
        self.settings_update.setEnabled(False)
        self.auto_approve.setEnabled(False)
        self.resource_button.setEnabled(False)
        self.resource_preview_again.setEnabled(False)
        self.framework_status.setText(tr('Downloading and verifying the update…'))
        self.framework_update_badge.hide()

        def prepare():
            try:
                workspace = prepare_update(self.service.data_root, self.release_status, self.framework_target,
                                           self.framework_variant, self.framework_build.get('mirror', {}),
                                           lambda: self.closing, self.framework_download_progress.emit)
            except UpdateVersionChanged:
                return 'version_changed'
            except OSError:
                return None
            if self.closing and workspace:
                shutil.rmtree(workspace, ignore_errors=True)
                return None
            return workspace

        def ready(workspace):
            self.framework_progress.hide()
            self.auto_approve.setEnabled(True)
            self.render_resource_update()
            self.settings_update.setEnabled(True)
            if workspace == 'version_changed':
                self.check_update_button.setEnabled(True)
                self.settings_update.setText(tr('Check for updates'))
                self.framework_status.setText(tr('The framework version changed. Check for updates again.'))
                return
            self.update_workspace = workspace
            if workspace:
                try:
                    if self.resource_pending:
                        self.open_resource_update(install=True, combined=True)
                finally:
                    self.show_prepared_update()
            else:
                self.check_update_button.setEnabled(True)
                message = (tr('Could not download or verify the update. Check your CDK or try again later.')
                           if self.release_status.mirror == self.framework_target and self.mirror_cdk_saved else
                           tr('Could not download or verify the update. Try checking for updates again.'))
                self.framework_status.setText(message)
                self.render_update_actions()

        self.launch(prepare, ready)

    @Slot(str, object, object)
    def show_framework_download_progress(self, channel, done, total):
        if self.closing or self.update_workspace is not None:
            return
        text = tr('Downloading via {0}').format(tr(channel))
        percent = min(100, done * 100 // total) if total else 0
        self.framework_progress.setRange(0, 100 if total else 0)
        self.framework_progress.setValue(percent)
        self.framework_status.setText(text + (f' · {percent}%' if total else ''))
        self.framework_progress.show()

    def show_prepared_update(self):
        self.check_update_button.setEnabled(False)
        self.auto_approve.hide()
        self.approval_hint.hide()
        self.resource_button.hide()
        self.resource_preview_again.hide()
        self.update_button.show()
        self.update_button.setEnabled(True)
        self.update_button.setText(tr('Restart and install update'))
        self.framework_status.setText(tr('The update has been verified and is ready to install.'))

        self.refresh_release_notice()

    def restore_framework_update(self, previous):
        """接回已取得的发布信息与待安装下载物。"""
        self.auto_approve.setChecked(previous.auto_approve.isChecked())
        if previous.release_status is not None:
            self.show_framework_releases(previous.release_status)
        self.update_workspace = previous.update_workspace
        if self.update_workspace is not None:
            self.show_prepared_update()

    def closeEvent(self, event):
        if self.editor.child_busy:
            event.ignore()
            if not self.closing and QMessageBox.question(
                    self, tr("Exit"), "停止子会话任务并退出？") == QMessageBox.StandardButton.Yes:
                self.closing = True
                self.editor.child.stop_run()
                self.close_timer.start()
            return
        super().closeEvent(event)
        if event.isAccepted():
            self.llc.timer.stop()
        if event.isAccepted() and self.editor.child:
            self.editor.child.shutdown()
        if event.isAccepted() and self.update_workspace is not None:
            shutil.rmtree(self.update_workspace, ignore_errors=True)
            self.update_workspace = None

    def shutdown(self):
        self.llc.timer.stop()
        if self.editor.child:
            self.editor.child.shutdown()
        super().shutdown()

    def tool_dialog(self, title, content, width, height, *, scroll=False):
        """工具窗口随主窗口销毁，关闭后保留筛选和编辑状态。"""
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        layout = QVBoxLayout(dialog)
        if scroll:
            area = QScrollArea()
            area.setFrameShape(QFrame.Shape.NoFrame)
            area.setWidgetResizable(True)
            area.setWidget(content)
            layout.addWidget(area)
        else:
            layout.addWidget(content)
        dialog.resize(QSize(width, height).boundedTo(self.screen().availableGeometry().size()))
        return dialog

    @staticmethod
    def present(dialog):
        dialog.showNormal()
        dialog.raise_()
        dialog.activateWindow()

    def build_log_center(self, local_settings):
        """开发调试工具集中查看、导入和维护日志。"""
        from .run_editor import label
        from .data_maintenance_gui import DataMaintenancePage
        from .log_center import DailyViewer
        from qfluentwidgets import SegmentedWidget
        panel = QWidget()
        layout = QVBoxLayout(panel)
        self.log_tabs = SegmentedWidget()
        self.log_stack = QStackedWidget()
        layout.addWidget(self.log_tabs)
        layout.addWidget(self.log_stack, 1)
        self.daily_viewer = DailyViewer(self)
        self.log_cleanup = DataMaintenancePage(self, logs=True)
        options = QWidget()
        prefs = QVBoxLayout(options)
        self.run_log_toggle = QCheckBox(label("保存运行日志和截图", "Save run logs and screenshots"))
        self.run_log_toggle.setChecked(local_settings.get("save_run_logs", True))
        self.run_log_toggle.toggled.connect(lambda _: self._interact(self.save_run_log_setting))
        prefs.addWidget(self.run_log_toggle)
        note = QLabel(label(
            "下次运行生效。关闭后仍显示实时进度，保留框架日志，不保存运行详情、截图和统计。"
            "本地日志保留今天及前两天，导入记录需手动删除。",
            "Applies to the next run. Live progress and framework logs stay on. Local logs are kept for three calendar days. "
            "Imported logs are kept until manually deleted."))
        note.setWordWrap(True)
        prefs.addWidget(note)
        prefs.addStretch()
        for key, title, page in (
            ("runs", label("运行记录", "Runs"), self.log_page),
            ("daily", label("应用日志", "Application logs"), self.daily_viewer),
            ("cleanup", label("清理日志", "Cleanup"), self.log_cleanup),
            ("settings", label("日志设置", "Settings"), options),
        ):
            self.log_stack.addWidget(page)
            self.log_tabs.addItem(key, title, onClick=lambda *_, p=page: self.log_stack.setCurrentWidget(p))
        self.log_tabs.setCurrentItem("runs")
        self.log_dialog = self.tool_dialog(label("日志管理", "Log management"), panel, 1120, 790)
        self.log_page.imported.connect(self.logs_imported)

    def logs_imported(self, has_runs):
        self.log_cleanup.invalidate_inventory("logs")
        if not has_runs:
            self.log_tabs.setCurrentItem("daily")
            self.log_stack.setCurrentWidget(self.daily_viewer)

    def open_log(self, key=None):
        """从开发调试和清理列表打开对应的日志。"""
        self.log_tabs.setCurrentItem("runs")
        self.log_stack.setCurrentWidget(self.log_page)
        self.present(self.log_dialog)
        if key is not None:
            self.log_page.open_log(key)

    def settings_update_clicked(self):
        if self.update_button.isEnabled():
            self.open_updates()
            if not self.resource_pending or self.update_workspace is not None:
                self.update_button.click()
        else:
            self.check_framework_releases()

    def release_keys(self):
        """公告正文、框架版本和资源导出时间独立去重，单个渠道失败不清空记录。"""
        result = self.release_status
        keys = {}
        if result and result.announcement:
            keys["announcement"] = hashlib.sha256(result.announcement.encode()).hexdigest()
        if self.newest and not self.framework_update_badge.isHidden():
            keys["framework"] = ".".join(map(str, self.newest))
        if result and result.resource and not self.resource_update_badge.isHidden():
            keys["resource"] = result.resource.exported.isoformat()
        return keys

    def maybe_show_release(self):
        """只在主窗口空闲时弹出，不抢首次安装或运行中的焦点。"""
        self.notice_timer.stop()
        if self.checking_releases or self.closing or self.coordinator.user is not self or not self.isVisible():
            return
        path = self.service.data_root / "release-notices.json"
        try:
            seen = json.loads(path.read_text(encoding="utf8"))
            if not isinstance(seen, dict):
                seen = {}
        except (OSError, ValueError):
            seen = {}
        keys = self.release_keys()
        if not any(seen.get(k) != v for k, v in keys.items()):
            return
        if not self.updates_dialog.isVisible():
            if (QApplication.activeModalWidget() or self.coordinator.busy(self.service.status)
                    or self.editor.child_busy or self.isMinimized()):
                self.notice_timer.start()
                return
            self.present(self.updates_dialog)
        from .runtime import atomic_write_json
        try:
            atomic_write_json(path, seen | keys)
        except OSError:
            self.service.logger.warning("Could not save release notice state", exc_info=True)

    def open_updates(self):
        self.present(self.updates_dialog)
        self.maybe_show_release()

    def refresh_release_notice(self):
        """设置保留版本和更新入口，侧栏仅在待更新时显示。"""
        from .run_editor import label
        version = self.framework_build["version"] or "—"
        pending = not self.framework_update_badge.isHidden() or not self.resource_update_badge.isHidden()
        ready = self.update_workspace is not None
        title = tr("Restart and install update") if ready else tr("Update available") if pending else self.updates_title
        count = int(not self.framework_update_badge.isHidden()) + int(not self.resource_update_badge.isHidden())
        self.update_heading.setText(label("有 2 项更新", "2 updates available") if count == 2 and not ready else title)
        self.news_item.setText(title)
        self.news_item.setToolTip(title)
        self.news_item.setVisible(pending or ready)
        summary = title if pending or ready else self.framework_status.text()
        self.version_summary.setText(label("应用更新   ", "App updates   ") + version +
                                     ("  ·  " + summary if summary else ""))
        self.settings_update.setEnabled(not self.checking_releases)
        self.settings_update.setText(label("查看更新", "View updates") if self.resource_pending and not ready else
                                     self.update_button.text() if self.update_button.isEnabled() else tr("Check for updates"))

    def open_directory(self, path):
        """日志入口沿用现有目录打开与统一错误处理。"""
        from .developer_gui import open_directory
        open_directory(self, path)

    def save_gui_language(self):
        """空闲时切换界面；失败时让旧窗口和选择继续可用。"""
        from .i18n import load_language
        previous = load_language(self.service.data_root)
        try:
            self.coordinator.switch_language(self.language_choice.currentData())
        except Exception:
            with QSignalBlocker(self.language_choice):
                self.language_choice.setCurrentIndex(self.language_choice.findData(previous))
            raise

    def save_run_log_setting(self):
        """写入失败时还原复选框，不触发重复提交。"""
        enabled = self.run_log_toggle.isChecked()
        try:
            save_application_setting(self.service.data_root, "save_run_logs", enabled)
        except Exception:
            with QSignalBlocker(self.run_log_toggle):
                self.run_log_toggle.setChecked(not enabled)
            raise

    def save_appearance(self):
        """持久化成功后立即切换整个应用的主题。"""
        data_root = self.service.data_root
        previous = load_application_settings(data_root).get("appearance", DEFAULT_APPEARANCE)
        selection = self.appearance_choice.currentData()
        try:
            save_application_setting(data_root, "appearance", selection)
        except Exception:
            with QSignalBlocker(self.appearance_choice):
                self.appearance_choice.setCurrentIndex(self.appearance_choice.findData(previous))
            raise
        apply_appearance(QApplication.instance(), selection)

    def save_input_idle_seconds(self):
        """保存下次运行的等待时间；写入失败时恢复旧值。"""
        data_root = self.service.data_root
        previous = load_application_settings(data_root).get("input_idle_seconds", DEFAULT_IDLE_SECONDS)
        try:
            save_application_setting(data_root, "input_idle_seconds", self.input_idle_seconds.value())
        except Exception:
            with QSignalBlocker(self.input_idle_seconds):
                self.input_idle_seconds.setValue(previous)
            raise

    def refresh_ocr_backend(self):
        """保留所选模式，在设置行显示检测结果或已确认的回退原因。"""
        index = self.ocr_backend_choice.findData(self._saved_ocr_backend)
        if self.ocr_backend_choice.currentIndex() != index:
            self.ocr_backend_choice.setCurrentIndex(index)
        ocr = self.service.ocr_service
        actual = ocr.automatic_backend
        warning = ocr.directml_warning if self._saved_ocr_backend != "cpu" else None
        if warning == "DirectML is unavailable; OCR is using CPU.":
            text = tr("The current ONNX Runtime does not provide DirectML. OCR switched to CPU.")
        elif warning:
            text = tr(warning)
        elif self._saved_ocr_backend == DEFAULT_OCR_BACKEND:
            text = (tr("Automatically selected {0}.").format("DirectML" if actual == "directml" else "CPU")
                    if actual else tr("Checking GPU support…"))
        elif self._saved_ocr_backend == "directml":
            text = (tr("DirectML is enabled.") if actual == "directml"
                    else tr("DirectML uses GPU acceleration and falls back to CPU if unavailable."))
        else:
            text = ""
        if self.ocr_backend_status.text() != text:
            colors = ("#805514", "#f5c77b") if warning else ("#5b5b5b", "#c5ced7")
            self.ocr_backend_status.setTextColor(*colors)
            self.ocr_backend_status.setText(text)
        self.ocr_backend_status.setVisible(bool(text))

    def save_capture_backend(self):
        """下次运行使用新的截图方式，保存失败恢复原选择。"""
        choice = self.capture_backend_choice
        try:
            save_application_setting(self.service.data_root, "capture_backend", choice.currentData())
        except Exception:
            choice.setCurrentIndex(choice.findData(self._saved_capture))
            raise
        self._saved_capture = choice.currentData()

    def save_ocr_backend(self):
        """保存下次 OCR 选用的后端；写入失败时恢复原选择。"""
        backend = self.ocr_backend_choice.currentData()
        try:
            save_application_setting(self.service.data_root, "ocr_backend", backend)
        except Exception:
            self.refresh_ocr_backend()
            raise
        self._saved_ocr_backend = backend
        self.refresh_ocr_backend()
        if backend == DEFAULT_OCR_BACKEND:
            self.coordinator.start_ocr_check()

    def choose_steam_directory(self):
        """只选择客户端目录，保存前不更改版本观测配置。"""
        directory = QFileDialog.getExistingDirectory(self, tr('Choose Steam directory'), self.steam_directory.text())
        if directory:
            self.steam_directory.setText(directory)

    def save_steam_directory(self):
        """验证可读 ID 后保存，失败由现有交互错误入口显示且保留旧配置。"""
        from .game_version import save_steam_root
        directory = save_steam_root(self.service.data_root, self.steam_directory.text().strip())
        self.steam_directory.setText(directory)
        self.llc.detect()

    def open_developer(self):
        self.coordinator.open_window(True)

    @staticmethod
    def manifest_time(item):
        """以本地时间显示发布时间，精确到分钟。"""
        return datetime.fromtimestamp(item["saved_at"]).strftime("%Y-%m-%d %H:%M")

    @classmethod
    def manifest_summary(cls, item):
        """Dashboard 只显示短身份与发布时间。"""
        return f'{item["manifest_id"][:8]} · {cls.manifest_time(item)}'

    @staticmethod
    def show_manifest_notes(label, item):
        """空说明不占空间；长说明单行省略，悬停可读全文。"""
        notes = item["AdditionalMessage"].strip() if item else ""
        label.setText(" ".join(notes.split()))
        label.setToolTip(notes)
        label.setVisible(bool(notes))

    def refresh_manifest_card(self):
        """刷新首页版本摘要，浏览和轮询不修改已提交的执行快照。"""
        versions = self.host.manager.list_manifests()
        identity = self.host.manager.default_manifest_id()
        if self.current_manifest_id != identity:
            self.refresh_tasks()
        current = next((item for item in versions if item["manifest_id"] == identity), None)
        summary = self.manifest_summary(current) if current else identity[:8] if identity else tr('Not selected')
        if not versions:
            summary = tr('No available workflows detected')
        self.manifest_label.setText(tr('Current version') + " · " + summary if current else summary)
        self.manifest_label.setToolTip((identity or tr('No Manifest selected')) if versions else summary)
        self.show_manifest_notes(self.manifest_notes, current)
        self.latest_manifest_id = versions[0]["manifest_id"] if versions else None
        self.policy.display(identity, self.latest_manifest_id)
        self.latest_card.setVisible(bool(versions and self.latest_manifest_id != identity))
        if versions:
            self.latest_label.setText(tr('New version available') + " · " + self.manifest_summary(versions[0]).replace(' · ', '\n'))
            self.latest_label.setToolTip(versions[0]['manifest_id'])
            self.show_manifest_notes(self.latest_notes, versions[0])
        try:
            stat = (self.service.data_root / "agent-settings.json").stat()
            settings_stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            settings_stamp = None
        if getattr(self, "_agent_settings_stamp", None) != settings_stamp:
            self._agent_settings_stamp = settings_stamp
            self.coordinator.refresh_agent()

    def select_latest_manifest(self):
        """显式选择卡片展示的版本，仅影响后续运行。"""
        if (remote := getattr(self.service, "_remote_mcp", None)) is not None:
            remote.check_local("Default")
        if self.latest_manifest_id:
            self.policy.save(None)

    def choose_manifest(self):
        """筛选只影响浏览，显式设置默认版本后才更新 Default。"""
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('Version history'))
        dialog.resize(580, 460)
        layout = QVBoxLayout(dialog)
        from .run_editor import label
        notice = QLabel()
        notice.setText(label("已固定 ", "Pinned ") + self.policy.pin[:8] if self.policy.pin else
                       label("自动跟随最新 · 启动时选择兼容当前任务的最新本地版本",
                             "Follow latest · Use the latest compatible local version at start"))
        notice.setWordWrap(True)
        layout.addWidget(notice)
        modes = QHBoxLayout()
        auto = QPushButton(label("恢复自动跟随", "Follow latest") if self.policy.pin else
                           label("自动跟随最新", "Following latest"))
        auto.setObjectName("follow-latest")
        auto.setEnabled(self.policy.pin is not None)
        modes.addWidget(auto)
        pin_current = QPushButton(label("固定当前版本", "Pin current version"))
        pin_current.setEnabled(bool(self.current_manifest_id and self.current_manifest_id != self.policy.pin))
        modes.addWidget(pin_current)
        layout.addLayout(modes)
        layout.addWidget(QLabel(label("仅影响后续运行，已启动的任务继续使用原版本。",
                                      "Started runs keep their version.")))
        search = SearchLineEdit()
        search.setObjectName('manifest-history-search')
        search.setPlaceholderText(label("搜索版本号或更新说明", "Search versions or release notes"))
        search.setAccessibleName(search.placeholderText())
        layout.addWidget(search)
        choices = ListWidget()
        choices.setObjectName('manifest-history')
        choices.setAccessibleName(tr('Version history'))
        choices.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        delegate = ManifestResultDelegate(choices)
        choices.setItemDelegate(delegate)
        empty = QLabel()
        empty.setObjectName('manifest-history-empty')
        empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        versions = self.host.manager.list_manifests()
        current = self.host.manager.default_manifest_id()
        latest = versions[0]['manifest_id'] if versions else None
        self.policy.mark_seen(latest)
        outcomes = {}
        from .run_logs import retained_runs, run_summary
        for run_id in sorted(retained_runs(self.service.data_root), reverse=True)[:100]:
            try:
                row = run_summary(self.service.data_root, run_id)
                if row['finished_at']:
                    outcomes.setdefault(row['working_manifest_id'], row['status'])
            except (OSError, ValueError):
                continue
        for version in versions:
            identity = version['manifest_id']
            marks = []
            if identity in outcomes:
                marks.append(label("最近运行 ", "Last run ") + outcomes[identity])
            if identity == current:
                marks.append(tr('Current version'))
            if identity == latest:
                marks.append(tr('Latest version'))
            metadata = self.manifest_time(version) + (' · ' + ' / '.join(marks) if marks else '')
            notes = manifest_search_text(version['AdditionalMessage'])
            item = QListWidgetItem(identity)
            item.setData(Qt.ItemDataRole.UserRole, version)
            item.setData(NOTES_ROLE, notes)
            item.setData(METADATA_ROLE, metadata)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, '\n'.join(filter(None, (notes, identity, metadata))))
            item.setToolTip(identity)
            choices.addItem(item)
            if identity == current:
                choices.setCurrentItem(item)
        layout.addWidget(choices, 1)
        layout.addWidget(empty, 1)
        details = QPlainTextEdit()
        details.setObjectName('manifest-details')
        details.setReadOnly(True)
        details.setFixedHeight(110)
        details.setVisible(bool(versions))
        layout.addWidget(details)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        select_button = QPushButton(label('固定此版本', 'Pin version'))
        select_button.setObjectName('manifest-history-set-default')
        buttons.addButton(select_button, QDialogButtonBox.ButtonRole.ActionRole)
        for button in buttons.buttons():
            button.setAutoDefault(False)
        layout.addWidget(buttons)
        def selection_changed():
            item = choices.currentItem()
            version = item.data(Qt.ItemDataRole.UserRole) if item and not item.isHidden() else None
            from .migrations import incompatibility
            issue = ""
            text = ""
            if version:
                key = version["manifest_id"]
                data, errors = self.host.manager._read_json(self.host.manager.manifests_dir / (key + ".json"))
                try:
                    issue = incompatibility(self.service.data_root, data) if not errors else errors[0].message
                except (AttributeError, OSError, ValueError, TypeError):
                    issue = label("无法确认资源结构，请检查工作流。", "Cannot verify the resource format.")
                text = "\n\n".join(filter(None, (key, issue, version["AdditionalMessage"].strip())))
            select_button.setEnabled(bool(version and version["manifest_id"] != current and not issue))
            select_button.setToolTip(issue)
            details.setPlainText(text)
        choices.currentItemChanged.connect(selection_changed)

        def filter_versions(query):
            pattern = delegate.set_query(query)
            first_visible = -1
            for row in range(choices.count()):
                item = choices.item(row)
                matches = not pattern or pattern.search(item.text()) or pattern.search(item.data(NOTES_ROLE))
                item.setHidden(not matches)
                if matches and first_visible < 0:
                    first_visible = row
            selected = choices.currentItem()
            if not selected or selected.isHidden():
                choices.setCurrentRow(first_visible)
            choices.setVisible(first_visible >= 0)
            empty.setVisible(first_visible < 0)
            selection_changed()

        empty.setText(tr('No matching Manifests') if versions else tr('No available workflows detected'))
        search.setEnabled(bool(versions))
        search.textChanged.connect(filter_versions)
        search.returnPressed.connect(lambda: choices.setFocus() if choices.currentItem() else None)
        filter_versions('')
        search.setFocus()

        def select():
            if (remote := getattr(self.service, "_remote_mcp", None)) is not None:
                remote.check_local("Default")
            item = choices.currentItem()
            if item is None or item.isHidden():
                return
            self.policy.save(item.data(Qt.ItemDataRole.UserRole)['manifest_id'])
            dialog.accept()

        def follow():
            self.policy.save(None)
            dialog.accept()
        def pin():
            self.policy.save(current)
            dialog.accept()
        pin_current.clicked.connect(lambda: self._interact(pin))
        auto.clicked.connect(lambda: self._interact(follow))
        select_button.clicked.connect(lambda: self._interact(select))
        buttons.rejected.connect(dialog.reject)
        dialog.exec()

    def open_sharing(self, exporting):
        from .sharing_gui import open_sharing
        open_sharing(self, exporting=exporting)

    def imported_page_settings(self, identities):
        """隔离导入前的页面实例，重载时不再提交其旧值。"""
        from .user_pages import UserSettings
        self.page_store.value = UserSettings(self.service.data_root).value
        for page in self.business_pages:
            if page.page_id in identities:
                page.context.requires_reload = True
        self.render_state(self.service.status)

    def submit_pages(self):
        """运行与重载前强制提交所有已加载页面，错误保留页面身份。"""
        self.sync_page_settings(self.service.status)
        for page in self.business_pages:
            if page.context.requires_reload:
                continue
            try:
                page.context.save(page.widget.submit())
            except Exception as error:
                raise ValueError(tr('Page {0} ({1}) failed to submit: {2}').format(page.name, page.page_id, error)) from error

    def clean_details(self, text):
        from .agent_diagnostics import redact
        keys = set(self.host.secrets.values())
        if self.host.conversation:
            keys.update(self.host.conversation.log.keys)
        if self.coordinator.developer:
            keys.update(key for form in self.coordinator.developer.agent_forms() if (key := form.pending_key()))
        return redact(text, keys)

    def add_warning(self, message):
        message = self.clean_details(message)
        if message not in self.warning_history:
            self.warning_history.append(message)
        self.warning_button.show()

    def show_warnings(self):
        title = tr('Task and page notices') if self.task_warning.text() else tr('Previous notices (no current configuration issues)')
        dialog = MessageBox(title, "\n\n".join(self.warning_history), self)
        dialog.cancelButton.hide()
        dialog.yesButton.setText(tr('Close'))
        dialog.open()

    def refresh_tasks(self):
        """任务匹配保持原规则；空状态中性展示，实际异常与历史提示分开。"""
        from .user_pages import task_inputs
        issues = [self.clean_details(error) for error in self.page_errors]
        self.current_manifest_id = self.host.manager.default_manifest_id()
        self.current_supported = ()
        self.plan_tasks = ()
        if self.current_manifest_id:
            result = self.host.manager.load(self.current_manifest_id)
            if result.ok:
                plan = next(component for component in
                    result.loaded.components.values() if component.role == "automation_plan")
                self.current_supported, self.plan_tasks = plan.supported_task_ids, plan.plan_tasks
            else:
                for error in result.errors:
                    self.add_warning(error.message)
                    issues.append(self.clean_details(error.message))
                if getattr(self, "_failed_manifest", None) != self.current_manifest_id:
                    self._failed_manifest = self.current_manifest_id
                    message = tr('Manifest failed to load')
                    details = self.clean_details("\n".join(error.message for error in result.errors))
                    ErrorDialog(message, details, parent=self).open()
            if result.ok:
                self._failed_manifest = None
        while self.task_layout.count():
            item = self.task_layout.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self.task_rows = {}
        self.task_pages = {}
        self.run_tasks = {}
        from .limbus_network import TASK_ID
        from .user_pages import task_registrations
        from .i18n import current_language
        entries = task_registrations(self.business_pages, self.plan_tasks)
        builtin = {"mirror", "thread", "exp"}.intersection(entries, self.current_supported)
        self.use_editor = bool(self.plan_tasks or builtin)
        for task, page in entries.values():
            if task["id"] not in self.current_supported:
                continue
            if task["id"] == TASK_ID:
                continue
            self.run_tasks[task["id"]] = task
            self.task_pages[task["id"]] = page
            if self.use_editor:
                continue
            saved = self.page_store.task_setting(task["id"])
            row = QWidget()
            layout = FlowLayout(row)
            layout.setContentsMargins(9, 9, 9, 9)
            enabled = QCheckBox(display_name(task.get("names", {}), task["name"]))
            enabled.setToolTip(enabled.text())
            count = TaskCountSpinBox() if task["show_task_count"] else None
            enabled.setChecked(saved["enabled"])
            if count is not None:
                count.setValue(saved["count"])
            layout.addWidget(enabled)
            controls = QWidget()
            controls_layout = QHBoxLayout(controls)
            controls_layout.setContentsMargins(0, 0, 0, 0)
            if count is not None:
                controls_layout.addWidget(count)
            if page:
                jump = QPushButton(tr('Settings'))
                jump.clicked.connect(lambda _, widget=page.widget: self.switchTo(widget))
                controls_layout.addWidget(jump)
            layout.addWidget(controls)
            self.task_rows[task["id"]] = (enabled, count)
            enabled.toggled.connect(lambda _, identity=task["id"]: self._interact(lambda: self.save_task(identity)))
            if count is not None:
                count.valueChanged.connect(lambda _, identity=task["id"]: self._interact(lambda: self.save_task(identity)))
            self.task_layout.addWidget(row)
        self.refresh_editor()
        if not self.run_tasks and (not self.current_manifest_id or result.ok):
            empty_state = QWidget()
            empty_layout = QHBoxLayout(empty_state)
            empty_layout.setSpacing(8)
            icon = IconWidget(FluentIcon.INFO.icon(color=QColor("#808080")))
            icon.setFixedSize(16, 16)
            empty_layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
            empty = QLabel(tr('Choose a Manifest first.') if not self.current_manifest_id else
                           tr('No tasks match the current Manifest and loaded settings pages.'))
            empty.setWordWrap(True)
            empty_layout.addWidget(empty, 1)
            choose = QPushButton(tr("Version history…"))
            choose.clicked.connect(self.choose_manifest)
            empty_layout.addWidget(choose)
            self.task_layout.addWidget(empty_state)
        self.task_layout.addStretch()
        _, _, warnings = task_inputs(self.business_pages, self.current_supported, self.page_store, self.plan_tasks)
        # 未选 Manifest 或未声明循环任务是空状态，不改变底层 warning/次数契约。
        if self.current_manifest_id and self.current_supported:
            issues.extend(self.clean_details(warning) for warning in warnings)
        for issue in issues:
            self.add_warning(issue)
        self.task_warning.setText("\n".join(dict.fromkeys(issues)))
        self.task_warning.setVisible(bool(issues))
        self.warning_button.setIcon(InfoBarIcon.WARNING if issues else
                                    FluentIcon.INFO.icon(color=QColor("#808080")))
        self.warning_button.setToolTip(self.task_warning.text() if issues else tr('View previous notices (no current configuration issues)'))
        self.warning_button.setVisible(bool(issues or self.warning_history))

    def refresh_editor(self):
        """Plan 独立任务和内置任务使用序列编辑器，纯外部页面旧工作流保留原生表单。"""
        self.execution_card.setVisible(not self.use_editor)
        self.editor.setVisible(self.use_editor)
        if "network_card" in vars(self):
            self.refresh_network_settings()
        mirror = self.task_pages.get("mirror")
        self.editor.bind_mirror(mirror)
        if self.use_editor:
            self.editor.refresh()
        else:
            self.editor.keys = []
            self.editor.single = False

    def refresh_network_settings(self):
        from .limbus_network import TASK_ID
        installed = any(p.page_id == TASK_ID and any(t["id"] == TASK_ID for t in p.tasks)
                        for p in self.business_pages)
        self.network_card.setVisible(installed)
        if installed:
            with QSignalBlocker(self.network_toggle):
                self.network_toggle.setChecked(self.page_store.task_setting(TASK_ID)["enabled"])

    def save_network(self):
        """恢复授权保留现有受信动作的本机开关。"""
        from .limbus_network import TASK_ID
        try:
            self.page_store.save_task(TASK_ID, self.network_toggle.isChecked(),
                                      self.page_store.task_setting(TASK_ID)["count"])
        finally:
            with QSignalBlocker(self.network_toggle):
                self.network_toggle.setChecked(self.page_store.task_setting(TASK_ID)["enabled"])

    def manual_network(self):
        """一次性手动请求沿用已安装页面和助手校验，不修改恢复权限。"""
        from .limbus_network import optimize_limbus_network
        from .runtime import RunGate
        from .run_editor import label
        if QMessageBox.question(self, label("网络优选", "Network optimization"),
                label("测速并更新 Windows hosts 中的游戏域名映射？", "Test and update game entries in Windows hosts?")) != QMessageBox.StandardButton.Yes:
            return
        gate = RunGate()
        def execute():
            with self.service.activity("Network optimization"):
                return optimize_limbus_network(self.service.data_root, gate, manual=True)
        def done(result):
            messages = {"applied": label("优选已应用", "Applied"), "unchanged": label("已是优选地址", "Unchanged"),
                        "no_permission": label("请检查网络扩展页是否可用", "Check network extension availability")}
            self.network_result.setText(messages.get(result["status"], label("优选失败", "Failed")) + " · " + result["reason"])
        self.network_result.setText(label("正在测速…", "Testing…"))
        self.launch(execute, done)

    def save_task(self, identity):
        enabled, count = self.task_rows[identity]
        saved = self.page_store.task_setting(identity)
        self.page_store.save_task(identity, enabled.isChecked(), count.value() if count is not None else saved["count"])

    def prompt_repair_settings(self, value):
        """停止本次启动；只有明确选择关闭才持久修改自动修复开关。"""
        from .run_editor import label
        from .agent_settings import validate_settings
        try:
            validate_settings(value)
        except ValueError:
            reason = label("请检查服务地址和模型配置。", "Check the service URL and model settings.")
        else:
            reason = (label("请设置 API Key。", "Set an API key.") if value["provider"] == "deepseek"
                      else label("请先选择或填写模型 ID。", "Select or enter a model ID."))
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle(label("自动修复配置不完整", "Auto-repair setup incomplete"))
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(16)
        layout.addWidget(QLabel(f"{value['provider']} · {reason}"))
        layout.addWidget(QLabel(label("关闭后需重新点击启动，自动修复将保持关闭，直到你再次启用。",
                                      "After turning it off, start again. Auto-repair stays off until re-enabled.")))
        actions = QHBoxLayout()
        actions.addStretch()
        disable = QPushButton(label("关闭自动修复", "Turn off auto-repair"))
        configure = PrimaryPushButton(label("前往配置", "Configure"))
        actions.addWidget(disable)
        actions.addWidget(configure)
        layout.addLayout(actions)
        configure.setDefault(True)
        configure.clicked.connect(dialog.accept)
        dialog.accepted.connect(lambda: self.switchTo(self.runtime_view))

        def turn_off():
            if self.user_enabled.isEnabled():
                self.user_enabled.setChecked(False)
            dialog.close()

        disable.clicked.connect(turn_off)
        dialog.open()

    def plan_snapshot(self):
        """提交配置后固定 Manifest 和调度输入，不回读运行中的 GUI。"""
        from .user_pages import task_inputs
        if any(page.context.requires_reload for page in self.business_pages):
            raise ValueError(tr("Page settings were imported. Reload the application before running."))
        from .agent_settings import settings_document, load_settings, configuration_complete
        if settings_document(self.service.data_root)["user_enabled"]:
            if "runtime_settings" in vars(self):
                self.runtime_settings.submit()
            value = load_settings(self.service.data_root, side="user", for_use=False)
            if not configuration_complete(value, temporary_keys=self.host.secrets):
                self.prompt_repair_settings(value)
                return None
        from .limbus_network import TASK_ID
        previous = self.current_manifest_id
        steps = self.editor.snapshot() if self.use_editor else None
        self.submit_pages()
        self.refresh_tasks()
        if previous != self.current_manifest_id:
            raise ValueError(tr("The selected plan is no longer available."))
        repetitions, settings, _ = task_inputs(self.business_pages, self.current_supported, self.page_store, self.plan_tasks)
        if TASK_ID in repetitions:
            repetitions[TASK_ID] = 0
        kwargs = {}
        if steps is not None:
            from .sequences import freeze_steps
            pages = {key: (page.page_id if page else None, self.run_tasks[key]["show_task_count"])
                     for key, page in self.task_pages.items()}
            first = freeze_steps(steps[:1], repetitions, settings, pages)[0][0]
            repetitions = first.task_repetitions
            kwargs["_sequence"] = (steps, pages)
            kwargs["_single_task"] = self.editor.single
        return dict(manifest_id=self.current_manifest_id, task_repetitions=repetitions, settings=settings,
                    use_saved_config=False, **kwargs)

    def start_plan(self, *, scheduled=False):
        if self.editor.child_busy:
            raise ValueError("子会话任务尚未结束")
        self.policy.resolve(starting=True)
        plan = self.plan_snapshot()
        if plan is None:
            return
        self.running_sequence = (self.editor.plans[self.editor.index].get("schedule_id")
                                 if self.use_editor and not self.editor.single else None)
        if self.use_editor:
            request = self.llc.request(scheduled)
            if request:
                plan["_language_request"] = request
        if self.use_editor and self.editor.background:
            self.editor.run_child(plan)
            return
        self.service.start_plan(**plan)
        self.inline_run = self.use_editor
        if self.inline_run:
            run_id = self.service.status.get("run_id")
            self.editor.live.begin(plan["manifest_id"], run_id)
        self.owns_run = True
        self.render_state(self.service.status)

    def sync_page_settings(self, state):
        """提交前也读取失效通知，避免界面刷新尚未收到通知时回写旧值。"""
        changes = state.get("invalidated_page_settings", {})
        previous = self.coordinator.page_settings_changes
        if changes != previous:
            from .user_pages import UserSettings
            self.page_store.value = UserSettings(self.service.data_root).value
            self.coordinator.page_settings_changes = changes
            for page in self.business_pages:
                if changes.get(page.page_id) != previous.get(page.page_id):
                    page.context.requires_reload = True

    @Slot(dict)
    def render_state(self, state):
        if not hasattr(self, "start_button"):
            return
        self.sync_page_settings(state)
        local_busy = state["phase"] == "running" or bool(state.get("activity")) or bool(state.get("remote_control")) or self.closing
        busy = local_busy or self.editor.child_busy
        if "runtime_settings" in vars(self):
            self.user_enabled.setEnabled(not state.get("remote_control"))
            self.runtime_settings.render(busy or bool(self.jobs))
        if "data_maintenance" in vars(self):
            self.data_maintenance.render_actions(busy or bool(self.jobs))
        if "log_cleanup" in vars(self):
            self.log_cleanup.render_actions(busy or bool(self.jobs))
        self.llc.set_busy(busy or bool(self.jobs))
        if "llc_sync" in vars(self):
            self.llc_sync.setEnabled(not busy and not self.jobs)
            self.llc_toolbox.setEnabled(not busy and not self.jobs and not self.llc.checking)
        for button in vars(self).get("sharing_buttons", []):
            button.setEnabled(not busy and not self.jobs)
        if self.current_manifest_id != state["default_manifest_id"] or not hasattr(self, "_tasks_initialized"):
            self._tasks_initialized = True
            self.refresh_tasks()
        self.render_debug(state)
        if "reload_button" in vars(self):
            self.reload_button.setEnabled(not busy and not self.jobs and not self.coordinator.reloading)
        identity = state["default_manifest_id"]
        if getattr(self, "_rendered_manifest_id", None) != identity or not hasattr(self, "latest_manifest_id"):
            self._rendered_manifest_id = identity
            self.refresh_manifest_card()
        settings_reload = any(page.context.requires_reload for page in self.business_pages)
        from .run_editor import label
        ready = getattr(self, "_agent_ready", True) and not settings_reload
        self.start_hint.setText(tr("Page settings were imported. Reload the application before running.") if settings_reload else
                                "" if ready else label("自动修复配置不完整。点击启动可前往配置或关闭自动修复。",
                                                    "Auto-repair setup incomplete. Click Start to configure or turn it off."))
        self.start_hint.setVisible(not ready)
        self.start_button.setEnabled(not busy and not settings_reload and not self.jobs)
        controlled = bool(state.get("remote_control"))
        self.editor.setEnabled((not local_busy or self.owns_run) and not self.jobs)
        self.editor.version.setEnabled(not controlled)
        if self.owns_run and self.inline_run:
            self.editor.render_local(self.service.ui_snapshot(self.editor.live.run_id, self.editor.live.sequence)
                                     if state["phase"] == "finished" else state)
        self.editor.ready = not settings_reload
        self.editor.update_start()
        self.editor.start.setToolTip(self.start_hint.text())
        self.editor.hint.setText(self.start_hint.text())
        self.editor.hint.setVisible(not ready)
        if "network_card" in vars(self):
            self.network_card.setEnabled(not busy and not self.jobs and not settings_reload)
        self.latest_button.setEnabled(not controlled)
        for enabled, count in self.task_rows.values():
            enabled.setEnabled(not controlled)
            if count is not None:
                count.setEnabled(not controlled)
        for page in self.business_pages:
            page.widget.setEnabled(not controlled and not page.context.requires_reload)
        self.start_button.setToolTip(tr('The current activity has not finished') if busy else
                                    tr("Run the Default Manifest's Python Plan") if ready else self.start_hint.text())
        if self.owns_run and state["phase"] == "running" and not self.inline_run:
            if self.trial_dialog is None:
                from .developer_gui import TrialDialog
                self.trial_dialog = TrialDialog(self.service, self)
                self.trial_dialog.setWindowTitle(tr('Run'))
                self.trial_dialog.show()
            self.trial_dialog.render(state)
        elif self.owns_run and state["phase"] == "finished":
            if self.trial_dialog is not None:
                self.trial_dialog.done(QDialog.DialogCode.Accepted)
                self.trial_dialog.deleteLater()
                self.trial_dialog = None
            self.owns_run = False
            self.inline_run = False
            self.editor.update_start()
            result = state.get("result") or {}
            if result.get("fatal"):
                self.fatal_error(result_diagnostics(result))
            else:
                self.notifications.notify_result(result, disk=self.service.data_root.drive)
                update = state.get("default_update")
                if update:
                    self.notifications.notify(tr('Repaired version is now the default') if update["status"] == "changed"
                                              else tr('Could not automatically use the repaired version'),
                                              update["manifest_id"])

    def show_runtime_feedback(self, request):
        """在 GUI 线程展示父 Run 的人工请求，取消按钮停止该 Run。"""
        if request.done.is_set() or self.closing or self.service.status["phase"] != "running":
            request.close()
            return
        from .developer_gui import FeedbackDialog
        dialog = FeedbackDialog(request, self)
        from .run_editor import label
        dialog.setWindowTitle(label("AI 修复需要你的帮助", "AI repair needs your help"))
        dialog.cancel.setText(label("停止任务", "Stop task"))
        dialog.cancel.clicked.disconnect()
        dialog.cancel.clicked.connect(lambda: (self.service.stop(), request.close(), dialog.close()))
        self.runtime_feedback_dialog = dialog
        dialog.show()


class GuiCoordinator:
    """应用持有唯一服务和宿主；窗口可独立关闭或重新打开。"""

    def __init__(self, service, lifecycle, *, initialize_user_window=False):
        from .i18n import install_translations, load_language, resolve_language
        app = QApplication.instance()
        apply_appearance(app, load_application_settings(service.data_root).get("appearance", DEFAULT_APPEARANCE))
        icon_path = (Path(__file__).with_name("MagicAndWonder.ico") if getattr(sys, "frozen", False)
                     else Path(__file__).resolve().parents[2] / "MagicAndWonder.ico")
        app.setWindowIcon(QIcon(str(icon_path)))
        if not hasattr(app, "_lalc_language"):
            install_translations(app, resolve_language(load_language(service.data_root)))
        from .developer import DeveloperHost
        self.service, self.lifecycle = service, lifecycle
        self.host = DeveloperHost(service, default_candidate_root(service.data_root))
        self.user = None
        self.developer = None
        self.initialize_user_window = initialize_user_window
        self.check_llc = initialize_user_window
        self.resource_prompted = False
        self.reloading = False
        self.bridge = StateBridge(service, self.render_state)
        self.warning_history = []
        self.page_state = None
        self.ocr_check_thread = None

    def start_ocr_check(self):
        """后台运行一次本机 GPU 检查，完成后通过 GUI 线程刷新默认项。"""
        if ((self.ocr_check_thread is not None and self.ocr_check_thread.is_alive())
                or self.service.ocr_service.automatic_backend is not None
                or load_application_settings(self.service.data_root).get("ocr_backend") == "cpu"):
            return

        def check():
            self.service.ocr_service.prepare_startup()
            self.bridge.dirty.set()

        self.ocr_check_thread = threading.Thread(target=check, name="ocr-startup", daemon=True)
        self.ocr_check_thread.start()

    def open_window(self, developer=False):
        """复用已有窗口；已关闭的窗口可在同一服务上重新创建。"""
        if self.reloading:
            raise ValueError(tr('The application is reloading. Try again later.'))
        name = "developer" if developer else "user"
        window = getattr(self, name)
        if window is None:
            window = MainWindow(self.service, self.lifecycle, host=self.host, coordinator=self) if developer else UserWindow(
                self.service, self.lifecycle, host=self.host, coordinator=self)
            setattr(self, name, window)
            if not developer:
                QTimer.singleShot(0, window, window.mcp_controller.restore_control)
            if not developer and self.initialize_user_window:
                QTimer.singleShot(0, window, window.check_framework_releases)
                if not self.resource_prompted:
                    self.resource_prompted = True
                    QTimer.singleShot(0, window, lambda: window._interact(window.prompt_default_resources))
        self.refresh_agent()
        window.render_state(self.service.ui_snapshot())
        self.refresh_language_choice()
        window.showNormal()
        window.raise_()
        window.activateWindow()
        return window

    def refresh_agent(self):
        from .agent_settings import settings_document
        document = settings_document(self.service.data_root)
        from .agent_settings import load_settings, configuration_complete
        complete = configuration_complete(load_settings(self.service.data_root, side="user", for_use=False),
                                          temporary_keys=self.host.secrets)
        status = (tr('Enabled') if document["user_enabled"] else tr('Disabled')) + " · " + (tr('Configured') if complete else tr('Needs configuration'))
        if not self.user:
            return
        if "user_enabled" in vars(self.user):
            with QSignalBlocker(self.user.user_enabled):
                self.user.user_enabled.setChecked(document["user_enabled"])
        self.user._agent_summary = status
        if "agent_summary" in vars(self.user):
            self.user.agent_summary.setText(status)
        self.user.agent_status.setToolTip(tr("User Agent: {0} · {1}").format(document['user_provider'], status))
        self.user._agent_ready = not document["user_enabled"] or complete
        self.user.render_state(self.service.status)

    def busy(self, state):
        """两个窗口共用空闲门槛；MCP 待命本身不占用。"""
        thread = self.service._thread
        return (self.reloading or self.user is not None and self.user.editor.child_busy
                or state["phase"] == "running" or state.get("activity") or state.get("remote_control")
                or thread is not None and thread.is_alive()
                or any(window.jobs or window.closing for window in (self.user, self.developer) if window))

    def refresh_language_choice(self):
        """后台检查和两个窗口的活动均会影响语言入口。"""
        if self.user is not None and "language_choice" in vars(self.user):
            self.user.language_choice.setEnabled(self.can_switch_language())

    def can_switch_language(self):
        return not self.busy(self.service.status) and not (self.user is not None and self.user.checking_releases)

    def submit_window_settings(self):
        """先提交两个窗口中的可编辑表单，再保存任务和外置页面。"""
        for window in (self.user, self.developer):
            if window is not None:
                for form in window.agent_forms():
                    form.submit()
        if self.user is not None:
            for identity in self.user.task_rows:
                self.user.save_task(identity)
            self.user.submit_pages()

    def switch_language(self, selection):
        """占用共享活动，避免更换窗口时启动任务或授予 MCP 控制权。"""
        from .i18n import current_language, resolve_language, save_language
        if not self.can_switch_language():
            raise ValueError(tr('Cannot change the interface language while the application is busy.'))
        language = resolve_language(selection)
        try:
            with self.service.activity("Interface language"):
                if language == current_language():
                    save_language(self.service.data_root, selection)
                else:
                    self.submit_window_settings()
                    self._replace_translated_windows(language, selection)
        finally:
            self.refresh_language_choice()

    def _replace_translated_windows(self, language, selection):
        """新窗口和语言配置准备完成后才丢弃原窗口。"""
        from .i18n import change_translations, save_language
        app = QApplication.instance()
        old_user, old_developer, old_pages = self.user, self.developer, self.page_state
        old_warnings = self.warning_history
        runtime_feedback = getattr(self.service, "on_runtime_feedback", None)
        remote = self.service.remote_mcp if old_user is not None else None
        if remote is not None:
            remote_callbacks = remote.on_feedback, remote.on_page_preview, remote.on_manifest_switch
        new_user = new_developer = None
        pages = []
        active = app.activeWindow()
        focus = None
        try:
            with change_translations(app, language):
                if old_user is not None:
                    store, current_pages, errors = old_pages
                    widgets = {page.widget for page in current_pages}
                    for page in current_pages:
                        rebuilt = page.recreate(previous_context=page.context)
                        if rebuilt.widget in widgets:
                            raise ValueError(tr("Page {0} ({1}) returned an existing widget.").format(page.name, page.page_id))
                        widgets.add(rebuilt.widget)
                        pages.append(rebuilt)
                    self.page_state = (store, pages, errors)
                    self.warning_history = old_warnings.copy()
                    new_user = UserWindow(self.service, self.lifecycle, host=self.host, coordinator=self)
                    if "language_choice" in vars(old_user):
                        with QSignalBlocker(new_user.language_choice):
                            new_user.language_choice.setCurrentIndex(new_user.language_choice.findData(selection))
                        new_user.steam_directory.setText(old_user.steam_directory.text())
                    new_user.restore_framework_update(old_user)
                    if "debug_stack" in vars(old_user):
                        index = old_user.debug_stack.currentIndex()
                        new_user.debug_stack.setCurrentIndex(index)
                        new_user.debug_tabs.setCurrentItem(new_user.debug_stack.currentWidget().objectName())
                if old_developer is not None:
                    new_developer = MainWindow(self.service, self.lifecycle, host=self.host, coordinator=self)
                    new_developer.repair_page.restore_language_switch_draft(old_developer.repair_page)
                for old, new in ((old_user, new_user), (old_developer, new_developer)):
                    if new is not None:
                        route = old.pages.currentWidget().objectName()
                        page = new.pages.findChild(QWidget, route)
                        if page is not None and new.pages.indexOf(page) >= 0:
                            new.switchTo(page)
                        new.restoreGeometry(old.saveGeometry())
                        new.setWindowState(old.windowState() & ~Qt.WindowState.WindowActive)
                        new.render_state(self.service.ui_snapshot())
                self.user, self.developer = new_user, new_developer
                self.refresh_agent()
                save_language(self.service.data_root, selection)
        except BaseException:
            self.user, self.developer, self.page_state = old_user, old_developer, old_pages
            self.warning_history = old_warnings
            self.service.on_runtime_feedback = runtime_feedback
            if remote is not None:
                remote.on_feedback, remote.on_page_preview, remote.on_manifest_switch = remote_callbacks
            for window in (new_user, new_developer):
                if window is not None:
                    window.deleteLater()
            for page in pages:
                if page.widget.parent() is None:
                    page.widget.deleteLater()
            raise
        if old_user is not None:
            old_user.update_workspace = None
        for old, new in ((old_user, new_user), (old_developer, new_developer)):
            if old is not None:
                new.setVisible(old.isVisible())
                old_page, new_page = old.pages.currentWidget(), new.pages.currentWidget()
                if isinstance(old_page, QScrollArea) and isinstance(new_page, QScrollArea):
                    new_page.verticalScrollBar().setValue(old_page.verticalScrollBar().value())
                old.hide()
                old.deleteLater()
                if old is active:
                    focus = new
        if focus is not None:
            focus.raise_()
            focus.activateWindow()

    def request_reload(self, restart=None):
        """先保存并封闭所有入口，最终清理成功后才允许启动新进程。"""
        def check_idle():
            if self.busy(self.service.status):
                raise ValueError(tr('Cannot reload while either window has an activity or unfinished background operation.'))
        check_idle()
        parent = self.user or self.developer
        if sys.platform != "win32" and self.host.secrets:
            if QMessageBox.question(parent, tr('Reload'), tr('Restarting clears temporary API keys; you will need to enter them again. Continue?')) != QMessageBox.StandardButton.Yes:
                return
        self.submit_window_settings()
        check_idle()
        windows = tuple(name for name in ("user", "developer") if getattr(self, name) is not None)
        self.reloading = True
        for window in (self.user, self.developer):
            if window is not None:
                window.setEnabled(False)
        self.lifecycle.restart = lambda: (restart or self.restart_process)(windows)
        QApplication.instance().exit(0)

    @staticmethod
    def restart_process(windows):
        """清理完成后替换当前程序，保留终端启动链；认证不进入启动参数。"""
        command = [sys.executable]
        if not getattr(sys, "frozen", False):
            command += ["-m", "lalc"]
        command.append("--restore-gui=" + ",".join(windows))
        os.execv(command[0], command)

    def render_state(self, state):
        for window in (self.user, self.developer):
            if window is not None:
                window.render_state(state)
        if self.user is not None and "ocr_backend_choice" in vars(self.user):
            self.user.refresh_ocr_backend()
        self.refresh_language_choice()

    def closed(self, window):
        if window is self.user:
            window.editor.release_overview()
            for page in window.business_pages:
                page.widget.setParent(None)
            self.user = None
            if self.service.remote_mcp.transport is not None:
                self.service.remote_mcp.close()
            self.service.remote_mcp.on_feedback = None
            self.service.remote_mcp.on_page_preview = None
            self.service.remote_mcp.on_manifest_switch = None
        elif window is self.developer:
            self.developer = None
            self.refresh_agent()
        window.deleteLater()
        # 嵌入或离屏窗口可能尚未进入事件循环，提前 exit 会使下次模态对话立即返回。
        app = QApplication.instance()
        if self.user is None and self.developer is None and app.thread().loopLevel():
            app.exit(0)

    def shutdown(self):
        self.bridge.close()
        for window in (self.user, self.developer):
            if window is not None:
                window.shutdown()
                if self.reloading:
                    window.close()
        self.service.shutdown()
        if self.ocr_check_thread is not None:
            self.ocr_check_thread.join()


def run_gui(lifecycle: ApplicationLifecycle | None = None, *, developer=False, restore=(), ready=None,
            scheduled=None) -> int:
    """归并重复 GUI 入口，在唯一事件循环内持有双窗口。"""
    from .sharing import cleanup_staging
    cleanup_staging()
    if lifecycle is None:
        return run_application(lambda owner: run_gui(owner, developer=developer, restore=restore, ready=ready,
                                                    scheduled=scheduled))
    from .gui_instance import GuiInstance
    app = QApplication.instance() or QApplication(sys.argv)
    instance = GuiInstance()
    if instance.forward(developer, scheduled):
        return 0
    service = ApplicationService(default_data_root())
    service.maintain_logs()
    log_timer = QTimer(app)
    log_timer.setInterval(60_000)
    log_timer.timeout.connect(service.maintain_logs)
    log_timer.start()
    coordinator = GuiCoordinator(service, lifecycle, initialize_user_window=not scheduled)
    coordinator.check_llc = True
    from .schedule_queue import ScheduleQueue
    schedules = ScheduleQueue(coordinator, started=bool(scheduled))
    bridge = coordinator.bridge
    def open_requested(developer=False):
        schedules.auto_close = False
        try:
            coordinator.open_window(developer)
        except Exception as error:
            window = coordinator.user or coordinator.developer
            if window is not None:
                def fail():
                    raise error
                window._interact(fail)
            raise
    def stdio_endpoint():
        remote = getattr(service, "_remote_mcp", None)
        return remote.stdio_endpoint() if remote is not None else None

    instance.listen(open_requested, stdio_endpoint, schedules.enqueue)
    app.setQuitOnLastWindowClosed(False)
    bridge.fatal.connect(lambda details: (coordinator.user or coordinator.developer).fatal_error(details)
                         if coordinator.user or coordinator.developer else lifecycle.present_fatal(details))
    lifecycle.dispatch_fatal = bridge.fatal.emit
    def shutdown():
        try:
            coordinator.shutdown()
            result = service.status.get("result") or {}
            if result.get("fatal"):
                lifecycle.present_fatal(result_diagnostics(result))
        finally:
            instance.close()
    lifecycle.shutdown = shutdown
    interrupt_timer = QTimer(app)
    interrupt_timer.setInterval(100)
    interrupt_timer.timeout.connect(lifecycle.process_interrupt)
    interrupt_timer.start()
    try:
        if ready is not None:
            QTimer.singleShot(0, ready)
        windows = restore or (("developer" if developer else "user"),)
        if ("user" not in windows and (service.data_root / "remote-mcp" / "config.json").is_file()
                and service.remote_mcp.saved_transport != "off"):
            windows = (*windows, "user")
        for name in windows:
            coordinator.open_window(name == "developer")
        if scheduled:
            schedules.enqueue(scheduled)
        QTimer.singleShot(0, coordinator.start_ocr_check)
        return app.exec()
    finally:
        log_timer.stop()
        log_timer.deleteLater()
        schedules.timer.stop()
        interrupt_timer.stop()
        interrupt_timer.deleteLater()
