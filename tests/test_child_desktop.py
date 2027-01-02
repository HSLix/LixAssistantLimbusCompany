"""验证子会话控制界面、进程归属和断线保护。根目录运行 .venv/Scripts/python.exe -m pytest -q tests/test_child_desktop.py"""

import os
import sys
import time
from types import SimpleNamespace

import pytest

from lalc import child_agent as agent
from lalc.focused import WindowError, WindowsWindowPlatform


def platform_for_test():
    obj = object.__new__(agent.ChildPlatform)
    obj.sid, obj.deadline, obj.closed = 7, time.monotonic() + 3, False
    return obj


def test_lost_link_never_recovers(monkeypatch):
    obj = platform_for_test()
    monkeypatch.setattr(agent, "active_remote", lambda sid: False)
    with pytest.raises(WindowError):
        obj.check_link()
    monkeypatch.setattr(agent, "active_remote", lambda sid: True)
    with pytest.raises(WindowError):
        obj.check_link()
    expired = platform_for_test()
    expired.deadline = 0
    with pytest.raises(WindowError):
        expired.check_link()


def test_reject_foreign_window(monkeypatch):
    obj = platform_for_test()
    monkeypatch.setattr(agent, "active_remote", lambda sid: True)
    monkeypatch.setattr(WindowsWindowPlatform, "window_info", lambda *a: {"valid": True, "process_id": 42})
    monkeypatch.setattr(agent, "session_id", lambda pid: 1)
    with pytest.raises(WindowError):
        obj.window_info(55)
    with pytest.raises(WindowError):
        obj.open_game_process(42)
    with pytest.raises(WindowError):
        obj.start_game(None)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows")
def test_reconnect_initial_zero(monkeypatch):
    """重连初期保留排队任务，但超时、取消和已连接后的断线必须撤销任务。"""
    from PySide6.QtWidgets import QApplication
    from lalc import child_desktop as desktop
    from lalc import child_login
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(child_login.StartupGuard, "restore", lambda self: None)
    panel = desktop.ChildDesktop()
    panel.timer.stop()
    monkeypatch.setattr(desktop, "child_id", lambda: 7)
    monkeypatch.setattr(desktop, "session_id", lambda: 1)
    monkeypatch.setattr(desktop, "session_active", lambda sid: True)
    panel.previous_child = 7
    launches = []
    monkeypatch.setattr(panel, "launch_agent", lambda: launches.append(7))

    def begin():
        panel.rdp = SimpleNamespace(Connected=0)
        panel.connect_deadline = time.monotonic() + 5
        panel.request_run({"_sequence": [[{"id": "mirror"}], {}]}, "zh_CN")
        panel.refresh()
        assert panel.queued and "正在连接" in panel.status.text() and not launches

    begin()
    panel.toggle()
    assert not panel.busy and not panel.rdp and not panel.auto_launch
    begin()
    panel.connect_deadline = time.monotonic() - 1
    panel.refresh()
    assert not panel.busy and not panel.auto_launch and "连接失败" in panel.outcome
    begin()
    panel.rdp.Connected = 1
    panel.refresh()
    panel.refresh()
    assert panel.queued and launches == [7] and not panel.connect_deadline
    panel.rdp.Connected = 0
    panel.refresh()
    assert not panel.busy and "断开" in panel.outcome
    panel.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows")
@pytest.mark.parametrize("case", ["retry", "running", "changed", "cancel", "slow_shell", "unknown"])
def test_new_desktop_launch(monkeypatch, case):
    """模拟登录滞后，只有新桌面首次启动且确认代理缺失时允许补启动。"""
    from PySide6.QtWidgets import QApplication
    from lalc import child_desktop as desktop
    from lalc import child_login
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(child_login.StartupGuard, "restore", lambda self: None)
    panel = desktop.ChildDesktop()
    panel.timer.stop()
    panel.rdp = SimpleNamespace(Connected=1, Disconnect=lambda: None)
    now, sid = 100, 7
    launches = []
    processes = {("explorer.exe", 1)}
    monkeypatch.setattr(desktop, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(desktop, "child_id", lambda: sid)
    monkeypatch.setattr(desktop, "session_id", lambda: 1)
    monkeypatch.setattr(desktop, "session_active", lambda value: True)
    monkeypatch.setattr(desktop, "process_sessions", lambda names: processes)
    monkeypatch.setattr(desktop, "launch_agent", launches.append)
    panel.request_run({"_sequence": [[{"id": "mirror"}], {}]}, "zh_CN")
    now += 6
    panel.refresh()
    if case != "slow_shell":
        processes.add(("explorer.exe", sid))
    now += 2
    panel.refresh()
    assert not launches
    now += 1
    panel.refresh()
    if case == "slow_shell":
        assert not launches
        now += 7
        panel.refresh()
    assert launches == [7] and panel.queued
    now += 19
    panel.refresh()
    assert launches == [7] and panel.queued
    if case == "running":
        processes.add(("pythonw.exe", sid))
    elif case == "changed":
        sid = 8
    elif case == "cancel":
        panel.stop_run()
    elif case == "unknown":
        def unavailable(names):
            raise WindowError("模拟无法枚举进程")
        monkeypatch.setattr(desktop, "process_sessions", unavailable)
    now += 1
    panel.refresh()
    if case in ("retry", "slow_shell"):
        assert launches == [7, 7] and panel.queued
        now += 20
        panel.refresh()
        assert launches == [7, 7]
    else:
        assert launches == [7]
    assert not panel.busy and not panel.pending
    panel.shutdown()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows named pipes")
def test_windows_pipe_and_controls(monkeypatch):
    from PySide6.QtWidgets import QApplication
    from PySide6.QtNetwork import QLocalSocket
    from PySide6.QtTest import QTest
    from lalc import child_desktop as desktop
    processes = set()
    monkeypatch.setattr(desktop, "steam_sessions", lambda: processes)
    app = QApplication.instance() or QApplication([])
    panel = desktop.ChildDesktop()
    panel.show()
    app.processEvents()
    assert panel.read_only.isChecked()
    assert not panel.play.isEnabled() and not panel.probe.isEnabled()
    panel.rdp = SimpleNamespace(Connected=1, Disconnect=lambda: None)
    assert "pythonw.exe" in panel.path.text() and "start_child_agent.pyw" in panel.path.text()
    monkeypatch.setattr(desktop, "session_active", lambda sid: False)
    name = "lalc-ui-test-" + str(os.getpid())
    assert panel.server.listen(name)
    sid = agent.session_id()
    monkeypatch.setattr(desktop, "child_id", lambda: sid + 1)
    panel.refresh()
    assert not panel.launch.isEnabled()
    with pytest.raises(RuntimeError, match="尚未就绪"):
        desktop.launch_agent(sid + 1)
    monkeypatch.setattr(desktop, "session_active", lambda sid: True)
    panel.refresh()
    assert panel.launch.isEnabled()
    client = QLocalSocket()
    client.connectToServer(name)
    assert client.waitForConnected(1000)
    # 模拟普通代理无权通过 PID 查询管理员进程，管道仍应能核验两端。
    def denied(pid=None):
        raise WindowError("无法核对进程会话")
    monkeypatch.setattr(agent, "session_id", denied)
    assert agent.peer_session(client, client=False) == sid
    QTest.qWait(40)
    assert panel.socket is None
    client.abort()
    monkeypatch.setattr(desktop, "session_id", lambda: sid + 1)
    monkeypatch.setattr(desktop, "child_id", lambda: sid)
    client.connectToServer(name)
    assert client.waitForConnected(1000)
    QTest.qWait(40)
    assert panel.socket is not None, panel.message.text()
    assert agent.peer_session(panel.socket, client=True) == sid
    from lalc.child_heartbeat import Heartbeat
    assert client.canReadLine() or client.waitForReadyRead(1500), panel.message.text()
    hello, = agent.receive(client)
    assert hello["cmd"] == "hello"
    pulse = Heartbeat(client, sid, name=hello["heartbeat"]).begin()
    panel.refresh()
    agent.send(client, {"pid": 7, "paused": False, "phase": "idle"})
    QTest.qWait(40)
    assert panel.probe.isEnabled() and panel.isolation.isEnabled()
    panel.isolation.click()
    panel.probe.click()
    QTest.qWait(40)
    sent = [item["cmd"] for item in agent.receive(client)]
    assert [cmd for cmd in sent if cmd != "status"] == ["show_probe", "probe"]
    plan = {"_sequence": [[{"id": "mirror"}], {}]}
    def status(**fields):
        agent.send(client, {"pid": 7, "paused": False, "phase": "idle", **fields})
        QTest.qWait(40)

    status()
    panel.request_run(plan, "zh_CN")
    status()
    assert panel.pending and panel.busy and not panel.isolation.isEnabled()
    agent.send(client, {"preparing": "start"})
    QTest.qWait(40)
    assert panel.pending and panel.socket and not panel.read_only.isEnabled()
    packet = next(p for p in agent.receive(client) if p["cmd"] == "start")
    assert packet["plan"] == plan and packet["language"] == "zh_CN"
    status(started=True, phase="finished", result="completed", success=True)
    assert panel.message.text() == "任务完成" and not panel.busy
    panel.request_run(plan, "zh_CN")
    status(failed_cmd="start", error="拒绝启动")
    status()
    assert not panel.pending and not panel.busy and panel.message.text() == "拒绝启动"
    panel.request_run(plan, "zh_CN")
    status(started=True, phase="running", run=9)
    assert panel.running and panel.busy
    panel.command("pause")
    status(phase="running", paused=True, run=9)
    assert panel.paused
    panel.command("resume")
    panel.stop_run()
    status(phase="finished", result="interrupted", success=False)
    commands = [p["cmd"] for p in agent.receive(client) if p["cmd"] != "status"]
    assert commands[-4:] == ["start", "pause", "resume", "stop"]
    assert not panel.busy and not panel.stopping
    status(pid=None)
    closed = []
    processes.add(("limbuscompany.exe", sid + 1))
    monkeypatch.setattr(desktop, "WindowsWindowPlatform", lambda: SimpleNamespace(
        find_windows=lambda: [123], window_info=lambda hwnd: dict(valid=True, process_id=42),
        user32=SimpleNamespace(PostMessageW=lambda hwnd, msg, *_: closed.append((hwnd.value, msg)) or True)))
    monkeypatch.setattr(desktop, "session_id", lambda pid=None: sid + 1)
    panel.request_run(plan, "zh_CN")
    status(pid=None)
    assert panel.close_deadline and closed == [(123, 0x0010)]
    assert not [p for p in agent.receive(client) if p["cmd"] == "launch_game"]
    panel.stop_run()
    processes.clear()
    status(pid=None)
    assert not panel.close_deadline and not [p for p in agent.receive(client) if p["cmd"] == "launch_game"]
    processes.add(("limbuscompany.exe", sid + 1))
    panel.request_run(plan, "zh_CN")
    processes.clear()
    status(pid=None)
    assert [p["cmd"] for p in agent.receive(client) if p["cmd"] != "status"] == ["launch_game"]
    panel.stop_run()
    status()
    assert not panel.busy and not [p for p in agent.receive(client) if p["cmd"] == "start"]
    status(pid=None)
    panel.request_run(plan, "zh_CN")
    status(pid=19)
    assert panel.queued and not panel.pending
    status(pid=19)
    status(pid=19)
    assert panel.pending and panel.queued is None
    assert [p["cmd"] for p in agent.receive(client) if p["cmd"] != "status"] == ["launch_game", "start"]
    status(started=True, phase="finished", result="completed", success=True)
    panel.close()
    assert panel.socket and panel.timer.isActive() and not panel.isVisible()
    panel.request_run(plan, "zh_CN")
    pulse.close()
    client.abort()
    QTest.qWait(60)
    assert panel.retried and panel.auto_launch and not panel.busy and panel.queued is None
    panel.rdp.Connected = 0
    panel.refresh()
    assert panel.socket is None and not panel.probe.isEnabled() and not panel.pending
    panel.shutdown()
    panel.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows")
def test_isolation_probe_stops_before_input(monkeypatch):
    from lalc.child_probe import InputProbe
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    obj = platform_for_test()
    obj.closed = True
    results = []
    panel = InputProbe(obj, results.append)
    panel.begin()
    panel.sample()
    assert not panel.timer.isActive() and panel.backend is None
    assert results and "停止" in results[0]
    panel.close()
    app.processEvents()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows")
def test_probe_uses_own_coordinates_after_five_frames(monkeypatch):
    """复现第五帧后误查游戏归属的问题，替身记录输入，不发送真实键鼠事件。"""
    from PySide6.QtWidgets import QApplication
    from lalc import windows_input
    from lalc.child_probe import InputProbe

    app = QApplication.instance() or QApplication([])
    obj = platform_for_test()
    events, results = [], []
    panel = InputProbe(obj, results.append)
    hwnd = int(panel.winId())

    def rect(handle, out):
        assert handle == hwnd
        out._obj.right, out._obj.bottom = 480, 280
        return True

    def convert(handle, out):
        assert handle == hwnd
        out._obj.x += 100
        out._obj.y += 200
        return True

    obj.user32 = SimpleNamespace(GetClientRect=rect, ClientToScreen=convert)
    monkeypatch.setattr(panel, "verify", lambda: hwnd)
    monkeypatch.setattr(WindowsWindowPlatform, "capture",
                        lambda *args: bytes([len(panel.frames)]) * (480 * 280 * 4))
    monkeypatch.setattr(windows_input, "WindowsInputBackend", lambda platform: SimpleNamespace(
        move_cursor=lambda x, y: events.append((x, y)),
        key=lambda code, up: events.append((code, up)), close=lambda: None))
    panel.begin()
    for _ in range(5):
        panel.sample()
    assert events == [(160, 340), (0x7e, False), (0x7e, True)], results
    panel.moved = panel.key_seen = True
    panel.sample()
    assert "5 帧画面均有变化" in results[0]
    assert panel.backend is None and not panel.timer.isActive()
    panel.close()
    app.processEvents()

@pytest.mark.parametrize("steam_sid", [6, 9])
def test_child_steam_launch_is_confined(monkeypatch, tmp_path, steam_sid):
    """允许主、子桌面 Steam 正常切换，仍拒绝第三方会话及尚未退出的主游戏。"""
    import subprocess
    from lalc import game_version
    calls = []
    platform = SimpleNamespace(sid=6, check_link=lambda: None, find_windows=lambda: [])
    monkeypatch.setattr(subprocess, "Popen", lambda args, cwd: calls.append((args, cwd)))
    for conflict in [("steam.exe", 1), ("limbuscompany.exe", 9), ("limbuscompany.exe", 1)]:
        monkeypatch.setattr(agent, "steam_sessions", lambda: {("steam.exe", 9), conflict})
        with pytest.raises(WindowError, match="其他桌面"):
            agent.launch_limbus(platform, tmp_path, 9)
    assert not calls
    monkeypatch.setattr(agent, "steam_sessions", lambda: {("steam.exe", steam_sid)})
    monkeypatch.setattr(game_version, "load_steam_root", lambda _: tmp_path)
    monkeypatch.setattr(game_version, "installation", lambda _: (tmp_path, None, None))
    agent.launch_limbus(platform, tmp_path, 9)
    assert calls == [([str(tmp_path / "steam.exe"), "-applaunch", "1973530"], tmp_path)]


def test_child_logs_are_bounded():
    records = agent.visible_logs([{"event": "component_log", "message": "文"*900, "private": "hidden"}])
    assert records == [{"event": "component_log", "message": "文"*512}]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows named pipes")
@pytest.mark.parametrize("mode", ["slow", "disconnect", "running_disconnect", "status_error"])
def test_child_agent_start_and_disconnect(tmp_path, mode):
    """用独立代理进程验证慢启动、准备中断线、运行中断线及状态上报失败，不访问真实游戏。"""
    import subprocess
    from pathlib import Path
    from PySide6.QtNetwork import QLocalServer
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    server = QLocalServer()
    name = f"lalc-test-slow-{os.getpid()}"
    assert server.listen(name)
    script = """
import sys, time
from pathlib import Path
from lalc import application, child_agent as agent
agent.active_remote = lambda sid: True
agent.pipe_name = lambda parent: sys.argv[1]
agent.peer_session = lambda *a, **kw: agent.ctypes.windll.kernel32.WTSGetActiveConsoleSessionId()
application.default_data_root = lambda: Path(sys.argv[2])
agent.ChildPlatform.target = lambda obj: {"process_id": 42}
def slow(service, platform, packet):
    if sys.argv[3] != "slow":
        import threading
        stopped = threading.Event()
        def stop():
            stopped.set()
            Path(sys.argv[2], "stopped").touch()
        service.stop = stop
        if sys.argv[3] == "disconnect":
            Path(sys.argv[2], "waiting").touch()
            if stopped.wait(3) and platform.closed:
                Path(sys.argv[2], "revoked").touch()
        elif sys.argv[3] == "running_disconnect":
            service.ui_snapshot = lambda *args: dict(run_id=1, last_sequence=0, phase="running",
                                                     paused=False, log_records=[])
        else:
            def broken_snapshot(*args):
                raise TypeError("snapshot failed")
            service.ui_snapshot = broken_snapshot
        return
    time.sleep(6.5)
    platform.check_link()
    assert len(packet["plan"]["settings"]) == 64000
agent.start_child_plan = slow
agent.run_agent()
"""
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
               QT_QPA_PLATFORM="offscreen")
    from lalc.child_heartbeat import Heartbeat
    pulse = None
    proc = subprocess.Popen([sys.executable, "-B", "-c", script, name, str(tmp_path), mode], env=env)
    try:
        assert server.waitForNewConnection(10000)
        socket = server.nextPendingConnection()
        sid = agent.session_id()
        pulse = Heartbeat(socket, sid).begin()
        agent.send(socket, {"cmd": "hello", "session": sid, "heartbeat": pulse.pipe})
        agent.send(socket, {"cmd": "start", "session": sid, "plan": {"settings": "x"*64000}})
        deadline = time.monotonic() + 12
        replies = 0
        while time.monotonic() < deadline:
            socket.flush()
            until = time.monotonic() + 3
            while not socket.canReadLine() and time.monotonic() < until:
                app.processEvents()
                time.sleep(.01)
            assert socket.canReadLine(), (socket.errorString(), pulse.failure, pulse.count)
            reply, = agent.receive(socket)
            if mode == "disconnect":
                until = time.monotonic() + 2
                while not (tmp_path / "waiting").exists() and time.monotonic() < until:
                    time.sleep(.01)
                assert (tmp_path / "waiting").exists()
                socket.abort()
                assert proc.wait(timeout=5) == 0
                assert (tmp_path / "revoked").exists()
                return
            if mode == "status_error" and "error" in reply:
                assert reply["error"] == "snapshot failed"
                assert (tmp_path / "stopped").exists()
                return
            if mode == "running_disconnect" and reply.get("started"):
                assert reply["phase"] == "running" and not (tmp_path / "stopped").exists()
                socket.abort()
                assert proc.wait(timeout=5) == 0
                assert (tmp_path / "stopped").exists()
                return
            if reply.get("started"):
                break
            assert reply == {"preparing": "start"}
            replies += 1
            time.sleep(.3)
            agent.send(socket, {"cmd": "status", "session": sid})
        assert replies >= 10 and reply.get("started")
        assert pulse.count >= 10 and not pulse.failure
        agent.send(socket, {"cmd": "close", "session": sid})
        socket.flush()
        assert proc.wait(timeout=5) == 0
    finally:
        if pulse:
            pulse.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        server.close()
        app.processEvents()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows named pipes")
def test_heartbeat_independent_of_both_event_loops(monkeypatch):
    """暂停双方业务收发和界面事件超过 6 秒，再仅断开心跳验证输入撤销。"""
    from threading import Event
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    from PySide6.QtWidgets import QApplication
    from lalc.child_heartbeat import Heartbeat

    app = QApplication.instance() or QApplication([])
    sid = agent.session_id()
    platform = platform_for_test()
    platform.sid, platform.deadline = sid, 0
    monkeypatch.setattr(agent, "active_remote", lambda current: current == sid)
    revoked = Event()

    def revoke():
        platform.closed = True
        revoked.set()

    server = QLocalServer()
    assert server.listen(f"lalc-test-idle-{os.getpid()}")
    client = QLocalSocket()
    client.connectToServer(server.serverName())
    assert client.waitForConnected(1000)
    server.waitForNewConnection(1000)
    control = server.nextPendingConnection()
    host = Heartbeat(control, sid).begin()
    child = None
    try:
        child = Heartbeat(client, sid, name=host.pipe, on_pulse=platform.renew, on_loss=revoke).begin()
        time.sleep(6.5)
        assert host.count >= 10 and child.count >= 10
        assert not host.failure and not child.failure
        platform.check_link()
        host.close()
        assert revoked.wait(1.5)
        assert client.state() == QLocalSocket.LocalSocketState.ConnectedState
        with pytest.raises(WindowError):
            platform.check_link()
        with pytest.raises(WindowError):
            platform.renew(time.monotonic() + 5)
    finally:
        host.close()
        if child:
            child.close()
        client.abort()
        server.close()
        app.processEvents()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows")
def test_independent_child_preview(monkeypatch):
    """预览独立于主窗口，关闭只隐藏，重新打开复用原窗口。"""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QWidget
    from lalc.child_login import StartupGuard
    from lalc.run_editor import RunEditor

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(StartupGuard, "restore", lambda self: None)
    main = QWidget()
    editor = SimpleNamespace(owner=main, child=None, child_changed=lambda: None, append_logs=lambda rows: None)
    editor.ensure_child = lambda: RunEditor.ensure_child(editor)
    main.show()
    preview = editor.ensure_child()
    try:
        RunEditor.open_child(editor)
        app.processEvents()
        assert preview.isWindow() and preview.parentWidget() is None
        assert preview.windowHandle().transientParent() is None
        assert not preview.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
        main.showMinimized()
        app.processEvents()
        assert preview.isVisible() and not preview.isMinimized()
        main.showNormal()
        preview.showMinimized()
        app.processEvents()
        assert main.isVisible() and not main.isMinimized()
        preview.close()
        assert preview.isHidden() and preview.timer.isActive()
        RunEditor.open_child(editor)
        app.processEvents()
        assert editor.child is preview and preview.isVisible() and not preview.isMinimized()
    finally:
        preview.shutdown()
        main.close()
        app.processEvents()
    assert not preview.isVisible() and not preview.timer.isActive()


def test_child_language_restart_is_bound_to_announced_pid(monkeypatch, tmp_path):
    import subprocess
    from lalc import game_language, game_version
    path = tmp_path / "LimbusCompany.exe"
    path.touch()
    config = game_language.config_path(tmp_path)
    config.parent.mkdir(parents=True)
    config.write_text('{"lang":"LLC_zh-CN"}')
    calls = []
    process = SimpleNamespace(path=path, exited=lambda: True, close=lambda: None)
    platform = SimpleNamespace(sid=6, check_link=lambda: None, find_windows=lambda: [32],
                               target=lambda: dict(hwnd=32, process_id=8), open_game_process=lambda pid: process)
    monkeypatch.setattr(game_version, "load_steam_root", lambda _: tmp_path)
    monkeypatch.setattr(game_version, "installation", lambda _: (tmp_path, tmp_path, None))
    monkeypatch.setattr(game_language, "native_english", lambda: True)
    monkeypatch.setattr(game_language, "request_close", lambda p, hwnd, pid: calls.append(pid))
    monkeypatch.setattr(agent, "steam_sessions", lambda: set() if calls else {("limbuscompany.exe", 6)})
    monkeypatch.setattr(subprocess, "Popen", lambda args, cwd: calls.append(args[-1]))
    with pytest.raises(WindowError, match="已变化"):
        agent.launch_limbus(platform, tmp_path, 9, "en", 7)
    assert calls == []
    agent.launch_limbus(platform, tmp_path, 9, "en", 8)
    assert calls == [8, "1973530"]
    assert not game_language.check_target(tmp_path, "en")

@pytest.mark.skipif(sys.platform != "win32", reason="Windows 子会话")
def test_packaged_agent_command(tmp_path, monkeypatch):
    """自动与手动启动都使用成品入口，非法会话不能退回手动模式。"""
    from lalc import child_boot, child_desktop
    from lalc.__main__ import main

    folder = tmp_path / "LALC 安装"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(folder / "LALC-console.exe"))
    calls = []
    monkeypatch.setattr(child_boot, "start_agent", lambda sid=None: calls.append(sid) or 0)
    for sid in (None, 7):
        exe, args, cwd = child_desktop.agent_command(sid)
        assert exe == folder / "LALC.exe" and cwd == folder
        assert main(args.split()) == 0
    for invalid in ("0", "-1", "4294967295", "bad"):
        assert main(["--child-agent", invalid]) == 2
    assert calls == [None, 7]
