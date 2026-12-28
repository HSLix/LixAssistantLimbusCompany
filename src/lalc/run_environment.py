"""仅采集排查显示、识别和输入问题需要的字段，不读取完整系统报告。"""
import ctypes
import os
import re
import sys
import threading
from importlib.metadata import version
from contextlib import suppress


def _hardware():
    """Windows 设备类只读取显卡说明、显存与驱动版本，不输出注册表路径。"""
    import winreg
    result = {}
    with suppress(OSError):
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            result["cpu"] = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    memory = ctypes.c_ulonglong()
    if ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(memory)):
        result["ram_gib"] = round(memory.value / 1024**2, 1)
    cards = []
    path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as root:
        for i in range(winreg.QueryInfoKey(root)[0]):
            with suppress(OSError):
                name = winreg.EnumKey(root, i)
                if not re.fullmatch(r"\d{4}", name):
                    continue
                with winreg.OpenKey(root, name) as key:
                    card = {"model": winreg.QueryValueEx(key, "DriverDesc")[0],
                            "driver": winreg.QueryValueEx(key, "DriverVersion")[0]}
                    with suppress(OSError, TypeError):
                        card["memory_mib"] = winreg.QueryValueEx(key, "HardwareInformation.qwMemorySize")[0] // 2**20
                    cards.append(card)
    return {**result, "display_adapters": cards}


def _screens():
    """保留显示器布局和缩放，不包含设备名。"""
    from ctypes import wintypes as wt
    output = []
    callback = ctypes.WINFUNCTYPE(wt.BOOL, wt.HANDLE, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)

    @callback
    def visit(handle, dc, bounds, data):
        r = bounds.contents
        row = {"x": r.left, "y": r.top, "width": r.right - r.left, "height": r.bottom - r.top}
        output.append(row)
        with suppress(AttributeError, OSError):
            scale = ctypes.c_int()
            if not ctypes.windll.shcore.GetScaleFactorForMonitor(wt.HANDLE(handle), ctypes.byref(scale)):
                row["scale_percent"] = scale.value
        return True

    ctypes.windll.user32.EnumDisplayMonitors(None, None, visit, 0)
    return output


_version_lock = threading.Lock()


def game_identity(root, timeout=.12):
    """有界等待游戏版本读取，避免上次探测仍阻塞时继续创建线程。"""
    from .game_version import observe_game_version
    if not _version_lock.acquire(blocking=False):
        return {}
    values = {}

    def read():
        try:
            data = observe_game_version(root, remember=False)
            for key, pattern in (("game_version", r"[0-9]+[.][0-9]+[.][0-9]+[a-zA-Z0-9.+-]*"),
                                 ("steam_build_id", r"[0-9]+")):
                if re.fullmatch(pattern, str(data.get(key))):
                    values[key] = data[key]
        except Exception:
            pass
        finally:
            _version_lock.release()

    worker = threading.Thread(target=read, name="run-game-version", daemon=True)
    try:
        worker.start()
    except RuntimeError:
        _version_lock.release()
        return {}
    worker.join(timeout)
    return {} if worker.is_alive() else values


def collect(options, trial=False, *, root=None):
    """系统信息只用于诊断，读取失败时保留已获得的字段。"""
    result = {"platform": sys.platform, "bits": ctypes.sizeof(ctypes.c_void_p) * 8,
              "logical_processors": os.cpu_count(), "packaged": bool(getattr(sys, "frozen", False))}
    if options.get("user_enabled") and not trial:
        result["repair"] = "assisted" if options.get("runtime_feedback_enabled") else "automatic"
        if options.get("user_provider") in {"deepseek", "openai-compatible", "llama.cpp", "splash", "codex"}:
            result["provider"] = options["user_provider"]
    with suppress(Exception):
        result["app"] = version("lix-assistant-limbus-company")
    if sys.platform == "win32":
        result["windows_build"] = sys.getwindowsversion().build
        if root is not None:
            with suppress(Exception):
                result.update(game_identity(root))
        with suppress(Exception):
            result["monitors"] = _screens()
        with suppress(Exception):
            result.update(_hardware())
    return result
