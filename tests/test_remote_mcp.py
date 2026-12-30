"""覆盖远程控制、持久工作台、异步去重、审批取消及真实 HTTP 协议，不启动 pi 或模型。

在项目根目录运行：
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/test_remote_mcp.py
"""

import json
import inspect
from pathlib import Path
import sys
import threading
import time
import uuid

import pytest

from lalc.application import StartError
from lalc.runtime import UserInterruption
from lalc.remote_mcp import MCP_TOOLS, RemoteWorkbench
from test_agent_repair import host_for


@pytest.fixture
def remote(tmp_path, monkeypatch):
    host, saved = host_for(tmp_path)
    monkeypatch.setattr(host.service, "_start_session", lambda: None)
    value = host.service.remote_mcp
    value.initialize(saved.manifest_id)
    value.reset_token()
    value.enabled = value.authorized = True
    yield value
    value.close()


def acquired(remote):
    return remote.acquire()["control_token"]


def wait_operation(remote, identity):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        with remote.service._condition:
            if remote.active is None:
                return remote.operation(identity)
        time.sleep(.01)
    pytest.fail("Remote operation did not settle")


def perform(remote, token, name, arguments):
    identity = str(uuid.uuid4())
    remote.invoke(name, arguments, token, identity)
    return wait_operation(remote, identity)


def test_control_is_independent_persistent_and_private(remote):
    first = remote.acquire("Chat A")
    assert first["previous_used_at"] is None
    assert "control_token" not in json.dumps(remote.snapshot())
    with pytest.raises(ValueError, match="正忙"):
        remote.acquire("Chat B")
    with pytest.raises(ValueError, match="凭据"):
        remote.release("someone else")
    with pytest.raises(StartError):
        with remote.service.activity("Agent"):
            pass
    with pytest.raises(StartError):
        remote.service.start_plan()
    remote.release(first["control_token"])
    second = remote.acquire()
    assert second["previous_used_at"] == first["workspace"]["last_used_at"]
    remote.release(second["control_token"])
    restarted = RemoteWorkbench(remote.service)
    assert not restarted.enabled and not restarted.authorized and restarted.owner is None
    assert restarted.check()["last_used_at"] == second["workspace"]["last_used_at"]


def test_remote_construct_tools_include_remote_page_read_and_update(remote):
    from lalc.agent_policy import allowed_tools
    gui_tools = set(allowed_tools("Construct", "gui"))
    remote_tools = set(MCP_TOOLS)
    assert remote_tools - gui_tools == {"page_read", "page_update", "candidate_status", "replace_candidate"}
    assert gui_tools - remote_tools == {"request_feedback"}
    token = acquired(remote)
    with pytest.raises(ValueError):
        remote.invoke("recheck", {}, token)
    assert remote.invoke("list_skills", {}, token)["details"]["skills"]
    from lalc.mcp_server import service_catalog
    schema = next(tool.input_schema for tool in service_catalog() if tool.name == "replace_candidate")
    assert set(schema["required"]) == {"manifest_id", "reason", "control_token", "operation_id"}
    assert "tools" not in schema["properties"] and "op" not in schema["properties"]
    schema = next(tool.input_schema for tool in service_catalog() if tool.name == "validate_and_publish")
    assert set(schema["required"]) == set(schema["properties"]) == {"summary", "control_token", "operation_id"}
    assert schema["properties"]["summary"]["type"] == "string"


def test_restore_candidate_uses_remote_baseline_without_approval(remote):
    from lalc.developer import candidate_files
    from lalc.mcp_server import service_catalog

    schema = next(tool.input_schema for tool in service_catalog() if tool.name == "restore_candidate")
    assert set(schema["required"]) == set(schema["properties"]) == {"control_token", "operation_id"}
    token = acquired(remote)
    candidate = remote.host.candidate
    baseline = candidate_files(candidate)
    workspace = remote.check()
    (candidate / "extra.py").write_text("# unpublished", encoding="utf-8")
    result = perform(remote, token, "restore_candidate", {})
    assert result["status"] == "finished"
    assert result["result"]["details"]["changed"]
    assert remote.check() == workspace
    assert candidate_files(candidate) == baseline


@pytest.mark.parametrize("name", ["list_manifests", "read_manifest", "add_component"])
def test_tool_results_expand_log_references_before_mcp_transport(remote, monkeypatch, name):
    """长文本、图片及字面标记经真实工具日志存储后仍完整返回，覆盖立即与异步路径。"""
    import base64
    from lalc.agent_log import read_json
    from lalc.repair_tools import RepairTools

    payload = {"source": "中文源码\n" * 400, "$lalc_log": {"user": "literal"}}
    expected = RepairTools.text(payload)
    expected["content"].append({"type": "image", "mimeType": "image/png",
                                "data": base64.b64encode(bytes(range(256)) * 8).decode()})
    monkeypatch.setattr(RepairTools, name, lambda self, **kwargs: expected)
    token = acquired(remote)
    if name == "add_component":
        op = perform(remote, token, name, {})
        assert op["status"] == "finished"
        result = remote.query(token, operation_id=op["operation_id"])["result"]
    else:
        result = remote.invoke(name, {}, token)
    assert result == expected
    # 磁盘仍保留去重引用；仅对外输出展开，审计事件也能按原契约还原。
    paths = list(remote.root.rglob("tool-*.json"))
    assert len(paths) == 1
    assert isinstance(json.loads(paths[0].read_text())["content"][0]["text"], dict)
    assert read_json(paths[0]) == expected


def test_parameter_schema_prefers_annotations_over_legacy_names():
    """参数注解（含 future 注解的字符串形式）决定 schema 类型，且优先于历史名单。"""
    from lalc.mcp_server import annotation_type, parameter_schema

    cases = {int: "integer", bool: "boolean", float: "number", str: "string", list: "array", dict: "object"}
    for annotation, expected in cases.items():
        assert annotation_type(annotation) == expected
        # 名字与默认值都不参与推导时才能证明是注解生效。
        assert parameter_schema("depth", inspect.Parameter.empty, "game_screenshot", annotation) == {"type": expected}
    # 服务模块启用了 from __future__ import annotations，反射得到的注解是字符串。
    assert parameter_schema("depth", inspect.Parameter.empty, "game_screenshot", "int") == {"type": "integer"}
    assert parameter_schema("depth", None, "game_screenshot", "int") == {"type": ["integer", "null"]}
    # 注解权威于历史名单：已在 integer 名单里的 offset 被显式注解收紧为字符串。
    assert parameter_schema("offset", 0, "list_manifests", str) == {"type": "string", "default": 0}


def test_unmapped_annotation_falls_back_instead_of_raising():
    """阴性对照：未映射的注解不报错，也不抢走历史名单，而是静默回退到旧推导。"""
    from pathlib import Path
    from typing import Optional

    from lalc.mcp_server import parameter_schema

    for annotation in (Optional[int], Path, object, "Optional[int]"):
        # 无名单命中、无默认值 → 与改动前的 string 行为一致，且生成目录不会因此中断。
        assert parameter_schema("depth", inspect.Parameter.empty, "game_screenshot", annotation) == {"type": "string"}
        # 名单兜底仍然生效：offset 继续是 integer。
        assert parameter_schema("offset", inspect.Parameter.empty, "list_manifests", annotation) == {"type": "integer"}
    # 结构性特例优先于注解：region 永远是一个对象。
    assert parameter_schema("region", inspect.Parameter.empty, "game_screenshot", int) == {
        "type": "object", "properties": {key: {"type": "integer"} for key in ("x", "y", "width", "height")},
        "required": ["x", "y", "width", "height"], "additionalProperties": False}


def test_service_catalog_reflects_annotated_signatures_without_changing_legacy_ones():
    """目录生成端到端：新增注解立即生效，而现有无注解签名（含 future 注解参数）保持不变。"""
    pytest.importorskip("mcp")
    from lalc.mcp_server import service_catalog

    def listed(self, scope, depth: int = None, level: float = 0.0, repositories: list = None):
        """Fake annotated signature used only to exercise reflection."""

    original = RemoteWorkbench.list_skills
    RemoteWorkbench.list_skills = listed
    try:
        tool = next(item for item in service_catalog() if item.name == "list_skills")
    finally:
        RemoteWorkbench.list_skills = original
    properties = tool.input_schema["properties"]
    assert properties["depth"] == {"type": ["integer", "null"]}
    assert properties["level"] == {"type": "number", "default": 0.0}
    assert properties["repositories"] == {"type": ["array", "null"]}
    assert tool.input_schema["required"] == ["scope", "control_token"]  # list_skills 是只读工具，无 operation_id
    # 存量签名（game_screenshot 的 auto_park_cursor 来自 future 字符串注解）逐字节不变。
    catalog = {item.name: item for item in service_catalog()}
    screenshot = catalog["game_screenshot"].input_schema["properties"]
    assert screenshot["auto_park_cursor"] == {"type": "boolean", "default": True}
    assert catalog["preview_crop"].input_schema["properties"]["region"]["type"] == "object"


def test_token_hash_only_and_reset_revokes(remote):
    token = remote.reset_token()
    assert token not in remote.config_path.read_text()
    remote.enabled = remote.authorized = True
    assert remote.authenticate(token)
    control = acquired(remote)
    replacement = remote.reset_token()
    assert not remote.authenticate(token) and not remote.authenticate(replacement)
    with pytest.raises(ValueError):
        remote.query(control)
    assert not remote.owner and not remote.enabled and not remote.authorized
    remote.enabled = remote.authorized = True
    assert not remote.authenticate(token) and remote.authenticate(replacement)
    assert token not in (remote.root / "events.jsonl").read_text()


def test_latest_is_not_default_and_reset_protects_candidate(remote):
    old = remote.check()["source_manifest_id"]
    latest = remote.host.manager.publish(remote.host.candidate / "manifest.json").loaded.manifest_id
    assert remote.host.manager.default_manifest_id() == old
    with pytest.raises(ValueError):
        remote.initialize()
    remote.initialize(replace=True)
    assert remote.check()["source_manifest_id"] == latest
    from lalc.page_drafts import PageDrafts
    drafts = PageDrafts(remote)
    from test_page_drafts import SOURCE
    drafts.create("sample.py", SOURCE)
    remote.initialize(old, replace=True)
    assert drafts.read("drafts", "sample.py")["source"] == SOURCE


def test_manifest_switch_reviews_current_changes_and_resets_candidate(remote):
    from lalc.page_drafts import PageDrafts
    from test_page_drafts import SOURCE

    token = acquired(remote)
    source = remote.check()["source_manifest_id"]
    published = perform(remote, token, "validate_and_publish", {"summary": "用于切换的版本"})["result"]["details"]["manifest_id"]
    draft = remote.host.candidate / "steps.total.py"
    original = draft.read_text()
    draft.write_text(original + "\n# unpublished\n")
    PageDrafts(remote).create("sample.py", SOURCE)
    requests = []
    remote.on_manifest_switch = requests.append

    def switch(target):
        return perform(remote, token, "replace_candidate", {"manifest_id": target, "reason": "重置草稿"})["result"]["details"]

    first = switch(source)
    assert first["confirmation_required"] and "# unpublished" in first["diff"]
    draft.write_text(original + "\n# modified again\n")
    assert switch(source)["confirmation_required"]
    assert switch(source)["replaced"] and not requests
    assert draft.read_text() == original
    assert remote.check()["source_manifest_id"] == source
    assert remote.check()["last_published_manifest_id"] is None
    assert PageDrafts(remote).read("drafts", "sample.py")["source"] == SOURCE
    assert remote.host.manager.default_manifest_id() == source

    assert "diff" not in remote.invoke("candidate_status", {}, token)["details"]
    assert switch(published)["replaced"]
    assert remote.check()["source_manifest_id"] == published
    assert remote.check()["last_published_manifest_id"] is None


def test_manifest_switch_invalid_target_does_not_request_approval(remote):
    token = acquired(remote)
    requests = []
    remote.on_manifest_switch = requests.append
    original = remote.check()
    result = perform(remote, token, "replace_candidate", {"manifest_id": str(uuid.uuid4()), "reason": "test"})
    assert result["status"] == "failed" and not requests
    assert remote.check() == original


def test_manifest_switch_preparation_failure_keeps_old_candidate(remote, monkeypatch):
    token = acquired(remote)
    source = remote.check()["source_manifest_id"]
    draft = remote.host.candidate / "steps.total.py"
    draft.write_text(draft.read_text() + "\n# keep me\n")
    before = draft.read_text()
    workspace = remote.check()
    remote.invoke("candidate_status", {}, token)
    def fail(*args, **kwargs):
        raise OSError("write failed")
    monkeypatch.setattr(remote.host.manager, "initialize_candidate", fail)
    result = perform(remote, token, "replace_candidate", {"manifest_id": source, "reason": "重置草稿"})
    assert result["status"] == "failed"
    assert draft.read_text() == before and remote.check() == workspace


def test_read_edit_boundaries_and_atomic_error(remote, tmp_path):
    token = acquired(remote)
    path = remote.host.candidate / "steps.total.py"
    original = path.read_text()
    assert remote.invoke("read", {"path": "steps.total.py", "offset": 3, "limit": 5}, token)["details"]["next_offset"] == 8
    for name in ("../outside", str(path), "C:\\outside", "missing.py"):
        with pytest.raises(ValueError):
            remote.invoke("read", {"path": name}, token)
    bad = perform(remote, token, "edit", {"path": "steps.total.py", "old_text": "not present", "new_text": "x"})
    assert bad["status"] == "failed" and path.read_text() == original
    good = perform(remote, token, "edit", {"path": "steps.total.py", "old_text": "def execute", "new_text": "def execute"})
    assert good["status"] == "finished"
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (remote.host.candidate / "link.txt").symlink_to(outside)
    with pytest.raises(ValueError):
        remote.invoke("read", {"path": "link.txt"}, token)


def test_publish_requires_and_replaces_summary(remote):
    token = acquired(remote)
    path = remote.host.candidate / "manifest.json"
    candidate = json.loads(path.read_text(encoding="utf-8"))
    candidate["AdditionalMessage"] = "旧版本说明"
    path.write_text(json.dumps(candidate, ensure_ascii=False), encoding="utf-8")
    before = remote.host.manager.list_manifests()

    for arguments in ({}, {"summary": " \t "}, {"summary": None}):
        failed = perform(remote, token, "validate_and_publish", arguments)
        assert failed["status"] == "failed" and "summary" in failed["error"]
    assert remote.host.manager.list_manifests() == before
    assert json.loads(path.read_text(encoding="utf-8")) == candidate

    saved = perform(remote, token, "validate_and_publish", {"summary": " 评测案例 C01 "})
    manifest_id = saved["result"]["details"]["manifest_id"]
    assert remote.host.manager.load(manifest_id).loaded.manifest["AdditionalMessage"] == "评测案例 C01"
    assert json.loads(path.read_text(encoding="utf-8"))["AdditionalMessage"] == "评测案例 C01"


def test_publish_and_trial_are_deduplicated_and_queryable(remote):
    token = acquired(remote)
    identity = str(uuid.uuid4())
    args = {"summary": "测试发布和试运行"}
    remote.invoke("validate_and_publish", args, token, identity)
    published = wait_operation(remote, identity)
    manifest_id = published["result"]["details"]["manifest_id"]
    assert remote.check()["last_published_manifest_id"] == manifest_id
    assert remote.check()["source_manifest_id"] != manifest_id
    assert remote.invoke("validate_and_publish", args, token, identity)["details"]["result"]["details"]["manifest_id"] == manifest_id
    with pytest.raises(ValueError, match="不同"):
        remote.invoke("validate_and_publish", {"summary": "changed"}, token, identity)
    trial_id = str(uuid.uuid4())
    arguments = {"manifest_id": manifest_id, "logical_name": "steps.total", "inputs": {"values": [1, -2]}}
    remote.invoke("trial_run", arguments, token, trial_id)
    trial = wait_operation(remote, trial_id)
    run_id = trial["result"]["details"]["run_id"]
    remote.service.wait_for(lambda state: state["phase"] == "finished")
    remote.invoke("trial_run", arguments, token, trial_id)
    assert remote.service.status["run_id"] == run_id
    assert remote.query(token, run_id=run_id)["result"]["output"] == 1
    assert not remote.service._runtime_allowed
    assert remote.service.state["trace"][0]["remote_operation_id"] == trial_id


def test_running_pause_debug_stop_and_close_cleanup(remote, monkeypatch):
    token = acquired(remote)
    entered, cleaned = threading.Event(), threading.Event()
    def run(_manifest, _name, _component, _inputs, gate, _state, _options, _policy):
        try:
            for number in range(8):
                remote.service._emit("component_log", {"level": "debug", "message": str(number)})
            remote.service.pause()
            entered.set()
            gate.checkpoint()
        except UserInterruption:
            return {"status": "failure", "failure_code": "user_cancelled"}
        finally:
            cleaned.set()
        return {"status": "success"}
    monkeypatch.setattr(remote.service, "_run", run)
    monkeypatch.setattr(remote.service, "_active_executor", None, raising=False)
    trial = perform(remote, token, "trial_run", {"manifest_id": remote.check()["source_manifest_id"],
                                                "logical_name": "steps.total", "inputs": {"values": []}})
    assert entered.wait(3)
    run_id = trial["result"]["details"]["run_id"]
    state = remote.query(token, run_id=run_id)
    assert state["status"] == "已暂停" and [r["message"] for r in state["logs"]] == ["3", "4", "5", "6", "7"]
    with pytest.raises(ValueError):
        remote.release(token)
    with pytest.raises(ValueError):
        remote.invoke("game_screenshot", {}, token, str(uuid.uuid4()))
    assert remote.invoke("read", {"path": "manifest.json"}, token)
    remote.close()
    remote.service.wait_for(lambda state: state["phase"] == "finished")
    assert cleaned.is_set() and not remote.owner and remote.game_lock is None
    with pytest.raises(ValueError):
        remote.query(token)


def test_waiting_local_approval_is_async_and_revocable(remote):
    token = acquired(remote)
    requests = []
    remote.on_feedback = requests.append
    identity = str(uuid.uuid4())
    (remote.host.candidate / "remove_me.py").write_text("pass\n")
    remote.invoke("delete_component", {"filename": "remove_me.py", "impact": "test"}, token, identity)
    deadline = time.monotonic() + 3
    while not requests and time.monotonic() < deadline:
        time.sleep(.01)
    assert requests and remote.query(token, operation_id=identity)["status"] == "waiting_local"
    remote.revoke()
    value = wait_operation(remote, identity)
    assert value["status"] == "finished" and value["result"]["isError"]
    assert not requests[0].finish("confirmed", "late")
    assert not remote.owner


def test_restart_recovers_publish_evidence_without_replay(remote):
    from lalc.runtime import atomic_write_json

    token = acquired(remote)
    op = perform(remote, token, "validate_and_publish", {"summary": "测试中断恢复"})
    workspace = remote.check()
    workspace["last_published_manifest_id"] = None  # 模拟发布落盘后、工作台编号更新前中断。
    atomic_write_json(remote.path / "workspace.json", workspace)
    op["status"] = "running"
    op.pop("result")
    remote._save_operation(op)
    remote.release(token)
    restored = RemoteWorkbench(remote.service)
    result = restored.operation(op["operation_id"])
    assert result["status"] == "finished" and result["result"]["details"]["manifest_id"] == op["manifest_id"]
    assert restored.check()["last_published_manifest_id"] == op["manifest_id"]


def test_local_offline_matching_allowed_but_writes_blocked(remote):
    token = acquired(remote)
    with remote.service.activity("Template Match"):
        pass
    with remote.service.activity("Capture 保存"):
        pass
    for name in ("Sharing", "Candidate 发布", "Capture 调整窗口尺寸"):
        with pytest.raises(StartError):
            with remote.service.activity(name):
                pass
    remote.release(token)


def test_streamable_http_authentication_discovery_and_tool_call(remote):
    pytest.importorskip("mcp")
    from starlette.testclient import TestClient
    from lalc.mcp_server import make_app
    token = remote.reset_token()
    remote.enabled = remote.authorized = True
    remote.config["url"] = "https://windows.example.ts.net:8443/mcp"
    with TestClient(make_app(remote), base_url="http://127.0.0.1:8765") as client:
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + token}
        initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}
        assert client.post("/mcp", json=initialize).status_code == 401
        assert client.post("/mcp", json=initialize, headers={**headers, "Origin": "https://evil.example"}).status_code == 403
        assert client.post("/mcp", json=initialize, headers=headers).status_code == 200
        assert client.post("/mcp", json=initialize, headers={**headers, "Host": "windows.example.ts.net:8443",
            "Origin": "https://windows.example.ts.net:8443"}).status_code == 200
        headers["Mcp-Session-Id"] = client.post("/mcp", json=initialize, headers=headers).headers["Mcp-Session-Id"]
        listing = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=headers)
        tools = {tool["name"]: tool for tool in listing.json()["result"]["tools"]}
        from lalc.mcp_catalog import GROUPS, SINGLE
        assert tools.keys() == set(GROUPS) | set(SINGLE)
        assert len(tools) == 22
        assert tools["manifests"]["annotations"]["readOnlyHint"]
        for tool in tools.values():
            assert "operation_id" not in str(tool["inputSchema"])
            assert "control_token" not in str(tool["inputSchema"])
        call = client.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "mcp_status", "arguments": {}}}, headers=headers)
        assert call.status_code == 200 and not call.json()["result"]["isError"]
        result = client.post("/mcp", json={"jsonrpc":"2.0", "id":5, "method":"tools/call",
            "params":{"name":"mcp_acquire","arguments":{}}}, headers=headers).json()["result"]
        assert not result["isError"], result
        other = dict(headers)
        other.pop("Mcp-Session-Id")
        other["Mcp-Session-Id"] = client.post("/mcp", json=initialize, headers=other).headers["Mcp-Session-Id"]
        denied = client.post("/mcp", json={"jsonrpc":"2.0", "id":6, "method":"tools/call",
            "params":{"name":"candidate","arguments":{"action":"status"}}}, headers=other).json()["result"]
        assert denied["isError"]
        call = client.post("/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
            "name": "manifests", "arguments": {
                "action": "search", "manifest_id": remote.check()["source_manifest_id"],
                "query": "IF VALUE > 0",
            }}}, headers=headers)
        assert call.status_code == 200
        result = call.json()["result"]
        assert not result["isError"]
        hits = result["structuredContent"]
        assert hits["total"] == 1 and hits["items"][0]["logical_name"] == "steps.total"


@pytest.mark.parametrize("console", [False, True], ids=["pythonw", "console"])
def test_real_http_server_starts_serves_a_tool_and_shuts_down(remote, monkeypatch, console):
    pytest.importorskip("mcp")
    import socket
    from urllib.request import Request, build_opener, ProxyHandler

    local_http = build_opener(ProxyHandler({}))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    remote.close()
    remote.configure(port, "")
    bearer = remote.reset_token()
    with monkeypatch.context() as streams:
        if not console:
            streams.setattr(sys, "stdout", None)
            streams.setattr(sys, "stderr", None)
        remote.open()
    assert remote.snapshot()["authorized"]

    session = {}
    def rpc(sequence, method, params):
        body = {"jsonrpc": "2.0", "id": sequence, "method": method, "params": params}
        request = Request(f"http://127.0.0.1:{port}/mcp", json.dumps(body).encode(), headers={
            **session, "Authorization": "Bearer " + bearer, "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream"})
        with local_http.open(request, timeout=8) as response:
            session["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
            return json.load(response)["result"]

    rpc(1, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                         "clientInfo": {"name": "local-protocol-test", "version": "1"}})
    acquired = rpc(2, "tools/call", {"name": "mcp_acquire", "arguments": {}})
    assert not acquired.get("isError"), acquired
    assert "control_token" not in acquired["structuredContent"] and remote.owner
    remote.close()
    assert not remote.enabled and not remote.authorized and not remote.owner
    assert remote._server_thread is None


def test_revoke_or_stop_before_trial_start_never_creates_a_run(remote, monkeypatch):
    token = acquired(remote)
    entered, proceed = threading.Event(), threading.Event()
    original = remote._execute
    def delayed(name, arguments, tools, op):
        entered.set()
        assert proceed.wait(3)
        return original(name, arguments, tools, op)
    monkeypatch.setattr(remote, "_execute", delayed)
    identity = str(uuid.uuid4())
    remote.invoke("trial_run", {"manifest_id": remote.check()["source_manifest_id"]}, token, identity)
    assert entered.wait(3)
    remote.revoke()
    proceed.set()
    op = wait_operation(remote, identity)
    assert op["status"] == "failed" and remote.service.status["run_id"] is None
    assert remote.owner is None


def test_existing_privacy_switches_are_enforced_at_acquisition(remote, monkeypatch):
    from lalc import agent_settings
    original = agent_settings.settings_document
    monkeypatch.setattr(agent_settings, "settings_document", lambda root: {
        **original(root), "history_enabled": False, "knowledge_enabled": False, "manifest_reference_enabled": False})
    token = acquired(remote)
    for name in ("list_game_versions", "list_manifests", "search_manifest_source", "restore_candidate"):
        with pytest.raises(ValueError, match="关闭"):
            remote.invoke(name, {}, token)
    assert remote.invoke("read", {"path": "manifest.json"}, token)


def test_audit_and_unknown_operation_survive_restart_without_replay(remote):
    token = acquired(remote)
    remote.release(token)
    identity = str(uuid.uuid4())
    remote._save_operation({"operation_id": identity, "name": "edit", "request": {}, "status": "running"})
    restored = RemoteWorkbench(remote.service)
    assert restored.operation(identity)["status"] == "unknown"
    assert any(row["event"] == "released" for row in restored.snapshot()["recent"])


def test_draft_trial_never_publishes(remote):
    """省略 ID 时直接执行当前 Candidate，保持原正式列表。"""
    token = acquired(remote)
    original = remote.host.manager.list_manifests()
    try:
        result = perform(remote, token, "trial_run", {"logical_name": "steps.total", "inputs": {"values": [1, -2]}})
        assert result["status"] == "finished", result.get("error")
        remote.service.wait_for(lambda s: s["phase"] == "finished")
        assert remote.service.status["result"]["status"] == "success"
        assert remote.service.status["working_manifest_id"].startswith("draft-")
        assert remote.host.manager.list_manifests() == original
    finally:
        remote.close()

def test_probe_reuses_pixels_and_cached_trial(remote):
    from types import SimpleNamespace
    token = acquired(remote)
    service = remote.service
    service._focused_session = SimpleNamespace(image=bytes(8*6*4), size=(8, 6), captured_at="now")
    service._state["phase"] = "running"
    try:
        image = remote.invoke("screenshot", {}, token)["details"]
        assert image["cached"] and image["captured_at"] == "now"
    finally:
        service._state["phase"] = "idle"
        service._focused_session = None
    code = f"f=probe.frame('{image['frame_id']}'); print(f.crop().shape); probe.show(f, grid=True)"
    result = perform(remote, token, "run_probe", {"code": code})
    assert result["status"] == "finished", result
    assert "(6, 8, 3)" in result["result"]["details"]["stdout"]
    assert result["result"]["content"][-1]["type"] == "image"

def test_offline_case_replays_real_steps(remote, monkeypatch):
    from lalc.workbench_probe import Probe, Frame
    from lalc import case_library
    monkeypatch.setattr(case_library, "observe_game_version", lambda _: {"game_version": "1.0"})
    token = acquired(remote)
    tools = remote._tools(str(uuid.uuid4()), threading.Event())
    frame = Probe(tools).remember(Frame(tools, bytes(8*6*4), (8, 6)))
    case = dict(logical_name="steps.total", inputs={"values": [2]}, start="a", expected_return=2,
                scenes={"a": {"frame_id": frame.id, "transitions": [{"key": "p", "to": "b"}]},
                        "b": {"frame_id": frame.id, "goal": True}})
    result = perform(remote, token, "test_save", dict(case_id="key", case=case))
    assert result["status"] == "finished", result
    path = remote.host.candidate/"steps.total.py"
    path.write_text(path.read_text(encoding="utf8").replace("    return sum", '    ctx.action("control.key_press", key="p")\n    return sum'), encoding="utf8")
    result = perform(remote, token, "run_test", dict(case_id="key"))
    assert result["status"] == "finished", result
    row = result["result"]["details"]["results"][0]
    assert row["status"] == "passed", row
    assert row["final_scene"] == "b"
    result = perform(remote, token, "run_test", dict(case_id="key", manifest_id=remote.check()["source_manifest_id"]))
    assert result["result"]["details"]["results"][0]["status"] == "goal_not_reached"
    assert len(remote.invoke("test_history", {"case_id": "key"}, token)["details"]["history"]) == 2

def test_public_catalog_and_probe_lifetime(remote, monkeypatch):
    from lalc.mcp_server import tool_catalog
    from lalc.workbench_probe import Frame, Probe
    from lalc.application import ApplicationService
    assert len(tool_catalog()) == 22
    token = acquired(remote)
    tools = remote._tools(str(uuid.uuid4()), threading.Event())
    frame = Probe(tools).remember(Frame(tools, bytes(8*6*4), (8, 6)))
    actions = []
    monkeypatch.setattr(ApplicationService, "_control_input", lambda _, op, fields: actions.append((op, fields)))
    result = perform(remote, token, "run_probe", {"code": 'probe.key_press("p"); probe.click(20, 30)'})
    assert not result["result"].get("isError"), result
    assert actions == [("key_press", {"key": "p"}), ("click", {"x": 20, "y": 30})]
    remote.release(token)
    with pytest.raises(ValueError, match="过期"):
        Probe(tools).frame(frame.id)
