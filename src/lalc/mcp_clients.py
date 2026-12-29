"""按客户端生成 MCP 接入配置；纯函数、无 Qt 依赖，GUI 与单测共享。

客户端差异只到这里：传输（stdio / Streamable HTTP）、认证（stdio=本机信任、
HTTP=bearer 连接令牌）与工具语义（mcp_acquire 单控制者）由后端统一提供，
本模块只负责把同一组事实翻译成各家客户端的配置文件片段。

注意：各家客户端对远程 MCP 的字段名仍在演化（如 `type: "http"` vs
`"streamableHttp"`、headers 大小写），以生成时刻的主流格式为准，测试只锁结构。
"""

from __future__ import annotations

import json
import sys

TOKEN_ENV = "LALC_MCP_TOKEN"

# (key, 说明) —— GUI 下拉与文档共用；顺序即展示顺序。
CLIENTS = (
    ("codex", "Codex (TOML)"),
    ("claude-code", "Claude Code (JSON)"),
    ("claude-desktop", "Claude Desktop (JSON)"),
    ("cursor", "Cursor (JSON)"),
    ("vscode", "VS Code Copilot (project root .mcp.json)"),
    ("continue", "Continue (JSON)"),
    ("generic-stdio", "Generic stdio client (JSON)"),
    ("generic-http", "Generic HTTP client (JSON)"),
)

# stdio 由客户端在本机 spawn，无传输凭据；HTTP 走连接令牌。Continue 与 Claude
# Desktop 的远程连接器格式随版本演化，这里只给它们的本地 stdio 形态。
STDIO_CLIENTS = frozenset({"claude-desktop", "continue", "generic-stdio"})
HTTP_CLIENTS = frozenset({"codex", "claude-code", "cursor", "vscode", "generic-http"})


def default_stdio_command():
    """本地客户端 spawn 命令；复用当前解释器，避免 Windows PATH 里的 python 不对。"""
    if getattr(sys, "frozen", False):
        from pathlib import Path
        return [str(Path(sys.executable).with_name("LALC-console.exe")), "--mcp-stdio"]
    return [sys.executable, "-m", "lalc.mcp_stdio"]


def local_agent_prompt(english=False):
    """生成适用于当前安装方式的本地连接提示，不包含会话凭据。"""
    from pathlib import Path
    command = default_stdio_command()
    launch = json.dumps(command, ensure_ascii=False)
    if "-m" in command:
        launch += f" (cwd={Path(__file__).resolve().parents[1]})"
    if english:
        return (f"Connect to LALC via local MCP. If its tools are missing, launch a stdio MCP client with argv {launch}. "
                "Initialize, list tools, check mcp_status and call mcp_acquire. Use the same session for all calls, "
                "then mcp_release. Publish workflows via validate_and_publish and leave Default unchanged.")
    return (f"请使用 LALC 本地 MCP。若未挂载工具，用 MCP 客户端通过 stdio 启动服务，参数为 {launch}。"
            "初始化并列出工具，检查 mcp_status，调用 mcp_acquire，在同一会话操作，结束时 mcp_release。"
            "更新工作流请用 validate_and_publish，保留 Default，不修改打包资源。")


def codex_configuration(url, *, token_env=TOKEN_ENV):
    """Codex TOML 片段；与旧版 GUI 硬编码输出逐字节一致，改格式即破坏向后兼容。"""
    return ('[mcp_servers.lalc]\nurl = ' + json.dumps(url) +
            '\nbearer_token_env_var = "' + token_env + '"\n')


def client_configuration(client, *, url="", command=None, token_env=TOKEN_ENV):
    """返回可直接粘贴的配置片段。HTTP 客户端须提供 url；stdio 客户端忽略 url。"""
    if client not in dict(CLIENTS):
        raise ValueError("未知 MCP 客户端：" + str(client))
    if client in HTTP_CLIENTS and not url:
        raise ValueError("HTTP 客户端须先在本地保存连接地址（URL）。")
    if client == "codex":
        return codex_configuration(url, token_env=token_env)
    if client in STDIO_CLIENTS:
        stdio = list(command or default_stdio_command())
        entry = {"type": "stdio", "command": stdio[0], "args": stdio[1:]}
        if client == "claude-desktop":  # Claude Desktop 的本地条目没有 type 字段
            entry.pop("type")
        return json.dumps({"mcpServers": {"lalc": entry}}, indent=2, ensure_ascii=False) + "\n"
    entry = {"type": "http", "url": url,
             "headers": {"Authorization": "Bearer ${" + token_env + "}"}}
    return json.dumps({"mcpServers": {"lalc": entry}}, indent=2, ensure_ascii=False) + "\n"
