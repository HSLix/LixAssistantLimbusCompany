"""覆盖网络优选扩展页授权、助手结果、取消及正式 DEBUG 日志。

项目根目录运行：QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/test_limbus_network.py
"""

import io
import hashlib
import json
from pathlib import Path
import shutil
import zipfile
from types import SimpleNamespace

import pytest

from lalc import step
from lalc import limbus_network as network
from lalc.run_logs import is_live_log, log_text
from lalc.runtime import RunGate, UserInterruption
from lalc.user_pages import PageAvailability, UserSettings, discover_pages
from test_input_control import finished, service_for


PAGE_SOURCE = Path(__file__).resolve().parents[1] / "babel_resources/page/page.py"
PARTIAL = {
    "status": "partially_applied",
    "reason": None,
    "targets": {
        "download_cdn": {"status": "updated"},
        "game_api": {"status": "unchanged"},
        "notice_api": {"status": "preserved", "reason": "no_usable_address"},
    },
}


def install_page(root):
    directory = root / "pages" / Path(network.PAGE_FILENAME).stem
    directory.mkdir(parents=True)
    shutil.copyfile(PAGE_SOURCE, directory / "page.py")


@pytest.mark.parametrize("case", ["missing", "disabled", "off", "invalid"])
def test_denied_action_does_not_launch(tmp_path, monkeypatch, case):
    if case != "missing":
        install_page(tmp_path)
    if case == "disabled":
        PageAvailability(tmp_path).set_enabled(network.PAGE_FILENAME, False)
    else:
        UserSettings(tmp_path).save("pages", network.PAGE_ID, {"enabled": {"missing": True, "off": False, "invalid": 1}[case]})
    monkeypatch.setattr(network, "subprocess", SimpleNamespace(
        Popen=lambda *args, **kwargs: pytest.fail("unauthorized launch")))
    assert network.optimize_limbus_network(tmp_path, RunGate())["status"] == "no_permission"


def test_installed_page_is_help_only_and_preserves_settings(tmp_path):
    from PySide6.QtWidgets import QApplication
    from qfluentwidgets import CheckBox

    app = QApplication.instance() or QApplication([])
    install_page(tmp_path)
    [page], errors = discover_pages(tmp_path / "pages", UserSettings(tmp_path))
    assert not errors and [(t["id"], t["show_task_count"]) for t in page.tasks] == [(network.TASK_ID, False)]
    assert not page.widget.findChildren(CheckBox)
    assert network._enabled(tmp_path)
    store = page.context.store
    store.save("pages", network.PAGE_ID, {"enabled": False})
    assert page.widget.submit() == {"enabled": False}
    assert not network._enabled(tmp_path)
    store.save_task(network.TASK_ID, True, 1)
    assert network._enabled(tmp_path)
    page.widget.close()
    app.processEvents()


@pytest.mark.parametrize("cancel", [False, True])
def test_windows_helper_uses_fixed_path_and_cooperative_cancellation(tmp_path, monkeypatch, cancel):
    install_page(tmp_path)
    app = tmp_path / "application"
    helper = app / network.HELPER_DIRECTORY / network.HELPER_EXE
    helper.parent.mkdir(parents=True)
    helper.touch()
    monkeypatch.setattr(network, "sys", SimpleNamespace(platform="win32", executable=app / "LALC.exe", frozen=True))
    gate = RunGate()

    class Process:
        """替身检查进程参数和取消管道，不改系统文件。"""

        def __init__(self, command, *, cwd, stdout, **_kwargs):
            assert command[:2] == [str(helper), "--optimize"]
            assert Path(command[2]).parent == tmp_path / "work" and cwd == helper.parent
            self.stdin = io.BytesIO()
            if not cancel:
                stdout.write(json.dumps(PARTIAL).encode())
            else:
                gate.stop()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            assert self.stdin.closed

        def poll(self):
            return None if cancel else 0

        def wait(self):
            assert self.stdin.closed
            return 3 if cancel else 0

    monkeypatch.setattr(network, "subprocess", SimpleNamespace(Popen=Process, PIPE=-1))
    if cancel:
        with pytest.raises(UserInterruption):
            network.optimize_limbus_network(tmp_path, gate)
    else:
        assert network.optimize_limbus_network(tmp_path, gate) == PARTIAL
    assert not list((tmp_path / "work").iterdir())


def test_source_run_replaces_helper_and_preserves_it_on_invalid_archive(tmp_path, monkeypatch):
    install_page(tmp_path)
    archive = tmp_path / "helper.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        for name in (network.HELPER_EXE, "CFST/cfst.exe", "CFST/ip.txt", "licenses/UPSTREAM.txt"):
            bundle.writestr(name, b"test")
    monkeypatch.setattr(network, "BABEL_ARCHIVE", archive)
    monkeypatch.setattr(network, "BABEL_SHA256", hashlib.sha256(archive.read_bytes()).hexdigest())
    monkeypatch.setattr(network, "SOURCE_WORK", tmp_path / "source-work")
    monkeypatch.setattr(network, "sys", SimpleNamespace(platform="win32", executable="python.exe"))

    class Process:
        def __init__(self, command, *, cwd, stdout, **kwargs):
            assert Path(command[0]).is_file() and Path(command[0]).parent == cwd
            assert (cwd / "CFST/cfst.exe").is_file()
            self.stdin = io.BytesIO()
            stdout.write(json.dumps(PARTIAL).encode())
        def __enter__(self): return self
        def __exit__(self, *args): assert self.stdin.closed
        def poll(self): return 0
        def wait(self): return 0

    monkeypatch.setattr(network, "subprocess", SimpleNamespace(Popen=Process, PIPE=-1))
    assert network.optimize_limbus_network(tmp_path, RunGate()) == PARTIAL
    helper = network.SOURCE_WORK / network.HELPER_DIRECTORY / network.HELPER_EXE
    assert helper.read_bytes() == b"test"
    helper.write_bytes(b"changed")
    assert network.optimize_limbus_network(tmp_path, RunGate()) == PARTIAL
    assert helper.read_bytes() == b"test"
    assert not list((tmp_path / "work").iterdir())
    archive.write_bytes(b"tampered")
    assert network.optimize_limbus_network(tmp_path, RunGate())["reason"] == "helper_unavailable"
    assert helper.read_bytes() == b"test"
    assert not list((tmp_path / "work").iterdir())


def test_helper_progress_is_reported_at_start_and_every_thirty_seconds(tmp_path, monkeypatch):
    install_page(tmp_path)
    app = tmp_path / "application"
    helper = app / network.HELPER_DIRECTORY / network.HELPER_EXE
    helper.parent.mkdir(parents=True)
    helper.touch()
    monkeypatch.setattr(network, "sys", SimpleNamespace(platform="win32", executable=app / "LALC.exe", frozen=True))
    times = iter((0, 31, 61, 62))
    monkeypatch.setattr(network, "time", SimpleNamespace(monotonic=lambda: next(times), sleep=lambda _: None))
    logs = []

    class Process:
        def __init__(self, command, *, stdout, stderr, **kwargs):
            self.stdin = io.BytesIO()
            self.polls = iter((None, None, 0))
            stdout.write(json.dumps(PARTIAL).encode())
            stderr.write(b'LALC_EVENT {"type":"progress","message":"latency 200/500"}\n')
            stderr.write(b'LALC_EVENT {"type":"debug","message":"DNS details"}\n')
            stderr.write(b'LALC_EVENT {"type":"warning","message":"service unavailable"}\n')
            stderr.write('LALC_EVENT {"type":"download_summary","message":"更新 2 个、保留 1 个"}\n'.encode())
            stderr.flush()

        def __enter__(self): return self
        def __exit__(self, *args): pass
        def poll(self): return next(self.polls)
        def wait(self): return 0

    monkeypatch.setattr(network, "subprocess", SimpleNamespace(Popen=Process, PIPE=-1))
    result = network.optimize_limbus_network(tmp_path, RunGate(), log=lambda text, level: logs.append((level, text)))
    assert result == PARTIAL
    info = [message for level, message in logs if level == "info"]
    assert len(info) == 3
    assert "候选搜索限时 60 秒" in info[0]
    assert "latency 200/500" in info[1] and "31 秒" in info[1]
    assert "latency 200/500" in info[2] and "61 秒" in info[2]
    assert any(level == "debug" and "DNS details" in message for level, message in logs)
    assert any(level == "warning" and "service unavailable" in message for level, message in logs)
    assert any("下载节点更新 2 个、保留 1 个" in message for _, message in logs)
    assert any(level == "warning" and "保留原设置" in message for level, message in logs)


@pytest.mark.parametrize("download_reason", ["no_better_address", "current_usable"])
def test_unchanged_result_distinguishes_no_improvement_from_failure(download_reason):
    result = {"status": "unchanged", "reason": None, "targets": {
        "download_cdn": {"status": "preserved", "reason": download_reason},
        "game_api": {"status": "preserved", "reason": "no_usable_address"},
        "notice_api": {"status": "preserved", "reason": "no_usable_address"},
    }}
    assert network._helper_result(json.dumps(result)) == result


@pytest.mark.parametrize("supports_network", [False, True])
def test_registered_action_requires_plan_support_and_records_debug_result(tmp_path, monkeypatch, supports_network):
    service, _ = service_for(tmp_path)
    if supports_network:
        candidate = tmp_path / "candidate" / "manifest.json"
        config = json.loads(candidate.read_text(encoding="utf-8"))
        plan = candidate.parent / config["components"]["plans.default"]["source_path"]
        with plan.open("a", encoding="utf-8") as stream:
            stream.write(f"\nSUPPORTED_TASK_IDS = [{network.TASK_ID!r}]\n")
        published = service.manifest_manager.publish(candidate)
        assert published.ok, published.errors
        assert service.manifest_manager.set_default(published.loaded.manifest_id).ok
    def optimize(root, gate, *, log):
        log("开始查找节点")
        log("候选测试详情", level="debug")
        log("测速服务不可用", level="warning")
        return PARTIAL

    monkeypatch.setattr(network, "optimize_limbus_network", optimize)

    @step
    def execute(ctx) -> None:
        ctx.action("control.optimize_limbus_network")

    monkeypatch.setattr(service.manifest_manager.default.components["steps.control"].module, "execute", execute)
    service.start("steps.control", {}, use_saved_config=False, task_repetitions={network.TASK_ID: 1})
    state = finished(service)
    event = next(row for row in state["trace"] if row["event"] == "trusted_action_returned"
                 and row["logical_name"] == "control.optimize_limbus_network")
    assert event["level"] == "debug"
    logs = [row for row in state["trace"] if row["event"] == "component_log"
            and row["call_id"] == event["call_id"]]
    if supports_network:
        assert event["return_value"] == PARTIAL
        assert "partially_applied" in log_text(event)
        assert [row["level"] for row in logs] == ["info", "debug", "warning"]
        assert all(row["role"] == "trusted_action" and row["logical_name"] == event["logical_name"]
                   and row["sequence"] < event["sequence"] for row in logs)
        assert [row["message"] for row in logs if is_live_log(row)] == ["开始查找节点", "测速服务不可用"]
    else:
        assert event["return_value"]["status"] == "no_permission"
        assert not logs
    with pytest.raises(ValueError, match="Inconsistent"):
        network._helper_result(json.dumps({**PARTIAL, "status": "applied"}))
