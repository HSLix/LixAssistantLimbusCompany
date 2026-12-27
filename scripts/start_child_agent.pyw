"""无控制台启动子会话代理，记录实际会话及启动失败阶段。"""

import ctypes
import logging
import os
from pathlib import Path
import sys


def main():
    """在加载 GUI 和业务依赖之前记录启动位置，不记录登录参数或任务内容。"""
    root = Path(__file__).resolve().parents[1]
    os.chdir(root)
    sys.path.insert(0, str(root / "src"))
    if sys.stdout is None or sys.stderr is None:
        sink = open(os.devnull, "w", encoding="utf-8")
        sys.stdout = sys.stdout or sink
        sys.stderr = sys.stderr or sink
    sid = ctypes.c_ulong()
    if not ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
        raise ctypes.WinError()
    expected = int(sys.argv[1]) if len(sys.argv) > 1 else None
    log = Path(os.environ["LOCALAPPDATA"]) / "LALC" / "logs" / "child-agent.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=log, encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s pid=%(process)d %(message)s")
    logger = logging.getLogger("lalc.child_boot")
    logger.info("启动代理，实际会话=%s，目标会话=%s", sid.value, expected)
    try:
        from lalc.child_agent import run_agent
        run_agent(expected)
    except Exception as exc:
        logger.exception("代理启动或运行失败")
        if expected is None:
            ctypes.windll.user32.MessageBoxW(None, f"会话 {sid.value} · {exc}", "LALC 子会话代理", 0x10)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
