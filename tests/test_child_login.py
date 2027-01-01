"""子会话凭据及启动保护。根目录执行 .venv/Scripts/python.exe -m pytest -q tests/test_child_login.py"""

from types import SimpleNamespace
import sys
import uuid

import pytest

from lalc import child_login as login


@pytest.mark.parametrize("failure, expected", [(PermissionError, False), (FileNotFoundError, None), (None, True)])
def test_startup_preflight(monkeypatch, failure, expected):
    """备份键也需检查，探测不创建键。"""
    from contextlib import nullcontext
    def open_key(root, path, reserved, access):
        if path == login.BACKUP and failure:
            raise failure
        return nullcontext()
    registry = SimpleNamespace(HKEY_LOCAL_MACHINE=1, KEY_READ=1, KEY_SET_VALUE=2,
                               KEY_CREATE_SUB_KEY=4, OpenKey=open_key)
    monkeypatch.setitem(sys.modules, "winreg", registry)
    assert login.startup_writable("machine", "Run") is expected


def test_optional_startup_failure_still_connects(monkeypatch):
    """批量保护意外失败不重试，不阻断 RDP。"""
    from unittest.mock import Mock
    from lalc import child_desktop, child_settings
    monkeypatch.setattr(login, "apply_login", Mock())
    monkeypatch.setattr(child_desktop, "child_id", lambda: None)
    monkeypatch.setattr(child_settings, "selection", lambda: ["machine:Run:Everything"])
    panel = Mock(socket=None, connect_deadline=0)
    panel.rdp.Connected = 0
    panel.guard.begin.side_effect = PermissionError()
    child_desktop.ChildDesktop.toggle(panel)
    panel.guard.begin.assert_called_once()
    panel.rdp.Connect.assert_called_once()
    assert "停用启动项失败" in panel.message.setText.call_args.args[0]


def test_only_localhost(monkeypatch):
    rdp = SimpleNamespace(Server="example.invalid", AdvancedSettings9=SimpleNamespace())
    monkeypatch.setattr(login, "vault", lambda cmd: ("example\\user", "fake"))
    with pytest.raises(ValueError):
        login.apply_login(rdp)
    assert not hasattr(rdp, "UserName")
    rdp.Server = "localhost"
    login.apply_login(rdp)
    assert (rdp.Domain, rdp.UserName) == ("example", "user")
    assert rdp.AdvancedSettings9.ClearTextPassword == "fake"


@pytest.mark.skipif(sys.platform != "win32", reason="WinCred")
def test_isolated_vault(monkeypatch):
    """只在唯一测试目标上写入合成数据，退出后清理。"""
    monkeypatch.setattr(login, "TARGET", "LALC/Test/" + uuid.uuid4().hex)
    assert login.vault("account") is None
    try:
        login.vault("save", "test", "测试-123")
        assert login.vault("account") == "test"
        assert login.vault("connect") == ("test", "测试-123")
        login.vault("save", "new", "第二次")
        assert login.vault("connect") == ("new", "第二次")
    finally:
        login.vault("forget")
    assert login.vault("account") is None


def test_startup_recovery(monkeypatch):
    """用内存注册表验证恢复、跳过未知项及保留并发修改。"""
    class Key(dict):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    enabled = b"\x02" + bytes(11)
    items = Key(SyncTrayzor=enabled, QQNT=b"disabled", unrelated=enabled)
    backup = Key()
    keys = {(0, login.APPROVAL): items, (0, login.BACKUP): backup}

    def read(key, name):
        if name not in key:
            raise FileNotFoundError
        return key[name], 3

    def open_key(root, path, *args):
        if (root, path) not in keys:
            raise FileNotFoundError
        return keys[root, path]

    registry = SimpleNamespace(HKEY_CURRENT_USER=0, HKEY_LOCAL_MACHINE=1, KEY_READ=1, KEY_SET_VALUE=2, REG_BINARY=3,
                               QueryInfoKey=lambda key: (0, len(key), 0),
                               EnumValue=lambda key, i: (*list(key.items())[i], 3),
                               CreateKeyEx=lambda root, path, *args: keys.setdefault((root, path), Key()),
                               OpenKey=open_key,
                               QueryValueEx=read, DeleteValue=lambda key, name: key.pop(name),
                               SetValueEx=lambda key, name, reserved, kind, value: key.update({name: value}))
    monkeypatch.setitem(sys.modules, "winreg", registry)
    rows = [login.StartupItem("user", "Run", n) for n in ("SyncTrayzor", "WallpaperEngine", "QQNT")]
    blocked = login.StartupItem("machine", "Run", "Everything", writable=False)
    rows.extend([blocked, login.StartupItem("machine", "StartupFolder", "New.lnk")])
    monkeypatch.setattr(login, "startup_apps", lambda: {a.uid: a for a in rows})
    guard = login.StartupGuard()
    try:
        selected = ["SyncTrayzor", "WallpaperEngine", "QQNT", "unrelated", rows[-1].uid, blocked.uid]
        assert guard.begin(selected) == ["Everything"]
        assert (1, login.APPROVAL) not in keys and (1, login.BACKUP) not in keys
        machine = keys[1, login.approval_path("StartupFolder")]
        assert machine["New.lnk"][0] == 3
        rows.pop()
        assert items["SyncTrayzor"][0] == items["WallpaperEngine"][0] == 3
        assert items["QQNT"] == b"disabled" and items["unrelated"] == enabled
        guard.restore()
        assert items["SyncTrayzor"] == enabled and "WallpaperEngine" not in items
        assert not backup and not machine
        guard.begin(["SyncTrayzor"])
        items["SyncTrayzor"] = b"modified"
        guard.restore()
        assert items["SyncTrayzor"] == b"modified"
    finally:
        guard.restore()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows RDP")
@pytest.mark.parametrize("mute, mode", [(True, 2), (False, 0)])
def test_rdp_control_without_connecting(monkeypatch, mute, mode):
    from lalc import child_settings
    monkeypatch.setattr(child_settings, "auto_mute_enabled", lambda: mute)
    from PySide6.QtWidgets import QApplication
    from lalc.child_desktop import ChildDesktop
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(login.StartupGuard, "restore", lambda self: None)
    if app.platformName() != "windows":
        pytest.skip("ActiveX 要求原生 Windows 窗口")
    window = ChildDesktop()
    try:
        window.create_control()
        assert window.rdp.Connected == 0
        assert window.rdp.SecuredSettings3.AudioRedirectionMode == mode
        assert window.rdp.SecuredSettings3.KeyboardHookMode == 1
        monkeypatch.setattr(login, "vault", lambda cmd: ("test", "synthetic"))
        login.apply_login(window.rdp)
        assert window.rdp.UserName == "test"
    finally:
        window.release_control()
        window.close()
        app.processEvents()


def test_default_account_and_refresh(monkeypatch):
    from lalc import child_settings as ui
    app = ui.QApplication.instance() or ui.QApplication([])
    data = {"skip": ["SyncTrayzor"]}

    class Preferences:
        Status = ui.QSettings.Status

        def __init__(self, *args):
            pass

        def value(self, name, fallback, **kwargs):
            return data.get(name, fallback)

        def setValue(self, key, value):
            data[key] = value

        def remove(self, key):
            data.pop(key, None)

        def sync(self):
            pass

        def status(self):
            return self.Status.NoError

    monkeypatch.setattr(ui, "QSettings", Preferences)
    monkeypatch.setattr(ui, "current_account", lambda: "PC\\test")
    calls = []
    monkeypatch.setattr(ui, "vault", lambda *args: calls.append(args))
    rows = [login.StartupItem("user", "Run", "SyncTrayzor")]
    monkeypatch.setattr(ui, "startup_apps", lambda: {item.uid: item for item in rows})
    from lalc import child_tasks
    task = login.StartupItem("user", "Task", r"\Clash Verge")
    monkeypatch.setattr(child_tasks, "discover", lambda: {task.uid: task})
    dialog = ui.LoginSettings()
    ui.QThreadPool.globalInstance().waitForDone(3000)
    app.processEvents()
    assert dialog.auto_mute.isChecked()
    dialog.auto_mute.click()
    assert ui.auto_mute_enabled()
    assert "登录计划任务" in dialog.apps[task.uid].text()
    dialog.apps[task.uid].setCheckState(ui.Qt.CheckState.Checked)
    assert dialog.user.text() == "PC\\test"
    dialog.user.setText("modified")
    dialog.reset.click()
    assert dialog.user.text() == "PC\\test"
    checked = ui.Qt.CheckState.Checked
    assert dialog.apps[rows[0].uid].checkState() == checked
    rows.extend([login.StartupItem("machine", "Run", "SyncTrayzor", writable=False),
                 login.StartupItem("user", "StartupFolder", "Future.lnk")])
    dialog.reload_apps()
    assert "权限不足" in dialog.apps[rows[1].uid].text()
    assert "权限未确认" in dialog.apps[rows[2].uid].text()
    assert dialog.apps[rows[1].uid].checkState() != checked
    dialog.apps[rows[2].uid].setCheckState(checked)
    dialog.search.setText("future")
    dialog.reload_apps()
    assert dialog.apps[rows[0].uid].isHidden()
    assert dialog.apps[rows[2].uid].checkState() == checked
    dialog.save()
    assert calls == [("account",)]
    assert set(data["skip"]) == {rows[0].uid, rows[2].uid, task.uid}
    assert "account" not in data
    monkeypatch.setattr(ui, "vault", lambda action: "saved_user")
    dialog = ui.LoginSettings()
    assert not dialog.auto_mute.isChecked()
    dialog.auto_mute.click()
    assert dialog.user.text() == "saved_user"
    dialog.reject()
    assert not ui.auto_mute_enabled()
    app.processEvents()


def test_os_account_without_saved_password(monkeypatch):
    from PySide6.QtCore import QSettings
    monkeypatch.setattr(login, "vault", lambda action: None)
    monkeypatch.setattr(login, "current_account", lambda: "PC\\user")
    monkeypatch.setattr(QSettings, "value", lambda *a: "")
    rdp = SimpleNamespace(Server="localhost")
    login.apply_login(rdp)
    assert (rdp.Domain, rdp.UserName) == ("PC", "user")

def test_setup_guide_and_forget(monkeypatch):
    """指引仅打开系统设置，忘记密码立即生效，取消其他修改后仍保留账号。"""
    from lalc import child_settings as ui
    app = ui.QApplication.instance() or ui.QApplication([])
    calls = []
    monkeypatch.setattr(ui, "vault", lambda action: calls.append(action) or "saved_user")
    monkeypatch.setattr(ui, "current_account", lambda: "test")
    monkeypatch.setattr(ui, "startup_apps", dict)
    monkeypatch.setattr("lalc.child_tasks.discover", dict)
    monkeypatch.setattr(ui, "selection", list)
    monkeypatch.setattr(ui.QDesktopServices, "openUrl", lambda url: calls.append(url.toString()) or True)
    dialog = ui.LoginSettings()
    dialog.show()
    dialog.guide.click()
    app.processEvents()
    guide = dialog.findChild(ui.SetupGuide)
    assert guide.isVisible()
    body = "".join(item.text() for item in guide.findChildren(ui.QLabel))
    assert all(s in body for s in ("远程桌面", "Win + L", "微软账户密码", "PIN", "登录选项"))
    guide.remote.click()
    guide.accept()
    assert dialog.forget.isVisible() and dialog.forget.text() == "忘记登录凭证"
    data = {}
    monkeypatch.setattr(ui.QSettings, "setValue", lambda self, key, value: data.update({key: value}))
    monkeypatch.setattr(ui.QSettings, "value", lambda self, key, default, **kwargs: data.get(key, default))
    dialog.user.setText("unsaved")
    dialog.forget.click()
    assert dialog.secret.isEnabled() and dialog.user.text() == "unsaved"
    assert dialog.forget.isHidden() and data == {"account": "saved_user"}
    dialog.reject()
    assert calls == ["account", "ms-settings:remotedesktop", "forget"]
    monkeypatch.setattr(ui, "vault", lambda action: None)
    dialog = ui.LoginSettings()
    assert dialog.forget.isHidden()
    assert dialog.user.text() == "saved_user"
    dialog.reject()
    app.processEvents()


def test_task_guard(monkeypatch):
    """用内存任务验证仅停用勾选项，支持重启恢复且不覆盖同名替换。"""
    from contextlib import nullcontext
    from lalc import child_tasks as tasks

    class Key(dict):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    backup = Key()

    def read(root, path, *args):
        if path != tasks.RECOVERY:
            raise FileNotFoundError
        return backup

    registry = SimpleNamespace(HKEY_CURRENT_USER=0, HKEY_LOCAL_MACHINE=1, KEY_READ=1, KEY_SET_VALUE=2, REG_BINARY=3,
                               QueryInfoKey=lambda key: (0, len(key), 0),
                               EnumValue=lambda key, i: (*list(key.items())[i], 3),
                               CreateKeyEx=read, OpenKey=read, DeleteValue=lambda key, name: key.pop(name),
                               SetValueEx=lambda key, name, reserved, kind, value: key.update({name: value}))
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.setenv("USERNAME", "alice")
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setattr(login, "startup_apps", dict)

    def make(name, enabled=True):
        trigger = SimpleNamespace(Type=9, Enabled=True, UserId="alice")
        action = SimpleNamespace(Type=0, Path=r"C:\Apps\app.exe")
        definition = SimpleNamespace(Principal=SimpleNamespace(UserId="alice", LogonType=3, RunLevel=0),
                                     Settings=SimpleNamespace(Hidden=False),
                                     Triggers=SimpleNamespace(Count=1, Item=lambda i: trigger),
                                     Actions=SimpleNamespace(Count=1, Item=lambda i: action))
        return SimpleNamespace(Path=name, Enabled=enabled, Definition=definition,
                               Xml="<Task><Settings><Enabled>true</Enabled></Settings></Task>")

    app, other, off = make(r"\Clash Verge"), make(r"\Other"), make(r"\Off", False)
    mixed = make(r"\Mixed")
    mixed.Definition.Triggers.Count = 2
    system = make(r"\Microsoft\Windows\Test")
    root = SimpleNamespace(GetFolders=lambda flags: [], GetTasks=lambda flags: [app, other, off, mixed, system])
    monkeypatch.setattr(tasks, "scheduler", lambda: nullcontext(root))
    monkeypatch.setattr(tasks, "lookup", lambda root, path: {t.Path: t for t in (app, other, off, mixed)}.get(path))
    entries = tasks.discover()
    assert len(entries) == 3 and entries[tasks.PREFIX + off.Path].status == "已禁用"
    guard = login.StartupGuard()
    selected = [tasks.PREFIX + t.Path for t in (app, off, mixed)]
    try:
        guard.begin(selected)
        assert not app.Enabled and other.Enabled and not off.Enabled and mixed.Enabled
        assert list(backup) == [app.Path]
        app.Xml = app.Xml.replace("true", "false")
        login.StartupGuard().restore()
        assert app.Enabled and not off.Enabled and not backup
        guard.begin(selected)
        app.Xml = "<Task><Changed/></Task>"
        guard.restore()
        assert not app.Enabled and not backup
    finally:
        guard.restore()
