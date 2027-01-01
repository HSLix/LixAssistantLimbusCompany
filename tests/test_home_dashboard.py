r"""首页日志和版本策略测试。运行 .venv\Scripts\python.exe -m pytest -q tests/test_home_dashboard.py。"""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from test_user_pages import app, owner


@pytest.mark.parametrize("owner", ["mirror_ui"], indirect=True)
def test_docked_log(owner, app, monkeypatch):
    """日志可独立折叠、放大、筛选，结束后保留末条记录。"""
    user = owner.user
    editor = user.editor
    panel = editor.live
    user.resize(1100, 800)
    app.processEvents()
    panel.begin(user.current_manifest_id, 31)
    panel.append([dict(event="component_log", sequence=n, level="warning" if n == 16 else "info",
                       message=f"步骤 {n}", recorded_at="2026-12-27T09:12:11+08:00") for n in range(1, 36)])
    app.processEvents()
    assert panel.isVisible() and panel.tree.height() >= 76
    assert panel.tree.topLevelItem(0).text(1) == "info"
    assert panel.tree.topLevelItem(15).text(1) == "warning"
    assert panel.filters["warning"][0].text() == "warning 1"
    assert panel.filters["error"][0].text() == "error 0"
    panel.tree.verticalScrollBar().setValue(0)
    assert not panel.follow
    panel.append([dict(event="component_log", sequence=36, message="重试成功")])
    assert panel.latest.isVisible() and panel.unread == 1
    panel.latest.click()
    assert panel.follow
    latest = panel.tree.topLevelItem(35)
    QTest.mouseClick(panel.tree.viewport(), Qt.MouseButton.LeftButton,
                     pos=panel.tree.visualItemRect(latest).center())
    assert panel.tree.currentItem() is latest and panel.copy.isEnabled()
    assert latest.childCount() == 0 and panel.follow
    assert not panel.tree.toolTip()
    panel.search.setText("COMPONENT_LOG")
    assert not latest.isHidden()
    panel.search.setText("2026-12-27")
    assert latest.isHidden() and not panel.copy.isEnabled()
    assert not panel.tree.topLevelItem(15).isHidden()
    panel.search.clear()
    panel.filters["warning"][0].click()
    assert panel.tree.topLevelItem(0).isHidden()
    assert not panel.tree.topLevelItem(15).isHidden()
    panel.zoom.click()
    app.processEvents()
    assert panel.focused and editor.details.isHidden() and editor.list_card.isVisible()
    panel.search.setText("找不到")
    assert panel.tree.topLevelItem(15).isHidden()
    panel.fold.click()
    assert not panel.focused and panel.content.isHidden() and editor.details.isVisible()
    panel.fold.click()
    panel.finish("完成")
    assert "重试成功" in panel.toPlainText() and not panel.clock.isActive()
    assert not hasattr(panel, "full")


@pytest.mark.parametrize("owner", ["plans"], indirect=True)
def test_follow_and_pin(owner, tmp_path, monkeypatch):
    """不兼容版本不会删减步骤，切换偏好跨会话保存。"""
    from lalc.home_version import VersionPolicy
    user = owner.user
    policy = user.policy
    manager = user.host.manager
    original = manager.default_manifest_id()
    fixture = tmp_path / "plans-example"
    plan = fixture / "plan.py"
    code = plan.read_text("utf8")
    plan.write_text(code + "\n# next\n", "utf8")
    newer = manager.publish(fixture / "manifest.json").loaded.manifest_id
    assert newer != original
    loads = []
    load = manager.load

    def track(identity):
        loads.append(identity)
        return load(identity)

    monkeypatch.setattr(manager, "load", track)
    policy.save(original)
    assert loads == [original]
    assert VersionPolicy(user).pin == original
    policy.resolve()
    assert manager.default_manifest_id() == original
    policy.save(None)
    assert VersionPolicy(user).pin is None
    assert manager.default_manifest_id() == newer
    plan.write_text(code.replace('"mirror", ', ''), "utf8")
    bad = manager.publish(fixture / "manifest.json").loaded.manifest_id
    assert bad != newer
    policy.resolve()
    assert manager.default_manifest_id() == newer and policy.warning
    assert user.editor.selected()["id"] == "mirror"
    user.inline_run = True
    policy.save(bad)
    assert manager.default_manifest_id() == newer
    user.inline_run = False
    with pytest.raises(ValueError):
        policy.resolve(starting=True)
    assert manager.default_manifest_id() == newer


@pytest.mark.parametrize("owner", ["plans"], indirect=True)
def test_desktop_log_survives_finish(owner, app, monkeypatch):
    """模拟主桌面运行，确认启动和结束都不依赖模态窗口。"""
    import threading
    user = owner.user
    gate = threading.Event()
    monkeypatch.setattr(owner.service, "_start_session", lambda: gate.wait(4))
    try:
        user.start_plan()
        app.processEvents()
        assert user.trial_dialog is None and user.editor.live.isVisible()
        assert user.editor.pause.isEnabled() and user.editor.stop.isEnabled()
        assert not user.editor.start.isEnabled()
    finally:
        gate.set()
    owner.service._thread.join(5)
    user.render_state(owner.service.status)
    app.processEvents()
    assert user.editor.start.isEnabled() and user.editor.live.tree.topLevelItemCount()
    assert user.editor.pause.isHidden()


@pytest.mark.parametrize("owner", ["mirror_ui"], indirect=True)
def test_language_header(owner, app, monkeypatch, tmp_path):
    from lalc import llc_gui
    from PySide6.QtCore import QSettings
    panel = owner.user.llc
    panel.settings = QSettings(str(tmp_path / "llc.ini"), QSettings.Format.IniFormat)
    assert panel.button.isHidden()
    panel.game = tmp_path
    monkeypatch.setattr(llc_gui, "check_target", lambda game, target: target == "en")
    monkeypatch.setattr(llc_gui, "process_sessions", lambda *a, **kw: {("limbuscompany.exe", 9, 42)})
    panel.select("en")
    assert panel.request(False) == ("en", 42)
    assert not panel.warning.isHidden()
    panel.popup()
    app.processEvents()
    assert panel.menu.isVisible()
    panel.menu._actions[1].trigger()
    panel.menu.close()
    assert panel.request(False) == ("zh_CN", None)
    assert panel.warning.isHidden()
    panel.select("keep")
    assert panel.request(False) is None
    panel.select("en")
    monkeypatch.setattr(llc_gui, "process_sessions", lambda *a, **kw: {("limbuscompany.exe", 9, 70)})
    with pytest.raises(ValueError):
        panel.request(False)
    panel.restart_pid = None
    assert panel.request(True) == ("en", 70)
