"""覆盖 stdio 传输通道、make_server 抽取与 local_stdio 信任分层，不启动真实 GUI 或 Agent。

在项目根目录运行：
QT_QPA_PLATFORM=offscreen PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_mcp_stdio.py

覆盖面：① make_server 与传输无关且与 make_app 共用同一工具目录；② 内存传输上的
stdio initialize / tools/list / mcp_status / mcp_acquire / 只读工具；③ local_stdio
只放宽「先开回环 HTTP」，本地显式授权、单控制者、游戏锁、UUID 幂等与 bearer 认证全部保留；
④ local_stdio=False 时三处门与 bearer 行为逐条等于 master。
"""

import json

import pytest

pytest.importorskip("mcp")

from contextlib import asynccontextmanager
from types import SimpleNamespace

import anyio

from lalc.mcp_server import INSTRUCTIONS, make_app, make_server, tool_catalog
from lalc.process_lock import ProcessLock
from lalc.remote_mcp import RemoteWorkbench
from test_agent_repair import host_for


class StubRemote:
    """make_server 需要的最小面；桩对象不碰真实应用目录与进程锁。"""

    local_stdio = False
    config = {"port": 8765, "url": ""}

    def __init__(self):
        self.allowed_stdio = False
        self.authorized = False

    def allow_stdio(self):
        if not self.local_stdio:
            raise ValueError("当前进程不是 stdio 通道，请在本地 LALC 开启 MCP 控制。")
        self.authorized = True
        self.allowed_stdio = True

    def authenticate(self, token):
        return token == "good"

    def snapshot(self):
        return {"enabled": True, "authorized": True, "controller": {"label": "stub", "id": "0"},
                "workspace": None, "operation_id": None, "revoking": False, "port": 8765,
                "url": "", "failure": None, "recent": []}

    def acquire(self, label="Mac Codex"):
        return {"control_token": "stub-token", "controller": {"label": label}}

    def release(self, control_token):
        return {"released": True}

    def query(self, control_token, operation_id=None, run_id=None):
        return {"status": "finished"}

    def stop_run(self, control_token, run_id=None, operation_id=None):
        return {"stop_requested": True}

    def invoke(self, name, arguments, control_token, operation_id=None):
        return {"content": [{"type": "text", "text": json.dumps({"called": name})}], "details": {"called": name}}


@asynccontextmanager
async def connected_session(server):
    """用官方内存传输把 ClientSession 接到同一 Server，替代真实子进程。"""
    from mcp.client.session import ClientSession
    from mcp.shared.memory import create_client_server_memory_streams
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        async with anyio.create_task_group() as group:
            group.start_soon(server.run, server_streams[0], server_streams[1],
                             server.create_initialization_options())
            async with ClientSession(client_streams[0], client_streams[1]) as session:
                yield session
            group.cancel_scope.cancel()


@pytest.fixture
def remote(tmp_path, monkeypatch):
    """真实 RemoteWorkbench：已初始化工作台，但 HTTP 服务保持关闭。"""
    host, saved = host_for(tmp_path)
    monkeypatch.setattr(host.service, "_start_session", lambda: None)
    value = host.service.remote_mcp
    value.initialize(saved.manifest_id)
    assert not value.enabled and not value.authorized and not value.local_stdio
    yield value
    value.close()


def test_make_server_is_transport_independent_and_shares_one_catalog():
    names = {tool.name for tool in tool_catalog()}
    assert len(names) == 45
    stub = StubRemote()
    first, second = make_server(stub), make_server(StubRemote())
    assert first.name == second.name == "LALC"
    assert "stdio (locally spawned by a trusted client)" in INSTRUCTIONS
    assert "control semantics below are identical" in INSTRUCTIONS
    # 默认不改动信任层：只有显式 local_stdio=True 才标记实例
    assert stub.local_stdio is False


def test_make_app_never_switches_on_local_stdio(monkeypatch):
    import lalc.mcp_server as module
    calls = []
    original = module.make_server
    monkeypatch.setattr(module, "make_server", lambda *a, **k: calls.append(k) or original(*a, **k))
    stub = StubRemote()
    assert make_app(stub) is not None
    assert calls == [{}]
    assert stub.local_stdio is False


def test_http_protocol_path_is_unchanged_with_local_stdio_off():
    from starlette.testclient import TestClient
    stub = StubRemote()
    with TestClient(make_app(stub), base_url="http://127.0.0.1:8765") as client:
        headers = {"Accept": "application/json, text/event-stream", "Authorization": "Bearer good"}
        initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}
        assert client.post("/mcp", json=initialize).status_code == 401
        assert client.post("/mcp", json=initialize, headers={"Accept": "*/*", "Authorization": "Bearer bad"}
                           ).status_code == 401
        assert client.post("/mcp", json=initialize, headers=headers).status_code == 200
        listing = client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=headers)
        assert len(listing.json()["result"]["tools"]) == 45
    assert stub.local_stdio is False and stub.allowed_stdio is False


def test_local_stdio_off_keeps_master_gate_messages(remote):
    """阴性控制：enabled=False 且非 stdio 时，acquire/verify_control 报错与 master 逐字一致。"""
    remote.authorized = True
    with pytest.raises(ValueError, match="请在本地 LALC 检查 MCP 控制是否已启用。"):
        remote.acquire()
    with pytest.raises(ValueError, match="控制凭据无效或已撤销，请在 LALC 检查授权。"):
        remote.verify_control("any-token")
    assert remote.owner is None and remote.control_lock is None and remote.game_lock is None


def test_allow_stdio_requires_stdio_channel(remote):
    with pytest.raises(ValueError, match="不是 stdio 通道"):
        remote.allow_stdio()
    assert remote.authorized is False
    assert not [row for row in remote.recent if row.get("event") == "authorized_stdio"]


def test_allow_stdio_is_explicit_and_audited(remote):
    remote.local_stdio = True
    with pytest.raises(ValueError, match="请在本地 LALC 检查 MCP 控制是否已启用。"):
        remote.acquire()  # 未授权前仍拒绝
    remote.allow_stdio()
    assert remote.authorized is True
    assert [row for row in remote.recent if row.get("event") == "authorized_stdio"]
    token = remote.acquire()["control_token"]
    try:
        assert remote.owner["label"] == "Mac Codex"
        assert isinstance(remote.control_lock, ProcessLock) and isinstance(remote.game_lock, ProcessLock)
        assert remote.control_lock.file is not None and remote.game_lock.file is not None
        assert remote.control_lock.path != remote.game_lock.path
        remote.verify_control(token)
    finally:
        remote.release(token)
    assert remote.owner is None and remote.control_lock is None and remote.game_lock is None


def test_stdio_keeps_single_controller_across_instances(remote):
    remote.local_stdio = True
    remote.allow_stdio()
    token = remote.acquire()["control_token"]
    try:
        with pytest.raises(ValueError, match="正忙"):
            remote.acquire()
        other = RemoteWorkbench(remote.service)
        other.local_stdio = True
        other.allow_stdio()
        with pytest.raises(OSError):
            other.acquire()  # 跨实例仍由 ProcessLock("remote-mcp-control") 兜底
        assert other.owner is None
    finally:
        remote.release(token)


def test_stdio_keeps_control_token_and_uuid_idempotency(remote):
    import time
    import uuid
    remote.local_stdio = True
    remote.allow_stdio()
    token = remote.acquire()["control_token"]
    try:
        with pytest.raises(ValueError, match="凭据"):
            remote.verify_control("someone else")
        identity, arguments = str(uuid.uuid4()), {"path": "manifest.json", "old_text": '"schema_version": 2',
                                                   "new_text": '"schema_version": 2'}
        remote.invoke("edit", dict(arguments), token, identity)
        deadline = time.monotonic() + 8
        while remote.active is not None and time.monotonic() < deadline:
            time.sleep(.01)
        first = remote.operation(identity)
        assert first["status"] == "finished"
        again = json.loads(json.dumps(remote.invoke("edit", dict(arguments), token, identity)))["details"]
        assert again["operation_id"] == identity and again["status"] == "finished"
        assert again["created_at"] == first["created_at"]  # 未重跑，直接返回既有操作
        with pytest.raises(ValueError, match="同一操作编号"):
            remote.invoke("edit", {"path": "plan.py", "old_text": "a", "new_text": "b"}, token, identity)
        assert len(list(remote.operations.glob("*.json"))) == 1
    finally:
        remote.release(token)


def test_stdio_does_not_widen_bearer_authentication(remote):
    token = remote.reset_token()
    remote.local_stdio = True
    remote.allow_stdio()
    assert remote.enabled is False
    assert remote.authenticate(token) is False  # HTTP bearer 仍要求服务已开启


@pytest.mark.anyio
async def test_memory_stdio_channel_lists_tools_status_and_acquires(remote):
    remote.local_stdio = True
    remote.allow_stdio()
    server = make_server(remote, local_stdio=True)
    async with connected_session(server) as session:
        info = await session.initialize()
        assert info.server_info.name == "LALC"
        tools = await session.list_tools()
        assert len(tools.tools) == 45
        names = {tool.name for tool in tools.tools}
        assert {"mcp_status", "mcp_acquire", "read", "edit", "trial_run"} <= names
        status = await session.call_tool("mcp_status", {})
        assert not status.is_error and status.structured_content["authorized"] is True
        acquired = await session.call_tool("mcp_acquire", {"label": "stdio-test"})
        assert not acquired.is_error
        token = acquired.structured_content["control_token"]
        reading = await session.call_tool("read", {"control_token": token, "path": "manifest.json"})
        assert not reading.is_error
        assert "manifest.json" in reading.structured_content["text"] or reading.structured_content["path"] == "manifest.json"
        released = await session.call_tool("mcp_release", {"control_token": token})
        assert not released.is_error
    assert remote.owner is None


@pytest.mark.anyio
async def test_memory_stdio_channel_refuses_control_without_local_consent(remote):
    remote.local_stdio = True  # 带 stdio 标志但未显式授权
    server = make_server(remote, local_stdio=True)
    async with connected_session(server) as session:
        await session.initialize()
        status = await session.call_tool("mcp_status", {})
        assert not status.is_error and status.structured_content["authorized"] is False
        acquired = await session.call_tool("mcp_acquire", {})
        assert acquired.is_error
        assert "MCP 控制是否已启用" in acquired.content[0].text
    assert remote.owner is None


def test_stdio_main_requires_explicit_local_opt_in(monkeypatch, tmp_path):
    import lalc.application as application
    import lalc.mcp_stdio as module
    created, served = [], []
    stub = StubRemote()
    monkeypatch.setattr(application, "ApplicationService", lambda root: created.append(root) or SimpleNamespace(remote_mcp=stub))
    monkeypatch.setattr(module.asyncio, "run", lambda coro: (coro.close(), served.append(stub.local_stdio)))
    module.main(["--data-root", str(tmp_path)])
    assert created == [tmp_path]
    assert served == [True] and stub.local_stdio is True
    assert stub.allowed_stdio is False and stub.authorized is False  # 缺省不带 --allow-local-control

    stub.local_stdio, stub.authorized = False, False
    module.main(["--data-root", str(tmp_path), "--allow-local-control"])
    assert stub.allowed_stdio is True and stub.authorized is True


def test_stdio_help_documents_explicit_opt_in(capsys):
    """--help 必须写清信任边界，避免使用者以为 stdio 自带控制权。"""
    import lalc.mcp_stdio as module
    with pytest.raises(SystemExit) as exit_info:
        module.main(["--help"])
    assert exit_info.value.code == 0
    text = capsys.readouterr().out
    assert "--data-root" in text and "--allow-local-control" in text
    assert "缺省只允许读 mcp_status" in text
