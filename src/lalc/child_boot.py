"""无控制台启动子会话代理，记录实际会话及启动失败阶段。"""

import ctypes
import logging
import os
from pathlib import Path
import sys


def start_agent(expected=None):
    """记录代理启动阶段，手动连接失败时在子桌面显示原因。"""
    if sys.stdout is None or sys.stderr is None:
        sink = open(os.devnull, "w", encoding="utf-8")
        sys.stdout = sys.stdout or sink
        sys.stderr = sys.stderr or sink
    sid = ctypes.c_ulong()
    if not ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
        raise ctypes.WinError()
    from .errors import configure_logging
    configure_logging(Path(os.environ["LOCALAPPDATA"]) / "LALC")
    logger = logging.getLogger("lalc.child_boot")
    logger.info("启动代理，实际会话=%s，目标会话=%s", sid.value, expected)
    try:
        from .child_agent import run_agent
        run_agent(expected)
    except Exception as exc:
        logger.exception("代理启动或运行失败")
        if expected is None:
            ctypes.windll.user32.MessageBoxW(None, f"会话 {sid.value} · {exc}", "LALC 子会话代理", 0x10)
        return 1
    return 0
