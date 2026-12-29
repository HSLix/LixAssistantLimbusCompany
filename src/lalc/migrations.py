"""内置资源结构迁移。发布时间只用于选择工作流，不参与结构比较。"""

import json
from uuid import UUID

from .assets import AssetLibrary
from .process_lock import ProcessLock

# 结构声明引入前最后一组 ID 目录组件。只比较清单中的内容标识，不读脚本或发布时间。
_LEGACY_FLAT = {
    "step.mirror_shop_gift_pick": "sha256:0938b48159b24687ba25c3223292a4076eb0776e57887282cff6b6205a21d64a",
    "step.mirror_shop_gift_decision": "sha256:3f1c4519343a77416dfd9757689077976f0bd31b5026afee5cc3663040bfdaf1",
    "step.mirror_sell_gift_slot": "sha256:59bb30c00b70049344cdab5480c3e794924210926dc1f7b09c638e5b73b623d8",
    "sub_workflow.mirror_shop_fuse": "sha256:6627e047ea55adab600e71b0b9fd43512f913e04bb7960c420e7d7c563a32691",
}


def requirements(manifest):
    versions = dict(manifest.get("resource_versions", {}))
    components = manifest.get("components", {})
    gifts = _LEGACY_FLAT.keys() & components.keys()
    if "gifts" not in versions and gifts:
        versions["gifts"] = 3 if all(
            components[key].get("component_id") == _LEGACY_FLAT[key] for key in gifts
        ) else 1
    return versions


def _state(root):
    from .user_pages import UserSettings
    settings = UserSettings(root).value["pages"].get("mirror.settings", {}).get("shop_gifts", {})
    layout = settings.get("layout", 1)
    if type(layout) is not int or layout < 1:
        raise ValueError("饰品目录版本无效。")
    folder = AssetLibrary(root).directory("mirror/gift")
    if folder.is_dir():
        from .gift_migration_v3 import is_flat
        # 导入页面设置可能只携带倾向，不能让已有 ID 目录被旧工作流误用。
        if any(is_flat(child) for child in folder.iterdir()):
            layout = max(layout, 3)
    return settings, folder, layout


def incompatibility(root, manifest, *, running=False):
    """在切换与实际运行前检查。允许选择可向上迁移的版本，禁止反向转换。"""
    for name, version in requirements(manifest).items():
        if type(version) is not int or (name, version) not in HANDLERS:
            return f"资源结构不兼容，{name} v{version} 需要其他版本的 LALC。"
        if name == "gifts":
            settings, folder, current = _state(root)
            if version < current:
                return f"资源结构不兼容。当前饰品结构为 v{current}，所选工作流要求 v{version}。请选择兼容的工作流。"
            if running and (root / "migration-backups/pending.json").exists():
                return "资源迁移尚未完成，请重新加载 LALC。"
            if running and version == 3 and folder.is_dir() and any(folder.iterdir()):
                if settings.get("layout") != 3 or settings.get("schema") != 2:
                    return "请重新加载 LALC 完成饰品资源迁移后再运行。"
    return ""


def _selected(manager):
    """尊重用户固定版本，首次未设置选择策略时沿用已选默认版本。"""
    current = manager.default_manifest_id()
    policy = manager.data_root / "workflow-selection.json"
    if policy.is_file():
        pin = json.loads(policy.read_text("utf8"))["pin"]
        if pin is not None:
            if not isinstance(pin, str) or str(UUID(pin)) != pin:
                raise ValueError("固定工作流编号无效。")
            return pin
    elif current:
        return current
    versions = manager.list_manifests()
    return versions[0]["manifest_id"] if versions else current


def _target(manager):
    identity = _selected(manager)
    if not identity:
        return {}
    path = manager.manifests_dir / (identity + ".json")
    data, errors = manager._read_json(path)
    if errors or not isinstance(data, dict) or data.get("manifest_id") != identity:
        return {}
    return data


def _needs_gifts(root):
    from .gift_migration_v3 import is_flat
    settings, folder, _ = _state(root)
    if not folder.is_dir():
        return False
    children = list(folder.iterdir())
    return bool(children) and (settings.get("layout") != 3 or settings.get("schema") != 2
                               or any(not is_flat(path) for path in children))


def _gift_context(root):
    from .user_pages import PageContext, UserSettings
    # 仅定位 JSON 数据。无需加载或登记页面，即使页面脚本损坏也能恢复上次提交。
    package = root / "pages/mirror"
    if not package.exists() and (root / "pages/mirror.settings").is_dir():
        package = root / "pages/mirror.settings"
    return PageContext(UserSettings(root), "mirror.settings", package)


def _migrate_gifts(root):
    from .gift_migration_v3 import migrate
    return migrate(_gift_context(root))


# 结构 1 仅用于旧数据兼容。结构 3 内部复用 V2 的设置转换，一次提交配置和模板。
HANDLERS = {
    ("gifts", 1): None,
    ("gifts", 3): (_needs_gifts, _migrate_gifts),
}


def _plan(root, data):
    steps = []
    for spec in requirements(data).items():
        handler = HANDLERS[spec]
        if handler and handler[0](root):
            steps.append(handler[1])
    return steps


def migrate_resources(manager, *, progress=None):
    """在创建用户页面前执行。空操作不弹窗，重启恢复优先于版本选择。"""
    from .gift_migration_v3 import recover
    root = manager.data_root
    pending = root / "migration-backups/pending.json"

    def perform():
        with ProcessLock("game"), manager.store_lock():
            if pending.exists():
                recover(_gift_context(root))
            data = _target(manager)
            issue = incompatibility(root, data)
            if issue:
                return issue
            steps = _plan(root, data)
            if steps:
                # 发布清单及其引用的组件必须全部通过静态验证，迁移过程不执行工作流。
                path = manager.manifests_dir / (data["manifest_id"] + ".json")
                checked = manager._prepare(path, saved=True)
                if checked.errors or not checked.manifest or requirements(checked.manifest) != requirements(data):
                    raise ValueError("工作流资源校验失败，未修改饰品。")
                return "\n".join(filter(None, (step(root) for step in steps)))
            return ""

    if not pending.exists():
        data = _target(manager)
        issue = incompatibility(root, data)
        if issue or not _plan(root, data):
            return issue
    return progress(perform) if progress else perform()

