"""饰品图鉴与卡片筛选回归。从项目根目录运行 uv run --frozen pytest -q tests/test_gift_catalog.py。"""

import hashlib
from pathlib import Path
import runpy
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication


FOLDER = Path(__file__).resolve().parents[1] / "packaging/default-resources/pages" / hashlib.sha256(
    b"mirror.py").hexdigest()
PAGE = runpy.run_path(str(FOLDER / "page.py"))


def test_catalog_matching():
    """当前候选优先消歧，重复、库外与流派冲突均保留原路径。"""
    base = dict(names={"en": "A B", "zh_CN": "测试"}, archetype="burn", tier="2")
    data = {"1": dict(base, current=False), "2": dict(base, current=True)}
    records = {key: dict(name=name, names={}, archetype=key) for key, name in
               (("burn", "a_b"), ("bleed", "测试"), ("other", "Custom"))}
    result = PAGE["_catalog_with_assets"](records, data, "zh_CN")
    assert result["burn"]["duplicate"] and result["bleed"]["conflict"]
    assert result["burn"]["official"] == "2"
    assert result["other"]["name"] == "Custom"
    assert "official:1" not in result and "official:2" not in result


def test_gift_page():
    """缺图预设获得唯一素材后迁移，维护筛选退出时清空，旧路径仍可提交。"""
    app = QApplication.instance() or QApplication([])
    ctx = SimpleNamespace(language="en_US", translate=lambda zh, en: en,
                          resource_path=lambda name: FOLDER / name,
                          store=SimpleNamespace(page_resources=SimpleNamespace(root=None)),
                          read_asset_image=lambda *_: None)
    catalog = PAGE["_read_official_gifts"](ctx)
    assert catalog["9001"]["names"]["zh_CN"] == "地狱蝶之梦"
    widget = PAGE["ShopGiftsPage"](ctx, {})
    widget._receive_catalog(({}, {}, catalog), True)
    widget._rebuild_catalog()
    widget._search.setText("地狱蝶")
    widget._tier.setCurrentIndex(2)
    assert "official:9001" in widget._matched
    widget._set_preference("official:9001", "prefer")
    assert widget.submit()["preferences"]["official:9001"] == "prefer"
    name = "mirror/gift/burn/old"
    custom = "mirror/gift/burn/custom"
    alias = "mirror/gift/_names/zh_CN/地狱蝶之梦"
    widget._receive_catalog(({name: ["1"], custom: ["2"]}, {alias: (name, "", "")}, catalog), True)
    widget._rebuild_catalog()
    widget._intent.setCurrentIndex(1)
    assert widget._matched == [name]
    prefs = widget.submit()["preferences"]
    assert prefs[name] == "prefer" and "official:9001" not in prefs
    widget._search.clear()
    widget._tier.setCurrentIndex(0)
    widget._intent.setCurrentIndex(0)
    widget._manage.click()
    widget._scope.setCurrentIndex(1)
    assert widget._matched == [custom]
    widget._manage.click()
    assert len(widget._matched) == len(PAGE["_catalog_with_assets"]({}, catalog, "en")) + 1
    widget.deleteLater()
    app.processEvents()

def test_mirror_variants_and_legacy_cqc():
    """针线使用当前镜牢品级，不产生重复缺图卡；旧版近身格斗术按呼吸法筛选。"""
    app = QApplication.instance() or QApplication([])
    ctx = SimpleNamespace(language="zh_CN", translate=lambda zh, en: zh,
                          resource_path=lambda name: FOLDER / name,
                          store=SimpleNamespace(page_resources=SimpleNamespace(root=None)))
    data = PAGE["_read_official_gifts"](ctx)
    cqc = "mirror/gift/keywordless/cqc_manual"
    sharp = "mirror/gift/keywordless/sharp"
    widget = PAGE["ShopGiftsPage"](ctx, {"preferences": {"official:1056": "prefer", cqc: "consume"}})
    aliases = {"mirror/gift/_names/en/CQC_Manual": (cqc, "", ""),
               "mirror/gift/_names/zh_CN/锐利的针与线": (sharp, "", "")}
    widget._receive_catalog(({sharp: ["a"], cqc: ["b"]}, aliases, data), True)
    gifts = widget._gifts
    assert "official:1055" not in gifts and "official:1056" not in gifts
    assert gifts["official:9704"]["tier"] == "2"
    assert gifts[sharp]["tier"] == "3" and gifts[sharp]["official"] == "9705"
    assert gifts[cqc]["archetype"] == "poise" and not gifts[cqc]["conflict"]
    assert widget.submit()["preferences"][sharp] == "prefer"
    assert widget.submit()["preferences"][cqc] == "consume"
    widget.deleteLater()
    app.processEvents()


def test_verified_images_are_not_ocr_aliases():
    """旧图片按内容关联，错字本身不能绑定 ID 或进入 OCR 名称库。"""
    ctx = SimpleNamespace(resource_path=lambda name: FOLDER / name, store=None)
    catalog = PAGE["_read_official_gifts"](ctx)
    wrong = "Anti Ovine Grounding Piug"
    records = {"sample": dict(name=wrong, names={"en": wrong}, archetype="keywordless")}
    assert "official" not in PAGE["_catalog_with_assets"](records, catalog, "en")["sample"]
    from lalc.gift_catalog import _VERIFIED_TEMPLATES
    for sha, uid in _VERIFIED_TEMPLATES.items():
        row = catalog[uid]
        model = PAGE["_GiftModel"]()
        model._config = {}
        model._context = SimpleNamespace(language="en_US")
        model._tr = lambda zh, en: en
        path = "mirror/gift/" + row["archetype"] + "/sample"
        model._asset_groups = {path: [sha]}
        model._asset_names = {path: {"en": wrong}}
        gifts = PAGE["_catalog_with_assets"](model._asset_records(), catalog, "en")
        assert gifts[path]["official"] == uid
        index = PAGE["_gift_ocr_index"](gifts, {})
        assert "antiovinegroundingpiug" not in index["en"]
