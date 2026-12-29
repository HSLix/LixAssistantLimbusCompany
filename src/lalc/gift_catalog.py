"""饰品档案、模板索引和双语名称匹配。页面和内置迁移共用，独立于 Qt 页面。"""

from http.client import HTTPException
import json
import re
import unicodedata
import uuid

from . import normalize_match_text
from .assets import ASSET_REF, GIFT_NAMES, AssetLibrary, asset_name, game_language
from .game_version import discover_steam_roots, installation, load_steam_root

def _labels_list(value) -> list[str]:
    """把标签字段统一成列表：旧页面存的是 {语言: 名字} 映射，当前存的是列表。"""
    if isinstance(value, dict):
        value = [value.get(language, "") for language in ("en", "zh", "ja")]
    if not isinstance(value, list):
        return []
    return [str(label).strip() for label in value if str(label).strip()]


def _check_gift_config(config):
    """遇到未来版本或损坏字段时拒绝覆盖。"""
    if not isinstance(config, dict) or config.get("schema", 1) not in (1, GIFT_SCHEMA):
        raise ValueError("无法识别的饰品配置版本。")
    if not isinstance(config.get("catalog", {}), dict):
        raise ValueError("旧图鉴格式错误。")
    prefs = config.get("preferences", {})
    if not isinstance(prefs, dict) or prefs != _restore_gift_preferences(prefs):
        raise ValueError("饰品倾向格式错误，保留原设置。")
    items = config.get("items", {})
    if not isinstance(items, dict) or any(
        not isinstance(v, dict) or not isinstance(v.get("asset"), str)
        or not isinstance(v.get("names"), dict) or not isinstance(v.get("archetype"), str)
        or v.get("preference") not in ("default", "prefer", "consume")
        for v in items.values()
    ):
        raise ValueError("饰品档案格式错误。")


GIFT_ASSET_GROUP = "mirror/gift"


GIFT_PREFERENCES = (
    ("prefer", "优先获取", "Prioritize"),
    ("default", "默认获取", "Default"),
    ("consume", "优先消耗", "Consume first"),
)


GIFT_PREFERENCE_DEFAULT = "default"


SHOP_GIFTS_KEY = "shop_gifts"


THEME_MAPPING_RESOURCE = "theme_pack_mapping"


GIFT_SCHEMA = 2


def _restore_gift_preferences(raw):
    """只接受三个已知取值；缺失或非法的条目直接忽略，取值时回退默认获取。"""
    raw = raw if isinstance(raw, dict) else {}
    allowed = {value for value, _, _ in GIFT_PREFERENCES}
    return {str(key): str(value) for key, value in raw.items() if str(value) in allowed}


def _gift_label_key(text) -> str:
    """统一全半角、大小写、空格和符号，保留各语言文字。"""
    return "".join(c for c in unicodedata.normalize("NFKC", str(text)).casefold() if c.isalnum())


def _gift_keyword_key(archetype) -> str:
    """沉沦的静态目录名与页面流派键归为同一流派。"""
    key = str(archetype).casefold()
    return "sinking" if key == "sink" else key


def _gift_names(entry) -> list[str]:
    """返回显示名及所有已登记名称，供搜索统一匹配。"""
    return list(dict.fromkeys([entry["name"], *entry.get("names", {}).values()]))


def _unique_hashes(hashes) -> list[str]:
    """按素材库返回的顺序去重：第一张就是列表与详情里默认显示的那张图。"""
    ordered: list[str] = []
    for digest in hashes or []:
        text = str(digest)
        if text and text not in ordered:
            ordered.append(text)
    return ordered


def _gift_library(context):
    """只有真实页面持有素材库；预览的内存配置没有素材写入路径。"""
    root = context.store.page_resources.root
    return AssetLibrary(root.parent) if root is not None else None


def _main_gift_name(name):
    parts = name.split("/")
    return bool(re.fullmatch(r"mirror/gift/(?:g[0-9]+|custom_[0-9a-f]+)", name)) or len(parts) == 4 and parts[:2] == ["mirror", "gift"] and parts[2] != "_names"


def _gift_alias_state(library, alias, groups):
    """读取名称目录状态；无效引用保留在待修复列表中。"""
    folder = library.directory(alias)
    ref = folder / ASSET_REF
    entries = list(folder.iterdir())
    if not entries:
        return None, "unbound", None
    if entries != [ref] or not ref.is_file() or ref.is_symlink() or ref.is_junction():
        return None, "unsupported", None
    stat = ref.stat()
    revision = stat.st_mtime_ns, stat.st_size
    try:
        target = library.reference(alias)
    except ValueError:
        return None, "invalid", revision
    if target is None or not _main_gift_name(target) or target not in groups:
        return target, "missing", revision
    return target, "", revision


def _gift_aliases(library, groups, pool=GIFT_NAMES):
    """只枚举名称池的语言、名称两层，不跟随文件系统链接。"""
    base = library.directory(pool)
    if not base.is_dir():
        return {}
    pools = [base] if pool != GIFT_NAMES else sorted(base.iterdir())
    states = {}
    for folder in pools:
        try:
            game_language(folder.name)
            folder = library.directory(f"{GIFT_NAMES}/{folder.name}")
        except ValueError:
            continue
        if not folder.is_dir():
            continue
        for child in sorted(folder.iterdir()):
            if not child.is_dir() or child.is_symlink() or child.is_junction():
                continue
            alias = f"{GIFT_NAMES}/{folder.name}/{child.name}"
            try:
                asset_name(alias)
            except ValueError:
                continue
            try:
                states[alias] = _gift_alias_state(library, alias, groups)
            except FileNotFoundError:
                continue
    return states


def _gift_main_groups(library):
    """主素材独立读取，坏名称映射不会让整个图鉴加载失败。"""
    root = library.directory(GIFT_ASSET_GROUP)
    if not root.is_dir():
        return {}
    groups = {}
    for folder in sorted(root.iterdir()):
        if folder.name == "_names" or not folder.is_dir() or folder.is_symlink() or folder.is_junction():
            continue
        group = f"{GIFT_ASSET_GROUP}/{folder.name}"
        try:
            asset_name(group)
        except ValueError:
            continue
        groups.update((name, hashes) for name, hashes in library.group_image_hashes(group).items()
                      if _main_gift_name(name))
    return groups


def _read_gift_assets(context):
    """后台读取图鉴快照，含无法解析的名称目录。"""
    library = _gift_library(context)
    if library is None:
        return {}, {}
    groups = _gift_main_groups(library)
    return groups, _gift_aliases(library, groups)


def _gift_alias_label(alias):
    return alias.rsplit("/", 1)[-1].replace("_", " ").strip()


_VERIFIED_TEMPLATES = {
    "c5404f8041f598855797a484b5fe073ee35d7b6c42ebcd05a3235ed0343049c2": "9757",
    "71158be34529def5675179a76219cf2894cbe59f83c56e861bfbe7b0e0dfeb2e": "9293",
    "67fdec9cd74330bf457627438ae8fecd1619f5e89782b87aba48db018d6c6f49": "9288",
    "408e6cdace51df6911210fa0ad6e39f92910ed9e0b5a695146fd59f2e02b0b2c": "9184",
}


_GIFT_MOVED = {
    "mirror/gift/poise/cqc_manual": "mirror/gift/keywordless/cqc_manual",
    "mirror/gift/pierce/carefully-selected_medicinal_herbs":
        "mirror/gift/keywordless/carefully-selectea_medicinal_herbs",
}


def _catalog_with_assets(records, catalog, language):
    """只按唯一名称关联，重复素材保留各自路径，交由人工确认。"""
    index = {}
    for uid, row in catalog.items():
        for label in row["names"].values():
            key = _gift_label_key(label)
            if key:
                index.setdefault(key, set()).add(uid)
    # 仅当所有可用名称都指向同一件当前镜牢饰品时才折叠历史编号。
    historical = {}
    for uid, row in catalog.items():
        if row["current"]:
            continue
        matches = [{other for other in index.get(_gift_label_key(label), ()) if catalog[other]["current"]}
                   for label in row["names"].values() if _gift_label_key(label)]
        if matches and len(matches[0]) == 1 and all(ids == matches[0] for ids in matches):
            historical[uid] = next(iter(matches[0]))

    owners = {}
    for path, record in records.items():
        assigned = record.get("assigned")
        hits = {assigned} if assigned in catalog else set()
        if record.get("custom"):
            # 已经建档的库外素材只能通过人工确认关联，后续官方更新不改归属。
            record["conflict"] = any(_gift_label_key(v) in index for v in _gift_names(record))
            continue
        for label in _gift_names(record):
            candidates = index.get(_gift_label_key(label), set())
            current = {uid for uid in candidates if catalog[uid]["current"]}
            hits.update(current or candidates)
        if assigned in catalog and hits != {assigned}:
            record["conflict"] = True
            hits = {assigned}
        if len(hits) == 1:
            owners.setdefault(next(iter(hits)), []).append(path)
        elif hits:
            record["conflict"] = True
    for uid, row in catalog.items():
        if uid in historical and uid not in owners:
            continue
        paths = owners.get(uid, [])
        for key in paths or [f"official:{uid}"]:
            record = records.setdefault(key, {"asset": {}, "names": {}, "archetype": row["archetype"]})
            names = {**record["names"], **row["names"]}
            record["aliases"] = []
            record["names"] = dict(sorted(names.items(), key=lambda item: item[0] != language))
            record["name"] = next(iter(record["names"].values()), f"#{uid}")
            # 已核实错放目录的旧素材继续使用原偏好键，分类按官方流派。
            if (uid, key) in {("9771", _GIFT_MOVED["mirror/gift/poise/cqc_manual"]),
                              ("9293", _GIFT_MOVED["mirror/gift/pierce/carefully-selected_medicinal_herbs"])}:
                record["archetype"] = row["archetype"]
            record.update(official=uid, tier=row["tier"], duplicate=len(paths) > 1,
                          conflict=bool(record.get("conflict")) or _gift_keyword_key(record["archetype"]) != _gift_keyword_key(row["archetype"]))
            if record["conflict"]:
                record["expected"] = row["archetype"]
    for previous, current in historical.items():
        for key in owners.get(current) or [f"official:{current}"]:
            records[key].setdefault("former_ids", []).append(previous)
    return records


def _gift_ocr_index(gifts, aliases):
    """仅用中英文正式名称生成匹配索引。重复档案仅接受该语言的明确绑定。"""
    result = {"en": {}, "zh_CN": {}, "types": {}, "official": {}}
    for key, entry in gifts.items():
        uid = entry.get("official")
        if entry.get("conflict"):
            continue
        result["types"][key] = entry["archetype"]
        if uid:
            result["official"][key] = uid
        for locale, name in entry["names"].items():
            if locale not in ("en", "zh_CN"):
                continue
            if entry.get("duplicate") and locale not in entry.get("bound_locales", ()) and not any(
                path.startswith(f"mirror/gift/_names/{locale}/") for path in aliases.get(key, ())
            ):
                continue
            flat = normalize_match_text(name)
            if flat:
                result[locale].setdefault(flat, []).append(key)
    return result


def _read_official_gifts(context):
    """使用随页资料，在后台用本机中英文文本覆盖同 ID 的名称。"""
    try:
        path = context.resource_path("assets/gifts.json")
        catalog = json.loads(path.read_text("utf8"))["gifts"]
    except (OSError, ValueError, KeyError, AttributeError):
        return {}
    try:
        game = _local_game(context.store.page_resources.root.parent)
    except (OSError, ValueError, AttributeError):
        return catalog
    if game:
        for locale, folder, prefix in (("en", "Assets/Resources_moved/Localize/en", "EN_"),
                                       ("zh_CN", "Lang/LLC_zh-CN", "")):
            root = game / "LimbusCompany_Data" / folder
            for file in root.glob(prefix + "EGOgift_*.json"):
                try:
                    rows = json.loads(file.read_text("utf-8-sig")).get("dataList", [])
                    for row in rows:
                        uid = str(row["id"])
                        name = row.get("name")
                        if isinstance(name, str) and name.strip() and uid in catalog:
                            catalog[uid]["names"][locale] = name.strip()
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    continue
    try:
        mapping = context.read_resource_json(THEME_MAPPING_RESOURCE) or {}
        for uid, label in mapping.get("gift_names", {}).items():
            if uid in catalog and isinstance(label, str) and label.strip():
                catalog[uid]["names"]["zh_CN"] = label
    except (ValueError, OSError, AttributeError):
        pass
    return catalog


def _gift_ids(gifts, previous):
    """同名多份素材保持独立，不随另一份素材的出现或消失重新分配身份。"""
    bound = {item["asset"]: uid for uid, item in previous.items() if item.get("asset")}
    ids = {}
    used = set()
    for path, entry in gifts.items():
        uid = entry.get("official")
        identity = bound.get(path)
        if identity is None and uid and not entry.get("duplicate") and not entry.get("conflict"):
            identity = "official:" + uid
        if identity is None:
            identity = "custom:" + uuid.uuid5(uuid.NAMESPACE_URL, "lalc/" + path).hex
        if identity in used:
            raise ValueError("已有两条素材使用同一饰品 ID，请先检查归属。")
        used.add(identity)
        ids[path] = identity
    return ids


def _gift_settings(old, gifts, groups, prefs, legacy):
    """生成按 ID 保存的档案和兼容旧运行端的路径偏好，保留暂时不可见的旧设置。"""
    previous = old.get("items", {})
    items = {}
    projected = dict(prefs)
    ids = _gift_ids(gifts, previous)
    for path, entry in gifts.items():
        identity = ids[path]
        if path not in groups and path not in prefs and identity not in previous and path not in legacy:
            continue
        source = legacy.get(path)
        value = prefs.get(path, prefs.get(source, previous.get(identity, {}).get("preference", "default")))
        if source and source not in gifts and source in prefs and prefs[source] == value:
            projected.pop(source, None)
        projected[path] = value
        items[identity] = {
            "official": entry.get("official"),
            "asset": path if path in groups else "",
            "names": {k: v for k, v in entry["names"].items() if k in ("en", "zh_CN")},
            "archetype": entry["archetype"],
            "preference": value,
        }
        if entry.get("bound_locales"):
            items[identity]["bound_locales"] = entry["bound_locales"]
    for identity, item in previous.items():
        if identity not in items and (item.get("asset") in projected or identity in projected):
            items[identity] = item
    return {**old, "schema": GIFT_SCHEMA, "items": items, "preferences": projected}


class _GiftModel:
    """无界面的图鉴与素材匹配。"""

    def _index_asset_groups(self, groups, aliases):
        """按素材主目录索引候选图，按名称类别保留别名。"""
        self._asset_groups = {}
        self._asset_names = {}
        self._alias_states = aliases
        self._aliases_by_gift = {}
        for alias, (target, issue, _revision) in aliases.items():
            if issue:
                continue
            locale = alias.split("/")[3]
            self._aliases_by_gift.setdefault(target, []).append(alias)
            self._asset_names.setdefault(target, {})[locale] = _gift_alias_label(alias)
        for logical_name, hashes in groups.items():
            parts = str(logical_name).split("/")
            if not _main_gift_name(str(logical_name)):
                continue
            # 保持素材库返回的顺序：第一张就是默认显示的图
            self._asset_groups[str(logical_name)] = _unique_hashes(hashes)
        if not self._asset_groups and not self._official:
            self._issue = self._tr(
                "素材库里还没有 mirror/gift/<ID> 的图片，饰品列表为空。",
                "No images under mirror/gift/<ID> yet, so the gift list is empty.",
            )

    def _asset_records(self):
        """从档案恢复流派和名称，旧目录仅在首次迁移时提供提示。"""
        records = {}
        bound = {item["asset"]: item for item in self._config.get("items", {}).values() if item["asset"]}
        for logical_name, hashes in self._asset_groups.items():
            parts = logical_name.split("/")
            prior = bound.get(logical_name, {})
            categories = dict(self._asset_names.get(logical_name, {}))
            if not prior.get("official"):
                categories = {**prior.get("names", {}), **categories}
            verified = {_VERIFIED_TEMPLATES[h] for h in hashes if h in _VERIFIED_TEMPLATES}
            assigned = prior.get("official") or (next(iter(verified)) if len(verified) == 1 else None)
            language = "en" if self._context.language == "en_US" else self._context.language
            names = {k: categories[k] for k in dict.fromkeys((language, "zh_CN", "en"))
                     if k in ("zh_CN", "en") and k in categories}
            fallback = parts[-1].replace("_", " ").strip()
            archetype = prior.get("archetype", parts[2] if len(parts) == 4 else "keywordless")
            if len(parts) == 3 and not prior:
                if parts[2].startswith("g") and parts[2][1:] in self._official:
                    assigned = parts[2][1:]
                    archetype = self._official[assigned]["archetype"]
                else:
                    library = _gift_library(self._context)
                    tags = library._tag_mapping(logical_name) if library else {}
                    archetype = next((t[5:] for values in tags.values() for t in values if t.startswith("gift:")), archetype)
            if re.fullmatch(r"gift [a-f0-9]{16,}", fallback):
                fallback = self._tr("未命名饰品", "Unnamed gift") + " · " + fallback[-5:]
            name = next(iter(names.values()), fallback)
            records[logical_name] = {
                "assigned": assigned,
                "custom": bool(prior) and not assigned,
                "archetype": archetype,
                "name": name,
                "names": names,
                "asset": {"logical_name": logical_name, "sha256": hashes[0] if hashes else ""},
            }
        return records

    def _legacy_entry(self, entry):
        """旧配置里按固定图鉴 id 保存的同名条目，只用于迁移获取偏好。"""
        keys = {_gift_label_key(name) for name in _gift_names(entry)}
        primary = _gift_label_key(entry["name"])
        fallback = ("", {})
        for legacy_id, legacy in self._saved.items():
            if "/" in str(legacy_id) or not isinstance(legacy, dict):
                continue
            labels = [legacy.get("default_label"), *_labels_list(legacy.get("labels"))]
            candidates = {_gift_label_key(name) for name in labels if isinstance(name, str) and name.strip()}
            if primary in candidates:
                return str(legacy_id), legacy
            if candidates & keys and not fallback[0]:
                fallback = str(legacy_id), legacy
        return fallback

    def _merge(self):
        """不改动素材目录或映射，按官方 ID 补全信息。"""
        lang = "en" if self._context.language == "en_US" else "zh_CN"
        gifts = _catalog_with_assets(self._asset_records(), self._official, lang)
        self._legacy_ids = {}
        previous = self._config.get("items", {})
        for item in previous.values():
            if item.get("asset") in gifts and item.get("bound_locales"):
                gifts[item["asset"]]["bound_locales"] = item["bound_locales"]
        for gift_id, entry in gifts.items():
            uid = entry.get("official")
            if uid and not entry.get("duplicate") and not entry.get("conflict"):
                item = previous.get("official:" + uid)
                if (item and gift_id not in self._preferences and "official:" + uid not in self._preferences
                        and item.get("preference") in ("prefer", "consume")):
                    self._preferences[gift_id] = item["preference"]
            if gift_id in _GIFT_MOVED:
                old = _GIFT_MOVED[gift_id]
                if old not in gifts and old in self._preferences and gift_id not in self._preferences:
                    self._legacy_ids[gift_id] = old
                    continue
            if entry.get("official") and not entry["duplicate"] and not entry["conflict"]:
                prior = ["official:" + uid for uid in [entry["official"], *entry.get("former_ids", [])]]
                pending = next((key for key in prior if key != gift_id and key in self._preferences), None)
                if pending and gift_id not in self._preferences:
                    self._legacy_ids[gift_id] = pending
                    continue
            if gift_id not in self._asset_groups:
                continue
            legacy_id, _legacy = self._legacy_entry(entry)
            if legacy_id:
                self._legacy_ids[gift_id] = legacy_id
        return gifts

    def _migrate_preferences(self, gifts):
        """旧固定图鉴 id 的偏好按名字迁移到素材目录 id，页面提交时会用新 id 保存。"""
        for gift_id in gifts:
            if gift_id in self._preferences:
                continue
            legacy_id = self._legacy_ids.get(gift_id)
            if legacy_id and legacy_id in self._preferences:
                self._preferences[gift_id] = self._preferences[legacy_id]


def _local_game(data_root):
    """从现有 Steam 定位结果查找游戏目录。"""
    try:
        configured = load_steam_root(data_root)
    except SOURCE_ERRORS:
        configured = None
    try:
        game = installation(configured)[1] if configured else None
    except SOURCE_ERRORS:
        game = None
    if game is None:
        games = set()
        for root in discover_steam_roots():
            try:
                games.add(installation(root)[1])
            except SOURCE_ERRORS:
                continue
        if len(games) != 1:
            return None
        game = games.pop()
    return game


SOURCE_ERRORS = (OSError, ValueError, TypeError, KeyError, HTTPException)
