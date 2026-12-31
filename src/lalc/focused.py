"""Windows 前台窗口观察与本次运行的内存截图。"""

from __future__ import annotations

import ctypes
import struct
import subprocess
import sys
import time
import zlib
from datetime import UTC, datetime
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable


class WindowError(RuntimeError):
    """目标窗口、焦点或截图不满足安全观察条件。"""

class MissingTargetWindow(WindowError):
    """当前不存在可识别的目标窗口。"""



def window_diagnostics(info):
    """窗口校验使用原始信息，日志只保留可见状态和客户区尺寸。"""
    return {key: info[key] for key in ("valid", "visible", "minimized", "foreground", "width", "height")
            if key in info}


class FocusedAutomationSession:
    """只持有一个目标窗口及其最新有效截图。"""

    def __init__(self, platform: Any, emit: Callable[[str, dict[str, Any]], None]) -> None:
        self.platform = platform
        self.emit = emit
        self.hwnd: int | None = None
        self.process_id: int | None = None
        self.image: bytes | None = None
        self.size: tuple[int, int] | None = None
        self.observation = 0
        self.focus_revision = 0
        self.captured_at: str | None = None
        self.before_check: Callable[[], None] | None = None
        self.before_capture: Callable[[], bool] | None = None

    def connect(self, *, checkpoint: Callable[[], None] | None = None, focus=None) -> dict[str, Any]:
        """唯一匹配后恢复并尝试置前，随后核验真实前台状态。"""

        matches = self.platform.find_windows()
        if not matches:
            raise MissingTargetWindow("Expected one Limbus Company window, found 0.")
        if len(matches) != 1:
            raise WindowError(f"Expected one Limbus Company window, found {len(matches)}.")
        hwnd = matches[0]
        activate = self.platform.focus if focus is None else focus
        if checkpoint is None:
            activate(hwnd)
        else:
            activate(hwnd, checkpoint=checkpoint)
        info = self.platform.window_info(hwnd)
        if not info["valid"] and not self.platform.find_windows():
            raise MissingTargetWindow("Target Window disappeared during connection.")
        self._require_window(info)
        self.hwnd = hwnd
        self.process_id = info["process_id"]
        self.emit("target_window_connected", window_diagnostics(info))
        return info

    def check(self, *, record: bool = True) -> dict[str, Any]:
        """重新核验句柄和焦点，任何失效都会丢弃旧截图。"""

        if self.hwnd is None:
            return self.connect()
        if self.before_check is not None:
            self.before_check()
        info = self.platform.window_info(self.hwnd)
        try:
            self._require_window(info)
            if info["process_id"] != self.process_id:
                raise WindowError("Target Window process changed.")
            if self.size is not None and (info["width"], info["height"]) != self.size:
                raise WindowError("Target Window client area changed since capture.")
        except WindowError as error:
            self.image = None
            self.size = None
            self.emit("target_window_invalid", {"reason": str(error), "hwnd": self.hwnd})
            raise
        if record:
            self.emit("target_window_checked", window_diagnostics(info))
        return info

    @staticmethod
    def _require_window(info: dict[str, Any]) -> None:
        if not info["valid"] or not info["visible"] or info["minimized"]:
            raise WindowError("Target Window is unavailable or minimized.")
        if info["width"] <= 0 or info["height"] <= 0:
            raise WindowError("Target Window client area is empty.")
        if not info["foreground"]:
            raise WindowError(
                f"Target Window is not foreground. target_hwnd={info['hwnd']}, "
                f"foreground_hwnd={info.get('foreground_hwnd', 'unavailable')}, "
                f"title={info['title']!r}."
            )

    def capture(self, *, auto_park_cursor: bool = True) -> dict[str, int]:
        """默认在受监测的控制权内移开鼠标；接管后丢弃本次观察，恢复时重新检测。"""
        if type(auto_park_cursor) is not bool:
            raise ValueError("auto_park_cursor must be a bool")
        if not auto_park_cursor or self.before_capture is not None:
            return self._capture(auto_park_cursor)
        from .control import InputSession
        from .runtime import RunGate
        # 手动截图也监听接管；已有 Run 则复用其输入会话。
        self.image = None
        self.size = None
        self.check()
        hooks = self.before_check, self.before_capture
        inputs = None
        try:
            inputs = InputSession(self, self.platform.create_input_backend(), RunGate(), self.emit)
            # 手动截图保持原有失焦即失败的边界，不在观察途中重新抢焦点。
            self.before_check = inputs.check_ownership
            return self._capture(True)
        finally:
            try:
                if inputs is not None:
                    inputs.close()
            finally:
                self.before_check, self.before_capture = hooks

    def _capture(self, auto_park_cursor: bool) -> dict[str, int]:
        """取得客户区原始图像；焦点变化或鼠标重新进入时从头重试。"""

        self.image = None
        self.size = None
        reentries = 0
        try:
            while True:
                info = self.check()
                revision = self.focus_revision
                if auto_park_cursor:
                    assert self.before_capture is not None
                    parked = self.before_capture()
                    if self.focus_revision != revision:
                        continue
                pixels = self.platform.capture(info["hwnd"], info["width"], info["height"])
                if type(pixels) is not bytes or len(pixels) != info["width"] * info["height"] * 4:
                    raise WindowError("Captured image has an invalid size.")
                # WGC 期间也可能丢失焦点，复核后才公开本次图像。
                current = self.check()
                if (current["width"], current["height"]) != (info["width"], info["height"]):
                    raise WindowError("Target Window client area changed during capture.")
                if self.focus_revision == revision:
                    if auto_park_cursor and parked is not False and self.platform.cursor_position(info["hwnd"])["inside"]:
                        reentries += 1
                        if reentries < 3:
                            continue
                        self.emit("component_log", {
                            "level": "warning", "logical_name": "observe.capture_screen",
                            "message": "Cursor re-entered the game during 3 captures; continuing with possible hover/occlusion.",
                        })
                    break
        except Exception as error:
            self.emit("screenshot_refresh_failed", {"reason": str(error)})
            raise
        self.image = pixels
        self.size = (info["width"], info["height"])
        self.observation += 1
        self.captured_at = datetime.now(UTC).isoformat()
        result = {"observation": self.observation, "width": info["width"], "height": info["height"]}
        self.emit("screenshot_refreshed", result)
        return result

    def save(self, path: Path, *, evidence_id: str | None = None) -> dict[str, Any]:
        """保存当前帧；Run 诊断可选 AVIF，素材及现场截图仍用无损 PNG。"""

        observation = self.observation
        self.check()
        if evidence_id is not None and observation != self.observation:
            raise WindowError("Screenshot changed while preparing evidence; retry with the new observation.")
        if self.image is None or self.size is None:
            raise WindowError("No current screenshot to save.")
        width, height = self.size
        if path.suffix == ".avif":
            from io import BytesIO
            from PIL import Image
            output = BytesIO()
            Image.frombytes("RGB", self.size, self.image, "raw", "BGRX").save(
                output, format="AVIF", quality=65, speed=8)
            content = output.getvalue()
        else:
            rgb = bytearray(width * height * 3)
            rgb[0::3], rgb[1::3], rgb[2::3] = self.image[2::4], self.image[1::4], self.image[0::4]
            row_size = width * 3
            pixels = b"".join(b"\0" + rgb[start:start + row_size] for start in range(0, len(rgb), row_size))

            def chunk(kind: bytes, data: bytes) -> bytes:
                return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

            content = (b"\x89PNG\r\n\x1a\n"
                       + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                       + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))
        path.parent.mkdir(parents=True, exist_ok=True)
        result = {"observation": self.observation, "path": str(path), "width": width, "height": height}
        if evidence_id is not None:
            result["evidence_id"] = evidence_id
        try:
            path.write_bytes(content)
            self.emit("screenshot_saved", result)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return result


class WindowsGameProcess:
    """持有已核验游戏进程的句柄，避免 PID 重用造成误判或误杀。"""

    def __init__(self, platform, pid: int) -> None:
        self.kernel32 = platform.kernel32
        self.pid = pid
        self.handle = self.kernel32.OpenProcess(0x101001, False, pid)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(buffer))
            if not self.kernel32.QueryFullProcessImageNameW(self.handle, 0, buffer, ctypes.byref(length)):
                raise ctypes.WinError(ctypes.get_last_error())
            self.path = Path(buffer.value)
            if self.path.name.lower() != platform.EXECUTABLE:
                raise WindowError("Target process is not LimbusCompany.exe.")
        except BaseException:
            self.close()
            raise

    def exited(self) -> bool:
        """零等待查询原进程退出信号，API 失败不得当作退出。"""
        result = self.kernel32.WaitForSingleObject(self.handle, 0)
        if result not in (0, 258):
            raise ctypes.WinError(ctypes.get_last_error())
        return result == 0

    def terminate(self) -> None:
        """只终止持有句柄指向的游戏；调用者仍须确认异步退出完成。"""
        if not self.exited() and not self.kernel32.TerminateProcess(self.handle, 1):
            if not self.exited():
                raise ctypes.WinError(ctypes.get_last_error())

    def close(self) -> None:
        if self.handle:
            self.kernel32.CloseHandle(self.handle)
            self.handle = None


class WindowsWindowPlatform:
    """用 Win32 管理目标游戏窗口、进程身份并抓取客户区像素。"""

    TITLE = "LimbusCompany"
    CLASS = "UnityWndClass"
    EXECUTABLE = "limbuscompany.exe"
    capture_backend = "WGC"

    def create_input_backend(self):
        """延迟建立只读输入监测；纯连接诊断不安装输入钩子。"""

        from .windows_input import WindowsInputBackend

        return WindowsInputBackend(self)

    def __init__(self, *, checkpoint: Callable[[], None] | None = None) -> None:
        self.checkpoint = checkpoint
        if not hasattr(ctypes, "WinDLL"):
            raise WindowError("Windows observation is available only on Windows.")
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        from .window_capture import WindowCapture, select_backend
        self.capture_backend = select_backend("auto")
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        from weakref import finalize
        self.frames = WindowCapture(self.user32)
        finalize(self, self.frames.close)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._configure()
        self._dpi_awareness()

    def _configure(self) -> None:
        u, k = self.user32, self.kernel32
        u.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM), wintypes.LPARAM]
        u.EnumWindows.restype = wintypes.BOOL
        u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetClassNameW.restype = ctypes.c_int
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetWindowTextW.restype = ctypes.c_int
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        for name in ("IsWindow", "IsWindowVisible", "IsIconic"):
            getattr(u, name).argtypes = [wintypes.HWND]
            getattr(u, name).restype = wintypes.BOOL
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.GetWindowRect.restype = wintypes.BOOL
        u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, wintypes.UINT]
        u.SetWindowPos.restype = wintypes.BOOL
        u.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.GetClientRect.restype = wintypes.BOOL
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.ShowWindow.restype = wintypes.BOOL
        u.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
        u.ShowWindowAsync.restype = wintypes.BOOL
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.SetForegroundWindow.restype = wintypes.BOOL
        u.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        u.AttachThreadInput.restype = wintypes.BOOL
        u.BringWindowToTop.argtypes = [wintypes.HWND]
        u.BringWindowToTop.restype = wintypes.BOOL
        u.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                                  wintypes.UINT, wintypes.UINT]
        u.PeekMessageW.restype = wintypes.BOOL
        k.GetCurrentThreadId.restype = wintypes.DWORD
        u.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        u.ClientToScreen.restype = wintypes.BOOL
        u.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        u.ScreenToClient.restype = wintypes.BOOL
        u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u.GetCursorPos.restype = wintypes.BOOL
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        k.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL
        k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.WaitForSingleObject.restype = wintypes.DWORD
        k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k.TerminateProcess.restype = wintypes.BOOL

        g = self.gdi32
        u.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        u.PrintWindow.restype = wintypes.BOOL
        g.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g.CreateCompatibleDC.restype = wintypes.HDC
        g.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
        g.CreateDIBSection.restype = wintypes.HBITMAP
        g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g.SelectObject.restype = wintypes.HGDIOBJ
        g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g.DeleteObject.restype = wintypes.BOOL
        g.DeleteDC.argtypes = [wintypes.HDC]
        g.DeleteDC.restype = wintypes.BOOL
        g.GdiFlush.restype = wintypes.BOOL

    def _dpi_awareness(self) -> None:
        try:
            self.user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            self.user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
            self.user32.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
            self.user32.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            self.user32.GetAwarenessFromDpiAwarenessContext.restype = ctypes.c_int
            self.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            current = self.user32.GetThreadDpiAwarenessContext()
            if self.user32.GetAwarenessFromDpiAwarenessContext(current) != 2:
                raise WindowError("Per-Monitor DPI awareness is required.")
        except AttributeError as error:
            raise WindowError("Per-Monitor DPI awareness is unavailable.") from error

    def _text(self, hwnd: int, function: Any) -> str:
        buffer = ctypes.create_unicode_buffer(512)
        function(hwnd, buffer, len(buffer))
        return buffer.value

    def _process_path(self, pid: int) -> str:
        handle = self.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return ""
        try:
            buffer = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(buffer))
            if not self.kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)):
                return ""
            return buffer.value
        finally:
            self.kernel32.CloseHandle(handle)

    def _identity(self, hwnd: int) -> tuple[str, str, int, str]:
        pid = wintypes.DWORD()
        self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return (
            self._text(hwnd, self.user32.GetWindowTextW),
            self._text(hwnd, self.user32.GetClassNameW),
            pid.value,
            self._process_path(pid.value),
        )

    def find_windows(self) -> list[int]:
        matches: list[int] = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def visit(hwnd: int, unused: int) -> bool:
            title, window_class, _, process_path = self._identity(hwnd)
            if title == self.TITLE and window_class == self.CLASS and Path(process_path).name.lower() == self.EXECUTABLE:
                matches.append(hwnd)
            return True

        callback = callback_type(visit)
        if not self.user32.EnumWindows(callback, 0):
            raise WindowError("Unable to enumerate Windows desktop windows.")
        return matches

    def find_game_processes(self) -> list[int]:
        """枚举仍可能是游戏的进程，供启动前逐一核验身份。"""
        class ProcessEntry(ctypes.Structure):
            _fields_ = [
                ("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                ("executable", wintypes.WCHAR * 260),
            ]

        kernel = self.kernel32
        snapshot = kernel.CreateToolhelp32Snapshot
        snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        snapshot.restype = wintypes.HANDLE
        first, next_entry = kernel.Process32FirstW, kernel.Process32NextW
        for read in (first, next_entry):
            read.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
            read.restype = wintypes.BOOL
        handle = snapshot(0x00000002, 0)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            entry = ProcessEntry(size=ctypes.sizeof(ProcessEntry))
            read = first
            pids = []
            while read(handle, ctypes.byref(entry)):
                if entry.executable.casefold() == self.EXECUTABLE:
                    pids.append(entry.pid)
                read = next_entry
            if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                raise ctypes.WinError(ctypes.get_last_error())
            return pids
        finally:
            kernel.CloseHandle(handle)

    def window_info(self, hwnd: int) -> dict[str, Any]:
        valid = bool(self.user32.IsWindow(hwnd))
        title, window_class, pid, process_path = self._identity(hwnd) if valid else ("", "", 0, "")
        rect = wintypes.RECT()
        client_ok = valid and bool(self.user32.GetClientRect(hwnd, ctypes.byref(rect)))
        width = rect.right - rect.left if client_ok else 0
        height = rect.bottom - rect.top if client_ok else 0
        identity_ok = title == self.TITLE and window_class == self.CLASS and Path(process_path).name.lower() == self.EXECUTABLE
        foreground_hwnd = self.user32.GetForegroundWindow()
        return {
            "hwnd": int(hwnd), "process_id": pid, "process_path": process_path,
            "title": title, "class": window_class, "valid": valid and identity_ok,
            "visible": bool(self.user32.IsWindowVisible(hwnd)) if valid else False,
            "minimized": bool(self.user32.IsIconic(hwnd)) if valid else False,
            "foreground": foreground_hwnd == hwnd, "foreground_hwnd": foreground_hwnd,
            "width": width, "height": height,
        }

    def resize_client(self, hwnd: int, width: int, height: int) -> dict[str, Any]:
        """只调整客户区物理尺寸，保留窗口位置、层叠顺序及焦点，并核对实际结果。"""
        if any(type(value) is not int or not 0 < value <= 32768 for value in (width, height)):
            raise ValueError("客户区宽高必须为 1–32768 的整数。")
        before = self.window_info(hwnd)
        if not before["valid"] or not before["visible"] or before["minimized"]:
            raise WindowError("窗口无效或已最小化，请先恢复游戏窗口。")
        rect = wintypes.RECT()
        if not self.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            raise ctypes.WinError(ctypes.get_last_error())
        outer_width = width + rect.right - rect.left - before["width"]
        outer_height = height + rect.bottom - rect.top - before["height"]
        if not self.user32.SetWindowPos(hwnd, None, 0, 0, outer_width, outer_height, 0x0016):
            raise ctypes.WinError(ctypes.get_last_error())
        deadline = time.monotonic() + 1.0
        while True:
            if self.checkpoint:
                self.checkpoint()
            after = self.window_info(hwnd)
            if (not after["valid"] or after["minimized"] or after["process_id"] != before["process_id"]):
                raise WindowError("调整尺寸时游戏窗口已失效。")
            if (after["width"], after["height"]) == (width, height):
                return {"before": before, "after": after, "target": {"width": width, "height": height}}
            if time.monotonic() >= deadline:
                raise WindowError(f"窗口尺寸未达到目标 {width} × {height}；实际 {after['width']} × {after['height']} px。")
            time.sleep(.05)

    def open_game_process(self, pid: int) -> WindowsGameProcess:
        """在输入会话生命周期内保留目标进程身份与退出信号。"""
        return WindowsGameProcess(self, pid)

    @staticmethod
    def start_game(executable: Path):
        """以固定可执行文件及其目录启动游戏，不经过 shell。"""
        return subprocess.Popen([str(executable)], cwd=str(executable.parent))

    def request_attached_focus(self, hwnd: int, pid: int, foreground: int) -> bool:
        """子进程内短暂连接当前前台输入队列，并校验目标仍是原游戏窗口。"""
        info = self.window_info(hwnd)
        if not info["valid"] or info["process_id"] != pid:
            return False
        user32 = self.user32
        if user32.GetForegroundWindow() != foreground:
            return False
        thread = user32.GetWindowThreadProcessId(foreground, None)
        if not thread:
            return False
        # 子进程必须先建立自己的消息队列才能连接输入线程。
        user32.PeekMessageW(ctypes.byref(wintypes.MSG()), None, 0, 0, 0)
        current = self.kernel32.GetCurrentThreadId()
        attached = thread != current
        if attached and not user32.AttachThreadInput(thread, current, True):
            return False
        try:
            if user32.GetForegroundWindow() != foreground:
                return False
            user32.BringWindowToTop(hwnd)
            if user32.SetForegroundWindow(hwnd) or user32.GetForegroundWindow() == hwnd:
                return True
            # 前台队列单独连接无效时，在受超时保护的进程里再连接游戏线程。
            target_pid = wintypes.DWORD()
            target = user32.GetWindowThreadProcessId(hwnd, ctypes.byref(target_pid))
            if (not target or target in (thread, current) or target_pid.value != pid
                    or user32.GetForegroundWindow() != foreground
                    or not user32.AttachThreadInput(current, target, True)):
                return False
            try:
                if user32.GetForegroundWindow() != foreground:
                    return False
                user32.BringWindowToTop(hwnd)
                return bool(user32.SetForegroundWindow(hwnd))
            finally:
                user32.AttachThreadInput(current, target, False)
        finally:
            if attached:
                user32.AttachThreadInput(thread, current, False)

    @staticmethod
    def try_attached_focus(hwnd: int, pid: int, foreground: int, still_idle: Callable[[], bool]) -> bool:
        """置前可能卡在外部窗口，父进程只等待短时并能撤销尝试。"""
        if not still_idle():
            return False
        command = [sys.executable]
        if not getattr(sys, "frozen", False):
            command.extend(("-m", "lalc"))
        command.extend(("--focus-worker", str(hwnd), str(pid), str(foreground)))
        try:
            worker = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError:
            return False
        try:
            deadline = time.monotonic() + 2.0
            while still_idle() and time.monotonic() < deadline:
                result = worker.poll()
                if result is not None:
                    return result == 0
                time.sleep(0.02)
            return False
        finally:
            if worker.poll() is None:
                worker.kill()
                try:
                    worker.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass

    def focus(self, hwnd: int, *, checkpoint: Callable[[], None] | None = None,
              max_attempts: int | None = 10,
              on_first_attempt: Callable[[int | None, bool], None] | None = None,
              fallback: Callable[[int], bool] | None = None) -> None:
        """按尝试次数限制置前，检查点内等待用户空闲不消耗次数。"""

        attempts = 0
        next_attempt = time.monotonic()
        last_result = None
        while True:
            if checkpoint is not None:
                checkpoint()
            if self.checkpoint is not None:
                self.checkpoint()
            foreground_hwnd = self.user32.GetForegroundWindow()
            if not self.user32.IsWindow(hwnd):
                raise WindowError(f"Target Window disappeared while waiting for foreground: target_hwnd={hwnd}.")
            minimized = self.user32.IsIconic(hwnd)
            if foreground_hwnd == hwnd and not minimized:
                return
            if time.monotonic() >= next_attempt:
                if max_attempts is not None and attempts >= max_attempts:
                    if fallback is not None:
                        raise WindowError(
                            f"尝试 {attempts} 次仍未能将游戏置前，请切回游戏并检查是否有弹窗遮挡。"
                            f"目标窗口={hwnd}，前台窗口={foreground_hwnd}，最小化={bool(minimized)}。"
                        )
                    raise WindowError(
                        f"Cannot focus Target Window after {max_attempts} attempts at 1-second intervals: "
                        f"target_hwnd={hwnd}, foreground_hwnd={foreground_hwnd}, "
                        f"last_set_foreground_result={last_result}."
                    )
                next_attempt = time.monotonic() + 1.0
                if max_attempts is None or fallback is not None:
                    if minimized:
                        self.user32.ShowWindowAsync(hwnd, 9)  # SW_RESTORE
                elif minimized:
                    self.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                if (fallback is not None and (attempts in (1, 2) or attempts % 5 == 0 and attempts > 0)
                        and foreground_hwnd and foreground_hwnd != hwnd):
                    last_result = fallback(foreground_hwnd)
                else:
                    last_result = bool(self.user32.SetForegroundWindow(hwnd))
                attempts += 1
                if attempts == 1 and on_first_attempt is not None:
                    on_first_attempt(foreground_hwnd, last_result)
            time.sleep(0.02)

    def cursor_position(self, hwnd: int) -> dict[str, Any]:
        """只读转换物理鼠标坐标，不要求或改变前台焦点。"""
        point = wintypes.POINT()
        if not self.user32.GetCursorPos(ctypes.byref(point)) or not self.user32.ScreenToClient(hwnd, ctypes.byref(point)):
            raise WindowError("Cannot read client cursor position") from ctypes.WinError(ctypes.get_last_error())
        info = self.window_info(hwnd)
        return {"x": point.x, "y": point.y,
                "inside": 0 <= point.x < info["width"] and 0 <= point.y < info["height"]}

    def client_to_screen(self, hwnd: int, x: int, y: int) -> tuple[int, int]:
        info = self.window_info(hwnd)
        FocusedAutomationSession._require_window(info)
        if not 0 <= x < info["width"] or not 0 <= y < info["height"]:
            raise WindowError("Client coordinates are outside the Target Window.")
        point = wintypes.POINT(x, y)
        if not self.user32.ClientToScreen(hwnd, ctypes.byref(point)):
            raise WindowError("ClientToScreen failed.") from ctypes.WinError(ctypes.get_last_error())
        return point.x, point.y

    def configure_capture(self, data_root):
        """新任务开始时应用本机设置，已运行的任务不切换截图方式。"""
        from .application_settings import load_application_settings
        from .window_capture import select_backend
        preference = load_application_settings(data_root).get("capture_backend", "auto")
        backend = select_backend(preference)
        if backend != self.capture_backend:
            self.frames.close()
            self.capture_backend = backend

    def capture(self, hwnd: int, width: int, height: int) -> bytes:
        """按句柄截取客户区，允许后台遮挡。输入焦点由调用层单独管理。"""
        if self.capture_backend == "PrintWindow":
            return self._print_window(hwnd, width, height)
        if self.user32.IsIconic(hwnd) or not self.user32.IsWindowVisible(hwnd):
            raise WindowError("WGC 需要游戏窗口保持显示，请勿最小化")
        try:
            return self.frames.read(hwnd, width, height)
        except Exception as exc:
            raise WindowError(f"WGC 截图失败：{exc}") from exc

    def _print_window(self, hwnd: int, width: int, height: int) -> bytes:
        """PrintWindow 到顶部为第一行的 32 位 DIB，返回 BGRA 像素。"""

        class BitmapInfoHeader(ctypes.Structure):
            _fields_ = [
                ("size", wintypes.DWORD), ("width", ctypes.c_long), ("height", ctypes.c_long),
                ("planes", wintypes.WORD), ("bit_count", wintypes.WORD),
                ("compression", wintypes.DWORD), ("image_size", wintypes.DWORD),
                ("x_pixels_per_meter", ctypes.c_long), ("y_pixels_per_meter", ctypes.c_long),
                ("colors_used", wintypes.DWORD), ("colors_important", wintypes.DWORD),
            ]

        header = BitmapInfoHeader(40, width, -height, 1, 32, 0, width * height * 4, 0, 0, 0, 0)
        dc = self.gdi32.CreateCompatibleDC(None)
        if not dc:
            raise WindowError("CreateCompatibleDC failed.")
        bitmap = None
        previous = None
        try:
            pixels = ctypes.c_void_p()
            bitmap = self.gdi32.CreateDIBSection(None, ctypes.byref(header), 0, ctypes.byref(pixels), None, 0)
            if not bitmap or not pixels.value:
                raise WindowError("CreateDIBSection failed.")
            previous = self.gdi32.SelectObject(dc, bitmap)
            if not previous:
                raise WindowError("SelectObject failed.")
            if not self.user32.PrintWindow(hwnd, dc, 0x00000003):
                raise WindowError("PrintWindow failed.")
            if not self.gdi32.GdiFlush():
                raise WindowError("GdiFlush failed.")
            return ctypes.string_at(pixels, width * height * 4)
        finally:
            if previous:
                self.gdi32.SelectObject(dc, previous)
            if bitmap:
                self.gdi32.DeleteObject(bitmap)
            self.gdi32.DeleteDC(dc)
