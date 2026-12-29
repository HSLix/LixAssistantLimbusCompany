"""由开发工作台批准的饰品合并及失败回滚。"""

from pathlib import Path
import shutil

from .assets import ASSET_REF, GIFT_NAMES, AssetLibrary
from .runtime import atomic_write_json
from .user_pages import UserSettings
from .work_files import create_work_directory


def gift_merge_plan(library: AssetLibrary, source, target, keep_names=None, preference=None):
    """预览两件主素材的图片、引用与偏好，列出必须由用户决定的冲突。"""
    if source == target:
        raise ValueError("需要两件不同的饰品素材。")
    inventory = {}
    for name in (source, target):
        parts = library.directory(name).relative_to(library.root.resolve()).parts
        hashes = library._image_hashes(name)
        if (len(parts) not in (3, 4) or parts[:2] != ("mirror", "gift") or parts[2] == "_names"
                or not hashes or library.reference(name) is not None):
            raise ValueError(f"请选择具体的饰品主素材：{name}")
        folder = library.directory(name)
        if any(file.is_symlink() or file.is_junction() or not file.is_file()
               or (file.name != "asset-tag.json" and file.stem not in hashes)
               for file in folder.iterdir()):
            raise ValueError(f"饰品目录包含额外内容：{name}")
        inventory[name] = {"hashes": hashes, "tags": library._tag_mapping(name)}

    refs = {alias: owner for group in library.root.iterdir() if group.is_dir() and not group.name.startswith(".")
            for alias, owner in library.references(group.name).items() if owner in inventory}
    locales = {}
    for alias in refs:
        if alias.startswith(GIFT_NAMES + "/"):
            locales.setdefault(alias.split("/")[3], []).append(alias)
    selected = {}
    conflicts = []
    for locale, aliases in locales.items():
        choice = (keep_names or {}).get(locale)
        if len(aliases) == 1:
            selected[locale] = aliases[0]
        elif choice in aliases:
            selected[locale] = choice
        else:
            conflicts.append(f"{locale}：请选择保留的名称（{', '.join(aliases)}）")
    changes = {alias: target if not alias.startswith(GIFT_NAMES + "/") or alias in selected.values() else None
               for alias in refs}

    settings = UserSettings(library.data_root)
    page = settings.value["pages"].get("mirror.settings")
    preferences = (page or {}).get("shop_gifts", {}).get("preferences", {})
    old = {name: preferences.get(name) for name in inventory}
    active = {value for value in old.values() if value in ("prefer", "consume")}
    if len(active) > 1 and preference not in active:
        conflicts.append("两件饰品的获取偏好冲突，请明确选择。")
    final = preference if preference in active else next(iter(active), "default")
    return {"source": source, "target": target, "assets": inventory, "aliases": refs, "changes": changes,
            "preferences": old, "preference": final, "conflicts": conflicts}


def commit_gift_merge(library: AssetLibrary, plan):
    """写入合并结果；异常时恢复原目录、引用和偏好。"""
    if plan["conflicts"]:
        raise ValueError("需要先解决饰品合并冲突。")
    source, target = plan["source"], plan["target"]
    source_dir, target_dir = library.directory(source), library.directory(target)
    settings = UserSettings(library.data_root)
    current = settings.value["pages"].get("mirror.settings")
    page = current or {}
    groups = page.get("shop_gifts", {})
    prefs = dict(groups.get("preferences", {}))
    prefs.pop(source, None)
    prefs[target] = plan["preference"]
    work = Path(create_work_directory(dir=library.root, prefix=".gift-merge-"))
    staged = work / "merged"
    source_saved, target_saved = work / "source", work / "target"
    aliases_changed = []
    published = False
    try:
        staged.mkdir()
        tags = {}
        for name in (source, target):
            for sha in plan["assets"][name]["hashes"]:
                image = library.read({"path": f"{name}/{sha}.png", "sha256": sha})
                path = staged / f"{sha}.png"
                if not path.exists():
                    path.write_bytes(image)
                values = plan["assets"][name]["tags"].get(sha, [])
                if sha not in tags:
                    tags[sha] = list(values)
                elif values:
                    tags[sha] = list(values) + [value for value in tags[sha] if value not in values]
        atomic_write_json(staged / "asset-tag.json", tags)
        source_dir.rename(source_saved)
        target_dir.rename(target_saved)
        staged.rename(target_dir)
        published = True
        for alias, new in plan["changes"].items():
            folder = library.directory(alias)
            ref = folder / ASSET_REF
            if new is None:
                ref.unlink()
                aliases_changed.append(alias)
                folder.rmdir()
            elif plan["aliases"][alias] != new:
                atomic_write_json(ref, {"target": new})
                aliases_changed.append(alias)
        updated = {**groups, "preferences": prefs}
        if "items" in groups:
            updated["items"] = {key: ({**row, "preference": prefs[target]} if row.get("asset") == target else row)
                                for key, row in groups["items"].items() if row.get("asset") != source}
        settings.save("pages", "mirror.settings", {**page, "shop_gifts": updated},
                      expected=current)
    except BaseException:
        try:
            for alias in reversed(aliases_changed):
                folder = library.directory(alias)
                folder.mkdir(parents=True, exist_ok=True)
                atomic_write_json(folder / ASSET_REF, {"target": plan["aliases"][alias]})
            if published:
                target_dir.rename(staged)
            if target_saved.exists():
                target_saved.rename(target_dir)
            if source_saved.exists():
                source_saved.rename(source_dir)
        except OSError as error:
            raise OSError(f"合并恢复失败，原素材保留在 {work}") from error
        shutil.rmtree(work)
        raise
    shutil.rmtree(work, ignore_errors=True)
