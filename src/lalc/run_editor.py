"""运行页的双栏编辑器，序列和单个任务共用详情控件。"""

from copy import deepcopy
from inspect import getmodule

from PySide6.QtCore import Qt, QSignalBlocker, QSize, QRect
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QStyle, QScrollArea, QFrame, QSizePolicy, QLayout
from qfluentwidgets import isDarkTheme, themeColor, TogglePushButton, CaptionLabel, LineEdit, StrongBodyLabel
from qfluentwidgets.components.widgets.list_view import ListItemDelegate
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QGridLayout,
                               QHBoxLayout, QInputDialog, QListWidget, QListWidgetItem, QMenu,
                               QMessageBox, QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CardWidget, CheckBox, ComboBox, FluentIcon, ListWidget,
                            PrimaryPushButton, PushButton, SubtitleLabel, TitleLabel, ToolButton)

from .i18n import bilingual, display_name
from .sequences import Sequences


def label(zh, en):
    return bilingual(zh, en)


def row(layout, *items):
    line = QHBoxLayout()
    line.setSpacing(10)
    for item in items:
        if item is None:
            line.addStretch()
        else:
            line.addWidget(item)
    layout.addLayout(line)
    return line


def rotation_picker(base):
    """沿用镜牢扩展的筛选、勾选与拖拽逻辑，用紧凑双栏区分选队和排序。"""
    class RotationPicker(base):
        """在确认前只编辑轮换副本。"""

        def _build_ui(self):
            self.setWindowTitle(label("调整轮换", "Edit rotation"))
            self.setMinimumSize(600, 430)
            self.resize(660, 490)
            root = QVBoxLayout(self)
            root.setContentsMargins(22, 18, 22, 18)
            root.setSpacing(12)
            row(root, SubtitleLabel(label("队伍轮换", "Team rotation")), None)
            grid = QGridLayout()
            grid.setHorizontalSpacing(18)
            grid.setVerticalSpacing(8)
            root.addLayout(grid, 1)
            grid.addWidget(StrongBodyLabel(label("可用队伍", "Available teams")), 0, 0)
            self._counter = CaptionLabel()
            heading = QHBoxLayout()
            heading.addWidget(StrongBodyLabel(label("出战顺序", "Battle order")))
            heading.addStretch()
            heading.addWidget(self._counter)
            grid.addLayout(heading, 0, 1)
            self._search = LineEdit()
            self._search.setPlaceholderText(label("搜索队伍编号", "Search by team number"))
            self._search.setClearButtonEnabled(True)
            self._search.textChanged.connect(self._render_available)
            grid.addWidget(self._search, 1, 0)
            tools = QHBoxLayout()
            grid.addLayout(tools, 1, 1)
            self._up_button = ToolButton(FluentIcon.UP)
            self._down_button = ToolButton(FluentIcon.DOWN)
            self._remove_button = PushButton(label("移除", "Remove"))
            self._clear_button = PushButton(label("清空", "Clear"))
            for button, delta, title in ((self._up_button, -1, label("上移", "Move up")),
                                         (self._down_button, 1, label("下移", "Move down"))):
                button.setToolTip(title)
                button.setAccessibleName(title)
                button.clicked.connect(lambda checked=False, d=delta: self._move_current(d))
                tools.addWidget(button)
            tools.addWidget(self._remove_button)
            tools.addStretch()
            tools.addWidget(self._clear_button)
            self._remove_button.clicked.connect(self._remove_current)
            self._clear_button.clicked.connect(self._clear_all)
            self._available_list = QListWidget()
            self._order_list = QListWidget()
            for column, view in enumerate((self._available_list, self._order_list)):
                grid.setColumnStretch(column, 1)
                grid.addWidget(view, 2, column)
                view.setStyleSheet("QListWidget {background:palette(base); border:1px solid rgba(128,128,128,60);"
                                   "border-radius:8px; padding:4px} QListWidget::item {padding:7px; border-radius:5px}"
                                   "QListWidget::item:hover {background:rgba(128,128,128,24)}"
                                   "QListWidget::item:selected {background:" + themeColor().name() + ";color:" +
                                   ("black" if isDarkTheme() else "white") + "}")
            self._available_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
            self._available_list.itemClicked.connect(self._toggle_team)
            self._order_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
            self._order_list.setDefaultDropAction(Qt.DropAction.MoveAction)
            self._order_list.model().rowsMoved.connect(self._on_rows_moved)
            self._order_list.currentRowChanged.connect(self._update_buttons)
            grid.addWidget(CaptionLabel(label("点击加入，再点移除", "Click to add or remove")), 3, 0)
            grid.addWidget(CaptionLabel(label("拖动排序，按顺序循环出战", "Drag to reorder. Teams repeat in order.")), 3, 1)
            cancel = PushButton(label("取消", "Cancel"))
            cancel.clicked.connect(self.reject)
            self.confirm = PrimaryPushButton(label("确定", "OK"))
            self.confirm.clicked.connect(self.accept)
            self.empty = CaptionLabel(label("请至少选择一支队伍", "Select at least one team"))
            row(root, self.empty, None, cancel, self.confirm)

        def _sync_from_order(self):
            super()._sync_from_order()
            self.confirm.setEnabled(bool(self._teams))
            self.empty.setVisible(not self._teams)
            self._counter.setText(f"{len(self._teams)} / 40")

    return RotationPicker


class StepDelegate(ListItemDelegate):
    """行首展示拖动手柄，任务摘要过长时省略以保留可用栏宽。"""

    def paint(self, painter, option, index):
        painter.save()
        try:
            rect = option.rect.adjusted(1, 1, -1, -1)
            dark = isDarkTheme()
            selected = bool(option.state & QStyle.StateFlag.State_Selected)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            if selected or index.row() == self.hoverRow:
                color = themeColor() if selected else QColor("white" if dark else "black")
                color.setAlpha((58 if dark else 30) if selected else 14)
                painter.setBrush(color)
                painter.drawRoundedRect(rect, 9, 9)
            title, _, summary = index.data().partition("\n")
            offset = 14
            if self.parent().dragEnabled():
                painter.setBrush(QColor("#a29eae"))
                for x in (13, 18):
                    for y in (-6, 0, 6):
                        painter.drawEllipse(rect.left()+x, rect.center().y()+y, 3, 3)
                offset = 33
            width = max(1, rect.width()-offset-8)
            font = option.font
            for n, text in enumerate((title, summary)):
                font.setPixelSize(15 if n == 0 else 13)
                font.setBold(n == 0)
                painter.setFont(font)
                painter.setPen(QColor(("#f6f5fa" if dark else "#24242b") if not n else
                                      ("#b8b7c8" if dark else "#676572")))
                box = QRect(rect.left()+offset, rect.center().y()-22+23*n, width, 22)
                painter.drawText(box, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                                 painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, width))
        finally:
            painter.restore()


class RunEditor(QWidget):
    """用稳定的任务 ID 保存步骤，切换工作流时保留暂不可用的方案。"""

    def __init__(self, owner):
        super().__init__()
        from .gui import TaskCountSpinBox
        self.owner = owner
        try:
            self.store = Sequences(owner.service.data_root)
        except (OSError, ValueError) as error:
            owner.add_warning(str(error))
            self.store = Sequences(owner.service.data_root, read_only=True)
        self.plans = self.store.data["plans"]
        self.tasks = self.store.data["tasks"]
        self.keys = []
        self.single = False
        self.ready = True
        self.index = self.position = self.task_index = 0
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(16)
        self.sequence_btn = TogglePushButton(label("执行序列", "Sequence"))
        self.single_btn = TogglePushButton(label("单个任务", "Single task"))
        self.sequence_btn.clicked.connect(lambda: self.mode(False))
        self.single_btn.clicked.connect(lambda: self.mode(True))
        self.start = PrimaryPushButton(FluentIcon.PLAY, label("开始执行", "Start"))
        self.start.clicked.connect(lambda: owner._interact(owner.start_plan))
        from .home_log import HomeLog
        from PySide6.QtWidgets import QSplitter
        self.version = PushButton()
        self.version.clicked.connect(owner.choose_manifest)
        self.pause = PushButton(label("暂停", "Pause"))
        self.pause.clicked.connect(self.toggle_pause)
        self.stop = PushButton(label("停止", "Stop"))
        self.stop.clicked.connect(lambda: self.child.stop_run() if self.child_busy else owner.service.stop())
        self.pause.hide()
        self.stop.hide()
        self.header = row(outer, TitleLabel(label("运行", "Run")), self.sequence_btn, self.single_btn,
            None, self.version, owner.warning_button, self.start, self.pause, self.stop)
        self.notice = BodyLabel()
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.setWordWrap(True)
        self.notice.hide()
        outer.addWidget(self.notice)
        import sys
        self.child = None
        self.background = False
        if sys.platform == "win32" and not getattr(sys, "frozen", False):
            self.desktop_button = TogglePushButton(label("主桌面", "Desktop"))
            self.child_button = TogglePushButton(label("子会话 (后台)", "Child session (background)"))
            self.desktop_button.clicked.connect(lambda: self.select_target(False))
            self.child_button.clicked.connect(lambda: self.select_target(True))
            self.preview = PushButton(label("查看子桌面", "View desktop"))
            self.preview.clicked.connect(self.open_child)
            self.environment = BodyLabel()
            self.environment.setWordWrap(True)
            self.environment.setTextFormat(Qt.TextFormat.PlainText)
            self.environment.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            target = row(outer, self.desktop_button, self.child_button, self.environment, self.preview)
            target.setStretch(2, 1)
            self.background = self.store.data.get("environment") == "child"
            self.render_target()
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(7)
        outer.addWidget(self.splitter, 1)
        top = QWidget()
        self.splitter.addWidget(top)
        self.live = HomeLog(self)
        self.splitter.addWidget(self.live)
        self.body = body = QHBoxLayout(top)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(16)
        self.list_card = left = CardWidget()
        body.addWidget(left, 2, Qt.AlignmentFlag.AlignTop)
        panel = QVBoxLayout(left)
        panel.setContentsMargins(14, 16, 14, 16)
        self.toolbar = QWidget()
        bar = QHBoxLayout(self.toolbar)
        bar.setContentsMargins(0, 0, 0, 0)
        self.choice = ComboBox()
        self.choice.setMinimumWidth(110)
        self.choice.currentIndexChanged.connect(self.select_plan)
        bar.addWidget(self.choice, 1)
        new = PushButton(FluentIcon.ADD, label("新建", "New"))
        new.clicked.connect(lambda: self.plan_name("new"))
        bar.addWidget(new)
        menu = ToolButton(FluentIcon.MORE)
        menu.clicked.connect(self.plan_menu)
        bar.addWidget(menu)
        panel.addWidget(self.toolbar)
        self.schedule_row = None
        if sys.platform == "win32":
            from .schedule_gui import ScheduleRow
            self.schedule_row = ScheduleRow(self)
            panel.addWidget(self.schedule_row)
        self.heading = SubtitleLabel(label("任务列表", "Tasks"))
        panel.addWidget(self.heading)
        self.items = ListWidget()
        self.items.setItemDelegate(StepDelegate(self.items))
        self.items.setSpacing(3)
        self.items.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.items.setDragDropOverwriteMode(False)
        self.items.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.items.model().rowsMoved.connect(self.moved)
        self.items.currentRowChanged.connect(self.select_item)
        panel.addWidget(self.items, 1)
        self.add = PushButton(FluentIcon.ADD, label("添加步骤", "Add step"))
        self.add.clicked.connect(self.add_menu)
        panel.addWidget(self.add)
        self.details = QScrollArea()
        self.details.setFrameShape(QFrame.Shape.NoFrame)
        self.details.setWidgetResizable(True)
        self.details.setStyleSheet("QScrollArea, QWidget#taskDetails { background: transparent; }")
        body.addWidget(self.details, 3)
        panel = QWidget()
        panel.setObjectName("taskDetails")
        self.details.setWidget(panel)
        self.detail_layout = QVBoxLayout(panel)
        self.detail_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinAndMaxSize)
        self.detail_layout.setContentsMargins(0, 0, 4, 0)
        self.detail_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.card = CardWidget()
        self.card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.detail_layout.addWidget(self.card)
        self.overview = self.mirror = self.picker = None
        right = QVBoxLayout(self.card)
        right.setContentsMargins(22, 20, 22, 20)
        right.setSpacing(20)
        self.title = SubtitleLabel()
        self.copy = PushButton()
        self.copy.clicked.connect(self.duplicate)
        self.remove = ToolButton(FluentIcon.DELETE)
        self.remove.setToolTip(label("删除步骤", "Remove step"))
        self.remove.clicked.connect(self.delete)
        row(right, self.title, None, self.copy, self.remove)
        self.count = TaskCountSpinBox()
        self.count.valueChanged.connect(lambda n: self.change("count", n))
        self.count_label = BodyLabel(label("执行次数", "Repetitions"))
        row(right, self.count_label, None, self.count)
        self.difficulty = ComboBox()
        self.difficulty.addItems([label("普通", "Normal"), label("困难", "Hard")])
        self.difficulty.currentIndexChanged.connect(lambda i: self.change("difficulty", ("normal", "hard")[i]))
        self.diff_label = BodyLabel(label("难度", "Difficulty"))
        row(right, self.diff_label, None, self.difficulty)
        self.team_label = BodyLabel()
        self.teams = PushButton()
        self.teams.clicked.connect(self.edit_teams)
        self.rotation = QWidget()
        self.rotation_rows = QHBoxLayout(self.rotation)
        self.rotation_rows.setContentsMargins(0, 0, 0, 0)
        self.rotation_rows.setSpacing(6)
        row(right, self.team_label, None, self.rotation, self.teams)
        self.team_jump = PushButton(label("队伍配置", "Team presets"))
        self.team_jump.clicked.connect(lambda: self.jump("sinners.team_presets"))
        self.settings = PushButton()
        self.settings.clicked.connect(lambda: self.jump(self.owner.task_pages[self.selected()["id"]].page_id))
        row(right, self.team_jump, self.settings, None)
        self.empty = BodyLabel()
        self.empty.setWordWrap(True)
        outer.addWidget(self.empty)
        self.hint = BodyLabel()
        self.hint.setWordWrap(True)
        outer.addWidget(self.hint)

    def bind_mirror(self, page):
        """复用内置镜牢页的实时摘要和编辑入口，其他扩展保留自己的设置页。"""
        if self.mirror is not None or not page or page.page_id != "mirror.settings":
            return
        widget = page.widget
        routes = getattr(widget, "_routes", {})
        pivot = getattr(widget, "_pivot", None)
        keys = {"overview", "teams", "stars", "shop", "gifts", "themes"}
        picker = getattr(getmodule(type(widget)), "TeamPickerDialog", None)
        scroll = getattr(widget, "_run_overview_scroll", None)
        summaries = getattr(widget, "_summaries", {})
        targets = ("stars", "shop", "gifts", "themes")
        if not picker or not keys.issubset(routes) or not {"teams", *targets}.issubset(summaries):
            return
        if scroll is None:
            if not keys.issubset(getattr(pivot, "items", {})):
                return
            tabs = widget._tabs
            scroll = tabs.widget(routes["overview"])
            if not isinstance(scroll, QScrollArea) or not scroll.widget():
                return
            for control in (widget._difficulty_combo, summaries["teams"]):
                control.parentWidget().hide()
            # 旧页每次显示都会进入 overview，令该路由指向最近编辑的标签。
            widget._run_overview_scroll = scroll
            widget._select_tab("stars")
            for key in ("overview", "teams"):
                # 仅移除本页的入口，避免清除其他窗口的同名导航记录。
                pivot.items.pop(key).hide()
            routes["overview"] = tabs.currentIndex()
            tabs.currentChanged.connect(lambda index: routes.update(overview=index))
        self.mirror, self.picker = widget, rotation_picker(picker)
        self.overview = scroll.takeWidget()
        self.detail_layout.addWidget(self.overview)
        self.overview.hide()
        for key in targets:
            edit = summaries[key].parentWidget().findChild(PushButton)
            edit.clicked.connect(self.jump_mirror)
        for catalog in (widget._shop_gifts, widget._theme_packs):
            if catalog._snapshot is None:
                catalog._request_catalog()

    def release_overview(self):
        """主窗口关闭后页面仍可能复用，将总览交还原页面。"""
        if self.overview is not None:
            self.mirror._run_overview_scroll.setWidget(self.overview)
            self.overview = None

    def jump_mirror(self):
        self.jump("mirror.settings")

    def show_rotation(self, teams):
        """逐队编辑直接定位到对应预设，顺序由当前步骤独立保存。"""
        while self.rotation_rows.count():
            item = self.rotation_rows.takeAt(0).widget()
            item.hide()
            item.deleteLater()
        editable = any(p.page_id == "sinners.team_presets" and callable(getattr(p.widget, "focus_team", None))
                       for p in self.owner.business_pages)
        for index, number in enumerate(teams[:2]):
            if index:
                self.rotation_rows.addWidget(BodyLabel("→"))
            name = label("队伍 ", "Team ") + str(number)
            edit = PushButton(FluentIcon.EDIT, name)
            action = label("编辑", "Edit ") + name
            edit.setAccessibleName(action)
            edit.setToolTip(action)
            edit.setEnabled(editable)
            edit.clicked.connect(lambda checked=False, n=number: self.mirror._open_team_editor(n))
            self.rotation_rows.addWidget(edit)
        if len(teams) > 2:
            more = PushButton(f"+{len(teams) - 2}")
            more.setToolTip(label("编辑其余队伍", "Edit remaining teams"))
            more.setEnabled(editable)
            more.clicked.connect(lambda: self.more_teams(more, teams[2:]))
            self.rotation_rows.addWidget(more)

    def more_teams(self, button, numbers):
        """按出战顺序列出折叠的队伍，保留每支队伍的直接编辑入口。"""
        menu = QMenu(self)
        for index, number in enumerate(numbers, 3):
            action = menu.addAction(f"{index}.  " + label("编辑队伍 ", "Edit team ") + str(number))
            action.triggered.connect(lambda checked=False, n=number: self.mirror._open_team_editor(n))
        menu.exec(button.mapToGlobal(button.rect().bottomLeft()))
        menu.deleteLater()

    def jump(self, identity):
        for page in self.owner.business_pages:
            if page.page_id == identity:
                self.owner.switchTo(page.widget)
                return

    def refresh(self):
        """首次使用时读取已有任务次数、难度和队伍，之后只读用户已保存的步骤。"""
        self.keys = list(self.owner.run_tasks)
        self.keys.sort(key=lambda k: {"mirror": 0, "exp": 1, "thread": 2}.get(k, 3))
        for key in self.keys:
            if key in self.tasks:
                continue
            page = self.owner.task_pages[key]
            saved = self.owner.page_store.value["pages"].get(page.page_id, {}) if page else {}
            teams = [saved.get(key + "_team", 1)]
            if key == "mirror" and page:
                try:
                    order = page.context.read_resource_json("team_order") or {}
                except (ValueError, OSError) as exc:
                    self.owner.add_warning(str(exc))
                    order = {}
                teams = order.get("teams", [])
                if not isinstance(teams, list):
                    teams = []
            teams = list(dict.fromkeys(t for t in teams if type(t) is int and 1 <= t <= 40))
            self.tasks[key] = dict(id=key, teams=teams or [1],
                                   count=self.owner.page_store.task_setting(key)["count"],
                                   difficulty="hard" if saved.get("difficulty") == "hard" else "normal")
        if not self.plans and self.keys:
            key = self.keys[0]
            self.plans.append(dict(name=self.name(key), steps=[deepcopy(self.tasks[key])]))
        self.draw()

    def name(self, key):
        if key not in self.keys:
            return key + label("（不可用）", " (unavailable)")
        names = {"mirror": label("镜牢", "Mirror Dungeon"), "exp": label("经验采光", "EXP"),
                 "thread": label("纺锤采光", "Thread")}
        task = self.owner.run_tasks[key]
        title = display_name(task.get("names", {}), task["name"])
        return names.get(key, title) if self.owner.task_pages.get(key) else title

    def mode(self, single):
        self.single = single
        self.draw()

    def steps(self):
        if self.single:
            return [self.tasks[key] for key in self.keys]
        return self.plans[self.index]["steps"] if self.plans else []

    def selected(self):
        return self.steps()[self.task_index if self.single else self.position]

    @property
    def child_busy(self):
        return self.child is not None and self.child.busy

    def select_target(self, background):
        """独立保存运行环境，不因连接变化或切换任务而回退主桌面。"""
        if not self.child_busy:
            self.background = background
            self.store.data["environment"] = "child" if background else "desktop"
            self.save()
        self.render_target()

    def render_target(self):
        """运行时锁定已提交的配置，预览及后台控制仍可操作。"""
        if not hasattr(self, "child_button"):
            return
        child = self.child
        busy = self.child_busy
        self.desktop_button.setChecked(not self.background)
        self.child_button.setChecked(self.background)
        for control in (self.desktop_button, self.child_button, self.single_btn, self.sequence_btn):
            control.setEnabled(not busy)
        if hasattr(self, "details"):
            self.list_card.setEnabled(not busy)
            self.details.setEnabled(not busy)
            self.update_start()
        self.preview.setVisible(self.background)
        self.pause.setVisible(bool(child and child.running))
        self.pause.setEnabled(bool(child and not child.stopping))
        self.pause.setText(label("继续", "Resume") if child and child.paused else label("暂停", "Pause"))
        self.stop.setVisible(busy)
        self.start.setVisible(not busy)
        self.stop.setEnabled(bool(child and not child.stopping))
        if not self.background:
            text = ""
        elif child and child.stopping:
            text = "正在停止…"
        elif child and child.running:
            text = "已暂停" if child.paused else "子会话执行中"
        elif child and child.pending:
            text = "正在提交任务…"
        elif child and child.close_deadline:
            text = "正在关闭主桌面的游戏…"
        elif child and child.game_deadline:
            text = "等待游戏启动…"
        elif child and child.launch_deadline:
            text = "正在启动代理…"
        elif busy:
            text = "正在连接子会话…"
        elif child and child.pid:
            text = "游戏已就绪" + (" · " + child.outcome if child.outcome else "")
        elif child and child.outcome:
            text = child.outcome
        elif child and child.socket:
            text = "代理在线 · 等待游戏"
        else:
            text = label("执行时自动连接", "Connect on start")
        self.environment.setText(text)
        self.environment.setToolTip(text)

    def ensure_child(self):
        """编辑器持有独立预览，避免主窗口限制其层级和最小化状态。"""
        if self.child is None:
            from .child_desktop import ChildDesktop
            self.child = ChildDesktop()
            self.child.changed.connect(self.child_changed)
            self.child.logs.connect(self.append_logs)
        return self.child

    def append_logs(self, records):
        self.live.append(records)

    def toggle_pause(self):
        """暂停与恢复只发给当前执行端。"""
        if self.child_busy:
            self.child.command("resume" if self.child.paused else "pause")
        else:
            service = self.owner.service
            service.resume() if service.status["paused"] else service.pause()

    def render_local(self, state):
        """运行时只锁配置，保留日志及暂停、停止控件。"""
        running = state["phase"] == "running"
        self.start.setVisible(not running)
        for widget in (self.sequence_btn, self.single_btn, self.list_card, self.details):
            widget.setEnabled(not running)
        if hasattr(self, "desktop_button"):
            self.desktop_button.setEnabled(not running)
            self.child_button.setEnabled(not running)
        self.pause.setVisible(running)
        self.stop.setVisible(running)
        self.stop.setEnabled(running)
        self.pause.setEnabled(not state.get("resume_pending"))
        self.pause.setText(label("继续", "Resume") if state.get("paused") else label("暂停", "Pause"))
        self.live.append(state.get("log_records", state.get("trace", ())))
        info = state.get("pause_info") if running else None
        if info:
            from .i18n import tr
            instruction = tr("Resuming restarts the current Step.") if info.get("restart_step", True) else tr(
                "Resuming continues Workflow observation and scheduling.")
            self.notice.setText("\n".join([info["reason"], info["description"], info.get("resume_description", instruction)]))
            if self.notice.isHidden():
                self.owner.showNormal()
                self.owner.raise_()
                self.owner.activateWindow()
        self.notice.setVisible(bool(info))
        if not running:
            result = state.get("result") or {}
            ok = result.get("status") in ("success", "completed") and result.get("all_tasks_succeeded", True)
            self.live.finish(label("已完成", "Completed") if ok else label("已中止或未全部成功", "Incomplete"))

    def child_changed(self):
        busy = self.child_busy
        if not self.owner.owns_run:
            self.render_target()
        if not busy and getattr(self, "_last_busy", False):
            self.live.finish(self.child.outcome or label("已停止", "Stopped"))
        if busy != getattr(self, "_last_busy", False):
            self._last_busy = busy
            self.owner.render_state(self.owner.service.status)

    def open_child(self):
        child = self.ensure_child()
        child.showNormal()
        child.raise_()
        child.activateWindow()

    def run_child(self, plan):
        """只由主运行页发起，使用与主桌面相同的方案快照。"""
        child = self.ensure_child()
        request = plan.get("_language_request")
        child.request_run(plan, request[0] if request else self.owner.service.game_language)
        self.live.begin(plan["manifest_id"])

    def snapshot(self):
        """取出启动时的独立副本，避免后台读取控件。"""
        return deepcopy([self.selected()] if self.single else self.steps())

    def save(self):
        self.owner._interact(self.store.save)

    def describe(self, i, step):
        key = step["id"]
        parts = []
        if self.owner.task_pages.get(key) and key == "mirror":
            parts.append(label("困难", "Hard") if step["difficulty"] == "hard" else label("普通", "Normal"))
        if self.owner.task_pages.get(key) and key in ("mirror", "exp", "thread"):
            parts.append(label("队伍 ", "Team ") + " → ".join(map(str, step["teams"])))
        if key in self.keys and self.owner.run_tasks[key]["show_task_count"]:
            parts.append(str(step["count"]) + label(" 次", " runs"))
        prefix = "" if self.single else f"{i + 1:02}    "
        return prefix + self.name(key) + ("\n" + "   ·   ".join(parts) if parts else "")

    def draw(self):
        self.toolbar.setVisible(not self.single)
        if self.schedule_row:
            self.schedule_row.refresh()
        self.heading.setVisible(self.single)
        self.add.setVisible(not self.single)
        self.items.setToolTip(label("点击编辑任务", "Select a task to edit") if self.single else
                              label("拖动步骤排序，点击编辑", "Drag to reorder, click to edit"))
        if hasattr(self.owner, "llc"):
            self.owner.llc.render()
        else:
            self.start.setText(label("运行任务", "Run task") if self.single else label("开始执行", "Start"))
        for button, active in ((self.sequence_btn, not self.single), (self.single_btn, self.single)):
            button.setChecked(active)
        with QSignalBlocker(self.choice):
            self.choice.clear()
            self.choice.addItems([p["name"] for p in self.plans])
            self.choice.setCurrentIndex(self.index)
        steps = self.steps()
        self.items.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop if self.single
                                   else QAbstractItemView.DragDropMode.InternalMove)
        self.items.setMinimumHeight(80)
        self.items.setMaximumHeight(min(6, max(1, len(steps))) * 76 + 8)
        with QSignalBlocker(self.items):
            self.items.clear()
            for i, step in enumerate(steps):
                item = QListWidgetItem(self.describe(i, step))
                item.setSizeHint(QSize(0, 68))
                self.items.addItem(item)
            i = max(0, min(self.task_index if self.single else self.position, len(steps) - 1))
            self.items.setCurrentRow(i)
            if steps:
                self.items.scrollToItem(self.items.item(i))
        self.list_card.layout().activate()
        self.select_item(i)
        self.empty.setText(label("请先添加步骤。", "Add a step first.") if not steps else
                           label("方案包含不可用任务，请移除或切换工作流版本。", "Some tasks are unavailable."))
        self.empty.setVisible(not steps or any(s["id"] not in self.keys for s in steps))
        self.update_start()

    def update_start(self):
        steps = self.steps()
        self.start.setEnabled(not self.owner.owns_run and not self.child_busy and self.ready and bool(steps) and all(s["id"] in self.keys for s in steps))

    def select_plan(self, i):
        if i >= 0:
            self.index, self.position = i, 0
            self.draw()

    def select_item(self, i):
        if self.single:
            self.task_index = max(0, i)
        else:
            self.position = max(0, i)
        self.details.setVisible(bool(self.steps()) and not self.live.focused)
        self.details.verticalScrollBar().setValue(0)
        if not self.steps() or i < 0 or i >= len(self.steps()):
            return
        step = self.selected()
        key = step["id"]
        self.title.setText(self.name(key))
        self.remove.setVisible(not self.single)
        self.copy.setText(label("加入序列", "Add to sequence") if self.single else label("复制步骤", "Duplicate"))
        self.copy.setEnabled(key in self.keys)
        self.settings.setText(label("镜牢通用设置", "Mirror settings") if key == "mirror" else label("任务设置", "Settings"))
        has_team = self.owner.task_pages.get(key) is not None and key in ("mirror", "exp", "thread")
        self.team_jump.setVisible(has_team and not (key == "mirror" and self.mirror) and any(p.page_id == "sinners.team_presets" for p in self.owner.business_pages))
        self.settings.setVisible(self.owner.task_pages.get(key) is not None and key not in ("exp", "thread"))
        for widget in (self.count_label, self.count):
            widget.setVisible(key in self.keys and self.owner.run_tasks[key]["show_task_count"])
        for widget in (self.diff_label, self.difficulty):
            widget.setVisible(has_team and key == "mirror")
        for widget in (self.team_label, self.teams):
            widget.setVisible(has_team)
        with QSignalBlocker(self.count), QSignalBlocker(self.difficulty):
            self.count.setValue(step["count"])
            self.difficulty.setCurrentIndex(int(step["difficulty"] == "hard"))
        self.team_label.setText(label("队伍轮换", "Rotation") if key == "mirror" else label("出战队伍", "Team"))
        order = " → ".join(map(str, step["teams"]))
        self.teams.setText(label("队伍 ", "Team ") + (order if len(order) < 22 else order[:18] + "…"))
        self.teams.setToolTip(order)
        self.teams.setAccessibleName(self.team_label.text())
        mirror = has_team and key == "mirror" and key in self.keys and self.overview is not None
        self.rotation.setVisible(mirror)
        if self.overview is not None:
            self.overview.setVisible(mirror)
        if mirror:
            self.teams.setText(label("调整", "Adjust"))
            self.teams.setAccessibleName(label("调整轮换", "Edit rotation"))
            self.settings.hide()
            self.show_rotation(step["teams"])
        self.card.updateGeometry()

    def change(self, key, value):
        if not self.steps():
            return
        self.selected()[key] = value
        i = self.task_index if self.single else self.position
        self.items.item(i).setText(self.describe(i, self.selected()))
        self.save()

    def edit_teams(self):
        if self.selected()["id"] == "mirror" and self.picker:
            dialog = self.picker(self.mirror._context, self.selected()["teams"], self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.change("teams", dialog.selected_teams())
                self.select_item(self.items.currentRow())
            dialog.deleteLater()
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(self.team_label.text())
        grid = QGridLayout(dialog)
        order = self.selected()["teams"].copy()
        multi = self.selected()["id"] == "mirror"
        summary = BodyLabel()
        summary.setWordWrap(True)
        grid.addWidget(summary, 0, 0, 1, 5)
        boxes = []
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        def update(n):
            if n in order:
                order.remove(n)
            elif multi:
                order.append(n)
            else:
                order[:] = [n]
            for i, box in enumerate(boxes, 1):
                box.setChecked(i in order)
            summary.setText(" → ".join(map(str, order)))
            buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(order))
        for n in range(1, 41):
            box = CheckBox(str(n))
            box.setChecked(n in order)
            box.clicked.connect(lambda _, n=n: update(n))
            boxes.append(box)
            grid.addWidget(box, 1 + (n-1)//5, (n-1)%5)
        summary.setText(" → ".join(map(str, order)))
        grid.addWidget(buttons, 9, 0, 1, 5)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        if dialog.exec():
            self.change("teams", order)
            self.select_item(self.items.currentRow())
        dialog.deleteLater()

    def moved(self, parent, first, last, destination, target):
        """Qt 移动信号的目标行按移动前的位置计数。"""
        if self.single:
            return
        steps = self.steps()
        self.position = target - int(target > first)
        steps.insert(self.position, steps.pop(first))
        for i, step in enumerate(steps):
            self.items.item(i).setText(self.describe(i, step))
        self.save()
        self.select_item(self.position)

    def plan_menu(self):
        menu = QMenu(self)
        rename = menu.addAction(label("重命名", "Rename"))
        copy = menu.addAction(label("复制方案", "Duplicate"))
        delete = menu.addAction(label("删除方案", "Delete"))
        delete.setEnabled(len(self.plans) > 1)
        action = menu.exec(self.toolbar.mapToGlobal(self.toolbar.rect().bottomRight()))
        if action == rename:
            self.plan_name("rename")
        elif action == copy:
            self.plan_name("copy")
        elif action == delete and QMessageBox.question(self, label("删除方案", "Delete"),
                self.plans[self.index]["name"] + "?") == QMessageBox.StandardButton.Yes:
            def remove():
                from .sequence_schedule import update_schedule
                update_schedule(self.store, self.index, None)
                self.index = self.position = 0
                self.draw()
            self.owner._interact(remove)

    def plan_name(self, action):
        name, ok = QInputDialog.getText(self, label("方案", "Plan"), label("方案名称", "Name"),
                                        text=self.plans[self.index]["name"] if action == "rename" else "")
        name = name.strip()
        if not ok or not name:
            return
        if any(p["name"] == name for p in self.plans):
            QMessageBox.warning(self, label("方案", "Plan"), label("方案名称已存在。", "Name already exists."))
            return
        if action == "rename":
            self.plans[self.index]["name"] = name
        else:
            self.plans.append(dict(name=name, steps=deepcopy(self.steps()) if action == "copy" else []))
            self.index, self.position = len(self.plans)-1, 0
        self.save()
        self.draw()

    def add_menu(self):
        menu = QMenu(self)
        actions = {menu.addAction(self.name(k)): k for k in self.keys}
        action = menu.exec(self.add.mapToGlobal(self.add.rect().bottomLeft()))
        if action in actions:
            self.append(actions[action])

    def append(self, key):
        self.steps().append(deepcopy(self.tasks[key]))
        self.position = len(self.steps()) - 1
        self.save()
        self.draw()

    def duplicate(self):
        if self.single:
            key = self.selected()["id"]
            names = [p["name"] for p in self.plans]
            name, ok = QInputDialog.getItem(self, label("加入序列", "Add to sequence"),
                                             label("方案", "Plan"), names, self.index, False)
            if ok:
                self.index = names.index(name)
                self.single = False
                self.append(key)
        else:
            self.steps().insert(self.position + 1, deepcopy(self.selected()))
            self.position += 1
            self.save()
            self.draw()

    def delete(self):
        self.steps().pop(self.position)
        self.save()
        self.draw()
