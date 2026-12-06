"""受用户扩展页授权的 Windows 游戏网络优选。"""

from __future__ import annotations

import json
import hashlib
import logging
from contextlib import ExitStack
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid
import zipfile
from typing import Any

from .file_content import FileContent
from .page_packages import PageSnapshot, page_entry, real_directory, _relative
from .process_lock import ProcessLock
from .runtime import UserInterruption
from .work_files import WorkDirectory


PAGE_FILENAME = "limbus_network.py"
PAGE_ID = "limbus.network"
TASK_ID = "limbus.network"
HELPER_DIRECTORY = "babel"
HELPER_EXE = "LALC.BabelHelper.exe"
BABEL_SHA256 = "b39d671f54e70169b9e9bbbcdec96f6912a8e522300c80d3f75dd4f7e37be524"
BABEL_ARCHIVE = Path(__file__).resolve().parents[2] / "babel_resources/lalcbabel-win-x64.zip"
SOURCE_WORK = Path(__file__).resolve().parents[2] / "work"
TARGETS = {"download_cdn", "game_api", "notice_api"}


def extract_helper(archive: Path, destination: Path, expected_sha256: str) -> None:
    """校验固定归档及全部路径后解压助手，不接受链接或重复路径。"""
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected_sha256:
            raise ValueError("LLC_BABEL ZIP 摘要不符。")
    with zipfile.ZipFile(archive) as bundle:
        names = set()
        for item in bundle.infolist():
            parts = _relative(item.filename.rstrip("/") if item.is_dir() else item.filename)
            path = "/".join(parts).casefold()
            if (item.orig_filename != item.filename or path in names
                    or item.external_attr >> 16 & 0o170000 == 0o120000):
                raise ValueError(f"Unsafe LLC_BABEL archive path: {item.filename}")
            names.add(path)
        required = {HELPER_EXE, "CFST/cfst.exe", "CFST/ip.txt", "licenses/UPSTREAM.txt"}
        if not required <= {item.filename for item in bundle.infolist() if not item.is_dir()}:
            raise ValueError("LLC_BABEL ZIP 缺少助手、测速数据或来源记录。")
        bundle.extractall(destination)


def _enabled(data_root: Path) -> bool:
    """核对已安装页面的声明和最新本机设置，不执行页面源码。"""
    from .sharing import installed_page, page_declarations
    from .user_pages import PageAvailability, UserSettings

    if not PageAvailability(data_root).enabled(PAGE_FILENAME):
        return False
    entry = page_entry(installed_page(data_root, PAGE_FILENAME))
    page = PageSnapshot({"page.py": FileContent.from_path(entry)})
    declarations = page_declarations(page)
    return (declarations.get("PAGE_ID") == PAGE_ID
            and any(task["id"] == TASK_ID and not task["show_task_count"]
                    for task in declarations.get("TASKS", []))
            and UserSettings(data_root).task_setting(TASK_ID)["enabled"])


def _helper_result(stdout: str) -> dict[str, Any]:
    """校验辅助程序的单行 JSON 及目标状态之间的一致性。"""
    result = json.loads(stdout)
    if type(result) is not dict or result.keys() != {"status", "reason", "targets"}:
        raise ValueError("Invalid network helper response")
    status, reason, targets = result["status"], result["reason"], result["targets"]
    if status == "failed" and reason in ("hosts_write_failed", "unsupported_platform") and targets == {}:
        return result
    if type(targets) is not dict or targets.keys() != TARGETS:
        raise ValueError("Invalid network helper targets")
    applied = 0
    for target in targets.values():
        if target in ({"status": "updated"}, {"status": "unchanged"}):
            applied += 1
        elif target != {"status": "preserved", "reason": "no_usable_address"}:
            raise ValueError("Invalid network helper target state")
    expected = ("failed" if not applied else "applied" if applied == len(TARGETS) else "partially_applied")
    if status != expected or reason != ("no_usable_address" if not applied else None):
        raise ValueError("Inconsistent network helper status")
    return result


def optimize_limbus_network(data_root: Path, gate) -> dict[str, Any]:
    """在当前运行的取消边界内调用固定安装位置的辅助程序。"""
    try:
        allowed = _enabled(data_root)
    except (OSError, ValueError, SyntaxError):
        allowed = False
    if not allowed:
        return {"status": "no_permission", "reason": "page_not_authorized", "targets": {}}
    if sys.platform != "win32":
        return {"status": "failed", "reason": "unsupported_platform", "targets": {}}

    helper = Path(sys.executable).absolute().parent / HELPER_DIRECTORY / HELPER_EXE
    if (getattr(sys, "frozen", False) and (not helper.is_file() or helper.is_symlink()
            or helper.parent.is_symlink() or helper.parent.is_junction())):
        return {"status": "failed", "reason": "helper_unavailable", "targets": {}}

    try:
        root = data_root / "work"
        root.mkdir(parents=True, exist_ok=True)
        gate.checkpoint()
        with ExitStack() as stack:
            work = stack.enter_context(WorkDirectory(dir=root, prefix="limbus-network-"))
            if not getattr(sys, "frozen", False):
                try:
                    source_work = real_directory(SOURCE_WORK)
                    source_work.mkdir(parents=True, exist_ok=True)
                    stack.enter_context(ProcessLock("limbus-network-helper:" + str(source_work), blocking=True))
                    destination = real_directory(source_work / HELPER_DIRECTORY)
                    with WorkDirectory(dir=source_work, prefix="babel-stage-") as stage:
                        staged = Path(stage) / HELPER_DIRECTORY
                        extract_helper(BABEL_ARCHIVE, staged, BABEL_SHA256)
                        gate.checkpoint()
                        backup = source_work / f"babel-backup-{uuid.uuid4()}"
                        if destination.exists():
                            destination.rename(backup)
                        try:
                            staged.rename(destination)
                        except BaseException:
                            if backup.exists():
                                backup.rename(destination)
                            raise
                        if backup.exists():
                            shutil.rmtree(backup)
                except (OSError, ValueError, zipfile.BadZipFile):
                    return {"status": "failed", "reason": "helper_unavailable", "targets": {}}
                helper = destination / HELPER_EXE
                gate.checkpoint()
            output = Path(work) / "result.json"
            errors = Path(work) / "diagnostics.txt"
            with output.open("x+b") as stdout, errors.open("x+b") as stderr, subprocess.Popen(
                [str(helper), "--optimize", work], cwd=helper.parent,
                stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ) as process:
                assert process.stdin is not None
                try:
                    while process.poll() is None and not gate.stopped:
                        time.sleep(0.05)
                finally:
                    # 关闭 stdin 通知助手取消测速及其子进程，再等待它离开写入边界。
                    process.stdin.close()
                code = process.wait()
                stderr.seek(0)
                diagnostic = stderr.read(4096).decode("utf-8", errors="replace").strip()
                if diagnostic:
                    logging.getLogger(__name__).debug("LLC_BABEL: %s", diagnostic)
                if gate.stopped and code != 0:
                    raise UserInterruption()
                if code != 0:
                    return {"status": "failed", "reason": "helper_failed", "targets": {}}
                stdout.seek(0)
                return _helper_result(stdout.read(8192).decode("utf-8"))
    except (OSError, ValueError):
        return {"status": "failed", "reason": "helper_failed", "targets": {}}
