"""旧饰品设置迁移与回滚。从根目录运行 uv run --frozen pytest -q tests/test_gift_migration.py。"""

import hashlib
import json
from pathlib import Path
import runpy

import pytest
from PySide6.QtWidgets import QApplication

from lalc.gift_migration_v2 import migrate_gifts, restore_gifts
from lalc.user_pages import PageContext, UserSettings

FOLDER = Path(__file__).resolve().parents[1] / "packaging/default-resources/pages" / hashlib.sha256(
    b"mirror.py").hexdigest()
MOD = runpy.run_path(str(FOLDER / "page.py"))
PAGE = "mirror.settings"
OLD = "mirror/gift/keywordless/cqc_manual"
NEW = "mirror/gift/poise/cqc_manual"
OTHER = "mirror/gift/charge/custom_item"


def fixture(root):
    ctx = PageContext(UserSettings(root), PAGE, FOLDER)
    ctx.save({"shop_gifts": {"preferences": {OLD: "prefer", OTHER: "consume",
                                               "official:1056": "consume"}}, "unrelated": 7})
    ctx.store.save_task("test", True, 3)
    for key, alias in [(NEW, "en/CQC_Manual"), (OTHER, "zh_CN/库外饰品")]:
        folder = root / "assets" / key
        folder.mkdir(parents=True)
        (folder / ("a" * 64 + ".png")).write_bytes(b"mock")
        ref = root / "assets/mirror/gift/_names" / alias
        ref.mkdir(parents=True)
        (ref / "asset-ref.json").write_text(json.dumps({"target": key}), "utf8")
    return ctx


def test_preview_apply_and_restore(tmp_path):
    ctx = fixture(tmp_path)
    before = ctx.load()
    dry = migrate_gifts(ctx)
    assert dry["changed"] and ctx.load() == before and not (tmp_path / "gift-migrations").exists()
    result = migrate_gifts(ctx, apply=True)
    migrated = ctx.load()["shop_gifts"]
    assert migrated["preferences"][NEW] == "prefer"
    assert migrated["items"]["official:9771"]["preference"] == "prefer"
    assert migrated["items"]["official:9705"]["preference"] == "consume"
    assert any(k.startswith("custom:") and item["preference"] == "consume"
               for k, item in migrated["items"].items())
    assert not migrate_gifts(ctx, apply=True)["changed"]
    assert len(list((tmp_path / "gift-migrations").glob("*.json"))) == 1
    ctx.save({**ctx.load(), "unrelated": 9})
    restore_gifts(ctx, Path(result["backup"]))
    assert ctx.load() == {**before, "unrelated": 9}
    assert ctx.store.task_setting("test")["count"] == 3


def test_page_does_not_own_migration(tmp_path):
    app = QApplication.instance() or QApplication([])
    ctx = fixture(tmp_path)
    assert "migrate_gifts" not in MOD
    migrate_gifts(ctx, apply=True)
    widget = MOD["ShopGiftsPage"](ctx, ctx.load()["shop_gifts"])
    widget._receive_catalog((*MOD["_read_gift_assets"](ctx), MOD["_read_official_gifts"](ctx)), True)
    assert ctx.load()["shop_gifts"]["schema"] == 2
    assert widget.submit() == ctx.load()["shop_gifts"]
    assert ctx.read_resource_json("gift_ocr")["zh_CN"]["库外饰品"] == [OTHER]
    widget.deleteLater()
    app.processEvents()


def test_failure_preserves_settings(tmp_path, monkeypatch):
    ctx = fixture(tmp_path)
    before = ctx.store.path.read_bytes()

    def fail(*args):
        raise OSError("模拟写入失败")

    monkeypatch.setattr(ctx, "save", fail)
    with pytest.raises(OSError):
        migrate_gifts(ctx, apply=True)
    assert ctx.store.path.read_bytes() == before


def test_do_not_replace_later_edits(tmp_path):
    ctx = fixture(tmp_path)
    result = migrate_gifts(ctx, apply=True)
    current = ctx.load()
    current["shop_gifts"]["preferences"][NEW] = "consume"
    ctx.save(current)
    with pytest.raises(ValueError):
        restore_gifts(ctx, Path(result["backup"]))
    assert ctx.load() == current



def test_custom_link_requires_nonconflicting_preferences(tmp_path):
    ctx = fixture(tmp_path)
    migrate_gifts(ctx, apply=True)
    config = ctx.load()["shop_gifts"]
    row = dict(official="9001", archetype="burn", names={"zh_CN": "地狱蝶之梦"})
    config["preferences"]["official:9001"] = "prefer"
    with pytest.raises(ValueError):
        MOD["_link_custom"](config, OTHER, "official:9001", row)
    config["preferences"]["official:9001"] = "default"
    linked = MOD["_link_custom"](config, OTHER, "official:9001", row)
    assert linked["items"]["official:9001"]["asset"] == OTHER
    assert linked["preferences"][OTHER] == "consume"
    assert "official:9001" not in linked["preferences"]
    assert "official:9001" not in config["items"]
