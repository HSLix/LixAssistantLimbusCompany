"""饰品结构 3。独立完成目录转换、校验、设置提交与中断恢复。"""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import shutil

from .assets import AssetLibrary, ASSET_REF
from .gift_catalog import _read_gift_assets, _read_official_gifts
from .gift_migration_v2 import prepare_gifts, _save_migration
from .runtime import atomic_write_json
from .work_files import create_work_directory


def _tree(root):
    """拒绝链接和未知文件，完整记录每张图、标签、名称引用的摘要。"""
    result = {}
    def visit(folder):
        if folder.is_symlink() or folder.is_junction():
            raise ValueError(f"拒绝迁移链接 {folder}")
        for p in folder.iterdir():
            if p.is_symlink() or p.is_junction():
                raise ValueError(f"拒绝迁移链接 {p}")
            if p.is_dir():
                visit(p)
                continue
            if not p.is_file():
                raise ValueError(str(p))
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
            if p.name not in (ASSET_REF, "asset-tag.json") and p.name != digest + ".png":
                raise ValueError(f"素材文件异常，保留原目录 {p}")
            result[p.relative_to(root).as_posix()] = digest
    visit(root)
    return result


def _recover(ctx, base, active):
    marker = base / "pending.json"
    if not marker.exists():
        return
    key = json.loads(marker.read_text("utf8"))["id"]
    if not isinstance(key, str) or not re.fullmatch(r"gifts-[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", key):
        raise ValueError("迁移记录损坏。")
    backup = base / key
    if backup.is_symlink() or backup.is_junction():
        raise ValueError("迁移备份不能为链接。")
    info = json.loads((backup / "migration.json").read_text("utf8"))
    if info.get("aliases_only"):
        active = active / "_names"
    current = ctx.load().get("shop_gifts")
    saved = backup / "original"
    if current == info["after"] and (
            (info.get("aliases_only") and not active.exists() and saved.exists()) or
            (active.exists() and _tree(active) == info["files"])):
        marker.unlink()
        return
    if current != info["before"]:
        raise ValueError(f"迁移期间设置已变化，请检查 {backup}")
    if saved.exists():
        if _tree(saved) != info["original"]:
            raise ValueError(f"迁移备份有变化，请检查 {backup}")
        if active.exists():
            if _tree(active) != info["files"]:
                raise ValueError(f"迁移期间素材有变化，请检查 {backup}")
            active.rename(backup / "interrupted")
        saved.rename(active)
    marker.unlink()


def is_flat(folder):
    return bool(re.fullmatch(r"g[0-9]+|custom_[0-9a-f]+", folder.name))


def recover(ctx):
    root = ctx.store.path.parent
    base = root / "migration-backups"
    if base.is_symlink() or base.is_junction() or ctx.store.path.is_symlink():
        raise ValueError("设置或备份不能为链接。")
    _recover(ctx, base, AssetLibrary(root).directory("mirror/gift"))


def migrate(ctx):
    root = ctx.store.path.parent
    library = AssetLibrary(root)
    active = library.directory("mirror/gift")
    base = root / "migration-backups"
    if base.is_symlink() or base.is_junction() or ctx.store.path.is_symlink():
        raise ValueError("设置或备份不能为链接。")
    _recover(ctx, base, active)
    if not active.is_dir():
        return
    page = ctx.load()
    old = page.get("shop_gifts")
    if (old or {}).get("layout", 0) > 3:
        raise ValueError("请先升级 LALC。")
    if all(is_flat(d) for d in active.iterdir()):
        if ((old or {}).get("layout") != 3 or (old or {}).get("schema") != 2) and any(active.iterdir()):
            # 全新安装没有旧素材，直接创建 ID 档案，无须复制图片。
            updated, _, groups = prepare_gifts(ctx, None)
            if groups:
                _save_migration(ctx, page, {**updated, "layout": 3})
        return
    groups, aliases = _read_gift_assets(ctx)
    if not groups:
        return
    if any(issue for _, issue, _ in aliases.values()):
        return "存在未解决的名称引用，请先在饰品管理中检查。原素材已保留。"
    snapshot = groups, aliases, _read_official_gifts(ctx)
    updated = deepcopy(prepare_gifts(ctx, snapshot)[0])
    targets = {}
    for identity, item in updated["items"].items():
        path = item["asset"]
        if path not in groups:
            continue
        if not re.fullmatch(r"official:[0-9]+|custom:[0-9a-f]{32}", identity):
            raise ValueError(f"未知饰品 ID {identity}")
        leaf = identity.replace("official:", "g").replace("custom:", "custom_")
        dest = path if path.count("/") == 2 else "mirror/gift/" + leaf
        if dest in targets.values() or path in targets:
            raise ValueError("多个档案指向同一素材，请先人工处理。")
        targets[path] = dest
        item["asset"] = dest
        if identity.startswith("custom:") and item.get("official"):
            item["bound_locales"] = sorted({alias.split("/")[3] for alias, data in aliases.items()
                                            if data[0] == path} | set(item.get("bound_locales", ())))
    if set(targets) != set(groups):
        raise ValueError("存在未建档的饰品，取消清理。")
    prefs = updated["preferences"]
    for source, target in targets.items():
        if source != target and target in prefs and prefs[target] != prefs.get(source):
            raise ValueError("目标倾向冲突，未修改素材。")
        if source in prefs:
            prefs[target] = prefs.pop(source)
    updated["layout"] = 3
    if all(path == target for path, target in targets.items()) and aliases:
        # 自维护产生的新名称在归档后只备份引用，不重复复制整套模板。
        names = active / "_names"
        original = _tree(names)
        allowed = {key.removeprefix("mirror/gift/_names/") + "/" + ASSET_REF for key in aliases}
        if set(original) != allowed:
            raise ValueError("名称目录中含未知文件，保留原目录。")
        base.mkdir(exist_ok=True)
        backup = Path(create_work_directory(dir=base, prefix="gifts-"))
        atomic_write_json(backup / "migration.json", {"before": old, "after": updated,
                         "aliases_only": True, "original": original, "files": {}})
        marker = base / "pending.json"
        atomic_write_json(marker, {"id": backup.name})
        try:
            names.rename(backup / "original")
            ctx.save({**page, "shop_gifts": updated})
        except BaseException:
            _recover(ctx, base, active)
            raise
        marker.unlink()
        return
    original = _tree(active)
    expected = {}
    for file, digest in original.items():
        folder, name = file.rsplit("/", 1) if "/" in file else ("", file)
        path = "mirror/gift/" + folder
        if path in aliases and name == ASSET_REF:
            continue
        if path not in targets or name == ASSET_REF:
            raise ValueError(f"存在未识别的素材，保留原目录 {file}")
        expected[targets[path].split("/")[-1] + "/" + name] = digest
    for ref in library.root.rglob(ASSET_REF):
        if not ref.is_relative_to(active) and library.reference(ref.parent.relative_to(library.root).as_posix()) in targets:
            raise ValueError(f"其他目录仍引用旧素材 {ref}")
    base.mkdir(exist_ok=True)
    backup = Path(create_work_directory(dir=base, prefix="gifts-"))
    staging = backup / "staging"
    staging.mkdir()
    for source, target in targets.items():
        shutil.copytree(library.directory(source), staging / target.split("/")[-1], symlinks=True)
    if _tree(staging) != expected or _tree(active) != original:
        raise ValueError("迁移校验失败，原素材保留。")
    atomic_write_json(backup / "migration.json", {"before": old, "after": updated,
                                                 "original": original, "files": expected})
    marker = base / "pending.json"
    atomic_write_json(marker, {"id": backup.name})
    try:
        active.rename(backup / "original")
        staging.rename(active)
        ctx.save({**page, "shop_gifts": updated})
    except BaseException:
        _recover(ctx, base, active)
        raise
    marker.unlink()
