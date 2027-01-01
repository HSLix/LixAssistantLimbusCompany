"""普通用户一键导出，开发调试子窗口查看每日文本和独立的导入副本。"""

from pathlib import Path
import uuid

from PySide6.QtCore import QStandardPaths, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QMessageBox, QVBoxLayout, QWidget
from qfluentwidgets import ComboBox, PlainTextEdit, PushButton, CaptionLabel

from .diagnostic_bundle import ScreenshotLimitError, daily_files, disk_full, export_bundle
from .page_packages import real_directory
from .run_editor import label


def download_folder():
    """让系统解析重定向后的下载目录。"""
    path = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
    return Path(path) if path else Path.home() / "Downloads"


def export_for_user(window):
    """默认直接写入下载目录，容量不足时在新目录重新暂存整个包。"""
    from .sharing_gui import sharing_task
    folder = download_folder()
    limited = window.limit_logs.isChecked()
    title = label("导出日志", "Export logs")
    while True:
        try:
            result = sharing_task(window, lambda: export_bundle(window.service.data_root, folder, limited=limited),
                                  title=title)
        except InterruptedError:
            return
        except OSError as error:
            if not disk_full(error):
                raise
            selected = QFileDialog.getExistingDirectory(
                window, label("磁盘空间不足，请选择其他保存位置", "Not enough disk space. Choose another folder."))
            if not selected:
                return
            folder = Path(selected)
            continue
        except ScreenshotLimitError:
            QMessageBox.warning(window, title, label(
                "最近的截图和日志无法同时放入 20 MB。请取消勾选「小于 20 MB」后重试。",
                "The latest screenshot and logs do not fit together. Uncheck Under 20 MB and retry."))
            return
        except ValueError as error:
            if str(error) == "No logs to export":
                QMessageBox.information(window, title, label("暂无可导出的本地日志。", "No local logs to export."))
                return
            raise
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(result.parent))):
            QMessageBox.information(window, title, label("日志已保存到", "Logs saved to") + "\n" + str(result))
        return


class DailyViewer(QWidget):
    """使用纯文本分页查看应用日志，导入数据不与本机日志混放。"""

    BLOCK = 256 * 1024

    def __init__(self, window):
        super().__init__()
        self.owner = window
        self.root = window.service.data_root
        self.files = []
        layout = QVBoxLayout(self)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.choice = ComboBox()
        self.choice.currentIndexChanged.connect(lambda *_: window._interact(self.display))
        actions.addWidget(self.choice, 1)
        for title, callback in ((label("刷新", "Refresh"), self.refresh),
                                (label("打开目录", "Open folder"), self.folder),
                                (label("删除导入副本", "Delete imported copy"), self.remove)):
            button = PushButton(title)
            button.clicked.connect(lambda _, fn=callback: window._interact(fn))
            actions.addWidget(button)
            self.delete = button
        self.text = PlainTextEdit()
        self.text.setReadOnly(True)
        layout.addWidget(self.text, 1)
        footer = QHBoxLayout()
        layout.addLayout(footer)
        self.older = PushButton(label("上一段", "Previous"))
        self.newer = PushButton(label("下一段", "Next"))
        self.older.clicked.connect(lambda: self.owner._interact(lambda: self.display(self.start)))
        self.newer.clicked.connect(lambda: self.owner._interact(lambda: self.display(self.end + self.BLOCK)))
        self.position = CaptionLabel()
        footer.addWidget(self.older)
        footer.addWidget(self.position, 1)
        footer.addWidget(self.newer)
        self.start = self.end = 0

    def showEvent(self, event):
        super().showEvent(event)
        self.owner._interact(self.refresh)

    def refresh(self):
        files = [(p, False) for p in daily_files(self.root / "logs")]
        base = real_directory(self.root / "imported-daily-logs")
        if base.exists():
            for folder in base.iterdir():
                try:
                    if str(uuid.UUID(folder.name)) == folder.name:
                        files.extend((p, True) for p in daily_files(folder))
                except (OSError, ValueError):
                    continue
        self.files = files
        self.choice.blockSignals(True)
        try:
            self.choice.clear()
            for path, imported in files:
                prefix = label("导入", "Imported") + " " + path.parent.name[:8] if imported else label("本机", "Local")
                self.choice.addItem(prefix + " · " + path.name)
            self.choice.setCurrentIndex(0 if files else -1)
        finally:
            self.choice.blockSignals(False)
        self.display()

    def selected(self):
        index = self.choice.currentIndex()
        if 0 <= index < len(self.files):
            path, imported = self.files[index]
            if path in daily_files(path.parent):
                return path, imported
        return None, False

    def display(self, end=None):
        self.text.clear()
        self.older.setEnabled(False)
        self.newer.setEnabled(False)
        self.delete.setEnabled(False)
        self.position.setText(label("暂无应用日志", "No application logs"))
        path, imported = self.selected()
        if path is None:
            return
        size = path.stat().st_size
        self.end = min(size, end) if end is not None else size
        self.start = max(0, self.end - self.BLOCK)
        with path.open("rb") as source:
            source.seek(self.start)
            self.text.setPlainText(source.read(self.end - self.start).decode("utf-8", errors="replace"))
        self.delete.setEnabled(imported)
        self.older.setEnabled(self.start > 0)
        self.newer.setEnabled(self.end < size)
        self.position.setText(f"{self.start:,} – {self.end:,} / {size:,} B")
        if end is None:
            self.text.verticalScrollBar().setValue(self.text.verticalScrollBar().maximum())

    def folder(self):
        path, _ = self.selected()
        self.owner.open_directory(path.parent if path else self.root / "logs")

    def remove(self):
        path, imported = self.selected()
        if imported and QMessageBox.question(self, self.delete.text(), path.name + "？",
                                             QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                             QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            path.unlink()
            self.refresh()
