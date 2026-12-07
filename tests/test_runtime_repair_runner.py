"""使用窗口和 Agent 替身验证评测闭环。运行：uv run --frozen pytest -q tests/test_runtime_repair_runner.py"""

import asyncio
from pathlib import Path
import sys
from zipfile import ZipFile

import pytest

from lalc.agent_policy import allowed_tools
from lalc.agent_repair import RepairConversation
from lalc.agent_skills import skill_snapshot
from lalc.application import ApplicationService
from lalc.manifest import ManifestManager
from lalc.run_logs import trace_records
from runtime_support import add_plan
from test_recovery import NEW_STEP, _publish

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiments.runtime_repair.batch import CONDITIONS, GAME_SKILL, SKILL_GROUP, create_batch, load_attempts
from experiments.runtime_repair.evidence import export_evidence
from experiments.runtime_repair.runner import EvaluationRunner
from experiments.runtime_repair.snapshot import capture_snapshot


def _batch(tmp_path):
    """创建会在两个不同 Task 调用中各失败一次的故障版。"""
    manager = ManifestManager(tmp_path)
    base = _publish(tmp_path, manager, step_source=NEW_STEP)
    assert manager.set_default(base).ok
    _publish(tmp_path, manager, step_source=NEW_STEP)
    path = tmp_path / "candidate-1" / "manifest.json"
    add_plan(path)
    recovery = manager.publish(path).loaded.manifest_id
    _publish(tmp_path, manager, step_source=NEW_STEP.replace(
        'return f"step-new:{value}"', 'raise ValueError("isolated fault")'))
    path = tmp_path / "candidate-2" / "manifest.json"
    add_plan(path, '    ctx.call("tasks.run", value=1)\n    ctx.call("tasks.run", value=2)\n')
    fault = manager.publish(path).loaded.manifest_id
    root = create_batch(tmp_path, "trial", base, recovery,
                        [{"id": "C01", "manifest_id": fault, "fault": "test fault"}])
    capture_snapshot(root, tmp_path)
    return root, manager, base, recovery, fault


def test_five_conditions_run_separately_with_shared_attempt_budget(tmp_path, monkeypatch):
    root, manager, base, recovery, fault = _batch(tmp_path)
    seen = []
    phases = []
    addition = tmp_path / "assets" / "new.png"
    start_plan = ApplicationService.start_plan

    def start(self, **kwargs):
        policy = kwargs["_agent_policy"]
        phases.append((kwargs["manifest_id"], policy.isolated, policy.enabled))
        if not policy.enabled:
            assert addition.read_bytes() == b"current attempt"
        return start_plan(self, **kwargs)

    async def model(self, prompt, args, *, request_limit, _run_policy, **kwargs):
        self.tools.requested_manifest_id = None
        self.tools.read_other_runs = _run_policy.options["other_run_logs_enabled"]
        assert self.tools.list_runs()["details"]["run_ids"] == [self.session.parent_run_id]
        with pytest.raises(ValueError, match="只能 Recheck"):
            self.tools.recheck(base)
        available = allowed_tools("Repair", "runtime", isolated=True, **{
            name: _run_policy.options[name] for name in ("history_enabled", "knowledge_enabled",
                                                         "manifest_reference_enabled", "runtime_feedback_enabled")
        })
        assert {"restore_candidate", "read_run_log", "recheck"} <= set(available)
        assert not {"read_manifest", "search_agent_sessions", "request_feedback"} & set(available)
        seen.append((self.session.source_manifest_id, request_limit, _run_policy, available))
        candidate = self.host.candidate
        if request_limit == 100:
            assert not addition.exists()
            addition.parent.mkdir(exist_ok=True)
            addition.write_bytes(b"current attempt")
            code = NEW_STEP.replace('    return f"step-new:{value}"',
                                    '    if value == 2:\n        raise ValueError("later")\n    return "first fixed"')
        else:
            code = NEW_STEP
        (candidate / "steps.break.py").write_text(code, encoding="utf-8")
        manifest = self.tools.publish("批次测试修复")["details"]["manifest_id"]
        self.tools.recheck(manifest)
        requests, compactions = (50, 10) if request_limit == 100 else (40, 0)
        for number in range(1, requests + 1):
            self.log.record({"type": "lalc_request", "requests": number})
        for number in range(1, compactions + 1):
            self.log.record({"type": "lalc_compaction_request", "requests": number})
        return {"status": "recheck", "manifest_id": manifest, "requests": requests, "compaction_requests": compactions}

    monkeypatch.setattr(ApplicationService, "start_plan", start)
    monkeypatch.setattr(RepairConversation, "run", model)
    assert "完成 5" in EvaluationRunner(root, tmp_path).run()
    assert [item[1] for item in seen] == [100, 40] * 5
    assert [item[0] for item in seen[::2]] == [fault] * 5
    assert len({item[0] for item in seen[1::2]}) == 5
    for (_, (workflow, game, knowledge)), (_, _, policy, available) in zip(CONDITIONS.items(), seen[::2]):
        assert all((name in policy.excluded_skills) != workflow for name in SKILL_GROUP)
        assert (GAME_SKILL in policy.excluded_skills) != game
        assert ("knowledge_read" in available) == knowledge
        assert policy.options["other_run_logs_enabled"] is False

    assert phases[0] == (recovery, False, True)
    for index, history in enumerate(load_attempts(root).values()):
        attempt, = history
        final = attempt["final_manifest_id"]
        assert phases[1 + index * 4:5 + index * 4] == [
            (fault, True, True), (recovery, False, True), (final, True, False), (recovery, False, True)]
        assert attempt["outcome"] == "independent_completed" and attempt["metrics"]["requests"] == 100
        assert (root / attempt["resource_archive"] / "assets" / "new.png").is_file()
        assert not any(event and event["event"] == "agent_invoked"
                       for event in trace_records(tmp_path, attempt["verify_run_id"]))
    assert not addition.exists() and manager.default_manifest_id() == base

    output = export_evidence(root, tmp_path, tmp_path / "evidence.zip")
    with ZipFile(output) as archive:
        assert {"results.csv", "attempts.json", "lalc-sharing.zip", "runs/1.zip"} <= set(archive.namelist())


def test_stop_then_continue_starts_at_original_manifest_and_keeps_old_run(tmp_path, monkeypatch):
    root, _, _, _, fault = _batch(tmp_path)
    launched = []

    async def no_repair(self, _prompt, _args, **kwargs):
        launched.append(self.session.source_manifest_id)
        self.log.record({"type": "lalc_request", "requests": 1})
        return {"status": "completed", "requests": 1}

    runner = EvaluationRunner(root, tmp_path)
    start_plan = ApplicationService.start_plan

    def start(self, **kwargs):
        run_id = start_plan(self, **kwargs)
        if kwargs["_agent_policy"].isolated:
            runner.cancelled.set()
            self.stop()
        return run_id

    monkeypatch.setattr(RepairConversation, "run", no_repair)
    with monkeypatch.context() as patch:
        patch.setattr(ApplicationService, "start_plan", start)
        assert "已停止" in runner.run()
    first, = load_attempts(root)["C01:all"]
    assert first["outcome"] == "interrupted"
    assert "完成 5" in EvaluationRunner(root, tmp_path).run()
    old, latest = load_attempts(root)["C01:all"]
    assert old == first and latest["repair_run_id"] > old["repair_run_id"]
    assert latest["outcome"] == "repair_failed" and set(launched) == {fault}


def test_failed_recovery_stops_before_first_fault(tmp_path, monkeypatch):
    _, manager, base, _, fault = _batch(tmp_path)
    recovery_path = tmp_path / "candidate-1" / "manifest.json"
    add_plan(recovery_path, '    raise ValueError("menu unavailable")\n')
    recovery = manager.publish(recovery_path).loaded.manifest_id
    root = create_batch(tmp_path, "failed-recovery", base, recovery,
                        [{"id": "C01", "manifest_id": fault, "fault": "test fault"}])
    capture_snapshot(root, tmp_path)

    async def exhausted(self, _prompt, _args, *, request_limit, _run_policy, **kwargs):
        assert request_limit == 100 and not _run_policy.isolated
        assert _run_policy.options["knowledge_enabled"] and not _run_policy.options["runtime_feedback_enabled"]
        self.log.record({"type": "lalc_request", "requests": 1})
        return {"status": "incomplete", "reason": "request_limit", "requests": request_limit}

    monkeypatch.setattr(RepairConversation, "run", exhausted)
    assert "未确认回到主菜单" in EvaluationRunner(root, tmp_path).run()
    attempts = load_attempts(root)
    assert list(attempts) == ["C01:all"]
    attempt, = attempts["C01:all"]
    assert attempt["outcome"] == "recovery_failed"
    assert "repair_run_id" not in attempt and attempt["recovery_before_run_id"] == 1


def test_skill_ablation_removes_body_and_references_from_snapshot(tmp_path):
    for name in (GAME_SKILL, *SKILL_GROUP, "asset-management"):
        folder = tmp_path / "skills" / name
        (folder / "references").mkdir(parents=True)
        (folder / "SKILL.md").write_text("body", encoding="utf-8")
        (folder / "references" / "example.md").write_text("reference", encoding="utf-8")

    async def read():
        async with skill_snapshot(tmp_path, frozenset((GAME_SKILL, *SKILL_GROUP))) as (fixed, diagnostics):
            assert not diagnostics
            assert {path.name for path in fixed.iterdir()} == {"asset-management"}

    asyncio.run(read())
    assert (tmp_path / "skills" / GAME_SKILL / "references" / "example.md").is_file()
