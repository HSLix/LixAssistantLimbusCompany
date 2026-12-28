"""向唯一 GUI 服务转交窗口和定时序列请求。"""

from __future__ import annotations

import getpass
import hashlib
import json
from pathlib import Path

from PySide6.QtNetwork import QLocalServer, QLocalSocket
from .process_lock import ProcessLock


class GuiInstance:
    """以操作系统锁裁决启动竞争，以用户私有本地通道唤起窗口。"""

    def __init__(self):
        self.lock = ProcessLock("gui")
        self.name = "lalc-gui-" + hashlib.sha256(f"{Path.home()}:{getpass.getuser()}".encode()).hexdigest()[:20]
        self.server = None
        self.sockets = set()

    def forward(self, developer: bool, scheduled=None) -> bool:
        """现有实例正在初始化时短暂等待，不允许竞争者另建服务。"""
        try:
            self.lock.acquire()
            return False
        except OSError:
            from PySide6.QtCore import QThread
            for _ in range(240 if scheduled else 40):
                socket = QLocalSocket()
                socket.connectToServer(self.name)
                if socket.waitForConnected(100):
                    command = b"developer\n" if developer else b"user\n"
                    if scheduled:
                        command = f"schedule {scheduled}\n".encode("ascii")
                    socket.write(command)
                    if not socket.waitForBytesWritten(1000):
                        raise RuntimeError("无法向已有应用转交窗口请求。")
                    if not socket.waitForReadyRead(15000 if scheduled else 2000) or bytes(socket.readAll()) != b"ok\n":
                        raise RuntimeError("已有应用未确认窗口请求。")
                    socket.disconnectFromServer()
                    return True
                QThread.msleep(50)
            raise RuntimeError("已有 LALC 实例未响应，请检查其启动或退出状态。")

    def listen(self, open_window, stdio_endpoint=None, schedule=None):
        """只有启动锁拥有者可清理旧通道并接受窗口唤起请求。"""
        self.server = QLocalServer()
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        QLocalServer.removeServer(self.name)
        if not self.server.listen(self.name):
            self.lock.release()
            raise RuntimeError(self.server.errorString())
        def accept():
            while self.server.hasPendingConnections():
                socket = self.server.nextPendingConnection()
                self.sockets.add(socket)
                def read(socket=socket):
                    if not socket.canReadLine():
                        return
                    command = bytes(socket.readLine(64))
                    if command in {b"developer\n", b"user\n"} or (schedule and command.startswith(b"schedule ")):
                        try:
                            if command.startswith(b"schedule "):
                                schedule(command[9:].removesuffix(b"\n").decode("ascii"))
                            else:
                                open_window(command == b"developer\n")
                        except Exception:
                            socket.write(b"rejected\n")
                        else:
                            socket.write(b"ok\n")
                        socket.flush()
                    elif command == b"mcp-stdio\n" and stdio_endpoint is not None:
                        socket.write(json.dumps(stdio_endpoint()).encode() + b"\n")
                        socket.flush()
                    socket.disconnectFromServer()
                socket.readyRead.connect(read)
                def discard(socket=socket):
                    self.sockets.discard(socket)
                    socket.deleteLater()
                socket.disconnected.connect(discard)
                read()
        self.server.newConnection.connect(accept)

    def close(self):
        if self.server is not None:
            self.server.close()
        for socket in list(self.sockets):
            socket.abort()
        self.lock.release()
