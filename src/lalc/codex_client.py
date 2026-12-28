"""本机 Codex app-server 客户端。只通过 stdio 使用已登录的客户端，不读取账号文件。"""
import asyncio
import json
import shutil
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace


class Client:
    """按请求编号区分客户端响应、服务端工具调用和通知。"""

    def __init__(self, process):
        self.process = process
        self.serial = 0

    async def send(self, **message):
        self.process.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode())
        await self.process.stdin.drain()

    async def receive(self):
        line = await self.process.stdout.readline()
        if not line:
            raise RuntimeError("本机 Codex 连接已结束，请检查客户端安装与登录。")
        return json.loads(line)

    async def request(self, method, params):
        self.serial += 1
        await self.send(method=method, params=params, id=self.serial)
        while True:
            message = await asyncio.wait_for(self.receive(), 30)
            if "method" in message:
                if "id" in message:
                    await self.reject(message)
                continue
            if message.get("id") == self.serial:
                if "error" in message:
                    raise RuntimeError(message["error"]["message"])
                return message["result"]

    async def reject(self, message):
        await self.send(id=message["id"], error={"code": -32601, "message": "Unsupported client request"})


def _desktop_roots():
    """从当前用户注册的 Codex 商店包读取安装目录，避免依赖版本号或盘符。"""
    if sys.platform != "win32":
        return
    import winreg

    packages = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, packages) as key:
            for index in range(winreg.QueryInfoKey(key)[0]):
                try:
                    name = winreg.EnumKey(key, index).lower()
                    if not (name.startswith("openai.codex_") and name.endswith("__2p2nqsd0c76g0")):
                        continue
                    with winreg.OpenKey(key, name) as package:
                        root, _ = winreg.QueryValueEx(package, "PackageRootFolder")
                    if isinstance(root, str) and Path(root).is_absolute():
                        yield Path(root)
                except OSError:
                    continue
    except OSError:
        return


def find_codex():
    """优先使用 PATH 中的 CLI，再查找桌面客户端随附的命令行程序。"""
    executable = shutil.which("codex.exe") or shutil.which("codex")
    if executable:
        return executable
    for root in _desktop_roots():
        cli = root / "app" / "resources" / "codex.exe"
        if cli.is_file():
            return str(cli)
    return None


@asynccontextmanager
async def connect():
    """运行期独占一个子进程，取消或异常时关闭管道并回收进程。"""
    executable = find_codex()
    if not executable:
        raise RuntimeError("未找到本机 Codex，请安装并登录 Codex 客户端。")
    process = await asyncio.create_subprocess_exec(
        executable, "app-server", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=32 * 1024 * 1024,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    client = Client(process)
    try:
        await client.request("initialize", {"clientInfo": {"name": "lalc", "title": "LALC", "version": "1.0"},
                                            "capabilities": {"experimentalApi": True}})
        await client.send(method="initialized", params={})
        yield client
    finally:
        process.stdin.close()
        if process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), 2)
            except TimeoutError:
                process.kill()
                await process.wait()


async def model_list():
    """按客户端顺序列出可见模型，不发送推理请求。"""
    async with connect() as client:
        cursor, names = None, {}
        while True:
            page = await client.request("model/list", {"limit": 100, "cursor": cursor, "includeHidden": False})
            for item in page["data"]:
                name = item.get("model") or item.get("id")
                if name and not item.get("hidden"):
                    names[name] = None
            cursor = page.get("nextCursor")
            if not cursor:
                break
        if not names:
            raise RuntimeError("本机 Codex 没有可用模型，请检查登录状态。")
        return [{"id": name} for name in names]


def tool_specs(allowed):
    """复用业务参数，连接和审批由当前 LALC 会话持有。"""
    from .mcp_server import service_catalog
    specs = []
    for tool in service_catalog(local=True):
        if tool.name not in allowed and tool.name != "list_skills":
            continue
        schema = dict(tool.input_schema)
        schema["properties"] = {k: v for k, v in schema["properties"].items()
                                if k not in {"control_token", "operation_id"}}
        schema["required"] = [k for k in schema["required"] if k in schema["properties"]]
        specs.append({"type": "function", "name": tool.name, "description": tool.description.split(" Returns an operation ID")[0],
                      "inputSchema": schema})
    return specs


def call_tool(tools, skills, request):
    """只将声明的当前工具交给模型。文件操作复用工作台路径校验。"""
    from .remote_mcp import RemoteWorkbench
    from .agent_log import read_json
    name, args = request["tool"], request["arguments"]
    if name in {"read", "edit", "list_skills"}:
        view = SimpleNamespace(host=tools.host, _skills=SimpleNamespace(name=skills))
        view._file = lambda path, scope: RemoteWorkbench._file(view, path, scope)
        return getattr(RemoteWorkbench, name)(view, **args)
    return read_json(tools.call(name, args, tool_call_id=request["callId"]))


async def run_codex(chat, prompt, settings, skills, parent_run_id):
    """一个 Agent 轮次对应一次本机对话，显式传入用户选择的模型。"""
    from .agent_repair import final_answer
    tools = chat.tools
    if "page_list" in tools.allowed:
        # pi 复用 read/edit 的页面作用域，本机客户端与 MCP 使用独立的页面接口。
        tools.allowed = frozenset(tools.allowed) | {"page_read", "page_update"}
    specs = tool_specs(tools.allowed)
    names = {item["name"] for item in specs}
    async with connect() as client:
        thread = await client.request("thread/start", {
            "model": settings["model"], "cwd": str(chat.host.candidate.resolve()), "approvalPolicy": "never",
            "ephemeral": True, "sandbox": "read-only", "dynamicTools": specs,
            "developerInstructions": chat.system_prompt + "\nUse LALC dynamic tools for actions. Read skills via list_skills and read(scope='skills')."})
        thread_id = thread["thread"]["id"]
        history = [p["text"] for row in chat.history[:-1] for p in row.get("content", [])
                   if isinstance(p, dict) and p.get("type") == "text"]
        message = "\n".join(history)[-32000:] + "\n" + prompt["message"]
        inputs = [{"type": "text", "text": message, "text_elements": []}]
        inputs.extend({"type": "image", "url": f"data:{p['mimeType']};base64,{p['data']}"}
                      for p in prompt.get("images", []))
        await client.request("turn/start", {"threadId": thread_id, "model": settings["model"], "input": inputs})
        chat.log.requests = 1
        answer = ""
        while True:
            tools.checkpoint()
            event = await client.receive()
            method, params = event.get("method"), event.get("params", {})
            if method == "item/tool/call":
                try:
                    if params["tool"] not in names:
                        raise ValueError("未声明的工具")
                    pending = asyncio.create_task(asyncio.to_thread(call_tool, tools, skills, params))
                    try:
                        result = await asyncio.shield(pending)
                    except asyncio.CancelledError:
                        tools.cancelled.set()
                        await asyncio.gather(pending, return_exceptions=True)
                        raise
                    items = [{"type": "inputText", "text": p["text"]} if p["type"] == "text" else
                             {"type": "inputImage", "imageUrl": f"data:{p['mimeType']};base64,{p['data']}"}
                             for p in result["content"]]
                    reply = {"success": not result.get("isError"), "contentItems": items}
                except Exception as error:
                    reply = {"success": False, "contentItems": [{"type": "inputText", "text": str(error)}]}
                await client.send(id=event["id"], result=reply)
                if tools.handoff:
                    return {"status": "resume", "decision": tools.handoff, "manifest_id": tools.requested_manifest_id,
                            "parent_run_id": parent_run_id, "reason": "executor_handoff"}
                if chat.log.requests >= settings["max_requests"]:
                    raise RuntimeError("Codex 工具调用额度已耗尽。")
                chat.log.requests += 1
            elif "id" in event and method:
                await client.reject(event)
            elif method == "item/completed" and params["item"]["type"] == "agentMessage":
                answer = params["item"]["text"]
            elif method == "turn/completed":
                if params["turn"]["status"] != "completed":
                    raise RuntimeError((params["turn"].get("error") or {}).get("message", "Codex 执行未完成"))
                last = {"role": "assistant", "content": [{"type": "text", "text": answer}]}
                chat.history.append(last)
                return {"status": "completed", "reason": "answered", "answer": final_answer(last)}
