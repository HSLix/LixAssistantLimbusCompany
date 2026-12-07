"""独立评测窗口：准备批次、运行评测并浏览留存结果。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
    QPlainTextEdit, QPushButton, QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from lalc.manifest import ManifestManager

from .batch import CONDITION_LABELS, batch_root, create_batch, export_csv, load_attempts, load_plan, report_rows
from .evidence import export_evidence
from .runner import RETRYABLE, EvaluationRunner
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


class _ManifestComboBox(QComboBox):
    """长摘要只缩短显示文字；完整内容保留在提示和版本数据中。"""

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = max(1, self.width() - 40)
        for index in range(self.count()):
            full = self.itemData(index, Qt.ItemDataRole.ToolTipRole)
            if full:
                self.setItemText(index, self.fontMetrics().elidedText(full, Qt.TextElideMode.ElideRight, width))

    def showPopup(self):
        super().showPopup()
        self.view().window().setFixedWidth(self.width())


class _NewBatchDialog(QDialog):
    """从已发布版本选择基线和故障；只读取版本摘要，不改变 Default。"""

    def __init__(self, data_root: Path, parent=None):
        super().__init__(parent)
        self.data_root = Path(data_root)
        self.setWindowTitle("新建评测批次")
        self.resize(720, 580)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self.name = QLineEdit()
        self.name.setPlaceholderText("例如 mirror-20261207")
        form.addRow("批次名称", self.name)
        self.baseline = _ManifestComboBox()
        self.recovery = _ManifestComboBox()
        for combo in (self.baseline, self.recovery):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(24)
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            combo.view().setTextElideMode(Qt.TextElideMode.ElideRight)
        form.addRow("正常基线", self.baseline)
        form.addRow("恢复版本", self.recovery)
        layout.addWidget(QLabel("勾选故障版本。发布摘要须含 C01 这样的案例编号；重复编号只能选一个版本。"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索摘要或 UUID")
        layout.addWidget(self.search)
        self.cases = QListWidget()
        self.cases.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.cases.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.cases, 1)
        self.manifest_details = QPlainTextEdit()
        self.manifest_details.setReadOnly(True)
        self.manifest_details.setFixedHeight(70)
        layout.addWidget(self.manifest_details)
        self.search.textChanged.connect(self._filter)
        versions = ManifestManager(data_root).list_manifests()
        for version in versions:
            manifest_id = version["manifest_id"]
            summary = version["AdditionalMessage"].strip()
            label = f"{summary or '无摘要'} · {manifest_id}"
            for combo in (self.baseline, self.recovery):
                combo.addItem(label, manifest_id)
                combo.setItemData(combo.count() - 1, label, Qt.ItemDataRole.ToolTipRole)
            item = QListWidgetItem(label)
            item.setToolTip(label)
            item.setData(Qt.ItemDataRole.UserRole, (manifest_id, summary))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            self.cases.addItem(item)
        for combo in (self.baseline, self.recovery):
            combo.currentIndexChanged.connect(lambda _, selected=combo: self._show_combo_details(selected))
            combo.setToolTip(combo.currentData(Qt.ItemDataRole.ToolTipRole) or "")
        self.recovery.setPlaceholderText("请选择专用恢复版本")
        self.recovery.setCurrentIndex(-1)
        self.cases.currentItemChanged.connect(
            lambda item, _: self.manifest_details.setPlainText(item.toolTip() if item else ""))
        self.manifest_details.setPlainText(self.baseline.currentData(Qt.ItemDataRole.ToolTipRole) or "")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        if not versions:
            buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
            layout.addWidget(QLabel("当前数据目录没有可选的已发布 Manifest。"))

    def _show_combo_details(self, combo: QComboBox):
        label = combo.currentData(Qt.ItemDataRole.ToolTipRole) or ""
        combo.setToolTip(label)
        self.manifest_details.setPlainText(label)

    def _filter(self, query: str):
        for index in range(self.cases.count()):
            item = self.cases.item(index)
            item.setHidden(query.casefold() not in item.text().casefold())

    def _accept(self):
        try:
            root = batch_root(self.data_root, self.name.text().strip())
        except ValueError as error:
            QMessageBox.warning(self, "批次名称无效", str(error))
            return
        if root.exists():
            QMessageBox.warning(self, "批次已存在", "请换一个批次名称。")
            return
        if self.recovery.currentData() is None:
            QMessageBox.warning(self, "未选恢复版本", "请选择负责返回游戏主菜单的已发布版本。")
            return
        selected = [self.cases.item(index).data(Qt.ItemDataRole.UserRole)
                    for index in range(self.cases.count())
                    if self.cases.item(index).checkState() == Qt.CheckState.Checked]
        cases = []
        for manifest_id, summary in selected:
            match = re.search(r"(?<![A-Za-z0-9])C\d{2}(?![A-Za-z0-9])", summary, re.IGNORECASE)
            if match is None:
                QMessageBox.warning(self, "案例编号缺失", f"摘要中找不到 C01 形式的编号：\n{manifest_id}")
                return
            cases.append({"id": match.group().upper(), "manifest_id": manifest_id, "fault": summary})
        if len({case["id"] for case in cases}) != len(cases):
            QMessageBox.warning(self, "案例编号重复", "同一编号选了多个版本，请只保留已验证的版本。")
            return
        if not cases:
            QMessageBox.warning(self, "未选故障", "至少勾选一个故障版本。")
            return
        self.selected_cases = sorted(cases, key=lambda case: case["id"])
        self.accept()


class EvaluationWindow(QMainWindow):
    """评测和快照工作由同一个后台任务入口调度。"""

    progress = Signal(str)

    def __init__(self, data_root: Path):
        super().__init__()
        self.data_root = Path(data_root)
        self.root = None
        self.thread = None
        self.task = None
        self._after_work = None
        self.runner = None
        self.setWindowTitle("镜牢运行中修复评测")
        self.resize(1180, 740)
        body = QWidget()
        self.setCentralWidget(body)
        layout = QVBoxLayout(body)
        head = QHBoxLayout()
        layout.addLayout(head)
        run_controls = QHBoxLayout()
        layout.addLayout(run_controls)
        self.start_button = QPushButton("开始 / 继续")
        self.start_button.clicked.connect(lambda: self._start())
        run_controls.addWidget(self.start_button)
        self.rerun_button = QPushButton("重跑选中单元")
        self.rerun_button.clicked.connect(self._rerun)
        run_controls.addWidget(self.rerun_button)
        self.stop_button = QPushButton("停止评测")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self._stop)
        run_controls.addWidget(self.stop_button)
        run_controls.addStretch()
        head.addWidget(QLabel("批次"))
        self.batch_select = QComboBox()
        self.batch_select.currentTextChanged.connect(self._select_batch)
        head.addWidget(self.batch_select, 1)
        self.new_button = QPushButton("新建批次")
        self.new_button.clicked.connect(self._new_batch)
        head.addWidget(self.new_button)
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
        self.evidence_button = QPushButton("导出批次证据")
        self.evidence_button.clicked.connect(self._export_evidence)
        head.addWidget(self.evidence_button)
        self.screenshots_button = QPushButton("查看截图序列")
        self.screenshots_button.clicked.connect(self._show_screenshots)
        head.addWidget(self.screenshots_button)
        self.status = QLabel("选择或新建一个批次。")
        self.progress.connect(self.status.setText)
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
        completed = sum(row["outcome"] not in RETRYABLE for row in rows)
        self.status.setText(f"{self.root.name} · 已完成 {completed}/{len(rows)} 单元 · {len(plan['cases'])} 个故障")
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = (
                row["case_id"], CONDITION_LABELS[row["condition"]],
                {"pending": "待运行", "running": "进行中", "interrupted": "已中断",
                 "repair_failed": "修复未完成", "repair_not_triggered": "未触发修复",
                 "independent_completed": "独立重跑完成", "independent_failed": "独立重跑失败",
                 "environment_failed": "环境故障", "recovery_failed": "复位失败"}.get(row["outcome"], row["outcome"]),
                str(row["requests"]),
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
                for phase, key in (("修复", "repair_run_id"), ("独立运行", "verify_run_id"),
                                   ("开跑复位", "recovery_before_run_id"), ("重跑前复位", "recovery_before_verify_run_id"),
                                   ("结束复位", "recovery_after_run_id"))
                if type(run_id := attempt.get(key)) is int and run_id > 0]
        if not runs:
            QMessageBox.information(self, "没有截图", "选中单元还没有可查看的 Run ID。")
            return
        ScreenshotDialog(self.data_root, runs, self).exec()

    def _work(self, label, function, done):
        if self.thread is not None:
            return
        for control in (self.batch_select, self.new_button, self.snapshot_button, self.compare_button,
                        self.restore_button, self.export_button, self.evidence_button, self.screenshots_button, self.start_button,
                        self.rerun_button):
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
        self.runner = None
        self.stop_button.setEnabled(False)
        for control in (self.batch_select, self.new_button, self.snapshot_button, self.compare_button,
                        self.restore_button, self.export_button, self.evidence_button, self.screenshots_button, self.start_button,
                        self.rerun_button):
            control.setEnabled(True)
        callback, self._after_work = self._after_work, None
        self._refresh()
        if error is not None:
            QMessageBox.critical(self, "操作失败", str(error))
        else:
            callback(value)

    def _new_batch(self):
        dialog = _NewBatchDialog(self.data_root, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            baseline_id = dialog.baseline.currentData()
            recovery_id = dialog.recovery.currentData()
            root = create_batch(self.data_root, dialog.name.text().strip(), baseline_id,
                                recovery_id, dialog.selected_cases)
        except (OSError, ValueError, KeyError, TypeError, FileExistsError) as error:
            QMessageBox.critical(self, "新建失败", str(error))
            return
        self._reload_batches(root.name)

    def _capture(self):
        if self.root is not None:
            def done(index):
                if index.get("excluded_links"):
                    QMessageBox.information(self, "备份完成", f"已跳过 {len(index['excluded_links'])} 个知识库链接。"
                                            "链接目标未复制；恢复资源时，这些当前链接会保存在差异归档中。")
            self._work("正在备份 Assets、Skills 和外部知识库…",
                       lambda: capture_snapshot(self.root, self.data_root), done)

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

    def _start(self, selected=None):
        if self.root is None or self.thread is not None:
            return
        if not (self.root / "snapshot" / "index.json").is_file():
            QMessageBox.information(self, "缺少资源快照", "开始评测前，请为本批次备份当前资源。")
            return
        self.runner = EvaluationRunner(self.root, self.data_root, self.progress.emit)
        self.stop_button.setEnabled(True)
        self._work("正在准备评测…", lambda: self.runner.run(selected), self.status.setText)

    def _export_evidence(self):
        if self.root is None:
            return
        filename, _ = QFileDialog.getSaveFileName(self, "导出批次证据", f"{self.root.name}-evidence.zip", "ZIP (*.zip)")
        if filename:
            self._work("正在整理批次的版本、运行记录和截图…",
                       lambda: export_evidence(self.root, self.data_root, filename),
                       lambda path: self.status.setText(f"批次证据已保存：{path}"))

    def _rerun(self):
        if self.root is not None and self.table.selectedItems():
            row = report_rows(self.root)[self.table.selectedItems()[0].row()]
            self._start((row["case_id"], row["condition"]))

    def _stop(self):
        if self.runner is not None:
            self.stop_button.setEnabled(False)
            self.status.setText("正在停止评测并保存当前记录…")
            try:
                self.runner.stop()
            except (OSError, RuntimeError) as error:
                QMessageBox.critical(self, "停止记录失败", str(error))

    def closeEvent(self, event):
        if self.thread is not None:
            message = "请先停止评测，等当前 Run 结束后再关闭窗口。" if self.runner else "资源操作完成后再关闭窗口。"
            QMessageBox.information(self, "操作进行中", message)
            event.ignore()
        else:
            super().closeEvent(event)
