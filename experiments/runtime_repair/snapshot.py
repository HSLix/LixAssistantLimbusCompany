"""评测共享资源快照：只复制 Assets、Skills、知识库，必要时安全恢复。"""

from __future__ import annotations

from hashlib import sha256
import json
import ntpath
import os
from pathlib import Path
import shutil
import uuid

from lalc.work_files import WorkDirectory
from lalc.agent_skills import initialize_skills
from lalc.process_lock import ProcessLock

from .batch import load_attempts


RESOURCES = ("assets", "skills", "knowledge")


def _extended_windows_path(path: str) -> str:
    """将本地盘和 UNC 路径转换为 Win32 支持的长路径。"""
    path = ntpath.abspath(path)
    if path.startswith(("\\\\?\\", "\\\\.\\")):
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def _io_path(path: Path) -> Path:
    """只在文件操作中使用 Windows 长路径，快照索引和界面仍用普通路径。"""
    return Path(_extended_windows_path(str(path))) if os.name == "nt" else path


def _hash(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _files(root: Path, *, excluded_links: set[str] | None = None) -> dict[str, str]:
    """知识库链接不可供 Agent 读取，跳过并记录；其他资源链接仍拒绝。"""
    root = _io_path(root)
    result = {}
    for name in RESOURCES:
        resource = root / name
        if not resource.exists():
            continue
        if resource.is_symlink() or resource.is_junction() or not resource.is_dir():
            raise ValueError(f"资源目录不是普通目录：{resource}")
        def failed(error):
            raise error
        for directory, dirs, files in os.walk(resource, followlinks=False, onerror=failed):
            parent = Path(directory)
            for entry in list(dirs):
                path = parent / entry
                if path.is_symlink() or path.is_junction():
                    dirs.remove(entry)
                    if name == "knowledge":
                        if excluded_links is not None:
                            excluded_links.add(path.relative_to(root).as_posix())
                        continue
                    raise ValueError(f"资源包含链接或特殊文件：{path}")
                if not path.is_dir():
                    raise ValueError(f"资源包含链接或特殊文件：{path}")
            for entry in files:
                path = parent / entry
                if path.is_symlink() or path.is_junction():
                    if name == "knowledge":
                        if excluded_links is not None:
                            excluded_links.add(path.relative_to(root).as_posix())
                        continue
                    raise ValueError(f"资源包含链接或特殊文件：{path}")
                if not path.is_file():
                    raise ValueError(f"资源包含链接或特殊文件：{path}")
                result[path.relative_to(root).as_posix()] = _hash(path)
    return result


def _snapshot_index(batch: Path) -> dict:
    root = _io_path(batch) / "snapshot"
    resources = root / "resources"
    path = root / "index.json"
    if (root.is_symlink() or root.is_junction() or resources.is_symlink() or resources.is_junction()
            or path.is_symlink() or not resources.is_dir() or not path.is_file()):
        raise ValueError("资源快照目录无效。")
    index = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(index, dict) or index.get("version") != 1
            or not isinstance(index.get("files"), dict)
            or not all(isinstance(name, str) and isinstance(digest, str) and len(digest) == 64
                       and name.split("/", 1)[0] in RESOURCES for name, digest in index["files"].items())):
        raise ValueError("资源快照索引无效。")
    actual = _files(resources)
    if actual != index["files"]:
        raise ValueError("资源快照内容与索引不符。")
    return index


def compare_environment(batch: Path, data_root: Path) -> dict[str, list[str]]:
    """只比较三类共享资源；不修改环境或快照。"""
    with ProcessLock("game"):
        expected = _snapshot_index(Path(batch))["files"]
        actual = _files(Path(data_root))
    return {"added": sorted(actual.keys() - expected.keys()),
            "missing": sorted(expected.keys() - actual.keys()),
            "changed": sorted(name for name in actual.keys() & expected.keys() if actual[name] != expected[name])}


def capture_snapshot(batch: Path, data_root: Path) -> dict:
    """环境覆盖快照；已有实验结果时拒绝刷新，避免混合两套输入。"""
    with ProcessLock("game"):
        return _capture_snapshot(batch, data_root)


def _capture_snapshot(batch: Path, data_root: Path) -> dict:
    """持有游戏排他时复制并提交完整快照。"""
    batch, data_root = Path(batch), Path(data_root)
    if any(load_attempts(batch).values()):
        raise ValueError("批次已有尝试；请新建批次后再更新资源快照。")
    initialize_skills(data_root)
    batch, data_root = _io_path(batch), _io_path(data_root)
    old = batch / "snapshot"
    with WorkDirectory(dir=batch, prefix=".snapshot-stage-") as directory:
        pending = Path(directory) / "snapshot"
        resources = pending / "resources"
        resources.mkdir(parents=True)
        excluded_links = set()
        expected = _files(data_root, excluded_links=excluded_links)
        for relative in expected:
            target = resources / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(data_root / relative, target)
        if _files(resources) != expected:
            raise ValueError("复制期间资源发生变化；旧快照保持不变。")
        index = {"version": 1, "files": expected, "excluded_links": sorted(excluded_links)}
        (pending / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        backup = batch / f".snapshot-previous-{uuid.uuid4()}"
        if old.exists():
            if old.is_symlink() or not old.is_dir():
                raise ValueError("旧快照不是普通目录。")
            old.rename(backup)
        try:
            pending.rename(old)
        except BaseException:
            if backup.exists():
                try:
                    backup.rename(old)
                except OSError as error:
                    raise RuntimeError(f"无法恢复旧快照，唯一旧副本保留在 {backup}") from error
            raise
        if backup.exists():
            shutil.rmtree(backup)
        return index


def restore_snapshot(batch: Path, data_root: Path, *, confirmed: bool = False, automatic: bool = False) -> Path | None:
    """快照覆盖环境；先保留旧资源，失败时回滚，成功后只归档差异。"""
    if not (confirmed or automatic):
        raise PermissionError("手动恢复资源需要警告确认。")
    with ProcessLock("game"):
        return _restore_snapshot(batch, data_root)


def _restore_snapshot(batch: Path, data_root: Path, *, expected: dict[str, str] | None = None) -> Path | None:
    """持有游戏排他时交换资源，故障后保留唯一旧副本。"""
    batch, data_root = Path(batch), _io_path(Path(data_root))
    if expected is None:
        expected = _snapshot_index(batch)["files"]
    archive = batch / "resource-restores" / str(uuid.uuid4())
    backup = _io_path(archive)
    backup.mkdir(parents=True)
    with WorkDirectory(dir=data_root / "work", prefix=".evaluation-restore-") as directory:
        stage = Path(directory)
        for name in RESOURCES:
            source = _io_path(batch) / "snapshot" / "resources" / name
            if source.exists():
                shutil.copytree(source, stage / name)
        if _files(stage) != expected:
            raise ValueError("待恢复资源与快照不符。")
        moved = []
        installed = []
        try:
            for name in RESOURCES:
                live = data_root / name
                if live.exists():
                    if live.is_symlink() or live.is_junction() or not live.is_dir():
                        raise ValueError(f"当前资源不是普通目录：{live}")
                    live.rename(backup / name)
                    moved.append(name)
                if (stage / name).exists():
                    (stage / name).rename(live)
                    installed.append(name)
        except BaseException:
            for name in reversed(installed):
                shutil.rmtree(data_root / name)
            for name in reversed(moved):
                try:
                    (backup / name).rename(data_root / name)
                except OSError as error:
                    raise RuntimeError(f"资源回滚失败，旧副本保留在 {backup}") from error
            raise
    excluded_links = set()
    previous = _files(backup, excluded_links=excluded_links)
    changed = {name for name, digest in previous.items() if expected.get(name) != digest} | excluded_links
    for name in previous.keys() - changed:
        (backup / name).unlink()
    for path in sorted(backup.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        if not (path.is_symlink() or path.is_junction()) and path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    if not changed:
        backup.rmdir()
        return None
    (backup / "changes.json").write_text(json.dumps({"files": sorted(changed)}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return archive
