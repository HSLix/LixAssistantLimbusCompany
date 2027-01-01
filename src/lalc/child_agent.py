"""子会话专用执行代理。仅与同用户父桌面的 LALC 通信。"""

import ctypes
from ctypes import wintypes
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import os
import time

from .focused import WindowsWindowPlatform, WindowError

LIMIT = 4 * 1024 * 1024


def session_id(pid=None):
    sid = wintypes.DWORD()
    if not ctypes.windll.kernel32.ProcessIdToSessionId(pid or os.getpid(), ctypes.byref(sid)):
        raise WindowError("无法核对进程会话")
    return sid.value


def pipe_name(parent):
    return f"lalc-child-v2-{parent}"


def peer_session(socket, *, client):
    """从管道句柄核对对端会话，避免普通代理查询管理员进程时被拒绝。"""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    query = kernel.GetNamedPipeClientSessionId if client else kernel.GetNamedPipeServerSessionId
    sid = wintypes.ULONG()
    if not query(wintypes.HANDLE(socket.socketDescriptor()), ctypes.byref(sid)):
        raise WindowError(f"无法查询管道对端会话，Windows 错误 {ctypes.get_last_error()}")
    if sid.value in (0, 0xffffffff):
        raise WindowError("管道对端不属于有效的交互会话")
    return sid.value


def session_field(sid, field, kind):
    """查询 WTS 会话数值，失败时不把缺失的状态当作已连接。"""
    wts = ctypes.windll.wtsapi32
    value, size = ctypes.c_void_p(), wintypes.DWORD()
    if not wts.WTSQuerySessionInformationW(None, sid, field, ctypes.byref(value), ctypes.byref(size)):
        return None
    try:
        if value.value and size.value >= ctypes.sizeof(kind):
            return kind.from_address(value.value).value
        return None
    finally:
        wts.WTSFreeMemory(value)


def session_active(sid):
    """已有子会话编号也可能处于断开状态。"""
    return bool(sid) and session_field(sid, 8, wintypes.DWORD) == 0


def active_remote(sid):
    """拒绝控制台、断开的 RDP 以及非当前进程会话。"""
    kernel = ctypes.windll.kernel32
    if sid in (0, 0xffffffff, kernel.WTSGetActiveConsoleSessionId()) or session_id() != sid:
        return False
    return session_active(sid) and session_field(sid, 16, wintypes.WORD) == 2


def send(socket, data):
    packet = json.dumps(data, ensure_ascii=False, allow_nan=False).encode() + b"\n"
    if len(packet) > LIMIT:
        raise ValueError("消息超过 4 MiB 限制")
    if socket.bytesToWrite() > LIMIT or socket.write(packet) != len(packet):
        raise WindowError("子会话通信异常")


def receive(socket):
    while socket.canReadLine():
        line = bytes(socket.readLine(LIMIT + 1))
        if len(line) > LIMIT or not line.endswith(b"\n"):
            raise WindowError("消息超长")
        data = json.loads(line)
        if type(data) is not dict:
            raise WindowError("消息格式错误")
        yield data
    if socket.bytesAvailable() >= LIMIT:
        raise WindowError("消息超长")


def usable_frame(data, width, height):
    """分散抽样完整颜色，蓝色通道恒定的画面也可以通过。"""
    if not data or len(data) != width * height * 4:
        return False
    return any(data[i:i + 3] != data[:3] for i in range(0, len(data), 4 * 127))


class ChildPlatform(WindowsWindowPlatform):
    """仅允许已验证子桌面的游戏窗口，不跨会话查杀或重启游戏。"""

    def __init__(self, sid):
        self.sid = sid
        self.deadline = 0
        self.closed = False
        super().__init__(checkpoint=self.check_link)

    _verified = False
    _binding = None
    _next_scan = 0.0

    def check_link(self):
        """高频路径只检查撤销状态和心跳期限，首次检查要求有效会话。"""
        if self.closed or time.monotonic() >= self.deadline:
            self.closed = True
            raise WindowError("子会话已断开或心跳超时")
        if not self._verified:
            self._verify_session()

    def _verify_session(self):
        if not active_remote(self.sid):
            self.closed = True
            raise WindowError("子会话已断开")
        self._verified = True

    def renew(self, deadline):
        """独立心跳每次续期时检查 WTS，过期或断开后不可复活。"""
        previous = self.deadline
        if self.closed or (previous and time.monotonic() >= previous):
            self.closed = True
            raise WindowError("子会话已断开或心跳超时")
        self._verify_session()
        if self.closed or time.monotonic() >= (previous or deadline):
            self.closed = True
            raise WindowError("子会话已断开或心跳超时")
        self.deadline = deadline

    def _identity(self, hwnd):
        """复用已验证的标题、类名和路径，每次仍核对窗口所属 PID。"""
        binding = self._binding
        if binding and hwnd == binding[0]:
            pid = wintypes.DWORD()
            self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == binding[1][2] and time.monotonic() < binding[2]:
                return binding[1]
            self._binding = None
        return super()._identity(hwnd)

    def window_info(self, hwnd):
        self.check_link()
        info = super().window_info(hwnd)
        pid = info["process_id"]
        if not info["valid"] or not pid:
            self._binding = None
            raise WindowError("游戏窗口归属不匹配")
        binding = self._binding
        if not binding or binding[0] != hwnd or binding[1][2] != pid:
            if session_id(pid) != self.sid:
                self._binding = None
                raise WindowError("游戏窗口归属不匹配")
            identity = (info["title"], info["class"], pid, info["process_path"])
            self._binding = (hwnd, identity, time.monotonic() + 2)
        return info

    def target(self):
        """状态轮询优先复用绑定，定期重新确认窗口唯一性。"""
        self.check_link()
        binding = self._binding
        if binding and time.monotonic() < self._next_scan and self.user32.IsWindow(binding[0]):
            return self.window_info(binding[0])
        windows = self.find_windows()
        if len(windows) != 1:
            self._binding = None
            raise WindowError(f"子会话中找到 {len(windows)} 个游戏窗口")
        info = self.window_info(windows[0])
        self._next_scan = time.monotonic() + 2
        return info

    def capture(self, hwnd, width, height):
        info = self.window_info(hwnd)
        if info["minimized"] or not info["visible"] or (info["width"], info["height"]) != (width, height):
            raise WindowError("游戏窗口不可见或尺寸发生变化")
        pixels = super().capture(hwnd, width, height)
        self.check_link()
        return pixels

    def wait_for_frames(self, hwnd, pid, checkpoint):
        """完成置前和调整尺寸后，等待两次有效客户区取帧，静态画面也可通过。"""
        deadline = time.monotonic() + 15
        valid = 0
        while time.monotonic() < deadline:
            checkpoint()
            info = self.window_info(hwnd)
            if info["process_id"] != pid:
                raise WindowError("子会话游戏进程已更换")
            if not info["foreground"]:
                self.focus(hwnd, checkpoint=checkpoint, max_attempts=2)
                valid = 0
                continue
            w, h = info["width"], info["height"]
            if (w, h) == (1280, 720) and info["visible"] and not info["minimized"]:
                data = self.capture(hwnd, w, h)
                if usable_frame(data, w, h):
                    valid += 1
                    if valid == 2:
                        return
                else:
                    valid = 0
            else:
                valid = 0
            time.sleep(.1)
        raise WindowError("子会话游戏未能连续提供有效画面，请检查游戏窗口")

    def try_attached_focus(self, hwnd, pid, foreground, still_idle):
        """普通置前被拒时，在子桌面先尝试一次 Alt 激活，再沿用输入队列恢复。"""
        from .child_input import activate_game

        if not still_idle() or self.window_info(hwnd)["process_id"] != pid:
            return False
        if self.user32.GetForegroundWindow() != foreground:
            return self.user32.GetForegroundWindow() == hwnd
        now = time.monotonic()
        if now >= getattr(self, "_next_activation", 0):
            self._next_activation = now + 10
            if activate_game(self, hwnd, foreground, still_idle):
                return True
        return super().try_attached_focus(hwnd, pid, foreground, still_idle)

    def create_input_backend(self):
        from .child_input import ChildInput
        return ChildInput(self)

    def open_game_process(self, pid):
        self.check_link()
        if session_id(pid) != self.sid:
            raise WindowError("拒绝跨会话进程操作")
        return super().open_game_process(pid)

    def find_game_processes(self):
        raise WindowError("实验模式禁止自动重启游戏")

    def start_game(self, executable):
        raise WindowError("请在子会话内手动启动游戏")


def steam_sessions():
    """只读枚举 Steam 和游戏进程，避免客户端把启动请求转交其他桌面。"""
    try:
        return process_sessions({"steam.exe", "limbuscompany.exe"})
    except WindowError as exc:
        raise WindowError("无法核对 Steam 会话，请在子桌面手动启动游戏") from exc


def process_sessions(names, *, include_pid=False):
    """只读查询指定程序所在桌面，不读取命令行或跨桌面操作进程。"""
    class Process(ctypes.Structure):
        _fields_ = [("session", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("name", wintypes.LPWSTR), ("user", ctypes.c_void_p)]

    wts = ctypes.windll.wtsapi32
    entries = ctypes.POINTER(Process)()
    count = wintypes.DWORD()
    if not wts.WTSEnumerateProcessesW(None, 0, 1, ctypes.byref(entries), ctypes.byref(count)):
        raise WindowError("无法枚举 Windows 会话进程")
    try:
        return {(entries[i].name.lower(), entries[i].session, entries[i].pid) if include_pid
                else (entries[i].name.lower(), entries[i].session) for i in range(count.value)
                if (entries[i].name or "").lower() in names}
    finally:
        wts.WTSFreeMemory(entries)


def launch_limbus(platform, root, parent, target=None, restart_pid=None, cancelled=None):
    """只允许显式启动已安装的 Limbus，不接受管道传来的路径或命令。"""
    from .process_lock import ProcessLock
    with ProcessLock("llc-install"):
        return _launch_limbus(platform, root, parent, target, restart_pid, cancelled)


def _launch_limbus(platform, root, parent, target, restart_pid, cancelled):
    import subprocess
    from .game_version import APP_ID, installation, load_steam_root

    platform.check_link()
    if platform.find_windows() and not target:
        return
    processes = steam_sessions()
    # 父会话由管道对端核验。允许 Steam 自行切换桌面，不向主客户端发送退出命令。
    if any(sid != platform.sid and (name, sid) != ("steam.exe", parent)
           for name, sid in processes):
        raise WindowError("其他桌面仍在运行游戏或第三个会话正在使用 Steam，已停止启动")
    if ("limbuscompany.exe", platform.sid) in processes and not target:
        return
    steam = load_steam_root(root)
    if not steam:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                steam = winreg.QueryValueEx(key, "SteamPath")[0]
        except OSError as error:
            raise WindowError("请先在设置中选择 Steam 目录，或在子桌面手动启动游戏") from error
    directory, game, _ = installation(steam)

    def checkpoint():
        platform.check_link()
        if cancelled is not None and cancelled.is_set():
            raise WindowError("子会话启动已取消")

    def launch():
        checkpoint()
        subprocess.Popen([str(directory / "steam.exe"), "-applaunch", APP_ID], cwd=directory)

    if not target:
        return launch()
    from .game_language import check_target, launch_with_language, request_close
    mismatch = check_target(game, target)
    if ("limbuscompany.exe", platform.sid) in processes:
        if not mismatch:
            return
        info = platform.target()
        if not restart_pid or info["process_id"] != restart_pid:
            raise WindowError("子会话游戏已变化，请重新执行。")
        process = platform.open_game_process(restart_pid)
        try:
            if process.path.resolve() != (game / "LimbusCompany.exe").resolve(strict=True):
                raise WindowError("子会话游戏安装目录不匹配")
            checkpoint()
            request_close(platform, info["hwnd"], restart_pid)
            deadline = time.monotonic() + 20
            while not process.exited():
                checkpoint()
                if time.monotonic() >= deadline:
                    raise WindowError("子会话游戏退出超时")
                time.sleep(0.1)
        finally:
            process.close()
    checkpoint()
    if any(name == "limbuscompany.exe" or sid not in (platform.sid, parent) for name, sid in steam_sessions()):
        raise WindowError("其他游戏或 Steam 实例正在运行，已取消切换。")
    launch_with_language(game, target, launch)


def visible_logs(records):
    """只回传界面需要的字段，限制单次心跳大小，不传完整 Trace。"""
    logs = []
    for record in records:
        item = {key: str(record[key])[:512] for key in
                ("event", "level", "message", "reason", "failure_message") if key in record}
        if record.get("event") == "run_finished":
            result = record.get("result") or {}
            item["result"] = {"status": result.get("status"),
                              "all_tasks_succeeded": result.get("all_tasks_succeeded"),
                              "reason": str(result.get("failure_message") or result.get("reason") or "")[:512]}
        logs.append(item)
    return logs


def start_child_plan(service, platform, packet):
    """确认目标和默认工作流后，仅按父窗口提交的任务快照执行。"""
    platform.target()
    plan = packet["plan"]
    if not plan.get("_sequence") or plan.get("manifest_id") != service.manifest_manager.default_manifest_id():
        raise WindowError("需要当前默认工作流的有效执行序列")
    if request := plan.get("_language_request"):
        from .game_language import check_target
        from pathlib import Path
        if check_target(Path(platform.target()["process_path"]).parent, request[0]):
            raise WindowError("子会话游戏语言已变化，请重新执行。")
    service.game_language = packet["language"]
    return service.start_plan(manifest_id=plan["manifest_id"], task_repetitions=plan["task_repetitions"],
                              settings=plan["settings"], use_saved_config=False, _sequence=plan["_sequence"],
                              _single_task=plan.get("_single_task", False))


def run_agent(expected_sid=None):
    """子桌面启动，仅接受运行页的计划、状态及停止控制。"""
    from PySide6.QtWidgets import QApplication
    from .child_probe import InputProbe
    from PySide6.QtNetwork import QLocalSocket
    from .application import ApplicationService, default_data_root

    sid = session_id()
    if expected_sid is not None and expected_sid != sid:
        raise WindowError(f"计划任务进入会话 {sid}，预期子会话 {expected_sid}，已拒绝执行")
    if not active_remote(sid):
        state = session_field(sid, 8, wintypes.DWORD)
        protocol = session_field(sid, 16, wintypes.WORD)
        raise WindowError(f"请在已连接的 LALC 子桌面内启动代理。会话 {sid}，状态 {state}，协议 {protocol}")
    parent = ctypes.windll.kernel32.WTSGetActiveConsoleSessionId()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    socket = QLocalSocket()
    socket.setReadBufferSize(LIMIT + 1)
    socket.connectToServer(pipe_name(parent))
    if not socket.waitForConnected(3000):
        raise WindowError(f"无法连接父桌面 {parent} 的代理管道：{socket.errorString()}")
    if peer_session(socket, client=False) != parent:
        raise WindowError("管道服务端不属于父桌面")
    logging.getLogger(__name__).info("子会话 %s 已连接父桌面 %s", sid, parent)
    platform = ChildPlatform(sid)
    platform.configure_capture(default_data_root())
    cancelled = Event()
    logger = logging.getLogger(__name__)

    class ChildService(ApplicationService):
        """阻拦任何可能影响主桌面 Steam 的重启恢复。"""
        def _begin_run(self, *args, **kwargs):
            """工作流加载期间仍接收取消和断开信号，提交前再次核对。"""
            platform.check_link()
            if cancelled.is_set():
                raise WindowError("已取消任务启动")
            return super()._begin_run(*args, **kwargs)

        def _start_session(self):
            if cancelled.is_set():
                self.stop()
            platform.check_link()
            platform.configure_capture(self.data_root)
            super()._start_session()

        def _prepare_game_window(self, hwnd, process_id):
            super()._prepare_game_window(hwnd, process_id)
            platform.wait_for_frames(hwnd, process_id, self._gate.checkpoint)
            self._emit("child_window_ready", {"capture": platform.capture_backend, "input": "mouse"})

        def _control_input(self, operation, arguments):
            if operation in ("start_game", "restart_game"):
                raise WindowError("子会话模式不允许自动重启游戏")
            return super()._control_input(operation, arguments)

    service = ChildService(default_data_root(), window_platform=platform)
    def report(result):
        print(result, flush=True)
        if socket.state() == QLocalSocket.LocalSocketState.ConnectedState:
            send(socket, {"error": result, "diagnostic": True})

    probe = InputProbe(platform, report)
    log_run, log_seq = None, 0
    def revoke():
        """即使业务线程卡住，也先撤销键鼠权限并取消准备中的任务。"""
        platform.closed = True
        cancelled.set()
        service.stop()

    from .child_heartbeat import Heartbeat, valid_pipe_name
    heartbeat = None
    next_dialog_check = 0
    frames = []
    sampled = None
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="child-start")
    preparing = operation = None
    try:
        until = time.monotonic() + 5
        while not socket.canReadLine():
            if socket.state() != QLocalSocket.LocalSocketState.ConnectedState or time.monotonic() >= until:
                raise WindowError("等待心跳握手超时")
            if not socket.waitForReadyRead(5):
                time.sleep(.02)
        hello = next(receive(socket))
        name = hello.get("heartbeat")
        if hello.get("cmd") != "hello" or hello.get("session") != sid or not valid_pipe_name(name):
            raise WindowError("无效的心跳握手")
        heartbeat = Heartbeat(socket, parent, name=name, on_pulse=platform.renew, on_loss=revoke)
        heartbeat.begin()
        logger.info("子会话 %s 独立心跳已连接", sid)
        while not platform.closed and socket.state() == QLocalSocket.LocalSocketState.ConnectedState:
            app.processEvents()
            if platform.closed or socket.state() != QLocalSocket.LocalSocketState.ConnectedState:
                break
            platform.check_link()
            if time.monotonic() >= next_dialog_check:
                from .child_input import dismiss_system_error
                dismiss_system_error(platform)
                next_dialog_check = time.monotonic() + 2
            for packet in receive(socket):
                if packet.get("session") != sid:
                    raise WindowError("会话编号不匹配")
                platform.check_link()
                cmd = packet["cmd"]
                if cmd == "close":
                    return
                try:
                    started = reporting = False
                    if preparing is not None:
                        if cmd == "stop":
                            cancelled.set()
                        if cmd not in ("status", "stop"):
                            raise WindowError("正在准备子会话任务")
                        if not preparing.done():
                            send(socket, {"preparing": operation})
                            continue
                        finished, preparing = preparing, None
                        cmd = operation
                        finished.result()
                        started = operation == "start"
                        if cancelled.is_set() and started:
                            service.stop()
                        logger.info("子会话 %s 准备完成", operation)
                    elif cmd in ("start", "launch_game"):
                        if service.status["phase"] == "running" or probe.timer.isActive():
                            raise WindowError("请等待任务或隔离测试结束")
                        probe.hide()
                        sampled = None
                        operation = cmd
                        cancelled.clear()
                        logger.info("子会话开始准备 %s", cmd)
                        if cmd == "start":
                            preparing = pool.submit(start_child_plan, service, platform, packet)
                        else:
                            preparing = pool.submit(launch_limbus, platform, service.data_root, parent,
                                                    packet.get("target"), packet.get("restart_pid"), cancelled)
                        send(socket, {"preparing": operation})
                        continue
                    elif cmd == "close_game":
                        service.completed_game(packet["run"], close=True)
                    elif cmd in ("stop", "pause", "resume"):
                        getattr(service, cmd)()
                    elif cmd in ("show_probe", "probe"):
                        if service.status["phase"] == "running" or probe.timer.isActive() or sampled:
                            raise WindowError("请等待当前任务或测试结束")
                        platform.configure_capture(service.data_root)
                        if cmd == "show_probe":
                            probe.showNormal()
                            probe.raise_()
                            probe.activateWindow()
                        else:
                            probe.hide()
                            frames.clear()
                            sampled = platform.target()
                    elif cmd != "status":
                        raise WindowError("未知命令")
                    if sampled:
                        import zlib
                        info = platform.target()
                        if any(info[k] != sampled[k] for k in ("hwnd", "process_id", "width", "height")):
                            raise WindowError("取帧过程中游戏窗口发生变化")
                        w, h = info["width"], info["height"]
                        pixels = platform.capture(info["hwnd"], w, h)
                        if not usable_frame(pixels, w, h):
                            raise WindowError("取帧失败或画面单色")
                        frames.append(zlib.crc32(pixels))
                        if len(frames) == 5:
                            send(socket, {"frames": 5, "distinct": len(set(frames)), "size": [w,h]})
                            sampled = None
                    reporting = True
                    state = service.ui_snapshot(log_run, log_seq)
                    log_run, log_seq = state["run_id"], state["last_sequence"]
                    try:
                        info = platform.target()
                    except WindowError:
                        info = None
                    result = state.get("result") or {}
                    send(socket, {"started": started, "phase": state["phase"], "paused": state["paused"],
                                  "logs": visible_logs(state["log_records"]),
                                  "pid": info and info["process_id"], "run": state.get("run_id"),
                                  "result": result.get("status"), "success": result.get("all_tasks_succeeded")})
                except Exception as exc:
                    if reporting or started:
                        # 主窗口无法确认任务状态，不能让已启动的任务继续无人监管地执行。
                        cancelled.set()
                        service.stop()
                    logger.exception("子会话命令 %s 失败", cmd)
                    sampled = None
                    send(socket, {"error": str(exc)[:500], "failed_cmd": cmd})
            if not socket.canReadLine() and not socket.waitForReadyRead(5):
                time.sleep(.02)
    finally:
        # 先撤销输入并停止工作流，再等待准备线程和心跳线程退出。
        revoke()
        logger.info("代理退出，管道状态=%s，准备中的命令=%s", socket.state(), operation if preparing else None)
        if heartbeat:
            heartbeat.close()
        pool.shutdown(wait=True, cancel_futures=True)
        if probe.backend:
            probe.backend.close()
        probe.close()
        service.shutdown()
        platform.frames.close()
        socket.abort()


if __name__ == "__main__":
    try:
        import sys
        run_agent(int(sys.argv[1]) if len(sys.argv) > 1 else None)
    except WindowError as exc:
        raise SystemExit(str(exc)) from None
