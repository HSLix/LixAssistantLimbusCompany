"""运行首页共用的实时日志，完整历史仍由日志页负责。"""
import json
from datetime import datetime
from time import monotonic

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QApplication, QAbstractItemView, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, FluentIcon, PushButton, SearchLineEdit,
                            StrongBodyLabel, TogglePushButton, ToolButton, isDarkTheme)

from .run_editor import label, row
from .run_log_gui import log_time
from .run_logs import image_path


class HomeLog(QWidget):
    """保留最近 300 条业务记录，回看时只更新未读数量。"""

    def __init__(self, editor):
        super().__init__()
        self.editor = editor
        self.run_id = self.started = None
        self.sequence = self.unread = 0
        self.focused = False
        self.level = ""
        self.follow = True
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 4, 0, 0)
        self.status = BodyLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.full = PushButton(label("完整日志", "Full log"))
        self.full.setToolTip(label("首页显示最近 300 条记录，点击查看完整日志", "View all entries beyond the latest 300"))
        self.full.clicked.connect(self.open_history)
        self.zoom = ToolButton(FluentIcon.ZOOM_IN)
        self.zoom.setToolTip(label("放大 / 还原", "Expand / restore"))
        self.zoom.clicked.connect(self.toggle_focus)
        self.fold = ToolButton(FluentIcon.CHEVRON_DOWN_MED)
        self.fold.clicked.connect(lambda: self.expand(self.content.isHidden()))
        row(box, StrongBodyLabel(label("运行日志", "Run log")), self.status, None,
            self.full, self.zoom, self.fold)
        self.ai_status = BodyLabel()
        self.ai_status.setTextFormat(Qt.TextFormat.PlainText)
        self.ai_status.setWordWrap(True)
        box.addWidget(self.ai_status)
        self.ai_status.hide()
        self.content = QWidget()
        box.addWidget(self.content, 1)
        layout = QVBoxLayout(self.content)
        layout.setContentsMargins(0, 0, 0, 0)
        self.filters = {}
        for key, title in [("", label("全部", "All")), ("warning", label("警告", "Warnings")),
                           ("error", label("错误", "Errors"))]:
            button = TogglePushButton(title)
            button.clicked.connect(lambda _, k=key: self.filter(k))
            self.filters[key] = button, title
        self.search = SearchLineEdit()
        self.search.setPlaceholderText(label("搜索日志", "Search logs"))
        self.search.setMinimumWidth(100)
        self.search.setMaximumWidth(240)
        self.search.textChanged.connect(lambda: self.filter(self.level))
        self.copy = ToolButton(FluentIcon.COPY)
        self.copy.setToolTip(label("复制详情", "Copy details"))
        self.copy.clicked.connect(self.copy_current)
        self.copy.setEnabled(False)
        self.picture = PushButton(label("截图", "Image"))
        self.picture.hide()
        self.picture.clicked.connect(self.preview)
        row(layout, *(b for b, _ in self.filters.values()), None, self.search, self.picture, self.copy)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setColumnCount(3)
        self.tree.setColumnWidth(0, 112)
        self.tree.setColumnWidth(1, 88)
        self.tree.setRootIsDecorated(False)
        self.tree.setWordWrap(True)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.tree.setMinimumHeight(76)
        self.tree.setStyleSheet("QTreeWidget{background:transparent;border:0;font-size:14px;}"
                                "QTreeWidget::item{padding:5px 3px;border-bottom:1px solid rgba(128,128,128,32);}")
        self.tree.currentItemChanged.connect(self.selection)
        self.tree.verticalScrollBar().valueChanged.connect(self.scrolled)
        layout.addWidget(self.tree, 1)
        self.latest = PushButton()
        self.latest.clicked.connect(self.jump)
        layout.addWidget(self.latest)
        self.latest.hide()
        self.clock = QTimer(self, interval=1000)
        self.clock.timeout.connect(self.tick)
        self.hide()

    def tick(self):
        seconds = int(monotonic() - self.started)
        self.status.setText(f"{self.summary}  {seconds//3600:02}:{seconds//60%60:02}:{seconds%60:02}")

    def begin(self, identity, run_id=None):
        """每次执行只清理上一轮的界面缓存。"""
        self.tree.clear()
        self.picture.hide()
        self.copy.setEnabled(False)
        self.run_id = run_id
        self.full.setVisible(bool(run_id))
        self.sequence = self.unread = 0
        self.summary = label("运行中", "Running") + "  ·  " + identity[:8]
        self.started = monotonic()
        self.tick()
        self.clock.start()
        self.search.clear()
        self.filter("")
        self.show()
        self.expand(True)
        self.jump()

    def finish(self, text):
        self.ai_status.hide()
        self.clock.stop()
        self.summary = text
        self.tick()

    def open_history(self):
        owner = self.editor.owner
        owner.open_log(self.run_id)

    def expand(self, value):
        if self.focused and not value:
            self.toggle_focus()
        self.content.setVisible(value)
        self.fold.setIcon(FluentIcon.CHEVRON_DOWN_MED if value else FluentIcon.CHEVRON_RIGHT_MED)
        self.fold.setToolTip(label("收起", "Collapse") if value else label("展开", "Expand"))
        if value:
            height = self.editor.splitter.height()
            self.editor.splitter.setSizes([height * 3 // 5, height * 2 // 5])
        if self.follow:
            QTimer.singleShot(0, self.tree.scrollToBottom)

    def toggle_focus(self):
        """同一个日志视图移至任务列表右侧，保留筛选与阅读位置。"""
        editor = self.editor
        position = self.tree.verticalScrollBar().value()
        if self.focused:
            editor.splitter.addWidget(self)
            editor.details.setVisible(bool(editor.steps()))
            editor.splitter.setSizes(self.sizes)
        else:
            if self.content.isHidden():
                self.expand(True)
            self.sizes = editor.splitter.sizes()
            editor.details.hide()
            editor.body.addWidget(self, 4)
        self.focused = not self.focused
        self.zoom.setIcon(FluentIcon.ZOOM_OUT if self.focused else FluentIcon.ZOOM_IN)
        self.show()
        QTimer.singleShot(0, self.tree.scrollToBottom if self.follow else
                          lambda: self.tree.verticalScrollBar().setValue(position))

    def scrolled(self, value):
        bar = self.tree.verticalScrollBar()
        self.set_follow(value >= bar.maximum() - 3)

    def set_follow(self, value):
        self.follow = value
        if value:
            self.unread = 0
            self.latest.hide()
        elif self.latest.isHidden():
            self.latest.setText(label("回到最新", "Jump to latest"))
            self.latest.show()

    def jump(self):
        self.set_follow(True)
        self.tree.scrollToBottom()

    def selection(self, item, previous):
        self.copy.setEnabled(item is not None)
        self.image_row = None
        if item and self.run_id:
            record = item.data(1, Qt.ItemDataRole.UserRole)
            path = image_path(self.editor.owner.service.data_root, self.run_id, record)
            if path and path.is_file():
                self.image_row = {"record": record, "image": path, "dimensions": (16, 9)}
        self.picture.setVisible(self.image_row is not None)

    def preview(self):
        if self.image_row:
            self.editor.owner.log_page.preview(self.image_row)

    def copy_current(self):
        item = self.tree.currentItem()
        if item:
            record = item.data(1, Qt.ItemDataRole.UserRole)
            QApplication.clipboard().setText(json.dumps(record, ensure_ascii=False, indent=2))

    def toPlainText(self):
        return "\n".join(self.tree.topLevelItem(i).text(2) for i in range(self.tree.topLevelItemCount()))

    def filter(self, level):
        self.level = level
        query = self.search.text().casefold()
        counts = dict.fromkeys(self.filters, 0)
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            kind = item.data(0, Qt.ItemDataRole.UserRole)
            if kind in counts:
                counts[kind] += 1
            hidden = bool(level and level != kind) or query not in item.data(2, Qt.ItemDataRole.UserRole)
            item.setHidden(hidden)
            if hidden and item.isSelected():
                self.tree.setCurrentItem(None)
        for key, (button, title) in self.filters.items():
            button.setChecked(key == level)
            button.setText(f"{title} {counts[key]}" if key else title)

    def append(self, records):
        """仅投影面向用户的事件，后台子会话没有时间时显示接收时间。"""
        from .developer_gui import _run_log_entry
        added = 0
        follow = self.follow
        anchor = self.tree.itemAt(8, 2)
        offset = self.tree.visualItemRect(anchor).top() if anchor else 0
        for record in records:
            seq = record.get("sequence")
            if seq is not None:
                if seq <= self.sequence:
                    continue
                self.sequence = seq
            if record.get("ai_status"):
                self.ai_status.setText(record["message"])
                self.ai_status.show()
            elif record.get("event") in {"run_started", "agent_recheck_started", "agent_returned", "run_finished"}:
                self.ai_status.hide()
            entry = _run_log_entry(record)
            if not entry:
                continue
            kind, message = entry
            when = log_time(record.get("recorded_at"))[-8:] if self.run_id else datetime.now().strftime("%H:%M:%S")
            title = {"info": label("信息", "Info"), "warning": label("警告", "Warning"),
                     "error": label("错误", "Error")}[kind]
            item = QTreeWidgetItem(self.tree, [when, title, message])
            item.setData(0, Qt.ItemDataRole.UserRole, kind)
            item.setData(1, Qt.ItemDataRole.UserRole, record)
            if kind != "info":
                color = ("#ffc366" if isDarkTheme() else "#915300") if kind == "warning" else (
                    "#ff9898" if isDarkTheme() else "#b42318")
                item.setForeground(1, QColor(color))
                for col in range(3):
                    bg = QColor(color)
                    bg.setAlpha(22)
                    item.setBackground(col, bg)
            metadata = [str(record.get(k) or "") for k in ("logical_name", "event", "recorded_at")]
            info = "   ·   ".join(filter(None, metadata))
            item.setData(2, Qt.ItemDataRole.UserRole, (info + "\n" + message).casefold())
            added += 1
        if not added:
            return
        while self.tree.topLevelItemCount() > 300:
            self.tree.takeTopLevelItem(0)
        self.filter(self.level)
        self.tree.doItemsLayout()
        self.follow = follow
        if follow:
            self.jump()
        else:
            from shiboken6 import isValid
            if anchor and isValid(anchor):
                bar = self.tree.verticalScrollBar()
                bar.setValue(bar.value() + self.tree.visualItemRect(anchor).top() - offset)
            self.unread += added
            self.latest.setText(str(self.unread) + label(" 条新日志 · 回到最新", " new · Jump to latest"))
            self.latest.show()
