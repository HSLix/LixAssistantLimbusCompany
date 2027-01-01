"""交互层与进程最外层共用的错误文本和持久日志。"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

FATAL_MESSAGE = (
    "程序出现致命错误，无法继续运行。\n"
    "以下是可报告给开发者的原始错误信息，可以直接复制。\n\n"
    "A fatal error occurred. The application cannot continue.\n"
    "You can copy the original error information below and report it to the developer."
)


class DailyHandler(logging.Handler):
    """主程序和子代理逐条追加，跨午夜无需重命名其他进程打开的文件。"""

    def __init__(self, root):
        super().__init__()
        self.root = root
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s pid=%(process)d %(name)s %(message)s"))

    def emit(self, record):
        try:
            append_daily(self.root, self.format(record), datetime.fromtimestamp(record.created))
        except Exception:
            self.handleError(record)


def append_daily(root, message, when):
    """同一用户的进程串行追加完整消息，包括多行异常。"""
    from .process_lock import ProcessLock
    folder = root / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"lalc-{when.date()}.log"
    with ProcessLock("daily-log", blocking=True):
        if path.is_symlink() or folder.is_symlink() or folder.is_junction():
            raise OSError("Unsafe log path")
        with path.open("a", encoding="utf-8", errors="backslashreplace") as stream:
            stream.write(message.rstrip("\n") + "\n")
    return path


def configure_logging(data_root: Path) -> None:
    """GUI、CLI 与子会话共用每日文件。"""
    logger = logging.getLogger("lalc")
    for handler in list(logger.handlers):
        if handler.name == "lalc-file":
            if isinstance(handler, DailyHandler) and handler.root == data_root:
                return
            logger.removeHandler(handler)
            handler.close()
    handler = DailyHandler(data_root)
    handler.set_name("lalc-file")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def result_diagnostics(result: dict) -> str:
    """完整展示串联失败，包含原任务结果、清理错误和 Plan 条目。"""

    parts = []
    if result.get("previous_result"):
        parts.append(result_diagnostics(result["previous_result"]))
    for error in result.get("fatal_errors", []):
        parts.append(error.get("traceback", error.get("failure_message", "")))
    diagnostic = result.get("traceback") or result.get("failure_message") or result.get("reason", "")
    if diagnostic and diagnostic not in parts:
        parts.append(diagnostic)
    for item in result.get("items", []):
        if item.get("result") == "failure":
            parts.append(result_diagnostics(item))
    for error in result.get("errors", []):
        parts.append(error.get("traceback") or error.get("message", str(error)))
    return "\n".join(part for part in parts if part)
