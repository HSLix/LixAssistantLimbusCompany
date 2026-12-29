"""General Settings 分享向导；分类审查、资源冲突及统一人工提交。"""

from contextlib import ExitStack
from pathlib import Path
import json
from datetime import datetime
import time
from typing import TypeVar, Callable, cast

from PySide6.QtCore import Qt, Signal, Slot, QEventLoop, QSignalBlocker, QTimer
from PySide6.QtGui import QBrush, QColor, QPixmap
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QStackedWidget, QWidget,
    QTreeWidget, QTreeWidgetItem, QTreeWidgetItemIterator, QListWidget, QListWidgetItem,
    QScrollArea, QFileDialog, QMessageBox, QProgressBar, QApplication, QHeaderView, QSplitter)
from qfluentwidgets import (BodyLabel, TitleLabel, PushButton, PrimaryPushButton, PlainTextEdit,
                            CheckBox, SegmentedWidget, StrongBodyLabel, isDarkTheme, qconfig)

from .i18n import current_language, tr
from .developer_gui import Operation
from .developer_session import saved_session_title
from .file_content import (file_operation, image_preview, content_bytes, ResourceUnknown,
                           content_hash, require_memory, TransferProgress, checkpoint)

from .page_packages import PageSnapshot
from .page_preview import PagePreviewDialog, PreviewRequest
from .sharing import (KINDS, SharingPackage, asset_files, asset_selection_errors, build_export, catalog_kind, image_size, json_bytes,
    import_selected, inspect_objects, installed_page, page_selection_errors, save_package,
    saved_settings_groups, sharing_activity)
from .user_pages import check_page_registration


CHANGE_COLORS = {
    "New": ("#16664d", "#8bdab7"),
    "Modified": ("#8b500f", "#f2c183"),
    "Same content": ("#5b6573", "#b6c0ce"),
    "Check failed": ("#a12637", "#ffa5b0"),
}


class SharingWorker(Operation):
    """复用已有后台任务生命周期；文件操作的取消只在安全检查点生效。"""
    progress = Signal(object)
    allow_unknown_space = False
    result = None
    error = None

    def run(self):
        last = [0.0]
        detailed = [False]
        def progress(done, total, name):
            if detailed[0]:
                return
            now = time.monotonic()
            if now - last[0] >= .05 or total and done == total:
                last[0] = now
                self.progress.emit((done, total, name))
        previous = [None]
        def details(value):
            detailed[0] = True
            now = time.monotonic()
            key = (value.phase, value.completed)
            if (key != previous[0] or now - last[0] >= .05 or value.finished
                    or value.total and value.completed == value.total):
                previous[0], last[0] = key, now
                self.progress.emit(value)
        with file_operation(lambda: self.cancel_requested, progress,
                            allow_unknown_space=self.allow_unknown_space, details=details):
            try:
                self.result = self.operation()
            except BaseException as error:
                self.error = error


T = TypeVar("T")


def sharing_task(parent, operation: Callable[[], T], *, allow_unknown_space=False,
                 title="Processing sharing files") -> T:
    """模态进度窗保持事件循环响应；取消须等 Worker 停止、完成清理再关闭。"""
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    quit_on_close = app.quitOnLastWindowClosed()
    app.setQuitOnLastWindowClosed(False)
    worker = SharingWorker(operation)
    worker.allow_unknown_space = allow_unknown_space or getattr(parent, "allow_unknown_space", False)
    heading = {"Export sharing package": tr("Export sharing package"),
               "Import sharing package": tr("Import sharing package"),
               "Downloading resource package…": tr("Downloading resource package…")}.get(title, tr("Processing sharing files") if title == "Processing sharing files" else title)
    phases = {"Preparing export files": tr("Preparing export files"), "Writing ZIP": tr("Writing ZIP"),
              "Extracting files": tr("Extracting files"), "Installing files": tr("Installing files"),
              "Finishing…": tr("Finishing…"), "Skipped": tr("Skipped")}
    class ProgressDialog(QDialog):
        @Slot(object)
        def update_progress(self, value):
            if worker.cancel_requested:
                return
            if isinstance(value, TransferProgress):
                if value.total:
                    bar.setRange(0, 100)
                    percent = 100 if value.finished else min(99, value.completed * 100 // value.total)
                    bar.setValue(percent)
                    overall_percent.setText(f"{percent}%")
                    count.setText(tr("Processed {0} / {1} files").format(value.completed, value.total))
                elif value.finished:
                    bar.setRange(0, 100)
                    bar.setValue(100)
                    overall_percent.setText("100%")
                    count.setText(tr("Processed {0} / {1} files").format(0, 0))
                label.setText(phases.get(value.phase, value.phase))
                filename.setText(filename.fontMetrics().elidedText(value.name, Qt.TextElideMode.ElideMiddle, 544))
                filename.setToolTip(value.name)
                file_bar.setRange(0, 100)
                percent = (100 if value.file_finished else
                           min(99, value.done * 100 // value.size) if value.size else 0)
                file_bar.setValue(percent)
                file_label.setText(tr("Current file {0}%").format(percent))
                return
            done, total, name = value
            if total:
                bar.setRange(0, 1000)
                bar.setValue(int(done * 1000 / total))
                overall_percent.setText(f"{int(done * 100 / total)}%")
            else:
                bar.setRange(0, 0)
                overall_percent.clear()
            if name in {"MirrorChyan", "GitHub"}:
                label.setText(tr("Downloading via {0}").format(tr(name)))
            else:
                label.setText(tr("Processing: {0}").format(name) if name else tr("Checking files and available resources…"))
        def reject(self):
            worker.cancel()
            cancel.setEnabled(False)
            label.setText(tr("Cancelling…"))
        def closeEvent(self, event):
            if worker.isRunning():
                self.reject()
                event.ignore()
            else:
                super().closeEvent(event)
    dialog = ProgressDialog(parent)
    dialog.setObjectName("sharingProgressDialog")
    dialog.setWindowTitle(heading)
    dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
    dialog.resize(600, 360)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(28, 24, 28, 24)
    layout.setSpacing(12)
    layout.addWidget(TitleLabel(heading))
    overall = QHBoxLayout()
    overall.addWidget(StrongBodyLabel(tr("Overall progress")))
    overall.addStretch()
    overall_percent = BodyLabel("")
    overall_percent.setObjectName("overallPercent")
    overall_percent.setMinimumWidth(48)
    overall_percent.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    overall.addWidget(overall_percent)
    layout.addLayout(overall)
    bar = QProgressBar()
    bar.setObjectName("overallProgress")
    bar.setTextVisible(False)
    bar.setFixedHeight(14)
    bar.setStyleSheet(f"QProgressBar {{ border: none; border-radius: 7px; background: rgba(128,128,128,0.18); }}"
                     "QProgressBar::chunk { border-radius: 7px; background: palette(highlight); }")
    bar.setRange(0, 0)
    layout.addWidget(bar)
    count = notice("")
    count.setObjectName("fileCount")
    layout.addWidget(count)
    layout.addSpacing(8)
    label = StrongBodyLabel(tr("Checking files and available resources…"))
    label.setObjectName("transferPhase")
    layout.addWidget(label)
    filename = BodyLabel("")
    filename.setObjectName("currentFilename")
    filename.setMinimumWidth(0)
    filename.setMaximumWidth(544)
    layout.addWidget(filename)
    file_bar = QProgressBar()
    file_bar.setObjectName("currentFileProgress")
    file_bar.setTextVisible(False)
    file_bar.setRange(0, 100)
    file_bar.setValue(0)
    file_bar.setFixedHeight(8)
    file_bar.setStyleSheet(f"QProgressBar {{ border: none; border-radius: 4px; background: rgba(128,128,128,0.18); }}"
                          "QProgressBar::chunk { border-radius: 4px; background: palette(highlight); }")
    layout.addWidget(file_bar)
    file_label = notice(tr("Current file {0}%").format(0))
    file_label.setObjectName("currentFilePercent")
    layout.addWidget(file_label)
    layout.addStretch()
    cancel = PushButton(tr("Cancel"))
    cancel.clicked.connect(dialog.reject)
    buttons = QHBoxLayout()
    buttons.addStretch()
    buttons.addWidget(cancel)
    layout.addLayout(buttons)
    worker.progress.connect(dialog.update_progress)
    worker.finished.connect(dialog.accept)
    worker.start()
    dialog.show()
    # 保持取消／绘制事件可用，即使宿主此前退出过 Qt 的嵌套模态循环。
    while not worker.wait(5):
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 5)
    app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 5)
    dialog.accept()
    worker.progress.disconnect(dialog.update_progress)
    dialog.deleteLater()
    app.setQuitOnLastWindowClosed(quit_on_close)
    error, result = worker.error, worker.result
    worker.error = worker.result = None
    worker.operation = lambda: None
    worker.deleteLater()
    if error is not None:
        if isinstance(error, ResourceUnknown) and str(error).startswith("无法获取磁盘") and not worker.allow_unknown_space:
            if QMessageBox.question(parent, tr("Disk capacity unknown"),
                    tr("Available disk space could not be checked. Continue anyway? Writes may fail."),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                parent.allow_unknown_space = True
                return sharing_task(parent, operation, allow_unknown_space=True, title=title)
        raise error
    return cast(T, result)


def title(kind):
    return {"workflow": tr("Workflow"), "assets": tr("Assets"),
            "pages": tr("Extension Pages"), "history": tr("Agent History"), "skills": tr("Skills"), "page_settings": tr("Page Settings")}[kind]


def notice(text):
    label = BodyLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def details(text=""):
    box = PlainTextEdit()
    box.setReadOnly(True)
    box.setPlainText(text)
    return box


def tree_items(tree):
    iterator = QTreeWidgetItemIterator(tree)
    while iterator.value():
        yield iterator.value()
        iterator += 1


def subtree_items(item):
    yield item
    for index in range(item.childCount()):
        yield from subtree_items(item.child(index))


def update_group_checks(tree, states):
    """父项的勾选状态仅汇总当前可操作的对象。"""
    for item in reversed(list(tree_items(tree))):
        children = {states[child] for index in range(item.childCount())
                    if (child := item.child(index)) in states}
        if item in states:
            children.add(states[item])
        if children:
            states[item] = next(iter(children)) if len(children) == 1 else Qt.CheckState.PartiallyChecked
            item.setCheckState(0, states[item])


def import_columns(tree):
    """把状态和处理固定在名称之外；长名称不会挤掉两列。"""
    tree.setHeaderHidden(False)
    tree.setHeaderLabels([tr("Name"), tr("Change"), tr("Import action")])
    tree.setStyleSheet("QTreeWidget::item { min-height: 26px; }")
    tree.setUniformRowHeights(True)
    tree.header().setStretchLastSection(False)
    tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    for column in (1, 2):
        tree.header().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)


def import_split(layout, tree, side):
    """以可调分栏保留列表与详情的阅读空间。"""
    splitter = QSplitter()
    splitter.setChildrenCollapsible(False)
    splitter.addWidget(tree)
    panel = QWidget()
    panel.setLayout(side)
    side.setContentsMargins(10, 0, 0, 0)
    side.insertWidget(0, StrongBodyLabel(tr("Change details")))
    splitter.addWidget(panel)
    splitter.setSizes([510, 540])
    layout.addWidget(splitter, 1)


def change_label(check, kind):
    """将静态差异与待执行的导入处理分开。"""
    if not check:
        return ""
    if check.get("errors"):
        return "Check failed"
    if check.get("same"):
        return "Same content"
    if ((kind == "pages" and check.get("before") is not None)
            or (kind == "page_settings" and check.get("current") is not None and bool(check["current"]))
            or check.get("conflict")):
        return "Modified"
    return "New"


def file_change_lines(changes):
    labels = {"added": tr("New"), "modified": tr("Modified"), "removed": tr("Removed")}
    return [f"{labels[change]} · {name}" for change in labels
            for name, kind in changes.items() if kind == change]


def asset_tree(names, *, for_import=False):
    """逻辑名直接参与选择，目录节点联动子项，默认只展开顶层。"""
    tree = QTreeWidget()
    tree.setHeaderHidden(True)
    nodes = {}
    for name in sorted(names):
        parent, prefix = tree.invisibleRootItem(), ""
        for segment in name.split("/"):
            prefix = prefix + "/" + segment if prefix else segment
            if prefix not in nodes:
                node = QTreeWidgetItem(parent, [segment])
                node.setToolTip(0, prefix)
                if for_import:
                    node.setCheckState(0, Qt.CheckState.Unchecked)
                else:
                    node.setFlags(node.flags() | Qt.ItemFlag.ItemIsAutoTristate)
                nodes[prefix] = node
            parent = nodes[prefix]
        leaf = parent
        leaf.setData(0, Qt.ItemDataRole.UserRole, name)
        leaf.setFlags(leaf.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        leaf.setCheckState(0, Qt.CheckState.Checked)
    tree.expandToDepth(0)
    return tree


def check_list(names, checked):
    widget = QListWidget()
    for name in names:
        item = QListWidgetItem(name, widget)
        item.setData(Qt.ItemDataRole.UserRole, name)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
    return widget


def selected_list(widget):
    return [widget.item(index).data(Qt.ItemDataRole.UserRole) for index in range(widget.count())
            if widget.item(index).checkState() == Qt.CheckState.Checked]


class SettingsTree(QTreeWidget):
    """页面父项联动配置分组，键盘和鼠标使用同一勾选状态。"""

    def __init__(self, *, for_import=False):
        super().__init__()
        self.for_import = for_import
        self.setHeaderHidden(True)
        self.setAccessibleName(tr("Page Settings"))
        self.leaves = {}

    def add_page(self, identity, label, groups, selected):
        parent = QTreeWidgetItem(self, [label])
        if groups:
            if not self.for_import:
                parent.setFlags(parent.flags() | Qt.ItemFlag.ItemIsAutoTristate)
            parent.setCheckState(0, Qt.CheckState.Unchecked)
        for key, group in (groups or {None: None}).items():
            item = QTreeWidgetItem(parent, [group["names"][current_language()]]) if group else parent
            item.setCheckState(0, Qt.CheckState.Checked if (identity, key) in selected else Qt.CheckState.Unchecked)
            self.leaves[identity, key] = item
        parent.setExpanded(True)

    def selected(self):
        return {key for key, item in self.leaves.items() if item.checkState(0) == Qt.CheckState.Checked}

    def toggle_all(self, checked, *, visible_only=False):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.blockSignals(True)
        for item in self.leaves.values():
            if not visible_only or not item.isHidden():
                item.setCheckState(0, state)
        self.blockSignals(False)

    def current_key(self):
        focused = self.currentItem()
        return next((key for key, item in self.leaves.items() if item == focused), None)


def settings_preview(values, fields, *, current=None):
    """优先显示配置条目和差异，素材逻辑名仅显示去掉公共前缀后的名称。"""
    def display(value, path=None):
        if path == ["preferences"] and isinstance(value, str):
            return {"default": tr("Default"), "prefer": tr("Prioritize"), "avoid": tr("Avoid if possible"),
                    "consume": tr("Consume first")}.get(value, value)
        return json.dumps(value, ensure_ascii=False, indent=2) if isinstance(value, (dict, list)) else str(value)

    lines = []
    for field, path in fields.items():
        if field not in values:
            continue
        value = values[field]
        local = (current or {}).get(field)
        if path is None or not isinstance(value, dict) or field in (current or {}) and not isinstance(local, dict):
            if current is not None and field in current and json_bytes(local) != json_bytes(value):
                lines.append(f"{field}\n{display(local)} → {display(value)}")
            else:
                lines.append(f"{field}\n{display(value)}")
            continue
        location = field
        for part in path:
            local = local if isinstance(local, dict) else {}
            for key, entry in (value.items() if isinstance(value, dict) else ()):
                if key == part:
                    continue
                if key in local and json_bytes(local[key]) != json_bytes(entry):
                    lines.append(f"{location}.{key}\n{display(local[key])} → {display(entry)}")
                else:
                    lines.append(f"{location}.{key}\n{display(entry)}")
            value = value.get(part, {}) if isinstance(value, dict) else {}
            local = local.get(part)
            location += "." + part
        local = local if isinstance(local, dict) else {}
        entries = []
        for key, entry in (value.items() if isinstance(value, dict) else ()):
            name = key.split("/", 2)[-1] if path == ["preferences"] else key
            if current is None:
                entries.append((0, f"{name}    {display(entry, path)}"))
            elif key not in local:
                entries.append((1, f"{name}    {display(entry, path)} · {tr('New')}"))
            elif json_bytes(entry) == json_bytes(local[key]):
                entries.append((2, f"{name}    {display(entry, path)} · {tr('Keeps local value')}"))
            else:
                entries.append((0, f"{name}    {display(local[key], path)} → {display(entry, path)}"))
        if entries:
            lines.extend(line for _, line in sorted(entries))
        else:
            lines.append(f"{field}\n{display(values[field])}")
    return "\n\n".join(lines)


def read_export_kind(manager, kind):
    """在后台准备单个分类的选择清单与显示信息。"""
    manifests = manager.list_manifests() if kind == "workflow" else []
    names = [item["manifest_id"] for item in manifests] if kind == "workflow" else catalog_kind(manager, kind)
    if kind == "page_settings":
        return names, saved_settings_groups(manager, names)
    labels = {}
    if kind in {"workflow", "history"}:
        summaries = {item["manifest_id"]: item["AdditionalMessage"] for item in manifests}
        titles = {}
        for identity in names:
            checkpoint()
            if kind == "workflow":
                path = manager.manifests_dir / f"{identity}.json"
                extra = summaries[identity]
            else:
                path = manager.data_root / identity
                extra = ""
                if identity.startswith("developer-sessions/"):
                    try:
                        extra, _ = saved_session_title(path, titles)
                    except (OSError, ValueError, KeyError, TypeError):
                        pass
            modified = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            labels[identity] = f"{identity}\n{extra}\n{modified}"
    return names, labels


class ExportDialog(QDialog):
    """选择对象后直接确认保存位置，再冻结实际文件并保存 ZIP。"""

    def __init__(self, window):
        super().__init__(window)
        self.window_host, self.manager = window, window.host.manager
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setWindowTitle(tr("Export Package"))
        self.resize(920, 720)
        layout = QVBoxLayout(self)
        layout.addWidget(TitleLabel(tr("Export Package")))
        layout.addWidget(notice(tr("Only selected objects are shared. Assets are independent of Workflow. Agent History is off by default.")))
        layout.addWidget(notice(tr("Assets are selected by default. Deselect groups you do not want to share.")))
        layout.addWidget(notice(tr("Page Settings shares saved values only. Unsaved edits, task counts and page availability are excluded.")))
        first = QWidget()
        choices = QVBoxLayout(first)
        self.selectors = {}
        self.settings_available = {}
        self.catalog_panels = {}
        self.catalog_queue = []
        self.catalog_worker = None
        self.catalog_closing = None
        self.select_tabs, panels = SegmentedWidget(), QStackedWidget()
        choices.addWidget(self.select_tabs)
        choices.addWidget(panels, 1)
        for kind in KINDS:
            self.select_tabs.addItem(kind, title(kind))
            panel = QWidget()
            column = QVBoxLayout(panel)
            status = notice("")
            status.hide()
            column.addWidget(status)
            retry = PushButton(tr("Retry"))
            retry.hide()
            retry.clicked.connect(lambda _, kind=kind: self.request_kind(kind))
            column.addWidget(retry, alignment=Qt.AlignmentFlag.AlignLeft)
            self.catalog_panels[kind] = column, status, retry
            panels.addWidget(panel)
        self.select_tabs.setCurrentItem("workflow")
        def visit(kind):
            panels.setCurrentIndex(KINDS.index(kind))
            if self.catalog_panels[kind][2].isHidden():
                self.request_kind(kind)
        self.select_tabs.currentItemChanged.connect(visit)
        layout.addWidget(first, 1)
        layout.addWidget(notice(tr("Privacy warning: conversations, screenshots, paths, source and resources may contain private information. No privacy scan is performed. Check before sharing.")))
        row = QHBoxLayout()
        row.addStretch()
        self.cancel_button = PushButton(tr("Cancel"))
        self.cancel_button.clicked.connect(self.reject)
        row.addWidget(self.cancel_button)
        self.next = PrimaryPushButton(tr("Save ZIP…"))
        self.next.clicked.connect(self.advance)
        row.addWidget(self.next)
        layout.addLayout(row)
        self.export_counts()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self, self.start_catalog)

    def start_catalog(self):
        self.request_kind("workflow")
        self.request_kind("assets")

    def request_kind(self, kind):
        if (self.catalog_closing is not None or kind in self.selectors or kind in self.catalog_queue
                or self.catalog_worker is not None and kind == self.catalog_kind):
            return
        _, status, retry = self.catalog_panels[kind]
        status.setText(tr("Loading data…"))
        status.show()
        retry.hide()
        self.catalog_queue.append(kind)
        self.load_next_kind()

    def load_next_kind(self):
        if self.catalog_worker is not None or not self.catalog_queue:
            return
        kind = self.catalog_kind = self.catalog_queue.pop(0)
        manager = self.manager
        self.catalog_worker = worker = SharingWorker(lambda: read_export_kind(manager, kind), self)
        worker.finished.connect(self.catalog_finished, Qt.ConnectionType.QueuedConnection)
        worker.start()

    @Slot()
    def catalog_finished(self):
        worker, self.catalog_worker = self.catalog_worker, None
        worker.deleteLater()
        if self.catalog_closing is not None:
            super().done(self.catalog_closing)
            return
        kind = self.catalog_kind
        _, status, retry = self.catalog_panels[kind]
        if worker.error is not None:
            status.setText(tr("Could not load this category. {0}").format(
                self.window_host.clean_details(str(worker.error))))
            retry.show()
        else:
            status.hide()
            self.populate_kind(kind, *worker.result)
        self.load_next_kind()

    def populate_kind(self, kind, names, info):
        """仅在 GUI 线程创建列表和勾选控件。"""
        if kind == "page_settings":
            widget = SettingsTree()
            self.settings_available = info
            for identity in names:
                spec = info.get(identity, {})
                widget.add_page(identity, spec.get("names", {}).get(current_language(), identity),
                                spec.get("groups"), set())
        else:
            widget = asset_tree(names) if kind == "assets" else check_list(names, False)
            if info:
                for index in range(widget.count()):
                    item = widget.item(index)
                    item.setText(info[item.data(Qt.ItemDataRole.UserRole)])
                    item.setToolTip(item.text())
        self.selectors[kind] = widget
        column, _, _ = self.catalog_panels[kind]
        buttons = QHBoxLayout()
        for label, checked in ((tr("Select all"), True), (tr("Select none"), False)):
            button = PushButton(label)
            button.clicked.connect(lambda _, checked=checked: self.set_export_selection(widget, checked))
            buttons.addWidget(button)
        column.addLayout(buttons)
        if kind == "page_settings":
            row = QHBoxLayout()
            row.addWidget(widget, 5)
            self.settings_details = details()
            row.addWidget(self.settings_details, 7)
            column.addLayout(row, 1)
            widget.currentItemChanged.connect(self.render_settings)
            widget.setCurrentItem(next(iter(widget.leaves.values()), None))
            self.render_settings()
        else:
            column.addWidget(widget, 1)
        widget.itemChanged.connect(lambda *_: self.export_counts())
        self.export_counts()

    def done(self, result):
        """等待当前读取退出后再结束模态窗口并释放分享互斥。"""
        self.catalog_closing = result
        self.catalog_queue.clear()
        if self.catalog_worker is not None:
            self.catalog_worker.cancel()
            self.cancel_button.setText(tr("Cancelling…"))
            self.setEnabled(False)
            return
        super().done(result)

    def export_counts(self):
        selection = self.selection()
        self.next.setEnabled({"workflow", "assets"} <= self.selectors.keys() and any(selection.values()))
        for kind, widget in self.selectors.items():
            selected = len(selection[kind])
            if kind == "page_settings":
                selected, count = len(widget.selected()), len(widget.leaves)
            elif kind == "assets":
                count = sum(item.data(0, Qt.ItemDataRole.UserRole) is not None for item in tree_items(widget))
            else:
                count = widget.count()
            self.select_tabs.setItemText(kind, title(kind) + f" ({selected}/{count})")

    def set_export_selection(self, widget, checked):
        if isinstance(widget, SettingsTree):
            widget.toggle_all(checked)
            self.export_counts()
            return
        widget.blockSignals(True)
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        if isinstance(widget, QTreeWidget):
            for item in tree_items(widget):
                if item.data(0, Qt.ItemDataRole.UserRole) is not None:
                    item.setCheckState(0, state)
        else:
            for index in range(widget.count()):
                widget.item(index).setCheckState(state)
        widget.blockSignals(False)
        self.export_counts()

    def selection(self):
        result = {kind: [] for kind in KINDS}
        for kind, widget in self.selectors.items():
            if kind == "page_settings":
                result[kind] = sorted({identity for identity, _ in widget.selected()})
            elif kind == "assets":
                result[kind] = [item.data(0, Qt.ItemDataRole.UserRole) for item in tree_items(widget)
                                if item.data(0, Qt.ItemDataRole.UserRole) is not None
                                and item.checkState(0) == Qt.CheckState.Checked]
            else:
                result[kind] = selected_list(widget)
        return result

    def render_settings(self, *_):
        key = self.selectors["page_settings"].current_key()
        if key is None:
            self.settings_details.setPlainText(tr("Select a settings group to see its saved values."))
            return
        identity, group = key
        if group is None:
            self.settings_details.setPlainText(tr("Entire page settings"))
            return
        spec = self.settings_available[identity]
        selected = spec["groups"][group]
        self.settings_details.setPlainText(selected["names"][current_language()] + "\n\n" +
            tr("Saved settings to export") + "\n\n" + settings_preview(spec["settings"], selected["fields"]))

    def advance(self):
        if not self.next.isEnabled():
            return
        try:
            selection = self.selection()
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
            filename, _ = QFileDialog.getSaveFileName(self, tr("Save shared package"), f"lalc-sharing-{stamp}.zip", "ZIP (*.zip)")
            if filename:
                selected_groups = {}
                tree = self.selectors.get("page_settings")
                if tree is not None:
                    chosen = tree.selected()
                    for identity, key in tree.leaves:
                        if key is not None and (identity, key) in chosen:
                            spec = self.settings_available[identity]
                            selected_groups.setdefault(identity, {"names": spec["names"], "groups": {}})["groups"][key] = spec["groups"][key]
                def save():
                    objects = build_export(self.manager, selection, settings_groups=selected_groups)
                    save_package(objects, filename)
                sharing_task(self, save, title="Export sharing package")
                self.accept()
        except InterruptedError:
            return
        except Exception as error:
            QMessageBox.warning(self, tr("Export failed"), self.window_host.clean_details(str(error)))


class ImportedPageReview:
    """只适配已检查的导入页面，不创建 Developer Session 或提前安装。"""

    def __init__(self, root, obj):
        self.root, self.obj = root, obj

    def package_path(self, filename, scope="installed"):
        return installed_page(self.root, filename)

    def check_registration(self, snapshot, page_id, tasks):
        target = installed_page(self.root, snapshot["filename"])
        check_page_registration(self.root / "pages", target if target.is_file() else target / "page.py", page_id, tasks)


class ImportDialog(QDialog):
    """查看、选择、静态检查、页面 Review 和最终确认分别记录。"""

    def __init__(self, window, package, *, checks=None):
        super().__init__(window)
        self.window_host, self.manager, self.package = window, window.host.manager, package
        self.allow_unknown_space = getattr(window, "allow_unknown_space", False)
        self.restart_requested = False
        self.selected = {obj["number"] for obj in package.objects if obj["kind"] not in {"skills", "page_settings"}}
        self.reviewed, self.review_failed, self.asset_actions = {}, {}, {}
        self.viewed, self.checks = set(), {}
        self.by_kind = {kind: [obj for obj in package.objects if obj["kind"] == kind] for kind in KINDS}
        self.selection_counts = {}
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setWindowTitle(tr("Import Package"))
        self.resize(1080, 800)
        layout = QVBoxLayout(self)
        layout.addWidget(TitleLabel(tr("Import Package")))
        layout.addWidget(notice(package.path.name))
        self.counter = notice("")
        overview = QHBoxLayout()
        self.change_counts = {}
        for status, colors in CHANGE_COLORS.items():
            badge = StrongBodyLabel()
            badge.setTextColor(*colors)
            badge.setContentsMargins(5, 8, 5, 8)
            overview.addWidget(badge, 1)
            self.change_counts[status] = badge
        qconfig.themeChangedFinished.connect(self.refresh_change_colors)
        self.changes_only = CheckBox(tr("Show changes only"))
        self.changes_only.setChecked(True)
        self.changes_only.toggled.connect(self.filter_changes)
        overview.addWidget(self.changes_only)
        layout.addLayout(overview)
        layout.addWidget(self.counter)
        self.tabs, self.stack = SegmentedWidget(), QStackedWidget()
        layout.addWidget(self.tabs)
        layout.addWidget(self.stack, 1)
        self.object_trees = {}
        self.workflow_details = details()
        workflow = self.panel("workflow")
        workflow_side = QVBoxLayout()
        self.workflow_name = notice("")
        workflow_side.addWidget(self.workflow_name)
        workflow_side.addWidget(self.workflow_details, 1)
        import_split(workflow, self.object_tree("workflow", self.render_workflow), workflow_side)
        assets = self.panel("assets")
        self.asset_count = notice("")
        assets.addWidget(self.asset_count)
        actions = QHBoxLayout()
        for label, action in ((tr("Replace all conflicts"), "replace"), (tr("Skip all conflicts"), "skip")):
            button = PushButton(label)
            button.clicked.connect(lambda _, action=action: self.asset_action(action))
            actions.addWidget(button)
        assets.addLayout(actions)
        self.assets = asset_tree([obj["id"] for obj in self.by_kind["assets"]], for_import=True)
        import_columns(self.assets)
        self.asset_side = QVBoxLayout()
        self.asset_summary = notice(tr("Select an Asset to inspect conflicts."))
        self.asset_side.addWidget(self.asset_summary)
        self.asset_changes = details()
        self.asset_side.addWidget(self.asset_changes, 1)
        asset_decisions = QHBoxLayout()
        self.asset_decisions = QWidget()
        self.asset_decisions.setLayout(asset_decisions)
        for caption, action in ((tr("Skip"), "skip"), (tr("Replace"), "replace")):
            button = PushButton(caption)
            button.clicked.connect(lambda _, action=action: self.asset_action(action, current_only=True))
            asset_decisions.addWidget(button)
        self.asset_side.addWidget(self.asset_decisions)
        self.asset_more = PushButton(tr("Show conflict details"))
        self.asset_more.setCheckable(True)
        self.asset_side.addWidget(self.asset_more)
        self.asset_detail_widget = QWidget()
        self.asset_detail_layout = QVBoxLayout(self.asset_detail_widget)
        self.asset_displayed = None
        self.asset_scroll = QScrollArea()
        self.asset_scroll.setWidgetResizable(True)
        self.asset_scroll.setWidget(self.asset_detail_widget)
        self.asset_scroll.hide()
        self.asset_more.toggled.connect(self.asset_scroll.setVisible)
        self.asset_more.toggled.connect(self.asset_changes.setHidden)
        self.asset_more.toggled.connect(self.render_asset)
        self.asset_side.addWidget(self.asset_scroll, 1)
        import_split(assets, self.assets, self.asset_side)
        self.assets.itemChanged.connect(self.asset_changed)
        self.assets.currentItemChanged.connect(self.render_asset)
        pages = self.panel("pages")
        self.pages = self.object_tree("pages", self.render_page)
        page_side = QVBoxLayout()
        self.page_name = notice("")
        page_side.addWidget(self.page_name)
        self.page_details = details()
        page_side.addWidget(self.page_details, 1)
        self.review_page = PushButton(tr("Review Page…"))
        self.review_page.clicked.connect(self.open_page_review)
        page_side.addWidget(self.review_page)
        page_side.addWidget(notice(tr("Review runs page Python in this application. Approval does not install it. Unreviewed pages require an extra installation confirmation.")))
        import_split(pages, self.pages, page_side)
        history = self.panel("history")
        self.histories = check_list([obj["id"] for obj in self.by_kind["history"]], True)
        history.addWidget(notice(tr("Imported history is a read-only archive. Conversations, baseline, Candidate and page drafts cannot restore a Session or replay tools.")))
        history.addWidget(self.histories, 1)
        self.history_details = details()
        history.addWidget(self.history_details, 1)
        self.histories.itemChanged.connect(lambda item: self.choose(self.number("history", item.data(Qt.ItemDataRole.UserRole)), item.checkState() == Qt.CheckState.Checked))
        self.histories.currentRowChanged.connect(self.render_history)
        skills = self.panel("skills")
        self.skills = self.object_tree("skills", self.render_skill)
        actions = QHBoxLayout()
        for label, action in ((tr("Replace all conflicts"), "replace"), (tr("Skip all conflicts"), "skip")):
            button = PushButton(label)
            button.clicked.connect(lambda _, action=action: self.skill_action(action))
            actions.addWidget(button)
        skills.addLayout(actions)
        skill_side = QVBoxLayout()
        self.skill_name = notice("")
        skill_side.addWidget(self.skill_name)
        self.skill_details = details()
        skill_side.addWidget(self.skill_details, 1)
        self.skill_decisions = QWidget()
        skill_decisions = QHBoxLayout(self.skill_decisions)
        for caption, action in ((tr("Skip"), "skip"), (tr("Replace"), "replace")):
            button = PushButton(caption)
            button.clicked.connect(lambda _, action=action: self.skill_action(action, current_only=True))
            skill_decisions.addWidget(button)
        skill_side.addWidget(self.skill_decisions)
        import_split(skills, self.skills, skill_side)
        settings = self.panel("page_settings")
        settings.addWidget(notice(tr("Page settings may contain private information. The matching page may not be installed; configuration compatibility is not verified.")))
        settings.addWidget(notice(tr("Select settings groups to import. Unselected groups keep their local values.")))
        self.only_missing_settings = CheckBox(tr("Only fill missing settings"))
        self.only_missing_settings.setChecked(True)
        self.only_missing_settings.toggled.connect(self.update_state)
        settings.addWidget(self.only_missing_settings)
        self.page_settings = SettingsTree(for_import=True)
        import_columns(self.page_settings)
        side = QVBoxLayout()
        actions = QHBoxLayout()
        self.settings_actions = QWidget()
        self.settings_actions.setLayout(actions)
        for label, action in ((tr("Replace"), "replace"), (tr("Skip"), "skip")):
            button = PushButton(label)
            button.clicked.connect(lambda _, action=action: self.settings_action(action))
            actions.addWidget(button)
        self.settings_details = details()
        self.settings_name = notice("")
        side.addWidget(self.settings_name)
        side.addWidget(self.settings_details, 1)
        side.addWidget(self.settings_actions)
        import_split(settings, self.page_settings, side)
        self.page_settings.itemChanged.connect(self.settings_changed)
        self.page_settings.currentItemChanged.connect(self.render_settings)
        self.error_box = notice("")
        layout.addWidget(self.error_box)
        self.trust = CheckBox(tr("I understand imported code and records are untrusted."))
        self.trust.toggled.connect(self.update_state)
        layout.addWidget(self.trust)
        controls = QHBoxLayout()
        recheck = PushButton(tr("Recheck"))
        recheck.clicked.connect(self.recheck)
        controls.addWidget(recheck)
        controls.addStretch()
        cancel = PushButton(tr("Cancel"))
        cancel.clicked.connect(self.reject)
        controls.addWidget(cancel)
        self.commit = PrimaryPushButton(tr("Import Selected"))
        self.commit.clicked.connect(self.submit)
        controls.addWidget(self.commit)
        layout.addLayout(controls)
        self.tabs.currentItemChanged.connect(self.visit)
        self.recheck(checks=checks)
        first = next(kind for kind in KINDS if self.by_kind[kind])
        self.tabs.setCurrentItem(first)
        self.visit(first)
        for tree in (*self.object_trees.values(), self.assets):
            item = next((item for item in tree_items(tree)
                         if not item.isHidden() and item.data(0, Qt.ItemDataRole.UserRole) is not None
                         and item.data(1, Qt.ItemDataRole.UserRole) != "Same content"), None)
            if item is not None:
                tree.setCurrentItem(item)
        if self.histories.count():
            self.histories.setCurrentRow(0)
        self.result_data = None

    def done(self, result):
        self.checks.clear()
        super().done(result)

    def panel(self, kind):
        self.tabs.addItem(kind, title(kind))
        widget = QWidget()
        layout = QVBoxLayout(widget)
        row = QHBoxLayout()
        self.selection_counts[kind] = notice("")
        row.addWidget(self.selection_counts[kind], 1)
        for label, checked in ((tr("Select all"), True), (tr("Select none"), False)):
            button = PushButton(label)
            button.clicked.connect(lambda _, kind=kind, checked=checked: self.set_kind_selected(kind, checked))
            row.addWidget(button)
        layout.addLayout(row)
        self.stack.addWidget(widget)
        return layout

    def object_tree(self, kind, render):
        tree = QTreeWidget()
        import_columns(tree)
        tree.setRootIsDecorated(False)
        self.object_trees[kind] = tree
        for obj in self.by_kind[kind]:
            item = QTreeWidgetItem(tree, [obj["id"]])
            item.setData(0, Qt.ItemDataRole.UserRole, obj["number"])
            item.setCheckState(0, Qt.CheckState.Checked if obj["number"] in self.selected else Qt.CheckState.Unchecked)
        tree.currentItemChanged.connect(render)
        tree.itemChanged.connect(lambda item, column: self.choose(
            item.data(0, Qt.ItemDataRole.UserRole), item.checkState(0) == Qt.CheckState.Checked) if column == 0 else None)
        return tree

    def current_object(self, kind):
        current = self.object_trees[kind].currentItem()
        number = current.data(0, Qt.ItemDataRole.UserRole) if current and not current.isHidden() else None
        return next((obj for obj in self.by_kind[kind] if obj["number"] == number), None)

    def set_kind_selected(self, kind, checked):
        visible_only = checked and self.changes_only.isChecked()
        if kind == "page_settings":
            if not self.page_settings.isEnabled():
                return
            self.page_settings.toggle_all(checked, visible_only=visible_only)
            self.choose_settings()
            return
        numbers = {obj["number"] for obj in self.by_kind[kind] if not visible_only
                   or change_label(self.checks.get(obj["number"], {}), kind) != "Same content"}
        self.selected.update(numbers) if checked else self.selected.difference_update(numbers)
        self.sync_selection()
        self.render_workflow()
        self.update_state()

    def number(self, kind, identity):
        return next((obj["number"] for obj in self.by_kind[kind] if obj["id"] == identity), None)

    def choose(self, number, checked):
        if number is not None:
            self.selected.add(number) if checked else self.selected.discard(number)
        self.update_state()

    def choose_settings(self, *_):
        self.selected.difference_update(obj["number"] for obj in self.by_kind["page_settings"])
        self.selected.update(number for number, _ in self.page_settings.selected())
        self.update_state()

    def settings_changed(self, item, column):
        if column != 0:
            return
        with QSignalBlocker(self.page_settings):
            for index in range(item.childCount()):
                child = item.child(index)
                if not child.isHidden():
                    child.setCheckState(0, item.checkState(0))
        self.choose_settings()

    def visit(self, kind):
        self.stack.setCurrentIndex(KINDS.index(kind))
        self.viewed.add(kind)
        self.update_state()

    def filter_changes(self):
        """只更改显示，不改变勾选；隐藏当前条目时刷新详情。"""
        self.update_state()
        self.render_asset()

    def recheck(self, *, checks=None):
        try:
            old = self.checks
            self.checks = checks if checks is not None else sharing_task(
                self, lambda: inspect_objects(self.manager, self.package), title="Import sharing package")
            if not old:
                self.selected.difference_update(obj["number"] for obj in self.package.objects
                    if change_label(self.checks[obj["number"]], obj["kind"]) == "Same content")
                self.sync_selection()
            for obj in self.package.objects:
                number = obj["number"]
                if old.get(number, {}).get("before") != self.checks[number].get("before"):
                    self.reviewed.pop(number, None)
                    self.asset_actions.pop(number, None)
            self.inspection_error = ""
            selected = self.page_settings.selected()
            focus = self.page_settings.current_key()
            self.page_settings.blockSignals(True)
            self.page_settings.clear()
            self.page_settings.leaves.clear()
            for obj in self.by_kind["page_settings"]:
                number = obj["number"]
                check = self.checks[number]
                name = check.get("names", {}).get(current_language(), obj["id"])
                self.page_settings.add_page(number, name, check.get("groups"), selected)
            self.page_settings.blockSignals(False)
            self.choose_settings()
            current = self.page_settings.leaves.get(focus)
            if current is None or current.isHidden():
                current = next((item for item in self.page_settings.leaves.values() if not item.isHidden()), None)
            self.page_settings.setCurrentItem(current)
        except Exception as error:
            self.inspection_error = self.window_host.clean_details(str(error))
        self.render_workflow()
        self.render_page()
        self.render_history()
        self.render_asset()
        self.update_state()

    def object_text(self, obj):
        check = self.checks.get(obj["number"], {})
        lines = [obj["id"], *check.get("errors", [])]
        if obj["kind"] == "workflow":
            lines = [tr("Package Manifest UUID: {0}").format(obj["id"]), *check.get("errors", [])]
            if check.get("uuid_conflict"):
                lines.extend([tr("UUID occupied. Proposed new UUID: {0}").format(check["manifest_id"]),
                              tr("The existing Manifest is not overwritten.")])
            if "component_count" in check:
                lines.append(tr("{0} registered components").format(check["component_count"]))
            lines.extend(["", tr("No Default change or automatic execution. Assets are imported separately.")])
        elif obj["kind"] == "pages":
            lines.extend([tr("Destination: {0}").format(Path("pages") / Path(obj["id"]).stem),
                          tr("Declared page identity: {0}").format(check.get("declarations", {})),
                          tr("Unreviewed runtime identity, loading and interface are not verified. Existing settings are kept. Reload manually after installation.")])
            if obj["number"] in self.reviewed:
                lines.append(tr("Reviewed page identity: {0}").format(self.reviewed[obj["number"]]["page_id"]))
        elif obj["kind"] == "skills":
            lines.append(tr("Destination: {0}").format(Path("skills") / obj["id"]))
        elif obj["kind"] == "page_settings":
            check = self.settings_change(check)
            lines.append(tr("Destination: {0}").format("user-settings.json"))
            lines.append(tr("Current settings:"))
            lines.append(json.dumps(check.get("current"), ensure_ascii=False, indent=2))
            lines.append(tr("Settings after import:"))
            lines.append(json.dumps(check.get("config"), ensure_ascii=False, indent=2))
        elif obj["kind"] == "history":
            lines.append(tr("Destination: {0}").format(self.manager.data_root / "imported-agent-history" / check.get("content_hash", "")))
        if "changed_files" in check:
            lines.extend(["", tr("File changes"), *file_change_lines(check["changed_files"])])
        if obj["kind"] in {"workflow", "history"}:
            lines.extend(["", tr("Files (including dependencies):"),
                          *(f"{name} · {record['size']} bytes" for name, record in sorted(obj["files"].items()))])
        return "\n".join(lines)

    def render_workflow(self, *_):
        obj = self.current_object("workflow")
        self.workflow_name.setText(obj["id"] if obj else "")
        self.workflow_details.setPlainText(self.object_text(obj) if obj else tr("No contents in this category."))

    def page_object(self):
        return self.current_object("pages")

    def render_page(self, *_):
        obj = self.page_object()
        self.page_name.setText(self.object_name(obj) if obj else "")
        self.review_page.setEnabled(obj is not None and not self.checks.get(obj["number"], {}).get("errors"))
        self.page_details.setPlainText(self.object_text(obj) if obj else tr("No contents in this category."))

    def render_history(self, *_):
        row = self.histories.currentRow()
        self.history_details.setPlainText(self.object_text(self.by_kind["history"][row]) if row >= 0 else tr("No contents in this category."))

    def asset_changed(self, item, column):
        if column != 0:
            return
        filtered = self.changes_only.isChecked()
        identities = {entry.data(0, Qt.ItemDataRole.UserRole) for entry in subtree_items(item)
                      if not filtered or entry.data(1, Qt.ItemDataRole.UserRole) != "Same content"}
        numbers = {obj["number"] for obj in self.by_kind["assets"] if obj["id"] in identities}
        if item.checkState(0) == Qt.CheckState.Checked:
            self.selected.update(numbers)
        else:
            self.selected.difference_update(numbers)
        self.update_state()

    def skill_action(self, action, *, current_only=False):
        current = self.current_object("skills")
        for obj in self.by_kind["skills"]:
            if (not current_only or obj is current) and self.checks.get(obj["number"], {}).get("conflict"):
                self.asset_actions[obj["number"]] = action
        self.update_state()

    def render_skill(self, *_):
        obj = self.current_object("skills")
        self.skill_name.setText(obj["id"] if obj else "")
        self.skill_details.setPlainText(self.object_text(obj) if obj else tr("No contents in this category."))
        self.skill_decisions.setVisible(bool(obj and self.checks.get(obj["number"], {}).get("conflict")))

    def settings_action(self, action):
        key = self.page_settings.current_key()
        if key is not None and key[1] is None and self.checks[key[0]].get("conflict"):
            self.asset_actions[key[0]] = action
        self.update_state()

    def settings_change(self, check):
        """按当前导入方式展示实际写入值。"""
        if self.only_missing_settings.isChecked() and "missing_config" in check:
            return {**check, "config": check["missing_config"], "same": check["missing_same"], "conflict": False}
        return check

    def render_settings(self, *_):
        key = self.page_settings.current_key()
        if key is not None and self.page_settings.leaves[key].isHidden():
            key = None
        self.settings_name.clear()
        self.settings_actions.setVisible(key is not None and key[1] is None
                                         and self.settings_change(self.checks[key[0]]).get("conflict", False))
        if key is None:
            self.settings_details.setPlainText(tr("Select a settings group to inspect the changes."))
            return
        number, group = key
        if group is None:
            obj = next(obj for obj in self.by_kind["page_settings"] if obj["number"] == number)
            self.settings_name.setText(obj["id"])
            self.settings_details.setPlainText(self.object_text(obj))
            return
        change = self.settings_change(self.checks[number]["groups"][group])
        item = self.page_settings.leaves[key]
        self.settings_name.setText(f"{item.parent().text(0)} / {item.text(0)}")
        lines = [tr("Current settings:"), "", settings_preview(change["current"], change["fields"]), "",
                 tr("Settings after import:"), "",
                 settings_preview(change["config"], change["fields"], current=change["current"])]
        self.settings_details.setPlainText("\n".join(lines))

    def current_asset_identity(self):
        """筛选时用作目录的同内容素材组不提供变更详情。"""
        item = self.assets.currentItem()
        if item is None or item.isHidden() or (
            self.changes_only.isChecked() and item.data(1, Qt.ItemDataRole.UserRole) == "Same content"
        ):
            return None
        return item.data(0, Qt.ItemDataRole.UserRole)

    def asset_action(self, action, *, current_only=False):
        identity = self.current_asset_identity()
        self.asset_actions.update({obj["number"]: action for obj in self.by_kind["assets"]
                                   if (not current_only or obj["id"] == identity) and self.checks.get(obj["number"], {}).get("conflict")})
        self.render_asset()
        self.update_state()

    def render_asset(self, *_):
        if not hasattr(self, "asset_detail_layout"):
            return
        while self.asset_detail_layout.count():
            item = self.asset_detail_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.deleteLater()
        identity = self.current_asset_identity()
        if identity != self.asset_displayed:
            self.asset_more.setChecked(False)
            self.asset_displayed = identity
        obj = next((obj for obj in self.by_kind["assets"] if obj["id"] == identity), None)
        if obj is None:
            self.asset_summary.setText(tr("Select an Asset to inspect conflicts."))
            self.asset_changes.clear()
            self.asset_decisions.hide()
            self.asset_more.setEnabled(False)
            return
        check = self.checks.get(obj["number"], {})
        changes = check.get("changed_files", {})
        lines = list(check.get("errors", []))
        if check.get("asset_target"):
            if check.get("previous_asset_target"):
                lines.append(f"{tr('Current')}: {check['previous_asset_target']}")
            lines.append(f"{tr('New')}: {check['asset_target']}")
        self.asset_changes.setPlainText("\n".join(lines or file_change_lines(changes) or [tr(change_label(check, "assets"))]))
        self.asset_decisions.setVisible(bool(check.get("conflict")))
        self.asset_more.setEnabled(not check.get("errors"))
        self.render_asset_summary()
        if not self.asset_more.isChecked():
            return
        try:
            old = asset_files(self.manager.data_root, identity) or {}
            new = self.package.files(obj)
            def prepare_previews():
                previews, used = {}, 0
                for files in (old, new):
                    for name, content in files.items():
                        if name == "asset-tag.json" or content_hash(content) in previews:
                            continue
                        try:
                            preview = image_preview(content, (240, 160))
                            require_memory((used + len(preview)) * 4)
                            used += len(preview)
                            previews[content_hash(content)] = preview
                        except InterruptedError:
                            raise
                        except (OSError, ValueError):
                            previews[content_hash(content)] = None
                return previews
            try:
                previews = sharing_task(self, prepare_previews, title="Import sharing package")
            except InterruptedError:
                self.asset_more.setChecked(False)
                return
            for name in sorted(set(old) | set(new)):
                if name == "asset-tag.json":
                    self.asset_detail_layout.addWidget(notice(name))
                    for label, files in ((tr("Current images"), old), (tr("Imported images"), new)):
                        self.asset_detail_layout.addWidget(notice(label + ": " + files.get(name, b"").decode("utf-8", errors="replace")))
                    continue
                row = QHBoxLayout()
                for label, files in ((tr("Current images"), old), (tr("Imported images"), new)):
                    content = files.get(name)
                    column = QWidget()
                    column_layout = QVBoxLayout(column)
                    caption = notice(label + "\n" + name[:12] + "…" + name[-8:])
                    caption.setToolTip(name)
                    column_layout.addWidget(caption)
                    widget = notice(tr("Not included"))
                    widget.setMinimumHeight(170)
                    widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    column_layout.addWidget(widget)
                    if content:
                        try:
                            preview = previews.get(content_hash(content))
                            if preview is None:
                                raise ValueError("Preview unavailable")
                            pixmap = QPixmap()
                            pixmap.loadFromData(preview)
                            widget.setPixmap(pixmap.scaled(240, 160, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                            widget.setToolTip(label + "\n" + name)
                            widget.setAccessibleName(label + " " + name)
                        except Exception:
                            widget.setText(label + ": " + tr("Image preview unavailable"))
                    row.addWidget(column)
                holder = QWidget()
                holder.setLayout(row)
                self.asset_detail_layout.addWidget(holder)
        except Exception as error:
            self.asset_summary.setText(self.window_host.clean_details(str(error)))

    def render_asset_summary(self):
        identity = self.current_asset_identity()
        obj = next((obj for obj in self.by_kind["assets"] if obj["id"] == identity), None)
        if obj is None:
            self.asset_summary.setText(tr("Select an Asset to inspect conflicts."))
            return
        check = self.checks.get(obj["number"], {})
        self.asset_summary.setText(tr("{0}: {1} changed files. Action: {2}").format(
            identity, len(check.get("changed_files", {})), tr(self.object_action(obj, check))))

    def object_name(self, obj):
        if obj["kind"] != "pages":
            return obj["id"]
        name = self.checks.get(obj["number"], {}).get("declarations", {}).get("PAGE_NAME")
        return f"{name} · {obj['id']}" if isinstance(name, str) and name != obj["id"] else obj["id"]

    def object_action(self, obj, check):
        number = obj["number"]
        if check.get("errors"):
            return "Blocked"
        if obj["kind"] == "pages" and number in self.review_failed:
            return "Review failed"
        if number not in self.selected:
            return "Not selected"
        if obj["kind"] == "pages":
            return "Reviewed" if number in self.reviewed else "Not reviewed"
        if obj["kind"] == "workflow" and check.get("uuid_conflict"):
            return "Import as new version"
        if check.get("same"):
            return "No import needed"
        if check.get("conflict"):
            return {"replace": "Replace", "skip": "Skip"}.get(self.asset_actions.get(number), "Decision needed")
        return "Import"

    def refresh_change_colors(self):
        """系统主题变化时，仅刷新当前树的状态文字颜色。"""
        dark = isDarkTheme()
        for tree in (self.assets, self.page_settings, *self.object_trees.values()):
            with QSignalBlocker(tree):
                for item in tree_items(tree):
                    status = item.data(1, Qt.ItemDataRole.UserRole)
                    if status in CHANGE_COLORS:
                        item.setForeground(1, QColor(CHANGE_COLORS[status][dark]))

    def update_state(self, *_):
        if not hasattr(self, "commit"):
            return
        for kind in KINDS:
            self.tabs.setItemText(kind, f"{title(kind)} · {len(self.by_kind[kind])}" +
                                  (" 🔴" if self.by_kind[kind] and kind not in self.viewed else ""))
            if kind == "page_settings":
                count, total = len(self.page_settings.selected()), len(self.page_settings.leaves)
            else:
                count, total = sum(obj["number"] in self.selected for obj in self.by_kind[kind]), len(self.by_kind[kind])
            self.selection_counts[kind].setText(tr("{0}/{1} selected").format(count, total))
        nonempty = {kind for kind in KINDS if self.by_kind[kind]}
        errors = [self.inspection_error] if getattr(self, "inspection_error", "") else []
        conflicts = 0
        for obj in self.package.objects:
            number = obj["number"]
            check = self.checks.get(number, {})
            if obj["kind"] == "page_settings":
                check = self.settings_change(check)
            if check.get("conflict"):
                conflicts += obj["kind"] == "assets"
                if number in self.selected and number not in self.asset_actions:
                    errors.append(tr("Choose Replace or Skip for each selected conflict (Assets / Skills / Page Settings)."))
            if number in self.selected:
                errors.extend(check.get("errors", []))
                if number in self.review_failed:
                    errors.append(self.review_failed[number])
        if self.checks:
            try:
                extra = page_selection_errors(self.manager, self.package, self.checks, self.selected, self.reviewed)
                errors.extend(message for messages in extra.values() for message in messages)
                refs = asset_selection_errors(self.manager, self.package, self.checks, self.selected, self.asset_actions)
                errors.extend(message for messages in refs.values() for message in messages)
            except Exception as error:
                errors.append(self.window_host.clean_details(str(error)))
        count = sum(len(check.get("changed_files", [])) for obj in self.by_kind["assets"] if (check := self.checks.get(obj["number"], {})).get("conflict"))
        self.asset_count.setText(tr("Asset conflicts: {0} groups, {1} files").format(conflicts, count))
        totals = dict.fromkeys(("New", "Modified", "Same content", "Check failed"), 0)
        filtered = self.changes_only.isChecked()

        def show_status(item, name, full_name, status, action):
            item.setText(0, name)
            item.setToolTip(0, full_name)
            item.setText(1, tr(status))
            item.setText(2, tr(action))
            item.setData(1, Qt.ItemDataRole.UserRole, status)
            if status in CHANGE_COLORS:
                item.setForeground(1, QColor(CHANGE_COLORS[status][isDarkTheme()]))
            else:
                item.setForeground(1, QBrush())
            item.setHidden(filtered and status == "Same content")
            if status:
                totals[status] += 1

        self.assets.blockSignals(True)
        asset_objects = {obj["id"]: obj for obj in self.by_kind["assets"]}
        asset_states = {}
        for item in reversed(list(tree_items(self.assets))):
            identity = item.data(0, Qt.ItemDataRole.UserRole)
            if identity is not None:
                obj = asset_objects[identity]
                check = self.checks.get(obj["number"], {})
                status = change_label(check, "assets")
                show_status(item, identity.rsplit("/", 1)[-1], identity, status, self.object_action(obj, check))
                state = Qt.CheckState.Checked if obj["number"] in self.selected else Qt.CheckState.Unchecked
                if not filtered or status != "Same content":
                    asset_states[item] = state
                else:
                    item.setCheckState(0, state)
                    item.setText(1, "")
                    item.setText(2, "")
            has_visible_child = any(not item.child(index).isHidden() for index in range(item.childCount()))
            if has_visible_child or identity is None:
                item.setHidden(filtered and not has_visible_child)
        update_group_checks(self.assets, asset_states)
        self.assets.blockSignals(False)
        for kind, tree in self.object_trees.items():
            tree.blockSignals(True)
            for index, obj in enumerate(self.by_kind[kind]):
                check = self.checks.get(obj["number"], {})
                name = self.object_name(obj)
                show_status(tree.topLevelItem(index), name, name, change_label(check, kind), self.object_action(obj, check))
            tree.blockSignals(False)
        for obj in self.by_kind["history"]:
            check = self.checks.get(obj["number"], {})
            status = change_label(check, "history")
            if status:
                totals[status] += 1
        self.page_settings.blockSignals(True)
        selected_groups = self.page_settings.selected()
        settings_states = {}
        for obj in self.by_kind["page_settings"]:
            number = obj["number"]
            check = self.checks.get(number, {})
            for key, group in (check.get("groups") or {None: check}).items():
                item = self.page_settings.leaves.get((number, key))
                if item is None:
                    continue
                group = self.settings_change(group)
                name = item.text(0)
                full_name = f"{item.parent().text(0)} / {name}" if item.parent() else name
                action = self.object_action(obj, group) if key is None else (
                    "Not selected" if (number, key) not in selected_groups else "No import needed" if group["same"]
                    else "Will overwrite" if group["conflict"] else "Import")
                show_status(item, name, full_name, change_label(group, "page_settings"), action)
                if not item.isHidden():
                    settings_states[item] = item.checkState(0)
                if item.parent():
                    item.parent().setHidden(filtered and all(item.parent().child(index).isHidden()
                                                              for index in range(item.parent().childCount())))
        update_group_checks(self.page_settings, settings_states)
        self.page_settings.blockSignals(False)
        for status, count in totals.items():
            self.change_counts[status].setText(f"{tr(status)}  {count}")
        self.counter.setText(tr("{0}/{1} categories viewed").format(len(self.viewed & nonempty), len(nonempty)))
        self.render_workflow()
        self.render_page()
        self.render_skill()
        self.render_asset_summary()
        self.render_settings()
        self.error_box.setText("\n".join(dict.fromkeys(errors)))
        self.commit.setEnabled(bool(self.selected) and nonempty <= self.viewed and not errors and self.trust.isChecked())

    def open_page_review(self):
        obj = self.page_object()
        if obj is None:
            return
        number = obj["number"]
        check = self.checks[number]
        if check["errors"]:
            return
        package = check["package"]
        snapshot = {"filename": obj["id"], "replace": check["before"] is not None,
                    "source": content_bytes(package.files["page.py"]), "package": package, "sha256": package.sha256}
        request = PreviewRequest(ImportedPageReview(self.manager.data_root, obj), snapshot,
            tr("Imported page package. Check code, resources and effects on existing settings. Approval is only for this version."),
            ("sharing", number), data_root=self.manager.data_root, review_only=True)
        dialog = PagePreviewDialog(request, self.window_host)
        if dialog.ready:
            dialog.exec()
        result = request.result or {}
        if result.get("status") == "reviewed":
            self.reviewed[number] = {**result, "before": check["before"]}
            self.review_failed.pop(number, None)
        elif result.get("status") == "preview_failed":
            self.review_failed[number] = result["error"]
        self.render_page()
        self.update_state()

    def submit(self):
        self.update_state()
        if not self.commit.isEnabled():
            return
        for obj in self.by_kind["workflow"]:
            check = self.checks[obj["number"]]
            if obj["number"] in self.selected and check.get("uuid_conflict"):
                message = tr("Manifest UUID {0} is already occupied and cannot be overwritten. New UUID {1} has been allocated for this import. Continue?").format(obj["id"], check["manifest_id"])
                if QMessageBox.question(self, tr("Manifest UUID already used"), message, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                    return
        unreviewed = [obj["id"] for obj in self.by_kind["pages"] if obj["number"] in self.selected and obj["number"] not in self.reviewed]
        if unreviewed:
            message = tr("Install these pages without Review? Runtime identity, loading and interface have not been verified; they may fail after reload.") + "\n\n" + "\n".join(unreviewed)
            if QMessageBox.question(self, tr("Unreviewed pages"), message, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        settings_groups, overwrites = {}, []
        if not self.page_settings.isEnabled():
            self.selected.difference_update(obj["number"] for obj in self.by_kind["page_settings"])
        for number, key in sorted(self.page_settings.selected()):
            if key is not None:
                settings_groups.setdefault(number, set()).add(key)
                group = self.settings_change(self.checks[number]["groups"][key])
                if group["conflict"]:
                    overwrites.append(self.page_settings.leaves[number, key].parent().text(0) + " · " + group["names"][current_language()])
        if overwrites:
            confirmation = QMessageBox(QMessageBox.Icon.Question, tr("Confirm settings overwrites"), "",
                                       QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
            confirmation.setTextFormat(Qt.TextFormat.PlainText)
            confirmation.setText(tr("Imported values will overwrite local values in these groups:") + "\n\n" + "\n".join(overwrites))
            confirmation.setDefaultButton(QMessageBox.StandardButton.No)
            if confirmation.exec() != QMessageBox.StandardButton.Yes:
                return
        try:
            only_missing = self.only_missing_settings.isChecked()
            self.result_data, self.restart_requested = run_import(self, self.window_host, lambda: import_selected(self.manager, self.package, self.checks, self.selected,
                asset_actions=self.asset_actions, reviewed=self.reviewed, allow_unreviewed=bool(unreviewed),
                settings_groups=settings_groups, confirm_settings_overwrites=bool(overwrites), only_missing_settings=only_missing),
                defer_restart=getattr(self, "defer_restart", False))
            if self.result_data["failed"] and not self.restart_requested:
                for obj in self.package.objects:
                    if any(item["kind"] == obj["kind"] and item["id"] == obj["id"] for item in self.result_data["completed"]):
                        self.selected.discard(obj["number"])
                self.sync_selection()
                self.recheck()
            else:
                self.accept()
        except Exception as error:
            QMessageBox.warning(self, tr("Import failed"), self.window_host.clean_details(str(error)))
            self.recheck()

    def sync_selection(self):
        for kind, widget in self.object_trees.items():
            widget.blockSignals(True)
            for index, obj in enumerate(self.by_kind[kind]):
                widget.topLevelItem(index).setCheckState(
                    0, Qt.CheckState.Checked if obj["number"] in self.selected else Qt.CheckState.Unchecked)
            widget.blockSignals(False)
        self.histories.blockSignals(True)
        for index, obj in enumerate(self.by_kind["history"]):
            self.histories.item(index).setCheckState(
                Qt.CheckState.Checked if obj["number"] in self.selected else Qt.CheckState.Unchecked)
        self.histories.blockSignals(False)
        self.page_settings.blockSignals(True)
        for (number, _), item in self.page_settings.leaves.items():
            if number not in self.selected:
                item.setCheckState(0, Qt.CheckState.Unchecked)
        self.page_settings.blockSignals(False)


def run_import(parent, window, operation, *, defer_restart=False):
    """执行导入，通知已变更的页面配置并展示完整或部分结果。"""
    result = sharing_task(parent, operation, title="Import sharing package")
    imported_settings = {item["id"] for item in result["completed"]
                         if item["kind"] == "page_settings" and item.get("status") == "imported"}
    if imported_settings:
        window.imported_page_settings(imported_settings)
    if defer_restart and not result["failed"]:
        return result, False
    lines = [tr("Completed: {0}").format(len(result["completed"]))]
    for item in result["completed"]:
        status = {"skipped": tr("Skipped"), "imported": tr("Imported"), "installed": tr("Installed")}.get(item.get("status"), item.get("manifest_id", item.get("path", "")))
        lines.append(f"{title(item['kind'])} · {item['id']} · {status}")
    if failed := result["failed"]:
        lines.extend([tr("Failed: {0}").format(f"{title(failed['kind'])} · {failed['id']} · {failed['error']}"),
                      tr("Not processed: {0}").format(", ".join(title(item["kind"]) + " · " + item["id"] for item in result["unprocessed"]))])
    if imported_settings:
        lines.append(tr("Page settings were imported. Reload the application before running."))
    installed_pages = any(item["kind"] == "pages" and item.get("reload_required") for item in result["completed"])
    if installed_pages:
        lines.append(tr("Pages were installed. Restart the application to use them."))
    message = window.clean_details("\n".join(lines))
    if defer_restart or not (imported_settings or installed_pages):
        QMessageBox.information(parent, tr("Import results"), message)
        return result, False
    dialog = QMessageBox(QMessageBox.Icon.Information, tr("Import results"), "", parent=parent)
    dialog.setTextFormat(Qt.TextFormat.PlainText)
    dialog.setText(message)
    restart = dialog.addButton(tr("Restart now"), QMessageBox.ButtonRole.AcceptRole)
    later = dialog.addButton(tr("Restart later"), QMessageBox.ButtonRole.RejectRole)
    dialog.setDefaultButton(later)
    dialog.setEscapeButton(later)
    dialog.exec()
    return result, dialog.clickedButton() is restart


class ResourceImportDialog(QDialog):
    """官方资源更新的快捷入口；打开详情时结束此窗口。"""

    def __init__(self, window, package, checks):
        super().__init__(window)
        self.setWindowTitle(tr("Import Package"))
        self.resize(490, 150)
        self.restart_requested = False
        self.window_host, self.package, self.checks = window, package, checks
        from .default_resources import first_official_import, official_names
        from .run_editor import label
        self.manager = window.host.manager
        self.first_import = first_official_import(self.manager.data_root)
        self.result_data = None
        self.defer_restart = False
        self.selected = {obj["number"] for obj in package.objects
                         if (obj["kind"] != "page_settings" or self.first_import)
                         and not checks[obj["number"]].get("same") and not checks[obj["number"]].get("missing_same")}
        self.asset_actions = {obj["number"]: "replace" for obj in package.objects
                              if obj["kind"] in {"assets", "skills"} and checks[obj["number"]].get("conflict")}
        self.settings_groups = {number: set(check["groups"]) for number, check in checks.items() if "groups" in check}
        self.install_pages = any(obj["kind"] == "pages" and obj["number"] in self.selected for obj in package.objects)
        blocked = (any(check["errors"] for check in checks.values())
                   or page_selection_errors(self.manager, package, checks, self.selected, {})
                   or asset_selection_errors(self.manager, package, checks, self.selected, self.asset_actions))
        layout = QVBoxLayout(self)
        self.blocked = bool(blocked)
        self.names = official_names(package, current_language()) if self.first_import else []
        if blocked:
            layout.addWidget(notice(tr("Resource checks found issues. Open details to review them.")))
        elif not self.selected:
            layout.addWidget(notice(label("本地内容已是最新。", "Local resources are up to date.")))
        else:
            layout.addWidget(notice(label("将替换冲突素材、技能和扩展页面，保留本地配置。",
                                          "Replace conflicting assets, skills and extension pages. Keep local settings.")))
        if self.names:
            layout.addWidget(notice(label("首次导入将使用官方配置：", "Initial official settings: ") + " · ".join(self.names)))
        controls = QHBoxLayout()
        detail_button = PushButton(tr("View details"))
        detail_button.clicked.connect(self.accept)
        controls.addWidget(detail_button)
        controls.addStretch()
        cancel = PushButton(tr("Cancel"))
        cancel.clicked.connect(self.reject)
        controls.addWidget(cancel)
        self.commit = PrimaryPushButton(tr("Import and install extension pages") if self.install_pages else tr("Import"))
        self.commit.setEnabled(not blocked and bool(self.selected))
        self.commit.clicked.connect(self.submit)
        controls.addWidget(self.commit)
        layout.addLayout(controls)

    def submit(self):
        if not self.commit.isEnabled():
            return
        try:
            self.result_data, self.restart_requested = run_import(self, self.window_host, lambda: import_selected(
                self.manager, self.package, self.checks, self.selected, asset_actions=self.asset_actions,
                reviewed={}, allow_unreviewed=self.install_pages, settings_groups=self.settings_groups,
                only_missing_settings=True), defer_restart=self.defer_restart)
        except Exception as error:
            QMessageBox.warning(self, tr("Import failed"), self.window_host.clean_details(str(error)))
        self.reject()


def open_sharing(window, *, exporting, resource=None, automatic=False, defer_restart=False, preview=False):
    """活动互斥覆盖选择、Review 和提交；退出任意路径释放锁及暂存资料。"""
    if window.jobs or window.closing:
        raise ValueError(tr("An operation has not finished."))
    with sharing_activity(window.service), ExitStack() as cleanup:
        if exporting:
            dialog = ExportDialog(window)
            try:
                dialog.exec()
            finally:
                if dialog.catalog_worker is not None:
                    dialog.reject()
                    dialog.catalog_worker.wait()
                dialog.deleteLater()
            return
        if resource is None:
            filename, _ = QFileDialog.getOpenFileName(window, tr("Choose shared package"), "", "ZIP (*.zip)")
            if not filename:
                return
        root = window.service.data_root
        try:
            if resource is not None:
                from .default_resources import check_default_package
                from .framework_update import UpdateVersionChanged, download_resource
                from .work_files import WorkDirectory
                work = root / "work"
                work.mkdir(parents=True, exist_ok=True)
                filename = Path(cleanup.enter_context(WorkDirectory(dir=work, prefix="resource-update-"))) / resource.name
                try:
                    sharing_task(window, lambda: download_resource(resource, filename, root=root), title="Downloading resource package…")
                except UpdateVersionChanged:
                    raise ValueError(tr("The resource version changed. Check for updates again.")) from None
                except ValueError:
                    raise ValueError(tr("Could not download or verify the resource package. Check your CDK or try again later.")) from None
            package = sharing_task(window, lambda: SharingPackage(filename, root), title="Import sharing package")
        except InterruptedError:
            return
        cleanup.callback(package.close)
        if resource is not None:
            check_default_package(package)
            try:
                checks = sharing_task(window, lambda: inspect_objects(window.host.manager, package), title="Import sharing package")
            except InterruptedError:
                return
            quick = ResourceImportDialog(window, package, checks)
            quick.defer_restart = defer_restart
            dialog = quick
            # 仅校验通过的官方包允许快捷安装，首次配置必须先展示实际名称。
            if automatic and not quick.blocked and not quick.names:
                if quick.selected:
                    quick.submit()
            elif preview or quick.exec() == QDialog.DialogCode.Accepted:
                dialog = ImportDialog(window, package, checks=checks)
                dialog.defer_restart = defer_restart
                if not quick.first_import:
                    dialog.page_settings.setEnabled(False)
                dialog.exec()
        else:
            dialog = ImportDialog(window, package)
            dialog.exec()
        if resource is not None:
            from .default_resources import record_viewed_resource
            from .resource_version import RESOURCE_VERSION_FORMAT
            from .runtime import atomic_write_json
            record_viewed_resource(root, resource)
            result = getattr(dialog, "result_data", None)
            complete = not quick.blocked and not quick.selected
            if result and not result["failed"]:
                required = {(obj["kind"], obj["id"]) for obj in package.objects
                            if obj["number"] in quick.selected and obj["kind"] != "page_settings"}
                imported = {(item["kind"], item["id"]) for item in result["completed"]
                            if item.get("status") != "skipped"}
                complete = required <= imported
            if complete:
                atomic_write_json(root / "installed-resource.json",
                                  {"version": resource.exported.strftime(RESOURCE_VERSION_FORMAT)})
    # 重启的空闲检查要求共享活动已结束。
    if dialog.restart_requested:
        window.coordinator.request_reload()
    if resource is not None:
        return complete
