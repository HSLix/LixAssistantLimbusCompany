"""覆盖窗口连接、异步聚焦重试及取消、原始异常、内存截图及 Run 观察证据。

在项目根目录运行：
UV_CACHE_DIR=.generated/uv-cache uv run --frozen pytest -q tests/test_focused_observation.py
"""

from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

import lalc.__main__ as cli
import lalc.application as application
import lalc.focused as focused
from lalc.application import ApplicationService
from lalc.focused import FocusedAutomationSession, WindowError, WindowsWindowPlatform
from lalc.manifest import ManifestManager
from lalc.runtime import UserInterruption


FIXTURE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "focused-observation"


def png_image(path: Path) -> tuple[tuple[int, int], bytes]:
    """解码本例的 RGB PNG，核对尺寸及实际像素，而非只看扩展名。"""

    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert data[12:16] == b"IHDR"
    width, height = struct.unpack(">II", data[16:24])
    assert data[24:29] == bytes([8, 2, 0, 0, 0])
    offset = 33
    assert data[offset + 4:offset + 8] == b"IDAT"
    length = struct.unpack(">I", data[offset:offset + 4])[0]
    pixels = zlib.decompress(data[offset + 8:offset + 8 + length])
    return (width, height), pixels


class FakeWindowPlatform:
    """用可控前台状态代替 Windows API，不模拟游戏输入。"""

    def __init__(self, windows: list[int] | None = None, *, checkpoint=None) -> None:
        self.windows = [42] if windows is None else windows
        self.foreground = False
        self.minimized = True
        self.visible = True
        self.width = 2
        self.height = 2
        self.captures = 0
        self.focus_calls = 0
        self.blur_during_capture = False

    def cursor_position(self, hwnd):
        return {"x": -1, "y": -1, "inside": False}

    def create_input_backend(self):
        from test_input_control import FakeInput
        return FakeInput()

    def open_game_process(self, pid):
        from test_input_control import FakeProcess
        return FakeProcess(pid)

    def find_windows(self) -> list[int]:
        return self.windows

    def focus(self, hwnd: int, *, checkpoint=None, max_attempts=10, on_first_attempt=None, fallback=None) -> None:
        if checkpoint is not None:
            checkpoint()
        self.focus_calls += 1
        self.foreground = True
        self.minimized = False

    def window_info(self, hwnd: int) -> dict:
        return {
            "hwnd": hwnd, "process_id": 7, "process_path": "C:/Games/LimbusCompany.exe",
            "title": "LimbusCompany", "class": "UnityWndClass", "valid": hwnd in self.windows,
            "visible": self.visible, "minimized": self.minimized,
            "foreground": self.foreground, "width": self.width, "height": self.height,
        }

    def capture(self, hwnd: int, width: int, height: int) -> bytes:
        self.captures += 1
        if self.blur_during_capture:
            self.blur_during_capture = False
            self.foreground = False
        return bytes([self.captures, 2, 3, 255]) * (width * height)

    def resize_client(self, hwnd, width, height):
        assert self.foreground and not self.minimized
        self.width, self.height = width, height


def test_connect_saves_exact_screenshot_without_creating_run(tmp_path: Path) -> None:
    platform = FakeWindowPlatform()
    service = ApplicationService(tmp_path, window_platform=platform)
    result = service.connect()

    assert platform.focus_calls == platform.captures == 1
    assert result["image"] == {"observation": 1, "width": 2, "height": 2}
    assert Path(result["image_path"]).suffix == ".png"
    assert png_image(Path(result["image_path"])) == ((2, 2), bytes([0, 3, 2, 1, 3, 2, 1]) * 2)
    log = Path(result["log_path"]).read_text(encoding="utf-8")
    assert f"image_path={result['image_path']}" in log
    assert "width=2\nheight=2\n" in log
    assert service.state["run_id"] is None
    assert not (tmp_path / "traces").exists()
    assert not (tmp_path / "ledger").exists()


def test_connect_cli_reports_saved_paths(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "default_data_root", lambda: tmp_path)
    monkeypatch.setattr(application, "WindowsWindowPlatform", FakeWindowPlatform)
    assert cli.main(["connect"]) == 0
    output = capsys.readouterr().out
    assert "Connected: LimbusCompany (2x2)" in output
    assert "Screenshot: " in output and "Log: " in output
    assert len(list((tmp_path / "connections").glob("*.png"))) == 1
    assert len(list((tmp_path / "logs").glob("lalc-*.log"))) == 1


def test_focus_waits_for_async_activation_on_repeated_connections(monkeypatch) -> None:
    now = [0.0]
    foreground = [10]
    requests: list[int] = []
    platform = WindowsWindowPlatform.__new__(WindowsWindowPlatform)
    platform.checkpoint = None
    platform.user32 = SimpleNamespace(
        GetForegroundWindow=lambda: foreground[0],
        IsWindow=lambda hwnd: True,
        IsIconic=lambda hwnd: False,
        SetForegroundWindow=lambda hwnd: requests.append(hwnd) or 1,
    )

    def sleep(duration: float) -> None:
        now[0] += duration
        foreground[0] = 42

    monkeypatch.setattr(focused.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(focused.time, "sleep", sleep)
    for _ in range(2):
        foreground[0] = 10
        platform.focus(42)
        assert foreground[0] == 42
    platform.focus(42)
    assert requests == [42, 42]


@pytest.mark.parametrize("returned", [0, 1])
def test_focus_retries_can_be_cancelled(monkeypatch, returned: int) -> None:
    now = [0.0]
    requests = []
    platform = WindowsWindowPlatform.__new__(WindowsWindowPlatform)
    platform.user32 = SimpleNamespace(
        GetForegroundWindow=lambda: 10,
        IsWindow=lambda hwnd: True,
        IsIconic=lambda hwnd: False,
        SetForegroundWindow=lambda hwnd: requests.append(hwnd) or returned,
    )

    def checkpoint():
        if now[0] >= 4:
            raise UserInterruption()

    platform.checkpoint = checkpoint
    monkeypatch.setattr(focused.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(focused.time, "sleep", lambda duration: now.__setitem__(0, now[0] + duration))
    with pytest.raises(UserInterruption) as captured:
        platform.focus(42)
    assert captured.value.reason == "cancel"
    assert requests == [42] * 4
    assert now[0] >= 4


def test_connect_cli_shows_original_exception(tmp_path: Path, monkeypatch, capsys) -> None:
    platform = FakeWindowPlatform()

    def focus(hwnd: int) -> None:
        try:
            raise OSError(5, "Access is denied")
        except OSError as error:
            raise WindowError("Cannot focus the game window") from error

    platform.focus = focus
    monkeypatch.setattr(cli, "default_data_root", lambda: tmp_path)
    monkeypatch.setattr(application, "WindowsWindowPlatform", lambda **_: platform)
    assert cli.main(["connect"]) == 1
    output = capsys.readouterr().err
    assert "WindowError: Cannot focus the game window" in output
    assert "direct cause" in output
    assert "Traceback (most recent call last):" in output
    assert 'raise OSError(5, "Access is denied")' in output
    assert "[Errno 5] Access is denied" in output
    assert not (tmp_path / "connections").exists()


@pytest.mark.parametrize("windows", [[], [42, 43]])
def test_connect_rejects_missing_or_ambiguous_window(tmp_path: Path, windows: list[int]) -> None:
    service = ApplicationService(tmp_path, window_platform=FakeWindowPlatform(windows))
    with pytest.raises(WindowError, match="Expected one"):
        service.connect()
    assert not (tmp_path / "connections").exists()


@pytest.mark.parametrize("invalid", ["visible", "width", "foreground"])
def test_connect_rejects_invalid_window_before_capture(tmp_path: Path, invalid: str) -> None:
    platform = FakeWindowPlatform()
    if invalid == "visible":
        platform.visible = False
    elif invalid == "width":
        platform.width = 0
    else:
        platform.focus = lambda hwnd: None
    with pytest.raises(WindowError):
        ApplicationService(tmp_path, window_platform=platform).connect()
    assert platform.captures == 0
    assert not (tmp_path / "connections").exists()


def test_focus_loss_discards_old_image_until_fresh_capture(tmp_path: Path) -> None:
    platform = FakeWindowPlatform()
    events: list[str] = []
    session = FocusedAutomationSession(platform, lambda event, fields: events.append(event))
    assert session.capture()["observation"] == 1
    platform.foreground = False
    with pytest.raises(WindowError, match="not foreground"):
        session.save(tmp_path / "stale.png")
    assert session.image is None
    assert not (tmp_path / "stale.png").exists()
    platform.foreground = True
    with pytest.raises(WindowError, match="No current screenshot"):
        session.save(tmp_path / "stale.png")
    assert session.capture()["observation"] == 2
    session.save(tmp_path / "fresh.png")
    assert png_image(tmp_path / "fresh.png") == ((2, 2), bytes([0, 3, 2, 2, 3, 2, 2]) * 2)
    assert "target_window_invalid" in events


def test_client_resize_discards_old_image(tmp_path: Path) -> None:
    platform = FakeWindowPlatform()
    session = FocusedAutomationSession(platform, lambda event, fields: None)
    session.capture()
    platform.width = 3
    with pytest.raises(WindowError, match="client area changed"):
        session.save(tmp_path / "stale.png")
    assert session.image is None
    assert not (tmp_path / "stale.png").exists()


def test_run_capture_uses_service_trace_and_explicit_evidence(tmp_path: Path) -> None:
    manager = ManifestManager(tmp_path)
    published = manager.publish(FIXTURE / "manifest.json")
    assert published.ok, published.errors
    assert manager.set_default(published.loaded.manifest_id).ok
    platform = FakeWindowPlatform()
    service = ApplicationService(tmp_path, manifest_manager=manager, window_platform=platform)

    run_id = service.start("steps.capture_screen", {"save": True})
    state = service.wait_for(lambda current: current["run_id"] == run_id and current["phase"] == "finished")
    assert state["result"]["status"] == "success"
    output = state["result"]["output"]
    assert output["observation"] == 1
    assert output["evidence_id"] == f"{run_id}/1"
    assert Path(output["evidence_path"]).suffix == ".avif"
    from PIL import Image
    with Image.open(output["evidence_path"]) as image:
        assert image.format == "AVIF" and image.size == (1280, 720)
    events = [item["event"] for item in state["trace"]]
    assert events.index("target_window_resized") < events.index("target_window_connected")
    assert events.index("target_window_connected") < events.index("screenshot_refreshed")
    assert events.index("screenshot_refreshed") < events.index("screenshot_saved")
    assert "trusted_action_returned" in events
    saved_trace = [json.loads(line) for line in (tmp_path / "traces" / f"{run_id}.jsonl").read_text(encoding="utf-8").splitlines()]
    assert saved_trace == state["trace"]

    next_run = service.start("steps.capture_screen", {})
    next_state = service.wait_for(lambda current: current["run_id"] == next_run and current["phase"] == "finished")
    assert next_state["result"]["status"] == "success"
    assert "evidence_path" not in next_state["result"]["output"]
    assert not (tmp_path / "evidence" / str(next_run)).exists()


def test_run_does_not_capture_when_client_resize_fails(tmp_path, monkeypatch):
    manager = ManifestManager(tmp_path)
    published = manager.publish(FIXTURE / "manifest.json")
    assert published.ok, published.errors
    platform = FakeWindowPlatform()
    platform.width = platform.height = 0
    monkeypatch.setattr(platform, "resize_client", lambda *_: None)
    focus = platform.focus

    def restore(hwnd, **kwargs):
        focus(hwnd, **kwargs)
        platform.width = platform.height = 2

    monkeypatch.setattr(platform, "focus", restore)
    service = ApplicationService(tmp_path, manifest_manager=manager, window_platform=platform)
    run_id = service.start("steps.capture_screen", {}, manifest_id=published.loaded.manifest_id)
    state = service.wait_for(lambda current: current["run_id"] == run_id and current["phase"] == "finished")
    assert state["result"]["failure_code"] == "execution_failed"
    assert "1280" in state["result"]["failure_message"]
    assert platform.focus_calls == 1 and platform.captures == 0


def test_focus_loss_during_run_capture_retries_before_saving(tmp_path: Path, monkeypatch) -> None:
    manager = ManifestManager(tmp_path)
    published = manager.publish(FIXTURE / "manifest.json")
    assert published.ok, published.errors
    platform = FakeWindowPlatform()
    from lalc.control import InputSession
    monkeypatch.setattr(InputSession, "ACTIVITY_SECONDS", 0)
    platform.blur_during_capture = True
    service = ApplicationService(tmp_path, manifest_manager=manager, window_platform=platform)
    run_id = service.start("steps.capture_screen", {"save": True}, manifest_id=published.loaded.manifest_id)
    state = service.wait_for(lambda current: current["run_id"] == run_id and current["phase"] == "finished")
    assert state["result"]["status"] == "success"
    assert platform.captures == 2
    assert platform.focus_calls == 2
    assert not any(item["event"] == "paused_by_user" for item in state["trace"])
    assert (tmp_path / "evidence" / str(run_id)).exists()


@pytest.mark.parametrize("completion_error", [False, True])
def test_cancelled_run_does_not_cancel_later_developer_observation(tmp_path, monkeypatch, completion_error):
    """取消持续到收尾完成；后续人工取图与调整不继承旧取消状态。"""
    import threading

    from lalc.application import StartError
    from lalc.developer import DeveloperHost

    def platform_factory(*, checkpoint=None):
        platform = FakeWindowPlatform()
        focus = platform.focus

        def checked_focus(hwnd, **kwargs):
            if checkpoint is not None:
                checkpoint()
            focus(hwnd, **kwargs)

        def resize(hwnd, width, height):
            if checkpoint is not None:
                checkpoint()
            platform.width, platform.height = width, height
            return {"width": width, "height": height}

        platform.focus = checked_focus
        platform.resize_client = resize
        return platform

    monkeypatch.setattr(application, "WindowsWindowPlatform", platform_factory)
    manager = ManifestManager(tmp_path)
    published = manager.publish(FIXTURE / "manifest.json")
    assert published.ok, published.errors
    service = ApplicationService(tmp_path, manifest_manager=manager)
    host = DeveloperHost(service, tmp_path / "candidate")
    entered, release = threading.Event(), threading.Event()
    start_session = service._start_session

    def wait_before_start():
        entered.set()
        assert release.wait(5)
        start_session()

    monkeypatch.setattr(service, "_start_session", wait_before_start)
    if completion_error:
        def fail_completion(result):
            raise OSError("completion failed")
        monkeypatch.setattr(service, "_complete", fail_completion)

    try:
        service.start("steps.capture_screen", {}, manifest_id=published.loaded.manifest_id)
        assert entered.wait(5)
        service.stop()
        with pytest.raises(UserInterruption):
            service._window_platform().focus(42)
        with pytest.raises(StartError, match="当前活动尚未结束"):
            host.capture()
    finally:
        release.set()
        service.shutdown()

    result = service.state["result"]
    if completion_error:
        assert result["fatal"]
        result = result["previous_result"]
    assert result["failure_code"] == "user_cancelled"
    assert service.state["phase"] == "finished"
    trace = service.state["trace"]
    assert host.capture()[1] == (2, 2)
    preview = host.preview
    assert host.capture(update_preview=False)[1] == (2, 2)
    assert host.preview is preview
    assert service.connect()["image"]["width"] == 2
    assert host.resize_window(1280, 720) == {"width": 1280, "height": 720}
    assert service.state["trace"] == trace


@pytest.mark.parametrize("returned", [0, 1])
def test_focus_stops_after_ten_requests_even_if_api_reports_success(monkeypatch, returned):
    """实际前台未改变时严格限制十次，每次间隔及最后等待均为一秒。"""
    now, requests = [0.0], []
    platform = WindowsWindowPlatform.__new__(WindowsWindowPlatform)
    platform.checkpoint = None
    platform.user32 = SimpleNamespace(
        GetForegroundWindow=lambda: 10,
        IsWindow=lambda hwnd: True,
        IsIconic=lambda hwnd: False,
        SetForegroundWindow=lambda hwnd: requests.append(now[0]) or returned,
    )
    monkeypatch.setattr(focused.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(focused.time, "sleep", lambda seconds: now.__setitem__(0, round(now[0] + seconds, 6)))
    with pytest.raises(WindowError, match="after 10 attempts") as captured:
        platform.focus(42)
    assert requests == list(range(10))
    assert now[0] == 10
    assert "target_hwnd=42, foreground_hwnd=10" in str(captured.value)
    assert f"last_set_foreground_result={bool(returned)}" in str(captured.value)


@pytest.mark.parametrize("success_attempt", [2, 10])
def test_focus_succeeds_on_retry_and_restores_minimized_window(monkeypatch, success_attempt):
    """重试恢复最小化窗口，最后一次异步激活也可成功且不再发送请求。"""
    now, foreground, minimized, requests, restores = [0.0], [10], [True], [], []
    platform = WindowsWindowPlatform.__new__(WindowsWindowPlatform)
    platform.checkpoint = None
    def restore(hwnd, command):
        restores.append((hwnd, command))
        minimized[0] = False
    def sleep(seconds):
        now[0] = round(now[0] + seconds, 6)
        if len(requests) == success_attempt:
            foreground[0] = 42
    platform.user32 = SimpleNamespace(
        GetForegroundWindow=lambda: foreground[0],
        IsWindow=lambda hwnd: True,
        IsIconic=lambda hwnd: minimized[0],
        ShowWindow=restore,
        SetForegroundWindow=lambda hwnd: requests.append(now[0]) or 0,
    )
    monkeypatch.setattr(focused.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(focused.time, "sleep", sleep)
    platform.focus(42)
    assert len(requests) == success_attempt and foreground[0] == 42
    assert restores == [(42, 9)]


@pytest.mark.parametrize("minimized", [False, True])
def test_managed_focus_restores_or_retries_attached_focus_a_second_apart(monkeypatch, minimized):
    """异步恢复最小化窗口，或在直接请求后补试两次，并核验真实前台。"""
    now = [0.0]
    state = {"foreground": 42 if minimized else 10, "minimized": minimized}
    requests, shows, reports, retries = [], [], [], []
    platform = WindowsWindowPlatform.__new__(WindowsWindowPlatform)
    platform.checkpoint = None

    def sleep(seconds):
        now[0] = round(now[0] + seconds, 6)
        if shows or len(retries) == 2:
            state.update(foreground=42, minimized=False)

    platform.user32 = SimpleNamespace(
        GetForegroundWindow=lambda: state["foreground"],
        IsWindow=lambda hwnd: True,
        IsIconic=lambda hwnd: state["minimized"],
        ShowWindowAsync=lambda hwnd, command: shows.append((hwnd, command, now[0])),
        SetForegroundWindow=lambda hwnd: requests.append(hwnd) or False,
    )
    monkeypatch.setattr(focused.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(focused.time, "sleep", sleep)
    platform.focus(42, max_attempts=None, on_first_attempt=lambda *fields: reports.append(fields),
                   fallback=lambda hwnd: retries.append((hwnd, now[0])) or False)
    assert shows == ([(42, 9, 0)] if minimized else [])
    assert requests == [42]
    assert retries == ([] if minimized else [(10, 1), (10, 2)])
    assert reports == [(42 if minimized else 10, False)]
    assert state == {"foreground": 42, "minimized": False}


@pytest.mark.parametrize("pid", [7, 8])
def test_focus_worker_rechecks_game_pid_and_releases_both_queues(pid):
    """前台线程单独置前失败后，只连接原进程的游戏线程，按相反顺序释放。"""
    platform = WindowsWindowPlatform.__new__(WindowsWindowPlatform)
    platform.window_info = lambda hwnd: {"valid": True, "process_id": 7}
    platform.kernel32 = SimpleNamespace(GetCurrentThreadId=lambda: 5)
    calls = []
    results = iter([False, True])

    def thread_id(hwnd, output):
        if hwnd == 99:
            return 8
        output._obj.value = pid
        return 9

    platform.user32 = SimpleNamespace(
        GetForegroundWindow=lambda: 99,
        GetWindowThreadProcessId=thread_id,
        PeekMessageW=lambda *args: None,
        AttachThreadInput=lambda *args: calls.append(args) or True,
        BringWindowToTop=lambda hwnd: None,
        SetForegroundWindow=lambda hwnd: next(results),
    )
    assert platform.request_attached_focus(42, 7, 99) == (pid == 7)
    extra = [(5, 9, True), (5, 9, False)] if pid == 7 else []
    assert calls == [(8, 5, True), *extra, (8, 5, False)]


def test_attached_focus_releases_the_input_queue_on_native_error():
    """原生置前出错也会释放已连接的输入队列。"""
    platform = WindowsWindowPlatform.__new__(WindowsWindowPlatform)
    platform.window_info = lambda hwnd: {"valid": True, "process_id": 7}
    platform.kernel32 = SimpleNamespace(GetCurrentThreadId=lambda: 5)
    calls = []

    def fail(hwnd):
        raise OSError("focus failed")

    platform.user32 = SimpleNamespace(
        GetForegroundWindow=lambda: 99,
        GetWindowThreadProcessId=lambda hwnd, pid: 8,
        PeekMessageW=lambda *args: None,
        AttachThreadInput=lambda *args: calls.append(args) or True,
        BringWindowToTop=lambda hwnd: calls.append(hwnd),
        SetForegroundWindow=fail,
    )
    assert not platform.request_attached_focus(42, 6, 99)
    assert not platform.request_attached_focus(42, 7, 98)
    assert not calls
    with pytest.raises(OSError, match="focus failed"):
        platform.request_attached_focus(42, 7, 99)
    assert calls == [(8, 5, True), 42, (8, 5, False)]


@pytest.mark.parametrize("interrupt_at", [0.1, 3.0])
def test_hung_attached_focus_worker_is_reaped_on_activity_or_timeout(monkeypatch, interrupt_at):
    """键鼠重新活动或子进程超时都会清理卡住的置前尝试。"""
    now = [0.0]
    calls = []
    with monkeypatch.context() as patch:
        patch.setattr(focused.time, "monotonic", lambda: now[0])
        patch.setattr(focused.time, "sleep", lambda seconds: now.__setitem__(0, round(now[0] + seconds, 6)))
        patch.setattr(focused.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
        worker = SimpleNamespace(poll=lambda: None, kill=lambda: calls.append("kill"),
                                 wait=lambda *, timeout: calls.append("wait"))
        patch.setattr(focused.subprocess, "Popen", lambda *args, **kwargs: worker)
        assert not WindowsWindowPlatform.try_attached_focus(42, 7, 99, lambda: now[0] < interrupt_at)
    assert now[0] == min(interrupt_at, 2.0)
    assert calls == ["kill", "wait"]


@pytest.mark.parametrize("interrupt", ["cancel", "disappeared"])
def test_focus_checks_interruptions_before_sending_another_request(monkeypatch, interrupt):
    """显式检查点中断及窗口消失均先于下一次置前，不误报重试耗尽。"""
    now, requests = [0.0], []
    platform = WindowsWindowPlatform.__new__(WindowsWindowPlatform)
    platform.checkpoint = None
    platform.user32 = SimpleNamespace(
        GetForegroundWindow=lambda: 10,
        IsWindow=lambda hwnd: now[0] < 1,
        IsIconic=lambda hwnd: False,
        SetForegroundWindow=lambda hwnd: requests.append(now[0]) or 0,
    )
    def checkpoint():
        if interrupt == "cancel" and now[0] >= 1:
            raise UserInterruption()
    monkeypatch.setattr(focused.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(focused.time, "sleep", lambda seconds: now.__setitem__(0, round(now[0] + seconds, 6)))
    with pytest.raises(UserInterruption if interrupt == "cancel" else WindowError):
        platform.focus(42, checkpoint=checkpoint)
    assert requests == [0.0]


def test_avif_preserves_bgra_color_and_ignores_padding(tmp_path):
    """AVIF 直接消费窗口 BGRX 字节，零填充通道不能导致黑图或红蓝颠倒。"""
    from PIL import Image

    platform = FakeWindowPlatform()
    platform.width = platform.height = 32
    session = FocusedAutomationSession(platform, lambda *_: None)
    session.capture(auto_park_cursor=False)
    session.image = bytes([12, 80, 225, 0]) * 1024
    path = tmp_path / "frame.avif"
    session.save(path)
    with Image.open(path) as image:
        assert image.size == (32, 32)
        assert image.convert("RGB").getpixel((16, 16)) == pytest.approx((225, 80, 12), abs=5)


def test_capture_stays_in_memory_when_run_logs_are_off(tmp_path):
    from lalc.application_settings import save_application_setting
    manager = ManifestManager(tmp_path)
    published = manager.publish(FIXTURE / "manifest.json")
    assert manager.set_default(published.loaded.manifest_id).ok
    save_application_setting(tmp_path, "save_run_logs", False)
    service = ApplicationService(tmp_path, manifest_manager=manager, window_platform=FakeWindowPlatform())
    run_id = service.start("steps.capture_screen", {"save": True})
    state = service.wait_for(lambda s: s["run_id"] == run_id and s["phase"] == "finished")
    assert state["result"]["status"] == "success"
    output = state["result"]["output"]
    assert output["observation"] == 1 and "evidence_id" not in output and "evidence_path" not in output
    assert not (tmp_path / "evidence").exists()
