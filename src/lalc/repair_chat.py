"""Agent Repair 的分轮对话呈现；界面合并工具状态，原始事件不丢弃。"""

from datetime import date, datetime
from html import escape
import json
import time

from PySide6.QtCore import QEvent, QSize, Signal, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QTextDocument, QTextCursor, QImage
from PySide6.QtWidgets import QApplication, QHBoxLayout, QTextBrowser, QWidget
from qfluentwidgets import FluentIcon, TransparentToolButton, isDarkTheme, qconfig, setCustomStyleSheet

from .appearance import DARK_ACCENT
from .i18n import tr
from .agent_prompts import user_message_text, chat_title


def raw_output_text(content):
    """同一格式呈现实时内容与已落盘的完整模型消息。"""
    parts = []
    for part in content:
        kind = part.get('type')
        if kind == 'text':
            parts.append(part.get('text', ''))
        elif kind == 'thinking':
            parts.append(part.get('thinking', ''))
        elif kind == 'toolCall':
            arguments = part.get('partialArgs')
            if arguments is None:
                arguments = json.dumps(part.get('arguments', {}), ensure_ascii=False)
            parts.append(part.get('name', '') + '\n' + arguments)
    return '\n\n'.join(part for part in parts if part)


def process_text_parts(content):
    """提取过程段落；工具参数留在工具节点，最终业务回答由外层呈现。"""
    for part in content:
        kind = part.get('type')
        if kind not in {'thinking', 'text'}:
            continue
        value = part.get('thinking' if kind == 'thinking' else 'text', '')
        if kind == 'text':
            try:
                answer = json.loads(value)
            except (ValueError, TypeError):
                answer = None
            if isinstance(answer, dict) and 'message' in answer and 'revise_success' in answer:
                continue
        if value:
            yield value


def markdown_body(text):
    """以禁用原始 HTML 的 Markdown 呈现模型内容。"""
    document = QTextDocument()
    document.setMarkdown(text, QTextDocument.MarkdownFeature.MarkdownDialectGitHub
                         | QTextDocument.MarkdownFeature.MarkdownNoHTML)
    return document.toHtml().split('<body', 1)[1].split('>', 1)[1].rsplit('</body>', 1)[0]


def working_duration(seconds):
    """工作时长只按秒、分秒或时分显示，不引入更大的时间单位。"""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return tr('{0}s').format(seconds)
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return tr('{0}m {1}s').format(minutes, seconds)
    hours, minutes = divmod(minutes, 60)
    return tr('{0}h {1}m').format(hours, minutes)


class MessageActions(QWidget):
    """在富文本正文下方提供可聚焦的原生按钮，复制反馈独立于聊天重绘。"""

    def __init__(self, entry, edit, parent):
        super().__init__(parent)
        self.entry = entry
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.copy = self.add_button(FluentIcon.COPY, tr('Copy message'))
        self.copy.clicked.connect(self.copy_message)
        self.copy_timer = QTimer(self)
        self.copy_timer.setSingleShot(True)
        self.copy_timer.timeout.connect(self.reset_copy)
        self.edit = None
        if entry['role'] == '你':
            self.edit = self.add_button(FluentIcon.EDIT, tr('Edit message'))
            self.edit.clicked.connect(lambda: edit.emit(entry))
        self.setFixedSize(self.sizeHint())

    def add_button(self, icon, label):
        button = TransparentToolButton(icon, self)
        button.setFixedSize(26, 26)
        button.setIconSize(QSize(14, 14))
        button.setAccessibleName(label)
        button.setToolTip(label)
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        style = ('TransparentToolButton:hover { background: #d4e0ee; } '
                 'TransparentToolButton:focus { border: 1px solid #46698e; }')
        setCustomStyleSheet(button, style, (
            'TransparentToolButton:hover { background: #475369; } '
            f'TransparentToolButton:focus {{ border: 1px solid {DARK_ACCENT}; }}'
        ))
        self.layout().addWidget(button)
        return button

    def copy_message(self):
        QApplication.clipboard().setText(self.entry['text'])
        self.copy.setIcon(FluentIcon.ACCEPT)
        self.copy.setToolTip(tr('Copied successfully'))
        self.copy_timer.start(1200)

    def reset_copy(self):
        self.copy.setIcon(FluentIcon.COPY)
        self.copy.setToolTip(tr('Copy message'))


class RepairChat(QTextBrowser):
    """用原生富文本区呈现角色与 Markdown，按调用 ID 合并可展开工具记录。"""

    olderRequested = Signal()
    editRequested = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.batch_render = False
        self._rendering = False
        self._following = True
        self._render_pending = False
        self.entries = []
        self.attachment_trays = {}
        self.attachment_positions = {}
        self.message_actions = {}
        self.action_positions = {}
        self.round_positions = {}
        self.question_positions = {}
        self.edit_enabled = True
        self.round_times = {}
        self.tools = {}
        self.activities = {}
        self.activity_round = 0
        self.working_round = None
        self.working_started = None
        self.working_timer = QTimer(self)
        self.working_timer.setInterval(1000)
        self.working_timer.timeout.connect(self.render)
        self.setOpenLinks(False)
        self.anchorClicked.connect(self.open_link)
        self.verticalScrollBar().sliderReleased.connect(self._slider_released)
        self.verticalScrollBar().valueChanged.connect(self._scroll_changed)
        self.verticalScrollBar().rangeChanged.connect(self._scroll_range_changed)
        self.verticalScrollBar().valueChanged.connect(self.position_inline_widgets)
        self.up_button = self._navigation_button(FluentIcon.UP, tr('Back to this question'))
        self.down_button = self._navigation_button(FluentIcon.DOWN, tr('Back to bottom'))
        self.up_button.clicked.connect(self.go_to_question)
        self.down_button.clicked.connect(self.go_to_bottom)
        self.verticalScrollBar().valueChanged.connect(self.update_navigation)
        self.verticalScrollBar().rangeChanged.connect(self.update_navigation)
        qconfig.themeChangedFinished.connect(self.refresh_theme)

    def _navigation_button(self, icon, label):
        button = TransparentToolButton(icon, self.viewport())
        button.setFixedSize(36, 36)
        button.setToolTip(label)
        button.setAccessibleName(label)
        setCustomStyleSheet(button, 'TransparentToolButton { background: white; border: 1px solid #c5c9ce; border-radius: 18px; }',
                            'TransparentToolButton { background: #30343b; border: 1px solid #717a85; border-radius: 18px; }')
        button.hide()
        return button

    def update_navigation(self, *_):
        """按视口顶部所在轮次显示跳转入口，并悬浮在记录底部。"""
        if self._rendering or self.batch_render:
            return
        position = self.cursorForPosition(self.viewport().rect().topLeft()).position()
        rounds = [(pos, number) for number, pos in self.round_positions.items() if pos <= position]
        number = max(rounds)[1] if rounds else None
        question = self.question_positions.get(number)
        cursor = QTextCursor(self.document())
        if question is not None:
            cursor.setPosition(question)
        show_up = question is not None and self.cursorRect(cursor).top() < 0
        bar = self.verticalScrollBar()
        show_down = bar.value() < bar.maximum() - 2
        if (not show_up and self.up_button.hasFocus()) or (not show_down and self.down_button.hasFocus()):
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        self.up_button.setVisible(show_up)
        self.down_button.setVisible(show_down)
        buttons = [button for button in (self.up_button, self.down_button) if not button.isHidden()]
        x = (self.viewport().width() - len(buttons) * 36 - max(0, len(buttons) - 1) * 8) // 2
        for button in buttons:
            button.move(x, max(0, self.viewport().height() - 44))
            button.raise_()
            x += 44

    def go_to_bottom(self):
        """回到底部并在后续延迟排版时继续跟随。"""
        self._rendering = True
        self.document().documentLayout().documentSize()
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())
        self._rendering = False
        self._following = True
        bar.setValue(bar.maximum())
        self.update_navigation()

    def go_to_question(self):
        """回到视口顶部所在轮次的用户提问。"""
        position = self.cursorForPosition(self.viewport().rect().topLeft()).position()
        rounds = [(pos, number) for number, pos in self.round_positions.items() if pos <= position]
        if rounds:
            question = self.question_positions.get(max(rounds)[1])
            if question is not None:
                cursor = QTextCursor(self.document())
                cursor.setPosition(question)
                self.verticalScrollBar().setValue(self.verticalScrollBar().value() + self.cursorRect(cursor).top())

    def refresh_theme(self):
        """按新主题重绘已显示的对话，并沿用当前滚动状态。"""
        if self.entries or self.activities:
            self.render()

    def _slider_released(self):
        """松手后按最终位置恢复跟随，并合并刷新拖动期间积累的内容。"""
        bar = self.verticalScrollBar()
        self._following = bar.value() >= bar.maximum() - 2
        pending = self._render_pending
        self._render_pending = False
        if pending:
            self.render()

    def _scroll_changed(self, value):
        if self._rendering or self.batch_render:
            return
        self._following = value >= self.verticalScrollBar().maximum() - 2
        if value == 0:
            self.olderRequested.emit()

    def _scroll_range_changed(self, minimum, maximum):
        """延迟排版或窗口缩放改变高度时，沿用更新前的贴底选择。"""
        if self._following and not self._rendering and not self.batch_render and not self.verticalScrollBar().isSliderDown():
            self._rendering = True
            self.verticalScrollBar().setValue(maximum)
            self._rendering = False

    def wheelEvent(self, event):
        if event.angleDelta().y() > 0 and self.verticalScrollBar().value() == 0:
            self.olderRequested.emit()
        super().wheelEvent(event)

    def clear(self):
        self.stop_work()
        self._render_pending = False
        for widget in (*self.attachment_trays.values(), *self.message_actions.values()):
            widget.hide()
            widget.deleteLater()
        self.attachment_trays.clear()
        self.attachment_positions.clear()
        self.message_actions.clear()
        self.action_positions.clear()
        self.round_positions.clear()
        self.question_positions.clear()
        self.round_times.clear()
        self.entries.clear()
        self.tools.clear()
        self.activities.clear()
        self.activity_round = 0
        super().clear()
        self._following = True

    def start_work(self, number):
        """仅现场轮次启动单调时钟；状态切换和工具调用不重置计时。"""
        self.working_round, self.working_started = number, time.monotonic()
        self.working_timer.start()

    def stop_work(self):
        """轮次结束或清理时停止界面计时，不向模型或日志写入时钟。"""
        self.working_timer.stop()
        self.working_round = self.working_started = None

    def activity(self, number=None):
        """每轮独立保存生成过程和展开选择，避免续聊覆盖上一轮。"""
        number = self.activity_round if number is None else number
        return self.activities.setdefault(number, {'status': '', 'tooltip': '', 'messages': [],
                                                   'pending': '', 'expanded': False, 'timeline': []})

    def remember_message(self, number, content):
        """复用完整消息记录保留生成过程，不新增逐片持久化或迁移。"""
        self.activity_round = number
        activity = self.activity(number)
        text = raw_output_text(content)
        if text:
            activity['messages'].append(text)
        for part in content:
            activity['timeline'].extend((('thinking', text) if part.get('type') == 'thinking' else text)
                                        for text in process_text_parts([part]))
        activity['pending'] = ''
        self.render()

    def set_activity(self, status, round_number, tooltip=""):
        """状态与生成过程位于对应轮次回复顶部。"""
        self.activity_round = round_number
        activity = self.activity()
        unchanged_empty = not status and not activity['status'] and not activity['messages'] and not activity['pending']
        activity.update(status=status, tooltip=tooltip)
        if not unchanged_empty:
            self.render()

    def activity_html(self, number):
        """真实状态作折叠标题；模型内容按 Markdown 呈现。"""
        activity = self.activity(number)
        has_content = bool(activity['timeline'] or activity['pending'])
        duration = activity.get('duration_seconds')
        title = escape(tr('Thinking and tools'))
        if activity['status']:
            title += ' · ' + escape(activity['status'])
        if self.working_round == number and self.working_started is not None:
            title += ' · ' + escape(tr('Working for {0}').format(working_duration(time.monotonic() - self.working_started)))
        elif duration is not None:
            title += ' · ' + escape(tr('Worked for {0}').format(working_duration(duration)))
        tooltip = escape(activity['tooltip'], quote=True)
        text = '#b5bdc7' if isDarkTheme() else '#606970'
        line = '#717a85' if isDarkTheme() else '#c5c9ce'
        if has_content:
            arrow = '▾' if activity['expanded'] else '▸'
            title = f'<a href="raw:{number}" title="{tooltip}" style="color:{text};text-decoration:none">{title} {arrow}</a>'
        elif not activity['status'] and duration is None:
            return ''
        body = f'<p style="color:{text}" title="{tooltip}">{title}</p>'
        if has_content and activity['expanded']:
            nodes = list(activity['timeline'])
            if activity['pending']:
                nodes.append(activity['pending'])
            body += '<table width="100%" cellspacing="0" cellpadding="6">'
            for node in nodes:
                if isinstance(node, dict):
                    content = self.tool_html(node)
                elif isinstance(node, tuple):
                    content = markdown_body(node[1])
                else:
                    content = '<pre style="white-space: pre-wrap">' + escape(node) + '</pre>'
                body += (f'<tr><td width="18" valign="top" style="border-left:1px solid {line};color:{text}">•</td>'
                         '<td>' + content + '</td></tr>')
            body += '</table>'
        return body

    def add_message(self, role, text, round_number=0, *, attachments=()):
        self.entries.append({"role": role, "text": text, "round": round_number, 'attachments': list(attachments)})
        self.render()

    def set_round_time(self, number, value):
        """保留最早取得的有效轮次时间，渲染时转换到本机时区。"""
        if not number or number in self.round_times or not isinstance(value, str):
            return
        try:
            stamp = datetime.fromisoformat(value)
            stamp.astimezone()
        except (ValueError, OverflowError, OSError):
            return
        self.round_times[number] = stamp
        self.render()

    def set_edit_enabled(self, enabled):
        if self.edit_enabled != enabled:
            self.edit_enabled = enabled
            for actions in self.message_actions.values():
                if actions.edit is not None:
                    actions.edit.setEnabled(enabled)

    def position_inline_widgets(self, *_):
        """托盘和操作按钮跟随各自的富文本占位，保持原生滚动与焦点。"""
        for positions, widgets in ((self.attachment_positions, self.attachment_trays),
                                   (self.action_positions, self.message_actions)):
            for key, position in positions.items():
                cursor = QTextCursor(self.document())
                cursor.setPosition(position)
                rect = self.cursorRect(cursor)
                widgets[key].move(rect.topLeft())

    def eventFilter(self, watched, event):
        if (isinstance(watched, TransparentToolButton) and event.type() == QEvent.Type.FocusIn
                and event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)):
            top = watched.parentWidget().y() + watched.y()
            bottom = top + watched.height()
            bar = self.verticalScrollBar()
            bar.setValue(bar.value() + min(0, top) + max(0, bottom - self.viewport().height()))
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'up_button'):
            self.update_navigation()
        if hasattr(self, 'attachment_trays') and self.attachment_trays and not self._rendering:
            self.render(follow=False)

    def upsert_tool(self, round_number, call_id, name, kind, event):
        """同轮同 ID 更新一条记录；错误状态保留，宿主结果不冒充 pi 完成。"""
        key = (round_number, call_id)
        if key not in self.tools:
            entry = {"role": "工具", "round": round_number, "name": name, "events": {}, "expanded": False, "index": len(self.entries)}
            self.tools[key] = entry
            self.entries.append(entry)
            self.activity(round_number)['timeline'].append(entry)
        entry = self.tools[key]
        entry["events"][kind] = event
        entry["failed"] = any(value.get("isError") or value.get("result", {}).get("isError")
                              or value.get("ok") is False for value in entry["events"].values())
        if entry["failed"]:
            entry["status"] = "失败"
        elif "tool_execution_end" in entry["events"] or str(call_id).startswith("manual-"):
            entry["status"] = "成功"
        elif "repair_tool" in entry["events"] or "validation" in entry["events"]:
            entry["status"] = "等待完成确认"
        else:
            entry["status"] = "执行中"
        self.render()
        return entry

    def tool_html(self, entry):
        """工具摘要保留独立折叠与失败颜色，嵌入本轮过程节点。"""
        if isDarkTheme():
            color = "#ff9c94" if entry["failed"] else "#dddddd"
        else:
            color = "#9e1c1c" if entry["failed"] else "#333333"
        status = {"失败": tr("Failed"), "成功": tr("Succeeded"),
                  "等待完成确认": tr("Awaiting completion"), "执行中": tr("In progress")}[entry["status"]]
        title = tr('Tool: {0} · {1}').format(escape(entry['name']), status)
        events = entry['events']
        arguments = events.get('repair_tool', {}).get('arguments', events.get('tool_execution_start', {}).get('args', {}))
        if isinstance(arguments, dict):
            details = []
            for key in ('path', 'filename', 'run_id', 'logical_name', 'asset', 'manifest_id', 'query', 'keyword'):
                value = arguments.get(key)
                if isinstance(value, (str, int)) and str(value):
                    text = str(value).replace('\n', ' ')
                    details.append((key + '=' if key == 'run_id' else '') + (text[:97] + '…' if len(text) > 100 else text))
                if len(details) == 2:
                    break
            if details:
                title += ' · ' + escape(' · '.join(details))
        toggle = tr('Hide details') if entry["expanded"] else tr('Show details')
        body = f'<p style="color:{color}">{title}　<a href="tool:{entry['index']}">{toggle}</a></p>'
        if entry["expanded"]:
            remaining = 16_000
            preview = []
            for part in json.JSONEncoder(ensure_ascii=False, indent=2).iterencode(self.tool_details(entry)):
                preview.append(part[:remaining])
                if len(part) > remaining:
                    body += (f'<p>{tr("Showing a preview of large tool details.")} '
                             f'<a href="tool-copy:{entry["index"]}">{tr("Copy full JSON")}</a></p>')
                    break
                remaining -= len(part)
            body += '<pre style="white-space: pre-wrap">' + escape(''.join(preview)) + '</pre>'
        return body

    @staticmethod
    def tool_details(entry):
        """预览和复制使用相同的参数与结果，保留宿主和 pi 的错误信息。"""
        events = entry["events"]
        host, end = events.get("repair_tool", {}), events.get("tool_execution_end", {})
        result = host.get("result", end.get("result", {}))
        if isinstance(result, dict):
            result = result.get("details", result)
        if "validation" in events:
            value = events["validation"]
            result = {"ok": value["ok"], "errors": value.get("errors", [])}
        shown = {"arguments": host.get("arguments", events.get("tool_execution_start", {}).get("args", {})),
                 "result": result}
        if host and end.get("isError") and not host.get("result", {}).get("isError"):
            shown["pi_error"] = end.get("result")
        return shown

    def format_retry(self, round_number):
        """同轮格式纠正只占一条系统摘要；每次实际重试仍准确计数。"""
        entry = next((entry for entry in self.entries if 'format_retry' in entry and entry['round'] == round_number), None)
        if entry is None:
            entry = {'role': '系统', 'round': round_number, 'format_retry': 0}
            self.entries.append(entry)
        entry['format_retry'] += 1
        entry['text'] = tr('Response format did not match JSON; automatic retries: {0}.').format(entry['format_retry'])
        self.render()

    def open_link(self, url):
        if url.scheme() == "raw":
            if not url.path().isdigit() or int(url.path()) not in self.activities:
                return
            activity = self.activities[int(url.path())]
            activity['expanded'] = not activity['expanded']
            self.render(follow=False)
        elif url.scheme() in {"tool", "tool-copy"}:
            if not url.path().isdecimal() or int(url.path()) >= len(self.entries):
                return
            entry = self.entries[int(url.path())]
            if entry["role"] != "工具":
                return
            if url.scheme() == "tool":
                entry["expanded"] = not entry["expanded"]
                self.render(follow=False)
            else:
                QApplication.clipboard().setText(json.dumps(self.tool_details(entry), ensure_ascii=False, indent=2))
        elif url.scheme() in {"http", "https"}:
            QDesktopServices.openUrl(url)

    def render(self, *, follow=True):
        """更新沿用贴底选择；主动展开详情或补载历史时保留阅读位置。"""
        if self.batch_render:
            return
        bar = self.verticalScrollBar()
        if bar.isSliderDown():
            # 重建文档会改变滑块范围；拖动时只更新数据，松手后统一绘制。
            self._render_pending = True
            return
        self._rendering = True
        position = bar.value()
        self._following = self._following and follow
        parts, previous_round = [], None
        dark = isDarkTheme()
        backgrounds = ({"你": "#26394c", "Agent": "#2e3136"} if dark else {"你": "#e8f2ff", "Agent": "#f2f4f6"})
        foreground = "#edf2f8" if dark else "#172b4d"
        today = date.today()
        # 每轮折叠区跟随该轮用户消息，续聊仍保留旧轮次内容。
        activity_indices = {}
        for index, entry in enumerate(self.entries):
            if entry['role'] == '工具':
                entry['index'] = index
            activity_indices.setdefault(entry['round'], index)
            if entry['role'] == '你':
                activity_indices[entry['round']] = index + 1
        activity_at = {}
        for number in self.activities:
            activity_at.setdefault(activity_indices.get(number, len(self.entries)), []).append(number)
        for index, entry in enumerate(self.entries):
            for number in activity_at.get(index, []):
                parts.append(self.activity_html(number))
            number, role = entry["round"], entry["role"]
            if number and number != previous_round:
                heading = tr('<hr><p><b>Round {0}</b></p>').format(number)
                heading = heading.replace('<b>', f'<b><a name="round-{number}">', 1).replace('</b>', '</a></b>', 1)
                if number in self.round_times:
                    stamp = self.round_times[number].astimezone()
                    tooltip = escape(stamp.strftime('%Y-%m-%d %H:%M:%S %Z'))
                    color = '#b5bdc7' if dark else '#68788b'
                    shown_time = stamp.strftime('%H:%M:%S' if stamp.date() == today else '%Y-%m-%d %H:%M:%S')
                    time_label = f'&nbsp;&nbsp;<span style="color:{color}" title="{tooltip}">{shown_time}</span>'
                    heading = heading.removesuffix('</p>') + time_label + '</p>'
                parts.append(heading)
                previous_round = number
            if role == "工具":
                continue
            shown_role = {"你": tr("You"), "系统": tr("System")}.get(role, role)
            heading = escape(shown_role) + (tr(' · Round {0}').format(number) if number else "")
            if role == '你' and number:
                heading = f'<a name="question-{number}">{heading}</a>'
            background = backgrounds.get(role, "#443722" if dark else "#fff6dd")
            if role == "Agent":
                body = markdown_body(entry['text'])
                if dark:
                    body = body.replace('<span style=" color:#0000ff;">', f'<span style=" color:{DARK_ACCENT};">')
            else:
                body = "<p>" + escape(entry["text"]).replace("\n", "<br>") + "</p>"
            key = id(entry)
            if entry.get('attachments'):
                from .chat_attachments import AttachmentTray
                if key not in self.attachment_trays:
                    tray = AttachmentTray(self.viewport())
                    tray.set_items(entry['attachments'])
                    tray.geometryChanged.connect(lambda: self.render(follow=False))
                    self.attachment_trays[key] = tray
                tray = self.attachment_trays[key]
                tray.setFixedWidth(max(1, self.viewport().width() - 48))
                tray.reflow()
                body = (f'<p><img src="attachment-tray:{key}" width="{tray.width()}" '
                        f'height="{tray.height()}" /></p>' + body)
            if role in {'你', 'Agent'}:
                if key not in self.message_actions:
                    actions = MessageActions(entry, self.editRequested, self.viewport())
                    actions.copy.installEventFilter(self)
                    if actions.edit is not None:
                        actions.edit.installEventFilter(self)
                        actions.edit.setEnabled(self.edit_enabled)
                    self.message_actions[key] = actions
                    actions.show()
                actions = self.message_actions[key]
                body += (f'<p><img src="message-actions:{key}" width="{actions.width()}" '
                         f'height="{actions.height()}" /></p>')
            parts.append(f'<table width="100%" cellspacing="0" cellpadding="10" bgcolor="{background}" '
                         f'style="color:{foreground}"><tr><td><b>{heading}</b>{body}</td></tr></table><p></p>')
        for number in activity_at.get(len(self.entries), []):
            parts.append(self.activity_html(number))
        viewport = self.viewport()
        updates_enabled = viewport.updatesEnabled()
        viewport.setUpdatesEnabled(False)
        try:
            self._replace_chat_html("".join(parts), position, follow)
        finally:
            self._rendering = False
            viewport.setUpdatesEnabled(updates_enabled)
        self.update_navigation()

    def _replace_chat_html(self, html, position, follow):
        """定位附件与操作按钮，再恢复阅读位置和视口重绘。"""
        self.attachment_positions.clear()
        self.action_positions.clear()
        self.round_positions.clear()
        self.question_positions.clear()
        self.setHtml(html)
        blank = QImage(1, 1, QImage.Format.Format_ARGB32)
        blank.fill(Qt.GlobalColor.transparent)
        placeholders = {}
        for prefix, widgets, positions in (
            ('attachment-tray', self.attachment_trays, self.attachment_positions),
            ('message-actions', self.message_actions, self.action_positions),
        ):
            for key in widgets:
                name = f'{prefix}:{key}'
                placeholders[name] = (positions, key)
                self.document().addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), blank)
        block = self.document().begin()
        while block.isValid():
            iterator = block.begin()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                for name in fragment.charFormat().anchorNames():
                    prefix, _, number = name.partition('-')
                    if number.isdecimal() and prefix in ('round', 'question'):
                        positions = self.round_positions if prefix == 'round' else self.question_positions
                        positions[int(number)] = fragment.position()
                if fragment.charFormat().isImageFormat():
                    name = fragment.charFormat().toImageFormat().name()
                    if name in placeholders:
                        positions, key = placeholders[name]
                        positions[key] = fragment.position()
                iterator += 1
            block = block.next()
        # 后续延迟排版继续由 rangeChanged 沿用贴底状态。
        self.document().documentLayout().documentSize()
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum() if self._following else position)
        if not follow:
            self._following = bar.value() >= bar.maximum() - 2
        self.position_inline_widgets()
