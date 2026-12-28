"""将业务方法映射为精简的 MCP 工具。控制凭据只保存在独占传输会话。"""
import asyncio
import time
import uuid

from .remote_mcp import READ_TOOLS
from .repair_tools import RepairTools

GROUPS = {
    "assets": {"tree": "asset_tree", "list": "asset_directory", "view": "asset_images",
               "preview": "preview_crop", "crop": "crop_asset", "archive": "remove_asset",
               "restore": "restore_asset", "merge": "merge_gift_assets"},
    "components": {"create": "add_component", "rule": "add_recovery_rule", "delete": "delete_component"},
    "candidate": {"status": "candidate_status", "replace": "replace_candidate", "restore": "restore_candidate"},
    "runs": {"list": "list_runs", "read": "read_run_log", "search": "search_run_logs"},
    "manifests": {"list": "list_manifests", "read": "read_manifest", "source": "read_manifest_source",
                  "search": "search_manifest_source"},
    "history": {"versions": "list_game_versions", "read": "read_agent_session", "search": "search_agent_sessions"},
    "pages": {k: "page_" + k for k in ("list", "read", "create", "update", "resource", "render", "preview", "set_enabled")},
    "tests": {"list": "test_list", "read": "test_read", "save": "test_save", "history": "test_history"},
}
SINGLE = ("mcp_status", "mcp_acquire", "mcp_release", "mcp_stop", "mcp_query", "list_skills", "read", "edit",
          "action_contracts", "validate_and_publish", "trial_run", "screenshot", "run_probe", "run_test")


def catalog():
    """各操作独立校验，保留明确的必填字段，避免接受其他操作的参数。"""
    from mcp import types
    from .mcp_server import service_catalog
    raw = {t.name: t for t in service_catalog(local=True)}
    result = []
    for name in (*SINGLE, *GROUPS):
        actions = GROUPS.get(name, {None: name})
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
