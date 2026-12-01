"""覆盖四类对象 ZIP 往返、路径／哈希边界、冲突、非执行导入及部分完成。

项目根目录运行：.venv/bin/python -m pytest -q tests/test_sharing.py
"""

import base64
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import stat
import uuid
import zipfile

import pytest
from PIL import Image

from lalc.agent_repair import RepairLog
from lalc.manifest import EMPTY_PLAN, ManifestManager
from lalc.knowledge import KnowledgeLibrary
from lalc.sharing import (SharingPackage, _index, asset_files, build_export, catalog, digest,
    import_selected, inspect_objects, json_bytes, replace_asset, save_package)


def png(color):
    output = BytesIO()
    Image.new("RGB", (4, 3), color).save(output, format="PNG")
    return output.getvalue()


def put_asset(root, name, content):
    folder = root / "assets" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{digest(content)}.png").write_bytes(content)
    (folder / "asset-tag.json").write_text(json.dumps({digest(content): ["tag"]}), encoding="utf-8")


@pytest.fixture
def source(tmp_path, monkeypatch):
    root = tmp_path / "source"
    manager = ManifestManager(root)
    manager.manifests_dir.mkdir(parents=True)
    manager.components_dir.mkdir()
    identity = str(uuid.uuid4())
    plan = EMPTY_PLAN.encode()
    (manager.components_dir / f"{digest(plan)}.py").write_bytes(plan)
    manifest = {"schema_version": 2, "manifest_id": identity,
                "components": {"plans.default": {"component_id": "sha256:" + digest(plan)}}, "recovery_rules": {}}
    (manager.manifests_dir / f"{identity}.json").write_text(json.dumps(manifest), encoding="utf-8")
    put_asset(root, "ui", png("red"))
    put_asset(root, "ui/child", png("blue"))
    page = root / "pages/sample"
    (page / "assets").mkdir(parents=True)
    marker = tmp_path / "must-not-execute"
    (page / "page.py").write_text(f'PAGE_ID = "sharing.sample"\nPAGE_NAME = "Sample"\nfrom pathlib import Path\nPath({str(marker)!r}).touch()\n', encoding="utf-8")
    (page / "assets/banner.png").write_bytes(png("green"))
    session = root / "developer-sessions" / str(uuid.uuid4())
    (session / "candidate").mkdir(parents=True)
    (session / "candidate/plan.py").write_bytes(plan)
    (session / ".candidate-baseline.json").write_text(json.dumps({"manifest_id": identity, "files": {"plan.py": base64.b64encode(plan).decode()}}), encoding="utf-8")
    (session / "page-drafts").mkdir()
    (session / "page-drafts/draft.py").write_text("# export-time draft", encoding="utf-8")
    log = RepairLog(root, path=session / "log")
    log.record({"type": "message_end", "message": {"role": "user", "content": [{"type": "text", "text": "hello history"}]}})
    log.record({"type": "trial_started", "run_id": 1})
    (root / "traces").mkdir()
    (root / "traces/1.jsonl").write_text(json.dumps({"sequence": 1, "evidence_id": "1/2"}) + "\n", encoding="utf-8")
    (root / "evidence/1").mkdir(parents=True)
    (root / "evidence/1/2.png").write_bytes(png("white"))
    (root / "user-settings.json").write_text('{"pages":{},"tasks":{}}', encoding="utf-8")
    def forbidden(*args, **kwargs):
        pytest.fail("分享不得执行 Workflow")
    monkeypatch.setattr(ManifestManager, "_load", forbidden)
    return manager, marker


@pytest.mark.parametrize('category', ['developer-operations', 'agent-interactions'])
def test_operation_logs_remain_discoverable_and_exportable(source, category):
    manager, _ = source
    log = RepairLog(manager.data_root, category=category)
    log.record({'type': 'candidate_initialized'})
    identity = log.path.relative_to(manager.data_root).as_posix()
    assert identity in catalog(manager)['history']
    objects = build_export(manager, {'history': [identity]})
    assert len(objects) == 1 and objects[0]['id'] == identity
    assert 'log/events.jsonl' in objects[0]['files']


def test_session_export_carries_avif_evidence(source):
    """新 Run 证据按 AVIF 原字节分享，旧 PNG 路径不被伪造。"""
    manager, _ = source
    png_path = manager.data_root / 'evidence/1/2.png'
    avif_path = png_path.with_suffix('.avif')
    with Image.open(png_path) as image:
        image.save(avif_path, quality=65, speed=8)
    png_path.unlink()
    objects = build_export(manager, catalog(manager))
    history, = [obj for obj in objects if obj['kind'] == 'history']
    assert 'runs/1/evidence/2.avif' in history['files']
    assert 'runs/1/evidence/2.png' not in history['files']


def test_four_type_roundtrip_without_execution_or_session_restore(source, tmp_path):
    manager, marker = source
    selected = catalog(manager)
    objects = build_export(manager, selected)
    assert not any("user-settings.json" in obj["files"] for obj in objects)
    workflow, = [obj for obj in objects if obj["kind"] == "workflow"]
    assert all(not name.startswith("assets/") for name in workflow["files"])
    history, = [obj for obj in objects if obj["kind"] == "history"]
    assert "baseline/plan.py" in history["files"]
    assert "runs/1/evidence/2.png" in history["files"]
    target = ManifestManager(tmp_path / "target")
    archive = tmp_path / "share.zip"
    save_package(objects, archive)
    package = SharingPackage(archive)
    try:
        checks = inspect_objects(target, package)
        assert all(not check["errors"] for check in checks.values()), checks
        outcome = import_selected(target, package, checks, set(checks), asset_actions={}, reviewed={}, allow_unreviewed=True)
        assert outcome["failed"] is None, outcome
        assert len(outcome["completed"]) == 5
        assert not marker.exists() and not (target.manifests_dir / "default.json").exists()
        assert (target.data_root / "pages/sample/assets/banner.png").exists()
        assert not (target.data_root / "developer-sessions").exists()
        imported, = (target.data_root / "knowledge/imported-agent-history").iterdir()
        assert (imported / "baseline/plan.py").read_text(encoding="utf-8") == EMPTY_PLAN
        knowledge = KnowledgeLibrary(target.data_root, lambda: None)
        chunks = list((imported / "readable").glob("*.txt"))
        assert any("hello history" in chunk.read_text(encoding="utf-8") for chunk in chunks)
        for chunk in chunks:
            metadata, image = knowledge.read(chunk.relative_to(target.data_root / "knowledge").as_posix())
            assert metadata["text"] and image is None
    finally:
        package.close()


def test_default_resources_export_and_import_use_only_selected_public_objects(source, tmp_path):
    from lalc.agent_skills import DEFAULT_SKILL_NAMES
    from lalc.default_resources import export_default_resources, import_default_resources, is_empty_for_default_resources
    from lalc.limbus_network import PAGE_FILENAME
    from lalc.user_pages import UserSettings

    manager, marker = source
    original, = manager.list_manifests()
    old_path = manager.manifests_dir / f"{original['manifest_id']}.json"
    older = str(uuid.uuid4())
    content = json.loads(old_path.read_text(encoding="utf-8"))
    (manager.manifests_dir / f"{older}.json").write_text(json.dumps({**content, "manifest_id": older,
        "published_at": "2025-01-01T00:00:00Z"}), encoding="utf-8")
    UserSettings(manager.data_root).save("pages", "sharing.sample", {"private": True})
    network_page = Path(__file__).resolve().parents[1] / "babel_resources/page/page.py"
    (manager.data_root / "pages" / PAGE_FILENAME).write_bytes(network_page.read_bytes())
    extra = manager.data_root / "skills" / "local-skill"
    extra.mkdir(parents=True)
    (extra / "SKILL.md").write_text("# Local skill\n", encoding="utf-8")
    archive = tmp_path / "default-resources.zip"
    assert export_default_resources(manager.data_root, archive) == {
        "workflow": 1, "assets": 2, "pages": 1, "skills": len(DEFAULT_SKILL_NAMES) + 1}

    target = ManifestManager(tmp_path / "blank")
    (target.data_root / "logs").mkdir(parents=True)
    (target.data_root / "logs/startup.log").touch()
    assert is_empty_for_default_resources(target.data_root)
    result = import_default_resources(target, archive)
    assert {entry["kind"] for entry in result["completed"]} == {"workflow", "assets", "pages", "skills"}
    assert [item["manifest_id"] for item in target.list_manifests()] == [original["manifest_id"]]
    assert len(list((target.data_root / "skills").iterdir())) == len(DEFAULT_SKILL_NAMES) + 1
    assert not (target.data_root / "pages" / Path(PAGE_FILENAME).stem).exists()
    assert not marker.exists() and not (target.data_root / "user-settings.json").exists()
    assert not (target.data_root / "developer-sessions").exists() and target.default_manifest_id() is None
    with pytest.raises(ValueError, match="已有用户资源"):
        import_default_resources(target, archive)


def test_default_resources_include_only_three_mirror_settings_groups(source, tmp_path):
    from lalc.default_resources import check_default_package, export_default_resources, import_default_resources
    from lalc.sharing import GROUPED_SETTINGS_FILE, page_settings_groups
    from lalc.user_pages import UserSettings

    manager, _ = source
    defaults = {
        "shop_gifts": {"preferences": {"gift-id": "prefer"}},
        "star_levels": {"guidance": 2},
        "star_selected": [],
        "theme_packs": {"preferences": {"theme-id": "prefer"}},
    }
    (manager.data_root / "pages" / "mirror.py").write_text('PAGE_ID = "mirror.settings"\n', encoding="utf-8")
    settings = UserSettings(manager.data_root)
    settings.save("pages", "mirror.settings", {**defaults, "mirror_teams": [3], "floor_gift_debuffs": ["Poise"]})
    settings.save("pages", "sharing.sample", {"private": True})
    settings.save_task("mirror", True, 3)
    archive = tmp_path / "default-resources.zip"
    assert export_default_resources(manager.data_root, archive)["page_settings"] == 1

    target = ManifestManager(tmp_path / "blank")
    assert import_default_resources(target, archive)["failed"] is None
    assert UserSettings(target.data_root).value == {"pages": {"mirror.settings": defaults}, "tasks": {}}

    existing = ManifestManager(tmp_path / "existing")
    existing.data_root.mkdir()
    local = {"mirror_teams": [7], "floor_gift_debuffs": ["Burn"], "star_levels": {"other": 1},
             "star_selected": ["other"], "theme_packs": {"preferences": {"ASEA": "avoid"}}}
    UserSettings(existing.data_root).save("pages", "mirror.settings", local)
    with closing(SharingPackage(archive, existing.data_root)) as package:
        settings_obj, = (obj for obj in package.objects if obj["kind"] == "page_settings")
        assert settings_obj["id"] == "mirror.settings"
        doc = page_settings_groups(settings_obj["id"], package.files(settings_obj))
        assert doc["settings"] == defaults
        assert set(doc["groups"]) == {"gifts", "starlight", "theme_packs"}
        number = settings_obj["number"]
        checks = inspect_objects(existing, package)
        assert checks[number]["groups"]["starlight"]["conflict"]
        result = import_selected(existing, package, checks, {number}, asset_actions={}, reviewed={},
                                 settings_groups={number: set(doc["groups"])}, confirm_settings_overwrites=True)
        assert result["failed"] is None
        objects = [{**obj, "files": package.files(obj)} for obj in package.objects if obj["kind"] != "page_settings"]
        invalid = tmp_path / "whole-page.zip"
        save_package([*objects, *build_export(manager, {"page_settings": ["mirror.settings"]})], invalid)

        legacy = tmp_path / "legacy-defaults.zip"
        legacy_settings = {key: defaults[key] for key in ("shop_gifts", "theme_packs")}
        save_package([*objects, {**settings_obj, "files": {"defaults.json": json_bytes(legacy_settings)}}], legacy)

        unexpected = tmp_path / "unexpected-defaults.zip"
        doc["groups"]["starlight"]["fields"]["floor_gift_debuffs"] = None
        doc["settings"]["floor_gift_debuffs"] = ["Poise"]
        save_package([*objects, {**settings_obj, "files": {GROUPED_SETTINGS_FILE: json_bytes(doc)}}], unexpected)

    assert UserSettings(existing.data_root).value["pages"]["mirror.settings"] == {
        **local, **defaults, "star_levels": {"other": 1, "guidance": 2},
        "theme_packs": {"preferences": {"ASEA": "avoid", "theme-id": "prefer"}},
    }
    for invalid_package in (invalid, unexpected):
        with closing(SharingPackage(invalid_package, existing.data_root)) as package:
            with pytest.raises(ValueError, match="只允许镜牢"):
                check_default_package(package)
    legacy_target = ManifestManager(tmp_path / "legacy")
    assert import_default_resources(legacy_target, legacy)["failed"] is None
    assert UserSettings(legacy_target.data_root).value["pages"] == {"mirror.settings": legacy_settings}


def test_prepare_default_resource_keeps_previous_export_if_validation_fails(source, tmp_path, monkeypatch):
    from scripts import prepare_default_resource as prepare

    packaging = tmp_path / "packaging"
    packaging.mkdir()
    archive = packaging / "default-resources.zip"
    monkeypatch.setattr(prepare, "ROOT", tmp_path)
    monkeypatch.setattr(prepare, "default_data_root", lambda: source[0].data_root)
    prepare.main()
    with closing(SharingPackage(archive, tmp_path)) as package:
        prepare.check_default_package(package)
    previous = archive.read_bytes()
    metadata = archive.with_suffix(".txt")
    previous_metadata = metadata.read_bytes()

    def reject(package):
        raise ValueError("invalid resource package")

    monkeypatch.setattr(prepare, "check_default_package", reject)
    with pytest.raises(ValueError, match="invalid resource package"):
        prepare.main()
    assert archive.read_bytes() == previous
    assert metadata.read_bytes() == previous_metadata
    assert set(packaging.iterdir()) == {archive, metadata}


def test_prepare_default_resource_rolls_back_time_if_zip_replace_fails(source, tmp_path, monkeypatch):
    from scripts import prepare_default_resource as prepare

    packaging = tmp_path / "packaging"
    packaging.mkdir()
    archive = packaging / "default-resources.zip"
    metadata = archive.with_suffix(".txt")
    archive.write_bytes(b"previous archive")
    metadata.write_bytes(b"previous metadata")
    monkeypatch.setattr(prepare, "ROOT", tmp_path)
    monkeypatch.setattr(prepare, "default_data_root", lambda: source[0].data_root)
    replace = Path.replace

    def refuse_archive(self, target):
        if target == archive:
            raise PermissionError("archive is in use")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", refuse_archive)
    with pytest.raises(PermissionError, match="archive is in use"):
        prepare.main()
    assert archive.read_bytes() == b"previous archive"
    assert metadata.read_bytes() == b"previous metadata"
    assert set(packaging.iterdir()) == {archive, metadata}


def test_uuid_collision_gets_new_identity_without_default_changes(source, tmp_path):
    manager, _ = source
    identity = catalog(manager)["workflow"][0]
    archive = tmp_path / "share.zip"
    save_package(build_export(manager, {"workflow": [identity]}), archive)
    old = (manager.manifests_dir / f"{identity}.json").read_bytes()
    (manager.manifests_dir / "default.json").write_text(json.dumps({"manifest_id": identity}), encoding="utf-8")
    package = SharingPackage(archive)
    try:
        checks = inspect_objects(manager, package)
        assert checks[0]["uuid_conflict"] and checks[0]["manifest_id"] != identity
        result = import_selected(manager, package, checks, {0}, asset_actions={}, reviewed={})
        assert result["failed"] is None
        assert (manager.manifests_dir / f"{identity}.json").read_bytes() == old
        assert manager.default_manifest_id() == identity
    finally:
        package.close()


def test_parent_asset_replacement_preserves_unselected_child_and_rolls_back(source, tmp_path, monkeypatch):
    manager, _ = source
    original = asset_files(manager.data_root, "ui")
    child = asset_files(manager.data_root, "ui/child")
    replacement = {f"{digest(png('yellow'))}.png": png("yellow"), "asset-tag.json": b"{}"}
    from lalc.sharing import files_version
    rename = Path.rename
    def fail(path, target):
        if path.parent.name == "new":
            raise OSError("commit failed")
        return rename(path, target)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", fail)
        with pytest.raises(OSError, match="commit failed"):
            replace_asset(manager.data_root, "ui", replacement, files_version(original))
    assert asset_files(manager.data_root, "ui") == original
    replace_asset(manager.data_root, "ui", replacement, files_version(original))
    assert asset_files(manager.data_root, "ui") == replacement
    assert asset_files(manager.data_root, "ui/child") == child


def test_import_stops_after_first_failure_and_keeps_completed(source, tmp_path, monkeypatch):
    manager, _ = source
    archive = tmp_path / "share.zip"
    save_package(build_export(manager, catalog(manager)), archive)
    target = ManifestManager(tmp_path / "target")
    package = SharingPackage(archive)
    try:
        checks = inspect_objects(target, package)
        monkeypatch.setattr("lalc.sharing.replace_asset", lambda *args: (_ for _ in ()).throw(OSError("disk full")))
        result = import_selected(target, package, checks, set(checks), asset_actions={}, reviewed={}, allow_unreviewed=True)
        assert len(result["completed"]) == 1
        assert result["failed"]["kind"] == "assets" and len(result["unprocessed"]) == 3
        assert (target.manifests_dir / f"{package.objects[0]['id']}.json").exists()
        assert not (target.data_root / "pages").exists()
    finally:
        package.close()


@pytest.mark.parametrize("bad", ["../escape", "/absolute", "C:/escape", "objects/0/CON.txt", "objects/0/a."])
def test_unsafe_zip_members_are_rejected(tmp_path, bad):
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as stream:
        stream.writestr(bad, b"bad")
    with pytest.raises(ValueError):
        SharingPackage(archive)


@pytest.mark.parametrize("attack", ["hash", "extra", "symlink", "case", "duplicate", "version", "size"])
def test_archive_index_and_members_must_agree(tmp_path, attack):
    files = {"page.py": b'PAGE_ID="test"\nPAGE_NAME="Test"'}
    index = _index([{"kind": "pages", "id": "sample.py", "files": files}])
    if attack == "hash":
        index["objects"][0]["files"]["page.py"]["sha256"] = "0" * 64
    if attack == "version":
        index["version"] = True
    if attack == "size":
        index["objects"][0]["files"]["page.py"]["size"] = 1
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as stream:
        stream.writestr("sharing.json", json_bytes(index))
        name = "objects/0/page.py"
        if attack == "symlink":
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            stream.writestr(info, files["page.py"])
        else:
            stream.writestr(name, files["page.py"])
        if attack in {"extra", "case", "duplicate"}:
            with pytest.warns(UserWarning) if attack == "duplicate" else __import__('contextlib').nullcontext():
                stream.writestr(name if attack == "duplicate" else "Objects/0/a" if attack == "case" else "unlisted", b"extra")
    with pytest.raises(ValueError):
        SharingPackage(archive)


def test_unreviewed_requires_confirmation_and_known_id_conflicts_block(source, tmp_path):
    manager, marker = source
    archive = tmp_path / "pages.zip"
    save_package(build_export(manager, {"pages": ["sample.py"]}), archive)
    target = ManifestManager(tmp_path / "target")
    package = SharingPackage(archive)
    try:
        checks = inspect_objects(target, package)
        outcome = import_selected(target, package, checks, {0}, asset_actions={}, reviewed={})
        assert outcome["failed"] and not marker.exists()
        other = target.data_root / "pages/other"
        other.mkdir(parents=True)
        (other / "page.py").write_text('PAGE_ID="sharing.sample"\nPAGE_NAME="Other"', encoding="utf-8")
        with pytest.raises(ValueError, match="PAGE_ID"):
            import_selected(target, package, checks, {0}, asset_actions={}, reviewed={}, allow_unreviewed=True)
        assert not (target.data_root / "pages/sample").exists()
    finally:
        package.close()


def test_staging_survives_zip_removal_and_detects_staging_changes(source, tmp_path, monkeypatch):
    manager, _ = source
    objects = build_export(manager, {"pages": ["sample.py"]})
    archive = tmp_path / "share.zip"
    save_package(objects, archive)
    package = SharingPackage(archive)
    try:
        archive.unlink()
        package.verify()
        member = package.objects[0]["root"] / "page.py"
        member.write_bytes(b"changed")
        with pytest.raises(ValueError, match="暂存包内容已变化"):
            package.verify()
    finally:
        package.close()


def test_history_reference_cannot_read_outside_its_log(tmp_path):
    files = {"log/log-format.json": b'{"format":"lalc-agent-log","version":1}',
             "log/events.jsonl": (json.dumps({"$lalc_log": {"path": "../private.json", "sha256": "0" * 64, "kind": "json"}}) + "\n").encode(),
             "candidate/private.json": b'"private"'}
    path = tmp_path / "history.zip"
    save_package([{"kind": "history", "id": "external", "files": files}], path)
    package = SharingPackage(path)
    try:
        checks = inspect_objects(ManifestManager(tmp_path / "target"), package)
        assert "相对路径" in checks[0]["errors"][0]
        assert not (tmp_path / "target").exists()
    finally:
        package.close()


def test_large_history_images_keep_original_and_offer_readable_preview(source, tmp_path):
    import random
    manager, _ = source
    identity = catalog(manager)["history"][0]
    image = Image.frombytes("RGB", (1024, 1024), random.Random(0).randbytes(1024 * 1024 * 3))
    stream = BytesIO()
    image.save(stream, format="PNG")
    original = stream.getvalue()
    assert len(original) > 2 * 1024 * 1024
    log = RepairLog(manager.data_root, path=manager.data_root / identity / "log")
    log.record({"type": "message_end", "message": {"role": "user", "content": [
        {"type": "image", "mimeType": "image/png", "data": base64.b64encode(original).decode()}]}})
    path = tmp_path / "large-history.zip"
    save_package(build_export(manager, {"history": [identity]}), path)
    package = SharingPackage(path)
    target = ManifestManager(tmp_path / "target")
    try:
        checks = inspect_objects(target, package)
        assert not checks[0]["errors"], checks
        outcome = import_selected(target, package, checks, {0}, asset_actions={}, reviewed={})
        assert outcome["failed"] is None, outcome
        folder = Path(outcome["completed"][0]["path"])
        assert any(path.read_bytes() == original for path in (folder / "log/objects").glob("*.bin"))
        preview, = (folder / "readable/images").glob("*.jpg")
        metadata, picture = KnowledgeLibrary(target.data_root, lambda: None).read(preview.relative_to(target.data_root / "knowledge").as_posix())
        assert metadata["mime_type"] == "image/jpeg" and picture
    finally:
        package.close()


def test_target_asset_changes_require_recheck_even_when_skip_was_chosen(source, tmp_path):
    manager, _ = source
    path = tmp_path / "asset.zip"
    save_package(build_export(manager, {"assets": ["ui"]}), path)
    package = SharingPackage(path)
    try:
        checks = inspect_objects(manager, package)
        put_asset(manager.data_root, "ui", png("pink"))
        before = asset_files(manager.data_root, "ui")
        result = import_selected(manager, package, checks, {0}, asset_actions={0: "skip"}, reviewed={})
        assert result["failed"] and asset_files(manager.data_root, "ui") == before
    finally:
        package.close()


def test_hidden_resource_files_are_preserved_without_privacy_filtering(source, tmp_path):
    manager, _ = source
    folder = manager.data_root / "pages/sample/.images"
    folder.mkdir()
    (folder / "banner.png").write_bytes(png("green"))
    objects = build_export(manager, {"pages": ["sample.py"]})
    assert objects[0]["files"][".images/banner.png"] == png("green")
    path = tmp_path / "hidden.zip"
    save_package(objects, path)
    package = SharingPackage(path)
    try:
        target = ManifestManager(tmp_path / "target")
        checks = inspect_objects(target, package)
        result = import_selected(target, package, checks, {0}, asset_actions={}, reviewed={}, allow_unreviewed=True)
        assert result["failed"] is None
        assert (target.data_root / "pages/sample/.images/banner.png").read_bytes() == png("green")
    finally:
        package.close()


@pytest.mark.parametrize("name", [".GiT", ".gıt"])
def test_windows_case_alias_cannot_smuggle_git_configuration(tmp_path, name):
    files = {"page.py": b'PAGE_ID="sample"\nPAGE_NAME="Sample"', f"assets/{name}/config": b"[core]"}
    metadata = {"format": "lalc-sharing", "version": 1, "objects": [{"kind": "pages", "id": "sample.py",
                "files": {name: {"size": len(content), "sha256": digest(content)} for name, content in files.items()}}]}
    path = tmp_path / "git.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("sharing.json", json_bytes(metadata))
        for name, content in files.items():
            archive.writestr("objects/0/" + name, content)
    with pytest.raises(ValueError, match="索引"):
        SharingPackage(path)


def test_history_keeps_invalid_candidate_and_raw_snapshots(source, tmp_path):
    manager, _ = source
    session, = (manager.data_root / "developer-sessions").iterdir()
    for relative in ("candidate/manifest.json", "log/baseline/manifest.json", "log/round-1/original/manifest.json", "log/tool-1-page-package/resources/data.json"):
        path = session / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"{broken candidate")
    (session / "page-drafts/binary.txt").write_bytes(b"\xff\xfe")
    objects = build_export(manager, {"history": catalog(manager)["history"]})
    archive = tmp_path / "history.zip"
    save_package(objects, archive)
    package = SharingPackage(archive)
    try:
        target = ManifestManager(tmp_path / "target")
        checks = inspect_objects(target, package)
        assert not any(check["errors"] for check in checks.values()), checks
        outcome = import_selected(target, package, checks, set(checks), asset_actions={}, reviewed={})
        assert outcome["failed"] is None, outcome
        imported, = (target.data_root / "knowledge/imported-agent-history").iterdir()
        assert (imported / "candidate/manifest.json").read_bytes() == b"{broken candidate"
        assert (imported / "page-drafts/binary.txt").read_bytes() == b"\xff\xfe"
        assert any("{broken candidate" in path.read_text(encoding="utf-8") for path in (imported / "readable").glob("*.txt"))
    finally:
        package.close()


def test_history_repeated_reference_expansion_is_bounded(tmp_path, monkeypatch):
    from lalc.agent_log import LogStore, MARKER
    from lalc.sharing import validate_history
    root = tmp_path / "history"
    log = root / "log"
    log.mkdir(parents=True)
    store = LogStore(log)
    leaf = store._put(b"x" * 64, "txt")
    repeated = store._put(json_bytes([leaf] * 10), "json")
    (log / "events.jsonl").write_text(json.dumps(repeated) + "\n", encoding="utf-8")
    monkeypatch.setattr("lalc.sharing.available_memory", lambda: len(json_bytes([leaf] * 10)) + 100)
    with pytest.raises(ValueError, match="展开超过大小限制"):
        validate_history(root)


def test_history_repeated_images_are_verified_once(tmp_path, monkeypatch):
    import lalc.sharing as sharing
    from lalc.agent_log import LogStore, MARKER
    root = tmp_path / "history"
    log = root / "log"
    log.mkdir(parents=True)
    image = png("green")
    stored = LogStore(log)._put(image, "bin")[MARKER]
    reference = {MARKER: {**stored, "base64": True}}
    (log / "events.jsonl").write_text(json.dumps([reference] * 5) + "\n", encoding="utf-8")
    calls = []
    original = sharing.FileContent.from_path
    def counted(path):
        if path.suffix == ".bin":
            calls.append(path)
        return original(path)
    monkeypatch.setattr(sharing.FileContent, "from_path", counted)
    sharing.validate_history(root)
    assert len(calls) == 1


def test_page_import_preserves_local_availability_and_reserves_disabled_task_ids(source, tmp_path):
    """Sharing 不携带或重置本机启停状态，停用页的第二个任务也参与冲突检查。"""
    from lalc.user_pages import PageAvailability
    manager, _ = source
    code = 'PAGE_ID="sharing.sample"\nPAGE_NAME="Sample"\nTASKS=[{"id":"first","name":"First","show_task_count":True},{"id":"second","name":"Second","show_task_count":False}]\n'
    (manager.data_root / 'pages/sample/page.py').write_text(code, encoding="utf-8")
    PageAvailability(manager.data_root).set_enabled('sample.py', False)
    archive = tmp_path / 'pages-state.zip'
    save_package(build_export(manager, {'pages': ['sample.py']}), archive)
    target = ManifestManager(tmp_path / 'target')
    from contextlib import closing
    with closing(SharingPackage(archive)) as package:
        PageAvailability(target.data_root).set_enabled('sample.py', False)
        checks = inspect_objects(target, package)
        result = import_selected(target, package, checks, {0}, asset_actions={}, reviewed={}, allow_unreviewed=True)
        assert result['failed'] is None
        assert not PageAvailability(target.data_root).enabled('sample.py')
        PageAvailability(target.data_root).set_enabled('sample.py', True)
        checks = inspect_objects(target, package)
        result = import_selected(target, package, checks, {0}, asset_actions={}, reviewed={}, allow_unreviewed=True)
        assert result['failed'] is None and PageAvailability(target.data_root).enabled('sample.py')
        other = target.data_root / 'pages/other'
        other.mkdir()
        (other / 'page.py').write_text(code.replace('sharing.sample', 'other').replace('"first"', '"third"'), encoding="utf-8")
        PageAvailability(target.data_root).set_enabled('other.py', False)
        with pytest.raises(ValueError, match='TASKS'):
            import_selected(target, package, checks, {0}, asset_actions={}, reviewed={}, allow_unreviewed=True)


def test_skill_complete_roundtrip_conflicts_and_stale_target(source, tmp_path):
    manager, _ = source
    folder = manager.data_root / 'skills/custom'
    (folder / 'references').mkdir(parents=True)
    (folder / 'SKILL.md').write_bytes(b'guidance')
    (folder / 'references/info.txt').write_bytes(b'reference')
    assert catalog(manager)['skills'] == ['custom']
    archive = tmp_path / 'skills.zip'
    save_package(build_export(manager, {'skills': ['custom']}), archive)
    target = ManifestManager(tmp_path / 'skill-target')
    with_package = SharingPackage(archive)
    try:
        def apply(checks, actions):
            return import_selected(target, with_package, checks, {0}, asset_actions=actions, reviewed={})
        checks = inspect_objects(target, with_package)
        assert not checks[0]['errors']
        assert apply(checks, {})['failed'] is None
        local = target.data_root / 'skills/custom'
        assert (local / 'references/info.txt').read_bytes() == b'reference'
        checks = inspect_objects(target, with_package)
        assert checks[0]['same']
        assert apply(checks, {})['completed'][0]['status'] == 'skipped'
        (local / 'obsolete.txt').write_bytes(b'old')
        checks = inspect_objects(target, with_package)
        assert checks[0]['conflict']
        assert apply(checks, {})['failed']
        assert apply(checks, {0: 'skip'})['completed'][0]['status'] == 'skipped'
        (local / 'SKILL.md').write_bytes(b'changed')
        assert apply(checks, {0: 'replace'})['failed']
        checks = inspect_objects(target, with_package)
        assert apply(checks, {0: 'replace'})['failed'] is None
        assert not (local / 'obsolete.txt').exists()
    finally:
        with_package.close()


def test_skill_replace_rolls_back_directory_on_commit_failure(tmp_path, monkeypatch):
    from lalc.sharing import skill_files, files_version, replace_skill
    folder = tmp_path / 'skills/custom'
    folder.mkdir(parents=True)
    (folder / 'SKILL.md').write_bytes(b'old')
    before = files_version(skill_files(tmp_path, 'custom'))
    rename = Path.rename
    def fail_new(path, target):
        if path.name == 'new':
            raise OSError('commit failed')
        return rename(path, target)
    monkeypatch.setattr(Path, 'rename', fail_new)
    with pytest.raises(OSError, match='commit failed'):
        replace_skill(tmp_path, 'custom', {'SKILL.md': b'new'}, before)
    assert (folder / 'SKILL.md').read_bytes() == b'old'
    assert list(folder.parent.iterdir()) == [folder]


def test_skill_rejects_nested_identity_and_links(tmp_path):
    from lalc.sharing import skill_files
    with pytest.raises(ValueError):
        skill_files(tmp_path, '../escape')
    folder = tmp_path / 'skills/custom'
    folder.mkdir(parents=True)
    (folder / 'SKILL.md').write_bytes(b'guidance')
    (folder / 'linked').symlink_to(folder / 'SKILL.md')
    with pytest.raises(ValueError, match='链接'):
        skill_files(tmp_path, 'custom')
