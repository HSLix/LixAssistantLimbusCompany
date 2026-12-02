"""覆盖 Unicode 素材引用、首次保存、分享和人工合并。

运行：UV_CACHE_DIR=.generated/uv-cache uv run --frozen pytest -q tests/test_asset_aliases.py
"""

import pytest

from lalc.assets import AssetLibrary
from lalc.gift_asset_merge import commit_gift_merge, gift_merge_plan
from lalc.manifest import ManifestManager
from lalc.sharing import SharingPackage, build_export, import_selected, inspect_objects, save_package
from lalc.user_pages import UserSettings

GIFT = "mirror/gift/burn/ashes"
OTHER = "mirror/gift/burn/other"
ALIAS = "mirror/gift/_names/zh_CN/灰烬"


def save(library, name, alias=None, shade=80):
    size = (2, 2)
    region = dict(x=0, y=0, width=2, height=2)
    content, area = library.crop_content(bytes([shade] * 16), size, region)
    args = (content, size, area)
    options = dict(run_id=None, observation=1, tags=["test"])
    if alias:
        return library.save_initial_reference(name, alias, *args, **options)
    return library.save_crop_content(name, *args, **options)


def test_aliases_resolve_canonical_match_and_deduplicate(tmp_path):
    library = AssetLibrary(tmp_path)
    digest = save(library, GIFT, ALIAS)["sha256"]
    assert library.create_reference(ALIAS, GIFT)["existed"]
    library.create_reference("mirror/gift/_names/en/灰烬", GIFT)
    assert library.group_image_hashes("mirror/gift") == {GIFT: [digest]}
    for name, group in [(ALIAS, False), ("mirror/gift", True)]:
        results = library.match(name, bytes([80] * 16), (2, 2), run_id=None, observation=1,
                                emit=lambda *_: None, _group=group, nms=False)
        assert [result["logical_name"] for result in results] == [GIFT]
    with pytest.raises(ValueError, match="同一语言"):
        library.create_reference("mirror/gift/_names/zh_CN/另名", GIFT)


def test_first_save_rolls_back_when_reference_cannot_commit(tmp_path, monkeypatch):
    library = AssetLibrary(tmp_path)

    def fail(*args):
        raise OSError("write failed")

    monkeypatch.setattr(library, "create_reference", fail)
    with pytest.raises(OSError, match="write failed"):
        save(library, GIFT, ALIAS)
    assert not library.directory(GIFT).exists()
    assert not list((tmp_path / "asset-provenance").glob("*.json"))


def test_merge_moves_references_and_preferences(tmp_path):
    library = AssetLibrary(tmp_path)
    first = save(library, GIFT, ALIAS)["sha256"]
    second = save(library, OTHER, "mirror/gift/_names/en/other", shade=90)["sha256"]
    settings = UserSettings(tmp_path)
    settings.save("pages", "mirror.settings", {"shop_gifts": {"preferences": {GIFT: "consume"}}})
    plan = gift_merge_plan(library, GIFT, OTHER)
    commit_gift_merge(library, plan)
    assert library.resolve_name(ALIAS) == OTHER
    assert sorted(library.image_hashes(OTHER)) == sorted([first, second])
    assert not library.directory(GIFT).exists()
    assert UserSettings(tmp_path).value["pages"]["mirror.settings"]["shop_gifts"] == {
        "preferences": {OTHER: "consume"}}


@pytest.mark.parametrize("gift, alias", [
    (GIFT, ALIAS),
    ("mirror/gift/123/-ashes", "mirror/gift/_names/zh_CN/\u0301灰烬"),
])
def test_sharing_alias_without_target_and_import_in_dependency_order(tmp_path, monkeypatch, gift, alias):
    import lalc.sharing as sharing

    source = tmp_path / "source"
    destination = tmp_path / "destination"
    stages = tmp_path / "stages"
    for path in (source, destination, stages):
        path.mkdir()
    monkeypatch.setattr(sharing, "staging_root", lambda: stages)
    digest = save(AssetLibrary(source), gift, alias)["sha256"]
    package_path = tmp_path / "sharing.zip"
    save_package(build_export(ManifestManager(source), {"assets": [alias, gift]}), package_path)
    manager = ManifestManager(destination)
    package = SharingPackage(package_path, destination)
    try:
        checks = inspect_objects(manager, package)
        assert checks[0]["asset_target"] == gift
        with pytest.raises(ValueError, match="引用素材为空"):
            import_selected(manager, package, checks, {0}, asset_actions={}, reviewed={})
        assert not AssetLibrary(destination).directory(alias).exists()
        outcome = import_selected(manager, package, checks, {0, 1}, asset_actions={}, reviewed={})
        assert outcome["failed"] is None, outcome
        library = AssetLibrary(destination)
        assert library.resolve_name(alias) == gift
        assert library.group_image_hashes("mirror/gift") == {gift: [digest]}
    finally:
        package.close()


def test_merge_rollback_and_stale_page_save(tmp_path, monkeypatch):
    from lalc.user_pages import PageContext

    library = AssetLibrary(tmp_path)
    save(library, GIFT, ALIAS)
    save(library, OTHER, shade=90)
    settings = UserSettings(tmp_path)
    initial = {"shop_gifts": {"preferences": {GIFT: "prefer"}}}
    settings.save("pages", "mirror.settings", initial)
    stale = PageContext(settings, "mirror.settings")
    plan = gift_merge_plan(library, GIFT, OTHER)

    def fail(*args, **kwargs):
        raise OSError("settings write failed")

    with monkeypatch.context() as patch:
        patch.setattr(UserSettings, "save", fail)
        with pytest.raises(OSError, match="settings write failed"):
            commit_gift_merge(library, plan)

    assert library.resolve_name(ALIAS) == GIFT
    assert len(library.image_hashes(GIFT)) == len(library.image_hashes(OTHER)) == 1
    assert UserSettings(tmp_path).value["pages"]["mirror.settings"] == initial
    commit_gift_merge(library, plan)
    with pytest.raises(ValueError, match="页面配置已变化"):
        stale.save(initial)
