"""饰品目录升级和汉化同步。从仓库根目录运行 uv run --frozen pytest -q tests/test_gift_layout.py。"""

import hashlib
from io import BytesIO
import json
from pathlib import Path
import shutil
from zipfile import ZipFile

import pytest

from lalc.gift_migration_v2 import prepare_gifts
from lalc.gift_migration_v3 import migrate
from lalc.migrations import migrate_resources, incompatibility
from lalc.manifest import ManifestManager
from lalc.user_pages import PageContext, UserSettings, load_page_module

ROOT = Path(__file__).resolve().parents[1] / "packaging/default-resources"
PAGE = ROOT / "pages" / hashlib.sha256(b"mirror.py").hexdigest() / "page.py"
MOD, ID, *_ = load_page_module(PAGE, PAGE.read_bytes())
PATH = "mirror/gift/poise/cqc_manual"


def setup_data(root):
    shutil.copytree(ROOT / "workflow", root, dirs_exist_ok=True)
    manifest = next((root / "manifests").glob("*.json"))
    (root / "manifests/default.json").write_text(json.dumps({"manifest_id": manifest.stem}), "utf8")
    folder = root / "assets" / PATH
    folder.mkdir(parents=True)
    digest = hashlib.sha256(b"sample").hexdigest()
    (folder / (digest + ".png")).write_bytes(b"sample")
    ref = root / "assets/mirror/gift/_names/en/CQC_Manual"
    ref.mkdir(parents=True)
    (ref / "asset-ref.json").write_text(json.dumps({"target": PATH}), "utf8")
    ctx = PageContext(UserSettings(root), ID, PAGE.parent)
    ctx.save({"shop_gifts": {"preferences": {PATH: "consume"}}, "other": 123})
    return ctx


def test_migration_and_restart(tmp_path):
    ctx = setup_data(tmp_path)
    migrate(ctx)
    cfg = ctx.load()["shop_gifts"]
    assert cfg["layout"] == 3 and ctx.load()["other"] == 123
    assert cfg["preferences"] == {"mirror/gift/g9771": "consume"}
    assert not (tmp_path / "assets" / PATH).exists()
    assert not (tmp_path / "assets/mirror/gift/_names").exists()
    assert next((tmp_path / "assets/mirror/gift/g9771").glob("*.png")).read_bytes() == b"sample"
    migrate(ctx)
    assert len(list((tmp_path / "migration-backups").iterdir())) == 1


def test_failed_commit_and_unknown_file(tmp_path, monkeypatch):
    ctx = setup_data(tmp_path)
    before = ctx.load()
    extra = tmp_path / "assets" / PATH / "notes.txt"
    extra.write_text("keep", "utf8")
    with pytest.raises(ValueError):
        migrate(ctx)
    assert extra.read_text("utf8") == "keep"
    extra.unlink()

    def fail(_):
        raise OSError("模拟磁盘写入失败")

    monkeypatch.setattr(ctx, "save", fail)
    with pytest.raises(OSError):
        migrate(ctx)
    assert ctx.load() == before
    assert next((tmp_path / "assets" / PATH).glob("*.png")).read_bytes() == b"sample"
    assert not (tmp_path / "migration-backups/pending.json").exists()


def test_llc_archive(monkeypatch):
    data = BytesIO()
    with ZipFile(data, "w") as z:
        for name in (MOD.CHINESE_MEMBER, "LimbusCompany_Data/Lang/LLC_zh-CN/EGOgift_1.json"):
            z.writestr(name, json.dumps({"dataList": [{"id": 123, "name": "测试名称"}]}))
    raw = data.getvalue()
    monkeypatch.setattr(MOD, "_fetch", lambda *_: raw)
    gifts = {}
    with pytest.raises(ValueError):
        MOD._chinese_archive("test", "0" * 64, gifts=gifts)
    assert not gifts
    themes = MOD._chinese_archive("test", hashlib.sha256(raw).hexdigest(), gifts=gifts)
    assert themes == gifts == {"123": "测试名称"}

def test_shipped_gifts_use_unique_official_ids(tmp_path):
    """直接用发布清单恢复正式素材，核对四组已经人工整理的模板。"""
    entries = json.loads((ROOT / "snapshot.json").read_text("utf8"))["objects"]
    images = set()
    for obj in entries:
        if not obj["id"].startswith("mirror/gift/"):
            continue
        path = obj["id"]
        assert path.count("/") == 2 and path.split("/")[-1].startswith("g")
        source = ROOT / "assets" / hashlib.sha256(path.encode()).hexdigest()
        folder = tmp_path / "assets" / path
        folder.mkdir(parents=True)
        for f in source.iterdir():
            if f.suffix == ".png":
                assert f.stem not in images
                images.add(f.stem)
            (folder / f.name).hardlink_to(f)
    assert len(images) == 842
    ctx = PageContext(UserSettings(tmp_path), ID, PAGE.parent)
    updated, gifts, groups = prepare_gifts(ctx, None)
    assert len(groups) == len(updated["items"]) == 322
    assert all(key.startswith("official:") for key in updated["items"])
    for uid in ("9293", "9710", "9769", "9771"):
        name = "mirror/gift/g" + uid
        assert len(groups[name]) >= 2 and not gifts[name]["duplicate"]


def test_new_capture_only_archives_names(tmp_path):
    ctx = setup_data(tmp_path)
    migrate(ctx)
    names = tmp_path / "assets/mirror/gift/_names"
    alias = names / "zh_CN/近身格斗术教材"
    alias.mkdir(parents=True)
    (alias / "asset-ref.json").write_text(json.dumps({"target": "mirror/gift/g9771"}), "utf8")
    migrate(ctx)
    assert not names.exists()
    assert len(list((tmp_path / "migration-backups").rglob("*.png"))) == 1
    assert ctx.load()["shop_gifts"]["preferences"]["mirror/gift/g9771"] == "consume"

def test_independent_migration_and_switch(tmp_path):
    """页面代码不可用仍能更新，发布时间变化不影响结构兼容性。"""
    ctx = setup_data(tmp_path)
    folder = tmp_path / "pages/mirror"
    (folder / "assets").mkdir(parents=True)
    shutil.copyfile(PAGE.parent / "assets/gifts.json", folder / "assets/gifts.json")
    (folder / "page.py").write_text('raise RuntimeError("must not run")', "utf8")
    manager = ManifestManager(tmp_path)
    calls = []

    def progress(run):
        calls.append(True)
        return run()

    assert not migrate_resources(manager, progress=progress)
    assert not migrate_resources(manager, progress=progress)
    assert calls == [True]
    assert UserSettings(tmp_path).value["pages"][ID]["shop_gifts"]["layout"] == 3
    key = manager.default_manifest_id()
    manifest = json.loads((manager.manifests_dir / (key + ".json")).read_text("utf8"))
    assert manifest["resource_versions"] == {"gifts": 3}
    assert not incompatibility(tmp_path, {**manifest, "published_at": "2001-01-01T00:00:00Z"})
    assert incompatibility(tmp_path, {**manifest, "resource_versions": {"gifts": 4}})
    assert not incompatibility(tmp_path, {"components": {"step.unrelated": {}}})
    del manifest["resource_versions"]
    assert not incompatibility(tmp_path, manifest)
    manifest["resource_versions"] = {"gifts": 1}
    import uuid
    old = manifest["manifest_id"] = str(uuid.uuid4())
    (manager.manifests_dir / (old + ".json")).write_text(json.dumps(manifest), "utf8")
    result = manager.set_default(old)
    assert not result.ok and result.errors[0].code == "resource_incompatible"
    assert manager.default_manifest_id() == key


def test_migration_progress_dialog():
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QThread
    from lalc.gui import resource_migration_dialog
    app = QApplication.instance() or QApplication([])
    assert resource_migration_dialog(lambda: QThread.currentThread() != app.thread())
    with pytest.raises(ValueError, match="simulate"):
        resource_migration_dialog(lambda: (_ for _ in ()).throw(ValueError("simulate")))
