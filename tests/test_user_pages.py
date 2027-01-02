"""覆盖外置页发现、双向告警、保存快照和共享设置/重载交接。

在项目根目录运行：
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/test_user_pages.py
"""

from pathlib import Path
import shutil
import threading

import pytest

from lalc.agent_settings import load_settings, save_settings, save_selection, settings_document, settings_snapshot
from lalc.application import ApplicationService
from lalc.gui import GuiCoordinator
from lalc.lifecycle import ApplicationLifecycle
from lalc.manifest import ManifestManager, plan_task_ids
from lalc.user_pages import UserSettings, discover_pages, task_inputs

EXAMPLE = Path(__file__).resolve().parent / "fixtures/user-pages"
PAGES = EXAMPLE / "pages"


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_minimal_page_loads_and_submits_empty_config(tmp_path, app):
    """最小标签页可以加载，无 Task 也提供实例 submit。"""
    directory = tmp_path / "pages"
    directory.mkdir()
    shutil.copyfile(EXAMPLE / "notice.py", directory / "notice.py")
    store = UserSettings(tmp_path)
    pages, errors = discover_pages(directory, store)
    assert not errors and len(pages) == 1
    page = pages[0]
    try:
        assert page.page_id == "sample.notice" and not page.tasks
        assert page.widget.submit() == {}
        page.context.save(page.widget.submit())
        assert UserSettings(tmp_path).value["pages"]["sample.notice"] == {}
    finally:
        page.widget.close()


@pytest.fixture
def owner(tmp_path, app, monkeypatch, request):
    from lalc.developer import DeveloperHost
    root = tmp_path / "data"
    shutil.copytree(PAGES, root / "pages")
    manifest = EXAMPLE / "manifest.json"
    if getattr(request, "param", None) in ("plans", "mirror_ui"):
        fixture = tmp_path / "plans-example"
        shutil.copytree(EXAMPLE, fixture)
        plan = fixture / "plan.py"
        plan.write_text(plan.read_text("utf-8").replace(
            '["sample.loop"]', '["mirror", "thread", "exp"]'), "utf-8")
        manifest = fixture / "manifest.json"
        for name, identity, keys in (("loop", "mirror.settings", ["mirror"]),
                                     ("general", "luxcavation.settings", ["thread", "exp"])):
            page = root / "pages" / f"{name}.py"
            source = (PAGES / "loop.py").read_text("utf-8").replace("sample.message", identity)
            tasks = [dict(id=key, name=key, show_task_count=True) for key in keys]
            page.write_text(source.split("TASKS =")[0] + f"TASKS = {tasks!r}\n" +
                            source.split("TASKS =", 1)[1].split("\n", 1)[1], "utf-8")
        if request.param == "mirror_ui":
            pages = Path(__file__).resolve().parents[1] / "packaging/default-resources/pages"
            for name in ("loop.py", "general.py"):
                (root / "pages" / name).unlink()
            for identity in ("mirror.settings", "sinners.team_presets", "luxcavation.settings"):
                source = next(path for path in pages.glob("*/page.py")
                              if f'PAGE_ID = "{identity}"' in path.read_text("utf-8").splitlines())
                shutil.copytree(source.parent, root / "pages" / identity)
        UserSettings(root).save_task("exp", True, 6)
    elif getattr(request, "param", None) == "standalone":
        fixture = tmp_path / "standalone"
        shutil.copytree(EXAMPLE, fixture)
        plan = fixture / "plan.py"
        tasks = [{"id": "stamina", "name": "Convert", "names": {"zh_CN": "体力转换"}, "show_task_count": False},
                 {"id": "repeat", "name": "Repeat", "show_task_count": True}]
        plan.write_text(plan.read_text("utf8").replace('SUPPORTED_TASK_IDS = ["sample.loop"]',
                                                     f"PLAN_TASKS = {tasks!r}"), "utf8")
        manifest = fixture / "manifest.json"
        for page in (root / "pages").glob("*.py"):
            page.unlink()
    elif getattr(request, "param", False):
        from lalc.limbus_network import PAGE_FILENAME, TASK_ID
        page = Path(__file__).resolve().parents[1] / "babel_resources/page/page.py"
        shutil.copyfile(page, root / "pages" / PAGE_FILENAME)
        fixture = tmp_path / "network-example"
        shutil.copytree(EXAMPLE, fixture)
        plan = fixture / "plan.py"
        source = plan.read_text(encoding="utf-8").replace(
            'SUPPORTED_TASK_IDS = ["sample.loop"]', f'SUPPORTED_TASK_IDS = ["sample.loop", "{TASK_ID}"]')
        plan.write_text(source, encoding="utf-8")
        manifest = fixture / "manifest.json"
    manager = ManifestManager(root)
    if getattr(request, "param", None) == "mirror_ui":
        workflow = pages.parent / "workflow"
        shutil.copytree(workflow, root, dirs_exist_ok=True)
        manifest_id, = (root / "manifests").glob("*.json")
        loaded = manager.set_default(manifest_id.stem)
        assert loaded.ok, loaded.errors
    else:
        published = manager.publish(manifest)
        assert published.ok, published.errors
        assert manager.set_default(published.loaded.manifest_id).ok
    service = ApplicationService(root, manifest_manager=manager)
    coordinator = GuiCoordinator(service, ApplicationLifecycle())
    coordinator.host = DeveloperHost(service, tmp_path / "candidate")
    coordinator.open_window()
    yield coordinator
    coordinator.bridge.close()
    coordinator.reloading = False
    for window in (coordinator.user, coordinator.developer):
        if window:
            window.setEnabled(True)
            for form in window.agent_forms():
                form.dirty = False
            window.shutdown()
            window.close()
    app.processEvents()


@pytest.mark.parametrize("owner", [True], indirect=True)
def test_network_permission_is_not_a_step(owner, monkeypatch):
    from lalc.limbus_network import TASK_ID, _enabled
    from lalc.gui import QMessageBox
    from lalc import limbus_network

    user = owner.user
    root = user.service.data_root
    assert not user.network_card.isHidden()
    assert TASK_ID not in user.task_rows
    assert user.network_toggle.isChecked() and _enabled(root)
    user.network_toggle.click()
    assert not _enabled(root)
    calls = []
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(limbus_network, "optimize_limbus_network",
                        lambda *a, **kw: calls.append(kw) or {"status": "unchanged", "reason": "test"})
    monkeypatch.setattr(user, "launch", lambda operation, done: done(operation()))
    user.network_run.click()
    assert calls == [{"manual": True}] and not _enabled(root)
    user.network_toggle.click()
    assert _enabled(root)
    monkeypatch.setattr(user.service, "start_plan", lambda **kw: calls.append(kw))
    user.start_plan()
    assert calls[-1]["task_repetitions"][TASK_ID] == 0


def test_installed_page_follows_theme_without_replacing_widgets_or_values(owner):
    from PySide6.QtGui import QPalette
    from lalc.appearance import DARK_WINDOW

    user = owner.user
    widget = next(page.widget for page in user.business_pages if page.page_id == "sample.general")
    user.switchTo(widget)
    widget.prefix.setText("edited")
    light_style = widget.prefix.styleSheet().strip()
    user.appearance_choice.setCurrentIndex(user.appearance_choice.findData("dark"))

    assert user.pages.currentWidget() is widget
    assert widget.prefix.text() == "edited"
    assert widget.prefix.styleSheet().strip() != light_style
    assert widget.palette().color(QPalette.ColorRole.Window).name() == DARK_WINDOW
    user.appearance_choice.setCurrentIndex(user.appearance_choice.findData("light"))
    assert widget.prefix.styleSheet().strip() == light_style


def test_pages_run_real_plan_with_pure_settings_and_independent_snapshot(owner, app, monkeypatch):
    user = owner.user
    assert user.pages.count() == 6
    assert len(user.business_pages) == 2 and not user.warning_history
    assert list(user.task_rows) == ["sample.loop"]
    enabled, count = user.task_rows["sample.loop"]
    count.setValue(2)
    enabled.setChecked(True)
    pages = {page.page_id: page.widget for page in user.business_pages}
    pages["sample.message"].message.setText("before")
    pages["sample.general"].prefix.setText("prefix:")
    entered, release = threading.Event(), threading.Event()
    def hold():
        entered.set()
        assert release.wait(3)
    monkeypatch.setattr(owner.service, "_start_session", hold)
    try:
        user.start_plan()
        assert entered.wait(1)
        original = owner.service.state['base_manifest_id']
        published = user.host.manager.publish(EXAMPLE / 'manifest.json')
        assert published.ok
        user.refresh_manifest_card()
        user.select_latest_manifest()
        assert user.host.manager.default_manifest_id() == published.loaded.manifest_id
        assert owner.service.state['base_manifest_id'] == original
        assert owner.service.state['working_manifest_id'] == original
        pages["sample.message"].message.setText("after")
        user.page_store.save_task("sample.loop", False, 9)
        user.page_store.save("pages", "sample.message", {"message": "after"})
    finally:
        release.set()
    owner.service.wait_for(lambda state: state["phase"] == "finished")
    owner.service._thread.join()
    result = owner.service.state["result"]
    assert result["status"] == "completed" and result["all_tasks_succeeded"]
    assert len(result["items"]) == 2
    assert all(item["output"] == "prefix:before" for item in result["items"])
    assert UserSettings(owner.service.data_root).value["tasks"]["sample.loop"]["count"] == 9


def test_discovery_isolates_import_create_and_all_conflicting_registrations(tmp_path, app):
    pages = tmp_path / "pages"
    shutil.copytree(PAGES, pages)
    (pages / "bad_import.py").write_text('raise ValueError("import broke")', encoding="utf-8")
    (pages / "bad_create.py").write_text('PAGE_ID="broken"\nPAGE_NAME="broken"\ndef create_page(ctx):\n    raise ValueError("create broke")\n', encoding="utf-8")
    (pages / "duplicate.py").write_text((pages / "loop.py").read_text(encoding="utf-8"), encoding="utf-8")
    found, errors = discover_pages(pages, UserSettings(tmp_path))
    assert [page.page_id for page in found] == ["sample.general"]
    assert len(errors) == 4
    assert any("import broke" in error for error in errors)
    assert any("create broke" in error for error in errors)
    assert sum("冲突" in error for error in errors) == 2


@pytest.mark.parametrize("declaration, expected, warning", [
    ("", "APPLICATION", False),
    ("PAGE_ICON = None", "APPLICATION", False),
    ("from qfluentwidgets import FluentIcon\nPAGE_ICON = FluentIcon.EDUCATION", "EDUCATION", False),
    ('PAGE_ICON = "invalid"', "APPLICATION", True),
])
def test_page_icon_metadata_defaults_and_invalid_values_keep_page_usable(tmp_path, app, caplog, declaration, expected, warning):
    """导航图标可选，错误值只记警告，不改变页面加载与配置提交。"""
    from qfluentwidgets import FluentIcon
    directory = tmp_path / "pages"
    directory.mkdir()
    (directory / "loop.py").write_text((PAGES / "loop.py").read_text(encoding="utf-8") + "\n" + declaration + "\n", encoding="utf-8")
    store = UserSettings(tmp_path)
    pages, errors = discover_pages(directory, store)
    assert not errors and len(pages) == 1
    page = pages[0]
    assert page.icon == getattr(FluentIcon, expected)
    assert ("PAGE_ICON 无效" in caplog.text) == warning
    if warning:
        assert "loop.py" in caplog.text and page.page_id in caplog.text
    page.context.save(page.widget.submit())
    assert store.value["pages"][page.page_id] == {"message": "Hello"}
    page.widget.close()


def test_business_navigation_routes_pages_and_uses_registered_icon(owner):
    """有任务和纯设置的外部页面都可以按注册路由打开。"""
    from qfluentwidgets import FluentIcon

    owner.user.business_pages[0].icon = FluentIcon.EDUCATION
    assert owner.user.close()
    user = owner.open_window()
    panel = user.navigationInterface.panel
    panel.setIndicatorAnimationEnabled(False)
    assert [page.page_id for page in user.business_pages] == ["sample.general", "sample.message"]
    assert panel.widget(user.business_pages[0].page_id)._icon == FluentIcon.EDUCATION
    assert panel.widget(user.business_pages[1].page_id)._icon == FluentIcon.APPLICATION
    for page in user.business_pages:
        item = panel.widget(page.page_id)
        item.clicked.emit(True)
        assert user.pages.currentWidget() is page.widget
        assert panel.currentItem() is item and item.itemWidget.isSelected


def test_support_is_bidirectional_and_empty_list_warns_without_deleting_values(tmp_path, app):
    store = UserSettings(tmp_path)
    pages, errors = discover_pages(PAGES, store)
    assert not errors
    store.save_task("sample.loop", True, 5)
    for page in pages:
        page.context.save(page.widget.submit())
    repetitions, settings, warnings = task_inputs(pages, ("missing.task",), store)
    assert repetitions == {"sample.loop": 0, "missing.task": 0}
    assert len(warnings) == 2
    assert "sample.general" in settings
    repetitions, _, warnings = task_inputs(pages, ("sample.loop",), store)
    assert repetitions["sample.loop"] == 5 and not warnings
    settings["sample.general"]["prefix"] = "changed"
    assert store.value["pages"]["sample.general"]["prefix"] != "changed"
    assert task_inputs([], (), store)[2] == ["当前 Plan 未声明支持任何循环任务。"]


@pytest.mark.parametrize("declaration", ['["a", "a"]', '[""]', '[1]', '{"a": 1}', 'make_tasks()'])
def test_invalid_plan_support_declaration_rejected(declaration, tmp_path):
    assert plan_task_ids('"""empty"""') == ()
    with pytest.raises(ValueError):
        plan_task_ids("SUPPORTED_TASK_IDS = " + declaration)
    candidate = tmp_path / "candidate"
    shutil.copytree(EXAMPLE, candidate)
    path = candidate / "plan.py"
    path.write_text(path.read_text(encoding="utf-8").replace('["sample.loop"]', declaration), encoding="utf-8")
    result = ManifestManager(tmp_path / "data").publish(candidate / "manifest.json")
    assert not result.ok and any(error.code == "plan_tasks_invalid" for error in result.errors)


def test_shared_editor_and_independent_provider_selection(owner, app):
    user, developer = owner.user, owner.open_window(True)
    page = user.runtime_settings
    picker = developer.repair_page.service_picker
    root = owner.service.data_root
    assert page.url.isHidden() and page.model.isHidden()
    page.provider.setCurrentIndex(page.provider.findData("openai-compatible"))
    page.limit.setValue(7)
    page.url.setText("http://local-after/v1")
    page.submit()
    assert load_settings(root)["provider"] == "deepseek"
    picker.setCurrentIndex(picker.findData("openai-compatible"))
    assert load_settings(root)["max_requests"] == 7
    page.provider.setCurrentIndex(page.provider.findData("deepseek"))
    assert page.url.text() == "https://api.deepseek.com"
    assert load_settings(root)["base_url"] == "http://local-after/v1"
    for enabled in (True, False, True):
        user.user_enabled.click()
        assert settings_document(root)["user_enabled"] == enabled
        assert page.isEnabled()
    assert developer.close()
    assert owner.open_window(True).repair_page.service_picker.currentData() == "openai-compatible"
    assert load_settings(root, side="user")["provider"] == "deepseek"


def test_invalid_text_is_saved_and_handed_off_for_later_correction(owner):
    page = owner.user.runtime_settings
    page.provider.setCurrentIndex(page.provider.findData("openai-compatible"))
    page.url.setText("invalid")
    page.submit()
    page.reload()
    assert page.url.text() == "invalid" and page.isEnabled()
    with pytest.raises(ValueError):
        load_settings(owner.service.data_root, side="user")


def test_settings_can_save_during_agent_activity(owner):
    page = owner.user.runtime_settings
    page.provider.setCurrentIndex(page.provider.findData("openai-compatible"))
    with owner.service.activity("Agent"):
        page.url.setText("http://next-round/v1")
        page.submit()
        assert load_settings(owner.service.data_root, side="user")["base_url"] == "http://next-round/v1"


def test_profile_migration_and_auth_snapshot_survive_clear(tmp_path):
    from types import SimpleNamespace
    path = tmp_path / "agent-settings.json"
    path.write_text('{"model":"legacy","base_url":"http://old/v1","max_requests":9}', encoding="utf-8")
    before = path.read_bytes()
    assert load_settings(tmp_path)["model"] == "legacy"
    assert path.read_bytes() == before
    keys = {}
    save_settings(tmp_path, {"model": "legacy"}, secret="example-old-secret", temporary_keys=keys)
    value, key = settings_snapshot(SimpleNamespace(ask_api_key=False), tmp_path, temporary_keys=keys)
    save_settings(tmp_path, {"provider": "deepseek", "max_requests":5})
    save_selection(tmp_path, "user", "deepseek", enabled=True)
    save_settings(tmp_path, {"provider": "llama.cpp"}, clear=True, temporary_keys=keys)
    assert value["model"] == "legacy" and value["max_requests"] == 9 and key == "example-old-secret"
    assert not keys
    assert load_settings(tmp_path)["base_url"] == "http://old/v1"
    assert load_settings(tmp_path, side="user")["max_requests"] == 5
    assert "example-old-secret" not in path.read_text(encoding="utf-8")


def test_validation_failure_does_not_start_or_schedule_restart(owner):
    page = next(page.widget for page in owner.user.business_pages if page.tasks)
    page.message.clear()
    with pytest.raises(ValueError, match="消息不能为空"):
        owner.user.start_plan()
    assert owner.service.state["run_id"] is None
    with pytest.raises(ValueError, match="消息不能为空"):
        owner.request_reload()
    assert not owner.reloading and owner.lifecycle.restart is None


def test_reload_blocks_all_activity_then_saves_both_windows_and_restores_ids(owner, app, monkeypatch):
    developer = owner.open_window(True)
    with owner.service.activity("Agent Settings 检查"):
        with pytest.raises(ValueError, match="不能重载"):
            owner.request_reload()
    developer.jobs.append(object())
    with pytest.raises(ValueError, match="不能重载"):
        owner.request_reload()
    developer.jobs.clear()
    calls = []
    monkeypatch.setattr(owner, "restart_process", calls.append)
    owner.request_reload()
    assert owner.reloading and calls == []
    with pytest.raises(ValueError, match="重新加载"):
        owner.open_window(True)
    owner.shutdown()
    owner.lifecycle.restart()
    assert calls == [("user", "developer")]
    assert owner.user is None and owner.developer is None
    assert UserSettings(owner.service.data_root).value["pages"]["sample.general"]["prefix"] == "LALC: "


def test_warning_latches_across_window_close_until_new_application(owner):
    user = owner.user
    pages = user.business_pages
    user.add_warning("previous mismatch")
    user.close()
    (owner.service.data_root / "pages/added.py").write_text((PAGES / "loop.py").read_text(encoding="utf-8"), encoding="utf-8")
    reopened = owner.open_window()
    assert reopened.business_pages is pages and len(pages) == 2
    assert "previous mismatch" in reopened.warning_history
    assert not reopened.warning_button.isHidden()


def test_save_failure_preserves_input_and_blocks_handoff_and_reload(owner, monkeypatch):
    import lalc.agent_settings as settings
    page = owner.user.runtime_settings
    page.provider.setCurrentIndex(page.provider.findData("openai-compatible"))
    page.url.setText("http://unsaved/v1")
    def fail(*_):
        raise OSError("save failed")
    monkeypatch.setattr(settings, "atomic_write_json", fail)
    with pytest.raises(OSError, match="save failed"):
        owner.submit_window_settings()
    assert page.dirty
    assert page.url.text() == "http://unsaved/v1"
    with pytest.raises(OSError, match="save failed"):
        owner.request_reload()
    assert owner.lifecycle.restart is None


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_lifecycle_only_restarts_after_successful_cleanup(tmp_path, monkeypatch, cleanup_fails):
    from lalc.lifecycle import run_application
    # 仅测试生命周期，避免 Windows 以管理员身份重启整个 pytest 进程。
    monkeypatch.setattr("lalc.gui_privileges.ensure_gui_privileges", lambda: None)
    events = []
    def start(lifecycle):
        def cleanup():
            events.append("cleanup")
            if cleanup_fails:
                raise OSError("cleanup failed")
        lifecycle.shutdown = cleanup
        lifecycle.restart = lambda: events.append("restart")
        return 0
    def fatal(self, details):
        self.pending_details = ""
        events.append("error")
    monkeypatch.setattr(ApplicationLifecycle, "present_fatal", fatal)
    result = run_application(start, data_root=tmp_path)
    assert result == (1 if cleanup_fails else 0)
    assert events == (["cleanup", "error"] if cleanup_fails else ["cleanup", "restart"])


def test_restart_spawn_failure_reports_error(tmp_path, monkeypatch):
    from lalc.lifecycle import run_application
    # 仅测试生命周期，避免 Windows 以管理员身份重启整个 pytest 进程。
    monkeypatch.setattr("lalc.gui_privileges.ensure_gui_privileges", lambda: None)
    errors = []
    def start(lifecycle):
        def fail():
            raise OSError("could not start")
        lifecycle.restart = fail
        return 0
    monkeypatch.setattr(ApplicationLifecycle, "present_fatal", lambda self, details: errors.append(details))
    assert run_application(start, data_root=tmp_path) == 1
    assert "could not start" in errors[0]


@pytest.mark.parametrize("frozen", [False, True])
def test_gui_reload_replaces_launcher_instead_of_leaving_detached_child(monkeypatch, frozen):
    """源码与打包入口均替换当前程序，终端不会提前结束其启动命令。"""
    import sys
    calls = []
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setattr("lalc.gui.os.execv", lambda executable, arguments: calls.append((executable, arguments)))
    GuiCoordinator.restart_process(("user", "developer"))
    command = [sys.executable] + ([] if frozen else ["-m", "lalc"]) + ["--restore-gui=user,developer"]
    assert calls == [(sys.executable, command)]


def test_reload_through_real_process_restores_both_windows_and_rescans(tmp_path):
    import os
    import socket
    import subprocess
    import sys
    import time
    if hasattr(socket, "AF_UNIX"):
        import tempfile
        probe = socket.socket(socket.AF_UNIX)
        probe_path = Path(tempfile.gettempdir()) / f"lalc-reload-probe-{os.getpid()}"
        try:
            probe.bind(str(probe_path))
        except PermissionError:
            pytest.skip("当前环境禁止本地 IPC，需在允许 IPC 的环境运行真实重载检查")
        finally:
            probe.close()
            probe_path.unlink(missing_ok=True)
    root = tmp_path / ("LALC" if sys.platform == "win32" else ".local/share/LALC")
    (root / "pages").mkdir(parents=True)
    from lalc.i18n import save_language
    save_language(root, "zh_CN")
    page = """from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidget
from qfluentwidgets import FluentWindow
import atexit
PAGE_ID = "probe"
PAGE_NAME = "probe"
class Page(QWidget):
    def submit(self):
        return {}
def create_page(context):
    root = context.store.path.parent
    marker = root / "first"
    def verify():
        users = [w for w in QApplication.topLevelWidgets() if w.__class__.__name__ == "UserWindow"]
        if not users:
            return QTimer.singleShot(30, verify)
        owner = users[0].coordinator
        if owner.developer is None or any(w.jobs for w in (owner.user, owner.developer)):
            return QTimer.singleShot(30, verify)
        if second:
            assert isinstance(owner.user, FluentWindow) and isinstance(owner.developer, FluentWindow)
            assert {p.page_id for p in owner.user.business_pages} == {"probe", "new"}
            assert owner.user.pages.count() == 6
            assert owner.user.runtime_settings.isEnabled()
            assert owner.user.user_enabled.isEnabled()
            assert context.language == "en_US"
            assert owner.user.start_button.text() == "Start Plan"
            assert not hasattr(owner.developer, "trial_button")
            atexit.register(lambda: (root / "clean-exit").write_text("normal", encoding="utf-8"))
            (root / "ready").write_text("restored-and-rescanned", encoding="utf-8")
            def close_when_requested():
                if not (root / "close-now").exists():
                    return QTimer.singleShot(20, close_when_requested)
                assert owner.user.close()
                assert owner.user is None and owner.developer is not None
                assert owner.developer.close()
                assert owner.developer is None
            QTimer.singleShot(20, close_when_requested)
        else:
            assert context.language == "zh_CN"
            from lalc.i18n import save_language
            save_language(root, "en_US")
            assert owner.user.start_button.text() == "开始运行"
            (root / "pages/new.py").write_text('from PySide6.QtWidgets import QWidget\\nPAGE_ID="new"\\nPAGE_NAME="new"\\nclass P(QWidget):\\n    def submit(self): return {}\\ndef create_page(ctx): return P()\\n', encoding="utf-8")
            owner.request_reload()
    second = marker.exists()
    marker.touch()
    QTimer.singleShot(50, verify)
    return Page()
"""
    (root / "pages/probe.py").write_text(page, encoding="utf-8")
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path),
           "LOCALAPPDATA": str(tmp_path), "QT_QPA_PLATFORM": "cocoa" if sys.platform == "darwin" else "offscreen",
           "PYTHONFAULTHANDLER": "1"}
    startup = (
        'from lalc.gui import run_gui; from lalc.lifecycle import run_application; '
        'raise SystemExit(run_application(lambda owner: run_gui(owner, restore=("user","developer"))))'
    )
    if sys.platform == "win32":
        # UAC 和 Windows execv 都会让原进程先退出。由测试接管进程交接，保留真实 CLI 恢复入口。
        prefix = "import lalc.gui_privileges as gp; gp.ensure_gui_privileges = lambda: None; "
        import json
        handoff = tmp_path / "restart.json"
        startup = prefix + f"""
import json, os, sys
from pathlib import Path
def handoff(executable, args):
    assert executable == sys.executable
    Path({str(handoff)!r}).write_text(json.dumps(args), encoding="utf-8")
    raise SystemExit(0)
os.execv = handoff
""" + startup
    process = subprocess.Popen([sys.executable, "-c", startup], env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        if sys.platform == "win32":
            output, error = process.communicate(timeout=20)
            assert process.returncode == 0 and handoff.exists(), (output, error)
            command = json.loads(handoff.read_text(encoding="utf-8"))
            assert command == [sys.executable, "-m", "lalc", "--restore-gui=user,developer"]
            restore = prefix + 'import runpy; runpy.run_module("lalc", run_name="__main__", alter_sys=True)'
            process = subprocess.Popen([command[0], "-c", restore, *command[3:]],
                                       env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        until = time.monotonic() + 20
        while not (root / "ready").exists() and process.poll() is None and time.monotonic() < until:
            time.sleep(.03)
        if not (root / "ready").exists() or process.poll() is not None:
            if process.poll() is None:
                process.kill()
            output, error = process.communicate(timeout=5)
            pytest.fail(f"窗口重载未就绪，退出码 {process.returncode}，输出 {output!r}，错误 {error!r}")
        (root / "close-now").touch()
        output, error = process.communicate(timeout=10)
        assert process.returncode == 0, error.decode()
        assert (root / "ready").read_text(encoding="utf-8") == "restored-and-rescanned", error.decode()
        assert "Fatal Python error" not in error.decode()
        assert (root / "clean-exit").exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=2)


@pytest.mark.parametrize('show', [True, False])
def test_page_count_visibility_preserves_saved_count_and_controls_inputs(tmp_path, app, show):
    pages_dir = tmp_path / 'pages'
    shutil.copytree(PAGES, pages_dir)
    with (pages_dir / 'loop.py').open('a', encoding="utf-8") as stream:
        stream.write(f'\nTASKS[0]["show_task_count"] = {show!r}\n')
    store = UserSettings(tmp_path)
    pages, errors = discover_pages(pages_dir, store)
    assert not errors
    page = next(page for page in pages if page.tasks)
    assert page.tasks[0]["show_task_count"] is show
    store.save_task('sample.loop', True, 9)
    repetitions, _, _ = task_inputs(pages, ('sample.loop',), store)
    assert repetitions['sample.loop'] == (9 if show else 1)
    repetitions, _, _ = task_inputs(pages, (), store)
    assert repetitions['sample.loop'] == 0
    store.save_task('sample.loop', False, 9)
    repetitions, _, _ = task_inputs(pages, ('sample.loop',), store)
    assert repetitions['sample.loop'] == 0
    assert UserSettings(tmp_path).value['tasks']['sample.loop']['count'] == 9


def test_invalid_count_declaration_isolates_page(tmp_path, app):
    pages_dir = tmp_path / 'pages'
    shutil.copytree(PAGES, pages_dir)
    with (pages_dir / 'loop.py').open('a', encoding="utf-8") as stream:
        stream.write('\nTASKS[0]["show_task_count"] = "false"\n')
    pages, errors = discover_pages(pages_dir, UserSettings(tmp_path))
    assert all(not page.tasks for page in pages)
    assert len(errors) == 1 and 'show_task_count' in errors[0]


def test_count_buttons_and_hidden_count_row(owner, app):
    from PySide6.QtCore import Qt
    user = owner.user
    enabled, count = user.task_rows['sample.loop']
    count.setValue(1)
    assert not count.downButton.isEnabled()
    count.upButton.click()
    assert count.value() == 2
    count.downButton.click()
    assert count.value() == 1
    count.setValue(2147483647)
    assert not count.upButton.isEnabled()
    count.downButton.click()
    assert count.value() == 2147483646
    assert count.alignment() == Qt.AlignmentFlag.AlignCenter
    count.show()
    app.processEvents()
    assert count.downButton.geometry().right() < count.lineEdit().geometry().left()
    assert count.lineEdit().geometry().right() < count.upButton.geometry().left()
    assert count.lineEdit().width() >= count.fontMetrics().horizontalAdvance('2147483647')
    for width in (1100, 850, 700):
        user.resize(width, 700)
        app.processEvents()
        controls = count.parentWidget()
        row = controls.parentWidget()
        assert not enabled.geometry().intersects(controls.geometry())
        assert row.rect().contains(controls.geometry())
        assert row.rect().contains(enabled.geometry())
    page = next(page for page in user.business_pages if page.tasks)
    page.tasks[0]["show_task_count"] = False
    user.refresh_tasks()
    enabled, hidden_count = user.task_rows['sample.loop']
    assert hidden_count is None
    enabled.setChecked(True)
    user.save_task('sample.loop')
    assert user.page_store.value['tasks']['sample.loop']['count'] == 2147483646
    repetitions, _, _ = task_inputs(user.business_pages, ('sample.loop',), user.page_store)
    assert repetitions['sample.loop'] == 1

@pytest.mark.parametrize("owner", ["plans"], indirect=True)
def test_sequence_and_individual_task_are_independent(owner, monkeypatch, app):
    """镜牢默认打开，单项可复制到序列，重复步骤保存后互不影响。"""
    from lalc.sequences import Sequences
    from PySide6.QtCore import QModelIndex
    from PySide6.QtWidgets import QInputDialog
    user = owner.user
    editor = user.editor
    assert user.use_editor and not editor.single
    assert editor.selected()["id"] == "mirror"
    editor.count.setValue(4)
    editor.single_btn.click()
    assert editor.count.value() == 1
    editor.count.setValue(2)
    editor.difficulty.setCurrentIndex(1)
    editor.change("teams", [3, 1])
    monkeypatch.setattr(QInputDialog, "getItem", lambda *args: (editor.plans[0]["name"], True))
    editor.copy.click()
    assert not editor.single and editor.position == 1
    editor.append("exp")
    assert editor.count.value() == 6
    assert editor.items.model().moveRow(QModelIndex(), 2, QModelIndex(), 1)
    app.processEvents()
    steps = editor.steps()
    assert [s["id"] for s in steps] == ["mirror", "exp", "mirror"]
    assert [s["count"] for s in steps] == [4, 6, 2]
    assert [s["difficulty"] for s in steps] == ["normal", "normal", "hard"]
    assert Sequences(user.service.data_root).data["plans"][0]["steps"] == steps
    editor.single_btn.click()
    editor.count.setValue(7)
    assert steps[2]["count"] == 2
    calls = []
    monkeypatch.setattr(user.service, "start_plan", lambda **kw: calls.append(kw))
    user.start_plan()
    assert calls[-1]["task_repetitions"] == {"mirror": 7, "exp": 0, "thread": 0}
    editor.sequence_btn.click()
    user.start_plan()
    assert calls[-1]["_sequence"][0] == steps
    assert calls[-1]["task_repetitions"] == {"mirror": 4, "exp": 0, "thread": 0}


@pytest.mark.parametrize("owner", ["plans"], indirect=True)
def test_background_sequence_and_single_task(owner, monkeypatch, app):
    """验证主页独立切换任务和运行环境，后台等待时可取消且永不走本地启动。"""
    from types import SimpleNamespace
    from lalc.sequences import Sequences
    user = owner.user
    editor = user.editor
    if not hasattr(editor, "child_button"):
        pytest.skip("仅 Windows 源码模式")
    editor.append("thread")
    editor.child_button.click()
    assert Sequences(user.service.data_root).data["environment"] == "child"
    panel = editor.ensure_child()
    panel.rdp = SimpleNamespace(Connected=1, Disconnect=lambda: None)
    monkeypatch.setattr(user.service, "start_plan", lambda **kw: pytest.fail("不得回退到主桌面"))
    editor.start.click()
    assert [s["id"] for s in panel.queued["plan"]["_sequence"][0]] == ["mirror", "thread"]
    assert not editor.start.isEnabled() and not editor.desktop_button.isEnabled()
    assert editor.stop.isEnabled() and editor.preview.isEnabled()
    editor.stop.click()
    assert not panel.busy and editor.start.isEnabled()
    editor.single_btn.click()
    editor.count.setValue(5)
    editor.start.click()
    steps = panel.queued["plan"]["_sequence"][0]
    assert len(steps) == 1 and steps[0]["count"] == 5
    panel.logs.emit([{"event": "component_log", "message": "后台测试"}])
    assert "后台测试" in editor.live.toPlainText()
    editor.stop.click()
    editor.desktop_button.click()
    assert Sequences(user.service.data_root).data["environment"] == "desktop"


@pytest.mark.parametrize("owner", ["plans"], indirect=True)
@pytest.mark.parametrize("via_child", [False, True])
def test_sequence_runs_in_one_session_with_isolated_rotation(owner, monkeypatch, via_child):
    """以无游戏操作的测试 Plan 验证实际工作线程的步骤顺序与轮换隔离。"""
    from lalc.runtime import WorkflowExecutor
    user = owner.user
    editor = user.editor
    editor.change("teams", [2, 5])
    editor.append("thread")
    editor.append("mirror")
    editor.difficulty.setCurrentIndex(1)
    editor.change("teams", [3])
    sessions, seen = [], []
    monkeypatch.setattr(owner.service, "_start_session", lambda: sessions.append(True))
    original = WorkflowExecutor.run
    def capture(executor, *args):
        state = executor.run_state
        resource = executor._page_resources
        seen.append((next(k for k, v in state.task_repetitions.items() if v),
                     state.settings["mirror.settings"].get("difficulty"),
                     resource.read_json("mirror.settings", "team_order")))
        if seen[-1][0] == "mirror":
            resource.write_json("mirror.settings", "team_order", {"teams": [8]})
        return original(executor, *args)
    monkeypatch.setattr(WorkflowExecutor, "run", capture)
    if via_child:
        import json
        from types import SimpleNamespace
        from lalc.child_agent import start_child_plan
        packet = json.loads(json.dumps({"plan": user.plan_snapshot(), "language": owner.service.game_language}))
        start_child_plan(owner.service, SimpleNamespace(target=lambda: True), packet)
    else:
        user.start_plan()
    owner.service._thread.join(5)
    assert owner.service.state["result"]["status"] == "completed"
    snapshot = owner.service.ui_snapshot()
    first = snapshot["log_records"][0]
    assert first["event"] == "run_started" and first["sequence"] == 1
    assert [step["id"] for step in first["plan_steps"]] == ["mirror", "thread", "mirror"]
    assert owner.service.ui_snapshot(snapshot["run_id"], snapshot["last_sequence"])["log_records"] == []
    assert sessions == [True]
    assert seen == [("mirror", "normal", {"teams": [2, 5]}), ("thread", None, None),
                    ("mirror", "hard", {"teams": [3]})]
    assert owner.service.page_resources.read_json("mirror.settings", "team_order") is None


@pytest.mark.parametrize("owner", ["plans"], indirect=True)
def test_sequence_plan_management_and_interruption(owner, monkeypatch):
    """新建、复制及删除方案，确认取消后不会进入后续步骤。"""
    from PySide6.QtWidgets import QInputDialog
    from lalc.runtime import WorkflowExecutor
    editor = owner.user.editor
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("two", True))
    editor.plan_name("new")
    assert not editor.steps() and not editor.start.isEnabled()
    editor.append("exp")
    editor.duplicate()
    editor.count.setValue(2)
    editor.append("mirror")
    editor.delete()
    assert [s["count"] for s in editor.steps()] == [6, 2]
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("copy", True))
    editor.plan_name("copy")
    editor.count.setValue(1)
    assert editor.plans[1]["steps"][0]["count"] == 6
    calls = []
    monkeypatch.setattr(owner.service, "_start_session", lambda: None)
    original = WorkflowExecutor.run
    def stop(executor, *args):
        calls.append(executor.run_state.task_repetitions)
        result = original(executor, *args)
        owner.service._gate.stop()
        return result
    monkeypatch.setattr(WorkflowExecutor, "run", stop)
    owner.user.start_plan()
    owner.service._thread.join(5)
    assert len(calls) == 1
    assert owner.service.state["result"]["reason"] == "user_cancelled"


@pytest.mark.parametrize("owner", ["mirror_ui"], indirect=True)
def test_dashboard_mirror_overview(owner, app, monkeypatch):
    """内置镜牢总览随任务显隐，编辑跳转到原标签，轮换选择仅改当前步骤。"""
    from PySide6.QtWidgets import QDialog
    from qfluentwidgets import PushButton
    user = owner.user
    editor = user.editor
    app.processEvents()
    user.resize(1100, 820)
    app.processEvents()
    page = editor.mirror
    assert page is not None, user.page_errors
    assert editor.overview.isVisible()
    if hasattr(editor, "child_button"):
        assert editor.desktop_button.isChecked()
        editor.child_button.click()
        assert editor.child_button.isChecked() and not editor.desktop_button.isChecked()
        assert editor.child is None
        editor.preview.click()
        app.processEvents()
        panel = editor.child
        assert panel.isVisible() and not panel.isModal() and user.isEnabled()
        assert panel.isWindow() and panel.parentWidget() is None
        assert not panel.diagnostics.isVisible()
        panel.close()
        app.processEvents()
        assert not panel.isVisible() and panel.timer.isActive()
        editor.preview.click()
        assert editor.child is panel and panel.isVisible()
        panel.close()
        editor.desktop_button.click()
        app.processEvents()
    assert "overview" not in page._pivot.items and "teams" not in page._pivot.items
    assert page._summaries["path"].isVisible()
    assert not page._summaries["teams"].isVisible()
    editor.change("teams", [3, 5])

    def reorder(dialog):
        assert dialog.selected_teams() == [3, 5]
        dialog._search.setText("39")
        assert dialog._available_list.count() == 1
        dialog._search.clear()
        dialog._order_list.setCurrentRow(1)
        dialog._move_current(-1)
        assert dialog.confirm.isEnabled()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(editor.picker, "exec", reorder)
    editor.edit_teams()
    assert editor.selected()["teams"] == [5, 3]

    def cancel_rotation(dialog):
        dialog._clear_button.click()
        assert not dialog.confirm.isEnabled()
        dialog._available_list.itemClicked.emit(dialog._available_list.item(6))
        assert dialog.selected_teams() == [7] and dialog.confirm.isEnabled()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(editor.picker, "exec", cancel_rotation)
    editor.edit_teams()
    assert editor.selected()["teams"] == [5, 3]
    editor.change("teams", list(range(1, 41)))
    editor.select_item(0)
    app.processEvents()
    assert editor.rotation_rows.count() == 4
    assert editor.rotation_rows.itemAt(3).widget().text() == "+38"
    editor.change("teams", [5, 3])
    editor.mode(True)
    assert editor.selected()["teams"] == [1]
    assert editor.overview.isVisible()
    assert "exp" in editor.keys, (editor.keys, user.page_errors)
    editor.items.setCurrentRow(editor.keys.index("exp"))
    assert not editor.overview.isVisible()
    editor.mode(False)
    app.processEvents()
    dialogs = []
    with monkeypatch.context() as patch:
        def cancel(dialog):
            dialogs.append(dialog.windowTitle())
            return QDialog.DialogCode.Rejected
        patch.setattr(QDialog, "exec", cancel)
        for key in ("path", "debuff", "rewards"):
            page._summaries[key].parentWidget().findChild(PushButton).click()
        assert len(set(dialogs)) == 3
    assert not user.page_errors, user.page_errors
    edit = editor.rotation_rows.itemAt(0).widget()
    assert edit.isEnabled(), [(p.page_id, type(p.widget)) for p in user.business_pages]
    edit.click()
    app.processEvents()
    assert user.pages.currentWidget().objectName() == "sinners.team_presets"
    assert user.pages.currentWidget()._team_buttons[4].isChecked()
    user.switchTo(editor.parentWidget())
    app.processEvents()
    combo = page._shop_maintain_combo
<<<<<<< HEAD
    assert combo.currentData() == "off"
    combo.setCurrentIndex(combo.findData("after_fuse"))
    assert page.submit()["shop_gift_maintain_timing"] == "after_fuse"
=======
>>>>>>> 6293b1de3d96b4ab01c589187d8183d903331324
    combo.setCurrentIndex(combo.findData("off"))
    assert page.submit()["shop_gift_maintain_timing"] == "off"
    assert "饰品自维护: 关闭" in page._summaries["shop"].text()
    for key in ("shop", "stars", "gifts", "themes"):
        page._summaries[key].parentWidget().findChild(PushButton).click()
        app.processEvents()
        assert user.pages.currentWidget() is page
        assert page._tabs.currentIndex() == page._routes[key]
        assert page._pivot.currentRouteKey() == key
        user.switchTo(editor.parentWidget())
        app.processEvents()


@pytest.mark.parametrize("owner", ["mirror_ui"], indirect=True)
def test_packaged_mirror_sequence(owner, monkeypatch):
    """用随包 Plan 和镜牢任务验证选队与配置，模拟画面和领奖时机，禁止游戏输入。"""
    from lalc.runtime import WorkflowExecutor
    user = owner.user
    editor = user.editor
    editor.change("teams", [5, 3])
    editor.count.setValue(2)
    editor.append("mirror")
    editor.change("teams", [8])
    editor.difficulty.setCurrentIndex(1)
    page = editor.mirror
    page._set_theme_pack_unexplored(True)
    page._shop_switch_checks["shop_buy_gifts"].setChecked(False)
    shared = owner.service.page_resources
    before = shared.read_json("mirror.settings", "team_order")
    seen = []
    original = WorkflowExecutor.trusted_action

    def action(executor, name, arguments):
        if name.startswith("page_resource."):
            return original(executor, name, arguments)
        if name == "observe.capture_screen":
            return {"width": 1280, "height": 720}
        if name == "observe.wait":
            return None
        if name == "observe.match_asset":
            return []
        if name == "observe.ocr":
            return {"region": {"x": 0, "y": 0, "width": 1280, "height": 720}, "items": []}
        raise AssertionError(name)

    def condition(executor, name, arguments):
        if name == "step.wait_normal_transition":
            return False
        assert name == "step.mirror_finished", name
        settings = executor.run_state.settings
        mirror = settings["mirror.settings"]
        seen.append((settings["mirror.runtime"]["team_used"], mirror["difficulty"],
                     mirror["theme_pack_prefer_unexplored"], mirror["shop_buy_gifts"]))
        executor.call("step.mirror_team_rotate", {})
        return {"completed": True}

    monkeypatch.setattr(owner.service, "_start_session", lambda: None)
    monkeypatch.setattr(WorkflowExecutor, "trusted_action", action)
    monkeypatch.setattr(WorkflowExecutor, "condition", condition)
    sequence = [(5, "normal", True, False), (3, "normal", True, False),
                (8, "hard", True, False)]
    for single in (False, True, False):
        editor.mode(single)
        if single:
            editor.change("teams", [9])
        seen.clear()
        user.start_plan()
        owner.service._thread.join(10)
        result = owner.service.state["result"]
        assert result["status"] == "completed", result
        assert result["all_tasks_succeeded"], result["items"]
        assert seen == ([(9, "normal", True, False)] if single else sequence)
        assert shared.read_json("mirror.settings", "team_order") == before

@pytest.mark.parametrize("owner", ["mirror_ui"], indirect=True)
def test_localization_entry(owner, monkeypatch):
    """通用设置中的汉化同步只更新映射，不启动工具箱。"""
    user = owner.user
    mirror = next(p.widget for p in user.business_pages if p.page_id == "mirror.settings")
    user.switchTo(user.general_settings)
    layout = user.general_settings.widget().layout()
    assert layout.indexOf(user.sharing_buttons[0].parentWidget()) < layout.indexOf(user.network_card)
    assert layout.indexOf(user.llc_sync.parentWidget()) > layout.indexOf(user.network_card)
    data = {"release": "2026122501", "gift_names": {"9771": "测试名称"}, "packs": {"1": {"zh": "示例"}}}
    monkeypatch.setattr(mirror, "localization_request", lambda: lambda: data)
    user.sync_localization()
    assert mirror._theme_packs._mapping == data
    assert "2026122501" in user.llc_info.text()


@pytest.mark.parametrize("owner", ["standalone"], indirect=True)
def test_plan_tasks_without_pages(owner):
    """无页面也能选择单次与计次任务，并冻结到序列。"""
    user = owner.user
    assert not user.business_pages
    assert user.current_supported == ("stamina", "repeat")
    assert not user.task_warning.text()
    editor = user.editor
    editor.mode(True)
    editor.select_item(0)
    assert editor.settings.isHidden() and editor.count.isHidden()
    assert user.plan_snapshot()["task_repetitions"] == {"stamina": 1, "repeat": 0}
    editor.select_item(1)
    editor.count.setValue(4)
    assert user.plan_snapshot()["task_repetitions"] == {"stamina": 0, "repeat": 4}
    editor.mode(False)
    editor.append("repeat")
    steps, pages = user.plan_snapshot()["_sequence"]
    assert [s["id"] for s in steps] == ["stamina", "repeat"]
    assert pages == {"stamina": (None, False), "repeat": (None, True)}
    from lalc.sequences import freeze_steps
    frozen = freeze_steps(steps, dict.fromkeys(user.current_supported, 0), {}, pages)
    assert [state.task_repetitions for state, _ in frozen] == [
        {"stamina": 1, "repeat": 0}, {"stamina": 0, "repeat": 4}]
    assert all(not state.settings and order is None for state, order in frozen)


def test_plan_task_overrides_legacy_page(tmp_path):
    """升级时允许旧 ID 和页面继续存在，单次语义由 Plan 决定。"""
    from types import SimpleNamespace
    task = dict(id="legacy", name="Run", show_task_count=False)
    ids = plan_task_ids(f'SUPPORTED_TASK_IDS = ["legacy"]\nPLAN_TASKS = [{task!r}]')
    assert ids == ("legacy",)
    store = UserSettings(tmp_path)
    store.save_task("legacy", True, 7)
    page = SimpleNamespace(tasks=[dict(task, show_task_count=True)])
    assert task_inputs([page], ids, store, [task]) == ({"legacy": 1}, {}, [])
    assert task_inputs([page], ids, store)[0] == {"legacy": 7}
    for invalid in ([task, task], [dict(task, id="limbus.network")], [dict(task, show_task_count=1)]):
        with pytest.raises(ValueError):
            plan_task_ids(f"PLAN_TASKS = {invalid!r}")
    with pytest.raises(ValueError):
        plan_task_ids("PLAN_TASKS = build_tasks()")
