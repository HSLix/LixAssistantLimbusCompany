"""官方 MCP Streamable HTTP 接入；只监听回环，认证不依赖模型提示词。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import inspect
import socket
import sys
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from .remote_mcp import MCP_TOOLS, READ_TOOLS, RemoteWorkbench
from .repair_tools import RepairTools

INSTRUCTIONS = """LALC Windows development workbench. Ask the local user to enable the selected MCP transport in the Developer GUI, then start with mcp_status.
Acquire once with mcp_acquire. This transport session holds exclusive control. Release with mcp_release when idle.
Read list_skills, relevant Skill files (read scope=skills) and action_contracts before development.
Review candidate action=status before replace. trial_run defaults to the draft. Workflow and Probe Python are trusted.
Use mcp_query(wait=3) for pending operations or trial progress. Never repeat an uncertain input after network loss.
A lost session requires the local user to revoke control. Local approval prompts appear in Windows LALC.
"""


TYPE_NAMES = {"int": int, "bool": bool, "float": float, "str": str, "list": list, "dict": dict}
ANNOTATED_TYPES = {int: "integer", bool: "boolean", float: "number", str: "string", list: "array", dict: "object"}


def annotation_type(annotation):
    """把参数注解解析为 schema 类型名；无法识别时返回 None，交由后面两级兜底。

    服务模块普遍启用 `from __future__ import annotations`，注解是字符串，故按类型名解析。
    不使用 `typing.get_type_hints`：它会对前向引用或 `Optional[int]`、`Path` 等未映射类型
    在反射期抛错，而本函数只服务 schema 生成，不应因此中断整个工具目录。
    """
    if isinstance(annotation, str):
        annotation = TYPE_NAMES.get(annotation.strip())
    return ANNOTATED_TYPES.get(annotation)


def parameter_schema(name, default, tool, annotation=inspect.Parameter.empty):
    """把现有服务签名映射为工具参数；实际服务继续执行内容和路径校验。

    推导顺序：显式注解 → 历史硬编码名单（向后兼容）→ 默认值类型 → string；
    region/copy_from 的结构特例先于类型推导。服务方法补注解后 schema 自动收紧，
    无注解签名逐字节不变。未映射的注解（如 `Optional[int]`）不报错，静默回退到后两级。
    """
    integer = {"offset", "limit", "start_sequence", "render_sequence", "run_id", "start_run_id", "text_offset", "history_offset"}
    boolean = {"image", "unknown", "remove", "enabled", "use_saved_config", "auto_park_cursor", "explicit_user_request"}
    arrays = {"images", "tags", "levels", "round_numbers", "repositories"}
    objects = {"keep_names", "case", "inputs", "run_state", "version_group"}
    value: dict[str, Any]
    if name == "region":
        value = {"type": "object", "properties": {key: {"type": "integer"} for key in ("x", "y", "width", "height")},
                 "required": ["x", "y", "width", "height"], "additionalProperties": False}
    elif name == "copy_from":
        value = {"type": "object" if tool == "page_resource" else "string"}
    elif (annotated := annotation_type(annotation)) is not None:
        value = {"type": annotated}
    elif name in integer or type(default) is int:
        value = {"type": "integer"}
    elif name in boolean or type(default) is bool:
        value = {"type": "boolean"}
    elif name in arrays:
        value = {"type": "array"}
    elif name in objects:
        value = {"type": "object"}
    elif name == "threshold" or type(default) is float:
        value = {"type": "number"}
    else:
        value = {"type": "string"}
    if default is None:
        value["type"] = [value["type"], "null"]
    elif default is not inspect.Parameter.empty:
        value["default"] = default
    return value


def tool_catalog():
    """返回实际传给 SDK 客户端的 22 个公开工具。"""
    from .mcp_catalog import catalog
    return catalog()


def service_catalog(*, local=False):
    """复用服务方法签名，权限名单保持独立；不解析或执行 pi 的 TypeScript。"""
    from mcp import types
    from .agent_history import AgentHistory
    from .page_drafts import PageDrafts
    special = {
        "read": RemoteWorkbench.read, "edit": RemoteWorkbench.edit, "list_skills": RemoteWorkbench.list_skills,
        "candidate_status": RemoteWorkbench.candidate_status, "replace_candidate": RemoteWorkbench.replace_candidate,
        "validate_and_publish": RemoteWorkbench.validate_and_publish,
        "page_list": PageDrafts.list, "page_read": PageDrafts.read, "page_create": PageDrafts.create,
        "page_update": RepairTools.page_update,
        "list_game_versions": AgentHistory.versions, "search_agent_sessions": AgentHistory.search,
        "read_agent_session": AgentHistory.read,
    }
    management = {"mcp_status": None, "mcp_acquire": RemoteWorkbench.acquire,
                  "mcp_release": RemoteWorkbench.release, "mcp_query": RemoteWorkbench.query,
                  "mcp_stop": RemoteWorkbench.stop_run}
    result = []
    extra = ("report_status", "resume", "read_run_state", "request_feedback") if local else ()
    for name in (*management, *MCP_TOOLS, "list_skills", *extra):
        function = management.get(name) if name in management else special.get(name, getattr(RepairTools, name, None))
        properties, required = {}, []
        if function:
            for parameter in inspect.signature(function).parameters.values():
                if (parameter.name == "self"
                        or name in {"replace_candidate", "validate_and_publish"} and parameter.name in {"tools", "op"}
                        or parameter.kind in {parameter.VAR_KEYWORD, parameter.VAR_POSITIONAL}):
                    continue
                properties[parameter.name] = parameter_schema(parameter.name, parameter.default, name, parameter.annotation)
                if parameter.default is inspect.Parameter.empty:
                    required.append(parameter.name)
        if name == "resume":
            properties.update(action={"type": "string", "enum": ["execute", "return"]}, value={})
        if name == "page_read":
            properties["image"] = {"type": "boolean", "default": False}
        if name not in management:
            properties["control_token"] = {"type": "string", "description": "Private control credential from mcp_acquire."}
            required.append("control_token")
            if name not in READ_TOOLS:
                properties["operation_id"] = {"type": "string", "format": "uuid", "description": "Stable retry ID; fresh UUID for a NEW operation."}
                required.append("operation_id")
        description = inspect.getdoc(function) if function else "View service, authorization and workbench state; no control credentials are returned."
        if name not in READ_TOOLS and name not in management:
            description = (description or name) + " Returns an operation ID; use mcp_query for actual completion and local approval status."
        result.append(types.Tool(name=name, description=description or name,
            input_schema={"type": "object", "properties": properties, "required": required, "additionalProperties": False},
            annotations=types.ToolAnnotations(read_only_hint=name in READ_TOOLS or name in {"mcp_status", "mcp_query"})))
    return result


def make_app(remote):
    """认证覆盖初始化、调用及连接关闭；缺少或不可信 Origin 由 SDK 按规范处理。"""
    from mcp import types
    from mcp.server import Server
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.applications import Starlette
    from starlette.routing import Mount
    from starlette.responses import JSONResponse
    import jsonschema

    from .mcp_catalog import Connection
    catalog = tool_catalog()
    connection = Connection(remote)
    schemas = {tool.name: tool.input_schema for tool in catalog}

    async def list_tools(_context, _params):
        return types.ListToolsResult(tools=catalog)

    async def call_tool(_context, params):
        try:
            if params.name not in schemas:
                raise ValueError("Unknown LALC MCP tool")
            arguments = dict(params.arguments or {})
            try:
                jsonschema.validate(arguments, schemas[params.name])
            except jsonschema.ValidationError as error:
                raise ValueError("无效工具参数：" + ".".join(map(str, error.path))) from None
            session = _context.request.headers.get("mcp-session-id")
            result = await connection.call(session, params.name, arguments)
            return types.CallToolResult(content=result["content"], structured_content=result.get("details"),
                                        is_error=result.get("isError", False))
        except Exception as error:
            from .agent_diagnostics import redact
            return types.CallToolResult(content=[types.TextContent(type="text", text=str(redact(str(error))))], is_error=True)

    server = Server("LALC", instructions=INSTRUCTIONS, on_list_tools=list_tools, on_call_tool=call_tool)
    external = urlsplit(remote.config["url"] if remote.transport != "stdio" else "")
    hosts = ["127.0.0.1:*", "localhost:*"]
    origins = [f"http://127.0.0.1:{remote.config['port']}"]
    if external.hostname:
        hosts.extend([external.hostname, external.netloc, external.hostname + ":443"])
        origins.append("https://" + external.netloc)
    manager = StreamableHTTPSessionManager(server, stateless=False, json_response=True,
        security_settings=TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origins))

    @asynccontextmanager
    async def lifespan(_app):
        async with manager.run():
            yield

    async def endpoint(scope, receive, send):
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        authorization = headers.get(b"authorization", b"").decode("latin1")
        scheme, _, credential = authorization.partition(" ")
        if scheme.lower() != "bearer" or not remote.authenticate(credential):
            await JSONResponse({"error": "LALC MCP authentication required"}, status_code=401,
                               headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)
        elif scope["path"] != "/mcp":
            await JSONResponse({"error": "Not found"}, status_code=404)(scope, receive, send)
        else:
            await manager.handle_request(scope, receive, send)

    return Starlette(routes=[Mount("/", app=endpoint)], lifespan=lifespan)


def start_server(remote):
    """预先绑定端口后启动应用托管线程；启动失败不留下假开启状态。"""
    import uvicorn
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0 if remote.transport == "stdio" else remote.config["port"]))
        # pythonw 无控制台时沿用应用日志配置，避免 Uvicorn 对空输出流调用 isatty()。
        log_config = uvicorn.config.LOGGING_CONFIG if sys.stdout is not None and sys.stderr is not None else None
        config = uvicorn.Config(make_app(remote), host="127.0.0.1", port=sock.getsockname()[1],
                                log_config=log_config, log_level="warning", access_log=False, lifespan="on")
        server = uvicorn.Server(config)
        def run():
            try:
                server.run(sockets=[sock])
            finally:
                sock.close()
                if not server.should_exit:
                    with remote.service._condition:
                        remote.failure = "MCP 网络服务意外退出，已撤销授权并请求停止。"
                        remote.enabled = False
                        remote.revoke()
        thread = threading.Thread(target=run, name="lalc-mcp-http", daemon=True)
        thread.start()
        deadline = time.monotonic() + 5
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(.01)
        if not server.started:
            server.should_exit = True
            thread.join()
            raise RuntimeError("MCP 服务启动失败，请检查端口和依赖。")
        return server, thread
    except BaseException:
        sock.close()
        raise
