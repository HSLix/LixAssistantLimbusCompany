"""商店双语 OCR 与已有素材的离线联测。从根目录运行 uv run --frozen pytest -q tests/test_gift_ocr.py。"""

import hashlib
import json
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1] / "packaging/default-resources"
FLOW = ROOT / "workflow"
MANIFEST = json.loads(next((FLOW / "manifests").glob("*.json")).read_text("utf8"))
PAGE = ROOT / "pages" / hashlib.sha256(b"mirror.py").hexdigest()


def component(step):
    digest = MANIFEST["components"]["step." + step]["component_id"].split(":")[1]
    return runpy.run_path(str(FLOW / "components" / (digest + ".py")))


@pytest.fixture
def shop():
    """使用完整官方档案，分别模拟英文有图、中文有图和暂时无图。"""
    mod = runpy.run_path(str(PAGE / "page.py"))
    catalog = json.loads((PAGE / "assets/gifts.json").read_text("utf8"))["gifts"]
    records = {}
    aliases = {}
    paths = {}
    for uid, lang in [("9757", "zh_CN"), ("9293", "en"), ("9288", "en"), ("9184", "en"), ("9100", "en")]:
        row = catalog[uid]
        path = "mirror/gift/" + row["archetype"] + "/gift_" + uid
        paths[uid] = path
        name = row["names"][lang]
        aliases["mirror/gift/_names/" + lang + "/" + name] = path
        records[path] = dict(names={lang: name}, name=name, archetype=row["archetype"])
    gifts = mod["_catalog_with_assets"](records, catalog, "zh_CN")
    index = mod["_gift_ocr_index"](gifts, {})
    preferences = {path: "prefer" for path in records}
    preferences[paths["9100"]] = "consume"
    preferences["official:9001"] = "prefer"
    settings = {"mirror.runtime": {"shop_gift_language": "en"},
                "mirror.settings": {"shop_gifts": {"preferences": preferences}}}

    def action(logical_name, **kwargs):
        name = logical_name
        if name == "observe.list_asset_aliases":
            return {k: v for k, v in aliases.items() if k.startswith(kwargs["group"] + "/")}
        if name == "page_resource.read_json":
            assert kwargs == {"page_id": "mirror.settings", "name": "gift_ocr"}
            return index
        if name == "observe.stage_asset_crop":
            return "test"
        assert name in {"observe.capture_screen", "control.click", "observe.wait", "observe.discard_asset_crop"}

    return SimpleNamespace(run_state=SimpleNamespace(settings=settings), action=action,
                           log=lambda *a, **kw: None), paths


def test_purchase(shop):
    ctx, paths = shop
    mod = component("mirror_shop_gift_decision")
    result = mod["execute"](ctx, names=[
        "Anti Ovine Grounding Piug", "carefully-selectea medicinal herbs",
        "Straight Pin of King of Needleworks", "T 5P Perpetual Motion Machine",
        "T-1 Perpetual Motion Machine", "T-6 Perpetual Motion Machine", "Hellterfly’s Dream"])
    assert result["decisions"] == ["skip"] * 6 + ["buy"]
    assert mod["execute"](ctx, names=["Anti-Ovine Grounding Plug", "Carefully-selected Medicinal Herbs",
                                      "Straight Pin of the King of Needleworks", "T-5 Perpetual Motion Machine"]
                          )["decisions"] == ["buy"] * 4
    ctx.run_state.settings["mirror.runtime"]["shop_gift_language"] = "zh_CN"
    assert mod["execute"](ctx, names=["第五类永动机", "第一类永动机"])["decisions"] == ["buy", "skip"]


def test_pick_and_maintenance(shop, monkeypatch):
    ctx, paths = shop
    mod = component("mirror_shop_gift_pick")
    pref = mod["_gift_mirror"](ctx)
    extra, types = mod["_ocr_catalog"](ctx, "en", {}, pref)
    text = "Anti-Ovine Grounding Plug"
    assert mod["_ocr_matches"](text, [], extra, types)[2][0][0] == paths["9757"]
    slot = component("mirror_sell_gift_slot")["execute"]
    names = iter(["", text, text])
    monkeypatch.setitem(slot.__globals__, "_gift_name", lambda _: next(names))
    monkeypatch.setitem(slot.__globals__, "_card_by_corner", lambda _, region: (region, ""))
    result = slot(ctx, cx=640, cy=360, dry_run=True)
    assert result["asset"] == paths["9757"]
