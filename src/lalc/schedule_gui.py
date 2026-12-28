"""运行页的序列定时开关和时间编辑窗口。"""

from datetime import datetime
from PySide6.QtCore import QDate, QSignalBlocker, QTime, Qt, QTimer
from PySide6.QtWidgets import (QDateEdit, QDialog, QGridLayout, QHBoxLayout, QScrollArea,
                               QTimeEdit, QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CheckBox, ComboBox, FluentIcon, PrimaryPushButton,
                            PushButton, SwitchButton, TogglePushButton, ToolButton)

from .run_editor import label
from .sequence_schedule import occurrences, update_schedule


def weekdays():
    return label("一 二 三 四 五 六 日", "Mo Tu We Th Fr Sa Su").split()


class ScheduleDialog(QDialog):
    """按触发方式展示日期或星期，复用一组可增删的时刻。"""

    def __init__(self, parent, config):
        super().__init__(parent)
        self.setWindowTitle(label("自动触发", "Schedule"))
        self.setMinimumWidth(410)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)
        grid = QGridLayout()
        layout.addLayout(grid)
        grid.addWidget(BodyLabel(label("触发方式", "Repeat")), 0, 0)
        self.kind = ComboBox()
        self.kind.addItems([label("每日", "Daily"), label("每周", "Weekly"), label("指定日期", "Specific date")])
        self.kinds = ("daily", "weekly", "date")
        self.kind.setCurrentIndex(self.kinds.index(config.get("kind", "daily")))
        grid.addWidget(self.kind, 0, 1)
        self.date = QDateEdit()
        self.date.setCalendarPopup(True)
        self.date.setDisplayFormat("yyyy-MM-dd")
        self.date.setMinimumDate(QDate.currentDate())
        self.date.setDate(QDate.fromString(config["date"], "yyyy-MM-dd") if config.get("date")
                          else QDate.currentDate().addDays(1))
        grid.addWidget(self.date, 1, 1)
        self.week = QWidget()
        line = QHBoxLayout(self.week)
        line.setContentsMargins(0, 0, 0, 0)
        self.days = []
        for i, name in enumerate(weekdays()):
            day = TogglePushButton(name)
            day.setFixedWidth(42)
            day.setChecked(i in config.get("days", [datetime.now().weekday()]))
            line.addWidget(day)
            self.days.append(day)
        layout.addWidget(self.week)
        self.kind.currentIndexChanged.connect(self.show_fields)
        self.show_fields()
        header = QHBoxLayout()
        header.addWidget(BodyLabel(label("执行时间", "Run at")))
        header.addStretch()
        self.add = ToolButton(FluentIcon.ADD)
        self.add.setAccessibleName(label("添加时间", "Add time"))
        self.add.clicked.connect(lambda: self.add_time("05:00"))
        header.addWidget(self.add)
        layout.addLayout(header)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea {border: none; background: transparent}")
        container = QWidget()
        self.rows = QVBoxLayout(container)
        self.rows.setContentsMargins(0, 0, 4, 0)
        self.rows.setSpacing(6)
        self.scroll.setWidget(container)
        layout.addWidget(self.scroll)
        self.times = []
        for value in config.get("times", ["05:00"]):
            self.add_time(value)
        self.options = {}
        for key, text in (
            ("close", label("执行结束后关闭游戏和助手", "Close game and assistant after execution")),
            ("catch_up", label("错过执行时间后自动补跑", "Run missed schedules")),
            ("wake", label("允许唤醒睡眠中的电脑", "Allow waking the computer")),
        ):
            box = CheckBox(text)
            box.setChecked(config.get(key, key != "wake"))
            layout.addWidget(box)
            self.options[key] = box
        self.options["close"].setToolTip(label("仅关闭定时启动的助手，等待队列清空后退出。",
                                               "Only close a scheduled instance after its queue drains."))
        self.error = BodyLabel()
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = PushButton(label("取消", "Cancel"))
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        save = PrimaryPushButton(label("保存", "Save"))
        save.clicked.connect(self.validate)
        buttons.addWidget(save)
        layout.addLayout(buttons)

    def show_fields(self):
        self.week.setVisible(self.kind.currentIndex() == 1)
        self.date.setVisible(self.kind.currentIndex() == 2)
        self.adjustSize()

    def add_time(self, value):
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        edit = QTimeEdit(QTime.fromString(value, "HH:mm"))
        edit.setDisplayFormat("HH:mm")
        edit.setMinimumHeight(32)
        line.addWidget(edit, 1)
        remove = ToolButton(FluentIcon.DELETE)
        remove.setAccessibleName(label("移除时间", "Remove time"))
        line.addWidget(remove)
        self.rows.addWidget(row)
        self.times.append((edit, remove))

        def discard():
            self.times.remove((edit, remove))
            self.rows.removeWidget(row)
            row.deleteLater()
            self.resize_times()

        remove.clicked.connect(discard)
        self.resize_times()
        QTimer.singleShot(0, row, lambda: self.scroll.ensureWidgetVisible(row))

    def resize_times(self):
        count = len(self.times)
        self.scroll.setFixedHeight(min(count, 4) * 40)
        self.add.setEnabled(count < 48)
        for _, button in self.times:
            button.setEnabled(count > 1)
        self.adjustSize()

    def validate(self):
        config = dict(enabled=True, kind=self.kinds[self.kind.currentIndex()],
                      days=[i for i, day in enumerate(self.days) if day.isChecked()],
                      date=self.date.date().toString("yyyy-MM-dd"),
                      times=sorted(edit.time().toString("HH:mm") for edit, _ in self.times),
                      **{key: box.isChecked() for key, box in self.options.items()})
        try:
            if not occurrences(config, datetime.now()):
                raise ValueError(label("请选择未来的执行时间", "Choose a future time"))
        except ValueError as exc:
            self.error.setText(str(exc))
            self.error.show()
            return
        self.config = config
        self.accept()


class ScheduleRow(QWidget):
    """切换序列时只更新显示，用户明确保存后才更改计划任务。"""

    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        line = QHBoxLayout(self)
        line.setContentsMargins(0, 0, 0, 0)
        self.summary = PushButton(FluentIcon.HISTORY, label("自动触发", "Schedule"))
        self.summary.clicked.connect(self.edit)
        line.addWidget(self.summary, 1)
        self.toggle = SwitchButton()
        self.toggle.setOnText("")
        self.toggle.setOffText("")
        self.toggle.setAccessibleName(label("自动触发", "Schedule"))
        self.toggle.checkedChanged.connect(self.switch)
        line.addWidget(self.toggle)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(30000)

    def refresh(self):
        editor = self.editor
        self.setVisible(not editor.single and bool(editor.plans))
        if editor.single or not editor.plans:
            return
        plan = editor.plans[editor.index]
        config = plan.get("schedule") or {}
        enabled = config.get("enabled", False)
        self.setEnabled(not editor.store.read_only and bool(plan["steps"] or config))
        with QSignalBlocker(self.toggle):
            self.toggle.setChecked(enabled)
        title = label("自动触发", "Schedule")
        detail = ""
        if enabled:
            now = datetime.now()
            points = occurrences(config, now)
            kind = config["kind"]
            day = label("每日", "Daily")
            if kind == "weekly":
                day = label("周", "") + " ".join(weekdays()[d] for d in config["days"])
            elif kind == "date":
                day = config["date"]
            detail = day + "  " + ", ".join(config["times"])
            if points:
                detail += label("\n下次执行 ", "\nNext run ") + points[0].strftime("%Y-%m-%d %H:%M")
                if kind == "weekly" and len(config["days"]) > 3:
                    count = len(config["days"])
                    day = label("每周%d天" % count, f"{count} days/week")
                title = day + "  " + points[0].strftime("%H:%M")
                if len(config["times"]) > 1:
                    title += f"  +{len(config['times']) - 1}"
            else:
                title = label("指定时间已过", "Schedule elapsed")
        self.summary.setText(title)
        self.summary.setToolTip(detail or label("设置自动触发", "Edit schedule"))

    def apply(self, config):
        editor = self.editor
        editor.owner._interact(lambda: update_schedule(editor.store, editor.index, config))
        self.refresh()

    def edit(self):
        editor = self.editor
        dialog = ScheduleDialog(self, editor.plans[editor.index].get("schedule", {}))
        try:
            if dialog.exec():
                self.apply(dialog.config)
            else:
                self.refresh()
        finally:
            dialog.deleteLater()

    def switch(self, enabled):
        config = self.editor.plans[self.editor.index].get("schedule")
        if not config or (enabled and not occurrences(config, datetime.now())):
            self.edit()
        else:
            self.apply(dict(config, enabled=enabled))
