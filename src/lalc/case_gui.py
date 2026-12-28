"""开发窗口中的只读场景、路径及回放历史。"""
import json

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap, QPainter, QPen, QColor
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
                               QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .case_library import Library
from .run_editor import label


class CasePage(QWidget):
    """人工只选择版本和运行范围，场景由 Agent 维护。"""

    def __init__(self, window):
        super().__init__()
        self.setObjectName("developer-tests")
        self.window = window
        self.lib = Library(window.service.data_root)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 42, 24, 20)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.target = QComboBox()
        bar.addWidget(self.target, 1)
        for title, action in [(label("刷新", "Refresh"), self.refresh),
                              (label("运行所选", "Run selected"), lambda: self.run("selected")),
                              (label("重跑失败", "Retry failed"), lambda: self.run("failed")),
                              (label("运行全部", "Run all"), lambda: self.run("all"))]:
            button = QPushButton(title)
            button.clicked.connect(lambda _, fn=action: window._interact(fn))
            bar.addWidget(button)
        split = QSplitter()
        layout.addWidget(split, 1)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([label("组件 / 用例", "Component / case"), label("结果", "Result")])
        split.addWidget(self.tree)
        page = QWidget()
        right = QVBoxLayout(page)
        split.addWidget(page)
        split.setStretchFactor(1, 2)
        self.history, self.steps = QComboBox(), QComboBox()
        self.preview, self.detail = QLabel(), QPlainTextEdit()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(240, 140)
        self.preview.setScaledContents(False)
        self.detail.setReadOnly(True)
        for widget in (self.history, self.steps, self.preview, self.detail):
            right.addWidget(widget)
        self.tree.currentItemChanged.connect(self.choose)
        self.history.currentIndexChanged.connect(self.timeline)
        self.steps.currentIndexChanged.connect(self.show_step)

    def showEvent(self, event):
        super().showEvent(event)
        self.window._interact(self.refresh)

    def refresh(self):
        old = self.target.currentData()
        self.target.clear()
        self.target.addItem(label("当前草稿", "Draft"), None)
        for version in self.window.host.manager.list_manifests():
            self.target.addItem(version["manifest_id"], version["manifest_id"])
        self.target.setCurrentIndex(max(0, self.target.findData(old)))
        selected = self.selected()
        self.tree.clear()
        self.rows = self.lib.items()
        groups, first = {}, None
        for case in self.rows:
            name = case["logical_name"]
            if name not in groups:
                groups[name] = QTreeWidgetItem(self.tree, [name])
            row = QTreeWidgetItem(groups[name], [case.get("name") or case["id"], case["status"] or "—"])
            row.setData(0, Qt.UserRole, case["id"])
            if first is None or selected == case["id"]:
                first = row
        self.tree.expandAll()
        self.tree.resizeColumnToContents(0)
        self.tree.setCurrentItem(first)
        if not first:
            self.detail.setPlainText(label("暂无用例。请让 Agent 保存测试场景。", "Ask the Agent to save a test case."))

    def selected(self):
        item = self.tree.currentItem()
        return item.data(0, Qt.UserRole) if item else None

    def choose(self):
        self.history.clear()
        if key := self.selected():
            self.history.addItem(label("当前用例", "Current case"), {"case": self.lib.case(key)})
            for run in self.lib.history(key, 50):
                self.history.addItem(f'{run["recorded_at"]} · {run["target"]} · {run["status"]} · {run["duration_ms"]} ms', run)
            self.history.setCurrentIndex(1 if self.history.count() > 1 else 0)

    def timeline(self):
        self.steps.clear()
        self.preview.clear()
        self.detail.clear()
        if run := self.history.currentData():
            for name in run["case"]["scenes"]:
                self.steps.addItem(name, dict(scene=name))
            for i, event in enumerate(run.get("events", []), 1):
                self.steps.addItem(f'{i} · {event["scene"]} · {event["event"]} · {event["data"].get("logical_name","")}', event)

    def show_step(self):
        step = self.steps.currentData()
        if not step:
            return
        run = self.history.currentData()
        case = run["case"]
        scene = case["scenes"][step["scene"]]
        pix = QPixmap(str(self.lib.image(case["id"], scene["image"])))
        if not pix.isNull():
            painter = QPainter(pix)
            painter.setPen(QPen(QColor("#ff7137"), 3))
            for edge in scene.get("transitions", []):
                if "click" in edge:
                    painter.drawRect(*edge["click"])
                for rect in edge.get("drag", []):
                    painter.drawRect(*rect)
            args = step.get("data", {}).get("inputs", {})
            if "x" in args and "y" in args and all(type(args[k]) is int for k in ("x", "y")):
                painter.drawEllipse(args["x"]-10, args["y"]-10, 20, 20)
            painter.end()
        self.preview.setPixmap(pix.scaled(max(240, self.width()-400), 300, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self.detail.setPlainText(json.dumps({"step": step, **{k:v for k,v in run.items() if k != "events"}},
                                           indent=2, ensure_ascii=False))

    def run(self, scope):
        from .repair_tools import RepairTools
        ids = [row["id"] for row in self.rows if scope == "all" or
               (scope == "failed" and row["status"] not in (None, "passed")) or
               (scope == "selected" and row["id"] == self.selected())]
        target = self.target.currentData()
        host = self.window.repair_page.host

        def execute():
            with host.candidate_activity("Offline tests"):
                tools = RepairTools(host.service.data_root, None, host=host)
                for key in ids:
                    self.lib.run(tools, key, target)

        if ids:
            self.window.launch(execute, lambda _: self.refresh())
