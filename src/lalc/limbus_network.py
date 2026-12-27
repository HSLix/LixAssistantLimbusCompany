"""受用户扩展页授权的 Windows 游戏网络优选。"""

from __future__ import annotations

import json
import hashlib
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
BABEL_SHA256 = "645af166ada9a568d740e8dfa781f1d07de75ea1be6475376754a092d9a4c859"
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


def _enabled(data_root: Path, *, manual=False) -> bool:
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
            and (manual or UserSettings(data_root).task_setting(TASK_ID)["enabled"]))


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
        elif target not in ({"status": "preserved", "reason": "no_usable_address"},
                            {"status": "preserved", "reason": "no_better_address"},
                            {"status": "preserved", "reason": "current_usable"}):
            raise ValueError("Invalid network helper target state")
    no_better = any(target.get("reason") in {"no_better_address", "current_usable"} for target in targets.values())
    expected = ("unchanged" if not applied and no_better else "failed" if not applied
                else "applied" if applied == len(TARGETS) else "partially_applied")
    if status != expected or reason != ("no_usable_address" if expected == "failed" else None):
        raise ValueError("Inconsistent network helper status")
    return result


def optimize_limbus_network(data_root: Path, gate, *, log=None, manual=False) -> dict[str, Any]:
    """在当前运行的取消边界内调用固定安装位置的辅助程序。"""
    try:
        allowed = _enabled(data_root, manual=True) if manual else _enabled(data_root)
    except (OSError, ValueError, SyntaxError):
        allowed = False
    if not allowed:
        return {"status": "no_permission", "reason": "page_not_authorized", "targets": {}}
    if sys.platform != "win32":
        return {"status": "failed", "reason": "unsupported_platform", "targets": {}}

    def report(message, level="info"):
        if log is not None:
            log(message, level=level)

    started = time.monotonic()
    next_progress = started + 30
    progress = "测速中，等待助手报告进度"
    report("网络优选：开始查找节点，候选搜索限时 60 秒；找到可用节点后将提前停止。")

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
                offset = 0
                pending = b""
                download_summary = None

                def read_diagnostics():
                    nonlocal offset, pending, progress, download_summary
                    with errors.open("rb") as source:
                        source.seek(offset)
                        chunk = source.read()
                        offset = source.tell()
                    pending += chunk
                    lines = pending.split(b"\n")
                    pending = lines.pop()
                    for line in lines:
                        text = line.decode("utf-8", errors="replace").strip()
                        if not text:
                            continue
                        if text.startswith("LALC_EVENT "):
                            try:
                                event = json.loads(text[len("LALC_EVENT "):])
                                if event.get("type") == "progress" and isinstance(event.get("message"), str):
                                    progress = event["message"]
                                elif event.get("type") == "download_summary" and isinstance(event.get("message"), str):
                                    download_summary = event["message"]
                                elif event.get("type") in ("info", "warning") and isinstance(event.get("message"), str):
                                    report("网络优选：" + event["message"], event["type"])
                                elif event.get("type") == "debug" and isinstance(event.get("message"), str):
                                    report("网络优选：" + event["message"], "debug")
                                else:
                                    report("网络优选：" + text, "debug")
                            except (ValueError, AttributeError):
                                report("网络优选：" + text, "debug")
                        else:
                            report("网络优选：" + text, "debug")

                try:
                    while process.poll() is None and not gate.stopped:
                        read_diagnostics()
                        now = time.monotonic()
                        if now >= next_progress:
                            report(f"网络优选：{progress}，已用时 {int(now - started)} 秒。")
                            next_progress = now + 30
                        time.sleep(0.05)
                finally:
                    # 关闭 stdin 通知助手取消测速及其子进程，再等待它离开写入边界。
                    process.stdin.close()
                code = process.wait()
                read_diagnostics()
                if pending.strip():
                    report("网络优选：" + pending.decode("utf-8", errors="replace").strip(), "debug")
                if gate.stopped and code != 0:
                    report("网络优选：已取消。", "warning")
                    raise UserInterruption()
                if code != 0:
                    report(f"网络优选：助手退出失败（{code}）。", "warning")
                    return {"status": "failed", "reason": "helper_failed", "targets": {}}
                stdout.seek(0)
                result = _helper_result(stdout.read(8192).decode("utf-8"))
                labels = {"download_cdn": "下载节点", "game_api": "游戏接口", "notice_api": "公告接口"}
                states = {"updated": "已更新", "unchanged": "未变化", "preserved": "保留原设置"}
                details = []
                for key, value in result["targets"].items():
                    if key == "download_cdn" and value.get("reason") == "current_usable":
                        state = "当前地址已验证可用" + (f"（{download_summary}）" if download_summary else "")
                    else:
                        state = download_summary if key == "download_cdn" and download_summary else states[value["status"]]
                    details.append(f"{labels[key]}{state}")
                report(f"网络优选：{'，'.join(details) or result['reason']}，已用时 {int(time.monotonic() - started)} 秒。",
                       "info" if result["status"] in ("applied", "unchanged") else "warning")
                return result
    except (OSError, ValueError):
        return {"status": "failed", "reason": "helper_failed", "targets": {}}
