"""独立的本机心跳管道。只交换存活信号，业务消息不能延长输入许可。"""

import ctypes
from ctypes import wintypes
import logging
import threading
import time
import uuid

from PySide6.QtNetwork import QLocalServer, QLocalSocket

from .child_agent import peer_session
from .focused import WindowError


PREFIX = "lalc-pulse-"


def valid_pipe_name(name):
    """只连接本次握手约定的本机随机管道名。"""
    return (isinstance(name, str) and name.startswith(PREFIX) and len(name) == len(PREFIX) + 32
            and all(ch in "0123456789abcdef" for ch in name[len(PREFIX):]))


def peer_pid(socket, *, client):
    """直接读取管道对端 PID，无需访问管理员进程。"""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    query = kernel.GetNamedPipeClientProcessId if client else kernel.GetNamedPipeServerProcessId
    pid = wintypes.ULONG()
    if not query(wintypes.HANDLE(socket.socketDescriptor()), ctypes.byref(pid)) or not pid.value:
        raise WindowError("无法核对心跳管道进程")
    return pid.value


class Heartbeat(threading.Thread):
    """两端各自在线程内创建、使用、销毁管道，不依赖 Qt 主事件循环。"""

    def __init__(self, control, sid, *, name=None, on_pulse=None, on_loss=None):
        super().__init__(name="lalc-heartbeat", daemon=True)
        self.host = name is None
        self.pipe = PREFIX + uuid.uuid4().hex if self.host else name
        self.pid = peer_pid(control, client=self.host)
        self.sid = sid
        self.on_pulse = on_pulse
        self.on_loss = on_loss
        self.stopping = threading.Event()
        self.listening = threading.Event()
        self.connected = threading.Event()
        self.failure = ""
        self.count = 0

    def begin(self):
        """父端先监听，子端收到第一条独立心跳后才可处理业务。"""
        self.start()
        ready = self.listening if self.host else self.connected
        if not ready.wait(3) or self.failure:
            self.close()
            raise WindowError(self.failure or "心跳通道建立超时")
        return self

    def close(self):
        self.stopping.set()
        self.join()

    def run(self):
        server = sock = None
        try:
            if self.host:
                server = QLocalServer()
                server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
                if not server.listen(self.pipe):
                    raise WindowError(server.errorString())
                self.listening.set()
                until = time.monotonic() + 6
                while not self.stopping.is_set():
                    server.waitForNewConnection(2)
                    if server.hasPendingConnections():
                        sock = server.nextPendingConnection()
                        break
                    self.stopping.wait(.02)
                    if time.monotonic() >= until:
                        raise WindowError("等待代理心跳连接超时")
                if self.stopping.is_set():
                    return
            else:
                sock = QLocalSocket()
                sock.connectToServer(self.pipe)
                if not sock.waitForConnected(2000):
                    raise WindowError(sock.errorString())
            if (peer_session(sock, client=self.host) != self.sid
                    or peer_pid(sock, client=self.host) != self.pid):
                raise WindowError("心跳管道与控制管道对端不一致")
            self.exchange(sock)
        except Exception as exc:
            if not self.stopping.is_set():
                self.failure = str(exc) or "心跳异常"
                if self.on_loss:
                    self.on_loss()
                logging.getLogger(__name__).warning("会话 %s 心跳中断：%s", self.sid, self.failure)
        finally:
            if sock is not None:
                sock.abort()
            if server is not None:
                server.close()
            self.listening.set()
            self.connected.set()

    def exchange(self, sock):
        """每 500 毫秒互发一次，超期后拒绝迟到的数据。"""
        sock.setReadBufferSize(32)
        timeout = 6 if self.host else 5
        deadline = time.monotonic() + timeout
        next_send = 0
        while not self.stopping.is_set():
            now = time.monotonic()
            if now >= deadline:
                raise WindowError("心跳超时")
            if sock.state() != QLocalSocket.LocalSocketState.ConnectedState:
                raise WindowError("心跳管道已关闭")
            if now >= next_send:
                if sock.write(b"H") != 1:
                    raise WindowError("心跳发送失败")
                sock.flush()
                next_send = now + .5
            # PySide 的阻塞等待可能持有 GIL，主要等待交给可中断的 Event。
            if not sock.bytesAvailable() and not sock.waitForReadyRead(2):
                self.stopping.wait(.04)
                continue
            data = bytes(sock.readAll())
            now = time.monotonic()
            if now >= deadline or not data or data.strip(b"H"):
                raise WindowError("心跳过期或无效")
            deadline = now + timeout
            if self.on_pulse:
                self.on_pulse(deadline)
            self.count += 1
            self.connected.set()
