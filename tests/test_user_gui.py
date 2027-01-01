"""覆盖双窗口共享、运行归属、配置可编辑、通知及跨进程唤起。

在项目根目录运行：
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/test_user_gui.py
"""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from lalc.application import StartError
from lalc.lifecycle import ApplicationLifecycle
from test_agent_repair import host_for


@pytest.fixture
def windows(tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication, QMessageBox
    from lalc.gui import GuiCoordinator
    monkeypatch.chdir(tmp_path)
    app = QApplication.instance() or QApplication([])
    host, _ = host_for(tmp_path)
    coordinator = GuiCoordinator(host.service, ApplicationLifecycle())
    coordinator.host = host
    user = coordinator.open_window()
    developer = coordinator.open_window(True)
    monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.Yes)
    yield app, coordinator, user, developer
    coordinator.bridge.close()
    host.service.shutdown()
    for window in (coordinator.user, coordinator.developer):
        if window:
            window.shutdown()
            window.close()
    app.processEvents()


def test_home_restores_control_without_opening_tools(windows, monkeypatch):
    """恢复传输、审批和首页的状态刷新不需要创建后台页面。"""
    app, owner, user, _ = windows
    remote = user.service.remote_mcp
    calls = []
    monkeypatch.setitem(remote.config, "transport", "stdio")
    monkeypatch.setattr(remote, "open", calls.append)
    monkeypatch.setattr(user, "launch", lambda start: start())
    app.processEvents()
    owner.refresh_agent()
    owner.render_state(user.service.ui_snapshot())
    assert calls == ["stdio"]
    assert remote.on_feedback == user.mcp_controller.feedback_requested.emit
    assert remote.on_page_preview == user.mcp_controller.page_preview_requested.emit
    assert remote.on_manifest_switch == user.mcp_controller.manifest_switch_requested.emit
    assert user.mcp_controller.stdio_toggle.isChecked()
    assert not user.agent_forms()
    assert all(page.widget() is None for page in (user.debug_page, user.general_settings, user.runtime_view))
    assert not {"log_dialog", "cleanup_dialog", "capture_page", "runtime_settings"} & vars(user).keys()


def test_user_pages_build_once_and_preserve_drafts(windows):
    """首次进入同步当前状态，二次进入复用表单，打开日志不创建数据管理。"""
    _, _, user, _ = windows
    home = user.pages.currentWidget()
    for page in (user.general_settings, user.runtime_view, user.debug_page):
        assert page.widget() is None
        user.switchTo(page)
        content = page.widget()
        assert content is not None
        if page is user.general_settings:
            user.steam_directory.setText("draft")
        user.switchTo(home)
        user.switchTo(page)
        assert page.widget() is content
    assert user.steam_directory.text() == "draft"
    assert user.remote_mcp_page.controller is user.mcp_controller
    assert user.agent_forms() == (user.runtime_settings,)
    assert "log_dialog" not in vars(user)
    user.open_log()
    assert user.log_dialog.isVisible() and "cleanup_dialog" not in vars(user)
    user.log_dialog.close()


def test_general_settings_sharing_buttons_are_import_then_export_in_one_row(windows, monkeypatch):
    from PySide6.QtWidgets import QHBoxLayout
    from lalc.i18n import tr

    _, _, user, _ = windows
    import_button, export_button = user.sharing_buttons
    assert [button.text() for button in user.sharing_buttons] == [tr('Import…'), tr('Export…')]
    card = import_button.parentWidget().layout()
    row = card.itemAt(card.count() - 1).layout()
    assert isinstance(row, QHBoxLayout)
    assert [row.itemAt(index).widget() for index in range(row.count())] == [import_button, export_button]
    calls = []
    monkeypatch.setattr(user, 'open_sharing', calls.append)
    import_button.click()
    export_button.click()
    assert calls == [False, True]


def test_capture_backend_preference(windows):
    from lalc.application_settings import load_application_settings
    _, owner, user, _ = windows
    choice = user.capture_backend_choice
    assert choice.currentData() == "auto"
    for mode in ("PrintWindow", "WGC", "auto"):
        choice.setCurrentIndex(choice.findData(mode))
        choice.activated.emit(choice.currentIndex())
        assert load_application_settings(owner.service.data_root)["capture_backend"] == mode


def test_general_settings_saves_ocr_backend_and_restores_selection_on_write_error(windows, monkeypatch):
    from lalc import gui
    from lalc.application_settings import load_application_settings
    from lalc.i18n import tr

    _, owner, user, _ = windows
    ocr = owner.service.ocr_service
    ocr.automatic_backend = None
    user.refresh_ocr_backend()
    assert user.ocr_backend_choice.currentData() == "system"
    assert user.ocr_backend_status.text() == tr("Checking GPU support…")
    monkeypatch.setattr(ocr, "prepare_startup", lambda: setattr(ocr, "automatic_backend", "cpu"))
    owner.start_ocr_check()
    owner.ocr_check_thread.join()
    owner.bridge.flush()
    assert user.ocr_backend_choice.currentData() == "system"
    assert user.ocr_backend_status.text() == tr("Automatically selected {0}.").format("CPU")
    assert "ocr_backend" not in load_application_settings(owner.service.data_root)

    choice = user.ocr_backend_choice
    choice.setCurrentIndex(choice.findData("directml"))
    choice.activated.emit(choice.currentIndex())
    owner.render_state(owner.service.status)
    assert choice.currentData() == "directml"
    assert load_application_settings(owner.service.data_root)["ocr_backend"] == "directml"

    ocr._directml_warning = "DirectML is unavailable; OCR is using CPU."
    owner.render_state(owner.service.status)
    assert choice.currentData() == "directml"
    assert user.ocr_backend_status.text() == tr(
        "The current ONNX Runtime does not provide DirectML. OCR switched to CPU.")

    choice.setCurrentIndex(choice.findData("cpu"))
    choice.activated.emit(choice.currentIndex())
    assert user.ocr_backend_status.isHidden()
    choice.setCurrentIndex(choice.findData("directml"))
    choice.activated.emit(choice.currentIndex())

    def reject(*args):
        raise OSError("settings write failed")

    monkeypatch.setattr(gui, "save_application_setting", reject)
    monkeypatch.setattr(user, "_interact", lambda action: pytest.raises(OSError, action))
    choice.setCurrentIndex(choice.findData("cpu"))
    choice.activated.emit(choice.currentIndex())
    assert choice.currentData() == "directml"


def test_application_settings_align_controls_and_stack_when_narrow(windows):
    from PySide6.QtWidgets import QBoxLayout

    app, _, user, _ = windows
    controls = [user.appearance_choice, user.language_choice, user.ocr_backend_choice, user.input_idle_seconds]
    rows = [control.parentWidget() for control in controls]
    assert len({control.width() for control in controls}) == 1
    for row in rows:
        # 脱离设置页约束，实际调整行宽以覆盖窄屏布局。
        row.setParent(None)
        row.resize(520, 80)
        row.show()
        app.processEvents()
        assert row.layout().direction() == QBoxLayout.Direction.LeftToRight
        row.resize(360, 100)
        app.processEvents()
        assert row.layout().direction() == QBoxLayout.Direction.TopToBottom
        row.close()


def test_general_settings_switches_live_and_restores_saved_theme(windows, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPalette
    from qfluentwidgets import Theme, qconfig

    from lalc.appearance import DARK_WINDOW
    from lalc.application_settings import load_application_settings

    app, owner, user, developer = windows
    root = owner.service.data_root
    assert user.appearance_choice.currentData() == 'system'
    assert user.input_idle_seconds.value() == 5
    assert (user.input_idle_seconds.minimum(), user.input_idle_seconds.maximum()) == (1, 120)
    developer.repair_page.chat.add_message('Agent', 'Readable in both themes')
    user.appearance_choice.setCurrentIndex(user.appearance_choice.findData('dark'))
    assert qconfig.theme is Theme.DARK
    assert app.palette().color(QPalette.ColorRole.Window).lightness() < 128
    assert {window.backgroundColor.name() for window in (user, developer)} == {DARK_WINDOW}
    assert '#edf2f8' in developer.repair_page.chat.toHtml()
    user.input_idle_seconds.setValue(10)
    assert load_application_settings(root) == {'appearance': 'dark', 'input_idle_seconds': 10}

    user.close()
    user = owner.open_window()
    assert user.appearance_choice.currentData() == 'dark'
    assert user.input_idle_seconds.value() == 10
    assert user.backgroundColor.name() == DARK_WINDOW
    app.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Light)
    assert qconfig.theme is Theme.DARK

    user.appearance_choice.setCurrentIndex(user.appearance_choice.findData('system'))
    app.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Dark)
    assert qconfig.theme is Theme.DARK
    app.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Light)
    assert qconfig.theme is Theme.LIGHT

    def fail(*_):
        raise OSError('disk failure')

    with monkeypatch.context() as patch:
        patch.setattr('lalc.application_settings.atomic_write_json', fail)
        user.appearance_choice.blockSignals(True)
        user.appearance_choice.setCurrentIndex(user.appearance_choice.findData('dark'))
        user.appearance_choice.blockSignals(False)
        with pytest.raises(OSError, match='disk failure'):
            user.save_appearance()
        assert user.appearance_choice.currentData() == 'system'
        assert qconfig.theme is Theme.LIGHT


def test_developer_background_stays_dark_after_mica_animation(windows, monkeypatch):
    from PySide6.QtTest import QTest
    from lalc.appearance import DARK_WINDOW

    _, _, user, developer = windows

    def set_mica(enabled):
        # 替代 Win11 材质开关，沿用 Fluent 对窗口背景的实际处理。
        developer._isMicaEnabled = enabled
        developer.setBackgroundColor(developer._normalBackgroundColor())

    monkeypatch.setattr(developer.windowEffect, 'setMicaEffect', lambda *_: None)
    monkeypatch.setattr(developer, 'setMicaEffectEnabled', set_mica)
    set_mica(True)

    user.appearance_choice.setCurrentIndex(user.appearance_choice.findData('dark'))
    QTest.qWait(developer.backgroundColorAni.duration() + 40)

    assert not developer.isMicaEffectEnabled()
    assert developer.backgroundColor.name() == DARK_WINDOW
    assert developer.backgroundColor.alpha() == 255

    user.appearance_choice.setCurrentIndex(user.appearance_choice.findData('light'))
    QTest.qWait(developer.backgroundColorAni.duration() + 40)

    assert developer.isMicaEffectEnabled()
    assert developer.backgroundColor.alpha() == 0


def test_shared_windows_and_independent_idle_close(windows):
    from qfluentwidgets import FluentWindow
    app, owner, user, developer = windows
    assert isinstance(user, FluentWindow) and isinstance(developer, FluentWindow)
    assert user.service is developer.service and user.host is developer.host
    assert owner.open_window(True) is developer
    assert user.pages.widget(0).objectName() == 'dashboard'
    pages = {developer.pages.widget(i).objectName() for i in range(developer.pages.count())}
    assert pages == {"developer-workbench", "developer-tests"}
    assert user.runtime_settings.provider.count() == developer.repair_page.service_picker.count() == 3
    developer.case_page.refresh()
    assert developer.case_page.target.count() >= 1
    assert [user.debug_stack.widget(i).objectName() for i in range(3)] == [
        "developer-capture", "developer-recognition", "developer-remote-mcp"]
    assert developer.close()
    assert owner.developer is None and owner.user is user
    assert owner.open_window(True) is not developer


def test_steam_directory_validates_before_save_and_uses_shared_config(windows, tmp_path, monkeypatch):
    """User GUI 设置与自动缓存共用文件，坏目录不能覆盖已保存地址。"""
    from PySide6.QtWidgets import QFileDialog
    from test_game_version import steam_install
    from lalc import game_version
    _, _, user, _ = windows
    root = tmp_path / 'Steam'
    steam_install(root)
    monkeypatch.setattr(game_version, 'read_game_version', lambda _: '1.118.0')
    monkeypatch.setattr(QFileDialog, 'getExistingDirectory', lambda *_: str(root))
    user.choose_steam_directory()
    assert user.steam_directory.text() == str(root)
    assert game_version.load_steam_root(user.service.data_root) is None
    user.save_steam_directory()
    assert game_version.load_steam_root(user.service.data_root) == str(root)
    user.steam_directory.setText(str(tmp_path / 'missing'))
    with pytest.raises((OSError, ValueError)):
        user.save_steam_directory()
    assert game_version.load_steam_root(user.service.data_root) == str(root)


@pytest.mark.parametrize('packaged, has_agent, expected', [
    (True, True, 'Bundled with Agent'),
    (True, False, 'Without bundled Agent'),
    (False, True, 'Running from source'),
])
def test_framework_build_type_in_version_card(windows, tmp_path, monkeypatch, packaged, has_agent, expected):
    from PySide6.QtWidgets import QLabel, QWidget
    from lalc.i18n import tr

    _, owner, user, _ = windows
    assert user.close()
    monkeypatch.setattr(sys, 'frozen', packaged, raising=False)
    monkeypatch.setattr(sys, 'executable', str(tmp_path / 'LALC.exe'))
    if has_agent:
        (tmp_path / 'agent').mkdir()
        (tmp_path / 'pi').mkdir(exist_ok=True)
        (tmp_path / 'pi' / 'pi.exe').touch()

    reopened = owner.open_window()
    card = reopened.findChild(QWidget, 'version-updates')
    assert tr('Build type: {0}').format(tr(expected)) in [label.text() for label in card.findChildren(QLabel)]
    if not packaged:
        assert not reopened.can_install_update


def test_framework_release_checks_require_two_user_actions_to_install(windows, tmp_path, monkeypatch):
    from lalc import framework_update as update

    _, owner, user, _ = windows
    user.can_install_update = True
    user.framework_build = {"version": "6.0.0"}
    package = update.Package((6, 0, 1), "https://github.example/package", "0" * 64)
    events = []
    workspace = tmp_path / "prepared"
    monkeypatch.setattr(update, "prepare_update", lambda *args: events.append("download") or workspace)
    monkeypatch.setattr(update, "hand_off_update", lambda path, gui: events.append((path, gui)))
    monkeypatch.setattr(user, "launch", lambda operation, done: done(operation()))
    monkeypatch.setattr(owner, "request_reload", lambda restart: restart(("user", "developer")))

    user.show_framework_releases(update.ReleaseStatus("## Release notes\n\n- New version", package, None))
    assert "Release notes" in user.announcement.toPlainText() and "New version" in user.announcement.toPlainText()
    assert user.update_button.isEnabled() and not events
    user.update_button.click()
    assert events == ["download"] and user.update_workspace == workspace
    user.update_button.click()
    assert events == ["download", (workspace, ("user", "developer"))]


def test_announcement_explains_failure_and_displays_public_release_fallback(windows):
    from lalc.framework_update import ReleaseStatus
    from lalc.i18n import tr

    _, _, user, _ = windows
    user.show_framework_releases(ReleaseStatus(None, None, None))
    assert user.announcement.placeholderText() == tr("Could not load the GitHub release announcement.")
    user.show_framework_releases(ReleaseStatus("<h2>Latest release</h2><p>Release notes</p>", None, None, True))
    assert "Latest release\nRelease notes" == user.announcement.toPlainText()


def test_framework_compares_release_version_without_an_installable_package(windows):
    from lalc.framework_update import ReleaseStatus
    from lalc.i18n import tr

    _, _, user, _ = windows
    user.can_install_update = True
    user.framework_build = {"version": "6.0.0"}
    user.show_framework_releases(ReleaseStatus("Legacy announcement", None, None, github_version=(5, 0, 0)))
    assert user.framework_status.text() == tr("The installed version is newer than the latest published version ({0}).").format("5.0.0")
    assert not user.update_button.isEnabled()
    user.show_framework_releases(ReleaseStatus("New announcement", None, None, github_version=(6, 0, 1)))
    assert user.framework_status.text() == tr("Latest published version: {0}. A verified download is unavailable.").format("6.0.1")
    assert not user.update_button.isEnabled()


def test_without_agent_can_update_to_a_newer_mirror_version_with_cdk(windows):
    from lalc.framework_update import Package, ReleaseStatus

    _, _, user, _ = windows
    user.framework_variant = "without-agent"
    user.framework_build = {"version": "6.0.0"}
    user.can_install_update = True
    github = Package((6, 0, 1), "https://github.test/package", "a" * 64)
    result = ReleaseStatus("News", github, (6, 0, 2))
    user.show_framework_releases(result)
    assert user.framework_target is None
    user.mirror_cdk_saved = True
    user.show_framework_releases(result)
    assert user.framework_target == (6, 0, 2)
    assert user.update_button.isEnabled()


def test_current_framework_and_unseen_resource_are_independent(windows):
    from datetime import datetime
    from lalc.default_resources import record_viewed_resource
    from lalc.framework_update import ReleaseStatus, ResourceRelease
    from lalc.i18n import tr

    _, _, user, _ = windows
    resource = ResourceRelease("default-resources-20261123T143000Z.zip", "https://example.test/resource", "a" * 64, 10,
                               datetime.fromisoformat("2026-11-23T14:30:00Z"), datetime.fromisoformat("2026-11-23T14:30:00Z"))
    user.framework_build = {"version": "6.0.0"}
    status = ReleaseStatus("News", None, None, github_version=(6, 0, 0), resource=resource, resources_checked=True)
    user.show_framework_releases(status)
    assert user.framework_status.text() == tr("The framework is up to date.")
    assert user.update_button.isEnabled()
    assert user.framework_update_badge.isHidden()
    assert not user.resource_update_badge.isHidden()
    assert user.resource_button.isEnabled() and user.resource_button.text() == tr("Download and preview")
    record_viewed_resource(user.service.data_root, resource)
    user.show_framework_releases(status)
    assert user.resource_button.isHidden() and not user.resource_update_badge.isHidden()
    assert user.resource_preview_again.text() == tr("Preview again")
    assert not user.resource_preview_again.isHidden()


def test_mirror_only_resource_reflects_cdk_without_another_check(windows):
    from datetime import datetime
    from lalc.framework_update import ReleaseStatus, ResourceRelease
    from lalc.i18n import tr

    _, _, user, _ = windows
    exported = datetime.fromisoformat("2026-11-23T14:30:00Z")
    resource = ResourceRelease("default-resources-20261123T143000Z.zip", "", "", 0, exported, exported)
    status = ReleaseStatus("News", None, None, resource=resource, resources_checked=True, resource_mirror=exported)
    user.mirror_cdk_saved = False
    user.show_framework_releases(status)
    assert not user.resource_button.isEnabled()
    assert user.resource_status.text() == tr('Latest resource package: {0}\nGitHub unavailable; set a MirrorChyan CDK to download.').format(
        exported.astimezone().strftime('%Y-%m-%d %H:%M:%S'))
    user.mirror_cdk_saved = True
    user.show_framework_releases(status)
    assert user.resource_button.isEnabled()


def test_debug_and_tool_windows(windows):
    app, owner, user, developer = windows
    user.switchTo(user.debug_page)
    user.debug_tabs.widget("developer-recognition").click()
    assert user.debug_stack.currentWidget() is user.recognition_page
    user.debug_tabs.widget("developer-remote-mcp").click()
    assert user.debug_stack.currentWidget() is user.remote_mcp_page
    user.switchTo(user.general_settings)
    assert user.limit_logs.isChecked()
    assert user.general_settings.isAncestorOf(user.export_logs)
    assert user.debug_page.isAncestorOf(user.logs_button)
    user.logs_button.click()
    assert user.log_dialog.isVisible() and user.log_stack.currentWidget() is user.log_page
    user.log_dialog.close()
    user.navigationInterface.widget("disclaimer").clicked.emit(True)
    assert user.disclaimer_dialog.isVisible()
    user.agent_status.click()
    assert owner.developer is developer and developer.isVisible()


def test_legacy_avatar_and_external_navigation(windows, monkeypatch):
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QToolButton, QWidget
    from qfluentwidgets import MessageBox, NavigationAvatarWidget
    from lalc.framework_update import QUARK_SHARE_URL, REPOSITORY_URL
    from lalc.i18n import tr

    _, _, user, _ = windows
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    avatar = user.navigationInterface.widget("author-avatar")
    assert isinstance(avatar, NavigationAvatarWidget) and avatar.name == "陆爻齐-LuYaoQi"
    assert "github-repository" not in user.navigationInterface.panel.items
    card = user.findChild(QWidget, 'version-updates')
    shortcuts = [card.findChild(QToolButton, key) for key in ("quark-drive", "github-repository")]
    assert card.isAncestorOf(user.mirror_settings_button)
    assert [widget.objectName() for widget in shortcuts] == ['quark-drive', 'github-repository']
    assert shortcuts[0].toolTip() == tr('Quark Drive')
    shortcuts[0].click()
    shortcuts[1].click()
    assert opened == [QUARK_SHARE_URL, REPOSITORY_URL]
    avatar.clicked.emit(True)
    dialog = user.findChild(MessageBox)
    assert dialog.isVisible()
    dialog.yesButton.click()
    assert opened == [QUARK_SHARE_URL, REPOSITORY_URL, REPOSITORY_URL]
    user.navigationInterface.widget("discord").clicked.emit(True)
    assert opened[-1] == "https://discord.gg/bVzCuBU4bC"


def test_mirror_cdk_can_be_saved_before_download_channel_is_configured(windows, monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QDialogButtonBox, QLineEdit
    from qfluentwidgets import HyperlinkButton
    from lalc import agent_settings, framework_update, gui
    from lalc.i18n import tr

    app, owner, user, _ = windows
    assert user.close()
    monkeypatch.setattr(gui, "sys", SimpleNamespace(platform="win32", executable=sys.executable))
    monkeypatch.setattr(framework_update, "installed_build", lambda: {"version": "6.0.0"})
    monkeypatch.setattr(agent_settings, "dpapi", lambda value: b"encrypted:" + value[::-1])
    user = owner.open_window()
    shortcut = user.mirror_settings_button
    path = agent_settings.secret_path(user.service.data_root, framework_update.CDK_SECRET)
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    assert shortcut.toolTip() == tr('MirrorChyan CDK: not set')
    assert shortcut.text() == tr('Set up MirrorChyan')
    assert not shortcut.icon().isNull() and not user.clear_cdk_button.isEnabled()
    assert not user.mirror_cdk_row.findChildren(QLineEdit)
    shortcut.click()
    app.processEvents()
    assert user.pages.currentWidget() is user.general_settings
    user.mirror_cdk_row.findChild(HyperlinkButton).click()
    assert opened == [framework_update.MIRROR_PROJECT_URL]

    user.set_cdk_button.click()
    dialog = user.mirror_cdk_row.findChild(gui.SecretInputDialog)
    assert dialog.editor.echoMode() == QLineEdit.EchoMode.Password
    buttons = dialog.findChild(QDialogButtonBox)
    save = buttons.button(QDialogButtonBox.StandardButton.Save)
    dialog.editor.setText("  ")
    assert not save.isEnabled()
    buttons.accepted.emit()
    assert not path.exists()
    dialog.editor.setText("  sample-cdk  ")
    save.click()
    assert path.read_bytes() == b"encrypted:kdc-elpmas"
    assert shortcut.toolTip() == tr('MirrorChyan CDK: set')
    assert shortcut.text() == tr('MirrorChyan · CDK saved')
    app.processEvents()

    for cancel in ("reject", "close"):
        user.set_cdk_button.click()
        dialog = next(item for item in user.mirror_cdk_row.findChildren(gui.SecretInputDialog) if item.isVisible())
        assert dialog.editor.text() == ""
        dialog.editor.setText("unsaved")
        getattr(dialog, cancel)()
        app.processEvents()
        assert path.read_bytes() == b"encrypted:kdc-elpmas"
    assert user.close()
    user = owner.open_window()
    assert user.mirror_settings_button.toolTip() == tr('MirrorChyan CDK: set')
    user.clear_cdk_button.click()
    assert not path.exists()
    assert user.mirror_settings_button.toolTip() == tr('MirrorChyan CDK: not set')


def test_default_resources_prompt_only_imports_on_confirmation(windows, tmp_path, monkeypatch):
    from contextlib import nullcontext
    from PySide6.QtWidgets import QMessageBox
    from lalc import default_resources, sharing, sharing_gui

    _, _, user, _ = windows
    path = tmp_path / "default-resources.zip"
    path.touch()
    calls = []
    monkeypatch.setattr(default_resources, "bundled_names", lambda *_: ["主题包配置"])
    monkeypatch.setattr(default_resources, "bundled_default_resources", lambda: path)
    monkeypatch.setattr(default_resources, "is_empty_for_default_resources", lambda _: True)
    monkeypatch.setattr(default_resources, "import_default_resources", lambda manager, path: calls.append(path))
    monkeypatch.setattr(sharing, "sharing_activity", lambda _: nullcontext())
    monkeypatch.setattr(sharing_gui, "sharing_task", lambda _, operation, **kwargs: operation())
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)

    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    user.prompt_default_resources()
    assert not calls
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    user.prompt_default_resources()
    assert calls == [path]


@pytest.mark.parametrize("frozen", [False, True])
def test_application_and_both_windows_use_shipped_icon(tmp_path, monkeypatch, frozen):
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication
    import lalc.gui as gui
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    previous = app.windowIcon()
    icon_path = Path(__file__).parents[1] / "MagicAndWonder.ico"
    expected = QIcon(str(icon_path)).pixmap(32, 32).toImage()
    assert not expected.isNull()
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    if frozen:
        packaged = tmp_path / "_internal/lalc"
        packaged.mkdir(parents=True)
        (packaged / "MagicAndWonder.ico").write_bytes(icon_path.read_bytes())
        monkeypatch.setattr(gui, "__file__", str(packaged / "gui.py"))
    monkeypatch.chdir(tmp_path)
    host, _ = host_for(tmp_path)
    owner = gui.GuiCoordinator(host.service, ApplicationLifecycle())
    try:
        for window in (owner.open_window(), owner.open_window(True)):
            assert window.windowIcon().pixmap(32, 32).toImage() == expected
            assert not window.titleBar.iconLabel.pixmap().isNull()
        assert app.windowIcon().pixmap(32, 32).toImage() == expected
    finally:
        owner.shutdown()
        for window in (owner.user, owner.developer):
            if window:
                window.close()
        app.processEvents()
        app.setWindowIcon(previous)


def test_local_mcp_prompt(windows, monkeypatch):
    """复制提示词时保留开关状态，并覆盖源码与打包版启动方式。"""
    from PySide6.QtWidgets import QApplication
    from lalc.mcp_clients import local_agent_prompt
    user = windows[2]
    switch = user.remote_mcp_page.stdio_toggle
    before = switch.isChecked()
    user.copy_local_mcp_prompt.click()
    text = QApplication.clipboard().text()
    assert all(word in text for word in ("lalc.mcp_stdio", "mcp_acquire", "mcp_release", "validate_and_publish"))
    assert switch.isChecked() == before
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert "LALC-console.exe" in local_agent_prompt(True)
    assert "--mcp-stdio" in local_agent_prompt()


def test_fluent_navigation_keeps_fixed_routes_and_always_visible_task_scrollbar(windows):
    from PySide6.QtCore import Qt
    _, _, user, developer = windows
    assert [user.pages.widget(i).objectName() for i in range(2)] == ["dashboard", "developer-debug"]
    assert user.pages.widget(2) is user.runtime_view
    assert user.pages.widget(3) is user.general_settings
    from lalc.gui import ApplicationSettingRow
    assert isinstance(user.language_choice.parentWidget(), ApplicationSettingRow)
    assert user.mirror_cdk_row.parentWidget().objectName() == "mirror-settings"
    assert user.general_settings.isAncestorOf(user.remote_mcp_page.stdio_toggle)
    user.switchTo(user.general_settings)
    assert user.pages.currentWidget() is user.general_settings
    assert not user.pages.isAnimationEnabled()
    assert user.task_scroll.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOn
    developer.open_agent_config()
    assert user.pages.currentWidget() is user.runtime_view
    assert not developer.pages.isAnimationEnabled()


def test_empty_navigation_groups_expand_and_compact_without_extra_pages(windows):
    """空业务分组也保留；展开有标题，收起只保留原生分隔线及页面图标。"""
    from PySide6.QtTest import QTest
    from qfluentwidgets import FluentIcon, NavigationItemHeader, NavigationSeparator, NavigationDisplayMode
    app, _, user, developer = windows
    panel = user.navigationInterface.panel
    widgets = [panel.topLayout.itemAt(i).widget() for i in range(panel.topLayout.count())][2:]
    assert len(widgets) == 7
    general, dashboard, debug, repair, settings, separator, workflow = widgets
    assert isinstance(general, NavigationItemHeader) and general.text() == "通用"
    assert isinstance(workflow, NavigationItemHeader) and workflow.text() == "业务设置"
    assert isinstance(separator, NavigationSeparator)
    assert dashboard._icon == FluentIcon.HOME and settings._icon == FluentIcon.SETTING
    assert debug._icon == FluentIcon.CODE
    assert panel.displayMode == NavigationDisplayMode.EXPAND
    assert user.pages.count() == 4 and not user.business_pages
    assert not developer.navigationInterface.findChildren(NavigationItemHeader)
    assert panel.expandWidth == 220
    def wait_headers(expanded):
        # 离屏启动首帧可能较慢，等待实际动画状态。
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if all((header.height() > 0) == expanded for header in (general, workflow)):
                return
            QTest.qWait(20)
        pytest.fail("Navigation headers did not finish changing visibility")

    user.navigationInterface.expand(useAni=False)
    wait_headers(True)
    assert separator.isVisible()
    panel.collapse()
    QTest.qWait(400)
    wait_headers(False)
    assert separator.isVisible() and separator.width() == 48
    assert dashboard.isCompacted and settings.isCompacted
    user.resize(700, 800)
    app.processEvents()
    user.navigationInterface.expand(useAni=False)
    wait_headers(True)
    assert panel.displayMode == NavigationDisplayMode.MENU
    assert separator.isVisible() and panel.expandWidth == 220


def test_data_maintenance_date_selection_and_confirmation(windows, monkeypatch):
    """日期筛选包含当天，只有确认后才删除并保存摘要。"""
    from datetime import datetime
    from threading import Event
    from PySide6.QtCore import QDate
    from lalc.data_maintenance_gui import CleanupDialog
    from test_data_maintenance import trace

    app, _, user, _ = windows
    root = user.service.data_root
    path = trace(root, 7, 'manifest', [])
    page = user.log_cleanup
    size_ready = Event()
    log_sizes = page.data.log_sizes

    def delayed_sizes(rows, **options):
        size_ready.wait(5)
        return log_sizes(rows, **options)

    monkeypatch.setattr(page.data, 'log_sizes', delayed_sizes)
    user.logs_button.click()
    user.log_tabs.widget("cleanup").click()

    def wait_until(test):
        deadline = time.monotonic() + 3
        while not test() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert test(), page.note.text()

    wait_until(lambda: page.table.rowCount() == 1)
    assert page.table.item(0, 5).text() == '—'
    page.open_details(0, 6)
    wait_until(lambda: user.log_page.selected_key == 7)
    assert user.log_dialog.isVisible()
    user.log_dialog.close()
    user.logs_button.click()
    user.log_tabs.widget("cleanup").click()
    wait_until(lambda: page.table.rowCount() == 1)
    day = QDate(datetime.fromisoformat('2026-11-11T12:00:00+00:00').astimezone().date())
    page.start.setDate(day.addDays(1))
    assert page.table.rowCount() == 0
    page.start.setDate(day)
    page.end.setDate(day)
    assert page.table.rowCount() == 1
    page.select_all.click()
    assert page.preview_button.isEnabled()
    decisions = iter([False, True])
    monkeypatch.setattr(CleanupDialog, 'exec', lambda self: next(decisions))
    page.preview_button.click()
    wait_until(lambda: not page.previewing)
    assert path.exists()
    assert page.table.item(0, 5).text() == '—'
    size_ready.set()
    wait_until(lambda: page.table.item(0, 5).text() != '—')
    assert page.selected == {7} and page.preview_button.isEnabled()
    page.preview_button.click()
    wait_until(lambda: not path.exists() and not user.jobs and not page.loading)
    assert page.table.rowCount() == 0
    assert (root / 'run-usage/7.json').is_file()


def test_data_maintenance_cache_shortcuts_and_scroll(windows, monkeypatch):
    """缓存跨标签复用，首批外的匹配项也能被快捷键选中。"""
    from collections import Counter
    from datetime import UTC, datetime, timedelta
    from threading import Event
    from PySide6.QtCore import QDate, Qt
    from lalc import data_maintenance_gui

    app, _, user, _ = windows
    page = user.log_cleanup
    now = datetime.now(UTC)
    recent, old = now - timedelta(hours=2), now - timedelta(days=4)
    boundary = now - timedelta(days=3)

    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz):
            return now.astimezone(tz)

    monkeypatch.setattr(data_maintenance_gui, 'datetime', FrozenClock)
    reads = Counter()
    listing_ready = Event()
    logs = [dict(key=key, run_id=key, date=recent if key < 3 else boundary if key == 3 else old,
                 imported=False, size=None, status='success') for key in range(1, 61)]

    def manifest(key, published, last, *, default=False, latest=False):
        return dict(key=key, date=published, last=last, count=1 if last else None, default=default,
                    latest=latest, notes='', members=(), file_date=False)

    versions = [manifest('protected', old, old, default=True), manifest('latest', recent, None, latest=True),
                manifest('used recently', old, recent), manifest('used long ago', old, old),
                manifest('never used', old, None)]
    assets = [dict(key=key, count=1, size=10, last=stamp)
              for key, stamp in [('recent', recent), ('old', old), ('unknown', None)]]
    components = [dict(key='sha256:' + char * 64, name=char, role='step', count=None, last=None,
                       references=refs) for char, refs in [('a', 0), ('b', 1)]]

    def inventory(category, *, with_usage=True):
        reads[category, with_usage] += 1
        if category == 'logs':
            listing_ready.wait(5)
        rows = {'logs': logs, 'manifests': versions, 'assets': assets, 'components': components}[category]
        return [{**row, **({'last': None} if category == 'manifests' and not with_usage else {})} for row in rows], 0

    def wait_until(test):
        deadline = time.monotonic() + 3
        while not test() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert test(), page.note.text()

    monkeypatch.setattr(page.data, 'inventory', inventory)
    monkeypatch.setattr(page.data, 'log_sizes', lambda rows, **_: {row['key']: 10 for row in rows})
    user.logs_button.click()
    user.log_tabs.widget("cleanup").click()
    assert page.loading_card.isVisible()
    assert '正在加载运行日志' in page.loading_title.text() and page.end.date == QDate.currentDate()
    assert not page.start.date.isValid()
    page.switch_category('manifests')
    listing_ready.set()
    wait_until(lambda: page.quick_select.isEnabled())
    page.quick_select.click()
    assert page.selected == {'used long ago', 'never used'}
    page.switch_category('logs')
    wait_until(lambda: page.table.rowCount() == 50 and page.table.item(0, 5).text() != '—')
    page.quick_select.click()
    assert page.selected == set(range(4, 61))
    app.processEvents()
    bar = page.table.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum())
    assert page.table.rowCount() == 60
    assert page.table.item(59, 0).checkState() == Qt.CheckState.Checked
    page.switch_category('components')
    wait_until(lambda: page.inventory.step == '')
    page.quick_select.click()
    assert page.selected == {'sha256:' + 'a' * 64} and page.preview_button.isEnabled()
    page.switch_category('assets')
    wait_until(lambda: page.table.rowCount() == 3)
    assert [row['key'] for row in page.filtered] == ['recent', 'old', 'unknown']
    page.filter.setCurrentIndex(1)
    assert [row['key'] for row in page.filtered] == ['old', 'recent', 'unknown']
    page.switch_category('manifests')
    page.switch_category('logs')
    assert reads['logs', False] == reads['manifests', False] == reads['manifests', True] == 1
    page.refresh()
    wait_until(lambda: not page.inventory.step)
    assert reads['logs', False] == 2


def test_native_owned_modal_keeps_other_fluent_window_editable(windows):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from qfluentwidgets import MessageBox
    app, _, user, developer = windows
    if app.platformName() == "offscreen":
        pytest.skip("原生焦点验收需要真实图形会话，不用 offscreen 代替")
    dialog = MessageBox("窗口范围", "仅阻塞所属 User 窗口", user)
    dialog.setWindowModality(Qt.WindowModality.WindowModal)
    dialog.show()
    try:
        developer.activateWindow()
        developer.repair_page.message.setFocus()
        QTest.qWait(150)
        assert app.focusWidget() is developer.repair_page.message
    finally:
        dialog.accept()
        QTest.qWait(150)


def test_user_run_blocks_developer_activity_but_allows_settings_and_idle_close(windows, monkeypatch):
    app, owner, user, developer = windows
    entered, release = threading.Event(), threading.Event()
    def session():
        entered.set()
        assert release.wait(4)
    monkeypatch.setattr(user.service, '_start_session', session)
    try:
        user.start_plan()
        assert entered.wait(2)
        app.processEvents()
        assert user.trial_dialog is not None
        assert not user.capture_page.capture_button.isEnabled()
        assert user.runtime_settings.url.isEnabled()
        user.runtime_settings.url.setText('http://saved-for-next-round/v1')
        with pytest.raises(StartError):
            developer.host.capture()
        assert developer.close()
        assert not user.service._gate.stopped
        user.service.pause()
        with pytest.raises(StartError):
            developer.host.initialize(None, replace=True)
        user.service.resume()
    finally:
        release.set()
    user.service.wait_for(lambda state: state['phase'] == 'finished')
    app.processEvents()
    user.render_state(user.service.state)
    assert user.trial_dialog is None
    assert user.notifications.messages.count() == 1


def test_agent_activity_blocks_user_start_but_not_navigation_or_settings(windows):
    app, owner, user, developer = windows
    with user.service.activity('Agent'):
        app.processEvents()
        owner.render_state(user.service.state)
        assert not user.start_button.isEnabled()
        with pytest.raises(StartError):
            user.start_plan()
        user.switchTo(user.general_settings)
        assert user.pages.currentWidget() is user.general_settings and user.pages.isEnabled()
        assert user.close()
        assert owner.user is None and owner.developer is developer
        assert developer.service.state['activity'] == 'Agent'


def test_owner_close_cancels_waits_and_cancelled_confirmation_keeps_window(windows, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    app, owner, user, developer = windows
    entered, release = threading.Event(), threading.Event()
    def session():
        entered.set()
        assert release.wait(4)
    monkeypatch.setattr(user.service, '_start_session', session)
    try:
        user.start_plan()
        assert entered.wait(2)
        monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.No)
        assert not user.close() and not user.closing
        assert not user.service._gate.stopped
        monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.Yes)
        assert not user.close() and user.closing
        assert user.service._gate.stopped and owner.user is user
    finally:
        release.set()
    user.service.wait_for(lambda state: state['phase'] == 'finished')
    app.processEvents()
    user._finish_close()
    assert owner.user is None and owner.developer is developer


def test_notifications_coexist_and_require_manual_dismissal(windows):
    app, _, user, _ = windows
    user.notifications.notify('第一条')
    user.notifications.notify('第二条')
    app.processEvents()
    assert user.notifications.messages.count() == 2
    newest, previous = user.notifications.cards
    assert newest.isVisible() and not previous.isVisible()
    assert newest.badge.text() == '2'
    newest.close_button.click()
    from PySide6.QtCore import QCoreApplication, QEvent
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert user.notifications.messages.count() == 1


def test_gui_request_is_forwarded_across_real_processes(tmp_path):
    import socket
    probe = socket.socket(socket.AF_UNIX) if hasattr(socket, "AF_UNIX") else None
    if probe is not None:
        try:
            import tempfile
            probe_path = Path(tempfile.gettempdir()) / f"lalc-ipc-probe-{os.getpid()}"
            probe.bind(str(probe_path))
        except PermissionError:
            pytest.skip('当前执行环境禁止本地 IPC；单独在允许 IPC 的环境运行此真实进程测试')
        finally:
            probe.close()
            probe_path.unlink(missing_ok=True)
    ready, received = tmp_path / 'ready', tmp_path / 'received' 
    script = '''
import sys
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from lalc.gui_instance import GuiInstance
app = QApplication([])
instance = GuiInstance()
assert instance.forward(False) is False
instance.listen(lambda developer: Path(sys.argv[2]).write_text(str(developer)))
Path(sys.argv[1]).touch()
QTimer.singleShot(10000, app.quit)
try:
    app.exec()
finally:
    instance.close()
'''
    env = {**os.environ, 'HOME': str(tmp_path), 'USERPROFILE': str(tmp_path), 'QT_QPA_PLATFORM': 'cocoa' if sys.platform == 'darwin' else 'offscreen'}
    process = subprocess.Popen([sys.executable, '-c', script, str(ready), str(received)], env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        until = time.monotonic() + 5
        while not ready.exists() and process.poll() is None and time.monotonic() < until:
            time.sleep(.02)
        assert ready.exists(), process.communicate(timeout=2)
        client = subprocess.run([sys.executable, '-c', 'from PySide6.QtWidgets import QApplication; from lalc.gui_instance import GuiInstance; app=QApplication([]); assert GuiInstance().forward(True)'],
                                env=env, capture_output=True, timeout=5)
        assert client.returncode == 0, client.stderr.decode()
        assert received.read_text(encoding="utf-8") == 'True'
    finally:
        process.terminate()
        process.communicate(timeout=3)


def test_cli_developer_entry_selects_developer_window(tmp_path, monkeypatch):
    import lalc.__main__ as cli
    import lalc.gui as gui
    import lalc.lifecycle as lifecycle
    selected = []
    monkeypatch.setattr(lifecycle, "run_application", lambda start: start(lifecycle.ApplicationLifecycle()))
    monkeypatch.setattr(gui, "run_gui", lambda owner, *, developer=False: selected.append(developer) or 0)
    assert cli.main(["--developer"]) == 0
    assert selected == [True]


def test_latest_version_card_requires_explicit_selection(windows):
    """新版本自动提示但不切换；卡片只显示短身份、分钟时间与限高说明，并支持显式选择。"""
    from test_manifest import _write_candidate
    app, owner, user, developer = windows
    manager = user.host.manager
    original = manager.default_manifest_id()
    candidate = _write_candidate(manager.data_root / "metadata-candidate")
    data = json.loads(candidate.read_text(encoding="utf-8"))
    data["AdditionalMessage"] = "<b>战斗改进</b>"
    candidate.write_text(json.dumps(data), encoding="utf-8")
    result = manager.publish(candidate)
    assert result.ok
    user.refresh_manifest_card()
    assert manager.default_manifest_id() == original
    assert not user.latest_card.isHidden()
    assert result.loaded.manifest_id[:8] in user.latest_label.text()
    assert result.loaded.manifest_id not in user.latest_label.text()
    assert user.latest_label.text().count("\n") == 1
    assert "<b>战斗改进</b>" in user.latest_notes.text()
    user.latest_button.click()
    assert manager.default_manifest_id() == result.loaded.manifest_id
    assert user.latest_card.isHidden()
    assert "<b>战斗改进</b>" in user.manifest_notes.text()
    assert user.manifest_timer.isActive()


def test_manifest_summary_is_short_and_empty_notes_are_hidden(windows):
    from datetime import datetime
    _, _, user, _ = windows
    item = user.host.manager.list_manifests()[0]
    assert user.manifest_summary(item) == item['manifest_id'][:8] + ' · ' + datetime.fromtimestamp(item['saved_at']).strftime('%Y-%m-%d %H:%M')
    user.show_manifest_notes(user.manifest_notes, dict(item, AdditionalMessage='  \n '))
    assert user.manifest_notes.isHidden() and not user.manifest_notes.text()
    user.show_manifest_notes(user.manifest_notes, dict(item, AdditionalMessage='长说明\n' * 500))
    assert not user.manifest_notes.isHidden()
    assert '\n' not in user.manifest_notes.text()
    assert user.manifest_notes.toolTip().startswith('长说明\n')
    assert user.manifest_notes.sizeHint().height() == user.manifest_label.sizeHint().height()


@pytest.mark.parametrize('apply', [False, True])
def test_history_marks_versions_and_only_applies_explicit_selection(windows, monkeypatch, apply):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog, QDialogButtonBox
    from qfluentwidgets import BodyLabel, ListWidget, PlainTextEdit, PushButton, SearchLineEdit
    from lalc.i18n import tr
    from lalc.manifest_source_gui import METADATA_ROLE
    from test_manifest import _write_candidate
    app, _, user, _ = windows
    manager = user.host.manager
    original = manager.default_manifest_id()
    candidate = _write_candidate(manager.data_root / 'history-candidate')
    data = json.loads(candidate.read_text(encoding='utf-8'))
    notes = '<b>镜牢</b>改进\nMirror 更新'
    data['AdditionalMessage'] = notes
    candidate.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    result = manager.publish(candidate)
    assert result.ok
    latest = result.loaded.manifest_id

    def inspect(dialog):
        choices = dialog.findChild(ListWidget, 'manifest-history')
        buttons = dialog.findChild(QDialogButtonBox)
        select = dialog.findChild(PushButton, 'manifest-history-set-default')
        search = dialog.findChild(SearchLineEdit, 'manifest-history-search')
        empty = dialog.findChild(BodyLabel, 'manifest-history-empty')
        details = dialog.findChild(PlainTextEdit, 'manifest-details')
        dialog.show()
        app.processEvents()
        assert not select.isEnabled()
        assert tr('Current version') in choices.currentItem().data(METADATA_ROLE)
        assert choices.item(0).data(Qt.ItemDataRole.UserRole)['manifest_id'] == latest
        assert tr('Latest version') in choices.item(0).data(METADATA_ROLE)
        search.setText(' 镜牢 ')
        assert choices.item(1).isHidden()
        assert choices.currentRow() == 0
        assert details.toPlainText() == f'{latest}\n\n{notes}'
        assert select.isEnabled()
        search.setFocus()
        QTest.keyClick(search, Qt.Key.Key_Return)
        assert dialog.isVisible()
        assert manager.default_manifest_id() == original
        search.setText('[无匹配')
        assert empty.isVisible() and empty.text() == tr('No matching Manifests')
        assert not select.isEnabled() and not details.toPlainText()
        search.setText(latest[-12:].upper())
        assert choices.currentItem().text() == latest
        assert not empty.isVisible()
        search.clear()
        assert all(not choices.item(row).isHidden() for row in range(choices.count()))
        assert choices.currentItem().text() == latest
        assert manager.default_manifest_id() == original
        if apply:
            select.click()
        else:
            buttons.rejected.emit()
        return dialog.result()
    monkeypatch.setattr(QDialog, 'exec', inspect)
    monkeypatch.setattr(manager, 'publish', lambda *_: pytest.fail('选择不能发布'))
    monkeypatch.setattr(user.service, 'start_plan', lambda **_: pytest.fail('选择不能运行'))
    before = {path.name for path in manager.manifests_dir.glob('*.json')}
    user.choose_manifest()
    assert manager.default_manifest_id() == (latest if apply else original)
    assert {path.name for path in manager.manifests_dir.glob('*.json')} == before


def test_history_and_dashboard_show_when_no_workflows_exist(windows, monkeypatch):
    from PySide6.QtWidgets import QDialog
    from qfluentwidgets import BodyLabel, PushButton, SearchLineEdit
    from lalc.i18n import tr

    _, _, user, _ = windows
    manager = user.host.manager
    monkeypatch.setattr(manager, 'list_manifests', lambda: [])
    monkeypatch.setattr(manager, 'default_manifest_id', lambda: None)
    user.refresh_manifest_card()
    message = tr('No available workflows detected')
    assert user.manifest_label.text() == message
    assert user.latest_card.isHidden()

    def inspect(dialog):
        empty = dialog.findChild(BodyLabel, 'manifest-history-empty')
        assert not empty.isHidden() and empty.text() == message
        assert not dialog.findChild(SearchLineEdit, 'manifest-history-search').isEnabled()
        assert not dialog.findChild(PushButton, 'manifest-history-set-default').isEnabled()
        return dialog.result()

    monkeypatch.setattr(QDialog, 'exec', inspect)
    user.choose_manifest()


def test_trace_updates_do_not_reload_settings_or_versions(windows, monkeypatch):
    import lalc.agent_settings as settings
    app, owner, user, _ = windows
    state = user.service.status
    owner.bridge.timer.stop()
    def unexpected(*args, **kwargs):
        pytest.fail('Trace updates must not reload unrelated files')
    with monkeypatch.context() as patch:
        patch.setattr(user.host.manager, 'list_manifests', unexpected)
        patch.setattr(settings, 'settings_document', unexpected)
        patch.setattr(settings, 'load_settings', unexpected)
        for sequence in range(1, 21):
            owner.render_state({**state, 'last_sequence': sequence, 'log_records': []})
    from lalc.agent_settings import save_selection
    save_selection(user.service.data_root, 'user', 'llama.cpp', enabled=True)
    user.refresh_manifest_card()
    assert user.user_enabled.isChecked() and not user._agent_ready
    save_selection(user.service.data_root, 'user', 'llama.cpp', enabled=False)
    owner.refresh_agent()
    assert user._agent_ready and user.start_button.isEnabled()

def test_release_notices_and_combined_install(windows, monkeypatch, tmp_path):
    """相同公告只弹一次，资源可独立更新，联合更新只交接一次重启。"""
    from datetime import datetime, timezone
    from dataclasses import replace
    from lalc import framework_update as update, sharing_gui
    from lalc.runtime import atomic_write_json

    _, owner, user, _ = windows
    user.framework_build = {"version": "6.0.0"}
    user.can_install_update = True
    news = update.ReleaseStatus("News", None, None, github_version=(6, 0, 0))
    user.show_framework_releases(news)
    assert user.updates_dialog.isVisible()
    assert user.news_item.isHidden()
    user.updates_dialog.close()
    user.show_framework_releases(news)
    assert not user.updates_dialog.isVisible()
    stamp = datetime(2026, 11, 23, 14, 30, tzinfo=timezone.utc)
    resource = update.ResourceRelease("default-resources-20261123T143000Z.zip", "https://example.test/r",
                                      "a" * 64, 42, stamp, stamp)
    status = replace(news, resource=resource, resources_checked=True)
    user.show_framework_releases(status)
    assert user.updates_dialog.isVisible() and not user.news_item.isHidden()
    assert user.auto_approve.isChecked() and user.update_button.isEnabled()
    seen = []

    def install(window, **kwargs):
        seen.append((kwargs["automatic"], kwargs["defer_restart"], kwargs["preview"]))
        if kwargs["defer_restart"]:
            atomic_write_json(window.service.data_root / "installed-resource.json", {"version": "20261123T143000Z"})
            return True
        return False

    monkeypatch.setattr(sharing_gui, "open_sharing", install)
    user.resource_button.click()
    user.auto_approve.click()
    user.update_button.click()
    assert seen == [(False, False, True), (False, False, True)]
    user.auto_approve.click()
    user.updates_dialog.close()
    user.show_framework_releases(status)
    assert not user.updates_dialog.isVisible()
    pkg = update.Package((6, 0, 1), "https://example.test/fw", "b" * 64)
    user.show_framework_releases(replace(status, github=pkg, github_version=pkg.version))
    assert user.updates_dialog.isVisible()
    workspace = tmp_path / "prepared"
    monkeypatch.setattr(update, "prepare_update", lambda *args: seen.append("framework") or workspace)
    monkeypatch.setattr(user, "launch", lambda operation, done: done(operation()))
    monkeypatch.setattr(owner, "request_reload", lambda restart: seen.append("reload"))
    user.update_button.click()
    assert seen[2:] == ["framework", (True, True, False)]
    assert user.resource_update_badge.isHidden() and user.update_workspace == workspace
    user.update_button.click()
    assert seen[-1] == "reload" and seen.count("reload") == 1

def test_case_view_shows_historical_scenes_and_actions(windows, monkeypatch):
    from lalc import case_library
    from lalc.repair_tools import RepairTools
    from lalc.workbench_probe import Frame, Probe
    _, _, _, developer = windows
    page = developer.case_page
    tools = RepairTools(developer.service.data_root, None, host=developer.host)
    monkeypatch.setattr(case_library, "observe_game_version", lambda _: {"game_version": "1.2"})
    frame = Probe(tools).remember(Frame(tools, bytes(20*16*4), (20, 16)))
    page.lib.save(tools, "one", {"logical_name": "steps.total", "inputs": {"values": [1]},
        "start": "init", "scenes": {"init": {"frame_id": frame.id, "goal": True}}})
    page.lib.run(tools, "one", developer.host.manager.default_manifest_id())
    page.refresh()
    assert page.history.count() == 2 and page.steps.count() >= 3
    assert not page.preview.pixmap().isNull()
    assert "1.2" in page.summary.text() and "steps.total" in page.summary.text()
    page.steps.setCurrentIndex(1)
    assert "component_started" in page.detail.toPlainText() and "1.2" in page.detail.toPlainText()


def test_run_log_toggle_default_persistence_and_rollback(windows, monkeypatch):
    from lalc import gui
    from lalc.application_settings import load_application_settings, save_application_setting
    _, owner, user, _ = windows
    root = owner.service.data_root
    toggle = user.run_log_toggle
    assert toggle.isChecked()
    toggle.click()
    assert load_application_settings(root)["save_run_logs"] is False
    with pytest.raises(ValueError):
        save_application_setting(root, "save_run_logs", 1)

    def reject(*args):
        raise OSError("write failed")

    monkeypatch.setattr(gui, "save_application_setting", reject)
    monkeypatch.setattr(user, "_interact", lambda operation: pytest.raises(OSError, operation))
    toggle.click()
    assert not toggle.isChecked()


def test_daily_viewer_separates_imported_text_and_resource_management(windows, monkeypatch):
    from uuid import uuid4
    _, owner, user, _ = windows
    root = owner.service.data_root
    local = root / "logs/lalc-2026-12-31.log"
    imported = root / "imported-daily-logs" / str(uuid4()) / local.name
    for path, text in ((local, "local"), (imported, "<b>imported</b>")):
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding="utf8")
    user.logs_button.click()
    user.log_tabs.widget("daily").click()
    view = user.daily_viewer
    assert view.text.toPlainText() == "local" and not view.delete.isEnabled()
    view.choice.setCurrentIndex(1)
    assert view.text.toPlainText() == "<b>imported</b>" and view.delete.isEnabled()
    view.delete.click()
    assert not imported.exists() and local.exists()
    assert user.data_maintenance.category == "manifests"
    assert user.log_cleanup.category == "logs"
