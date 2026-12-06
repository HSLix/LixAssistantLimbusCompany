"""按 Trace 序号分页浏览 Run 的截图缩略图。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QListView, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QVBoxLayout,
)

from lalc.file_content import FileContent, image_preview

from .screenshots import screenshot_sequence


PAGE_SIZE = 24


class ScreenshotDialog(QDialog):
    """只查看本地证据；小图按首次引用的事件序号排列。"""

    def __init__(self, data_root: Path, runs: list[tuple[str, int]], parent=None):
        super().__init__(parent)
        self.data_root = Path(data_root)
        self.runs = runs
        self.entries = []
        self.page = 0
        self.setWindowTitle("Run 截图序列")
        self.resize(1080, 760)
        layout = QVBoxLayout(self)
        head = QHBoxLayout()
        layout.addLayout(head)
        head.addWidget(QLabel("运行"))
        self.run_select = QComboBox()
        self.run_select.addItems(label for label, _ in runs)
        self.run_select.currentIndexChanged.connect(self._load_run)
        head.addWidget(self.run_select, 1)
        self.previous = QPushButton("上一页")
        self.previous.clicked.connect(lambda: self._set_page(self.page - 1))
        head.addWidget(self.previous)
        self.page_label = QLabel()
        head.addWidget(self.page_label)
        self.next = QPushButton("下一页")
        self.next.clicked.connect(lambda: self._set_page(self.page + 1))
        head.addWidget(self.next)
        self.list = QListWidget()
        self.list.setViewMode(QListView.ViewMode.IconMode)
        self.list.setFlow(QListView.Flow.LeftToRight)
        self.list.setWrapping(True)
        self.list.setResizeMode(QListView.ResizeMode.Adjust)
        self.list.setIconSize(QSize(150, 95))
        self.list.setGridSize(QSize(174, 138))
        self.list.currentItemChanged.connect(self._show_image)
        layout.addWidget(self.list, 3)
        self.image = QLabel("选择一张截图。")
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumHeight(310)
        layout.addWidget(self.image, 2)
        self.caption = QLabel()
        self.caption.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.caption)
        self._load_run(0)

    def _load_run(self, index):
        if not 0 <= index < len(self.runs):
            return
        try:
            self.entries = screenshot_sequence(self.data_root, self.runs[index][1])
        except (OSError, ValueError) as error:
            self.entries = []
            QMessageBox.warning(self, "截图不可用", str(error))
        self._set_page(0)

    def _set_page(self, page):
        pages = max(1, (len(self.entries) + PAGE_SIZE - 1) // PAGE_SIZE)
        self.page = max(0, min(page, pages - 1))
        self.page_label.setText(f"{self.page + 1} / {pages} · 共 {len(self.entries)} 张")
        self.previous.setEnabled(self.page > 0)
        self.next.setEnabled(self.page + 1 < pages)
        self.list.clear()
        self.image.setText("选择一张截图。" if self.entries else "该 Run 没有可用的本地截图。")
        self.caption.clear()
        for entry in self.entries[self.page * PAGE_SIZE:(self.page + 1) * PAGE_SIZE]:
            try:
                picture = QPixmap()
                picture.loadFromData(image_preview(FileContent.from_path(entry["path"]), size=(150, 95)))
            except (OSError, ValueError) as error:
                picture = QPixmap()
                label = f"#{entry['sequence']} · 无法预览"
            else:
                label = f"#{entry['sequence']} · {entry['step'] or entry['logical_name']}"
            item = QListWidgetItem(QIcon(picture), label)
            item.setData(Qt.ItemDataRole.UserRole, entry)
            item.setToolTip(f"事件 #{entry['sequence']} · {entry['step']} · {entry['logical_name']} · {entry['evidence_id']}")
            self.list.addItem(item)

    def _show_image(self, current, _previous):
        if current is None:
            return
        entry = current.data(Qt.ItemDataRole.UserRole)
        try:
            picture = QPixmap()
            picture.loadFromData(image_preview(FileContent.from_path(entry["path"]), size=(980, 460)))
            if picture.isNull():
                raise ValueError("图片格式不可预览。")
        except (OSError, ValueError) as error:
            self.image.setText(f"无法预览：{error}")
        else:
            self.image.setPixmap(picture)
        self.caption.setText(f"事件 #{entry['sequence']} · {entry['step']} · {entry['logical_name']} · {entry['evidence_id']} · {entry['path']}")
