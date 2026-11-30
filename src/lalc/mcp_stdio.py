"""stdio 传输入口：本地 MCP 客户端（Claude Code、Cursor、VS Code、Continue、pi 等）直接 spawn。

与 HTTP 通道共用同一个 Server、tool_catalog 与 call_tool 逻辑（见 mcp_server.make_server），
不复制任何工具实现。认证分层：

- stdio 没有传输层凭据，信任来源是「本地用户亲自启动了这个进程」；
- 该信任只放宽「必须先开启回环 HTTP 服务」这一传输前提，不放宽任何执行门：
  不带 --allow-local-control 时只能读 mcp_status，控制权仍需人工显式授权
  （见 remote_mcp.RemoteWorkbench.allow_stdio），mcp_acquire 的单控制者、
  游戏锁与 UUID 幂等全部保留。
- stdout 专供 MCP 协议帧，本模块不向 stdout 打印任何日志。
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path


async def serve(remote):
    """在当前进程的 stdio 上服务 MCP，直到客户端断开。"""
    from mcp.server.stdio import stdio_server
    from .mcp_server import make_server
    server = make_server(remote, local_stdio=True)
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main(argv=None):
    """解析参数、构造本进程独占的 RemoteWorkbench，然后阻塞在 stdio 上。"""
    parser = argparse.ArgumentParser(prog="lalc-mcp-stdio", description="LALC MCP stdio server（本地客户端 spawn 入口）")
    parser.add_argument("--data-root", type=Path, default=None, help="LALC 数据目录；缺省用应用默认位置")
    parser.add_argument("--allow-local-control", action="store_true",
                        help="本地人工授权远程控制（等价于 GUI 里开启 MCP 控制）；缺省只允许读 mcp_status")
    args = parser.parse_args(argv)
    from .application import ApplicationService, default_data_root
    service = ApplicationService(args.data_root or default_data_root())
    remote = service.remote_mcp
    remote.local_stdio = True
    if args.allow_local_control:
        remote.allow_stdio()
    asyncio.run(serve(remote))


if __name__ == "__main__":
    main()
