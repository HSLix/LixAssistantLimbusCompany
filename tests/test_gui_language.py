"""覆盖 GUI 语言保存、Qt 资源、双窗口与示例页兼容；不调用模型或游戏。

在项目根目录运行：
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/test_gui_language.py
"""

import ast
import json
import os
from pathlib import Path
import shutil
from string import Formatter
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest
from PySide6.QtCore import QLocale
from PySide6.QtWidgets import QLabel, QDialogButtonBox

from lalc.gui import ErrorDialog
from lalc.i18n import (current_language, install_translations, load_language, resolve_language,
                       save_language, tr)
from lalc.user_pages import UserSettings, discover_pages, task_inputs
from test_user_pages import app, owner


@pytest.mark.parametrize("system, expected", [("zh_CN", "zh_CN"), ("zh_TW", "zh_TW"),
                                               ("zh_HK", "zh_TW"), ("zh_MO", "zh_TW"), ("zh_SG", "zh_CN"), ("en_US", "en_US"), ("ja_JP", "en_US")])
def test_system_language_and_explicit_override(system, expected):
    assert resolve_language("system", QLocale(system)) == expected
    assert resolve_language("en_US", QLocale(system)) == "en_US"
    assert resolve_language("zh_CN", QLocale(system)) == "zh_CN"


def test_language_file_is_independent_and_failed_write_preserves_choice(tmp_path, monkeypatch):
    import lalc.i18n as i18n
    store = UserSettings(tmp_path)
    store.save_task("exp", True, 3)
    before = store.path.read_bytes()
    assert load_language(tmp_path) == "system"
    save_language(tmp_path, "en_US")
    assert load_language(tmp_path) == "en_US"
    def fail(*args):
        raise OSError("disk failure")
    monkeypatch.setattr(i18n, "atomic_write_json", fail)
    with pytest.raises(OSError):
        save_language(tmp_path, "zh_CN")
    assert load_language(tmp_path) == "en_US"
    assert store.path.read_bytes() == before
    assert task_inputs([], (), UserSettings(tmp_path))[1] == {}
    with pytest.raises(ValueError):
        save_language(tmp_path, "fr_FR")


@pytest.mark.parametrize("value", [{"language": "bad"}, {"language": []}, {}, [], {"language": "en_US", "pages": {}}])
def test_invalid_language_file_is_preserved(tmp_path, value):
    path = tmp_path / "gui-settings.json"
    path.write_text(json.dumps(value), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(ValueError):
        load_language(tmp_path)
    assert path.read_bytes() == before


def test_activity_blocks_language_selection_and_reload(owner):
    user = owner.user
    game_language = owner.service.game_language
    developer = owner.open_window(True)
    assert developer.coordinator.user.agent_controls.isEnabled()
    assert developer.coordinator.user.runtime_settings.isEnabled()
    assert user.language_choice.isEnabled()
    assert not hasattr(developer, "language_choice")
    before = user.start_button.text()
    with owner.service.activity("Agent"):
        owner.bridge.flush()
        assert not user.language_choice.isEnabled()
        assert not user.reload_button.isEnabled()
        with pytest.raises(ValueError, match="不能切换"):
            owner.switch_language("en_US")
        with pytest.raises(ValueError, match="不能重载"):
            owner.request_reload()
    owner.bridge.flush()
    assert user.language_choice.isEnabled()
    assert load_language(owner.service.data_root) == "system"
    assert current_language() == "zh_CN"
    dialog = ErrorDialog("原始错误 mixed", "原文 traceback")
    assert dialog.details_button.text() == "展开错误详情"
    assert dialog.details.toPlainText() == "原文 traceback"
    dialog.close()
    user.close()
    reopened = owner.open_window()
    assert reopened.start_button.text() == before
    assert reopened.language_choice.currentData() == "system"
    assert owner.service.game_language == game_language
    developer.close()
    new_developer = owner.open_window(True)
    assert new_developer.repair_page.new_button.text() == "新建聊天"
    assert reopened.business_pages[0].context.language == "zh_CN"


def test_switch_language_rebuilds_windows_from_loaded_pages_and_restores_chat(owner, app):
    from lalc.chat_attachments import draft_attachments
    from lalc.developer_session import DeveloperSession

    old_user = owner.user
    old_user.switchTo(old_user.general_settings)
    old_user.steam_directory.setText("unsaved Steam directory")
    developer = owner.open_window(True)
    workbench = developer.repair_page
    source = owner.service.status["default_manifest_id"]
    session = DeveloperSession.create(owner.service, source, entry="gui")
    session.conversation(load_history=False)
    workbench.activate_session(session)
    developer.switchTo(workbench)
    workbench.message.setPlainText("继续检查这个页面")
    workbench.images = draft_attachments([owner.service.data_root / "screen.png"], [])
    workbench.manifest_references = [source]
    old_page = next(page for page in old_user.business_pages if page.tasks)
    old_page.widget.message.setText("unsaved page setting")
    (owner.service.data_root / "pages" / "loop.py").write_text("raise AssertionError('reimported')", encoding="utf-8")
    game_language = owner.service.game_language
    old_user.language_choice.setCurrentIndex(old_user.language_choice.findData("en_US"))

    assert owner.user is not old_user and owner.developer is not developer
    assert owner.lifecycle.restart is None and owner.service.game_language == game_language
    assert current_language() == load_language(owner.service.data_root) == "en_US"
    assert owner.user.start_button.text() == "Start Plan"
    assert owner.user.pages.currentWidget() is owner.user.general_settings
    assert owner.user.steam_directory.text() == "unsaved Steam directory"
    new_page = next(page for page in owner.user.business_pages if page.tasks)
    assert new_page.context.language == "en_US"
    assert new_page.widget.message.text() == "unsaved page setting"
    restored = owner.developer.repair_page
    assert owner.developer.pages.currentWidget() is restored
    assert restored.new_button.text() == "New Chat"
    assert restored.session is session
    assert restored.message.toPlainText() == "继续检查这个页面"
    assert restored.images == workbench.images and restored.manifest_references == [source]
    app.processEvents()
    owner.user.language_choice.setCurrentIndex(owner.user.language_choice.findData("zh_CN"))
    assert owner.user.start_button.text() == "开始运行"
    assert owner.developer.repair_page.message.toPlainText() == "继续检查这个页面"


def test_page_validation_failure_keeps_original_windows_and_choice(owner, monkeypatch):
    original = owner.user
    page = next(page for page in original.business_pages if page.tasks)
    page.widget.message.clear()
    reports = []
    monkeypatch.setattr(ErrorDialog, "open", lambda dialog: reports.append(dialog.details.toPlainText()))

    original.language_choice.setCurrentIndex(original.language_choice.findData("en_US"))

    assert owner.user is original and page.widget.message.text() == ""
    assert original.language_choice.currentData() == load_language(owner.service.data_root) == "system"
    assert current_language() == "zh_CN"
    assert len(reports) == 1 and page.page_id in reports[0] and "消息不能为空" in reports[0]


def test_mcp_stays_ready_and_callbacks_move_to_rebuilt_window(owner, monkeypatch):
    owner.open_window(True)
    remote = owner.service.remote_mcp
    remote.transport, remote.enabled, remote.authorized = "stdio", True, True
    try:
        page = owner.user.business_pages[0]
        recreate = page.recreate

        def recreate_while_client_attempts_to_acquire(**kwargs):
            with pytest.raises(ValueError, match="执行环境正忙"):
                remote.acquire("client")
            return recreate(**kwargs)

        monkeypatch.setattr(page, "recreate", recreate_while_client_attempts_to_acquire)
        old_callback = remote.on_feedback
        owner.switch_language("en_US")
        assert remote.transport == "stdio" and remote.enabled and remote.authorized
        assert remote.on_feedback != old_callback
        assert remote.on_feedback == owner.user.remote_mcp_page.feedback_requested.emit
        remote.owner = {"id": "client", "label": "client"}
        owner.render_state(owner.service.status)
        assert not owner.user.language_choice.isEnabled()
        with pytest.raises(ValueError, match="busy"):
            owner.switch_language("zh_CN")
        assert owner.user.close()
        assert remote.owner is None
        assert owner.open_window().language_choice.isEnabled()
    finally:
        remote.owner, remote.transport, remote.enabled, remote.authorized = None, None, False, False


def test_switch_language_does_not_apply_pending_page_settings(owner):
    previous_page = next(page for page in owner.user.business_pages if page.tasks)
    initial = previous_page.widget.message.text()
    UserSettings(owner.service.data_root).save("pages", previous_page.page_id, {"message": "imported"})
    owner.service.invalidate_page_settings(previous_page.page_id)
    assert not previous_page.context.requires_reload

    owner.switch_language("en_US")

    page = next(page for page in owner.user.business_pages if page.tasks)
    assert page.context.language == "en_US" and page.context.requires_reload
    assert page.widget.message.text() == initial
    assert UserSettings(owner.service.data_root).value["pages"][page.page_id] == {"message": "imported"}


def test_page_reusing_original_widget_aborts_language_switch(owner, monkeypatch):
    user = owner.user
    initial_pages = owner.page_state
    page = user.business_pages[-1]
    parent = page.widget.parent()
    monkeypatch.setattr(page, "recreate", lambda **kwargs: page)
    with pytest.raises(ValueError, match="existing widget"):
        owner.switch_language("en_US")

    assert owner.user is user and owner.page_state is initial_pages and user.isVisible()
    assert page.widget.parent() is parent
    assert current_language() == "zh_CN" and tr("General Settings") == "通用设置"
    assert load_language(owner.service.data_root) == "system"
    assert not owner.service.status["activity"]


@pytest.mark.parametrize("language", ["zh_CN", "en_US"])
def test_fresh_process_uses_saved_language_for_both_windows_and_pages(tmp_path, language):
    root = Path(__file__).resolve().parents[1]
    shutil.copytree(root / "tests/fixtures/language-pages", tmp_path / "pages")
    save_language(tmp_path, language)
    script = '''
import json, sys
from pathlib import Path
from PySide6.QtWidgets import QApplication, QLabel
app = QApplication([])
if sys.platform == 'darwin':
    from qframelesswindow.mac import MacFramelessWindowBase
    for name in ('updateFrameless', 'setSystemTitleBarButtonVisible', '_updateSystemTitleBar'):
        setattr(MacFramelessWindowBase, name, lambda *args: None)
from lalc.application import ApplicationService
from lalc.gui import GuiCoordinator
from lalc.lifecycle import ApplicationLifecycle
from lalc.i18n import current_language
owner = GuiCoordinator(ApplicationService(Path(sys.argv[1])), ApplicationLifecycle())
developer = owner.open_window(True)
user = owner.open_window()
print(json.dumps([current_language(), user.start_button.text(), developer.repair_page.new_button.text(),
                  [page.context.language for page in user.business_pages], owner.service.game_language,
                  user.findChild(QLabel, 'software-disclaimer').text()]))
user.close()
developer.close()
'''
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)], cwd=root,
                            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}, capture_output=True,
                            text=True, timeout=20, check=True)
    values = json.loads(result.stdout.splitlines()[-1])
    assert values[:-1] == [language, "开始运行" if language == "zh_CN" else "Start Plan",
                           "新建聊天" if language == "zh_CN" else "New Chat",
                           [language] * 3, "en"]
    assert ("免费开源软件" in values[-1]) == (language == "zh_CN")
    assert ("free and open-source software" in values[-1]) == (language == "en_US")


def test_save_failure_restores_language_control(owner, monkeypatch):
    import lalc.i18n as i18n
    errors = []
    monkeypatch.setattr(ErrorDialog, "open", lambda dialog: errors.append(dialog.details.toPlainText()))
    def fail(*args):
        raise OSError("language disk failure")
    monkeypatch.setattr(i18n, "atomic_write_json", fail)
    old_user, old_developer = owner.user, owner.open_window(True)
    feedback = owner.service.remote_mcp.on_feedback
    owner.user.language_choice.setCurrentIndex(owner.user.language_choice.findData("en_US"))
    assert owner.user is old_user and owner.developer is old_developer
    assert owner.service.remote_mcp.on_feedback == feedback
    assert current_language() == "zh_CN" and tr("General Settings") == "通用设置"
    assert owner.user.language_choice.currentData() == "system"
    assert load_language(owner.service.data_root) == "system"
    assert len(errors) == 1 and "language disk failure" in errors[0]


@pytest.mark.parametrize("language, settings, cancel", [("zh_CN", "通用设置", "取消"),
                                                       ("en_US", "General Settings", "Cancel")])
def test_qt_fluent_and_application_resources(app, language, settings, cancel):
    from qfluentwidgets import FluentTranslator
    install_translations(app, language)
    assert tr("General Settings") == settings
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
    assert buttons.button(QDialogButtonBox.StandardButton.Cancel).text() == cancel
    if language == "zh_CN":
        assert len(app._lalc_translators) == 3
        assert any(isinstance(item, FluentTranslator) and not item.isEmpty() for item in app._lalc_translators)
        from lalc.developer_gui import _run_log_entry
        assert _run_log_entry({"event": "agent_invoked"}) == ("warning", "AI 介入，开始尝试修复")
        assert _run_log_entry({"event": "agent_recheck_started"}) == ("info", "AI 结束介入，重新运行")


@pytest.mark.parametrize("language", ["zh_CN", "en_US"])
def test_examples_translate_navigation_content_and_validation_but_legacy_does_not(app, tmp_path, language):
    install_translations(app, language)
    store = UserSettings(tmp_path)
    store.save("pages", "exp", {"message": "用户 input"})
    directory = Path(__file__).resolve().parents[1] / "tests/fixtures/language-pages"
    pages, errors = discover_pages(directory, store)
    assert not errors and len(pages) == 3
    by_id = {page.page_id: page for page in pages}
    for identity in ("exp", "mirror"):
        page = by_id[identity]
        assert page.context.language == language
        assert page.name == ({"exp": "经验本教学示例", "mirror": "镜牢教学示例"}[identity]
                             if language == "zh_CN" else {"exp": "EXP example", "mirror": "Mirror example"}[identity])
        label = page.widget.findChildren(QLabel)[0].text()
        assert ("必填" in label) if language == "zh_CN" else ("required" in label)
        if identity == "exp":
            assert page.widget.message.text() == "用户 input"
        page.widget.message.clear()
        with pytest.raises(ValueError, match="消息不能为空" if language == "zh_CN" else "Message cannot be empty"):
            page.widget.submit()
    legacy = by_id["legacy-language-example"]
    assert legacy.name == "固定语言兼容示例" and not legacy.tasks
    assert "不支持语言切换" in legacy.widget.findChildren(QLabel)[0].text()
    legacy.widget.note.setText("retained")
    legacy.context.save(legacy.widget.submit())
    assert UserSettings(tmp_path).value["pages"][legacy.page_id] == {"note": "retained"}
    for page in pages:
        page.widget.close()


def test_catalog_covers_literal_gui_messages_and_preserves_format_fields(app):
    root = Path(__file__).resolve().parents[1] / "src/lalc"
    catalog = ET.parse(root / "translations/lalc_zh_CN.ts")
    messages = {item.findtext("source"): item.findtext("translation") for item in catalog.findall("context/message")}
    fields = lambda value: sorted(field for _, field, _, _ in Formatter().parse(value) if field is not None)
    install_translations(app, "zh_CN")
    for filename in ("gui.py", "notifications.py", "developer_gui.py", "remote_mcp_gui.py", "template_match_gui.py", "run_log_gui.py", "repair_chat.py", "chat_attachments.py", "page_preview.py", "sharing_gui.py", "lifecycle.py", "i18n.py"):
        for node in ast.walk(ast.parse((root / filename).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "tr":
                if not isinstance(node.args[0], ast.Constant):
                    continue
                source = node.args[0].value
                assert messages[source]
                assert fields(source) == fields(messages[source])
                assert tr(source) == messages[source]


def test_page_name_falls_back_and_bad_translation_metadata_is_isolated(app, tmp_path):
    install_translations(app, "en_US")
    directory = tmp_path / "pages"
    directory.mkdir()
    source = '''
from PySide6.QtWidgets import QWidget
PAGE_ID = "partial"
PAGE_NAME = "Original name"
PAGE_NAMES = {"zh_CN": "中文名称"}
class Page(QWidget):
    def submit(self): return {}
def create_page(context): return Page()
'''
    (directory / "partial.py").write_text(source, encoding="utf-8")
    (directory / "bad.py").write_text(source.replace('"partial"', '"bad"').replace('{"zh_CN": "中文名称"}', '{"en_US": ""}'), encoding="utf-8")
    pages, errors = discover_pages(directory, UserSettings(tmp_path))
    assert len(pages) == 1 and pages[0].name == "Original name"
    assert len(errors) == 1 and "PAGE_NAMES" in errors[0]
    pages[0].widget.close()


@pytest.mark.parametrize("language", ["zh_CN", "en_US"])
def test_dynamic_controls_chat_and_notifications_keep_original_details(owner, app, language):
    install_translations(app, language)
    developer = owner.open_window(True)
    chat = developer.repair_page.chat
    chat.add_message("你", "用户 <raw>", 1)
    chat.upsert_tool(1, "call-1", "validate", "tool_execution_end", {"isError": False})
    assert ("你 · 第 1 轮" if language == "zh_CN" else "You · Round 1") in chat.toPlainText()
    chat.activity(1)["expanded"] = True
    chat.render()
    assert ("成功" if language == "zh_CN" else "Succeeded") in chat.toPlainText()
    assert "用户 <raw>" in chat.toPlainText()
    state = owner.service.state
    state["activity"] = "Candidate 初始化"
    developer.render_state(state)
    assert not hasattr(developer, 'status')
    developer.repair_page.show_event({'round': 1, 'event': {'type': 'lalc_request', 'requests': 1}})
    assert developer.repair_page.status.text() == ('Agent 正在处理…' if language == 'zh_CN'
                                                 else 'Agent is responding…')
    from lalc.developer_gui import TrialDialog
    dialog = TrialDialog(owner.service, developer)
    state.update(paused=True, trace=[], pause_info=None)
    dialog.render(state)
    assert dialog.pause.text() == ("恢复" if language == "zh_CN" else "Resume")
    assert dialog.stop.text() == ("停止" if language == "zh_CN" else "Stop")
    assert dialog.history_notice.text() == (
        "仅显示最近 100 条日志，更早记录请到 Logs 日志页查看。" if language == "zh_CN"
        else "Showing the latest 100 entries. See Logs for earlier entries."
    )
    dialog.done(0)
    developer.notifications.notify(tr("Execution completed"), "原始结果 raw")
    card = developer.notifications.cards[0]
    assert card.title_label.text() == ("执行完成" if language == "zh_CN" else "Execution completed")
    error = ErrorDialog("原文错误", "原文 details", fatal=True)
    assert error.windowTitle() == ("致命错误" if language == "zh_CN" else "Fatal error")
    assert error.details.toPlainText() == "原文 details"
    error.close()


@pytest.mark.parametrize('language, expected', [('zh_CN', '模型服务余额不足。'),
                                                ('en_US', 'Insufficient model service balance.')])
def test_balance_error_in_live_chat_and_history(owner, app, language, expected):
    from lalc.agent_repair import model_error

    install_translations(app, language)
    page = owner.open_window(True).repair_page
    raw = '402: ' + json.dumps({'message': 'Insufficient Balance (request_id: test)',
                               'type': 'insufficient_balance_error', 'param': None, 'code': 'invalid_request_error'})
    error = model_error({'stopReason': 'error', 'errorMessage': raw}, 'provider_request', 1, 20)
    assert error.evidence['failure_code'] == 'insufficient_balance'
    assert error.evidence['provider_error'] == raw
    result = {'type': 'round_finished', 'reason': error.evidence['failure_code'], 'error': str(error)}
    row = {'round': 1, 'event': result}
    page.show_event(row)
    page.show_result_status(result)
    assert page.status.text() == expected
    assert page.chat.toPlainText().splitlines().count(expected) == 1
    assert page.chat.entries[-1]['role'] == '系统'
    page.chat.clear()
    page.replay_history([row])
    page.chat.render()
    assert page.chat.toPlainText().splitlines().count(expected) == 1


def test_traditional_gui_and_resources(app, tmp_path):
    from lalc.i18n import display_name
    from lalc.run_editor import label
    original = current_language()
    try:
        save_language(tmp_path, "zh_TW")
        install_translations(app, load_language(tmp_path))
        assert current_language() == "zh_TW"
        assert "設" in tr("General Settings")
        assert "匯出" in label("导出日志", "Export logs")
        assert display_name({"zh_CN": "测试", "en_US": "Test"}) == "測試"
        assert display_name({}, "用户自定义") == "用户自定义"
    finally:
        install_translations(app, original)
