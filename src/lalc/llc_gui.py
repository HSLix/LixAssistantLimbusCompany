"""运行页的游戏语言选择和通用设置中的零协管理。"""

import logging
import os
from pathlib import Path
from queue import SimpleQueue
import sys
from threading import Thread

from PySide6.QtCore import QFileInfo, QObject, QProcess, QSettings, QTimer
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel
from qfluentwidgets import CheckBox, PushButton, RoundMenu, Action

from . import llc_update as updates
from .child_agent import process_sessions
from .focused import WindowError
from .game_language import check_target
from .game_version import installation, load_steam_root, observe_game_version
from .run_editor import label

EXE = "LLC_MOD_Toolbox.exe"


def find_toolbox(saved):
    paths = [Path(saved)]
    for key in ("APPDATA", "PROGRAMDATA"):
        if key in os.environ:
            programs = Path(os.environ[key]) / "Microsoft/Windows/Start Menu/Programs"
            for folder in (programs / updates.TOOL, programs):
                link = folder / (updates.TOOL + ".lnk")
                if link.is_file():
                    paths.append(Path(QFileInfo(str(link)).symLinkTarget()))
    for key in ("ProgramFiles", "LOCALAPPDATA", "ProgramFiles(x86)"):
        if key in os.environ:
            paths.append(Path(os.environ[key]) / updates.TOOL / EXE)
    return next((p for p in paths if p.is_absolute() and p.name.lower() == EXE.lower() and p.is_file()), None)


def check_updates(results, game, toolbox):
    for kind, path, check in (("pack", game, updates.update), ("tool", toolbox, updates.toolbox_update)):
        if path:
            try:
                results.put((kind, path, check(path)))
            except Exception as error:
                logging.getLogger(__name__).warning("零协更新检查失败 %s: %s", kind, error)
                results.put((kind, path, None))
    results.put(("done", None, None))


class LanguageControl(QObject):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner, self.editor = owner, owner.editor
        self.settings = QSettings("LALC", "LocalizeLimbusCompany")
        self.toolbox = find_toolbox(str(self.settings.value("toolbox", "")))
        self.choices = {"en": label("英语", "English"), "zh_CN": label("中文", "Chinese"),
                        "keep": label("当前", "Current")}
        self.target = self.settings.value("launch_language", "en")
        if self.target not in self.choices:
            self.target = "en"
        self.button = PushButton()
        self.button.clicked.connect(self.popup)
        self.editor.header.insertWidget(self.editor.header.indexOf(self.editor.start), self.button)
        self.warning = QLabel()
        self.warning.setWordWrap(True)
        self.warning.setStyleSheet("color:#834900;background:#fff4ce;border-radius:5px;padding:7px 12px")
        self.editor.layout().insertWidget(1, self.warning)
        self.game = self.restart_pid = None
        self.locked = self.checking = self.deferred = False
        self.results = SimpleQueue()
        self.pack_status = self.tool_status = ""
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1500)
        self.detect()
        if owner.coordinator.check_llc and self.settings.value("auto_check", True, type=bool):
            QTimer.singleShot(0, self, self.check)

    def detect(self):
        self.game = self.restart_pid = None
        try:
            root = self.owner.service.data_root
            if sys.platform == "win32" and self.owner.coordinator.check_llc and not load_steam_root(root):
                observe_game_version(root)
            steam = load_steam_root(root)
            if steam and sys.platform == "win32":
                _, game, _ = installation(steam)
                version = updates.installed(game)
                self.game = game
                self.pack_status = label("零协汉化", "LLC") + f" {version}"
        except (OSError, ValueError, TypeError, KeyError, WindowError):
            pass
        if not self.game:
            self.pack_status = label("未检测到零协汉化", "LLC not installed")
        self.tick()

    def add_settings(self, layout):
        self.path = QLabel()
        self.path.setWordWrap(True)
        layout.addWidget(self.path)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.auto = CheckBox(label("启动时更新已安装的汉化包并检查工具箱版本",
                                   "Update installed localization and check Toolbox on startup"))
        self.auto.setChecked(self.settings.value("auto_check", True, type=bool))
        self.auto.toggled.connect(self.toggle_auto)
        layout.addWidget(self.auto)
        row = QHBoxLayout()
        self.browse = PushButton(label("选择工具箱…", "Select Toolbox…"))
        self.browse.clicked.connect(lambda: self.owner._interact(self.choose_toolbox))
        self.open = PushButton(label("打开工具箱", "Open Toolbox"))
        self.open.clicked.connect(lambda: self.owner._interact(self.open_toolbox))
        self.retry = PushButton(label("检查更新", "Check for updates"))
        self.retry.clicked.connect(self.check)
        for control in (self.browse, self.open, self.retry):
            row.addWidget(control)
        layout.addLayout(row)
        self.render()

    def toggle_auto(self, value):
        self.settings.setValue("auto_check", value)
        if not value:
            self.deferred = False

    def choose_toolbox(self):
        selected, _ = QFileDialog.getOpenFileName(self.owner, label("选择工具箱", "Select Toolbox"),
                                                   str(Path.home()), f"LLC ({EXE})")
        if selected:
            self.set_toolbox(Path(selected))

    def set_toolbox(self, path):
        if not path.is_absolute() or not path.is_file() or path.name.lower() != EXE.lower():
            raise ValueError(f"请选择 {EXE}")
        self.settings.setValue("toolbox", str(path))
        self.toolbox = path
        self.tool_status = ""
        self.render()

    def open_toolbox(self):
        if not self.toolbox or not self.toolbox.is_file():
            self.choose_toolbox()
            return
        started, _ = QProcess.startDetached(str(self.toolbox), [], str(self.toolbox.parent))
        if not started:
            raise OSError(label("未能启动工具箱", "Could not start Toolbox"))

    def check(self):
        if self.checking:
            return
        self.deferred = False
        self.detect()
        if not (self.game or self.toolbox):
            return
        self.checking = True
        self.tool_status = ""
        self.render()
        Thread(target=check_updates, args=(self.results, self.game, self.toolbox),
               name="llc-update", daemon=False).start()

    def tick(self):
        while not self.results.empty():
            kind, path, value = self.results.get_nowait()
            if kind == "done":
                self.checking = False
            elif kind == "pack" and path == self.game:
                if value:
                    state, version = value
                    self.deferred = state == "deferred"
                    self.pack_status = {
                        "latest": label("零协汉化已是最新", "LLC up to date"),
                        "updated": label("零协汉化已更新", "LLC updated"),
                        "deferred": label("游戏或工具箱退出后更新", "Update after game and Toolbox exit"),
                    }[state] + f" · {version}"
                else:
                    self.pack_status = label("汉化更新失败，可重试", "LLC update failed. Retry")
            elif kind == "tool" and path == self.toolbox:
                self.tool_status = (label("工具箱检查失败", "Toolbox check failed") if value is None else
                                    label("工具箱有新版 ", "Toolbox update ") + value if value else "")
        if self.deferred and not self.checking and not self.locked:
            try:
                if not updates.busy():
                    self.deferred = False
                    self.check()
            except (OSError, WindowError):
                pass
        if not self.locked and self.game:
            try:
                self.restart_pid = self.inspect()
            except (ValueError, OSError, WindowError):
                self.restart_pid = None
        self.render()

    def inspect(self):
        if self.target == "keep" or not self.game:
            return None
        if not check_target(self.game, self.target):
            return None
        processes = process_sessions({"limbuscompany.exe"}, include_pid=True)
        if len(processes) > 1:
            raise WindowError("检测到多个游戏进程，请先关闭多余实例。")
        return next((pid for _, _, pid in processes), None)

    def request(self, scheduled):
        if not self.game or self.target == "keep":
            return None
        previous = self.restart_pid
        self.restart_pid = self.inspect()
        self.render()
        if self.restart_pid and previous != self.restart_pid and not scheduled:
            raise ValueError(label("游戏状态已变化，请确认重启提示后重新执行。",
                                   "Game state changed. Review the restart notice and try again."))
        return self.target, self.restart_pid

    def set_busy(self, value):
        if self.locked != value:
            self.locked = value
            self.render()

    def select(self, key):
        self.settings.setValue("launch_language", key)
        self.target = key
        self.tick()

    def manage(self):
        self.owner.switchTo(self.owner.general_settings)
        QTimer.singleShot(0, self, lambda: self.owner.general_settings.ensureWidgetVisible(self.path, 0, 20))

    def popup(self):
        menu = RoundMenu(parent=self.button)
        self.menu = menu
        for key, text in (("en", label("英语（推荐）", "English (recommended)")),
                          ("zh_CN", label("简体中文（零协会）", "Chinese (LLC)")),
                          ("keep", label("保持当前语言", "Keep current language"))):
            action = Action(("✓  " if self.target == key else "     ") + text, menu)
            action.triggered.connect(lambda _, k=key: self.select(k))
            menu.addAction(action)
        menu.addSeparator()
        settings = Action(self.summary() + label(" · 管理", " · Manage"), menu)
        settings.triggered.connect(self.manage)
        menu.addAction(settings)
        menu.closedSignal.connect(menu.deleteLater)
        menu.adjustSize()
        point = self.button.rect().bottomRight()
        point.setX(point.x() - menu.width())
        menu.exec(self.button.mapToGlobal(point))

    def summary(self):
        if self.checking:
            return label("正在检查零协更新…", "Checking for updates…")
        return "  ".join(filter(None, [self.pack_status, self.tool_status]))

    def render(self):
        self.button.setVisible(bool(self.game))
        self.button.setEnabled(not self.locked)
        indicator = "  •" if self.tool_status or self.deferred else ""
        self.button.setText(label("游戏语言 · ", "Game · ") + self.choices[self.target] + indicator + "  ▾")
        self.button.setToolTip(self.summary())
        restart = bool(self.game and self.restart_pid and not self.locked)
        self.warning.setVisible(restart)
        if restart:
            current = self.choices["zh_CN" if self.target == "en" else "en"]
            self.warning.setText(label("当前游戏为{0}，开始执行时将重启游戏并切换至{1}。",
                                       "Game is in {0}. Starting will restart it in {1}.").format(
                                           current, self.choices[self.target]))
        self.editor.start.setText(label("重启并执行", "Restart and run") if restart else
                                  label("运行任务", "Run task") if self.editor.single else label("开始执行", "Start"))
        if hasattr(self, "status"):
            self.auto.setEnabled(not self.checking)
            self.status.setText(self.summary())
            self.path.setText(str(self.toolbox) if self.toolbox else label("未找到工具箱（可选）", "Toolbox not found (optional)"))
            self.retry.setEnabled(not self.checking and not self.locked)
            self.open.setEnabled(bool(self.toolbox) and not self.locked and not self.checking)
            if hasattr(self.owner, "llc_toolbox"):
                self.owner.llc_toolbox.setEnabled(not self.locked and not self.checking)
            self.browse.setEnabled(not self.locked and not self.checking)
