"""将业务方法映射为精简的 MCP 工具。控制凭据只保存在独占传输会话。"""
import asyncio
import re
import time
import uuid

from .remote_mcp import READ_TOOLS
from .repair_tools import RepairTools
from .tool_groups import GROUPS, model_tools

SINGLE = ("mcp_status", "mcp_acquire", "mcp_release", "mcp_stop", "mcp_query", "list_skills", "read", "edit",
          "action_contracts", "validate_and_publish", "trial_run", "screenshot", "run_probe", "run_test")


def catalog(*, local_allowed=None):
    """各操作独立校验，保留明确的必填字段，避免接受其他操作的参数。"""
    from mcp import types
    from .mcp_server import service_catalog
    raw = {t.name: t for t in service_catalog(local=True)}
    result = []
    names, groups = (*SINGLE, *GROUPS), GROUPS
    if local_allowed is not None:
        names, groups = model_tools([n for n in raw if n in local_allowed or n == "list_skills"])
    references = {method: f"{group}(action='{action}')" for group, actions in GROUPS.items()
                  for action, method in actions.items()}
    for name in names:
        actions = groups.get(name, {None: name})
        schemas, notes = [], []
        for action, method in actions.items():
            if method not in raw:
                continue
            obj = raw[method]
            schema = obj.input_schema
            props = {k: v for k, v in schema["properties"].items() if k not in {"operation_id", "control_token"}}
            required = [k for k in schema["required"] if k in props]
            if action:
                props["action"] = {"type": "string", "const": action}
                required.append("action")
            if method == "mcp_query":
                props["wait"] = {"type": "number", "minimum": 0, "maximum": 30}
            if method == "trial_run":
                required = [k for k in required if k != "manifest_id"]
            schemas.append({"type": "object", "properties": props, "required": required, "additionalProperties": False})
            doc = obj.description.split(" Returns an operation ID")[0]
            doc = re.sub(r"[A-Za-z_][A-Za-z_0-9]*", lambda m: references.get(m[0], m[0]), doc)
            notes.append((action + " · " if action else "") + doc)
        if not schemas:
            continue
        schema = schemas[0] if len(schemas) == 1 else {"type": "object", "oneOf": schemas}
        result.append(types.Tool(name=name, description="\n".join(notes), input_schema=schema,
            annotations=types.ToolAnnotations(read_only_hint=all(m in READ_TOOLS or m in {"mcp_status", "mcp_query"} for m in actions.values()))))
    return result


class Connection:
    """仅允许取得控制权的同一 SDK 会话读写。断线后禁止猜测、重放。"""

    def __init__(self, remote):
        self.remote = remote
        self.owner = self.token = self.latest = self.run_id = None

    async def call(self, session, name, args):
        remote = self.remote
        if name == "mcp_status":
            state = remote.snapshot()
            state["busy"] = bool(state.pop("operation_id", None))
            return RepairTools.text(state)
        if not session:
            raise ValueError("请使用支持 MCP 会话的客户端。")
        if name == "mcp_acquire":
            value = await asyncio.to_thread(remote.acquire, **args)
            self.owner, self.token = session, value.pop("control_token")
            self.latest = self.run_id = None
            value.pop("message", None)
            return RepairTools.text(value)
        if self.owner != session:
            raise ValueError("当前会话未持有控制权。")
        token = self.token
        remote.verify_control(token)
        if name == "mcp_release":
            value = remote.release(token)
            self.owner = self.token = None
            return RepairTools.text(value)
        if name == "mcp_stop":
            if not args:
                args = {"operation_id": remote.active} if remote.active else {"run_id": self.run_id}
            if args.get("run_id") is not None and args["run_id"] != self.run_id:
                raise ValueError("只能停止本会话试跑。")
            stopped = remote.stop_run(token, **args)
            stopped.pop("operation_id", None)
            return RepairTools.text(stopped)
        if name == "mcp_query":
            wait = args.pop("wait", 0)
            if not args.get("run_id") and self.latest and not self.run_id:
                return await self.poll(token, self.latest, wait)
            deadline = time.monotonic() + wait
            while True:
                value = remote.query(token, run_id=args.get("run_id") or self.run_id)
                if time.monotonic() >= deadline or value.get("result") is not None or not self.run_id:
                    return RepairTools.text(value)
                await asyncio.sleep(.1)
        method = GROUPS[name][args.pop("action")] if name in GROUPS else name
        if method in READ_TOOLS or (method == "screenshot" and remote.service.status["phase"] == "running"):
            return await asyncio.to_thread(remote.invoke, method, args, token)
        identity = str(uuid.uuid4())
        await asyncio.to_thread(remote.invoke, method, args, token, identity)
        self.latest, self.run_id = identity, None
        return await self.poll(token, identity, 3)

    async def poll(self, token, identity, wait):
        deadline = time.monotonic() + wait
        while True:
            op = await asyncio.to_thread(self.remote.query, token, operation_id=identity)
            if op["status"] == "finished":
                result = op["result"]
                if op["name"] == "trial_run" and self.latest == identity:
                    self.run_id = result.get("details", {}).get("run_id")
                return result
            if op["status"] in {"failed", "unknown", "cancelled"}:
                raise ValueError(op.get("error") or op["status"])
            if op["status"] != "running" or time.monotonic() >= deadline:
                return RepairTools.text({"status": op["status"], "tool": op["name"]})
            await asyncio.sleep(.05)
