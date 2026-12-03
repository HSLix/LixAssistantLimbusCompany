"""验证本机 stdio 复用 GUI 工作台、接入互斥及持久化。

从项目根目录运行：QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/test_mcp_stdio.py
"""

import asyncio
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from lalc.application import ApplicationService
from lalc.gui_instance import GuiInstance
from lalc.mcp_clients import default_stdio_command
from test_developer_gui import gui


def test_frozen_stdio_uses_console_entry(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(Path.cwd() / "LALC.exe"))
    assert default_stdio_command() == [str(Path.cwd() / "LALC-console.exe"), "--mcp-stdio"]


def test_stdio_reuses_gui_and_restores_only_the_selected_transport(gui):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    app, window = gui
    page = window.remote_mcp_page
    remote = page.remote
    instance = GuiInstance()
    instance.name = "lalc-stdio-test-" + uuid4().hex
    instance.lock.acquire()
    instance.listen(lambda _: None, remote.stdio_endpoint)
    runner = (
        "from lalc.gui_instance import GuiInstance\n"
        "original = GuiInstance.__init__\n"
        "def init(self):\n"
        "    original(self)\n"
        f"    self.name = {instance.name!r}\n"
        "GuiInstance.__init__ = init\n"
        "from lalc.mcp_stdio import main\n"
        "raise SystemExit(main())\n"
    )

    async def exchange():
        params = StdioServerParameters(command=sys.executable, args=["-c", runner],
                                       env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                assert any(tool.name == "page_preview" for tool in (await client.list_tools()).tools)
                # Uvicorn 默认在 5 秒后关闭空闲 HTTP 连接，stdio 会话需继续可用。
                await asyncio.sleep(5.5)
                assert not (await client.call_tool("mcp_status")).is_error
                result = await client.call_tool("mcp_acquire")
                assert not result.is_error and remote.owner
                token = result.structured_content["control_token"]
                response = await client.call_tool("request_feedback", {
                    "message": "confirm via GUI", "control_token": token, "operation_id": str(uuid4()),
                })
                assert not response.is_error
                while not page.dialogs:
                    await asyncio.sleep(.01)
                assert remote.pending_request is not None
                assert page.dialogs[0].isVisible()

    async def pump():
        task = asyncio.create_task(exchange())
        while not task.done():
            app.processEvents()
            await asyncio.sleep(.01)
        await task

    try:
        assert remote.saved_transport == "off" and not remote.enabled
        remote.initialize()
        old_token = remote.reset_token()
        remote.set_transport("stdio")
        assert remote.authorized and remote.saved_transport == "stdio"
        assert not remote.authenticate(old_token)
        with pytest.raises(ValueError, match="请先关闭"):
            remote.set_transport("http")
        asyncio.run(asyncio.wait_for(pump(), timeout=15))
        remote.close()
        assert not remote.enabled and remote.stdio_endpoint() is None
        restored = ApplicationService(remote.service.data_root).remote_mcp
        assert restored.saved_transport == "stdio"
        restored.open(restored.saved_transport)
        assert restored.enabled and restored.authorized
        restored.set_transport("off")
        assert ApplicationService(remote.service.data_root).remote_mcp.saved_transport == "off"
    finally:
        remote.close()
        instance.close()
