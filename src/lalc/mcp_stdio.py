"""把客户端的 stdio 消息转给当前 GUI 持有的 MCP 工作台。"""

import http.client
import json
import sys


def gui_endpoint():
    """从同用户的 GUI 本地通道读取本次连接凭据，不访问工作台文件。"""
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtNetwork import QLocalSocket
    from .gui_instance import GuiInstance

    app = QCoreApplication.instance() or QCoreApplication([])
    socket = QLocalSocket(app)
    socket.connectToServer(GuiInstance().name)
    try:
        if socket.waitForConnected(2000):
            socket.write(b"mcp-stdio\n")
            socket.flush()
            while not socket.canReadLine() and socket.waitForReadyRead(2000):
                pass
            if socket.canReadLine():
                return json.loads(bytes(socket.readLine(1024)))
    finally:
        socket.abort()
        socket.deleteLater()
    return None


def main():
    """仅转发 MCP 协议；错误走 stderr，连接凭据不输出。"""
    endpoint = gui_endpoint()
    if not endpoint:
        print("请打开 LALC 开发者面板并启用本机 stdio。", file=sys.stderr)
        return 1
    connection = http.client.HTTPConnection("127.0.0.1", endpoint["port"], timeout=120)
    # 工具发现和实际调用之间可能超过服务端的空闲超时。
    headers = {"Authorization": "Bearer " + endpoint["token"],
               "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "Connection": "close"}
    try:
        for line in sys.stdin.buffer:
            message = json.loads(line)
            if not isinstance(message, dict):
                raise ValueError("需要一条 JSON-RPC 消息。")
            connection.request("POST", "/mcp", body=line, headers=headers)
            response = connection.getresponse()
            content = response.read()
            if session_id := response.getheader("Mcp-Session-Id"):
                headers["Mcp-Session-Id"] = session_id
            if response.status not in {200, 202}:
                print("LALC 拒绝 stdio 请求，请检查当前 MCP 开关并重新连接。", file=sys.stderr)
                return 1
            if content:
                reply = json.loads(content)
                sys.stdout.buffer.write(json.dumps(reply, ensure_ascii=True).encode() + b"\n")
                sys.stdout.buffer.flush()
                if message.get("method") == "initialize":
                    version = reply.get("result", {}).get("protocolVersion")
                    if version:
                        headers["MCP-Protocol-Version"] = version
    except (OSError, ValueError, http.client.HTTPException):
        print("LALC stdio 连接已中断或收到无效消息。", file=sys.stderr)
        return 1
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
