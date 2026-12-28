"""运行环境字段与分享脱敏。运行 uv run --frozen pytest -q tests/test_run_environment.py。"""
import io
import json

from lalc.run_environment import collect
from lalc.run_log_sharing import _copy_trace_range


def test_environment_only_collects_known_options():
    result = collect({"user_enabled": True, "user_provider": "deepseek", "key": "private", "url": "private"})
    assert result["provider"] == "deepseek" and "private" not in json.dumps(result)
    assert result["bits"] in {32, 64}


def test_environment_removed_from_export_without_changing_offsets():
    first = json.dumps({"event": "run_started", "environment": {"cpu": "private"}, "inputs": {"value": 3}}).encode() + b"\n"
    raw = first + b'{"event":"run_finished"}\n'
    target = io.BytesIO()
    _copy_trace_range(io.BytesIO(raw), target, 0, len(raw))
    assert b"private" not in target.getvalue()
    assert len(target.getvalue()) == len(raw)
    assert json.loads(target.getvalue()[:len(first)])["inputs"] == {"value": 3}

def test_game_identity_omits_paths_and_errors(tmp_path, monkeypatch):
    from lalc import game_version
    from lalc.run_environment import game_identity
    monkeypatch.setattr(game_version, "observe_game_version", lambda root, remember: {
        "game_version": "1.2.3", "steam_build_id": "123", "errors": [str(root)], "saved": remember})
    assert game_identity(tmp_path) == {"game_version": "1.2.3", "steam_build_id": "123"}


def test_window_checks_do_not_disclose_process_or_title():
    from lalc.focused import FocusedAutomationSession
    from test_focused_observation import FakeWindowPlatform
    platform = FakeWindowPlatform()
    original = platform.window_info
    platform.window_info = lambda hwnd: {**original(hwnd), "process_path": "private-path", "title": "private-title"}
    events = []
    session = FocusedAutomationSession(platform, lambda event, data: events.append(data))
    assert session.connect()["process_path"] == "private-path"
    session.check()
    assert len(events) == 2 and all(item["width"] == 2 for item in events)
    assert "private" not in json.dumps(events)
