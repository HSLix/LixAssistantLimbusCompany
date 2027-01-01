"""子会话登录设置，可在现有会话保持连接时独立打开。"""

from PySide6.QtCore import QSettings, Qt, QUrl, QObject, Signal, QThreadPool, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QFormLayout,
                               QHBoxLayout, QListWidget, QListWidgetItem, QMessageBox, QLabel, QLineEdit, QPushButton, QVBoxLayout)
from .child_login import startup_apps, vault, current_account


class TaskScan(QObject):
    """在后台发现登录任务，只向界面传递普通数据。"""
    done = Signal(dict, str)

    def run(self):
        from .child_tasks import discover
        try:
            entries = discover()
        except Exception as exc:
            self.done.emit({}, f"计划任务读取失败，请刷新重试。{exc}")
        else:
            self.done.emit(entries, "")


def auto_mute_enabled():
    """旧配置未指定时，默认静音子会话。"""
    return QSettings("LALC", "ChildDesktop").value("autoMute", True, type=bool)


def selection():
    prefs = QSettings("LALC", "ChildDesktop")
    return prefs.value("skip", [], type=list)


class SetupGuide(QDialog):
    """分步说明首次连接，只跳转系统设置，不代改选项或锁屏。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("子会话 · 首次设置")
        self.setFixedWidth(530)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        def section(title, body):
            heading = QLabel(title)
            heading.setProperty("heading", True)
            layout.addWidget(heading)
            text = QLabel(body)
            text.setWordWrap(True)
            layout.addWidget(text)

        section("1   开启远程桌面",
                "按 Win + I，进入「系统 → 远程桌面」，打开开关并确认。已开启可跳到下一步。"
                "请只在可信网络下启用。Windows 家庭版不支持作为远程桌面主机。")
        self.remote = QPushButton("打开远程桌面设置")
        self.remote.setAutoDefault(False)
        self.remote.clicked.connect(self.open_remote)
        layout.addWidget(self.remote, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addSpacing(4)
        section("2   锁屏后，用密码登录一次",
                "保持联网，按 Win + L 锁屏。回到登录界面，点「登录选项」，选择钥匙图标「密码」。"
                "输入微软账户密码解锁，让 Windows 验证这组登录信息。这次请勿使用 PIN、指纹或人脸。"
                "本地账户请用本机密码。")
        tip = QLabel("找不到「密码」？在「设置 → 账户 → 登录选项 → 其他设置」中，"
                     "检查是否只允许 Windows Hello 登录。")
        tip.setWordWrap(True)
        tip.setStyleSheet("background:#e4f2f3;color:#25565c;padding:10px;border-radius:6px")
        layout.addWidget(tip)
        layout.addSpacing(4)
        section("3   返回 LALC 连接",
                "核对自动填入的账号。若要记住密码，填入刚才解锁用的密码，点「保存」。"
                "再点「连接本机子会话」。看到子桌面就说明登录成功。")
        done = QPushButton("知道了")
        done.setDefault(True)
        done.clicked.connect(self.accept)
        layout.addWidget(done, 0, Qt.AlignmentFlag.AlignRight)

    def open_remote(self):
        if not QDesktopServices.openUrl(QUrl("ms-settings:remotedesktop")):
            QMessageBox.information(self, "请手动打开", "按 Win + I，选择「系统 → 远程桌面」。")


class LoginSettings(QDialog):
    """显式保存或移除凭据，密码框不回显已有密码。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("LALC · 子会话设置")
        self.setMinimumWidth(570)
        self.resize(640, min(740, self.screen().availableGeometry().height() - 70))
        self.setStyleSheet("""
            QDialog {background:#f8f9fa}
            QLabel,QCheckBox {color:#203438;font:14px 'Microsoft YaHei UI'}
            QLabel[heading="true"] {font:bold 18px 'Microsoft YaHei UI'}
            QLineEdit,QPushButton {padding:7px;border:1px solid #cddadb;border-radius:5px;
                background:white;color:#203438;font:14px 'Microsoft YaHei UI'}
            QPushButton:default {background:#007f89;color:white}
            QPushButton:disabled {color:#899797}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24,22,24,22)
        layout.setSpacing(12)

        def label(text, heading=False):
            item = QLabel(text)
            item.setWordWrap(True)
            item.setProperty("heading", heading)
            layout.addWidget(item)
            return item

        header = QHBoxLayout()
        title = QLabel("Windows 登录")
        title.setProperty("heading", True)
        header.addWidget(title, 1)
        self.guide = QPushButton("设置指引")
        self.guide.setAutoDefault(False)
        self.guide.setStyleSheet("QPushButton {color:#007782;background:transparent;border:none;padding:3px 5px}"
                                 "QPushButton:hover {background:#dfefef}")
        self.guide.clicked.connect(self.show_guide)
        header.addWidget(self.guide)
        layout.addLayout(header)
        label("密码可留空。填写后点「保存」，LALC 会将账号和密码存入 Windows 凭据管理器。")
        self.saved = vault("account") or ""
        form = QFormLayout()
        self.default = current_account()
        self.user = QLineEdit(self.saved or QSettings("LALC", "ChildDesktop").value("account", "") or self.default)
        self.reset = QPushButton("使用当前账号")
        self.reset.setAutoDefault(False)
        self.reset.clicked.connect(lambda: self.user.setText(self.default))
        account = QHBoxLayout()
        account.addWidget(self.user, 1)
        account.addWidget(self.reset)
        self.user.setPlaceholderText("本机账号、域名\\账号或 MicrosoftAccount\\邮箱")
        self.secret = QLineEdit()
        self.secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.secret.setPlaceholderText("已保存，留空不修改" if self.saved else "Windows 密码，不是 PIN")
        form.addRow("账号", account)
        password = QHBoxLayout()
        password.addWidget(self.secret, 1)
        self.forget = QPushButton("忘记登录凭证")
        self.forget.setAutoDefault(False)
        self.forget.setToolTip("立即清除 LALC 保存的密码，保留账号。不会修改 Windows 密码。")
        self.forget.setVisible(bool(self.saved))
        self.forget.clicked.connect(self.forget_password)
        password.addWidget(self.forget)
        form.addRow("密码", password)
        layout.addLayout(form)
        self.auto_mute = QCheckBox("自动静音")
        self.auto_mute.setChecked(auto_mute_enabled())
        self.auto_mute.setToolTip("下次连接时静音子会话，不影响主桌面声音。")
        layout.addWidget(self.auto_mute)
        layout.addSpacing(6)
        label("登录时跳过启动", True)
        label("新建子会话时尝试停用勾选项 45 秒。权限不足的项会跳过，停用失败仍会连接。计划任务和所有用户项可能影响同期其他登录，不关闭已运行的程序。")
        tools = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索应用、来源或状态")
        self.search.textChanged.connect(self.filter_apps)
        tools.addWidget(self.search, 1)
        for title, action in (("刷新", self.reload_apps), ("Windows 启动设置", self.windows_settings)):
            button = QPushButton(title)
            button.setAutoDefault(False)
            button.clicked.connect(action)
            tools.addWidget(button)
        layout.addLayout(tools)
        self.listing = QListWidget()
        self.listing.setMinimumHeight(120)
        self.listing.setStyleSheet("QListWidget {background:white;color:#203438;border:1px solid #cddadb;"
                                   "border-radius:6px;font:14px 'Microsoft YaHei UI'}"
                                   "QListWidget::item {padding:6px} QListWidget::item:selected {background:#def1f2;color:#203438}")
        layout.addWidget(self.listing, 1)
        self.summary = label("")
        self.selected = set(selection())
        self.apps = {}
        self.scan = None
        self.scan_status = ""
        self.reload_apps()
        self.listing.itemChanged.connect(self.changed)
        self.error = label("")
        self.error.setStyleSheet("color:#a43429")
        buttons = QDialogButtonBox()
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.addButton("保存", QDialogButtonBox.ButtonRole.AcceptRole).setDefault(True)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.finished.connect(lambda _: self.secret.clear())

    def forget_password(self):
        """先保留原账号，再移除密码，不提交其他待编辑选项。"""
        if not self.saved:
            return
        try:
            prefs = QSettings("LALC", "ChildDesktop")
            prefs.setValue("account", self.saved)
            prefs.sync()
            if prefs.status() != QSettings.Status.NoError:
                raise OSError("无法保留账号，未清除登录凭证。")
            vault("forget")
        except OSError as exc:
            self.error.setText(str(exc))
            return
        self.saved = ""
        self.secret.clear()
        self.secret.setPlaceholderText("已忘记密码，账号已保留")
        self.forget.hide()
        self.error.clear()

    def show_guide(self):
        guide = SetupGuide(self)
        guide.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        guide.open()

    def windows_settings(self):
        QDesktopServices.openUrl(QUrl("ms-settings:startupapps"))

    def reload_apps(self):
        """重新发现启动项，保留本次尚未保存的选择。"""
        self.entries = startup_apps()
        if self.scan is None:
            self.scan_status = "正在读取计划任务…"
            self.scan = TaskScan()
            self.scan.done.connect(self.tasks_loaded)
            QThreadPool.globalInstance().start(self.scan.run)
        self.render_apps()

    @Slot(dict, str)
    def tasks_loaded(self, entries, status):
        self.scan = None
        self.scan_status = status
        self.entries.update(entries)
        self.render_apps()

    def render_apps(self):
        self.listing.blockSignals(True)
        self.listing.clear()
        self.apps.clear()
        for item in sorted(self.entries.values(), key=lambda a: (a.status != "已启用", a.scope != "user", a.name.casefold())):
            if item.scope == "user" and item.kind == "Run" and item.name in self.selected:
                self.selected.discard(item.name)
                self.selected.add(item.uid)
            name = "SyncTrayzor（Syncthing）" if item.name == "SyncTrayzor" else item.name
            hint = ""
            if item.status == "已启用":
                if item.writable is False:
                    hint = " · 权限不足，将跳过"
                elif item.writable is None:
                    hint = " · 权限未确认，可能无法停用"
            row = QListWidgetItem(f"{name}    ·    {item.source}    ·    {item.status}{hint}")
            row.setData(Qt.ItemDataRole.UserRole, item.uid)
            row.setToolTip(row.text())
            row.setCheckState(Qt.CheckState.Checked if item.uid in self.selected else Qt.CheckState.Unchecked)
            if item.status != "已启用":
                row.setFlags(Qt.ItemFlag.NoItemFlags)
            self.apps[item.uid] = row
            self.listing.addItem(row)
        self.listing.blockSignals(False)
        self.filter_apps()

    def changed(self, row):
        uid = row.data(Qt.ItemDataRole.UserRole)
        if row.checkState() == Qt.CheckState.Checked:
            self.selected.add(uid)
        else:
            self.selected.discard(uid)
        self.filter_apps()

    def filter_apps(self):
        query = self.search.text().strip().casefold()
        for row in self.apps.values():
            row.setHidden(query not in row.text().casefold())
        count = sum(not row.isHidden() for row in self.apps.values())
        selected = len(self.selected.intersection(self.apps))
        self.summary.setText(f"显示 {count} / {len(self.apps)} 项    ·    已选择 {selected} 项    {self.scan_status}")

    def save(self):
        try:
            machine = [a.name for a in self.entries.values()
                       if a.scope == "machine" and a.writable is not False and a.uid in self.selected and a.status == "已启用"]
            if machine and QMessageBox.question(self, "确认所有用户启动项",
                    "以下项目会在新建子会话的 45 秒内影响所有用户登录，是否保存？\n" + "、".join(machine),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            user = self.user.text().strip() or self.default
            if self.secret.text():
                vault("save", user, self.secret.text())
                self.saved = user
                self.forget.show()
            elif self.saved and user != self.saved:
                raise ValueError("更换账号时请填写密码。")
            prefs = QSettings("LALC", "ChildDesktop")
            if user == self.default:
                prefs.remove("account")
            else:
                prefs.setValue("account", user)
            prefs.setValue("skip", sorted(self.selected))
            prefs.setValue("autoMute", self.auto_mute.isChecked())
            prefs.sync()
            if prefs.status() != QSettings.Status.NoError:
                raise OSError("子会话设置保存失败。")
            self.accept()
        except (ValueError, OSError) as exc:
            self.error.setText(str(exc))


if __name__ == "__main__":
    app = QApplication([])
    LoginSettings().exec()
