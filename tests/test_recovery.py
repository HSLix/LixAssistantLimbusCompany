"""覆盖 Step 恢复、异常终止和完整 Working Manifest 切换。

在项目根目录运行：
UV_CACHE_DIR=.generated/uv-cache uv run --frozen pytest -q tests/test_recovery.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

import lalc.application as application_module
from lalc.application import ApplicationService
from lalc.manifest import ManifestManager
from lalc.runtime import RunGate, WorkflowExecutor


TASK = '''"""Recovery task."""
from lalc import task_workflow

@task_workflow
def execute(ctx, *, value: int) -> list[str]:
    first = ctx.call("steps.break", value=value)
    second = ctx.call("flows.next", value=value)
    return ["task-old", first, second]

'''
SUB = '''"""Recovery subworkflow."""
from lalc import sub_workflow

@sub_workflow
def execute(ctx, *, value: int) -> str:
    return "sub-old"
'''
STEP = '''"""Interrupting Step {nonce}."""
from lalc import ExecutionFailure, step
calls = 0

@step
def execute(ctx, *, value: int) -> str:
    global calls
    calls += 1
    if calls == 1:
        raise ExecutionFailure("state unknown")
    return f"step-old:{value}"
'''
NEW_STEP = '''"""Replacement Step."""
from lalc import step

@step
def execute(ctx, *, value: int) -> str:
    return f"step-new:{value}"
'''
CHECKED_STEP = NEW_STEP.replace("from lalc import step", "from lalc import ExecutionFailure, step").replace(
    '    return f"step-new:{value}"',
    '    if not ctx.condition("steps.break"):\n        raise ExecutionFailure("state unknown")\n'
    '    return f"step-new:{{value}}"',
) + '\ndef condition(ctx) -> bool:\n    {body}\n'
FAIL_STEP = '''"""Still interrupting Step."""
from lalc import ExecutionFailure, step

@step
def execute(ctx, *, value: int) -> str:
    raise ExecutionFailure("still broken")
'''
LATER_FAIL_STEP = '''"""Step that fails at its next new call."""
from lalc import ExecutionFailure, step
calls = 0

@step
def execute(ctx, *, value: int) -> str:
    global calls
    calls += 1
    if calls == 2:
        raise ExecutionFailure("later failure")
    return f"step-new:{value}"
'''


def _publish(
    root: Path, manager: ManifestManager, *, step_source: str,
    task_source: str = TASK, sub_source: str = SUB,
    rules: dict[str, str] | None = None,
) -> str:
    folder = root / f"candidate-{len(list(root.glob('candidate-*')))}"
    folder.mkdir()
    sources = {"task.py": task_source, "sub.py": sub_source, "step.py": step_source}
    sources.update({f"{name}.py": source for name, source in (rules or {}).items()})
    for name, source in sources.items():
        (folder / name).write_text(source, encoding="utf-8")
    manifest = {
        "schema_version": 2,
        "components": {
            "tasks.run": {"source_path": "task.py"},
            "flows.next": {"source_path": "sub.py"},
            "steps.break": {"source_path": "step.py"},
        },
        "recovery_rules": {
            name: {"source_path": f"{name}.py"} for name in (rules or {})
        },
    }
    path = folder / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    from runtime_support import add_plan
    add_plan(path, '    ctx.call("tasks.run", value=1)\n')
    with (folder / "plan.py").open("a", encoding="utf-8") as plan:
        plan.write('\nSUPPORTED_TASK_IDS = ["sample"]\n')
    result = manager.publish(path)
    assert result.ok, result.errors
    return result.loaded.manifest_id


def _rule(detect: str, recover: str = "return None") -> str:
    return f'''"""Recovery rule."""
def detect(ctx) -> bool:
    {detect}

def recover(ctx) -> None:
    {recover}
'''


def test_shared_ocr_is_isolated_and_expires_after_each_detection_round(tmp_path: Path) -> None:
    """旧签名可混用，规则修改副本不影响其他规则，恢复和下一轮重新取帧。"""
    manager = ManifestManager(tmp_path)
    rules = {
        "a": _rule('global_ocr["items"].clear()\n    return False').replace("detect(ctx)", "detect(ctx, global_ocr=None)"),
        "b": _rule("return False"),
        "c": _rule(
            'return bool(global_ocr["items"])',
            'ctx.action("observe.capture_screen")\n    ctx.action("observe.ocr")',
        ).replace("detect(ctx)", "detect(ctx, *, global_ocr: dict | None = None)"),
    }
    manifest_id = _publish(tmp_path, manager, step_source=FAIL_STEP, rules=rules)
    frames = iter([["first"], ["after"], []])
    actions = []

    def emit(event, fields):
        if event == "trusted_action_started":
            actions.append(fields["logical_name"])

    executor = WorkflowExecutor(
        manager.load(manifest_id).loaded, RunGate(), emit, manifest_manager=manager,
        capture_screen=lambda *args, **kwargs: {"width": 1280, "height": 720},
        ocr=lambda **kwargs: {"items": [{"text": text} for text in next(frames)]},
    )
    assert executor._recover_rules() == (True, None)
    assert actions == ["observe.capture_screen", "observe.ocr"] * 2
    assert executor._recover_rules() == (False, None)
    assert actions == ["observe.capture_screen", "observe.ocr"] * 3


@pytest.fixture(scope="module")
def default_recovery():
    """按快照入口加载实际交付的恢复规则。"""
    root = Path(__file__).parents[1] / "packaging" / "default-resources"
    index = json.loads((root / "snapshot.json").read_bytes())
    manifest_id = next(obj["id"] for obj in index["objects"] if obj["kind"] == "workflow")
    manager = ManifestManager(root / "workflow")
    result = manager.load(manifest_id)
    assert result.ok, result.errors
    return manager, result.loaded


def test_default_recovery_uses_one_full_screen_ocr_even_when_empty(default_recovery) -> None:
    manager, manifest = default_recovery
    calls = []

    def capture(save, **kwargs):
        calls.append("capture")
        return {"width": 1280, "height": 720}

    def recognize(**kwargs):
        calls.append(kwargs["region"])
        return {"region": {"x": 0, "y": 0, "width": 1280, "height": 720}, "items": []}

    executor = WorkflowExecutor(
        manifest, RunGate(), lambda *_: None, manifest_manager=manager,
        capture_screen=capture, ocr=recognize, match_asset=lambda *args, **kwargs: [],
    )
    assert executor._recover_rules() == (False, None)
    assert calls == ["capture", None]
    assert all(count == 1 for count, _ in executor.component_timings.values())
    assert len(executor.component_timings) == len(manifest.recovery_rules) - 1


def test_default_detect_fallback_and_title_exclusion(default_recovery) -> None:
    """在两倍分辨率下，服务器错误弹窗应排除被它遮挡的标题界面。"""
    _, manifest = default_recovery
    result = {
        "region": {"x": 0, "y": 0, "width": 2560, "height": 1440},
        "items": [{"text": "服务器发生错误", "centerxy": [1280, 680]},
                  {"text": "Clear all caches", "centerxy": [500, 1300]}],
    }
    ctx = Mock()
    ctx.match.return_value = None
    ctx.match_all.return_value = []
    ctx.action.side_effect = lambda name, **kwargs: result if name == "observe.ocr" else []
    for name, rule in manifest.recovery_rules.items():
        if rule.game_window_recovery:
            continue
        expected = name == "recovery.popup_server_error"
        ctx.action.reset_mock()
        assert rule.module.detect(ctx, global_ocr=result) is expected
        ctx.action.assert_not_called()
        assert rule.module.detect(ctx) is expected
        assert [call.args[0] for call in ctx.action.call_args_list] == ["observe.capture_screen", "observe.ocr"]


@pytest.mark.parametrize("name,frames", [
    ("popup_server_error", [[("Connecting", 2230, 100)], [("Connecting", 300, 500)]]),
    ("title_to_main", [[("Connecting", 2230, 100)]]),
    ("popup_unstable_network", [[("网络连接不稳定", 1280, 680)],
                                [("清除所有缓存", 1400, 600)], [("清除所有缓存", 500, 1300)]]),
])
def test_default_recover_filters_full_screen_items_once_per_frame(default_recovery, name, frames) -> None:
    """连接提示和标题文字都按放大后的原区域筛选，不额外裁图识别。"""
    _, manifest = default_recovery
    observations = []
    pending = iter(frames)

    def action(action_name, **kwargs):
        if action_name == "observe.capture_screen":
            observations.append("capture")
        if action_name == "observe.ocr":
            observations.append(kwargs.get("region"))
            return {
                "region": {"x": 0, "y": 0, "width": 2560, "height": 1440},
                "items": [{"text": text, "centerxy": [x, y]} for text, x, y in next(pending)],
            }
        return None

    ctx = Mock()
    ctx.match.return_value = None
    ctx.match_all.return_value = []
    ctx.action.side_effect = action
    manifest.recovery_rules[f"recovery.{name}"].module.recover(ctx)
    assert observations == ["capture", None] * len(frames)


@pytest.mark.parametrize("phase", ["detect", "recover", "reinvoke", "choice", "trial", "condition"])
def test_recovery_failures_propagate_original_traceback(tmp_path: Path, phase: str) -> None:
    """恢复各分支的原始错误链须进入公开结果、持久 Trace 与 Plan 条目。"""

    manager = ManifestManager(tmp_path)
    native = 'raise OSError("native failure") from ValueError("root cause")'
    rules = {}
    source = FAIL_STEP.replace('"still broken"', f'"still broken {phase}"')
    if phase == "detect":
        rules = {"blocking": _rule(native)}
    elif phase == "recover":
        rules = {"blocking": _rule("return True", native)}
    elif phase == "reinvoke":
        rules = {"transient": _rule("return True")}
        source = STEP.replace("{nonce}", phase).replace('return f"step-old:{value}"', native)
    base = _publish(tmp_path, manager, step_source=source, rules=rules)
    choice = None
    if phase == "choice":
        def choose(*_):
            raise OSError("native failure") from ValueError("root cause")
        choice = choose
    elif phase in {"trial", "condition"}:
        replacement_source = NEW_STEP.replace('return f"step-new:{value}"', native) if phase == "trial" else (
            CHECKED_STEP.format(body=native)
        )
        replacement = _publish(tmp_path, manager, step_source=replacement_source, rules=rules)
        choices = iter([replacement, None])
        choice = lambda *_: next(choices)
    service = ApplicationService(tmp_path, manifest_manager=manager, recovery_choice=choice)
    state = _finish(service, service.start_plan(use_saved_config=False,  manifest_id=base))
    item = state["result"]["items"][0]
    assert item["failure_code"] == "execution_failed"
    diagnostic = item["traceback"]
    assert "ValueError: root cause" in diagnostic
    assert "OSError: native failure" in diagnostic
    assert "direct cause" in diagnostic
    assert 'raise OSError("native failure")' in diagnostic
    persisted = [json.loads(line) for line in (tmp_path / "traces" / "1.jsonl").read_text(encoding="utf-8").splitlines()]
    assert persisted[-2]["event"] == "run_finished"
    assert persisted[-2]["result"]["items"][0]["traceback"] == diagnostic


def _finish(service: ApplicationService, run_id: int) -> dict[str, Any]:
    return service.wait_for(lambda state: state["run_id"] == run_id and state["phase"] == "finished")


@pytest.mark.parametrize("role", ["step", "sub_workflow", "task_workflow"])
@pytest.mark.parametrize("phase", ["detect", "recover"])
@pytest.mark.parametrize("intent", ["pause", "takeover", "cancel"])
def test_interruption_inside_recovery_ocr_keeps_run_alive(tmp_path, monkeypatch, role, phase, intent):
    """规则 OCR 中的暂停保留调用者和恢复额度，继续时重新检测，取消正常收尾。"""
    from test_input_control import FakeWindow, finished, paused
    from lalc.control import InputSession

    monkeypatch.setattr(InputSession, "ACTIVITY_SECONDS", 0)

    manager = ManifestManager(tmp_path)
    observation = 'ctx.action("observe.capture_screen"); ctx.action("observe.ocr"); '
    rules = {"transient": _rule(
        (observation if phase == "detect" else "") + "return True",
        (observation if phase == "recover" else "") + "return None",
    )}
    source = STEP.replace("{nonce}", tmp_path.name).replace("@step", f"@{role}").replace(
        "ExecutionFailure, step", f"ExecutionFailure, {role}",
    )
    if role == "step":
        task_source, sub_source, step_source = TASK, SUB, source
    elif role == "sub_workflow":
        task_source = TASK.replace('ctx.call("steps.break", value=value)', '"already-done"')
        task_source, sub_source, step_source = task_source, source, NEW_STEP
    else:
        task_source, sub_source, step_source = source, SUB, NEW_STEP
    base = _publish(tmp_path, manager, step_source=step_source,
                    task_source=task_source, sub_source=sub_source, rules=rules)
    window = FakeWindow()
    service = ApplicationService(tmp_path, manifest_manager=manager, window_platform=window)
    ocr_calls = []

    def interrupted_ocr(**kwargs):
        ocr_calls.append(1)
        if len(ocr_calls) == 1:
            if intent == "takeover":
                window.backend.monitor.record("鼠标", False)
            else:
                service.pause()
            service._check_input()
        return {"items": []}

    monkeypatch.setattr(service, "_ocr", interrupted_ocr)
    try:
        service.start_plan(use_saved_config=False, manifest_id=base)
        if intent != "takeover":
            state = paused(service)
            assert state["phase"] == "running"
            assert not state["pause_info"]["restart_step"]
            assert service._active_executor.run_state.recovery_count == 0
            assert not any(e["event"] == "plan_item_finished" for e in state["trace"])
            if intent == "cancel":
                service.stop()
            else:
                service.resume()
        state = finished(service)
        if intent == "takeover":
            assert not any(e["event"] == "paused_by_user" for e in state["trace"])
            assert any(e["event"] == "input_resumed" and e["automatic"] for e in state["trace"])
        assert not state["result"].get("fatal")
        if intent == "cancel":
            assert state["result"]["failure_code"] == "user_cancelled"
            assert len(ocr_calls) == 1
        else:
            assert state["result"]["status"] == "completed"
            assert state["result"]["all_tasks_succeeded"]
            assert len(state["result"]["items"]) == 1
            assert len(ocr_calls) == 2
            detections = [e for e in state["trace"] if e["event"] == "recovery_rule_started"
                          and e["phase"] == "detect"]
            assert len(detections) == 2
            assert sum(e["event"] == "component_started" and e["logical_name"] == "tasks.run"
                       for e in state["trace"]) == (2 if role == "task_workflow" else 1)
    finally:
        service.shutdown()


@pytest.mark.parametrize("exception_name", ["ExecutionFailure", "ValueError", "OSError"])
def test_step_failure_enters_recovery_without_unwinding_callers(tmp_path: Path, exception_name: str) -> None:
    """显式失败与原生异常都在 Step 边界恢复，原 Task 调用只进入一次。"""

    manager = ManifestManager(tmp_path)
    source = STEP.replace("{nonce}", exception_name).replace(
        'raise ExecutionFailure("state unknown")', f'raise {exception_name}("state unknown")',
    )
    manifest_id = _publish(tmp_path, manager, step_source=source, rules={"transient": _rule("return True")})
    service = ApplicationService(tmp_path, manifest_manager=manager)
    state = _finish(service, service.start("tasks.run", {"value": 3}, manifest_id=manifest_id))
    assert state["result"]["output"] == ["task-old", "step-old:3", "sub-old"]
    started = [event for event in state["trace"] if event["event"] == "component_started"]
    assert sum(event["role"] == "task_workflow" for event in started) == 1
    assert sum(event["logical_name"] == "steps.break" for event in started) == 2
    interrupted = next(event for event in state["trace"] if event["event"] == "step_interrupted")
    assert f"{exception_name}: state unknown" in interrupted["traceback"]
    assert "ExecutionFailure:" in interrupted["traceback"]


@pytest.mark.parametrize(
    ("rules", "success", "expected"),
    [
        ({}, False, "execution_anomaly"),
        ({"one": _rule("return True")}, True, "recovery_rule_returned"),
        ({"two": _rule("return True"), "one": _rule("return True")}, False, "execution_anomaly"),
        ({"one": _rule('raise RuntimeError("detect boom")'), "two": _rule("return True")}, False, "recovery_rule_failed"),
        ({"one": _rule("return True", "return 1")}, False, "execution_anomaly"),
        ({"one": _rule("return True", 'raise RuntimeError("recover boom")')}, False, "recovery_rule_failed"),
    ],
)


def test_rule_paths_keep_workflow_frame_and_stop_safely(
    tmp_path: Path, rules: dict[str, str], success: bool, expected: str,
) -> None:
    manager = ManifestManager(tmp_path)
    manifest_id = _publish(tmp_path, manager, step_source=STEP.replace("{nonce}", tmp_path.name), rules=rules)
    assert manager.set_default(manifest_id).ok
    service = ApplicationService(tmp_path, manifest_manager=manager)

    state = _finish(service, service.start("tasks.run", {"value": 7}))

    events = [event["event"] for event in state["trace"]]
    assert expected in events
    detections = [
        event["logical_name"] for event in state["trace"]
        if event["event"] == "recovery_rule_started" and event["phase"] == "detect"
    ]
    assert detections == sorted(detections)
    if "two" in rules and "detect boom" in rules["one"]:
        assert detections == ["one"]
    if success:
        assert state["result"]["output"] == ["task-old", "step-old:7", "sub-old"]
        assert "safe_task_termination" not in events
        assert state["trace"][-1]["message"].count("one · 2次") == 2
    else:
        assert state["result"]["failure_code"] == ("recovery_rule_ambiguous" if len(rules) > 1 and all("return True" in rule for rule in rules.values()) else "execution_failed")
        assert events.count("safe_task_termination") == 1
        assert "component_started" not in events[events.index("execution_anomaly"):]
    assert json.loads((tmp_path / "runs" / "1.json").read_text(encoding="utf-8"))["working_manifest_id"] == manifest_id


def test_whole_manifest_switch_changes_later_calls_but_not_entered_task(tmp_path: Path, monkeypatch) -> None:
    from threading import Event
    import time
    from lalc.run_logs import read_page, run_manifest_ids, run_summary, snapshot

    manager = ManifestManager(tmp_path)
    rules = {"blocking": _rule("return False")}
    base = _publish(tmp_path, manager, step_source=CHECKED_STEP.format(body="return False"), rules=rules)
    revised_task = TASK.replace('"task-old"', '"task-new"')
    revised_sub = SUB.replace('"sub-old"', '"sub-new"')
    replacement = _publish(tmp_path, manager, step_source=CHECKED_STEP.format(body="return True"),
                           task_source=revised_task, sub_source=revised_sub, rules=rules)
    assert manager.set_default(base).ok
    service = ApplicationService(tmp_path, manifest_manager=manager, recovery_choice=lambda *_: replacement)
    ticks = iter(range(0, 12_000_000, 1_000_000))
    monkeypatch.setattr(time, "monotonic_ns", lambda: next(ticks))

    state = _finish(service, service.start("tasks.run", {"value": 4}))

    assert state["result"]["output"] == ["task-old", "step-new:4", "sub-new"]
    assert state["base_manifest_id"] == base
    assert state["working_manifest_id"] == replacement
    assert state["attempted_manifest_ids"] == [base, replacement]
    persisted = json.loads((tmp_path / "runs" / "1.json").read_text(encoding="utf-8"))
    assert persisted == {
        "base_manifest_id": base,
        "working_manifest_id": replacement,
        "attempted_manifest_ids": [base, replacement],
    }
    sub = next(event for event in state["trace"] if event["event"] == "component_started" and event["logical_name"] == "flows.next")
    assert sub["manifest_id"] == replacement
    assert [event["manifest_id"] for event in state["trace"] if event["event"] == "working_manifest_selected"] == [replacement]
    run_id = state["run_id"]
    boundary = snapshot(tmp_path, run_id)
    summary = state["trace"][-1]
    assert (summary["event"], summary["level"]) == ("component_timing_summary", "debug")
    assert summary["message"].count("steps.break · 2次 · 总耗时 0秒002毫秒 · 平均耗时 0秒001毫秒") == 2
    detections = [event["phase"] for event in state["trace"] if event["event"] == "recovery_rule_started"]
    assert detections == ["detect", "detect"]
    assert summary["message"].count("blocking · 2次") == 2
    assert summary["message"].count("tasks.run · 1次 · 总耗时 0秒011毫秒") == 2
    assert read_page(tmp_path, run_id, boundary, levels=("debug",))["rows"][0]["record"] == summary
    assert run_summary(tmp_path, run_id)["status"] == "success"
    assert run_manifest_ids(tmp_path, run_id, boundary, cancelled=Event()) == (base, replacement)


def test_failed_selected_step_remains_history_then_prior_manifest_can_succeed(tmp_path: Path) -> None:
    manager = ManifestManager(tmp_path)
    rules = {"blocking": _rule("return False")}
    base = _publish(tmp_path, manager, step_source=STEP.replace("{nonce}", tmp_path.name), rules=rules)
    failed = _publish(tmp_path, manager, step_source=FAIL_STEP, rules=rules)
    assert manager.set_default(base).ok
    choices = iter([failed, base])
    service = ApplicationService(tmp_path, manifest_manager=manager, recovery_choice=lambda *_: next(choices))

    state = _finish(service, service.start("tasks.run", {"value": 5}))

    assert state["result"]["output"] == ["task-old", "step-old:5", "sub-old"]
    assert state["working_manifest_id"] == base
    assert state["attempted_manifest_ids"] == [base, failed]
    assert [event["manifest_id"] for event in state["trace"] if event["event"] == "working_manifest_selected"] == [failed, base]


def test_later_step_failure_keeps_selected_manifest(tmp_path: Path) -> None:
    manager = ManifestManager(tmp_path)
    rules = {"blocking": _rule("return False")}
    base = _publish(tmp_path, manager, step_source=STEP.replace("{nonce}", tmp_path.name), rules=rules)
    later_sub = SUB.replace('return "sub-old"', 'return ctx.call("steps.break", value=value)')
    selected = _publish(tmp_path, manager, step_source=LATER_FAIL_STEP, sub_source=later_sub, rules=rules)
    assert manager.set_default(base).ok
    choices = iter([selected, None])
    service = ApplicationService(tmp_path, manifest_manager=manager, recovery_choice=lambda *_: next(choices))

    state = _finish(service, service.start("tasks.run", {"value": 3}))

    assert state["result"]["failure_code"] == "execution_failed"
    assert state["working_manifest_id"] == selected
    assert [event["manifest_id"] for event in state["trace"] if event["event"] == "working_manifest_selected"] == [selected]
    assert [event["event"] for event in state["trace"]].count("step_interrupted") == 2


@pytest.mark.parametrize(
    "replacement_source,expected_code",
    [
        (NEW_STEP.replace("*, value: int", "*, value: int, extra: int"), "working_manifest_incompatible"),
        (NEW_STEP.replace("-> str:", "-> int:").replace('return f"step-new:{value}"', "return value"), "invalid_output"),
        (CHECKED_STEP.format(body="return False"), "execution_failed"),
    ],
)
def test_changed_call_contract_is_selected_and_ordinary_validation_still_applies(
    tmp_path: Path, replacement_source: str, expected_code: str,
) -> None:
    manager = ManifestManager(tmp_path)
    rules = {"blocking": _rule("return False")}
    base = _publish(tmp_path, manager, step_source=STEP.replace("{nonce}", tmp_path.name), rules=rules)
    incompatible = _publish(tmp_path, manager, step_source=replacement_source, rules=rules)
    assert manager.set_default(base).ok
    choices = iter([incompatible, None])
    service = ApplicationService(tmp_path, manifest_manager=manager, recovery_choice=lambda *_: next(choices))

    state = _finish(service, service.start("tasks.run", {"value": 6}))

    assert state["result"]["failure_code"] == expected_code
    assert state["working_manifest_id"] == incompatible
    assert state["attempted_manifest_ids"] == [base, incompatible]
    assert not any(event["event"] == "manifest_selection_rejected" for event in state["trace"])


def test_repeated_interruption_and_step_external_interruption_terminate(tmp_path: Path) -> None:
    manager = ManifestManager(tmp_path)
    repeated = _publish(tmp_path, manager, step_source=FAIL_STEP)
    assert manager.set_default(repeated).ok
    service = ApplicationService(tmp_path, manifest_manager=manager)

    repeated_state = _finish(service, service.start("tasks.run", {"value": 2}))
    assert repeated_state["result"]["failure_code"] == "execution_failed"
    repeated_events = [event["event"] for event in repeated_state["trace"]]
    assert sum(event["event"] == "component_failed" and event["logical_name"] == "steps.break" for event in repeated_state["trace"]) == 1
    assert repeated_events.count("step_reinvocation_failed") == 0

    external_task = TASK.replace(
        '    first = ctx.call("steps.break", value=value)',
        '    raise ExecutionFailure("outside Step")',
    ).replace("from lalc import task_workflow", "from lalc import ExecutionFailure, task_workflow")
    external = _publish(tmp_path, manager, step_source=NEW_STEP, task_source=external_task)
    external_state = _finish(service, service.start("tasks.run", {"value": 2}, manifest_id=external))
    assert external_state["result"]["failure_code"] == "execution_failed"
    external_events = [event["event"] for event in external_state["trace"]]
    assert "step_reinvocation_started" not in external_events
    assert "safe_task_termination" in external_events


def test_unsatisfied_step_condition_returns_false_without_recovery(tmp_path: Path) -> None:
    source = NEW_STEP + '\ndef condition(ctx) -> bool:\n    return False\n'
    task = TASK.replace('    first = ', '    assert ctx.condition("steps.break") is False\n    first = ')
    manager = ManifestManager(tmp_path)
    manifest_id = _publish(tmp_path, manager, task_source=task, step_source=source)
    assert manager.set_default(manifest_id).ok
    service = ApplicationService(tmp_path, manifest_manager=manager)

    state = _finish(service, service.start("tasks.run", {"value": 1}))

    assert state["result"]["output"] == ["task-old", "step-new:1", "sub-old"]
    assert [event["return_value"] for event in state["trace"] if event["event"] == "condition_evaluated"] == [False]
    assert not any(event["event"] == "step_interrupted" for event in state["trace"])


def test_invalid_complete_manifest_cannot_replace_working_manifest(tmp_path: Path) -> None:
    manager = ManifestManager(tmp_path)
    rules = {"blocking": _rule("return False")}
    base = _publish(tmp_path, manager, step_source=STEP.replace("{nonce}", tmp_path.name), rules=rules)
    invalid = _publish(tmp_path, manager, step_source=NEW_STEP, rules=rules)
    path = manager.manifests_dir / f"{invalid}.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["components"]["steps.break"]["component_id"] = "sha256:" + "0" * 64
    path.write_text(json.dumps(document), encoding="utf-8")
    assert manager.set_default(base).ok
    choices = iter([invalid, None])
    service = ApplicationService(tmp_path, manifest_manager=manager, recovery_choice=lambda *_: next(choices))

    state = _finish(service, service.start("tasks.run", {"value": 9}))

    assert state["result"]["failure_code"] == "manifest_selection_rejected"
    assert state["working_manifest_id"] == base
    assert state["attempted_manifest_ids"] == [base]
    assert any(event["event"] == "manifest_selection_rejected" and event["manifest_id"] == invalid for event in state["trace"])


def test_working_manifest_write_failure_prevents_replacement_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = ManifestManager(tmp_path)
    rules = {"blocking": _rule("return False")}
    base = _publish(tmp_path, manager, step_source=STEP.replace("{nonce}", tmp_path.name), rules=rules)
    replacement = _publish(tmp_path, manager, step_source=NEW_STEP, rules=rules)
    replacement_step_id = manager.load(replacement).loaded.components["steps.break"].component_id
    assert manager.set_default(base).ok
    original_write = application_module.atomic_write_json

    def fail_replacement(path: Path, value: dict[str, Any]) -> None:
        if path.parent.name == "runs" and path.exists():
            raise OSError("disk unavailable")
        original_write(path, value)

    monkeypatch.setattr(application_module, "atomic_write_json", fail_replacement)
    service = ApplicationService(tmp_path, manifest_manager=manager, recovery_choice=lambda *_: replacement)

    state = _finish(service, service.start("tasks.run", {"value": 8}))

    assert state["result"]["failure_code"] == "working_manifest_write_failed"
    assert state["working_manifest_id"] == base
    assert json.loads((tmp_path / "runs" / "1.json").read_text(encoding="utf-8"))["working_manifest_id"] == base
    assert not any(event["event"] == "component_started" and event["component_id"] == replacement_step_id for event in state["trace"])

@pytest.mark.parametrize("single,first,second,expected,steps", [
    (False, "return True", "return False", ["detect", "detect", "recover"], 2),
    (False, "return False", "return False", ["detect", "detect"], 2),
    (False, "return True", "return True", ["detect", "detect"], 0),
    (False, "raise RuntimeError('boom')", "return False", ["detect"], 0),
    (True, "return True", "return False", [], 1),
])
def test_sequence_start_recovery(tmp_path, single, first, second, expected, steps):
    """普通序列仅在首步前检测一次，歧义或异常停止，单任务跳过。"""
    manager = ManifestManager(tmp_path)
    base = _publish(tmp_path, manager, step_source=NEW_STEP,
                    rules={"first": _rule(first), "second": _rule(second)})
    service = ApplicationService(tmp_path, manifest_manager=manager)
    step = dict(id="sample", count=1, difficulty="normal", teams=[1])
    state = _finish(service, service.start_plan(
        manifest_id=base, use_saved_config=False, task_repetitions={"sample": 1},
        _sequence=([step] * (1 if single else 2), {"sample": ("sample", True)}), _single_task=single,
    ))
    events = [e["phase"] if e["event"] == "recovery_rule_started" else "step"
              for e in state["trace"] if e["event"] in ("recovery_rule_started", "sequence_step")]
    assert events == expected + ["step"] * steps
    assert state["result"]["status"] == ("completed" if steps else "interrupted")
