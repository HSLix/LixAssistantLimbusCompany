"""在父桌面运行 python scripts/probe_child_session.py，只查询会话和进程，不启动游戏或发送输入。"""

import ctypes
from ctypes import wintypes
import json
import os
import sys


def inspect_sessions():
    """比较当前桌面、子会话、Steam 与游戏所在会话，无法确认隔离时不报告就绪。"""
    if sys.platform != "win32":
        raise RuntimeError("仅支持 Windows")
    class Process(ctypes.Structure):
        """WTSEnumerateProcessesW 返回的进程条目。"""
        _fields_ = [("session", wintypes.DWORD), ("pid", wintypes.DWORD),
                    ("name", wintypes.LPWSTR), ("sid", ctypes.c_void_p)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    enabled = wintypes.BOOL()
    if not wts.WTSIsChildSessionsEnabled(ctypes.byref(enabled)):
        raise ctypes.WinError(ctypes.get_last_error())
    child = wintypes.DWORD()
    found = wts.WTSGetChildSessionId(ctypes.byref(child))
    error = None if found else ctypes.get_last_error()
    child_id = child.value if found and child.value not in (0, 0xffffffff) else None

    def session(pid):
        result = wintypes.DWORD()
        if kernel.ProcessIdToSessionId(pid, ctypes.byref(result)):
            return result.value
        return None

    parent = session(os.getpid())
    processes = {"steam.exe": [], "limbuscompany.exe": []}
    entries = ctypes.POINTER(Process)()
    count = wintypes.DWORD()
    if not wts.WTSEnumerateProcessesW(None, 0, 1, ctypes.byref(entries), ctypes.byref(count)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        for index in range(count.value):
            proc = entries[index]
            name = (proc.name or "").lower()
            if name in processes:
                processes[name].append(proc.session)
    finally:
        wts.WTSFreeMemory(entries)
    return {"enabled": bool(enabled.value), "parent": parent, "child": child_id,
            "query_error": error, "process_sessions": processes,
            "game_in_child": bool(enabled.value and parent is not None and child_id is not None
                                  and child_id != parent and processes["limbuscompany.exe"] == [child_id])}


if __name__ == "__main__":
    print(json.dumps(inspect_sessions(), indent=2))
