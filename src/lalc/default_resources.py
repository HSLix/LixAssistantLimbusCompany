"""打包已发布默认资源，并在空白用户目录中显式安装。"""

import json
from pathlib import Path
import sys

from .agent_skills import DEFAULT_SKILL_NAMES
from .manifest import ManifestManager
from .process_lock import ProcessLock
from .runtime import atomic_write_json
from .sharing import (GROUPED_SETTINGS_FILE, MIRROR_SETTINGS_ID, PAGE_DEFAULTS_FILE, SharingPackage,
                      build_export, catalog, import_selected, inspect_objects,
                      page_settings_config, page_settings_groups, save_package)
from .user_pages import UserSettings

DEFAULT_RESOURCE_NAME = "default-resources.zip"
RESOURCE_KINDS = {"workflow", "assets", "pages", "skills"}
MIRROR_DEFAULT_GROUPS = {
    "gifts": {"names": {"zh_CN": "饰品配置", "en_US": "Gift settings"},
              "fields": {"shop_gifts": ["preferences"]}},
    "starlight": {"names": {"zh_CN": "星光强化", "en_US": "Starlight"},
                  "fields": {"star_levels": [], "star_selected": None}},
    "theme_packs": {"names": {"zh_CN": "主题包配置", "en_US": "Theme packs"},
                    "fields": {"theme_packs": ["preferences"]}},
}


def viewed_resource_packages(root):
    """读取本机已打开导入预览的官方包版本。"""
    try:
        value = json.loads((root / "viewed-resource-versions.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def record_viewed_resource(root, resource):
    """同一版本只提示一次，由分享活动互斥保护。"""
    from .resource_version import RESOURCE_VERSION_FORMAT

    version = resource.exported.strftime(RESOURCE_VERSION_FORMAT)
    viewed = viewed_resource_packages(root)
    if version not in viewed:
        viewed[version] = resource.uploaded.isoformat()
        atomic_write_json(root / "viewed-resource-versions.json", viewed)


def installed_resource_version(root):
    """仅完整导入后记为已安装，预览和取消不影响版本。"""
    try:
        value = json.loads((root / "installed-resource.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    return value.get("version") if isinstance(value, dict) and isinstance(value.get("version"), str) else None


def first_official_import(root):
    """已有资源的旧用户和曾导入后清理的用户都保留自己的配置。"""
    return not (root / "installed-resource.json").exists() and is_empty_for_default_resources(root)


def official_names(package, language):
    """从包内分组元数据读取配置名，旧整页配置回退到页面标识。"""
    names = []
    for obj in package.objects:
        if obj["kind"] != "page_settings":
            continue
        files = package.files(obj)
        if GROUPED_SETTINGS_FILE in files:
            groups = page_settings_groups(obj["id"], files)["groups"]
            if language == "zh_TW":
                from .i18n import display_name
                names.extend(display_name(group["names"], key, language) for key, group in groups.items())
            else:
                names.extend(group["names"].get(language, key) for key, group in groups.items())
        else:
            names.append(obj["id"])
    return list(dict.fromkeys(names))


def bundled_names(root, path, language):
    """首次确认前只读取校验过的随包配置名称。"""
    package = SharingPackage(path, root)
    try:
        check_default_package(package)
        return official_names(package, language)
    finally:
        package.close()


def bundled_default_resources():
    """资源包与 Windows 程序并列交付。"""
    return Path(sys.executable).parent / DEFAULT_RESOURCE_NAME if getattr(sys, "frozen", False) else None


def export_default_resources(source, destination):
    """导出正式资源及已保存的镜牢饰品、星光强化和主题包配置。"""
    manager = ManifestManager(source)
    with ProcessLock("game"):
        available = catalog(manager, include_private=False)
        selection = {"workflow": available["workflow"][:1], "assets": available["assets"],
                     "pages": available["pages"],
                     "skills": sorted(set(DEFAULT_SKILL_NAMES) | set(available["skills"]))}
        if missing := [kind for kind, entries in selection.items() if not entries]:
            raise ValueError(f"默认资源目录缺少可导出的内容：{', '.join(missing)}")
        mirror = UserSettings(manager.data_root).value["pages"].get(MIRROR_SETTINGS_ID, {})
        groups = {}
        for key, group in MIRROR_DEFAULT_GROUPS.items():
            if fields := {field: path for field, path in group["fields"].items() if field in mirror}:
                groups[key] = {**group, "fields": fields}
        settings_groups = {}
        if groups:
            selection["page_settings"] = [MIRROR_SETTINGS_ID]
            settings_groups[MIRROR_SETTINGS_ID] = {"names": {"zh_CN": "镜牢设置", "en_US": "Mirror settings"},
                                                  "groups": groups}
        objects = build_export(manager, selection, builtin_skills=True, settings_groups=settings_groups)
        save_package(objects, destination)
    return {kind: len(entries) for kind, entries in selection.items()}


def check_default_package(package):
    """校验随包资源和允许公开发布的镜牢配置，兼容旧默认包。"""
    kinds = [obj["kind"] for obj in package.objects]
    if set(kinds) - {"page_settings"} != RESOURCE_KINDS or kinds.count("workflow") != 1:
        raise ValueError("默认资源包需要一个 Workflow、Assets、页面及 Skills。")
    for obj in package.objects:
        if obj["kind"] == "page_settings":
            files = package.files(obj)
            if set(files) == {PAGE_DEFAULTS_FILE}:
                page_settings_config(obj["id"], files)
                continue
            message = "默认资源包只允许镜牢的饰品、星光强化和主题包配置。"
            if obj["id"] != MIRROR_SETTINGS_ID or set(files) != {GROUPED_SETTINGS_FILE}:
                raise ValueError(message)
            groups = page_settings_groups(obj["id"], files)["groups"]
            for key, group in groups.items():
                allowed = MIRROR_DEFAULT_GROUPS.get(key, {}).get("fields", {})
                if any(allowed.get(field, False) != path for field, path in group["fields"].items()):
                    raise ValueError(message)


def is_empty_for_default_resources(root):
    """程序初始化产生的日志或空目录不妨碍首次安装。"""
    if any(UserSettings(root).value.values()):
        return False
    for name in ("manifests", "components", "assets", "pages", "skills", "page-resources"):
        directory = root / name
        if directory.is_symlink() or directory.is_junction() or directory.is_file():
            return False
        if any(path.name != ".DS_Store" and (not path.is_dir() or path.is_symlink() or path.is_junction())
               for path in directory.rglob("*")):
            return False
    return True


def import_default_resources(manager, path):
    """用户确认后复用分享导入；局部已有资源时提示用普通导入。"""
    if not is_empty_for_default_resources(manager.data_root):
        raise ValueError("已有用户资源，请使用常规分享包导入。")
    package = SharingPackage(path, manager.data_root)
    try:
        check_default_package(package)
        checks = inspect_objects(manager, package)
        errors = [message for check in checks.values() for message in check["errors"]]
        if errors:
            raise ValueError("\n".join(errors))
        if not is_empty_for_default_resources(manager.data_root):
            raise ValueError("导入期间出现了用户资源，请使用常规分享包导入。")
        groups = {number: set(check["groups"]) for number, check in checks.items() if "groups" in check}
        selected = {obj["number"] for obj in package.objects
                    if obj["kind"] != "page_settings" or first_official_import(manager.data_root)}
        result = import_selected(manager, package, checks, selected, asset_actions={}, reviewed={},
                                 allow_unreviewed=True, settings_groups=groups)
        if failed := result["failed"]:
            raise ValueError(f"已导入 {len(result['completed'])} 项，{failed['id']} 导入失败：{failed['error']}")
        from .framework_update import installed_build
        version = installed_build().get("default_resources_version") if path == bundled_default_resources() else None
        atomic_write_json(manager.data_root / "installed-resource.json", {"version": version})
        return result
    finally:
        package.close()
