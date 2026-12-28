"""真实 pi 与本机模型替身验证 Runtime 工具交接及父 Run 续接。

从项目根目录运行：.venv/bin/python -m pytest --run-agent-tests tests/test_runtime_repair_agent.py -q
默认跳过；本机 HTTP 替身不代表真实模型、Windows 或游戏验收。
"""

import json
import zipfile

import pytest

from agent_test_server import agent_server
from test_agent_repair_agent import tool, answer
from test_recovery import _publish, NEW_STEP
from lalc.application import ApplicationService
from lalc.manifest import ManifestManager
from lalc.agent_settings import save_settings, save_selection
from lalc.agent_log import read_events, read_json
from lalc.run_log_sharing import AI_REPAIR_SUMMARY, export_log

pytestmark = pytest.mark.agent


def test_real_pi_recheck_ends_round_without_another_request_and_resumes_parent(tmp_path, agent_server):
    address, server, _ = agent_server
    manager = ManifestManager(tmp_path)
    broken = NEW_STEP.replace('return f"step-new:{value}"', 'raise ExecutionFailure("runtime broken")').replace(
        "from lalc import step", "from lalc import step, ExecutionFailure")
    base = _publish(tmp_path, manager, step_source=broken)
    manager.set_default(base)
    save_settings(tmp_path, {"provider": "llama.cpp", "base_url": address, "model": "gemma4-test", "max_requests": 5})
    save_selection(tmp_path, "user", "llama.cpp", enabled=True)

    def respond(body):
        number = len(server["calls"])
        if number == 1:
            return tool("read_run_state", {})
        if number == 2:
            return tool("edit", {"path": "steps.break.py", 'oldText': 'raise ExecutionFailure("runtime broken")',
                                 'newText': 'return f"step-new:{value}"'})
        if number == 3:
            return tool("validate_and_publish", {"summary": "修复运行时失败，保留调用约定"})
        if number == 4:
            return tool("resume", {"manifest_id": manager.list_manifests()[0]["manifest_id"]})
        return answer("unexpected extra request")

    server["respond"] = respond
    server["usage"] = {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14}
    service = ApplicationService(tmp_path, manifest_manager=manager)
    try:
        service.start("tasks.run", {"value": 5}, manifest_id=base)
        state = service.wait_for(lambda value: value["phase"] == "finished")
        assert state["result"]["status"] == "success", state["result"].get("traceback", state["result"])
        assert state["result"]["output"] == ["task-old", "step-new:5", "sub-old"]
        assert len(server["calls"]) == 4
        chat = service._runtime_chat
        assert chat is not None
        rows = list(read_events(chat.log.root / "events.jsonl"))
        assert any(row["event"].get("status") == "resume" for row in rows)
        handoff = read_json(chat.log.root / "round-1/result.json")
        assert handoff["parent_run_id"] == state["run_id"]
        assert handoff["manifest_id"] == state["working_manifest_id"]
        archive = tmp_path / "run-log.zip"
        export_log(tmp_path, state["run_id"], archive)
        with zipfile.ZipFile(archive) as bundle:
            summary = json.loads(bundle.read(AI_REPAIR_SUMMARY))
        assert summary["run_finished"] and summary["token_usage_complete"]
        assert summary["totals"] == {
            "duration_seconds": handoff["duration_seconds"], "total_requests": 4, "requests": 4, "compaction_requests": 0,
            "reported_tokens": 56, "requests_with_token_usage": 4,
        }
        round_stats, = summary["rounds"]
        assert (round_stats["provider"], round_stats["model"]) == ("llama.cpp", "gemma4-test")
        assert manager.load(state["working_manifest_id"]).loaded.manifest["AdditionalMessage"] == "修复运行时失败，保留调用约定"
        assert manager.default_manifest_id() == base
        tools = {item["function"]["name"] for item in server["calls"][0]["tools"]}
        assert {"read_run_state", "resume"} <= tools
        assert not {"trial_run", "knowledge_git", "request_feedback"} & tools
        assets = next(t["function"] for t in server["calls"][0]["tools"] if t["function"]["name"] == "assets")
        assert not {"archive", "restore", "merge"} & {
            b["properties"]["action"]["const"] for b in assets["parameters"]["oneOf"]}
    finally:
        service.shutdown()


def test_stop_during_runtime_agent_finishes_run_and_releases_activity(tmp_path, agent_server):
    address, server, _ = agent_server
    manager = ManifestManager(tmp_path)
    broken = NEW_STEP.replace('return f"step-new:{value}"', 'raise ExecutionFailure("broken")').replace(
        "from lalc import step", "from lalc import step, ExecutionFailure")
    base = _publish(tmp_path, manager, step_source=broken)
    manager.set_default(base)
    save_settings(tmp_path, {"provider": "llama.cpp", "base_url": address, "model": "gemma4-test", "max_requests": 5})
    save_selection(tmp_path, "user", "llama.cpp", enabled=True)
    server["block"] = True
    service = ApplicationService(tmp_path, manifest_manager=manager)
    try:
        service.start("tasks.run", {"value": 5}, manifest_id=base)
        assert server["started"].wait(15)
        service.stop()
        state = service.wait_for(lambda value: value["phase"] == "finished")
        assert state["result"]["failure_code"] == "user_cancelled", state["result"]
        assert state["activity"] is None and service._gate is None
        assert service._runtime_chat.tools.run_state is None
        assert manager.default_manifest_id() == base and state["default_update"] is None
        assert (service._runtime_chat.log.path / "round-1" / "result.json").exists()
        trace_result = next(row["result"] for row in state["trace"] if row["event"] == "runtime_agent_result")
        assert trace_result["requests"] == 1 and trace_result["requests_with_token_usage"] == 0
    finally:
        server["release"].set()
        service.shutdown()


def test_evaluation_filters_actual_tools_and_skill_paths(tmp_path, agent_server):
    """以真实 pi 和 HTTP 替身检查被关闭的资料连已知路径也不可读。"""
    from lalc.agent_policy import RunAgentPolicy
    from lalc.agent_settings import load_settings, settings_document

    address, server, _ = agent_server
    manager = ManifestManager(tmp_path)
    base = _publish(tmp_path, manager, step_source=NEW_STEP)
    broken = NEW_STEP.replace('return f"step-new:{value}"', 'raise ValueError("runtime broken")')
    fault = _publish(tmp_path, manager, step_source=broken)
    assert manager.set_default(base).ok
    save_settings(tmp_path, {"provider": "llama.cpp", "base_url": address, "model": "gemma4-test", "max_requests": 7})
    save_selection(tmp_path, "user", "llama.cpp", enabled=True)
    policy = RunAgentPolicy(True, load_settings(tmp_path, {"max_requests": 3}, side="user"), "lalc-no-key", {
        **settings_document(tmp_path), "knowledge_enabled": False, "other_run_logs_enabled": False,
        "history_enabled": False, "manifest_reference_enabled": False, "runtime_feedback_enabled": False,
    }, isolated=True, excluded_skills=frozenset({"workflow-repair"}))
    disabled = tmp_path / "skills" / "workflow-repair" / "SKILL.md"

    def respond(_body):
        if len(server["calls"]) == 1:
            return tool("read", {"path": str(disabled)})
        if len(server["calls"]) == 2:
            return tool("list_runs", {})
        return tool("read_run_state", {})

    server["respond"] = respond
    service = ApplicationService(tmp_path, manifest_manager=manager)
    try:
        service.start_plan(manifest_id=base)
        service.wait_for(lambda value: value["phase"] == "finished")
        run_id = service.start_plan(manifest_id=fault, _agent_policy=policy)
        state = service.wait_for(lambda value: value["phase"] == "finished")
        assert disabled.is_file()
        assert len(server["calls"]) == 3
        first = server["calls"][0]
        assert str(disabled) not in json.dumps(first["messages"], ensure_ascii=False)
        tools = {item["function"]["name"] for item in first["tools"]}
        assert {"read_run_state", "candidate", "runs", "resume"} <= tools
        assert not {"history", "knowledge_read", "manifests", "request_feedback"} & tools
        chat = service._runtime_chat
        rejected = next(item for item in chat.history if item.get("toolName") == "read")
        assert rejected["isError"]
        listed = next(item for item in chat.history if item.get("toolName") == "runs")
        assert listed["details"]["run_ids"] == [run_id]
        result = next(item["result"] for item in state["trace"] if item["event"] == "runtime_agent_result")
        assert result["reason"] == "request_limit" and result["requests"] == 3
        assert manager.default_manifest_id() == base
    finally:
        service.shutdown()
