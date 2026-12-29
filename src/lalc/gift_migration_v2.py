"""旧图鉴与倾向转换为 ID 档案，保留独立恢复设置的能力。"""

import json
import re
import uuid

from .gift_catalog import (
    GIFT_SCHEMA, SHOP_GIFTS_KEY, _GiftModel, _gift_settings, _read_gift_assets,
    _read_official_gifts, _check_gift_config,
)
from .process_lock import ProcessLock
from .runtime import atomic_write_json
from .user_pages import UserSettings

PAGE_ID = "mirror.settings"

def _save_migration(context, old, updated):
    """只更新镜牢饰品字段。提交前备份原值，沿用页面设置的比较并原子替换。"""
    root = context.store.path.parent
    if context.requires_reload or context.store.path.is_symlink():
        raise ValueError("配置已变化或存在链接，请重新加载。")
    with ProcessLock("gift-migration:" + str(root.resolve()), blocking=True):
        current = UserSettings(root).value["pages"].get(PAGE_ID)
        if (current or {}) != old:
            raise ValueError("配置在迁移期间发生变化，未写入。")
        backups = root / "gift-migrations"
        if backups.is_symlink() or backups.is_junction():
            raise ValueError("迁移备份目录不能是链接。")
        backups.mkdir(exist_ok=True)
        backup = backups / (uuid.uuid4().hex + ".json")
        atomic_write_json(backup, {"before": (old or {}).get(SHOP_GIFTS_KEY), "after": updated})
        context.save({**(old or {}), SHOP_GIFTS_KEY: updated})
        return backup


def prepare_gifts(context, snapshot):
    """正式页面首次加载与独立脚本共用，不修改图像、名称引用或其他页面。"""
    old = context.load() or {}
    original = (old or {}).get(SHOP_GIFTS_KEY, {})
    _check_gift_config(original)
    if snapshot is None:
        snapshot = (*_read_gift_assets(context), _read_official_gifts(context))
    groups, aliases, catalog = snapshot
    if not catalog:
        raise ValueError("未能读取官方饰品库，未迁移。")
    model = _GiftModel()
    model._context = context
    model._tr = context.translate
    model._official = catalog
    model._saved = original.get("catalog", {})
    model._preferences = dict(original.get("preferences", {}))
    model._config = original
    model._index_asset_groups(groups, aliases)
    gifts = model._merge()
    updated = _gift_settings(original, gifts, groups, model._preferences, model._legacy_ids)
    return updated, gifts, groups


def migrate_gifts(context, *, apply=False, snapshot=None):
    """预览或单独执行旧配置转换，不改动图片。"""
    old = context.load() or {}
    original = old.get(SHOP_GIFTS_KEY, {})
    updated, gifts, groups = prepare_gifts(context, snapshot)
    changed = updated != original and bool(groups or original)
    report = {"changed": changed, "assets": len(groups), "images": sum(map(len, groups.values())),
              "custom": sum(key.startswith("custom:") for key in updated["items"]),
              "review": sum(bool(g.get("duplicate") or g.get("conflict")) for g in gifts.values())}
    if apply and changed:
        report["backup"] = str(_save_migration(context, old, updated))
    return report


def restore_gifts(context, backup):
    """仅撤回仍与备份中迁移结果一致的饰品配置，其他设置保持最新。"""
    root = context.store.path.parent
    folder = root / "gift-migrations"
    if (folder.is_symlink() or folder.is_junction() or backup.is_symlink()
            or backup.resolve().parent != folder.resolve() or not re.fullmatch(r"[0-9a-f]{32}\.json", backup.name)):
        raise ValueError("备份不属于当前数据目录。")
    info = json.loads(backup.read_text("utf8"))
    page = context.load() or {}
    if page.get(SHOP_GIFTS_KEY) != info["after"]:
        raise ValueError("迁移后饰品配置已经变更，拒绝覆盖。")
    before = info["before"]
    if before is None:
        page.pop(SHOP_GIFTS_KEY)
    else:
        _check_gift_config(before)
        page[SHOP_GIFTS_KEY] = before
    context.save(page)
