"""本机 Codex 查找、模型分页和模型选择。运行 uv run --frozen pytest -q tests/test_codex_client.py。"""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

from lalc import codex_client


def test_model_pagination_and_passing_selected_model(monkeypatch, tmp_path):
    requests = []

    class Local:
        """仅验证协议结构，不启动外部模型。"""
        async def request(self, method, params):
            requests.append((method, params))
            if method == "model/list":
                if params["cursor"]:
                    return {"data": [{"model": "a"}]}
                return {"data": [{"model": "hidden", "hidden": True}, {"model": "z"}], "nextCursor": "next"}
            return {"thread": {"id": "thread"}}

        async def receive(self):
            return next(events)

    @asynccontextmanager
    async def connect():
        yield Local()

    monkeypatch.setattr(codex_client, "connect", connect)
    assert asyncio.run(codex_client.model_list()) == [{"id": "z"}, {"id": "a"}]
    events = iter([{"method": "item/completed", "params": {"item": {"type": "agentMessage",
                   "text": '{"revise_success": true, "message": "ok"}'}}},
                   {"method": "turn/completed", "params": {"turn": {"status": "completed"}}}])
    chat = SimpleNamespace(tools=SimpleNamespace(allowed={"read"}, checkpoint=lambda: None),
                           host=SimpleNamespace(candidate=tmp_path), log=SimpleNamespace(), history=[], system_prompt="")
    result = asyncio.run(codex_client.run_codex(chat, {"message": "test"}, {"model": "a"}, tmp_path, None))
    assert result["answer"]["message"] == "ok"
    assert [p["model"] for _, p in requests[-2:]] == ["a", "a"]


def test_path_cli_has_priority(monkeypatch):
    monkeypatch.setattr(codex_client.shutil, "which", lambda name: "custom" if name == "codex" else None)
    monkeypatch.setattr(codex_client, "_desktop_roots", lambda: None)
    assert codex_client.find_codex() == "custom"


def test_desktop_cli_without_path(monkeypatch, tmp_path):
    monkeypatch.setattr(codex_client.shutil, "which", lambda name: None)
    monkeypatch.setattr(codex_client, "_desktop_roots", lambda: [tmp_path / "old", tmp_path])
    cli = tmp_path / "app" / "resources" / "codex.exe"
    cli.parent.mkdir(parents=True)
    (tmp_path / "app" / "Codex.exe").touch()
    assert codex_client.find_codex() is None
    cli.touch()
    assert codex_client.find_codex() == str(cli)


def test_grouped_tools_filter_and_dispatch(tmp_path, monkeypatch):
    import pytest

    allowed = {"list_runs", "read_run_log", "restore_candidate", "resume"}
    specs = {s["name"]: s["inputSchema"] for s in codex_client.tool_specs(allowed)}
    assert set(specs) == {"runs", "candidate", "resume", "list_skills"}
    assert {s["properties"]["action"]["const"] for s in specs["runs"]["oneOf"]} == {"list", "read"}
    assert specs["candidate"]["properties"]["action"]["const"] == "restore"
    calls = []
    monkeypatch.setattr("lalc.agent_log.read_json", lambda path: {})

    def call(name, args, tool_call_id):
        calls.append((name, args, tool_call_id))
        return tmp_path / "result.json"

    tools = SimpleNamespace(allowed=allowed, call=call)
    request = {"tool": "runs", "arguments": {"action": "list", "limit": 2}, "callId": "id"}
    codex_client.call_tool(tools, tmp_path, request)
    for args in ({}, {"action": "search"}, {"action": "invalid"}):
        with pytest.raises(ValueError):
            codex_client.call_tool(tools, tmp_path, dict(request, arguments=args))
    codex_client.call_tool(tools, tmp_path, dict(request, tool="resume", arguments={"action": "return"}))
    assert calls == [("list_runs", {"limit": 2}, "id"), ("resume", {"action": "return"}, "id")]
