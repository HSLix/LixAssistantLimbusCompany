"""User GUI 运行日志页：固定读取快照、虚拟列表、按视口解码与稳定标注。"""

from collections import OrderedDict
from bisect import bisect_left, bisect_right
from datetime import datetime
from html import escape
from itertools import accumulate
from threading import Event
from pathlib import Path

from PySide6.QtCore import (QAbstractListModel, QModelIndex, QObject, QPointF, QRunnable, QRectF,
                            QSize, Qt, QThreadPool, QTimer, QSignalBlocker, QEvent, Signal, Slot)
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QTextCharFormat, QTextLayout, QTextOption, QShortcut, QKeySequence
from PySide6.QtWidgets import (QApplication, QAbstractItemView, QDialog, QDialogButtonBox, QHBoxLayout, QListView, QListWidget,
                               QListWidgetItem, QFileDialog, QMessageBox, QSizePolicy, QStyle, QStyledItemDelegate,
                               QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CheckBox, LineEdit, PushButton, SegmentedWidget, CardWidget, SpinBox,
                            IndeterminateProgressRing, isDarkTheme, qconfig, setCustomStyleSheet)

from .work_files import WorkDirectory
from .appearance import DARK_ACCENT
from .file_content import FileContent, image_preview
from .i18n import tr
from .image_annotations import action_annotations, paint_annotations
from .manifest_source_gui import ManifestSourceBox
from .run_logs import image_metadata, read_page, run_manifest_ids, snapshot
from .run_log_sharing import list_logs, export_log, export_log_parts, import_logs, save_log_archive


LOG_WINDOW = 40
LOG_STEP = 20
SEARCH_BATCH = 8


def log_highlights(text: str, keyword: str, *, start=0, visible=None) -> list:
    """按搜索的大小写折叠规则匹配，转换成 Qt 使用的 UTF-16 范围。"""
    needle = keyword.casefold()
    if not needle:
        return []
    if visible is not None:
        # Python 字符数至多等于 UTF-16 单元数，额外保留可能跨行的命中尾部。
        text = text[:visible - start + len(needle)]
    folded = text.casefold()
    hit = folded.find(needle)
    if hit < 0:
        return []
    fold_offsets = list(accumulate((len(char.casefold()) for char in text), initial=0)) if len(folded) != len(text) else None
    style = QTextCharFormat()
    style.setBackground(QColor("#ffd166"))
    style.setForeground(QColor("#242424"))
    ranges = []
    previous = 0
    qt_end = start
    while hit >= 0:
        end = hit + len(needle)
        left = bisect_right(fold_offsets, hit) - 1 if fold_offsets else hit
        right = bisect_left(fold_offsets, end) if fold_offsets else end
        if right > previous:
            left = max(left, previous)
            qt_start = qt_end + len(text[previous:left].encode('utf-16-le', 'surrogatepass')) // 2
            if visible is not None and qt_start >= visible:
                break
            size = len(text[left:right].encode('utf-16-le', 'surrogatepass')) // 2
            match = QTextLayout.FormatRange()
            match.start, match.length, match.format = qt_start, size, style
            ranges.append(match)
            previous, qt_end = right, qt_start + size
        hit = folded.find(needle, end)
    return ranges


def log_colors(level: str) -> tuple[str, str]:
    """运行窗口和历史日志共用等级色块。"""
    if isDarkTheme():
        return {
            "info": ("#243a4c", "#c9e6ff"),
            "warning": ("#44371d", "#ffe1a0"),
            "error": ("#482a30", "#ffb7bf"),
            "debug": ("#343434", "#dedede"),
        }[level]
    return {
        "info": ("#eaf4ff", "#163b60"),
        "warning": ("#fff4d6", "#604600"),
        "error": ("#fde9eb", "#861b2b"),
        "debug": ("#f0f0f0", "#404040"),
    }[level]


def log_time(value: str | None) -> str:
    """将事件时间按本机时区显示到秒；旧记录缺失或损坏时不虚构时间。"""
    if not isinstance(value, str):
        return "—"
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError):
        return "—"


class _Signals(QObject):
    """把后台读取结果投递到页面所属的 GUI 线程。"""
    done = Signal(int, object)


class ReadTask(QRunnable):
    """线程池中的一次独立读取，结果由页面代际编号判断是否过期。"""
    def __init__(self, identity, operation):
        super().__init__()
        self.identity, self.operation, self.signals = identity, operation, _Signals()

    def run(self):
        try:
            result = self.operation()
        except Exception as error:
            result = error
        self.signals.done.emit(self.identity, result)


class LogModel(QAbstractListModel):
    """只保留邻近视口的一段日志；离开的页可按字节游标重新读取。"""
    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and role == Qt.ItemDataRole.DisplayRole:
            return self.rows[index.row()]["text"]

    def replace(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def extend(self, rows, *, older):
        start = len(self.rows) if older else 0
        self.beginInsertRows(QModelIndex(), start, start + len(rows) - 1)
        self.rows[start:start] = rows
        self.endInsertRows()


class LogDelegate(QStyledItemDelegate):
    """绘制固定图片占位；解码只替换像素，展开文字才改变行高。"""
    def __init__(self, page):
        super().__init__(page.view)
        self.page = page

    def geometry(self, row, width, font):
        """先排版三行正文与图片占位，行高不依赖解码完成时机。"""
        width = max(80, width - 24)
        layout = QTextLayout(row["text"].replace("\n", "\u2028"), font)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        height, count, more = 0, 0, False
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            line.setPosition(QPointF(0, height))
            if count == 3 and not row.get("expanded"):
                more = True
                break
            height += line.height()
            count += 1
        layout.endLayout()
        # 溢出行必须定位到可见高度之外，否则默认位置会使它叠在首行。
        image_height = min(520, max(36, width * row["dimensions"][1] / max(1, row["dimensions"][0]))) if row["image"] else 0
        toggle = more or row.get("expanded", False)
        return layout, height, toggle, image_height

    def sizeHint(self, option, index):
        row = self.page.model.rows[index.row()]
        _, height, toggle, image_height = self.geometry(row, self.page.view.viewport().width(), option.font)
        return QSize(100, int(52 + height + (26 if toggle else 0) + image_height + (24 if row["image"] else 0)))

    @staticmethod
    def action_rect(option, text, right):
        width = option.fontMetrics.horizontalAdvance(text) + 12
        return QRectF(right - width, option.rect.y() + 8, width, 22)

    def copy_rect(self, option):
        return self.action_rect(option, tr("Copy details"), option.rect.right() - 6)

    def nearby_rect(self, option):
        return self.action_rect(option, tr("View nearby"), self.copy_rect(option).left() - 6)

    def paint(self, painter, option, index):
        row = self.page.model.rows[index.row()]
        rect = option.rect.adjusted(12, 8, -12, -8)
        painter.save()
        painter.setClipRect(option.rect)
        background, foreground = log_colors(row["level"])
        link = QColor(DARK_ACCENT if isDarkTheme() else "#006873")
        painter.fillRect(option.rect.adjusted(4, 4, -4, -4), QColor(background))
        if row["offset"] == self.page.context_offset:
            painter.setPen(QPen(link, 2))
            painter.drawRect(option.rect.adjusted(5, 5, -5, -5))
        painter.setPen(QColor(foreground))
        record = row["record"]
        painter.save()
        keyword = self.page.display_options['keyword']
        copy = self.copy_rect(option)
        nearby = self.nearby_rect(option) if keyword else None
        header_end = nearby.left() if nearby is not None else copy.left()
        painter.setClipRect(QRectF(rect.x(), rect.y(), max(0, header_end - rect.x() - 5), 22))
        prefix = f"{log_time(record.get('recorded_at'))}  [{row['level'].upper()}]  "
        name = str(record.get('logical_name', ''))
        matches = log_highlights(name, keyword, start=len(prefix))
        if matches:
            header = QTextLayout(prefix + name, option.font)
            header.beginLayout()
            line = header.createLine()
            header.endLayout()
            header.draw(painter, QPointF(rect.x(), rect.y() + 14 - line.ascent()), matches)
        else:
            painter.drawText(rect.x(), rect.y() + 14, prefix + name)
        painter.restore()
        painter.setPen(link)
        painter.drawText(copy, Qt.AlignmentFlag.AlignCenter, tr("Copy details"))
        if nearby is not None:
            painter.drawText(nearby, Qt.AlignmentFlag.AlignCenter, tr("View nearby"))
            if (row["offset"] == self.page.nearby_focus
                    and option.state & QStyle.StateFlag.State_HasFocus):
                painter.drawRect(nearby.adjusted(1, 1, -1, -1))
        painter.setPen(QColor(foreground))
        layout, height, toggle, image_height = self.geometry(row, option.rect.width(), option.font)
        painter.save()
        painter.setClipRect(QRectF(rect.x(), rect.y() + 24, rect.width(), height))
        visible = layout.lineAt(3).textStart() if toggle and not row.get('expanded') else None
        matches = log_highlights(layout.text(), keyword.replace('\n', '\u2028'), visible=visible)
        layout.draw(painter, QPointF(rect.x(), rect.y() + 24), matches)
        painter.restore()
        y = rect.y() + 24 + height
        if toggle:
            painter.setPen(link)
            painter.drawText(rect.x(), int(y + 18), tr("Collapse details") if row.get("expanded") else tr("Expand details"))
            y += 26
        if row["image"]:
            painter.setPen(QColor(foreground))
            painter.drawText(rect.x(), int(y + 16), tr("Screenshot") + ": " + str(image_metadata(record).get("captured_at") or "—"))
            target = QRectF(rect.x(), y + 24, rect.width(), image_height)
            image = self.page.images.get(str(row["image"]), "pending")
            if isinstance(image, QImage):
                fitted = image.size().scaled(int(target.width()), int(target.height()), Qt.AspectRatioMode.KeepAspectRatio)
                actual = QRectF(target.x(), target.y(), fitted.width(), fitted.height())
                painter.drawImage(actual, image)
                paint_annotations(painter, actual, row["dimensions"], action_annotations(record))
                self.page.images.move_to_end(str(row["image"]))
            else:
                painter.fillRect(target, option.palette.alternateBase())
                painter.drawText(target, Qt.AlignmentFlag.AlignCenter,
                                 tr("Loading image…") if image == "pending" else tr("Image preview unavailable"))
                if image == "pending":
                    self.page.request_image(row)
        painter.setPen(option.palette.mid().color())
        painter.drawLine(option.rect.bottomLeft(), option.rect.bottomRight())
        painter.restore()

    def editorEvent(self, event, model, option, index):
        from PySide6.QtCore import QEvent
        if event.type() != QEvent.Type.MouseButtonRelease or event.button() != Qt.MouseButton.LeftButton:
            return False
        if self.copy_rect(option).contains(event.position()):
            self.page.copy_log(index)
            return True
        if self.page.display_options['keyword'] and self.nearby_rect(option).contains(event.position()):
            self.page.show_nearby(index)
            return True
        row = model.rows[index.row()]
        _, height, toggle, _ = self.geometry(row, option.rect.width(), option.font)
        y = event.position().y() - option.rect.y()
        if toggle and 32 + height <= y < 58 + height:
            anchor = self.page.anchor()
            row["expanded"] = not row.get("expanded", False)
            self.sizeHintChanged.emit(index)
            self.page.restore(anchor)
            return True
        if row["image"] and y >= 32 + height + (26 if toggle else 0) + 24:
            self.page.preview(row)
            return True
        return False


class _Preview(QWidget):
    """在独立大图预览中复用同一组原图坐标标注。"""
    def __init__(self, image, row, parent):
        super().__init__(parent)
        self.image, self.row = image, row
        self.setMinimumSize(320, 180)

    def paintEvent(self, event):
        painter = QPainter(self)
        size = self.image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        rect = QRectF((self.width() - size.width()) / 2, (self.height() - size.height()) / 2, size.width(), size.height())
        painter.drawImage(rect, self.image)
        paint_annotations(painter, rect, self.row["dimensions"], action_annotations(self.row["record"]))


class RunLogPage(QWidget):
    """只在选择运行时检查更新；分页与条件变化保持阅读锚点。"""
    def __init__(self, root, parent=None, *, list_manifests=tuple):
        super().__init__(parent)
        self.setObjectName("run-logs")
        self.root, self.run_id, self.boundary = root, None, None
        self.trace_run_id = None
        self.read_root, self.selected_key, self.entries = root, None, {}
        self.list_manifests = list_manifests
        self.all_run_entries = []
        self.run_entries = []
        self.cancelled = Event()
        self.generation, self.serial = 0, 0
        self.callbacks, self.tasks = {}, {}
        self.images, self.pending_images = OrderedDict(), set()
        self.loading, self.older_done, self.newer_done = False, False, True
        self.filtering = False
        self.search_origin = None
        self.search_return = self.context_offset = self.nearby_focus = None
        self.setting_search = False
        self.pending_boundary = None
        self.manifest_boundary, self.manifest_cancelled = None, Event()
        layout = QVBoxLayout(self)
        filters = QHBoxLayout()
        self.levels = {}
        for level in ("error", "warning", "info", "debug"):
            box = CheckBox(level.upper())
            box.setChecked(level != "debug")
            self.levels[level] = box
            filters.addWidget(box)
            box.toggled.connect(self.filter_changed)
        self.search = LineEdit()
        self.search.setPlaceholderText(tr("Search messages and components"))
        self.search.setAccessibleName(tr("Search messages and components"))
        filters.addWidget(self.search, 1)
        self.only_images = CheckBox(tr("Images only"))
        filters.addWidget(self.only_images)
        self.only_images.toggled.connect(self.filter_changed)
        self.display_options = self.options()
        self.new_logs = PushButton(tr("New logs · Go to latest"))
        self.new_logs.hide()
        self.new_logs.clicked.connect(self.accept_new)
        filters.addWidget(self.new_logs)
        layout.addLayout(filters)
        body = QHBoxLayout()
        self.runs = QListWidget()
        self.runs.setSpacing(4)
        self.runs.setStyleSheet("QListWidget {border: none; background: transparent;}")
        self.runs.itemClicked.connect(self.select_run)
        self.runs.itemActivated.connect(self.select_run)
        self.runs.verticalScrollBar().valueChanged.connect(self.runs_scrolled)
        self.runs.viewport().installEventFilter(self)
        self.runs.installEventFilter(self)
        sidebar = CardWidget()
        sidebar.setFixedWidth(270)
        side = QVBoxLayout(sidebar)
        heading = QHBoxLayout()
        heading.addWidget(BodyLabel(tr('Run records')), 1)
        self.import_button = PushButton(tr('Import'))
        self.import_button.clicked.connect(self.import_zip)
        heading.addWidget(self.import_button)
        side.addLayout(heading)
        self.source_filter = SegmentedWidget()
        self.source_mode = 'all'
        for key, title in (('all', tr('All')), ('local', tr('Local')), ('imported', tr('Import'))):
            self.source_filter.addItem(key, title)
        self.source_filter.setCurrentItem('all')
        self.source_filter.currentItemChanged.connect(self.select_source)
        side.addWidget(self.source_filter)
        self.manifest_filter = ManifestSourceBox()
        self.manifest_filter.addItem(tr('All versions'), userData=None)
        self.manifest_filter.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.manifest_filter.search.setPlaceholderText(tr('Search version ID or release notes'))
        self.manifest_filter.search.setAccessibleName(self.manifest_filter.search.placeholderText())
        self.manifest_filter.results.setAccessibleName(tr('Startup workflow version filter'))
        self.update_manifest_filter_label()
        self.manifest_filter.currentIndexChanged.connect(self.select_manifest)
        side.addWidget(self.manifest_filter)
        side.addWidget(self.runs, 1)
        body.addWidget(sidebar)
        self.view = QListView()
        qconfig.themeChangedFinished.connect(self.view.viewport().update)
        self.view.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.view.verticalScrollBar().setSingleStep(20)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.model = LogModel(self)
        self.view.setModel(self.model)
        self.delegate = LogDelegate(self)
        self.view.setItemDelegate(self.delegate)
        self.view.selectionModel().currentChanged.connect(self.clear_nearby_focus)
        self.model.modelAboutToBeReset.connect(self.clear_nearby_focus)
        self.view.activated.connect(self.toggle_details)
        self.copy_shortcut = QShortcut(QKeySequence.StandardKey.Copy, self.view)
        self.copy_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.copy_shortcut.activated.connect(lambda: self.copy_log(self.view.currentIndex()))
        self.nearby_shortcut = QShortcut(self.view)
        self.nearby_shortcut.setKeys([QKeySequence('Shift+Return'), QKeySequence('Shift+Enter')])
        self.nearby_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        self.nearby_shortcut.activated.connect(lambda: self.show_nearby(self.view.currentIndex()))
        self.view.verticalScrollBar().valueChanged.connect(self.scrolled)
        detail_card = CardWidget()
        details = QVBoxLayout(detail_card)
        header = QHBoxLayout()
        self.run_title = BodyLabel()
        self.run_title.setTextFormat(Qt.TextFormat.PlainText)
        header.addWidget(self.run_title, 1)
        self.details_toggle = PushButton(tr('Show details'))
        self.details_toggle.setCheckable(True)
        self.details_toggle.hide()
        header.addWidget(self.details_toggle)
        self.copy_details = PushButton(tr('Copy details'))
        self.copy_details.clicked.connect(self.copy_run_details)
        self.copy_details.hide()
        header.addWidget(self.copy_details)
        self.copy_run_id = PushButton(tr('Copy Run ID'))
        self.copy_run_id.clicked.connect(lambda: QApplication.clipboard().setText(str(self.run_id)))
        self.copy_run_id.hide()
        header.addWidget(self.copy_run_id)
        self.export_button = PushButton(tr('Export'))
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self.export_zip)
        header.addWidget(self.export_button)
        details.addLayout(header)
        self.run_metadata = BodyLabel()
        self.run_metadata.setTextFormat(Qt.TextFormat.PlainText)
        self.run_metadata.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.run_metadata.setWordWrap(True)
        self.run_metadata.hide()
        self.details_toggle.toggled.connect(self.show_run_details)
        self.return_bar = QWidget()
        self.return_bar.setObjectName('log-search-return')
        self.return_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        setCustomStyleSheet(
            self.return_bar,
            '#log-search-return { background: #edf6f4; border-radius: 4px; }',
            '#log-search-return { background: #273c39; border-radius: 4px; }',
        )
        return_layout = QHBoxLayout(self.return_bar)
        return_layout.setContentsMargins(5, 3, 5, 3)
        return_button = PushButton(tr('← Return to search results'))
        return_button.clicked.connect(self.return_to_search)
        return_layout.addWidget(return_button)
        self.return_keyword = BodyLabel()
        self.return_keyword.setTextFormat(Qt.TextFormat.PlainText)
        self.return_keyword.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return_layout.addWidget(self.return_keyword, 1)
        close_return = PushButton('×')
        close_return.setFixedWidth(32)
        close_return.setToolTip(tr('Close return bar'))
        close_return.setAccessibleName(tr('Close return bar'))
        close_return.clicked.connect(self.dismiss_search_return)
        return_layout.addWidget(close_return)
        self.return_bar.hide()
        details.addWidget(self.return_bar)
        details.addWidget(self.run_metadata)
        details.addWidget(self.view, 1)
        feedback = QHBoxLayout()
        self.loading_ring = IndeterminateProgressRing(start=False)
        self.loading_ring.setFixedSize(18, 18)
        self.loading_ring.setStrokeWidth(2)
        self.loading_ring.setAccessibleName(tr("Loading logs…"))
        self.loading_ring.hide()
        feedback.addWidget(self.loading_ring)
        self.loading_label = BodyLabel(tr("Loading logs…"))
        self.loading_label.hide()
        feedback.addWidget(self.loading_label, 1)
        self.status = BodyLabel()
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(max(18, self.status.sizeHint().height()))
        feedback.addWidget(self.status, 1)
        details.addLayout(feedback)
        body.addWidget(detail_card, 1)
        layout.addLayout(body, 1)
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setTimerType(Qt.TimerType.PreciseTimer)
        self.debounce.timeout.connect(self.reload_filter)
        self.search.textChanged.connect(self.keyword_changed)
        self.view.viewport().installEventFilter(self)
        self.view.installEventFilter(self)
        self.destroyed.connect(lambda *_: self.cancelled.set())
        self.destroyed.connect(lambda *_: self.manifest_cancelled.set())

    def submit(self, operation, done, *, foreground=False, independent=False):
        """将文件读取移出主线程；旧筛选或旧运行的结果不能覆盖当前页。"""
        self.serial += 1
        identity = self.serial
        task = ReadTask(identity, operation)
        self.tasks[identity] = task
        self.callbacks[identity] = (None if independent else self.generation, done, foreground)
        task.signals.done.connect(self.completed, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(task)

    @Slot(int, object)
    def completed(self, identity, result):
        self.tasks.pop(identity, None)
        generation, done, foreground = self.callbacks.pop(identity, (None, None, False))
        if done is None or (generation is not None and generation != self.generation):
            return
        if isinstance(result, Exception) and generation is not None:
            if foreground and self.filtering:
                self.invalidate()
            elif foreground:
                self.set_loading(False)
            self.status.setText(tr("Log unavailable") + ": " + str(result))
        else:
            done(result)

    def set_loading(self, loading):
        if loading:
            label = tr('Searching logs…') if self.filtering else tr('Loading logs…')
            self.loading_label.setText(label)
            self.loading_ring.setAccessibleName(label)
        if self.loading == loading:
            return
        self.loading = loading
        if loading:
            self.loading_ring.start()
        else:
            self.loading_ring.stop()
        self.loading_ring.setVisible(loading)
        self.loading_label.setVisible(loading)
        self.status.setVisible(not loading)

    def invalidate(self):
        self.cancelled.set()
        self.cancelled = Event()
        self.generation += 1
        self.filtering = False
        self.set_loading(False)
        self.pending_images.clear()
        self.clear_nearby_focus()

    def copy_log(self, index):
        """复制单条日志的完整文字，折叠和图片解码状态不影响正文。"""
        if not index.isValid():
            return
        row = self.model.rows[index.row()]
        record = row["record"]
        header = f"{log_time(record.get('recorded_at'))}  [{row['level'].upper()}]  {record.get('logical_name', '')}"
        QApplication.clipboard().setText(header + "\n" + row["text"])
        self.status.setText(tr("Copied successfully"))

    def toggle_details(self, index):
        """键盘回车也能展开正文，图像预览由行内点击进入。"""
        if index.isValid():
            anchor = self.anchor()
            row = self.model.rows[index.row()]
            row["expanded"] = not row.get("expanded", False)
            self.delegate.sizeHintChanged.emit(index)
            self.restore(anchor)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh_runs()

    def select_source(self, key):
        """切换列表来源，不混用本机与导入日志身份。"""
        self.source_mode = key
        self.refresh_runs()

    def open_log(self, key):
        """从数据盘点定位选定的本机运行或导入副本。"""
        with QSignalBlocker(self.source_filter), QSignalBlocker(self.manifest_filter):
            self.source_filter.setCurrentItem('all')
            self.manifest_filter.setCurrentIndex(0)
        self.source_mode = 'all'
        self.update_manifest_filter_label()
        self.refresh_runs(preferred=key)

    def update_manifest_filter_label(self):
        """以短 ID 显示生效的启动版本，悬停可查看完整 ID。"""
        identity = self.manifest_filter.currentData()
        label = tr('Startup version · {0}').format(identity[:8]) if identity else tr('Startup workflow version filter')
        self.manifest_filter.setText(label)
        self.manifest_filter.setAccessibleName(label)
        self.manifest_filter.setToolTip(f'<qt>{escape(identity)}</qt>' if identity else label)

    def select_manifest(self, *_):
        """只重筛已加载的运行清单，优先保留仍匹配的运行。"""
        self.update_manifest_filter_label()
        self.show_run_entries(preferred=self.selected_key)

    def refresh_runs(self, *_, preferred=None):
        """后台读取完整运行清单，并为有留存版本的日志补充发布说明。"""
        initial = self.selected_key is None
        if initial:
            self.set_loading(True)
        self.listing_serial = getattr(self, 'listing_serial', 0) + 1
        serial = self.listing_serial

        def load():
            entries = list_logs(self.root)
            identities = dict.fromkeys(entry['base_manifest_id'] for entry in entries if entry['base_manifest_id'])
            notes = {version['manifest_id']: version['AdditionalMessage'] for version in self.list_manifests()
                     if version['manifest_id'] in identities} if identities else {}
            return entries, [dict(manifest_id=identity, AdditionalMessage=notes.get(identity, ''))
                             for identity in identities]

        def shown(result):
            if serial != self.listing_serial:
                return
            if isinstance(result, Exception):
                if self.selected_key is None:
                    self.set_loading(False)
                self.status.setText(tr('Log unavailable') + ': ' + str(result))
                return
            self.all_run_entries, versions = result
            self.manifest_filter.set_manifests(versions)
            self.update_manifest_filter_label()
            self.show_run_entries(preferred=preferred)

        self.submit(load, shown, independent=True)

    def show_run_entries(self, *, preferred=None):
        """组合来源和启动版本条件，再分页渲染运行列表。"""
        source = self.source_mode
        identity = self.manifest_filter.currentData()
        self.run_entries = [entry for entry in self.all_run_entries
                            if (source == 'all' or entry['imported'] == (source == 'imported'))
                            and (identity is None or entry['base_manifest_id'] == identity)]
        self.entries = {}
        self.runs.clear()
        self.append_runs()
        target = next((entry for entry in self.run_entries if entry['key'] == preferred), None)
        if target is not None:
            item = next((self.runs.item(row) for row in range(self.runs.count())
                         if self.runs.item(row).data(Qt.ItemDataRole.UserRole) == preferred), None)
            if item is not None:
                self.runs.setCurrentItem(item)
            else:
                self.runs.setCurrentRow(-1)
                self.entries[preferred] = target
                item = QListWidgetItem()
                item.setData(Qt.ItemDataRole.UserRole, preferred)
            self.select_run(item)
        elif self.runs.count() and self.runs.currentRow() < 0:
            self.runs.setCurrentRow(0)
            self.select_run(self.runs.item(0))
        elif not self.runs.count():
            self.debounce.stop()
            self.invalidate()
            self.manifest_cancelled.set()
            self.manifest_boundary = self.pending_boundary = None
            self.new_logs.hide()
            self.clear_nearby()
            self.model.replace([])
            self.run_id = self.trace_run_id = self.selected_key = self.boundary = None
            self.run_title.clear()
            self.details_toggle.setChecked(False)
            self.details_toggle.hide()
            self.copy_details.hide()
            self.copy_run_id.hide()
            self.export_button.setEnabled(False)
            self.status.setText(tr('No run logs for this startup version') if identity else tr('No run logs'))

    def runs_scrolled(self, value):
        """用户滚到列表底部时追加下一批，不切换右侧运行。"""
        bar = self.runs.verticalScrollBar()
        if bar.maximum() > 0 and value == bar.maximum():
            self.append_runs()

    def eventFilter(self, watched, event):
        """滚动条无法继续移动时，也能用滚轮和键盘请求相邻记录。"""
        view = getattr(self, 'view', None)
        if view is not None and (watched is view or watched is view.viewport()):
            if event.type() == QEvent.Type.MouseButtonPress:
                self.clear_nearby_focus()
            elif (self.nearby_focus is not None and event.type() == QEvent.Type.KeyPress
                  and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)):
                self.show_nearby(view.currentIndex())
                return True
            if not self.loading and self.model.rows and not self.debounce.isActive():
                if event.type() == QEvent.Type.Wheel:
                    delta = event.angleDelta().y() or event.pixelDelta().y()
                elif event.type() == QEvent.Type.KeyPress:
                    delta = {Qt.Key.Key_PageUp: 1, Qt.Key.Key_PageDown: -1}.get(event.key(), 0)
                else:
                    delta = 0
                bar = self.view.verticalScrollBar()
                if delta < 0 and bar.value() == bar.maximum() and not self.older_done:
                    self.more(True, advance=True)
                    return True
                if delta > 0 and bar.value() == bar.minimum() and not self.newer_done:
                    self.more(False, advance=True)
                    return True
            return super().eventFilter(watched, event)
        if self.runs.verticalScrollBar().maximum() == 0:
            if (watched is self.runs.viewport() and event.type() == QEvent.Type.Wheel
                    and event.angleDelta().y() < 0):
                self.append_runs()
            elif (watched is self.runs and event.type() == QEvent.Type.KeyPress
                    and event.key() in (Qt.Key.Key_Down, Qt.Key.Key_PageDown, Qt.Key.Key_End)
                    and self.runs.currentRow() == self.runs.count() - 1):
                self.append_runs()
        return super().eventFilter(watched, event)

    def append_runs(self):
        """每批创建十条列表项，阻止插入引起的滚动信号递归加载。"""
        # shortcut: 排序仍需后台扫描完整时间目录，目录扫描成为瓶颈时再引入可重建索引。
        with QSignalBlocker(self.runs.verticalScrollBar()):
            start = self.runs.count()
            for entry in self.run_entries[start:start + 10]:
                self.entries[entry['key']] = entry
                item = QListWidgetItem(self.run_heading(entry) + '\n' + '\n'.join(self.run_metadata_lines(entry)))
                item.setFont(self.run_title.font())
                item.setSizeHint(QSize(230, 86 if entry['imported'] else 76))
                item.setData(Qt.ItemDataRole.UserRole, entry['key'])
                self.runs.addItem(item)
                if entry['key'] == self.selected_key:
                    self.runs.setCurrentItem(item)

    @staticmethod
    def run_heading(entry):
        origin = tr('Imported') if entry['imported'] else tr('Local')
        return tr('Run ID {0}').format(entry['run_id']) + ' · ' + origin

    @staticmethod
    def run_metadata_lines(entry):
        lines = []
        if entry['imported']:
            lines.append(tr('Original Run ID {0}').format(entry['original_run_id']))
        return [*lines, log_time(entry['started_at'])]

    def show_run_details(self, expanded):
        """切换当前日志的摘要详情，保留日志正文。"""
        self.run_metadata.setVisible(expanded)
        self.details_toggle.setText(tr('Hide details') if expanded else tr('Show details'))

    def copy_run_details(self):
        """复制日志标题和完整元数据，允许在折叠状态下复制。"""
        QApplication.clipboard().setText(self.run_title.text() + '\n' + self.run_metadata.text())

    def import_zip(self):
        """选择后直接检查并导入，取消或失败不留下半成品。"""
        from .sharing_gui import sharing_task
        paths, _ = QFileDialog.getOpenFileNames(self, tr('Import log'), '', 'ZIP (*.zip)')
        if not paths:
            return
        try:
            keys = sharing_task(self, lambda: import_logs(self.root, paths))
            self.open_log(keys[0])
            QMessageBox.information(self, tr('Import log'), tr('Log imported successfully'))
        except InterruptedError:
            pass
        except Exception as error:
            QMessageBox.warning(self, tr('Import log'), str(error))

    def export_options(self):
        """返回局部导出的最大卷数，完整导出用 0 表示。"""
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('Export log'))
        layout = QVBoxLayout(dialog)
        full = CheckBox(tr('Export full log'), dialog)
        layout.addWidget(full)
        hint = BodyLabel(tr('Partial export starts with the newest records. Each volume is smaller than 20 MB.'), dialog)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        row = QHBoxLayout()
        label = BodyLabel(tr('Maximum volumes'), dialog)
        count = SpinBox(dialog)
        count.setRange(1, 2_147_483_647)
        label.setBuddy(count)
        count.setAccessibleName(label.text())
        row.addWidget(label)
        row.addWidget(count)
        layout.addLayout(row)
        full.toggled.connect(hint.setDisabled)
        full.toggled.connect(label.setDisabled)
        full.toggled.connect(count.setDisabled)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, dialog)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return 0 if full.isChecked() else count.value()

    def export_zip(self):
        """先生成固定快照，再把结果保存为一个 ZIP。"""
        from .sharing_gui import sharing_task
        if self.run_id is None:
            return
        max_parts = self.export_options()
        if max_parts is None:
            return
        root, identity = self.read_root, self.trace_run_id
        local_id = self.run_id
        try:
            boundary = snapshot(root, identity)
            with WorkDirectory() as directory:
                archive = Path(directory) / 'log.zip'
                if max_parts:
                    archives = sharing_task(self, lambda: export_log_parts(root, identity, directory, boundary,
                                                                           max_parts=max_parts))
                else:
                    sharing_task(self, lambda: export_log(root, identity, archive, boundary))
                    archives = [archive]
                destination, _ = QFileDialog.getSaveFileName(self, tr('Export log'), f'log-{local_id}.zip', 'ZIP (*.zip)')
                if destination:
                    sharing_task(self, lambda: save_log_archive(archives, destination))
                    QMessageBox.information(
                        self, tr('Export log'),
                        tr('Log exported successfully. The ZIP contains separate log ZIP files. Extract it and send the files to Discord one by one to stay under the file size limit.')
                        if len(archives) > 1 else tr('Log exported successfully.'))
        except InterruptedError:
            pass
        except Exception as error:
            QMessageBox.warning(self, tr('Export log'), tr(str(error)))

    def select_run(self, item):
        """选择运行才检查文件；当前快照有追加时等待用户接受。"""
        key = item.data(Qt.ItemDataRole.UserRole)
        entry = self.entries[key]
        identity = entry.get('original_run_id', entry['run_id'])
        changed = key != self.selected_key
        self.read_root = root = entry['root']
        self.run_title.setText(self.run_heading(entry))
        metadata = self.run_metadata_lines(entry)
        if changed:
            self.run_metadata.setText('\n'.join(metadata))
            self.details_toggle.setChecked(False)
            self.copy_details.setEnabled(False)
            self.manifest_cancelled.set()
            self.manifest_boundary = self.pending_boundary = None
            self.new_logs.hide()
        self.details_toggle.show()
        self.copy_details.show()
        self.copy_run_id.setVisible(entry['imported'])
        self.export_button.setEnabled(True)
        restart_filter = self.filtering and not changed
        if changed:
            self.search_origin = None
            self.clear_nearby()
        self.invalidate()
        old = self.boundary if not changed else None
        if changed:
            self.boundary = None
            self.model.replace([])
            self.status.clear()
        self.run_id, self.trace_run_id, self.selected_key = entry['run_id'], identity, key
        self.set_loading(True)
        cancelled = self.cancelled
        def check():
            boundary = snapshot(root, identity)
            if boundary == old:
                return boundary, "same"
            if old is None or boundary[:2] != old[:2] or boundary[2] <= old[2]:
                return boundary, "reset"
            result = read_page(root, identity, boundary, start=old[2], reverse=False,
                               levels=tuple(self.levels), limit=1, cancelled=cancelled)
            return boundary, "new" if result["rows"] else "same"
        def checked(value):
            boundary, change = value
            if change == "reset":
                self.clear_nearby()
            if change == "reset" or (not self.model.rows and not self.older_done):
                self.boundary = boundary
                self.pending_boundary = None
                self.new_logs.hide()
                self.manifest_cancelled.set()
                self.manifest_boundary = None
                self.copy_details.setEnabled(False)
                if self.debounce.isActive():
                    self.set_loading(False)
                else:
                    self.load_reset()
            else:
                self.set_loading(False)
                if change == "new":
                    self.pending_boundary = boundary
                    self.new_logs.show()
                self.load_manifest_details(boundary)
                if restart_filter and not self.debounce.isActive():
                    self.reload_filter()
            self.view.viewport().update()
        self.submit(check, checked, foreground=True)

    def load_manifest_details(self, boundary):
        """正文出现后再补齐版本；改变筛选不取消同一快照的版本读取。"""
        if boundary == self.manifest_boundary:
            return
        self.manifest_cancelled.set()
        self.manifest_cancelled = cancelled = Event()
        self.manifest_boundary = boundary
        self.copy_details.setEnabled(False)
        metadata = self.run_metadata_lines(self.entries[self.selected_key])
        environment = self.entries[self.selected_key].get("environment")
        if environment:
            import json
            metadata.append(json.dumps(environment, ensure_ascii=False, indent=2))
        root, identity = self.read_root, self.trace_run_id

        def shown(result):
            if cancelled.is_set():
                return
            if isinstance(result, Exception):
                metadata.append(tr('Log unavailable'))
                self.manifest_boundary = None
            else:
                base, final = result
                if base:
                    metadata.append(tr('Based on Manifest: {0}').format(base))
                if final:
                    metadata.append(tr('Final Manifest: {0}').format(final))
            self.run_metadata.setText('\n'.join(metadata))
            self.copy_details.setEnabled(True)

        self.submit(lambda: run_manifest_ids(root, identity, boundary, cancelled=cancelled),
                    shown, independent=True)

    def accept_new(self):
        if self.pending_boundary:
            self.boundary = self.pending_boundary
            self.pending_boundary = None
            self.new_logs.hide()
            self.invalidate()
            if not self.debounce.isActive():
                self.search_origin = None
                self.load_reset()

    def options(self):
        return dict(levels=tuple(k for k, v in self.levels.items() if v.isChecked()),
                    keyword=self.search.text(), images=self.only_images.isChecked(), translate=tr)

    def keyword_changed(self, *_):
        if self.setting_search:
            return
        self.clear_nearby()
        self.debounce.start(1000)
        if self.run_id is not None and self.boundary:
            self.invalidate()
            self.status.clear()

    def show_nearby(self, index):
        """以实际点击的条目读取前后日志，同时保留一个搜索返回点。"""
        keyword = self.display_options['keyword']
        if not index.isValid() or not self.boundary or not keyword or self.options() != self.display_options:
            return
        row = self.model.rows[index.row()]
        self.search_return = keyword, self.anchor(), row['offset']
        self.context_offset = row['offset']
        self.return_keyword.setText(f'“{keyword}”')
        self.return_keyword.setToolTip(self.return_keyword.text())
        self.return_bar.show()
        self.change_search_at('', (row['offset'], row['end'], 0), center=True)

    def return_to_search(self):
        """恢复搜索词和阅读位置，使用返回时的其他筛选条件。"""
        if self.search_return is None:
            return
        keyword, anchor, offset = self.search_return
        self.clear_nearby()
        self.view.setFocus()
        self.change_search_at(keyword, anchor, focus_offset=offset)

    def dismiss_search_return(self):
        self.search_return = None
        self.return_bar.hide()

    def clear_nearby_focus(self, *_):
        if self.nearby_focus is not None:
            self.nearby_focus = None
            self.view.viewport().update()

    def clear_nearby(self):
        self.dismiss_search_return()
        self.context_offset = None
        self.view.viewport().update()

    def change_search_at(self, keyword, origin, **position):
        """显式导航绕过输入防抖，避免按旧视口重新发起筛选。"""
        self.debounce.stop()
        self.setting_search = True
        try:
            self.search.setText(keyword)
        finally:
            self.setting_search = False
        self.search_origin = origin
        self.invalidate()
        self.load_filter(origin, **position)

    def filter_changed(self, *_):
        if self.run_id is not None and self.boundary and not self.debounce.isActive():
            self.debounce.start(0)
            self.invalidate()

    def reload_filter(self):
        if self.boundary is None:
            return
        self.search_origin = self.anchor() or self.search_origin
        self.invalidate()
        self.load_filter(self.search_origin)

    def anchor(self):
        index = self.view.indexAt(self.view.viewport().rect().topLeft())
        if not index.isValid() and self.model.rows:
            index = self.model.index(0)
        if not index.isValid():
            return None
        row = self.model.rows[index.row()]
        return row["offset"], row["end"], self.view.visualRect(index).top()

    def restore(self, anchor, *, center=False):
        """同步排版并恢复阅读位置；程序定位不触发相邻页读取。"""
        if anchor is None:
            return
        with QSignalBlocker(self.view.verticalScrollBar()):
            self.view.doItemsLayout()
            if not self.model.rows:
                return
            i = min(range(len(self.model.rows)), key=lambda n: abs(self.model.rows[n]["offset"] - anchor[0]))
            index = self.model.index(i)
            bar = self.view.verticalScrollBar()
            if center:
                row_center = self.view.visualRect(index).center().y()
                viewport_center = self.view.viewport().rect().center().y()
                bar.setValue(bar.value() + row_center - viewport_center)
                return
            self.view.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtTop)
            # 收起跨越屏幕的长项时，旧偏移可能超过新高度，至少保留该项的一部分。
            offset = max(anchor[2], 40 - self.view.visualRect(index).height())
            bar.setValue(bar.value() - min(0, offset))

    def load_reset(self):
        """打开快照时从最新条目开始，有关键词则逐批交付结果。"""
        options = self.options()
        if options['keyword']:
            self.load_filter(None)
            return
        self.set_loading(True)
        self.older_done, self.newer_done = False, True
        root, identity, boundary, cancelled = self.read_root, self.trace_run_id, self.boundary, self.cancelled
        def load():
            return read_page(root, identity, boundary, limit=LOG_WINDOW, cancelled=cancelled, **options)
        def shown(result):
            self.display_options = options
            self.model.replace(result["rows"])
            self.images.clear()
            self.older_done = len(result["rows"]) < LOG_WINDOW
            self.report(result)
            self.view.scrollToTop()
            self.set_loading(False)
            if self.manifest_boundary is None:
                self.load_manifest_details(boundary)
        self.submit(load, shown, foreground=True)

    def load_filter(self, origin, *, center=False, focus_offset=None):
        """两侧独立找首条并逐批填充窗口；浏览时仍可沿游标继续翻页。"""
        self.filtering = True
        self.set_loading(True)
        root, identity, boundary = self.read_root, self.trace_run_id, self.boundary
        options, cancelled = self.options(), self.cancelled
        remaining = {True: LOG_WINDOW // 2, False: LOG_WINDOW // 2} if origin else {True: LOG_WINDOW}
        self.older_done, self.newer_done = False, origin is None
        published, damaged = False, 0
        target = restored = None

        def read(limit, done, **segment):
            self.submit(lambda: read_page(root, identity, boundary, limit=limit, cancelled=cancelled,
                                          **segment, **options), done, foreground=True)

        def publish(added, older):
            nonlocal published, target, restored, center
            if published:
                current = self.anchor()
                if current != restored:
                    target = current
                    center = False
                self.model.extend(added, older=older)
            else:
                self.display_options = options
                self.model.replace(added)
                if target is None:
                    row = added[0] if older else added[-1]
                    target = row['offset'], row['end'], 0
            self.restore(target, center=center)
            restored = self.anchor()
            published = True

        def scan(older, cursor, limit):
            def shown(result):
                nonlocal damaged
                added = result['rows']
                damaged += result['damaged']
                remaining[older] -= len(added)
                exhausted = len(added) < limit
                if older:
                    self.older_done = exhausted
                else:
                    self.newer_done = exhausted
                if exhausted or remaining[older] == 0:
                    remaining.pop(older)
                if added:
                    publish(added, older)
                if older in remaining:
                    cursor_next = added[-1]['offset'] if older else added[0]['end']
                    scan(older, cursor_next, min(SEARCH_BATCH, remaining[older]))
                if not remaining:
                    if not published:
                        self.display_options = options
                        self.model.replace([])
                    if focus_offset is not None and self.view.hasFocus() and self.anchor() == restored:
                        for i, row in enumerate(self.model.rows):
                            if row['offset'] == focus_offset:
                                with QSignalBlocker(self.view.verticalScrollBar()):
                                    self.view.setCurrentIndex(self.model.index(i))
                                    self.restore(restored)
                                self.nearby_focus = focus_offset
                                self.view.viewport().update()
                                break
                    self.report({'damaged': damaged})
                    self.filtering = False
                    self.set_loading(False)
                    if self.manifest_boundary is None:
                        self.load_manifest_details(boundary)

            segment = dict(end=cursor) if older else dict(start=cursor, reverse=False)
            read(limit, shown, **segment)

        def from_origin(result):
            nonlocal damaged, target
            damaged += result['damaged']
            if result['rows']:
                target = origin
                publish(result['rows'], True)
                remaining[True] -= 1
            scan(True, origin[0], 1)
            scan(False, origin[1], 1)

        if origin:
            read(1, from_origin, start=origin[0], end=origin[1], reverse=False)
        else:
            scan(True, None, 1)

    def report(self, result):
        messages = []
        if not self.model.rows:
            messages.append(tr('No matching logs with the current filters'))
        if result['damaged']:
            messages.append(tr('Damaged log records skipped'))
        self.status.setText(' · '.join(messages))

    def scrolled(self, *_):
        if self.loading or not self.model.rows or self.debounce.isActive():
            return
        bar = self.view.verticalScrollBar()
        if bar.value() >= bar.maximum() - 150 and not self.older_done:
            self.more(True)
        elif bar.value() <= 80 and not self.newer_done:
            self.more(False)

    def more(self, older, *, advance=False):
        """双向补读并限制窗口大小，优先保留返回时可见的日志。"""
        self.set_loading(True)
        rows = self.model.rows
        options = self.display_options.copy()
        options.update(end=rows[-1]["offset"]) if older else options.update(start=rows[0]["end"], reverse=False)
        root, identity, boundary, cancelled = self.read_root, self.trace_run_id, self.boundary, self.cancelled
        def shown(result):
            anchor = self.anchor()
            top = self.view.indexAt(self.view.viewport().rect().topLeft())
            bottom = self.view.indexAt(self.view.viewport().rect().bottomLeft())
            first = max(0, top.row())
            last = bottom.row() if bottom.isValid() else len(rows) - 1
            room = LOG_WINDOW - len(rows) + (first if older else len(rows) - 1 - last)
            # 窗口全可见时，用户继续翻页至少前进一条。
            room = max(1, room) if advance else room
            added = result["rows"]
            reached_end = len(added) < LOG_STEP and len(added) <= room
            count = min(room, len(added))
            evicted = len(rows) + count > LOG_WINDOW
            if older:
                self.older_done = reached_end
                self.newer_done = self.newer_done and not evicted
                combined = (rows + added[:count])[-LOG_WINDOW:]
            else:
                self.newer_done = reached_end
                self.older_done = self.older_done and not evicted
                combined = (added[len(added) - count:] + rows)[:LOG_WINDOW]
            if count:
                self.model.replace(combined)
                self.restore(anchor)
            self.report(result)
            self.set_loading(False)
        self.submit(lambda: read_page(root, identity, boundary, limit=LOG_STEP, cancelled=cancelled, **options),
                    shown, foreground=True)

    def request_image(self, row):
        """仅为可见项排队生成缩略图，缓存限制为十二张。"""
        key = str(row["image"])
        if key in self.pending_images or len(self.pending_images) >= 8:
            return
        self.pending_images.add(key)
        cancelled = self.cancelled
        def load():
            if cancelled.is_set():
                return None
            try:
                return image_preview(FileContent.from_path(row["image"]), (1280, 720))
            except (OSError, ValueError, MemoryError):
                return None
        def shown(content):
            self.pending_images.discard(key)
            decoded = QImage.fromData(content) if content else QImage()
            self.images[key] = None if decoded.isNull() else decoded
            while len(self.images) > 12:
                self.images.popitem(last=False)
            self.view.viewport().update()
        self.submit(load, shown)

    def preview(self, row):
        """后台准备较大预览，复用标注接口且不修改原图。"""
        def shown(content):
            image = QImage.fromData(content)
            dialog = QDialog(self)
            dialog.setWindowTitle(tr("Screenshot"))
            dialog.resize(1000, 700)
            layout = QVBoxLayout(dialog)
            layout.addWidget(_Preview(image, row, dialog))
            dialog.exec()
        self.submit(lambda: image_preview(FileContent.from_path(row["image"]), (3840, 2160)), shown)

    def resizeEvent(self, event):
        anchor = self.anchor()
        super().resizeEvent(event)
        self.view.scheduleDelayedItemsLayout()
        self.restore(anchor)
