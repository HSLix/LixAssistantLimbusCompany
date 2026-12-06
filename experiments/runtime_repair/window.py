"""独立评测窗口：只展示已登记批次和结果，不改正式 LALC 界面。"""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal, Slot
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
    QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .batch import CONDITION_LABELS, batch_root, create_batch, export_csv, load_attempts, load_plan, report_rows
from .screenshot_view import ScreenshotDialog
from .snapshot import capture_snapshot, compare_environment, restore_snapshot


class _Task(QObject):
    """大目录复制和哈希比较在后台执行，避免窗口停止响应。"""

    finished = Signal(object, object)

    def __init__(self, function):
        super().__init__()
        self.function = function

    def run(self):
        try:
            self.finished.emit(self.function(), None)
        except Exception as error:
            self.finished.emit(None, error)


class EvaluationWindow(QMainWindow):
    """批次准备与结果浏览；运行器待已确认的工作流和检查点接入。"""

    def __init__(self, data_root: Path):
        super().__init__()
        self.data_root = Path(data_root)
        self.root = None
        self.thread = None
        self.task = None
        self._after_work = None
        self.setWindowTitle("镜牢运行中修复评测")
        self.resize(1180, 740)
        body = QWidget()
        self.setCentralWidget(body)
        layout = QVBoxLayout(body)
        head = QHBoxLayout()
        layout.addLayout(head)
        head.addWidget(QLabel("批次"))
        self.batch_select = QComboBox()
        self.batch_select.currentTextChanged.connect(self._select_batch)
        head.addWidget(self.batch_select, 1)
        self.import_button = QPushButton("导入案例清单")
        self.import_button.clicked.connect(self._import_plan)
        head.addWidget(self.import_button)
        self.snapshot_button = QPushButton("备份当前资源")
        self.snapshot_button.clicked.connect(self._capture)
        head.addWidget(self.snapshot_button)
        self.compare_button = QPushButton("比较环境")
        self.compare_button.clicked.connect(self._compare)
        head.addWidget(self.compare_button)
        self.restore_button = QPushButton("从快照恢复")
        self.restore_button.clicked.connect(self._restore)
        head.addWidget(self.restore_button)
        self.export_button = QPushButton("导出报告 CSV")
        self.export_button.clicked.connect(self._export)
        head.addWidget(self.export_button)
        self.screenshots_button = QPushButton("查看截图序列")
        self.screenshots_button.clicked.connect(self._show_screenshots)
        head.addWidget(self.screenshots_button)
        self.status = QLabel("选择或导入一个批次。")
        layout.addWidget(self.status)
        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels(("故障", "条件", "结论", "请求", "Token（覆盖）",
                                              "修复耗时", "变量实际使用", "截图 Run", "尝试"))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.itemSelectionChanged.connect(self._show_detail)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 3)
        layout.addWidget(QLabel("选中单元的 Run、Manifest 与历史尝试"))
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        layout.addWidget(self.detail, 2)
        self._reload_batches()

    def _reload_batches(self, selected=None):
        home = self.data_root / "work" / "runtime-repair-evaluation"
        names = sorted(path.name for path in home.iterdir() if path.is_dir() and (path / "plan.json").is_file()) if home.exists() else []
        self.batch_select.blockSignals(True)
        self.batch_select.clear()
        self.batch_select.addItems(names)
        if selected in names:
            self.batch_select.setCurrentText(selected)
        self.batch_select.blockSignals(False)
        self._select_batch(self.batch_select.currentText())

    def _select_batch(self, name):
        self.root = batch_root(self.data_root, name) if name else None
        self._refresh()

    def _refresh(self):
        self.table.setRowCount(0)
        self.detail.clear()
        if self.root is None:
            return
        try:
            rows = report_rows(self.root)
            plan = load_plan(self.root)
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
            self.status.setText(f"批次读取失败：{error}")
            return
        completed = sum(row["attempt"] != "" for row in rows)
        self.status.setText(f"{self.root.name} · 已记录 {completed}/{len(rows)} 单元 · {len(plan['cases'])} 个故障")
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = (
                row["case_id"], CONDITION_LABELS[row["condition"]],
                row["outcome"], str(row["requests"]),
                f"{row['reported_tokens']} ({row['requests_with_token_usage']}/{row['requests']})" if row["requests"] != "" else "",
                str(row["repair_seconds"]),
                f"工作流 {row['workflow_skill_reads']} · 游戏 {row['game_skill_reads']} · 知识库 {row['knowledge_queries']}" if row["attempt"] != "" else "",
                f"{row['repair_run_id']} / {row['verify_run_id']}" if row["repair_run_id"] != "" else "",
                str(row["attempt"]),
            )
            for column, value in enumerate(values):
                self.table.setItem(index, column, QTableWidgetItem(value))
        self.table.resizeColumnsToContents()

    def _show_detail(self):
        if self.root is None or not self.table.selectedItems():
            return
        item = self.table.selectedItems()[0]
        index = item.row()
        row = report_rows(self.root)[index]
        attempts = load_attempts(self.root).get(f"{row['case_id']}:{row['condition']}", [])
        detail = {
            "故障": row["case_id"], "条件": CONDITION_LABELS[row["condition"]],
            "修复 Run": row["repair_run_id"], "独立 Run": row["verify_run_id"],
            "原 Manifest": row["original_manifest_id"], "最终 Manifest": row["final_manifest_id"],
            "尝试历史": attempts,
        }
        self.detail.setPlainText(json.dumps(detail, ensure_ascii=False, indent=2))

    def _show_screenshots(self):
        if self.root is None or not self.table.selectedItems():
            return
        row = report_rows(self.root)[self.table.selectedItems()[0].row()]
        attempts = load_attempts(self.root).get(f"{row['case_id']}:{row['condition']}", [])
        runs = [(f"尝试 {number} · {phase} Run {run_id}", run_id)
                for number, attempt in reversed(list(enumerate(attempts, 1)))
                for phase, key in (("修复", "repair_run_id"), ("独立运行", "verify_run_id"))
                if type(run_id := attempt.get(key)) is int and run_id > 0]
        if not runs:
            QMessageBox.information(self, "没有截图", "选中单元还没有可查看的 Run ID。")
            return
        ScreenshotDialog(self.data_root, runs, self).exec()

    def _work(self, label, function, done):
        if self.thread is not None:
            return
        for control in (self.batch_select, self.import_button, self.snapshot_button, self.compare_button,
                        self.restore_button, self.export_button, self.screenshots_button):
            control.setEnabled(False)
        self.status.setText(label)
        self.thread = QThread(self)
        self.task = _Task(function)
        self._after_work = done
        self.task.moveToThread(self.thread)
        self.thread.started.connect(self.task.run)
        self.thread.finished.connect(self.task.deleteLater)
        self.task.finished.connect(self._finished)
        self.thread.start()

    @Slot(object, object)
    def _finished(self, value, error):
        """后台结果回到窗口线程后再更新界面。"""
        self.thread.quit()
        self.thread.wait()
        self.thread.deleteLater()
        self.thread = self.task = None
        for control in (self.batch_select, self.import_button, self.snapshot_button, self.compare_button,
                        self.restore_button, self.export_button, self.screenshots_button):
            control.setEnabled(True)
        callback, self._after_work = self._after_work, None
        if error is not None:
            QMessageBox.critical(self, "操作失败", str(error))
        else:
            callback(value)
        self._refresh()

    def _import_plan(self):
        filename, _ = QFileDialog.getOpenFileName(self, "选择案例清单", "", "JSON (*.json)")
        if not filename:
            return
        try:
            plan = json.loads(Path(filename).read_text(encoding="utf-8"))
            root = create_batch(self.data_root, plan["name"], plan["baseline_manifest_id"],
                                plan["recovery_manifest_id"], plan["cases"])
        except (OSError, ValueError, KeyError, TypeError) as error:
            QMessageBox.critical(self, "导入失败", str(error))
            return
        self._reload_batches(root.name)

    def _capture(self):
        if self.root is not None:
            self._work("正在备份 Assets、Skills 和外部知识库…",
                       lambda: capture_snapshot(self.root, self.data_root), lambda _: None)

    def _compare(self):
        if self.root is not None:
            def show(changes):
                message = "环境与快照一致。" if not any(changes.values()) else json.dumps(changes, ensure_ascii=False, indent=2)
                QMessageBox.information(self, "环境比较", message)
            self._work("正在比较环境与快照…", lambda: compare_environment(self.root, self.data_root), show)

    def _restore(self):
        if self.root is None:
            return
        answer = QMessageBox.warning(self, "确认恢复资源", "这会用快照覆盖当前 Assets、Skills 和外部知识库。\n"
                                     "不同的当前文件会归档在本批次中；正式 Manifest 和运行日志不变。继续吗？",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                     QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self._work("正在从快照恢复资源…", lambda: restore_snapshot(self.root, self.data_root, confirmed=True),
                       lambda archive: QMessageBox.information(self, "恢复完成", f"资源已恢复。差异归档：{archive or '无'}"))

    def _export(self):
        if self.root is None:
            return
        filename, _ = QFileDialog.getSaveFileName(self, "导出报告 CSV", f"{self.root.name}-results.csv", "CSV (*.csv)")
        if filename:
            try:
                export_csv(self.root, Path(filename))
            except (OSError, ValueError) as error:
                QMessageBox.critical(self, "导出失败", str(error))

    def closeEvent(self, event):
        if self.thread is not None:
            QMessageBox.information(self, "操作进行中", "资源操作完成后再关闭窗口。")
            event.ignore()
        else:
            super().closeEvent(event)
