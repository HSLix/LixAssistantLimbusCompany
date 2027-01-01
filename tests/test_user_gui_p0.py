"""覆盖 P0 启动门槛、无效文本保存、密钥弹窗及错误详情折叠。

在项目根目录运行：
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/test_user_gui_p0.py
"""

import pytest
from PySide6.QtWidgets import QDialog, QDialogButtonBox

from lalc.agent_settings import load_settings, save_settings, save_selection, settings_document
from lalc.gui import ErrorDialog
from test_user_pages import app, owner


def test_invalid_other_provider_does_not_block_selection_or_reading(tmp_path):
    save_settings(tmp_path, {"provider": "llama.cpp", "model": "local"}, side="user")
    save_settings(tmp_path, {"provider": "openai-compatible", "base_url": "invalid"}, side="developer")
    save_selection(tmp_path, "user", "llama.cpp", enabled=False)
    assert not settings_document(tmp_path)["user_enabled"]
    assert load_settings(tmp_path, side="user")["model"] == "local"
    assert load_settings(tmp_path, side="developer", for_use=False)["base_url"] == "invalid"
    with pytest.raises(ValueError, match="base-url"):
        load_settings(tmp_path, side="developer")


@pytest.mark.parametrize("provider,address,model,key,enabled,ready", [
    ("llama.cpp", "invalid", None, False, False, True),
    ("llama.cpp", "invalid", "local", False, True, False),
    ("llama.cpp", "http://localhost:12138/v1", None, False, True, False),
    ("llama.cpp", "http://localhost:12138/v1", "local", False, True, True),
    ("deepseek", "https://api.deepseek.com", "deepseek-flash", False, True, False),
    ("deepseek", "https://api.deepseek.com", "deepseek-flash", True, True, True),
])
def test_agent_readiness_matches_start_entry(owner, monkeypatch, provider, address, model, key, enabled, ready):
    root, user = owner.service.data_root, owner.user
    save_settings(root, {"provider": provider, "base_url": address, "model": model}, side="user")
    save_selection(root, "user", provider, enabled=enabled)
    if key:
        owner.host.secrets[provider] = "test-key"
    owner.refresh_agent()
    calls = []
    monkeypatch.setattr(user.service, "start_plan", lambda **kwargs: calls.append(kwargs))
    assert user.start_button.isEnabled() and user.editor.ready
    assert user.start_hint.isHidden() == ready
    assert not user.runtime_settings.isHidden() and user.user_enabled.isChecked() == enabled
    if ready:
        user.start_plan()
        assert len(calls) == 1
    else:
        assert "待配置" in user.agent_status.toolTip()
        user.start_button.click()
        dialog = next(d for d in user.findChildren(QDialog) if d.windowTitle() == "自动修复配置不完整")
        dialog.reject()
        assert settings_document(root)["user_enabled"]
        assert not calls


@pytest.mark.parametrize("action", ["前往配置", "关闭自动修复"])
def test_incomplete_repair_actions(owner, monkeypatch, action):
    from PySide6.QtWidgets import QPushButton
    user = owner.user
    user.user_enabled.setChecked(True)
    monkeypatch.setattr(user.service, "start_plan", lambda **_: pytest.fail("不应自动启动"))
    user.start_plan()
    dialog = next(d for d in user.findChildren(QDialog) if d.windowTitle() == "自动修复配置不完整")
    buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
    assert set(buttons) == {"前往配置", "关闭自动修复"}
    buttons[action].click()
    assert not dialog.isVisible()
    assert settings_document(user.service.data_root)["user_enabled"] == (action == "前往配置")
    if action == "前往配置":
        assert user.pages.currentWidget() is user.runtime_view
    else:
        assert user.start_hint.isHidden() and not user.user_enabled.isChecked()


def test_disabled_agent_does_not_submit_hidden_form(owner, monkeypatch):
    def unexpected():
        pytest.fail("关闭 Agent 后不提交隐藏表单")
    with monkeypatch.context() as patch:
        patch.setattr(owner.user.runtime_settings, "submit", unexpected)
        patch.setattr(owner.service, "start_plan", lambda **_: None)
        owner.user.start_plan()


def test_repair_form_stays_visible_in_user_window(owner, app):
    user = owner.user
    page = user.runtime_settings
    assert not hasattr(page, "diagnostics") and page.key is None
    user.switchTo(user.runtime_view)
    assert page.isVisible() and page.isEnabled()
    user.user_enabled.setChecked(True)
    assert page.advanced.isHidden()
    page.advanced_button.click()
    assert not page.advanced.isHidden()
    user.agent_status.click()
    app.processEvents()
    assert owner.developer is not None and page.isEnabled()
    assert not hasattr(owner.developer, "settings_page")


def key_dialog(page):
    page.key_button.click()
    dialog = next(dialog for dialog in page.findChildren(QDialog) if dialog.windowTitle() == "设置 API KEY")
    return dialog, dialog.findChild(QDialogButtonBox)


@pytest.fixture(params=["deepseek", "openai-compatible"])
def api_key_page(owner, request):
    page = owner.user.runtime_settings
    page.provider.setCurrentIndex(page.provider.findData(request.param))
    return page


def test_api_key_dialog_cancel_save_and_clear(owner, app, monkeypatch, api_key_page):
    import lalc.agent_settings as settings
    monkeypatch.setattr(settings.sys, "platform", "darwin")
    page = api_key_page
    provider = page.provider.currentData()
    save_selection(owner.service.data_root, page.side, provider)
    page.reload()
    assert page.provider.currentData() == provider
    assert page.key is None
    dialog, buttons = key_dialog(page)
    assert not buttons.button(QDialogButtonBox.StandardButton.Save).isEnabled()
    page.key.setText("cancel-key")
    page.save()
    with pytest.raises(ValueError, match="确认或取消"):
        page.submit()
    assert not owner.host.secrets
    buttons.rejected.emit()
    app.processEvents()
    assert page.key is None and not owner.host.secrets
    dialog, buttons = key_dialog(page)
    assert page.key.text() == ""
    page.key.setText("saved-key")
    buttons.accepted.emit()
    app.processEvents()
    assert page.key is None
    assert owner.host.secrets == {provider: "saved-key"}
    assert page.secret_state.text() == "已设置"
    assert "saved-key" not in (owner.service.data_root / "agent-settings.json").read_text(encoding="utf-8")
    dialog, buttons = key_dialog(page)
    assert page.key.text() == ""
    page.key.setText("   ")
    buttons.accepted.emit()
    assert dialog.isVisible()
    dialog.close()
    app.processEvents()
    assert owner.host.secrets == {provider: "saved-key"}
    page.clear_button.click()
    assert not owner.host.secrets
    assert page.secret_state.text() == "未设置"


def test_api_key_save_failure_preserves_dialog_and_redacts_error(owner, app, monkeypatch, api_key_page):
    import lalc.agent_settings as settings
    page = api_key_page
    dialog, buttons = key_dialog(page)
    page.key.setText("pending-key")
    def fail(*_):
        raise OSError("cannot save pending-key")
    monkeypatch.setattr(settings, "atomic_write_json", fail)
    buttons.accepted.emit()
    app.processEvents()
    assert dialog.isVisible() and page.key.text() == "pending-key"
    error = page.window.findChildren(ErrorDialog)[-1]
    assert "pending-key" not in error.details.toPlainText()
    assert error.details.isHidden()
    error.close()
    dialog.reject()


def test_error_details_expand_and_copy_full_text(app):
    dialog = ErrorDialog("操作失败", "Traceback\nfull details")
    dialog.show()
    assert dialog.details.isHidden()
    dialog.details_button.click()
    assert not dialog.details.isHidden()
    from qfluentwidgets import PushButton
    next(button for button in dialog.findChildren(PushButton) if "复制错误详情" in button.text()).click()
    assert app.clipboard().text() == "操作失败\n\nTraceback\nfull details"
    dialog.details_button.click()
    assert dialog.details.isHidden()
    dialog.close()


def test_pending_key_requires_explicit_confirmation_before_handoff_or_reload(owner, app):
    owner.user.user_enabled.setChecked(True)
    page = owner.user.runtime_settings
    dialog, _ = key_dialog(page)
    page.key.setText("unconfirmed-key")
    with pytest.raises(ValueError, match="确认或取消"):
        owner.submit_window_settings()
    assert owner.user.agent_controls.isEnabled()
    with pytest.raises(ValueError, match="确认或取消"):
        owner.request_reload()
    assert not owner.reloading and not owner.host.secrets
    dialog.reject()
    app.processEvents()


def test_empty_tasks_and_manifest_failure_dialog(owner, monkeypatch):
    from types import SimpleNamespace
    from qfluentwidgets import BodyLabel
    user, manager = owner.user, owner.host.manager
    monkeypatch.setattr(manager, "default_manifest_id", lambda: None)
    user.refresh_tasks()
    assert any(label.text() == "请先选择 工作流版本。" for label in user.task_list.findChildren(BodyLabel))
    monkeypatch.setattr(manager, "default_manifest_id", lambda: "bad-manifest")
    monkeypatch.setattr(manager, "load", lambda _: SimpleNamespace(ok=False, errors=[SimpleNamespace(message="invalid source")]))
    errors = []
    monkeypatch.setattr(ErrorDialog, "open", lambda dialog: errors.append(dialog.details.toPlainText()))
    user.refresh_tasks()
    user.refresh_tasks()
    assert errors == ["invalid source"]
    assert not user.task_rows


def test_task_list_uses_remaining_height_and_no_matching_tasks_message(owner, app):
    from qfluentwidgets import BodyLabel
    user = owner.user
    before = user.task_scroll.height()
    user.resize(user.width(), user.height() + 160)
    app.processEvents()
    assert user.task_scroll.height() > before
    user.business_pages = []
    user.refresh_tasks()
    assert any(label.text() == "当前 工作流版本 与已加载的配置页没有匹配任务。"
               for label in user.task_list.findChildren(BodyLabel))


def test_user_check_errors_use_dialog_without_diagnostics_and_do_not_validate_new_input(owner, monkeypatch):
    user = owner.user
    page = user.runtime_settings
    user.user_enabled.setChecked(True)
    result = {"ok": False, "message": "连接失败", "error": {"message": "连接失败", "traceback": "original error"}}
    dialogs = []
    monkeypatch.setattr(ErrorDialog, "open", lambda dialog: dialogs.append(dialog))
    def launch(_operation, done):
        page.url.setText("changed-after-check")
        done(result)
    monkeypatch.setattr(user, "launch", launch)
    page.check(False)
    assert len(dialogs) == 1 and dialogs[0].details.isHidden()
    assert "original error" in dialogs[0].details.toPlainText()
    assert "设置已变更" in page.check_status.text()
    assert not hasattr(page, "diagnostics")


def test_undeclared_tasks_and_no_manifest_show_neutral_empty_state(owner, monkeypatch):
    from types import SimpleNamespace
    from qfluentwidgets import IconWidget
    from lalc.user_pages import task_inputs
    user, manager = owner.user, owner.host.manager
    monkeypatch.setattr(manager, "load", lambda _: SimpleNamespace(ok=True, loaded=SimpleNamespace(
        components={"plan": SimpleNamespace(role="automation_plan", plan_tasks=(), supported_task_ids=())})))
    user.refresh_tasks()
    assert not user.task_rows
    assert user.task_warning.isHidden() and user.warning_button.isHidden()
    assert user.task_list.findChildren(IconWidget)
    assert task_inputs(user.business_pages, (), user.page_store)[2]
    monkeypatch.setattr(manager, "default_manifest_id", lambda: None)
    user.refresh_tasks()
    assert user.task_warning.isHidden() and user.warning_button.isHidden()


def test_task_mismatch_shows_reason_and_resolved_history_is_neutral(owner, monkeypatch):
    from types import SimpleNamespace
    user, manager = owner.user, owner.host.manager
    supported = ["missing.task"]
    monkeypatch.setattr(manager, "load", lambda _: SimpleNamespace(ok=True, loaded=SimpleNamespace(
        components={"plan": SimpleNamespace(role="automation_plan", plan_tasks=(), supported_task_ids=tuple(supported))})))
    before = user.page_store.value.copy()
    user.refresh_tasks()
    assert not user.task_warning.isHidden()
    assert "missing.task" in user.task_warning.text()
    assert "sample.loop" in user.task_warning.text()
    assert user.warning_button.iconSize().width() == 16
    assert user.warning_button.width() == 28
    assert user.warning_button.toolTip() == user.task_warning.text()
    assert user.page_store.value == before
    supported[:] = ["sample.loop"]
    user.refresh_tasks()
    assert user.task_warning.isHidden()
    assert not user.warning_button.isHidden()
    assert "当前无配置异常" in user.warning_button.toolTip()
    assert any("missing.task" in entry for entry in user.warning_history)


def test_open_developer_directly_without_notice(owner, monkeypatch):
    from PySide6.QtWidgets import QMessageBox, QPushButton
    monkeypatch.setattr(QMessageBox, 'information', lambda *args: pytest.fail('打开面板不应弹用途提醒'))
    button = next(button for button in owner.user.findChildren(QPushButton)
                  if button.text() == 'Agent（实验）')
    button.click()
    developer = owner.developer
    assert developer is not None
    assert developer.windowTitle() == 'LALC — Agent（实验）'
    button.click()
    assert owner.developer is developer
