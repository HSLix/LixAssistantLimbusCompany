"""连接本机当前用户的 Windows 子会话，按需使用本机凭据。"""

import ctypes
import logging
from ctypes import wintypes
import os
import sys
from pathlib import Path
import time
from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QCheckBox, QHBoxLayout
from .child_agent import LIMIT, peer_session, pipe_name, receive, send, session_id, session_active
from .child_agent import process_sessions, steam_sessions
from .focused import WindowsWindowPlatform, WindowError
from PySide6.QtWidgets import QWidget, QVBoxLayout, QLabel, QPushButton


NEW_DESKTOP_DELAY = 3
AGENT_CONNECT_TIMEOUT = 20


def close_parent_game(parent, child):
    """仅在需要切换桌面时请求本桌面的唯一游戏窗口正常退出。"""
    processes = steam_sessions()
    if ("limbuscompany.exe", parent) not in processes:
        return False
    if any(sid not in (parent, child) for _, sid in processes) or ("limbuscompany.exe", child) in processes:
        raise WindowError("多个桌面正在使用游戏或 Steam，已取消切换")
    platform = WindowsWindowPlatform()
    windows = platform.find_windows()
    if len(windows) != 1:
        raise WindowError("无法确定主桌面的唯一游戏窗口，已取消切换")
    info = platform.window_info(windows[0])
    if not info["valid"] or not info["process_id"] or session_id(info["process_id"]) != parent:
        raise WindowError("主桌面游戏窗口已变化，已取消切换")
    if not platform.user32.PostMessageW(wintypes.HWND(windows[0]), 0x0010, 0, 0):  # WM_CLOSE
        raise WindowError("主桌面游戏未接受关闭请求")
    return True


def child_id():
    """由父桌面向系统核对当前子会话编号。"""
    child = wintypes.DWORD()
    if ctypes.windll.wtsapi32.WTSGetChildSessionId(ctypes.byref(child)):
        if child.value not in (0, 0xffffffff):
            return child.value
    return None


def logoff_child(sid):
    """只向 Windows 请求异步注销仍属于本机父桌面的子会话。"""
    if not sid or sid == session_id() or sid != child_id():
        return
    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    logoff = wts.WTSLogoffSession
    logoff.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL]
    logoff.restype = wintypes.BOOL
    if not logoff(None, sid, False):
        raise ctypes.WinError(ctypes.get_last_error())
    logging.getLogger(__name__).info("已请求注销子会话 %s", sid)


def agent_command(sid=None):
    """手动与计划任务共用同一个无终端入口，路径允许包含空格。"""
    if getattr(sys, "frozen", False):
        executable = Path(sys.executable)
        if executable.name.lower() == "lalc-console.exe":
            executable = executable.with_name("LALC.exe")
        cwd = executable.parent
        arguments = "--child-agent"
    else:
        cwd = Path(__file__).resolve().parents[2]
        executable = cwd / ".venv" / "Scripts" / "pythonw.exe"
        script = cwd / "scripts" / "start_child_agent.pyw"
        arguments = f'-B "{script}"'
    if sid is not None:
        arguments += f" {sid}"
    return executable, arguments, cwd


def launch_agent(sid):
    """以当前用户普通权限在指定子会话按需启动代理，不保留登录触发器。"""
    import comtypes.client
    import uuid

    if not sid or sid == session_id() or sid != child_id():
        raise RuntimeError("无法确认子会话")
    if not session_active(sid):
        raise RuntimeError("子桌面尚未就绪，请完成 Windows 登录后重试")
    executable, arguments, cwd = agent_command(sid)
    if not executable.is_file():
        raise RuntimeError(f"未找到子会话代理程序：{executable}")
    scheduler = comtypes.client.CreateObject("Schedule.Service", dynamic=True)
    scheduler.Connect()
    folder = scheduler.GetFolder("\\")
    user = f"{scheduler.ConnectedDomain}\\{scheduler.ConnectedUser}"
    task = scheduler.NewTask(0)
    task.Principal.UserId = user
    task.Principal.LogonType = 3  # TASK_LOGON_INTERACTIVE_TOKEN
    task.Principal.RunLevel = 0
    task.Settings.DisallowStartIfOnBatteries = False
    task.Settings.StopIfGoingOnBatteries = False
    task.Settings.ExecutionTimeLimit = "PT0S"
    action = task.Actions.Create(0)
    action.Path = str(executable)
    action.WorkingDirectory = str(cwd)
    action.Arguments = arguments
    name = "LALC-Child-" + uuid.uuid4().hex
    registered = folder.RegisterTaskDefinition(name, task, 2, user, None, 3)
    try:
        registered.RunEx(None, 4, sid, "")  # TASK_RUN_USE_SESSION_ID
    finally:
        folder.DeleteTask(name, 0)


class ChildDesktop(QWidget):
    """通过系统 ATL 容器嵌入 RDP，拒绝普通远程桌面连接。"""

    changed = Signal()
    logs = Signal(list)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("LALC · Windows 子会话")
        self.setObjectName("childDesktop")
        self.setStyleSheet("""
            #childDesktop {background:#f5f6f7}
            #childDesktop QLabel {color:#243436;font:14px 'Microsoft YaHei UI'}
            #childDesktop QLabel#title {font-size:24px;font-weight:700}
            #childDesktop QLabel#hint {color:#53666a;font-size:13px}
            #childDesktop QLabel#screen {background:#182628;color:#adc3c5;border-radius:9px}
            #childDesktop QPushButton {background:white;color:#182628;border:1px solid #d8dedf;
                border-radius:6px;padding:7px 15px;font:14px 'Microsoft YaHei UI'}
            #childDesktop QPushButton:hover {background:#e2f5f6}
            #childDesktop QPushButton#primary {background:#008e99;color:white;border:none}
            #childDesktop QPushButton:disabled {color:#98a4a5;background:#e7ebec}
            #childDesktop QPushButton#primary:disabled {color:#678183;background:#dce8e9}
        """)
        self.resize(1080, min(780, self.screen().availableGeometry().height() - 90))
        self.rdp = self.hwnd = self.socket = self.sid = None
        self.creating_child = False
        self.owned_sid = None
        self.running = self.paused = False
        self.heartbeat = None
        self.connect_deadline = 0
        self.last_connection = None
        self.previous_child = None
        self.ready_since = self.retry_sid = None
        self.poll_deadline = 0
        self.launch_deadline = 0
        self.pending = False
        self.queued = self.pid = None
        self.request_number = 0
        self.submitted_run = None
        self.auto_launch = self.game_deadline = self.queue_deadline = 0
        self.close_deadline = 0
        self.stable_pid = None
        self.retried = False
        self.stopping = False
        self.outcome = ""
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.newConnection.connect(self.accept_agent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(14)
        top = QHBoxLayout()
        layout.addLayout(top)
        title = QLabel("Windows 子会话")
        title.setObjectName("title")
        top.addWidget(title)
        top.addStretch()
        from .child_login import StartupGuard
        self.guard = StartupGuard()
        self.options = QPushButton("登录与启动项")
        self.options.clicked.connect(self.configure)
        top.addWidget(self.options)
        self.clipboard = QCheckBox("共享剪贴板")
        self.clipboard.setToolTip("仅用于向子桌面粘贴启动命令，可在连接前选择。")
        self.read_only = QCheckBox("只读模式")
        self.read_only.setChecked(True)
        self.read_only.setToolTip("默认仅查看。需要手动操作子桌面时取消勾选。")
        self._interactive = None
        self.read_only.toggled.connect(lambda: self.buttons(bool(self.pid)))
        top.addWidget(self.read_only)
        self.button = QPushButton("连接本机子会话")
        self.button.setToolTip("退出 LALC 时会注销本次新建且仍连接的子会话，并关闭其中的应用。关闭预览仅隐藏窗口。")
        self.button.setObjectName("primary")
        self.button.clicked.connect(self.toggle)
        top.addWidget(self.button)
        states = QHBoxLayout()
        layout.addLayout(states)
        self.status, self.agent, self.game, self.frames = [
            QLabel(text) for text in ("桌面  ·  未连接", "代理  ·  离线", "游戏  ·  待检测", "取帧  ·  未测试")]
        for label in (self.status, self.agent, self.game):
            states.addWidget(label, 1)
        self.viewport = QLabel("连接后在这里操作子桌面，登录信息仅由 Windows 处理")
        self.viewport.setObjectName("screen")
        self.viewport.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.viewport.setMinimumSize(560, 260)
        layout.addWidget(self.viewport, 1)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.message = QLabel("连接后会自动启动代理。关闭预览不会断开连接。")
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        actions.addWidget(self.message, 1)
        self.restore_startup()
        self.play = QPushButton("启动游戏")
        self.play.setObjectName("primary")
        self.play.clicked.connect(self.launch_game)
        actions.addWidget(self.play)
        self.advanced = QPushButton("高级诊断")
        self.advanced.setCheckable(True)
        actions.addWidget(self.advanced)
        self.diagnostics = QWidget()
        layout.addWidget(self.diagnostics)
        self.diagnostics.hide()
        self.advanced.toggled.connect(self.diagnostics.setVisible)
        tools = QVBoxLayout(self.diagnostics)
        tools.setContentsMargins(0, 0, 0, 0)
        tests = QHBoxLayout()
        tools.addLayout(tests)
        self.probe = QPushButton("连续取帧测试")
        self.probe.clicked.connect(lambda: self.command("probe"))
        self.isolation = QPushButton("打开隔离测试窗")
        self.isolation.clicked.connect(lambda: self.command("show_probe"))
        for widget in (self.frames, self.isolation, self.probe, self.clipboard):
            tests.addWidget(widget)
        self.guide = QLabel("代理无法自动启动时，可在连接前开启共享剪贴板，在子桌面按 Win+R 粘贴启动命令。")
        self.guide.setObjectName("hint")
        self.guide.setWordWrap(True)
        tools.addWidget(self.guide)
        executable, arguments, _ = agent_command()
        self.path = QLabel(f'"{executable}" {arguments}')
        self.path.setTextFormat(Qt.TextFormat.PlainText)
        self.path.setWordWrap(True)
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        path_row = QHBoxLayout()
        tools.addLayout(path_row)
        path_row.addWidget(self.path, 1)
        copy = QPushButton("复制启动命令")
        copy.clicked.connect(self.copy_path)
        path_row.addWidget(copy)
        self.launch = QPushButton("启动代理")
        self.launch.setEnabled(False)
        self.launch.clicked.connect(self.launch_agent)
        path_row.addWidget(self.launch)
        self.buttons(False)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(500)

    def launch_agent(self, *, retry_sid=None):
        """系统拒绝指定会话时保留手动启动方式，不在父桌面执行。"""
        if self.socket or not self.rdp or self.rdp.Connected != 1 or self.launch_deadline:
            return
        try:
            sid = child_id() if retry_sid is None else retry_sid
            self.auto_launch = 0
            launch_agent(sid)
            logging.getLogger(__name__).info("子会话 %s 已提交代理启动请求，等待 %s 秒", sid, AGENT_CONNECT_TIMEOUT)
            self.launch_deadline = time.monotonic() + AGENT_CONNECT_TIMEOUT
            self.launch.setEnabled(False)
            self.message.setText("正在重新启动子会话代理…" if retry_sid else "正在等待子会话代理连接…")
            self.changed.emit()
        except Exception as exc:
            self.advanced.setChecked(True)
            logging.getLogger(__name__).exception("子会话代理启动请求失败")
            self.finish_wait(f"启动代理失败，可手动启动。{exc}")

    def copy_path(self):
        """只复制无终端启动命令，不自动发送按键。"""
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(self.path.text())
        self.message.setText("已复制。共享剪贴板开启时，请先点击子桌面，再按 Win+R 粘贴命令。")

    @property
    def busy(self):
        return self.queued is not None or self.pending or self.running

    def buttons(self, game):
        available = self.socket is not None and not self.busy and not self.game_deadline
        self.isolation.setEnabled(available)
        self.probe.setEnabled(available and game)
        self.play.setEnabled(available and not game)
        self.read_only.setEnabled(not (self.running or self.pending))
        if self.hwnd:
            interactive = not (self.running or self.pending or self.read_only.isChecked())
            if interactive != self._interactive:
                ctypes.windll.user32.EnableWindow(wintypes.HWND(self.hwnd), interactive)
                self._interactive = interactive
        self.changed.emit()

    def finish_wait(self, reason):
        """撤销尚未下发的快照，迟到的心跳不能重新启动任务。"""
        self.retry_sid = None
        self.auto_launch = 0
        self.queued = None
        self.queue_deadline = self.game_deadline = 0
        self.close_deadline = 0
        self.outcome = reason
        self.message.setText(reason)
        self.buttons(bool(self.pid))

    def launch_game(self):
        """等待主游戏退出后再由子代理启动，Steam 自行切换会话。"""
        if self.socket and not self.pid and not self.game_deadline:
            self.stable_pid = None
            self.game_deadline = time.monotonic() + 120
            try:
                if not self.rdp or self.rdp.Connected != 1 or child_id() != self.sid or not session_active(self.sid):
                    raise WindowError("子会话不可用")
                if close_parent_game(session_id(), self.sid):
                    self.close_deadline = time.monotonic() + 20
                    self.message.setText("正在关闭主桌面的游戏…")
                    self.buttons(False)
                    return
            except (OSError, WindowError) as exc:
                self.finish_wait(str(exc))
                return
            self.send_launch()

    def send_launch(self):
        self.close_deadline = 0
        self.message.setText("正在等待子桌面的游戏窗口…")
        self.buttons(False)
        request = self.queued and self.queued["plan"].get("_language_request")
        if request:
            self.command("launch_game", target=request[0], restart_pid=request[1])
        else:
            self.command("launch_game")

    def request_run(self, plan, language):
        """主窗口提交快照。登录、代理和游戏就绪后只发送一次。"""
        if self.busy or not plan.get("_sequence"):
            raise ValueError("请先选择任务并等待上次运行结束")
        self.retried = False
        if self.socket and (not self.rdp or self.rdp.Connected != 1 or self.sid != child_id()):
            self.drop("之前的子会话已失效")
        self.queued = dict(plan=plan, language=language)
        self.request_number += 1
        self.submitted_run = None
        self.outcome = ""
        self.queue_deadline = time.monotonic() + 180
        self.buttons(bool(self.pid))
        if not self.rdp or (not self.rdp.Connected and not self.connect_deadline):
            self.showNormal()
            self.toggle()
        elif not self.socket and not self.launch_deadline:
            self.auto_launch = time.monotonic()
        self.advance()

    def advance(self):
        if self.queued is None or not self.socket:
            return
        if self.game_deadline:
            return
        if not self.pid:
            self.launch_game()
            return
        request = self.queued["plan"].get("_language_request")
        if request and request[1] == self.pid:
            self.stable_pid = None
            self.game_deadline = time.monotonic() + 120
            self.send_launch()
            if self.queued:
                self.queued["plan"] = dict(self.queued["plan"], _language_request=(request[0], None))
            return
        values, self.queued = self.queued, None
        self.queue_deadline = 0
        self.start_deadline = time.monotonic() + 180
        self.pending = True
        self.buttons(True)
        self.message.setText("正在子会话启动任务…")
        self.command("start", **values)

    def stop_run(self):
        if self.queued is not None:
            if self.game_deadline and self.socket and self.queued["plan"].get("_language_request"):
                self.command("stop")
            self.finish_wait("已取消等待，未执行任务")
        elif self.pending or self.running:
            self.stopping = True
            self.command("stop")
            self.changed.emit()

    def lost_agent(self, reason):
        """同一桌面意外丢失代理时仅重连一次，绝不重发已提交的任务。"""
        retry = (not self.retried and self.socket is not None and self.rdp is not None
                 and self.rdp.Connected == 1 and self.sid == child_id() and session_active(self.sid))
        if not retry:
            self.drop(reason)
            return
        self.retried = True
        self.drop(reason, keep_waiting=self.queued is not None)
        self.auto_launch = time.monotonic() + 1
        self.message.setText(f"{reason}，正在重新连接代理。已提交的任务不会重跑。")
        self.changed.emit()

    def drop(self, reason="代理连接已关闭", *, keep_waiting=False):
        """断开即撤销本次代理，重新连接需重新验证会话。"""
        if self.socket or self.busy:
            logging.getLogger(__name__).info("子会话 %s 断开，等待=%s 提交=%s 运行=%s，原因=%s",
                                             self.sid, self.queued is not None, self.pending, self.running, reason)
        if self.busy and not keep_waiting:
            self.outcome = f"{reason}，任务已中止"
        self.pid = self.stable_pid = None
        self.submitted_run = None
        if self.close_deadline:
            self.close_deadline = self.game_deadline = 0
        self.auto_launch = 0
        self.retry_sid = self.ready_since = None
        if not keep_waiting:
            self.queued = None
            self.game_deadline = self.queue_deadline = 0
        self.stopping = False
        socket, self.socket = self.socket, None
        self.poll_deadline = 0
        if socket:
            try:
                send(socket, {"session": self.sid, "cmd": "close"})
                socket.flush()
            except (RuntimeError, OSError):
                logging.getLogger(__name__).debug("代理管道已断开", exc_info=True)
        if self.heartbeat:
            self.heartbeat.close()
            self.heartbeat = None
        if socket:
            self.message.setText(f"{reason}。再次执行时会自动重连。")
            socket.abort()
            socket.deleteLater()
        self.sid = None
        self.pending = False
        self.launch_deadline = 0
        self.launch.setEnabled(False)
        self.running = self.paused = False
        self.agent.setText("代理  ·  离线")
        self.game.setText("游戏  ·  待检测")
        self.frames.setText("取帧  ·  未测试")
        self.buttons(False)

    def accept_agent(self):
        sock = self.server.nextPendingConnection()
        try:
            sid = child_id()
            if (self.socket or not self.rdp or self.rdp.Connected != 1 or not sid
                    or sid == session_id() or peer_session(sock, client=True) != sid):
                raise RuntimeError("代理不属于当前子会话")
            from .child_heartbeat import Heartbeat
            self.heartbeat = Heartbeat(sock, sid).begin()
            self.socket, self.sid = sock, sid
            self.retry_sid = None
            logging.getLogger(__name__).info("子会话 %s 代理已接入", sid)
            self.auto_launch = 0
            self.launch_deadline = 0
            self.launch.setEnabled(False)
            self.agent.setText("代理  ·  正在连接")
            self.message.setText("正在建立独立心跳…")
            sock.setReadBufferSize(LIMIT + 1)
            sock.readyRead.connect(self.read_status)
            sock.disconnected.connect(lambda: self.lost_agent("代理管道已断开") if self.socket is sock else None)
            self.command("hello", heartbeat=self.heartbeat.pipe)
        except Exception as exc:
            sock.abort()
            sock.deleteLater()
            self.message.setText(str(exc))

    def command(self, cmd, **values):
        try:
            if not self.socket or self.rdp.Connected != 1 or child_id() != self.sid:
                raise RuntimeError("子会话不可用")
            send(self.socket, {"session": self.sid, "cmd": cmd, **values})
            if cmd == "status":
                self.poll_deadline = time.monotonic() + 15
            else:
                logging.getLogger(__name__).info("子会话 %s 已发送 %s", self.sid, cmd)
            if cmd == "probe":
                self.frames.setText("取帧  ·  测试中")
        except (TypeError, ValueError, OverflowError) as exc:
            if cmd == "start":
                self.pending = False
                self.finish_wait(f"无法发送任务配置：{exc}")
            else:
                self.message.setText(str(exc))
        except Exception as exc:
            logging.getLogger(__name__).exception("发送子会话命令失败 %s", cmd)
            if self.socket and cmd == "status":
                self.lost_agent("代理状态查询发送失败")
            else:
                self.drop(str(exc))
                self.message.setText(str(exc))

    def read_status(self):
        try:
            for data in receive(self.socket):
                self.poll_deadline = 0
                if data.get("preparing"):
                    continue
                if data.get("started") or data.get("failed_cmd") == "start":
                    self.pending = False
                if data.get("diagnostic"):
                    self.message.setText(data["error"])
                elif "error" in data:
                    self.message.setText(data["error"])
                    if data.get("failed_cmd") in ("start", "launch_game"):
                        self.stopping = False
                        self.finish_wait(data["error"])
                    else:
                        self.frames.setText("取帧  ·  待复测")
                elif "frames" in data:
                    w, h = data["size"]
                    self.frames.setText(f"取帧  ·  5 帧  {w} × {h}")
                    self.message.setText(f"连续取帧完成，共 {data['distinct']} 种画面。")
                else:
                    if data.get("logs"):
                        self.logs.emit(data["logs"])
                    pid = self.pid = data["pid"]
                    if data.get("started"):
                        self.submitted_run = data.get("run")
                    if self.close_deadline:
                        if pid:
                            self.close_deadline = 0
                        elif time.monotonic() >= self.close_deadline:
                            self.finish_wait("主桌面游戏退出超时，已取消切换")
                        elif ("limbuscompany.exe", session_id()) not in steam_sessions():
                            self.send_launch()
                    if pid and self.game_deadline and pid == self.stable_pid:
                        self.game_deadline = 0
                        self.message.setText("已找到游戏窗口，开始执行时将检查画面。")
                    self.stable_pid = pid
                    self.game.setText(f"游戏  ·  PID {pid}" if pid else "游戏  ·  未找到窗口")
                    was_running = self.running
                    self.running = data["phase"] == "running"
                    self.paused = data["paused"]
                    if self.running:
                        self.message.setText(f"任务 #{data['run']} " + ("已暂停" if self.paused else "正在子会话执行"))
                    elif was_running or data.get("started"):
                        self.stopping = False
                        self.outcome = "任务完成" if data["success"] and data["result"] == "completed" else "任务已停止或未全部成功，请查看运行日志"
                        self.message.setText(self.outcome)
                    self.advance()
                    self.buttons(bool(pid))
        except Exception as exc:
            logging.getLogger(__name__).exception("读取子会话状态失败")
            self.drop(str(exc))
            self.message.setText(str(exc))

    def create_control(self):
        """控制器仅在用户选择连接时加载。"""
        import comtypes.client
        api = comtypes.client.GetModule(os.path.join(os.environ["SystemRoot"], "System32", "mstscax.dll"))
        atl = ctypes.WinDLL("atl")
        if not atl.AtlAxWinInit():
            raise RuntimeError("无法初始化 ATL")
        user = ctypes.WinDLL("user32", use_last_error=True)
        user.CreateWindowExW.restype = wintypes.HWND
        self.hwnd = user.CreateWindowExW(
            0, "AtlAxWin", "{8B918B82-7985-4C24-89DF-C33AD2BBFBCD}", 0x52000000,
            0, 0, 640, 360, wintypes.HWND(int(self.viewport.winId())), None, None, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self.resize_control()
        unk = ctypes.POINTER(comtypes.IUnknown)()
        if atl.AtlAxGetControl(wintypes.HWND(self.hwnd), ctypes.byref(unk)):
            raise RuntimeError("无法创建 Windows 远程桌面控件")
        rdp = unk.QueryInterface(api.IMsRdpClient9)
        rdp.Server = "localhost"
        rdp.DesktopWidth, rdp.DesktopHeight = 1600, 900
        advanced = rdp.AdvancedSettings9
        advanced.SmartSizing = True
        advanced.EnableCredSspSupport = True
        advanced.RedirectDrives = False
        advanced.RedirectPrinters = False
        advanced.RedirectClipboard = self.clipboard.isChecked()
        advanced.EnableAutoReconnect = False
        # 嵌入式桌面不会全屏，Win+R 等组合键也应交给有焦点的子桌面。
        rdp.SecuredSettings3.KeyboardHookMode = 1
        from .child_settings import auto_mute_enabled
        # RDP 音频模式：2 禁止两端播放，0 在本机播放。
        rdp.SecuredSettings3.AudioRedirectionMode = 2 if auto_mute_enabled() else 0
        ext = rdp.QueryInterface(api.IMsRdpExtendedSettings)
        ext.Property["ConnectToChildSession"] = True
        self.rdp = rdp

    def configure(self):
        from .child_settings import LoginSettings
        try:
            if LoginSettings(self).exec():
                self.message.setText("设置已保存，下次连接时应用。已登录的桌面不会自动重启。")
        except OSError as exc:
            self.message.setText(str(exc))

    def release_control(self):
        """断开后销毁控件，避免下一次连接沿用旧的登录信息。"""
        self.connect_deadline = 0
        self.last_connection = None
        self.rdp = None
        self.owned_sid = None
        self.creating_child = False
        if self.hwnd:
            ctypes.windll.user32.DestroyWindow(wintypes.HWND(self.hwnd))
            self.hwnd = None
            self._interactive = None
        self.clipboard.setEnabled(True)

    def toggle(self):
        try:
            if self.rdp and not self.rdp.Connected:
                if self.socket:
                    self.drop("之前的子会话已失效")
                cancelling = bool(self.connect_deadline)
                self.release_control()
                if cancelling:
                    self.drop()
                    self.restore_startup()
                    self.finish_wait("已取消连接")
                    self.status.setText("桌面  ·  未连接")
                    self.button.setText("连接本机子会话")
                    return
            if not self.rdp:
                enabled = wintypes.BOOL()
                if not ctypes.windll.wtsapi32.WTSIsChildSessionsEnabled(ctypes.byref(enabled)) or not enabled.value:
                    raise RuntimeError("Windows 子会话未启用，或当前进程无法查询状态。")
                if not self.server.isListening() and not self.server.listen(pipe_name(session_id())):
                    raise RuntimeError(self.server.errorString())
                self.create_control()
                self.clipboard.setEnabled(False)
            if self.rdp.Connected:
                self.connect_deadline = 0
                self.owned_sid = None
                self.creating_child = False
                self.drop()
                self.rdp.Disconnect()
                self.restore_startup()
            else:
                from .child_login import apply_login
                from .child_settings import selection
                apply_login(self.rdp)
                self.previous_child = child_id()
                self.creating_child = self.previous_child is None
                self.ready_since = self.retry_sid = None
                notice = ""
                if not self.previous_child:
                    try:
                        selected = selection()
                        skipped = self.guard.begin(selected) if selected else []
                        if skipped:
                            logging.getLogger(__name__).warning("权限不足，跳过启动项：%s", "、".join(skipped))
                            notice = f"权限不足，已跳过 {len(skipped)} 个启动项。"
                    except Exception:
                        logging.getLogger(__name__).exception("临时停用启动项失败，继续连接子会话")
                        notice = "临时停用启动项失败，仍将连接。请检查启动项状态。"

                self.retried = False
                self.auto_launch = time.monotonic() + 1
                self.message.setText(notice + "连接后会自动启动代理。如需手动登录，请先取消勾选只读模式。")
                self.connect_deadline = time.monotonic() + 5
                self.rdp.Connect()
                self.buttons(False)
        except Exception as exc:
            self.release_control()
            if self.restore_startup():
                self.message.setText(str(exc) if isinstance(exc, (OSError, RuntimeError)) else "连接异常，请检查登录信息。")
            self.status.setText("桌面  ·  连接失败")
            self.auto_launch = 0
            self.finish_wait(self.message.text())

    def resize_control(self):
        if self.hwnd:
            factor = self.viewport.devicePixelRatioF()
            ctypes.windll.user32.MoveWindow(wintypes.HWND(self.hwnd), 0, 0,
                round(self.viewport.width()*factor), round(self.viewport.height()*factor), True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resize_control()

    def desktop_ready(self, sid, now):
        """新桌面从首次活动开始等待，避免连接过程耗尽登录缓冲时间。"""
        if sid == self.previous_child:
            return True
        if self.ready_since is None:
            self.ready_since = now
            self.message.setText("Windows 正在准备新桌面，稍后自动启动代理…")
        elapsed = now - self.ready_since
        if elapsed < NEW_DESKTOP_DELAY:
            return False
        # 替代桌面或无枚举权限时也不能无限等待。
        if elapsed >= 10:
            return True
        try:
            return ("explorer.exe", sid) in process_sessions({"explorer.exe"})
        except WindowError:
            return False

    def launch_timeout(self, sid, ready):
        """只补启动同一桌面上未出现的代理，不重发游戏任务。"""
        self.launch_deadline = 0
        retry, self.retry_sid = self.retry_sid, None
        logger = logging.getLogger(__name__)
        logger.warning("子会话 %s 代理连接超时，首次启动会话=%s", sid, retry)
        if ready and sid == retry and not self.socket:
            try:
                name = agent_command()[0].name.lower()
                if (name, sid) not in process_sessions({name}):
                    logger.info("子会话 %s 未发现代理进程，自动重试一次", sid)
                    self.launch_agent(retry_sid=sid)
                    return
                logger.warning("子会话 %s 仍有 %s 进程，跳过重复启动", sid, name)
            except WindowError:
                logger.warning("无法核对代理进程，跳过重复启动", exc_info=True)
        self.advanced.setChecked(True)
        self.finish_wait("代理连接超时，请查看高级诊断或当天的应用日志。")

    def poll_status(self, now):
        """心跳只表示连接存活，业务循环和准备线程分别限时。"""
        if self.pending and now >= self.start_deadline:
            self.lost_agent("子会话任务准备超时")
        elif self.poll_deadline:
            if now >= self.poll_deadline:
                self.lost_agent("子会话状态查询超时")
        else:
            self.command("status")

    def refresh(self):
        if not self.rdp:
            return
        try:
            state = self.rdp.Connected
            sid = child_id()
            now = time.monotonic()
            if (state, sid) != self.last_connection:
                logging.getLogger(__name__).info("子桌面 RDP 状态=%s，会话=%s", state, sid)
                self.ready_since = None
                self.last_connection = (state, sid)
            # Connect 异步返回，首次轮询可能仍为 0。已建立的连接不享受宽限期。
            if state == 1 or self.socket:
                self.connect_deadline = 0
            if not state and self.connect_deadline and now < self.connect_deadline:
                self.status.setText("桌面  ·  正在连接")
                self.button.setText("取消连接")
                return
            if not state:
                if self.connect_deadline:
                    self.finish_wait("子桌面连接失败，请检查登录状态后重试")
                    self.restore_startup()
                self.connect_deadline = self.auto_launch = 0
            ready = state == 1 and session_active(sid) and sid != session_id()
            if ready and self.creating_child:
                self.owned_sid = sid
                self.creating_child = False
            if not state:
                self.creating_child = False
            if not state or (self.owned_sid and sid and self.owned_sid != sid):
                self.owned_sid = None
            if not ready:
                self.ready_since = self.retry_sid = None
            if state != 1:
                self.launch_deadline = 0
            if self.launch_deadline and now >= self.launch_deadline:
                self.launch_timeout(sid, ready)
            if (ready and self.auto_launch and now >= self.auto_launch and not self.socket
                    and self.desktop_ready(sid, now)):
                self.auto_launch = 0
                self.retry_sid = sid if sid != self.previous_child and not self.retried else None
                self.previous_child = sid
                self.launch_agent()
            if self.queue_deadline and now >= self.queue_deadline:
                self.finish_wait("等待子会话超时，请检查登录状态")
            if self.game_deadline and now >= self.game_deadline:
                self.finish_wait("游戏启动超时，请在子桌面检查 Steam")
            if not state and self.queued is not None:
                self.finish_wait("连接已断开，已取消运行")
            self.launch.setEnabled(ready and not self.socket and not self.launch_deadline)
            self.button.setText("断开子会话" if state else "连接本机子会话")
            self.status.setText(f"桌面  ·  会话 {sid}" if ready else
                                ("桌面  ·  正在连接" if state else "桌面  ·  未连接"))
            if self.socket:
                if not ready or sid != self.sid:
                    self.drop("Windows 子桌面已断开或会话编号改变")
                elif self.heartbeat.failure:
                    self.lost_agent(self.heartbeat.failure)
                elif self.heartbeat.connected.is_set():
                    if self.agent.text() != "代理  ·  已连接":
                        self.agent.setText("代理  ·  已连接")
                        if not self.busy:
                            self.message.setText("代理已连接。请在主窗口选择任务并开始执行。")
                        self.changed.emit()
                    self.poll_status(now)
        except Exception as exc:
            logging.getLogger(__name__).exception("子会话连接检查失败")
            self.drop(str(exc))
            self.message.setText(str(exc))

    def closeEvent(self, event):
        """关闭预览仅隐藏窗口，保留 RDP 控件和心跳。"""
        event.ignore()
        self.hide()

    def restore_startup(self):
        """恢复失败时保留记录并提示，仍允许释放连接与控件。"""
        try:
            self.guard.restore()
        except Exception as exc:
            logging.getLogger(__name__).exception("子会话启动项恢复失败")
            self.message.setText(f"启动项恢复失败，将在下次打开时重试。{exc}")
            return False
        return True

    def shutdown(self):
        """退出时注销本次新建且仍连接的子桌面，保留接入前已有的会话。"""
        self.hide()
        self.timer.stop()
        self.blockSignals(True)
        self.restore_startup()
        self.drop()
        self.server.close()
        owned, self.owned_sid = self.owned_sid, None
        try:
            if self.rdp and self.rdp.Connected:
                if owned and self.rdp.Connected == 1:
                    try:
                        logoff_child(owned)
                    except OSError:
                        logging.getLogger(__name__).exception("注销子会话 %s 失败", owned)
                if self.rdp.Connected:
                    self.rdp.Disconnect()
        except Exception:
            logging.getLogger(__name__).exception("退出时断开子桌面失败")
        finally:
            self.release_control()
