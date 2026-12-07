"""覆盖评测资源快照的比较、人工确认、恢复和差异归档。运行：uv run --frozen pytest -q tests/test_runtime_repair_snapshot.py"""

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiments.runtime_repair.batch import create_batch, record_attempt
from experiments.runtime_repair.snapshot import (
    _extended_windows_path, _io_path, capture_snapshot, compare_environment, restore_snapshot,
)


def test_snapshot_restores_only_shared_resources_and_keeps_changes(tmp_path: Path):
    root = tmp_path / "data"
    (root / "assets").mkdir(parents=True)
    (root / "assets" / "original.png").write_bytes(b"original")
    (root / "skills").mkdir()
    (root / "skills" / "guide.md").write_text("original", encoding="utf-8")
    (root / "knowledge").mkdir()
    (root / "knowledge" / "note.md").write_text("original", encoding="utf-8")
    batch = create_batch(root, "night", "00000000-0000-4000-8000-000000000001",
                         "00000000-0000-4000-8000-000000000002",
                         [{"id": "C1", "manifest_id": "00000000-0000-4000-8000-000000000003", "fault": "one fault"}])
    capture_snapshot(batch, root)
    assert compare_environment(batch, root) == {"added": [], "missing": [], "changed": []}
    (root / "assets" / "new.png").write_bytes(b"new")
    (root / "skills" / "guide.md").write_text("changed", encoding="utf-8")
    (root / "knowledge" / "note.md").unlink()
    (root / "traces").mkdir()
    (root / "traces" / "1.jsonl").write_text("untouched", encoding="utf-8")
    assert compare_environment(batch, root) == {
        "added": ["assets/new.png"], "missing": ["knowledge/note.md"], "changed": ["skills/guide.md"]}
    with pytest.raises(PermissionError):
        restore_snapshot(batch, root)
    archived = restore_snapshot(batch, root, automatic=True)
    assert archived is not None
    assert (archived / "assets" / "new.png").read_bytes() == b"new"
    assert (archived / "skills" / "guide.md").read_text(encoding="utf-8") == "changed"
    assert (root / "assets" / "original.png").read_bytes() == b"original"
    assert not (root / "assets" / "new.png").exists()
    assert (root / "knowledge" / "note.md").read_text(encoding="utf-8") == "original"
    assert (root / "traces" / "1.jsonl").read_text(encoding="utf-8") == "untouched"
    assert compare_environment(batch, root) == {"added": [], "missing": [], "changed": []}
    record_attempt(batch, "C1", "all", {"outcome": "failed"})
    with pytest.raises(ValueError, match="已有尝试"):
        capture_snapshot(batch, root)


def test_restore_rolls_back_prior_resource_when_later_resource_is_invalid(tmp_path: Path):
    root = tmp_path / "data"
    (root / "assets").mkdir(parents=True)
    (root / "assets" / "old.png").write_bytes(b"old")
    (root / "skills").mkdir()
    (root / "skills" / "guide.md").write_text("old", encoding="utf-8")
    batch = create_batch(root, "night", "00000000-0000-4000-8000-000000000001",
                         "00000000-0000-4000-8000-000000000002",
                         [{"id": "C1", "manifest_id": "00000000-0000-4000-8000-000000000003", "fault": "one fault"}])
    capture_snapshot(batch, root)
    (root / "assets" / "old.png").write_bytes(b"current")
    (root / "skills" / "guide.md").unlink()
    (root / "skills").rmdir()
    (root / "skills").symlink_to(root / "assets", target_is_directory=True)
    with pytest.raises(ValueError, match="不是普通目录"):
        restore_snapshot(batch, root, automatic=True)
    assert (root / "assets" / "old.png").read_bytes() == b"current"
    assert (root / "skills").is_symlink()


def test_knowledge_link_is_excluded_and_archived_without_following_target(tmp_path: Path):
    root = tmp_path / "data"
    (root / "knowledge" / "Charge-Grinder" / "AppDir").mkdir(parents=True)
    target = tmp_path / "outside.txt"
    target.write_text("outside", encoding="utf-8")
    link = root / "knowledge" / "Charge-Grinder" / "AppDir" / "DirIcon"
    link.symlink_to(target)
    batch = create_batch(root, "night", "00000000-0000-4000-8000-000000000001",
                         "00000000-0000-4000-8000-000000000002",
                         [{"id": "C1", "manifest_id": "00000000-0000-4000-8000-000000000003", "fault": "one fault"}])
    index = capture_snapshot(batch, root)
    assert index["excluded_links"] == ["knowledge/Charge-Grinder/AppDir/DirIcon"]
    assert not (batch / "snapshot" / "resources" / "knowledge" / "Charge-Grinder" / "AppDir" / "DirIcon").exists()
    assert compare_environment(batch, root) == {"added": [], "missing": [], "changed": []}
    archived = restore_snapshot(batch, root, automatic=True)
    assert archived is not None
    assert (archived / "knowledge" / "Charge-Grinder" / "AppDir" / "DirIcon").is_symlink()
    assert not link.exists()
    assert target.read_text(encoding="utf-8") == "outside"
    assert compare_environment(batch, root) == {"added": [], "missing": [], "changed": []}


@pytest.mark.parametrize(("path", "expected"), [
    (r"C:\Users\中文\LALC", r"\\?\C:\Users\中文\LALC"),
    (r"\\server\share\中文\LALC", r"\\?\UNC\server\share\中文\LALC"),
    (r"\\?\C:\Users\中文\LALC", r"\\?\C:\Users\中文\LALC"),
    (r"\\?\UNC\server\share\中文\LALC", r"\\?\UNC\server\share\中文\LALC"),
])
def test_windows_extended_path_preserves_unicode_and_unc(path, expected):
    assert _extended_windows_path(path) == expected


def test_snapshot_copies_and_restores_long_unicode_paths(tmp_path: Path):
    root = tmp_path / "中文用户名" / "LALC"
    relative = Path("knowledge", "镜牢资料" + "a" * 82, "深层目录" + "b" * 82,
                    "画面说明" + "c" * 82 + ".md")
    live = _io_path(root / relative)
    live.parent.mkdir(parents=True)
    live.write_text("快照原文", encoding="utf-8")
    batch = create_batch(root, "night", "00000000-0000-4000-8000-000000000001",
                         "00000000-0000-4000-8000-000000000002",
                         [{"id": "C01", "manifest_id": "00000000-0000-4000-8000-000000000003", "fault": "test"}])
    copied = batch / "snapshot" / "resources" / relative
    assert len(str(copied)) > 260
    index = capture_snapshot(batch, root)
    assert relative.as_posix() in index["files"]
    assert _io_path(copied).read_text(encoding="utf-8") == "快照原文"
    assert capture_snapshot(batch, root) == index

    live.write_text("当前内容", encoding="utf-8")
    assert compare_environment(batch, root)["changed"] == [relative.as_posix()]
    archive = restore_snapshot(batch, root, automatic=True)
    assert archive is not None and archive.is_relative_to(batch)
    assert live.read_text(encoding="utf-8") == "快照原文"
    assert _io_path(archive / relative).read_text(encoding="utf-8") == "当前内容"
