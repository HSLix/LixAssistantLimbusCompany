"""验证 Windows 定时序列和结束行为。根目录运行 .venv/Scripts/python.exe -m pytest -q tests/test_sequence_schedule.py"""

from datetime import datetime
from types import SimpleNamespace
import sys
import threading

import pytest

from lalc import sequence_schedule as schedule
from lalc.schedule_queue import ScheduleQueue
from lalc.sequences import Sequences
from test_user_pages import app, owner

FIRST = "a" * 32
SECOND = "b" * 32


def daily(**changes):
    return dict(enabled=True, kind="daily", days=[0, 6], times=["05:00", "13:00"],
                date="2030-01-02", close=True, wake=False, catch_up=True) | changes


def test_trigger_boundaries():
    now = datetime(2030, 1, 2, 5)
    assert schedule.occurrences(daily(), now) == [datetime(2030, 1, 2, 13), datetime(2030, 1, 3, 5)]
    assert schedule.occurrences(daily(kind="date"), now) == [datetime(2030, 1, 2, 13)]
    assert schedule.occurrences(daily(kind="weekly"), now)[0].weekday() == 6
    assert schedule.occurrences(daily(kind="weekly"), datetime(2030, 1, 6, 14))[0].weekday() == 0
    for config in (daily(times=["24:00"]), daily(times=["05:00"]*2), daily(kind="weekly", days=[])):
        with pytest.raises(ValueError):
            schedule.occurrences(config, now)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows COM")
@pytest.mark.parametrize("kind", ["weekly", "daily", "date"])
def test_windows_definitions(kind):
    """仅生成原生任务定义，不登记到系统。"""
    import comtypes.client
    service = comtypes.client.CreateObject("Schedule.Service", dynamic=True)
    task = schedule.definition(service, "LalcTest", FIRST, daily(kind=kind, wake=True), datetime(2029, 1, 1))
    assert task.Triggers.Count == 2
    assert task.Settings.StartWhenAvailable and task.Settings.WakeToRun
    assert task.Settings.MultipleInstances == 0 and task.Settings.ExecutionTimeLimit == "PT0S"
    assert task.Principal.RunLevel == 1 and task.Principal.LogonType == 3
    action = task.Actions.Item(1)
    assert action.Path.lower().endswith("pythonw.exe")
    assert action.Arguments == "-m lalc --scheduled-sequence " + FIRST
    if kind == "weekly":
        assert "<Sunday" in task.XmlText and "<Monday" in task.XmlText


def test_schedule_storage(tmp_path, monkeypatch):
    store = Sequences(tmp_path)
    store.data["plans"].append(dict(name="example", steps=[]))
    calls = []
    monkeypatch.setattr(schedule, "register", lambda *args: calls.append(args))
    schedule.update_schedule(store, 0, daily())
    identity = calls[0][0]
    assert schedule.valid_id(identity)
    store.data["plans"][0]["name"] = "renamed"
    schedule.update_schedule(store, 0, daily(enabled=False))
    assert calls[-1] == (identity, daily(enabled=False))
    with monkeypatch.context() as m:
        def fail(*args):
            raise OSError("registration")
        m.setattr(schedule, "register", fail)
        for value in [daily(), None]:
            with pytest.raises(OSError):
                schedule.update_schedule(store, 0, value)
            assert Sequences(tmp_path).data == store.data
            assert not store.data["plans"][0]["schedule"]["enabled"]
    schedule.update_schedule(store, 0, None)
    assert calls[-1] == (identity, None)
    assert not Sequences(tmp_path).data["plans"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows COM")
def test_register_and_disable_with_fake_folder(monkeypatch):
    """将注册和删除写入内存替身，禁止在测试电脑留下任务。"""
    import comtypes.client
    calls = []
    folder = SimpleNamespace(RegisterTaskDefinition=lambda *args: calls.append(args),
                             DeleteTask=lambda *args: calls.append(args))
    service = SimpleNamespace(Connect=lambda: None, ConnectedDomain="example", ConnectedUser="tester",
                              GetFolder=lambda path: folder)
    monkeypatch.setattr(comtypes.client, "CreateObject", lambda *a, **kw: service)
    monkeypatch.setattr(schedule, "definition", lambda *args: "definition")
    schedule.register(FIRST, daily())
    schedule.register(FIRST, daily(enabled=False))
    name = "LALC-Sequence-" + FIRST
    assert calls == [(name, "definition", 6, "example\\tester", None, 3), (name, 0)]
    with pytest.raises(ValueError):
        schedule.register("invalid", None)


def test_schedule_dialog(app):
    from lalc.schedule_gui import ScheduleDialog
    dialog = ScheduleDialog(None, {})
    assert dialog.kind.count() == 3
    dialog.add_time("05:00")
    dialog.validate()
    assert dialog.error.text()
    dialog.times[1][1].click()
    dialog.validate()
    assert dialog.config["close"] and dialog.config["catch_up"] and not dialog.config["wake"]
    assert dialog.config["times"] == ["05:00"]
    dialog.deleteLater()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 定时入口")
@pytest.mark.parametrize("owner", ["plans"], indirect=True)
def test_switch_and_rename(owner, monkeypatch):
    from lalc.schedule_gui import ScheduleDialog
    from PySide6.QtWidgets import QInputDialog
    editor = owner.user.editor
    switch = editor.schedule_row.toggle
    calls = []
    monkeypatch.setattr(schedule, "register", lambda *args: calls.append(args))
    monkeypatch.setattr(ScheduleDialog, "exec", lambda self: 0)
    switch.setChecked(True)
    assert not switch.isChecked() and not calls
    def save(self):
        self.validate()
        return self.result()
    monkeypatch.setattr(ScheduleDialog, "exec", save)
    switch.setChecked(True)
    identity, config = calls[-1]
    assert config["enabled"] and config["close"]
    switch.setChecked(False)
    assert not calls[-1][1]["enabled"]
    switch.setChecked(True)
    assert calls[-1] == (identity, config)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("renamed", True))
    editor.plan_name("rename")
    assert editor.plans[0]["schedule_id"] == identity
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("copy", True))
    editor.plan_name("copy")
    assert not switch.isChecked() and "schedule" not in editor.plans[1]
    assert len(calls) == 3


def test_corrupt_schedule_rejected(tmp_path):
    store = Sequences(tmp_path)
    store.data["plans"].append(dict(name="invalid", steps=[], schedule_id=FIRST, schedule=daily(close="false")))
    store.save()
    with pytest.raises(ValueError, match="自动触发"):
        Sequences(tmp_path)


@pytest.mark.parametrize("owner", ["plans"], indirect=True)
@pytest.mark.parametrize("started,close", [(True, True), (False, True), (True, False)])
def test_dispatch_and_close(app, owner, monkeypatch, started, close):
    user = owner.user
    editor = user.editor
    plan = editor.plans[0]
    plan.update(schedule_id=FIRST, schedule=daily())
    editor.plans.append(dict(plan, name="other", schedule_id=SECOND, schedule=daily(close=close)))
    editor.single_btn.click()
    if editor.schedule_row:
        assert editor.schedule_row.isHidden()
    queue = ScheduleQueue(owner, started=started)
    calls = []
    monkeypatch.setattr(user, "close", lambda: calls.append("assistant"))
    monkeypatch.setattr(user.service, "start_plan", lambda **kwargs: calls.append(editor.index))
    def check_game(run, *, close):
        calls.append("game" if close else "poll")
        return close
    monkeypatch.setattr(user.service, "completed_game", check_game)
    user.owns_run = True
    user.running_sequence = SECOND
    queue.enqueue(SECOND)
    queue.enqueue(FIRST)
    queue.advance()
    assert not calls
    user.owns_run = False
    queue.advance()
    assert calls == [0] and not editor.single
    queue.enqueue(FIRST)
    queue.enqueue(SECOND)
    queue.enqueue(SECOND)
    queue.advance()
    assert calls == [0]
    user.owns_run = False
    queue.advance()
    assert calls == [0, 1]
    user.owns_run = False
    queue.advance()
    if close:
        assert calls == [0, 1, "game"]
        queue.advance()
        assert calls == [0, 1, "game", "poll"] + (["assistant"] if started else [])
    else:
        assert calls == [0, 1]
    assert not queue.timer.isActive()


@pytest.mark.skipif(sys.platform != "win32", reason="子会话仅 Windows")
@pytest.mark.parametrize("owner", ["plans"], indirect=True)
def test_child_dispatch(owner, monkeypatch):
    user = owner.user
    editor = user.editor
    editor.plans[0].update(schedule_id=FIRST, schedule=daily())
    editor.child_button.click()
    child = editor.ensure_child()
    calls = []
    def begin(plan):
        calls.append("start")
        child.queued = {}
    monkeypatch.setattr(editor, "run_child", begin)
    monkeypatch.setattr(child, "command", lambda cmd, **kwargs: calls.append((cmd, kwargs)))
    queue = ScheduleQueue(owner)
    queue.enqueue(FIRST)
    queue.advance()
    queue.advance()
    assert calls == ["start"]
    child.queued = None
    child.submitted_run, child.pid = 94, 18
    with monkeypatch.context() as m:
        m.setattr(child, "socket", object())
        queue.advance()
        queue.advance()
        assert calls == ["start", ("close_game", {"run": 94})]
        child.pid = None
        queue.advance()
    assert not queue.timer.isActive()


def test_window_must_belong_to_completed_run():
    from lalc.application import ApplicationService
    calls = []
    info = dict(process_id=41, valid=True)
    platform = SimpleNamespace(find_windows=lambda: [123], window_info=lambda hwnd: info,
                               user32=SimpleNamespace(PostMessageW=lambda hwnd, msg, *_: calls.append(msg) or True))
    service = SimpleNamespace(_run_window=(123, 42), _state=dict(phase="finished", run_id=2),
                              _condition=threading.Condition(), _window_platform=lambda: platform)
    assert not ApplicationService.completed_game(service, 2, close=True)
    info["process_id"] = 42
    assert not ApplicationService.completed_game(service, 1, close=True)
    assert ApplicationService.completed_game(service, 2, close=True)
    assert calls == [0x0010]


@pytest.mark.parametrize("owner", ["plans"], indirect=True)
def test_scheduled_gui_and_second_process(tmp_path, owner):
    """隔离用户目录，在真实 GUI 中运行示例工作流，测试第二个进程提交排队请求。"""
    import os
    import subprocess
    import time
    from pathlib import Path

    editor = owner.user.editor
    plan = editor.plans[0]
    plan.update(schedule_id=FIRST, schedule=daily())
    editor.plans.append(dict(plan, name="second", schedule_id=SECOND))
    editor.store.save()
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path), LOCALAPPDATA=str(tmp_path),
               QT_QPA_PLATFORM="offscreen", PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
    script = """
import sys, time
from pathlib import Path
from lalc import gui
from lalc.lifecycle import ApplicationLifecycle
from lalc.application import ApplicationService
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
def connect(self):
    with Path('runs').open('a') as record:
        print(self.status['run_id'], file=record)
    until = time.monotonic() + 15
    while not Path('release').exists() and time.monotonic() < until:
        time.sleep(.03)
# 隔离真实 Steam、工具箱和网络；此测试只验证跨进程排队。
from lalc import llc_gui
llc_gui.find_toolbox = lambda saved: None
llc_gui.observe_game_version = lambda root: None
llc_gui.load_steam_root = lambda root: None
ApplicationService._start_session = connect
gui.default_data_root = lambda: Path.cwd() / 'data'
gui.GuiCoordinator.start_ocr_check = lambda self: None
app = QApplication([])
QTimer.singleShot(25000, lambda: app.exit(2))
lifecycle = ApplicationLifecycle()
result = gui.run_gui(lifecycle, scheduled=sys.argv[1])
lifecycle.shutdown()
sys.exit(result)
"""
    process = subprocess.Popen([sys.executable, "-c", script, FIRST], env=env, cwd=tmp_path,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        until = time.monotonic() + 15
        while not (tmp_path / "runs").exists() and process.poll() is None and time.monotonic() < until:
            time.sleep(.05)
        if not (tmp_path / "runs").exists():
            pytest.fail(str(process.communicate(timeout=15)))
        client = """
import sys
from PySide6.QtWidgets import QApplication
from lalc.gui_instance import GuiInstance
app = QApplication([])
assert GuiInstance().forward(False, sys.argv[1])
assert GuiInstance().forward(False, sys.argv[2])
"""
        subprocess.run([sys.executable, "-c", client, FIRST, SECOND], env=env, cwd=tmp_path, check=True, timeout=12)
        (tmp_path / "release").touch()
        output = process.communicate(timeout=18)
        assert process.returncode == 0, output
        assert len((tmp_path / "runs").read_text().splitlines()) == 2, output
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)

@pytest.mark.skipif(sys.platform != "win32", reason="Windows 子会话")
def test_packaged_child_controls(request, monkeypatch):
    """打包版可切换运行桌面，预览使用成品命令。"""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    editor = request.getfixturevalue("owner").user.editor
    assert not editor.child_button.isHidden()
    editor.child_button.click()
    assert editor.background and not editor.preview.isHidden()
    assert "--child-agent" in editor.ensure_child().path.text()
    editor.desktop_button.click()
    assert not editor.background and editor.preview.isHidden()
