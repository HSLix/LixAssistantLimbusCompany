"""覆盖工作区打开、轮次时间、消息操作、工具合并/详情、滚动与主动 Diff 弹窗。

在项目根目录运行：
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/test_repair_chat.py
"""

import shutil
from pathlib import Path

import pytest

from test_developer_gui import gui, wait_jobs


def test_message_actions_are_visible_below_body_and_copy_original_markdown(gui):
    from datetime import datetime, timedelta, timezone
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from lalc.i18n import tr
    from lalc.repair_chat import RepairChat

    app, _ = gui
    chat = RepairChat()
    chat.resize(560, 420)
    chat.show()
    clock = datetime.now().replace(hour=12, minute=32, second=7, microsecond=0)
    yesterday = clock - timedelta(days=1)
    chat.set_round_time(1, clock.astimezone(timezone.utc).isoformat())
    chat.set_round_time(1, yesterday.astimezone(timezone.utc).isoformat())
    chat.set_round_time(2, yesterday.astimezone(timezone.utc).isoformat())
    chat.set_round_time(3, 'unknown')
    reply = '**Answer**\n\n```python\nprint(1)\n```'
    chat.add_message('你', 'Question', 1)
    chat.add_message('Agent', reply, 1)
    chat.add_message('系统', 'Notice', 2)
    chat.add_message('系统', 'Older notice', 3)
    app.processEvents()

    assert set(chat.round_times) == {1, 2}
    time_label = chat.document().find(f'{clock:%H:%M:%S}')
    assert time_label.charFormat().toolTip() == clock.astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')
    assert f'{clock:%Y-%m-%d %H:%M:%S}' not in chat.toPlainText()
    assert f'{yesterday:%Y-%m-%d %H:%M:%S}' in chat.toPlainText()
    user, agent = chat.message_actions.values()
    assert user.copy.isVisible() and user.edit.isVisible() and agent.copy.isVisible()
    assert agent.edit is None
    for actions, first_line, last_line in ((user, 'Question', 'Question'), (agent, 'Answer', 'print(1)')):
        start = chat.document().find(first_line)
        start.setPosition(start.selectionStart())
        assert actions.x() == chat.cursorRect(start).x()
        assert actions.y() > chat.cursorRect(chat.document().find(last_line)).bottom()
    QTest.mouseClick(agent.copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == reply
    assert agent.copy.toolTip() == tr('Copied successfully')
    assert agent.copy_timer.isActive()
    chat.set_edit_enabled(False)
    assert not user.edit.isEnabled() and user.copy.isEnabled()
    QTest.mouseClick(user.copy, Qt.MouseButton.LeftButton)
    assert app.clipboard().text() == 'Question'
    agent.reset_copy()
    assert agent.copy.toolTip() == tr('Copy message')
    chat.clear()
    assert not chat.message_actions and not chat.round_times and not agent.isVisible()
    chat.close()


def test_tool_summary_and_live_working_clock(gui, monkeypatch):
    """折叠摘要包含文件名；单调计时跨状态变化累积，历史不自动开始。"""
    from lalc import repair_chat
    from lalc.i18n import tr
    app, _ = gui
    chat = repair_chat.RepairChat()
    now = [100.0]
    monkeypatch.setattr(repair_chat.time, 'monotonic', lambda: now[0])
    entry = chat.upsert_tool(1, 'read-1', 'read', 'tool_execution_start', {'args': {'path': '<unsafe>/plan.py'}})
    assert '&lt;unsafe&gt;/plan.py' in chat.tool_html(entry)
    assert 'Working for' not in chat.activity_html(1)
    chat.start_work(1)
    chat.set_activity('Thinking', 1)
    now[0] += 65
    assert tr('Working for {0}').format(repair_chat.working_duration(65)) in chat.activity_html(1)
    chat.set_activity('Calling tool', 1)
    now[0] += 3600
    assert tr('Working for {0}').format(repair_chat.working_duration(3665)) in chat.activity_html(1)
    chat.stop_work()
    assert not chat.working_timer.isActive()
    assert 'Working for' not in chat.activity_html(1)
    assert repair_chat.working_duration(59) == tr('{0}s').format(59)
    chat.deleteLater()


def test_large_tool_details_show_bounded_preview_and_copy_full_json(gui):
    import json
    from PySide6.QtCore import QUrl
    from lalc.repair_chat import RepairChat

    app, _ = gui
    chat = RepairChat()
    result = {"items": [{"text": "<item>"}] * 10_000, "tail": "完整结尾"}
    chat.upsert_tool(1, "large", "read_run_log", "repair_tool", {"result": {"details": result}})
    chat.open_link(QUrl("raw:1"))
    chat.open_link(QUrl("tool:0"))
    assert "tool-copy:0" in chat.toHtml()
    assert chat.document().characterCount() < 17_000
    assert "完整结尾" not in chat.toPlainText()
    try:
        chat.open_link(QUrl("tool-copy:0"))
        assert json.loads(app.clipboard().text()) == {"arguments": {}, "result": result}
    finally:
        app.clipboard().clear()
        chat.deleteLater()


def test_tool_details_wrap_with_viewport_and_preserve_json(gui):
    """工具详情中的长参数与返回值不撑宽聊天区，缩放后仍完整可读。"""
    import json
    from PySide6.QtCore import QUrl
    from lalc.repair_chat import RepairChat

    app, _ = gui
    chat = RepairChat()
    arguments = {'path': 'x' * 1500}
    result = {'text': 'long sentence ' * 100}
    chat.upsert_tool(1, 'read-1', 'read', 'tool_execution_start', {'args': arguments})
    chat.upsert_tool(1, 'read-1', 'read', 'tool_execution_end', {'result': result})
    chat.open_link(QUrl('raw:1'))
    chat.open_link(QUrl('tool:0'))
    chat.show()
    heights = []
    try:
        for width in (800, 360, 800):
            chat.resize(width, 400)
            app.processEvents()
            assert chat.horizontalScrollBar().maximum() == 0
            assert chat.document().size().width() <= chat.viewport().width()
            assert json.dumps({'arguments': arguments, 'result': result}, ensure_ascii=False, indent=2) in chat.toPlainText()
            heights.append(chat.document().size().height())
        assert heights[1] > heights[0]
        assert heights[2] == heights[0]
    finally:
        chat.close()


def emit(page, kind, identity="call-1", name="action_contracts", number=1, **fields):
    value = {"type": kind, "toolCallId": identity, **fields}
    value["name" if kind == "repair_tool" else "toolName"] = name
    page.show_event({"round": number, "event": value})


def test_workspace_opens_actual_candidate_without_creating_missing_draft(gui, monkeypatch):
    from PySide6.QtGui import QDesktopServices
    app, window = gui
    page = window.repair_page
    opened = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(str(Path(url.toLocalFile()))) or True)
    monkeypatch.setattr(window, "_interact", lambda operation: operation())
    page.open_workspace()
    assert opened == [str(window.repair_page.host.candidate)]
    shutil.rmtree(window.repair_page.host.candidate)
    with pytest.raises(ValueError, match="初始化 Candidate"):
        page.open_workspace()
    assert not window.repair_page.host.candidate.exists() and len(opened) == 1


def test_removed_panels_return_space_and_answer_does_not_open_diff(gui, monkeypatch):
    app, window = gui
    page = window.repair_page
    assert not hasattr(page, "files") and not hasattr(page, "diff")
    assert not hasattr(page, "refresh_files")
    calls = []
    monkeypatch.setattr(page, "show_diff", lambda: calls.append(True))
    page.host.conversation.log.group = 1
    page.host.conversation.log.record({'type': 'message_end', 'message': {'role': 'assistant', 'content': [
        {'type': 'text', 'text': '{"revise_success": true, "message": "完成"}'}]}})
    page.host.conversation.log.group = 1
    page.answered({"reason": "answered", "requests": 2, "round": 1, "answer": {"message": "完成"}})
    assert not calls
    assert "Agent · 第 1 轮" in page.chat.toPlainText()


@pytest.mark.parametrize("value", ["", "\n".join(f"+{i}: " + "x" * 200 for i in range(100))])
def test_diff_is_modeless_resizable_scrollable_and_readonly(gui, value):
    from PySide6.QtWidgets import QPlainTextEdit
    app, window = gui
    page = window.repair_page
    page.open_diff(value)
    dialog = page.diff_dialog
    assert dialog.isVisible() and not dialog.isModal() and dialog.isSizeGripEnabled()
    text = dialog.findChild(QPlainTextEdit)
    assert text.isReadOnly() and text.toPlainText() == (value or "暂无修改")
    dialog.resize(420, 260)
    app.processEvents()
    assert dialog.width() == 420
    if value:
        assert text.verticalScrollBar().maximum() > 0
        assert text.horizontalScrollBar().maximum() > 0
    dialog.close()


def test_diff_button_reads_current_fixed_baseline(gui):
    from PySide6.QtWidgets import QPlainTextEdit
    app, window = gui
    page = window.repair_page
    file = window.repair_page.host.candidate / "steps.total.py"
    file.write_text(file.read_text(encoding="utf-8").replace("if value > 0", "if value >= 0"), encoding="utf-8")
    expected = window.repair_page.host.diff()
    page.show_diff()
    wait_jobs(app, window)
    assert page.diff_dialog.findChild(QPlainTextEdit).toPlainText() == expected.replace("\r\n", "\n")
    page.diff_dialog.close()


def test_roles_rounds_markdown_and_literal_user_text_are_distinct(gui):
    app, window = gui
    chat = window.repair_page.chat
    chat.add_message("你", "显示 <b>原文</b>", 1)
    chat.add_message("Agent", "## 观察类\n\n- 第一项\n- 第二项\n\n```python\nctx.action('observe.capture_screen')\n```", 1)
    chat.add_message("你", "继续", 2)
    text = chat.toPlainText()
    assert "你 · 第 1 轮" in text and "Agent · 第 1 轮" in text and "你 · 第 2 轮" in text
    assert "<b>原文</b>" in text
    assert "##" not in text and "```" not in text and "观察类" in text
    assert "ctx.action" in text and "#e8f2ff" in chat.toHtml() and "#f2f4f6" in chat.toHtml()


def test_tool_lifecycle_merges_same_call_and_preserves_repeated_calls_and_rounds(gui):
    from PySide6.QtCore import QUrl
    app, window = gui
    page, chat = window.repair_page, window.repair_page.chat
    emit(page, "tool_execution_start", args={"query": "original-argument"})
    emit(page, "repair_tool", arguments={"query": "original-argument"},
         result={"details": {"actions": "contract-result"}})
    chat.open_link(QUrl("raw:1"))
    assert len(chat.entries) == 1 and "等待完成确认" in chat.toPlainText()
    emit(page, "tool_execution_end", result={"content": [{"type": "text", "text": "contract-result"}]}, isError=False)
    assert len(chat.entries) == 1 and "成功" in chat.toPlainText()
    assert len(chat.entries[0]["events"]) == 3 and "contract-result" not in chat.toPlainText()
    chat.anchorClicked.emit(QUrl("tool:0"))
    assert chat.toPlainText().count("contract-result") == 1 and "original-argument" in chat.toPlainText()
    chat.anchorClicked.emit(QUrl("tool:0"))
    assert "contract-result" not in chat.toPlainText()
    emit(page, "tool_execution_end", identity="call-2", result={}, isError=False)
    emit(page, "tool_execution_end", number=2, result={}, isError=False)
    assert len(chat.entries) == 3


@pytest.mark.parametrize("host_failed", [True, False])
def test_tool_error_is_one_updated_diagnostic_with_both_event_sources(gui, host_failed):
    app, window = gui
    page = window.repair_page
    emit(page, "repair_tool", arguments={}, result={"isError": host_failed,
         "details": {"message": "specific host error", "traceback": "host traceback"} if host_failed else {}})
    emit(page, "tool_execution_end", isError=True,
         result={"content": [{"type": "text", "text": "pi read-result error"}]})
    assert len(page.chat.entries) == 1 and page.chat.entries[0]["status"] == "失败"
    assert page.diagnostics.errors.count() == 1
    details = page.diagnostics.errors.currentData()
    assert "repair_tool" in details["events"] and "tool_execution_end" in details["events"]
    page.diagnostics.copy_error()
    assert "pi read-result error" in app.clipboard().text()
    if host_failed:
        assert "host traceback" in app.clipboard().text()
    page.new()
    assert not page.chat.entries and not page.chat.tools and not page.tool_errors


def test_native_read_edit_and_validation_keep_completion_rows(gui):
    _, window = gui
    page = window.repair_page
    chat = page.chat
    chat.add_message("你", "请局部修改文件", 1)
    viewport = chat.viewport()
    during_update = []
    chat.document().contentsChanged.connect(lambda: during_update.append(viewport.updatesEnabled()))
    for name in ("read", "edit"):
        emit(page, "tool_execution_start", identity=name, name=name)
        assert viewport.updatesEnabled() and "请局部修改文件" in chat.toPlainText()
        emit(page, "tool_execution_end", identity=name, name=name, result={}, isError=False)
    emit(page, "validation", identity="validation-1", name="validate", ok=True, errors=[])
    emit(page, "tool_execution_end", identity="validation-1", name="validate", result={}, isError=False)
    assert during_update and not any(during_update)
    assert viewport.updatesEnabled()
    assert [entry["name"] for entry in chat.entries[1:]] == ["read", "edit", "validate"]
    assert all(entry["status"] == "成功" for entry in chat.entries[1:])


def test_history_scroll_position_is_kept_and_bottom_can_follow(gui):
    app, window = gui
    page, chat = window.repair_page, window.repair_page.chat
    window.switchTo(page)
    window.resize(900, 800)
    window.show()
    app.processEvents()
    for i in range(12):
        chat.add_message("Agent", "段落内容\n\n" * 20, i + 1)
    app.processEvents()
    bar = chat.verticalScrollBar()
    assert bar.maximum() > 0
    position = bar.maximum() // 3
    bar.setValue(position)
    chat.add_message("Agent", "新的内容", 13)
    app.processEvents()
    assert bar.value() == position
    bar.setValue(bar.maximum())
    chat.add_message("你", "继续", 14)
    app.processEvents()
    assert bar.value() == bar.maximum()


def test_navigation_and_thinking_markdown(gui):
    """完整思考按 Markdown 显示，导航按视口轮次跳转并恢复贴底。"""
    from PySide6.QtCore import QUrl
    from PySide6.QtTest import QTest
    from lalc.repair_chat import RepairChat

    app, _ = gui
    chat = RepairChat()
    chat.resize(500, 250)
    chat.show()
    for number in (1, 2):
        chat.add_message('你', f'Question {number}', number)
        chat.remember_message(number, [{'type': 'thinking', 'thinking': '# Heading\n\n- Item\n\n' + 'long text\n\n' * 80}])
        chat.open_link(QUrl(f'raw:{number}'))
    app.processEvents()
    assert set(chat.round_positions) == {1, 2}
    assert set(chat.question_positions) == {1, 2}
    assert '# Heading' not in chat.toPlainText()
    assert 'Heading' in chat.toPlainText() and 'Item' in chat.toPlainText()
    bar = chat.verticalScrollBar()
    QTest.qWait(200)
    chat.go_to_bottom()
    QTest.qWait(200)
    assert not chat.up_button.isHidden() and chat.down_button.isHidden(), (bar.value(), bar.maximum(), chat._following)
    chat.up_button.click()
    app.processEvents()
    assert chat.up_button.isHidden() and not chat.down_button.isHidden()
    chat.down_button.click()
    app.processEvents()
    assert bar.value() == bar.maximum() and chat.down_button.isHidden()
    chat.add_message('Agent', 'new content\n' * 30, 2)
    app.processEvents()
    assert bar.value() == bar.maximum()
    chat.close()


@pytest.mark.parametrize("at_bottom", [True, False])
@pytest.mark.parametrize("resize", [True, False])
@pytest.mark.parametrize("expanded", [True, False])
def test_long_chat_tool_updates_follow_only_when_at_bottom(gui, at_bottom, resize, expanded):
    app, window = gui
    page, chat = window.repair_page, window.repair_page.chat
    window.switchTo(page)
    window.resize(900, 800)
    window.show()
    app.processEvents()
    chat.activity(1)["expanded"] = expanded
    chat.add_message('Agent', '已有回答\n\n' * 100, 1)
    for number in range(150):
        chat.upsert_tool(1, f"previous-{number}", "read", "tool_execution_end", {"result": {}})
    app.processEvents()
    bar = chat.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum() if at_bottom else bar.maximum() // 3)
    position = bar.value()
    for kind in ("tool_execution_start", "repair_tool", "tool_execution_end"):
        if resize:
            # 布局调整和工具事件可能在同一轮界面事件处理中发生。
            window.resize(window.width(), window.height() - 20)
        emit(page, kind, result={}, isError=False)
        app.processEvents()
        assert bar.value() == (bar.maximum() if at_bottom else position)


@pytest.mark.parametrize('at_bottom', [True, False])
def test_working_timer_keeps_following_when_title_wraps(gui, at_bottom):
    """计时刷新引起标题增高时继续贴底；主动上滚后保留位置，回到底部恢复跟随。"""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from lalc.repair_chat import RepairChat

    app, _ = gui
    chat = RepairChat()
    chat.resize(360, 250)
    chat.add_message('你', '已有内容\n' * 100, 1)
    chat.start_work(1)
    chat.show()
    app.processEvents()
    bar = chat.verticalScrollBar()
    bar.setValue(bar.maximum() if at_bottom else bar.maximum() // 3)
    position, maximum = bar.value(), bar.maximum()
    try:
        # 模拟计时文字换行后的标题增长，避免依赖平台字体的具体换行宽度。
        chat.activity(1)['status'] = '长标题 ' * 100
        chat.working_timer.timeout.emit()
        app.processEvents()
        assert bar.maximum() > maximum
        assert bar.value() == (bar.maximum() if at_bottom else position)
        QTest.keyClick(chat, Qt.Key.Key_PageUp)
        position = bar.value()
        chat.upsert_tool(1, 'a', 'read', 'tool_execution_start', {'args': {}})
        app.processEvents()
        assert bar.value() == position
        QTest.keyClick(bar, Qt.Key.Key_End)
        assert bar.value() == bar.maximum()
        chat.add_message('Agent', '新回答\n' * 50, 1)
        app.processEvents()
        assert bar.value() == bar.maximum()
    finally:
        chat.stop_work()
        chat.close()


def test_collapsing_process_at_bottom_keeps_following_new_answer(gui):
    """手动收起过程后视角仍在底部时，后续回复继续跟随。"""
    from PySide6.QtCore import QUrl
    from lalc.repair_chat import RepairChat

    app, _ = gui
    chat = RepairChat()
    chat.resize(360, 250)
    chat.add_message('你', '问题\n' * 100, 1)
    chat.remember_message(1, [{'type': 'thinking', 'thinking': '思考\n' * 100}])
    chat.show()
    app.processEvents()
    bar = chat.verticalScrollBar()
    try:
        chat.open_link(QUrl('raw:1'))
        app.processEvents()
        bar.setValue(bar.maximum())
        chat.open_link(QUrl('raw:1'))
        app.processEvents()
        assert bar.value() == bar.maximum()
        chat.add_message('Agent', '新回答\n' * 100, 1)
        app.processEvents()
        assert bar.value() == bar.maximum()
        older = []
        chat.olderRequested.connect(lambda: older.append(True))
        chat.resize(360, 10000)
        app.processEvents()
        assert bar.maximum() == 0
        assert not older
    finally:
        chat.close()


def test_completed_working_time_survives_history_reload_and_prepend(gui):
    """结束耗时从轮次事件恢复；无耗时记录的历史不推算或显示耗时。"""
    from lalc.i18n import tr
    from lalc.repair_chat import working_duration

    app, window = gui
    page, chat = window.repair_page, window.repair_page.chat
    log = page.host.conversation.log
    completed = {'type': 'round_finished', 'reason': 'answered', 'duration_seconds': 65}
    chat.start_work(1)
    page.show_event({'round': 1, 'event': completed})
    label = tr('Worked for {0}').format(working_duration(65))
    assert label in chat.toPlainText()
    assert not chat.working_timer.isActive()
    for number, result in ((1, completed), (2, {'type': 'round_finished', 'reason': 'answered'})):
        log.group = number
        log.record({'type': 'session_message', 'message': {'role': 'user', 'content': [
            {'type': 'text', 'text': f'question {number}\n' * 30}]}})
        log.record(result)
    page.reload_history()
    assert tr('Worked for {0}').split('{0}')[0] not in chat.toPlainText()
    page.load_older_history()
    wait_jobs(app, window)
    assert label in chat.toPlainText()
    assert chat.activity(1)['duration_seconds'] == 65
    assert 'duration_seconds' not in chat.activity(2)
    assert not chat.working_timer.isActive()


@pytest.mark.parametrize('duration', [None, 0, -1, 'unknown'])
def test_completed_working_time_displays_only_recorded_valid_duration(gui, duration):
    """零秒仍是有效耗时；缺失或无效记录不显示结束耗时。"""
    from lalc.i18n import tr

    _, window = gui
    page, chat = window.repair_page, window.repair_page.chat
    event = {'type': 'round_finished'}
    if duration is not None:
        event['duration_seconds'] = duration
    chat.start_work(1)
    page.show_event({'round': 1, 'event': event})
    assert (tr('Worked for {0}').split('{0}')[0] in chat.toPlainText()) == (duration == 0)
    assert not chat.working_timer.isActive()


def test_process_timeline_orders_thinking_and_tools_with_nested_collapse(gui):
    """过程和工具详情两级折叠，失败仅节点标红，最终回答在外层。"""
    from PySide6.QtCore import QUrl
    from lalc.repair_chat import RepairChat

    _, _ = gui
    chat = RepairChat()
    chat.add_message('你', 'question', 1)
    chat.remember_message(1, [{'type': 'thinking', 'thinking': 'first thought'},
                             {'type': 'toolCall', 'name': 'read', 'arguments': {'path': 'secret argument'}}])
    chat.upsert_tool(1, 'a', 'read', 'tool_execution_start', {'args': {'path': 'secret argument'}})
    chat.upsert_tool(1, 'a', 'read', 'tool_execution_end', {'isError': True, 'result': {'error': 'failure body'}})
    chat.remember_message(1, [{'type': 'thinking', 'thinking': 'second thought'}])
    chat.add_message('Agent', 'final answer', 1)
    assert not chat.activity(1)['expanded']
    assert 'first thought' not in chat.toPlainText() and 'read' not in chat.toPlainText()
    assert 'final answer' in chat.toPlainText()
    chat.open_link(QUrl('raw:1'))
    text = chat.toPlainText()
    assert text.index('first thought') < text.index('read') < text.index('second thought') < text.index('final answer')
    assert 'secret argument' in text and 'failure body' not in text
    assert '#9e1c1c' in chat.toHtml() and '失败' in text
    chat.open_link(QUrl('tool:1'))
    assert 'secret argument' in chat.toPlainText() and 'failure body' in chat.toPlainText()
    chat.open_link(QUrl('raw:1'))
    assert 'failure body' not in chat.toPlainText() and 'final answer' in chat.toPlainText()
    chat.open_link(QUrl('raw:1'))
    assert 'failure body' in chat.toPlainText()


def test_skills_menu_opens_persistent_source_and_preserves_edits(gui, monkeypatch):
    """菜单可初始化持久化源目录，重复打开不会覆盖用户修改。"""
    from PySide6.QtGui import QDesktopServices
    _, window = gui
    page = window.repair_page
    opened = []
    monkeypatch.setattr(QDesktopServices, 'openUrl', lambda url: opened.append(str(Path(url.toLocalFile()))) or True)
    monkeypatch.setattr(window, '_interact', lambda operation: operation())
    root = window.service.data_root / 'skills'
    page.skills_action.trigger()
    assert opened == [str(root)]
    skill = root / 'workflow-development' / 'SKILL.md'
    assert skill.is_file()
    skill.write_text('custom content', encoding="utf-8")
    page.skills_action.trigger()
    assert opened == [str(root), str(root)] and skill.read_text(encoding="utf-8") == 'custom content'


def test_tool_links_follow_reordered_history_entries(gui):
    """补载旧轮并重排后，详情链接仍指向原工具。"""
    from PySide6.QtCore import QUrl
    from lalc.repair_chat import RepairChat

    _, _ = gui
    chat = RepairChat()
    recent = chat.upsert_tool(2, 'recent', 'read', 'tool_execution_end', {'result': {'text': 'recent result'}})
    older = chat.upsert_tool(1, 'older', 'read', 'tool_execution_end', {'result': {'text': 'older result'}})
    chat.entries[:] = [older, recent]
    chat.activity(1)['expanded'] = True
    chat.activity(2)['expanded'] = True
    chat.render()
    assert 'tool:0' in chat.activity_html(1) and 'tool:1' in chat.activity_html(2)
    chat.open_link(QUrl('tool:0'))
    assert 'older result' in chat.toPlainText() and 'recent result' not in chat.toPlainText()
    chat.open_link(QUrl('tool:1'))
    assert 'recent result' in chat.toPlainText()


@pytest.mark.parametrize('release_at_bottom', [True, False])
def test_slider_drag_defers_updates_until_release(gui, release_at_bottom):
    """持续抓住滑块时范围不变，松手合并新内容并按最终位置决定跟随。"""
    from lalc.repair_chat import RepairChat

    app, _ = gui
    chat = RepairChat()
    chat.resize(500, 350)
    chat.show()
    try:
        chat.add_message('Agent', '已有内容\n\n' * 100, 1)
        app.processEvents()
        bar = chat.verticalScrollBar()
        maximum = bar.maximum()
        assert maximum > 0
        bar.setSliderDown(True)
        bar.setSliderPosition(maximum // 3)
        chat.add_message('Agent', '拖动期间的新内容\n\n' * 30, 2)
        chat.set_activity('状态更新', 2)
        chat.render(follow=False)
        app.processEvents()
        assert len(chat.entries) == 2
        assert '拖动期间的新内容' not in chat.toPlainText()
        assert bar.maximum() == maximum
        assert bar.isSliderDown()
        bar.setSliderPosition(maximum if release_at_bottom else maximum // 2)
        position = bar.value()
        bar.setSliderDown(False)
        app.processEvents()
        assert '拖动期间的新内容' in chat.toPlainText()
        assert '状态更新' in chat.toPlainText()
        assert bar.maximum() > maximum
        assert bar.value() == (bar.maximum() if release_at_bottom else position)
        chat.add_message('Agent', '松手后的更新\n\n' * 10, 3)
        app.processEvents()
        assert bar.value() == (bar.maximum() if release_at_bottom else position)
    finally:
        chat.close()
        chat.deleteLater()
