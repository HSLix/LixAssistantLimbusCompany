"""语义 Asset 的校验、完整哈希保存、图像匹配与独立使用索引。"""

from __future__ import annotations

import json
import os
import re
import unicodedata
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Callable

from .work_files import create_work_file
from .runtime import atomic_write_json, sha256_bytes

ASSET_REF = "asset-ref.json"
GIFT_NAMES = "mirror/gift/_names"


def _gift_name_key(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())


class GiftNameIndex:
    """一次导入内按语言懒加载名称和目标，随已提交的引用更新。"""

    def __init__(self) -> None:
        self.loaded: set[str] = set()
        self.aliases: dict[str, str] = {}
        self.names: dict[tuple[str, str], set[str]] = defaultdict(set)
        self.targets: dict[tuple[str, str], set[str]] = defaultdict(set)

    def record(self, alias: str, target: str) -> None:
        pool, _, name = alias.rpartition("/")
        previous = self.aliases.get(alias)
        if previous is not None:
            self.targets[pool, previous].remove(alias)
        self.aliases[alias] = target
        self.names[pool, _gift_name_key(name)].add(alias)
        self.targets[pool, target].add(alias)

    def conflict(self, alias: str, target: str, library: AssetLibrary, folder: Path) -> str | None:
        pool, _, name = alias.rpartition("/")
        if pool not in self.loaded:
            for other_alias, other_target in library._gift_references(folder.parent):
                self.record(other_alias, other_target)
            self.loaded.add(pool)
        matches = self.names.get((pool, _gift_name_key(name)), set()) | self.targets.get((pool, target), set())
        matches.discard(alias)
        other = min(matches, default=None)
        return other.rsplit("/", 1)[-1] if other is not None else None


class AssetReferenceEmpty(ValueError):
    """引用的主素材缺失、为空或本身也是引用。"""


def asset_name(value: str) -> str:
    """语义名允许目录层级，不接受扩展名或越界路径。"""

    if type(value) is not str or len(value.encode("utf-8", errors="surrogatepass")) > 1024:
        raise ValueError("Asset name must contain semantic names separated by '/'.")
    for part in value.split("/"):
        if (not part or len(part.encode("utf-8", errors="surrogatepass")) > 255
                or unicodedata.normalize("NFC", part) != part
                or any(not (char.isalnum() or char in "_-" or unicodedata.category(char).startswith("M"))
                       for char in part)
                or PureWindowsPath(part).is_reserved()):
            raise ValueError("Asset name must contain portable semantic names separated by '/'.")
    return value


def game_language(value: str) -> str:
    if type(value) is not str or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", value) or value == "general":
        raise ValueError("A concrete game language is required; 'general' is not supported.")
    return value


class AssetLibrary:
    """读取并验哈希；新文件原子加入共享库，绝不覆盖旧文件。"""

    def __init__(self, data_root: Path) -> None:
        self.data_root = Path(data_root)
        self.root = self.data_root / "assets"

    def path(self, relative: str) -> Path:
        if (type(relative) is not str or not relative or "\\" in relative
                or PurePosixPath(relative).is_absolute() or ".." in relative.split("/")
                or ":" in relative):
            raise ValueError("Asset path must be relative to the Asset Library.")
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root.resolve()):
            raise ValueError("Asset path escapes the Asset Library.")
        return path

    def directory(self, name: str) -> Path:
        """定位逻辑目录，拒绝文件系统链接和引用目录的子路径。"""
        folder = self.root.resolve() / asset_name(name)
        root = self.root.resolve()
        parents = tuple(parent for parent in folder.parents if parent != root and parent.is_relative_to(root))
        if (self.root.is_symlink() or self.root.is_junction() or folder != self.path(name)
                or any(path.is_symlink() or path.is_junction() for path in (folder, *parents))):
            raise ValueError("Asset directory must not be a filesystem link.")
        if any((parent / ASSET_REF).exists() for parent in parents):
            raise ValueError("Asset reference directory cannot contain subdirectories.")
        return folder

    def reference(self, name: str) -> str | None:
        """读取单个底层引用，引用文件与模板不可混放。"""
        folder = self.directory(name)
        ref = folder / ASSET_REF
        if ref.is_symlink() or ref.is_junction():
            raise ValueError("Asset reference must be a regular file.")
        if not ref.exists():
            return None
        if not ref.is_file() or any(child.name != ASSET_REF for child in folder.iterdir()):
            raise ValueError("Asset reference directory must contain only asset-ref.json.")
        value = json.loads(ref.read_text(encoding="utf-8"))
        if type(value) is not dict or set(value) != {"target"}:
            raise ValueError("Asset reference must contain only its target.")
        return asset_name(value["target"])

    def resolve_name(self, name: str) -> str:
        """只解析一级别名；缺失、空目标和引用链报告同一个目标错误。"""
        target = self.reference(name)
        if target is None:
            return name
        if self.reference(target) is not None or not self._image_hashes(target):
            raise AssetReferenceEmpty(f"引用素材为空：{name} → {target}")
        return target

    def references(self, group: str) -> dict[str, str]:
        """只返回指定目录树里有效的别名及实际素材名。"""
        result = {}
        root = self.directory(group)
        for ref in sorted(root.rglob(ASSET_REF)):
            relative = ref.parent.relative_to(self.root.resolve())
            if any(part.startswith(".") for part in relative.parts):
                continue
            name = relative.as_posix()
            try:
                target = self.resolve_name(name)
            except AssetReferenceEmpty:
                continue
            if target != name:
                result[name] = target
        return result

    def _gift_references(self, pool: Path, *, exclude: Path | None = None):
        if pool.is_dir():
            root = self.root.resolve()
            for item in pool.iterdir():
                if item != exclude and item.is_dir():
                    alias = item.relative_to(root).as_posix()
                    target = self.reference(alias)
                    if target is not None:
                        yield alias, target

    def check_reference(self, alias: str, target: str, *, replace: bool = False,
                        gift_names: GiftNameIndex | None = None) -> bool:
        """校验新增位置并检查语言内的双向唯一性，返回引用是否已存在。"""
        folder, destination = self.directory(alias), self.directory(target)
        if folder == destination or folder in destination.parents or destination in folder.parents:
            raise ValueError("Asset reference must point to another leaf Asset.")
        for path in (folder, *folder.parents):
            if path == self.root.resolve():
                break
            if path.parent.is_dir() and any(
                unicodedata.normalize("NFC", child.name).casefold() == path.name.casefold()
                    and child.name != path.name
                for child in path.parent.iterdir()
            ):
                raise ValueError(f"Asset directory spelling conflicts: {path.name}")
        old = self.reference(alias)
        if old is not None:
            if old == target:
                return True
            if not replace:
                raise ValueError(f"Asset alias already points to {old}: {alias}")
        if old is None and folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
            raise ValueError(f"Asset alias conflicts with an existing directory: {alias}")
        if alias.startswith(GIFT_NAMES + "/"):
            parts = alias.split("/")
            if len(parts) != 5 or not target.startswith("mirror/gift/") or (
                    len(target.split("/")) != 4 and not re.fullmatch(r"mirror/gift/(?:g[0-9]+|custom_[0-9a-f]+)", target)):
                raise ValueError("饰品名称必须指向一个具体饰品主目录。")
            key = _gift_name_key(folder.name)
            if not key:
                raise ValueError("饰品名称为空。")
            if gift_names is not None:
                conflict = gift_names.conflict(alias, target, self, folder)
            else:
                conflict = None
                for other_alias, other_target in self._gift_references(folder.parent, exclude=folder):
                    name = other_alias.rsplit("/", 1)[-1]
                    if other_target == target or _gift_name_key(name) == key:
                        conflict = name
                        break
            if conflict is not None:
                raise ValueError(f"同一语言的饰品名称冲突：{conflict}")
        return False

    def create_reference(self, alias: str, target: str) -> dict[str, str | bool]:
        """只新增引用，重复提交同一映射时复用已有文件。"""
        if self.reference(target) is not None or not self._image_hashes(target):
            raise AssetReferenceEmpty(f"引用素材为空：{alias} → {target}")
        existed = self.check_reference(alias, target)
        if not existed:
            folder = self.directory(alias)
            folder.mkdir(parents=True, exist_ok=True)
            try:
                atomic_write_json(folder / ASSET_REF, {"target": target})
            except BaseException:
                if not any(folder.iterdir()):
                    folder.rmdir()
                raise
        return {"alias": alias, "target": target, "existed": existed}

    def read(self, entry: dict[str, str]) -> bytes:
        if type(entry) is not dict or set(entry) != {"path", "sha256"}:
            raise ValueError("Asset entry requires exactly path and sha256.")
        digest = entry["sha256"]
        if type(digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Asset sha256 must be 64 lowercase hexadecimal characters.")
        content = self.path(entry["path"]).read_bytes()
        if sha256_bytes(content) != digest:
            raise ValueError(f"Asset hash mismatch: {entry['path']}")
        return content

    def image_hashes(self, name: str) -> list[str]:
        """枚举该逻辑名的直接图片候选，不读内容、不遍历子组。"""
        return self._image_hashes(self.resolve_name(name))

    def _image_hashes(self, name: str) -> list[str]:
        folder = self.directory(name)
        try:
            return sorted(path.stem for path in folder.iterdir()
                          if re.fullmatch(r"[0-9a-f]{64}\.png", path.name)
                          and not path.is_symlink() and not path.is_junction() and path.is_file())
        except FileNotFoundError:
            return []

    def group_image_hashes(self, group: str) -> dict[str, list[str]]:
        """以逻辑名为键枚举组内图片候选，不跟随目录链接或读取图片内容。"""
        root = self.directory(group)

        def on_error(error: OSError) -> None:
            if not isinstance(error, FileNotFoundError):
                raise error

        result = {}
        for folder, children, files in os.walk(root, onerror=on_error):
            directory = Path(folder)
            children[:] = [name for name in sorted(children) if not name.startswith(".")
                           and not (directory / name).is_symlink() and not (directory / name).is_junction()]
            if ASSET_REF in files or any(name.endswith(".png") for name in files):
                name = directory.relative_to(self.root.resolve()).as_posix()
                try:
                    actual = self.resolve_name(name) if ASSET_REF in files else asset_name(name)
                except AssetReferenceEmpty:
                    continue
                hashes = self._image_hashes(actual)
                if hashes:
                    result[actual] = hashes
        return result

    def rename_directory(self, old: str, new: str) -> None:
        """同组重命名一个素材目录，保留图片哈希和标签，拒绝覆盖或移动子组。"""
        source, target = (self.root.resolve() / asset_name(name) for name in (old, new))
        if source.parent != target.parent or PureWindowsPath(target.name).is_reserved():
            raise ValueError("Asset rename requires a valid name in the same group.")
        if source != self.path(old) or target != self.path(new) or source.is_symlink():
            raise ValueError("Asset rename does not accept path aliases.")
        if not source.is_dir():
            raise FileNotFoundError(f"Asset logical name does not exist: {old}")
        if old == new:
            return
        if any(entry.name.casefold() == target.name.casefold() for entry in target.parent.iterdir()):
            raise FileExistsError(f"Asset logical name already exists: {new}")
        if any(entry.is_symlink() or not entry.is_file() for entry in source.iterdir()):
            raise ValueError("Asset rename requires a directory containing only regular files.")
        source.rename(target)

    @staticmethod
    def tags(value: list[str] | None) -> list[str]:
        """校验并复制标签列表，保留输入顺序及重复项；None 表示空列表。"""
        if value is None:
            return []
        if type(value) is not list or any(type(tag) is not str or not tag.strip() for tag in value):
            raise ValueError("Tags must be a list of nonempty strings.")
        return list(value)

    def _tag_mapping(self, name: str) -> dict[str, list[str]]:
        path = self.path(f"{asset_name(name)}/asset-tag.json")
        try:
            mapping = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if type(mapping) is not dict:
            raise ValueError("asset-tag.json must map full hashes to tag lists.")
        for digest, tags in mapping.items():
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("Asset tag keys must be complete SHA-256 hashes.")
            if type(tags) is not list:
                raise ValueError("Stored Asset tags must be lists.")
            self.tags(tags)
        return mapping

    def _set_tags(self, name: str, digest: str, tags: list[str] | None) -> tuple[list[str], bool]:
        """原子替换完整标签列表；省略标签将其清空。"""
        replacement = self.tags(tags)
        mapping = self._tag_mapping(name)
        unchanged = digest in mapping and mapping[digest] == replacement
        if not unchanged:
            mapping[digest] = replacement
            atomic_write_json(self.path(f"{name}/asset-tag.json"), mapping)
        return replacement, unchanged

    def crop_reference(self, name: str, image: Path) -> dict[str, str]:
        """核对现有本地裁剪及完整哈希，不接受外部图片导入。"""
        from .recognition import decode_image
        asset_name(name)
        relative = Path(image).resolve().relative_to(self.root.resolve()).as_posix()
        digest = Path(relative).stem
        if relative != f"{name}/{digest}.png":
            raise ValueError("Crop image does not belong to this Asset logical name.")
        entry = {"path": relative, "sha256": digest}
        decode_image(self.read(entry))
        for source in sorted((self.data_root / "asset-provenance").glob("*.json")):
            crop = json.loads(source.read_text(encoding="utf-8"))
            if crop["path"] == relative and crop["logical_name"] == name and crop["sha256"] == digest:
                return entry
        raise ValueError("No crop provenance matches this image and Asset name.")

    def set_tags(self, name: str, image: Path, tags: list[str] | None = None) -> dict[str, Any]:
        """覆盖已有裁剪的标签，无需 Candidate、游戏窗口或 Manifest 发布。"""
        self.tags(tags)
        entry = self.crop_reference(name, image)
        replacement, unchanged = self._set_tags(name, entry["sha256"], tags)
        return {"logical_name": name, **entry, "image_path": str(self.path(entry["path"])),
                "tags": replacement, "unchanged": unchanged}

    @staticmethod
    def crop_content(pixels: bytes, size: tuple[int, int], region: dict[str, int]) -> tuple[bytes, dict[str, int]]:
        """在内存编码现场裁剪，确认前不创建文件或来源记录。"""

        import cv2
        from .recognition import checked_region, client_image

        area = checked_region(region, *size)
        image = client_image(pixels, size)
        x, y, w, h = (area[key] for key in ("x", "y", "width", "height"))
        ok, encoded = cv2.imencode(".png", image[y:y + h, x:x + w])
        if not ok:
            raise ValueError("PNG encoding failed.")
        return encoded.tobytes(), area

    def save_crop(
        self, name: str, pixels: bytes, size: tuple[int, int],
        region: dict[str, int], *, run_id: int | None, observation: int,
        tags: list[str] | None = None,
        preserve_existing_tags: bool = False,
    ) -> dict[str, Any]:
        """保存现场裁剪和来源；开发者替换标签，Agent 可要求保留已有图的标签。"""
        asset_name(name)
        self.tags(tags)
        content, area = self.crop_content(pixels, size, region)
        return self.save_crop_content(name, content, size, area, run_id=run_id, observation=observation,
                                      tags=tags, preserve_existing_tags=preserve_existing_tags)

    def save_crop_content(
        self, name: str, content: bytes, size: tuple[int, int], area: dict[str, int], *,
        run_id: int | None, observation: int, tags: list[str] | None = None,
        preserve_existing_tags: bool = False,
    ) -> dict[str, Any]:
        """保存应用内已编码的原图裁剪，沿用完整哈希和裁剪来源契约。"""
        asset_name(name)
        if self.reference(name) is not None:
            raise ValueError("Save images to the reference target.")
        self.tags(tags)
        self._tag_mapping(name)
        digest = sha256_bytes(content)
        relative = f"{name}/{digest}.png"
        path = self.path(relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        existed = path.exists()
        if existed:
            if path.read_bytes() != content:
                raise FileExistsError(f"Asset content differs at full-hash path: {relative}")
        else:
            descriptor, temporary = create_work_file(dir=path.parent, prefix=".asset-")
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.link(temporary, path)
                except FileExistsError:
                    if path.read_bytes() != content:
                        raise FileExistsError(f"Asset content differs at full-hash path: {relative}")
                    existed = True
            finally:
                Path(temporary).unlink(missing_ok=True)
        mapping = self._tag_mapping(name)
        if preserve_existing_tags and (existed or digest in mapping):
            replacement = list(mapping.get(digest, []))
        else:
            replacement, _ = self._set_tags(name, digest, tags)
        provenance_id = uuid.uuid4().hex
        result = {"logical_name": name, "tags": replacement, "path": relative,
                  "sha256": digest, "image_path": str(path), "run_id": run_id,
                  "observation": observation, "region": area,
                  "client_size": {"width": size[0], "height": size[1]},
                  "provenance_id": provenance_id, "created_at": datetime.now(UTC).isoformat()}
        if preserve_existing_tags:
            result["existed"] = existed
        atomic_write_json(self.data_root / "asset-provenance" / f"{provenance_id}.json", result)
        return result

    def save_initial_reference(self, name: str, alias: str, *args, **kwargs) -> dict[str, Any]:
        """首次裁剪与名称共同提交；失败只撤回本次新增的文件。"""
        folder = self.directory(name)
        if folder.exists():
            raise FileExistsError(f"Asset already exists: {name}")
        self.check_reference(alias, name)
        result = None
        try:
            result = self.save_crop_content(name, *args, **kwargs)
            result["alias"] = self.create_reference(alias, name)["alias"]
            return result
        except BaseException:
            if result is not None:
                provenance = self.data_root / "asset-provenance" / f"{result['provenance_id']}.json"
                provenance.unlink(missing_ok=True)
            if folder.is_dir():
                for file in folder.iterdir():
                    if file.name == "asset-tag.json" or re.fullmatch(r"[0-9a-f]{64}\.png", file.name):
                        file.unlink()
                folder.rmdir()
            raise

    def remove(self, name: str, digest: str, reason: str, screenshot: bytes, *, checkpoint: Callable[[], None]) -> dict:
        """先归档再移除图片及标签，仅清理无其他内容的逻辑名目录；失败回退并保留归档。"""
        from .recognition import decode_image
        asset_name(name)
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("移除 Asset 必须提供非空理由。")
        relative = f"{name}/{digest}.png"
        content = self.read({"path": relative, "sha256": digest})
        if (self.path(relative) != self.root.resolve() / relative
                or self.path(f"{name}/asset-tag.json") != self.root.resolve() / name / "asset-tag.json"):
            raise ValueError("移除不接受指向其他目录或标签文件的符号链接。")
        decode_image(content)
        decode_image(screenshot)
        if not screenshot.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("归档截图必须是原始 PNG。")
        mapping = self._tag_mapping(name)
        updated = dict(mapping)
        updated.pop(digest, None)
        now = datetime.now(UTC)
        identity = now.strftime("%Y%m%dT%H%M%S%fZ-") + uuid.uuid4().hex
        directory = self.data_root / "agent_removed_asset" / identity
        if not directory.resolve().is_relative_to(self.data_root.resolve()):
            raise ValueError("Asset 归档目录越界。")
        directory.mkdir(parents=True, exist_ok=False)
        record = {"archive_id": identity, "logical_name": name, "sha256": digest,
                  "tags": list(mapping.get(digest, [])), "removed_at": now.isoformat(), "reason": reason,
                  "source_path": relative, "image": "asset.png", "screenshot": "screenshot.png",
                  "archive_path": str(directory), "state": "prepared"}
        # 多文件不能一次原子提交；先保留完整副本与准备记录，进程中断后仍可从此恢复。
        for filename, data in (("asset.png", content), ("screenshot.png", screenshot)):
            with (directory / filename).open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        atomic_write_json(directory / "record.json", record)
        # Windows 刷盘要求可写句柄；r+b 保留已写好的归档记录。
        with (directory / "record.json").open("r+b") as stream:
            os.fsync(stream.fileno())
        path = self.path(relative)
        tags_changed = tags_removed = removed = directory_removed = False
        try:
            checkpoint()
            if updated != mapping:
                atomic_write_json(self.path(f"{name}/asset-tag.json"), updated)
                tags_changed = True
            path.unlink()
            removed = True
            remaining = [item for item in path.parent.iterdir() if item.name != "asset-tag.json"]
            retained_reason = None
            if any(item.is_file() and item.suffix == ".png" for item in remaining):
                retained_reason = "仍有图片，保留逻辑名目录。"
            elif remaining:
                retained_reason = "仍有子目录或其他文件，保留目录及这些内容，不递归删除。"
            else:
                tag_path = self.path(f"{name}/asset-tag.json")
                if tag_path.exists():
                    tag_path.unlink()
                    tags_removed = True
                path.parent.rmdir()
                directory_removed = True
            record["directory_removed"] = directory_removed
            record["directory_retained_reason"] = retained_reason
            record["state"] = "completed"
            atomic_write_json(directory / "record.json", record)
        except BaseException:
            try:
                if removed:
                    if directory_removed:
                        path.parent.mkdir()
                    with path.open("xb") as stream:
                        stream.write(content)
            finally:
                if tags_changed or tags_removed:
                    atomic_write_json(self.path(f"{name}/asset-tag.json"), mapping)
            raise
        return record

    def restore(self, name: str, digest: str, *, checkpoint: Callable[[], None]) -> dict:
        """恢复最新有效状态的归档；不覆盖活跃图和标签，失败撤回新增图并保留归档。"""
        from .recognition import decode_image
        asset_name(name)
        if type(digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Asset sha256 must be 64 lowercase hexadecimal characters.")
        relative = f"{name}/{digest}.png"
        path = self.path(relative)
        tag_path = self.path(f"{name}/asset-tag.json")
        if path != self.root.resolve() / relative or tag_path != self.root.resolve() / name / "asset-tag.json":
            raise ValueError("恢复不接受指向其他目录或标签文件的符号链接。")
        root = self.data_root / "agent_removed_asset"
        if root.resolve() != self.data_root.resolve() / "agent_removed_asset":
            raise ValueError("恢复不接受归档目录符号链接。")
        for record_path in sorted(root.glob("*/record.json"), reverse=True):
            checkpoint()
            directory = record_path.parent
            if directory.resolve() != root.resolve() / directory.name or record_path.is_symlink():
                raise ValueError("恢复不接受归档符号链接。")
            record = json.loads(record_path.read_text(encoding="utf-8"))
            if (record.get("logical_name") != name or record.get("sha256") != digest
                    or record.get("state") not in {"completed", "prepared"}):
                continue
            if (record.get("source_path") != relative or record.get("image") != "asset.png"
                    or record.get("archive_id") != directory.name):
                raise ValueError("归档记录与原始 Asset 身份不一致。")
            tags = self.tags(record["tags"])
            archived = directory / "asset.png"
            if archived.is_symlink():
                raise ValueError("恢复不接受归档图片符号链接。")
            content = archived.read_bytes()
            if sha256_bytes(content) != digest:
                raise ValueError("归档图片完整哈希不匹配。")
            if not content.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("归档图片必须是 PNG。")
            decode_image(content)
            mapping = self._tag_mapping(name)
            result = {"logical_name": name, "sha256": digest, "path": relative,
                      "archive_id": directory.name, "archive_path": str(directory)}
            if path.exists():
                self.read({"path": relative, "sha256": digest})
                return {**result, "restored": False, "existed": True, "tags": mapping.get(digest, [])}
            checkpoint()
            path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, pending = create_work_file(dir=path.parent, prefix=".asset-")
            created = False
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                checkpoint()
                os.link(pending, path)
                created = True
                if digest not in mapping:
                    self._set_tags(name, digest, tags)
            except BaseException:
                if created:
                    path.unlink()
                raise
            finally:
                Path(pending).unlink(missing_ok=True)
            return {**result, "restored": True, "existed": False, "tags": mapping.get(digest, tags)}
        raise FileNotFoundError("没有找到对应逻辑名与完整哈希的可恢复归档。")

    def match(
        self, name: str, pixels: bytes, size: tuple[int, int], *, run_id: int | None,
        observation: int, emit: Callable[[str, dict[str, Any]], None],
        priority_tags: list[str] | None = None, region: dict[str, int] | None = None,
        threshold: float = 0.9, nms: bool = True, nms_iou_threshold: float = 0.5,
        record_usage: bool = True, best_only: bool = False, _feature_options: dict[str, Any] | None = None,
        _group: bool = False, _checkpoint: Callable[[], None] | None = None,
        _regions: list[dict[str, int]] | None = None,
    ) -> list[dict[str, Any]] | list[list[dict[str, Any]]]:
        """每次读取目录及标签；多区域模式按输入顺序返回各区独立命中。"""
        import math
        from .recognition import checked_region, client_image, decode_template, detect_template, suppress_overlaps
        asset_name(name)
        preferred_tags = self.tags(priority_tags)
        for value in (threshold, nms_iou_threshold):
            if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError("Detection thresholds must be finite and between 0 and 1.")
        if type(nms) is not bool:
            raise ValueError("nms must be bool.")
        if type(record_usage) is not bool:
            raise ValueError("record_usage must be bool.")
        areas = None if _regions is None else [checked_region(item, *size) for item in _regions]
        if areas == []:
            return []
        actual = name if _group else self.resolve_name(name)
        directory = self.path(actual)
        if _group and directory != self.root.resolve() / name:
            raise ValueError("Asset group does not accept path aliases.")
        if not directory.is_dir() and (not _group or directory.exists()):
            raise FileNotFoundError(f"Asset logical name does not exist: {name}")
        directories = {actual: directory} if not _group else {}
        if _group and directory.is_dir():
            def on_error(error: OSError) -> None:
                raise error

            for folder, children, files in os.walk(directory, onerror=on_error):
                if _checkpoint is not None:
                    _checkpoint()
                current = Path(folder)
                children[:] = [child for child in children if not child.startswith(".")]
                for child in children:
                    if (current / child).is_symlink():
                        raise ValueError(f"Asset group does not accept directory symlinks: {child}")
                if ASSET_REF in files or any(filename.endswith(".png") for filename in files):
                    relative = current.relative_to(directory).as_posix()
                    logical_name = name if relative == "." else f"{name}/{relative}"
                    try:
                        actual = self.resolve_name(logical_name) if ASSET_REF in files else asset_name(logical_name)
                    except AssetReferenceEmpty:
                        continue
                    directories[actual] = self.directory(actual)
        candidates = []
        for logical_name, folder in sorted(directories.items()):
            mapping = self._tag_mapping(logical_name)
            for path in sorted(folder.glob("*.png")):
                if not re.fullmatch(r"[0-9a-f]{64}", path.stem):
                    raise ValueError(f"Asset filename must be a complete SHA-256: {path.name}")
                candidates.append({"path": f"{logical_name}/{path.name}", "sha256": path.stem,
                                   "tags": list(mapping.get(path.stem, []))})
        image = client_image(pixels, size)
        if areas is None:
            areas = [checked_region(region, *size)]
        preferred = [entry for entry in candidates if set(entry["tags"]) & set(preferred_tags)]
        remaining = [entry for entry in candidates if not set(entry["tags"]) & set(preferred_tags)]
        attempted = []
        results: list[list[dict[str, Any]]] = [[] for _ in areas]
        batch = "remaining"
        for label, entries in (("preferred", preferred), ("remaining", remaining)):
            for entry in entries:
                if _checkpoint is not None:
                    _checkpoint()
                attempted.append(entry)
                template = decode_template(self.read({key: entry[key] for key in ("path", "sha256")}))
                for area, detections in zip(areas, results):
                    # 区域内跨模板统一 NMS，避免过早丢掉同模板的候选框。
                    if _feature_options is None:
                        found = detect_template(image, template, region=area, threshold=threshold, nms=False, best_only=best_only)
                    else:
                        from .feature_matching import detect_features
                        found = detect_features(image, template, region=area, **_feature_options)
                    for detection in found:
                        normalized = {key: value / (size[0] if key in {"x", "width"} else size[1])
                                      for key, value in detection.items() if key in {"x", "y", "width", "height"}}
                        detections.append({**detection, **entry,
                                           "centerxy": (detection["x"] + detection["width"] // 2,
                                                        detection["y"] + detection["height"] // 2),
                                           "normalized_region": normalized,
                                           "logical_name": entry["path"].rsplit("/", 1)[0], "observation": observation})
            if any(results):
                for index, detections in enumerate(results):
                    detections.sort(key=lambda d: (-d["score"], d["y"], d["x"], d["sha256"]))
                    if best_only:
                        results[index] = detections[:1]
                    elif nms:
                        results[index] = suppress_overlaps(detections, nms_iou_threshold)
                batch = label
                break
        output = results[0] if _regions is None else [hit for hits in results for hit in hits]
        search = {"search_region": areas[0]} if _regions is None else {"search_regions": areas}
        event = {"logical_name": name, "run_id": run_id, "observation": observation,
                 **search, "trace_path": f"traces/{run_id}.jsonl",
                 "threshold": threshold, "nms": nms, "nms_iou_threshold": nms_iou_threshold,
                 "priority_tags": preferred_tags, "matched_batch": batch,
                 "templates": attempted, "detections": output}
        if _feature_options is not None:
            event.update(method="sift", feature_options=_feature_options)
            event.pop("threshold")
        if _group:
            event["asset_group"] = event.pop("logical_name")
        if _checkpoint is not None:
            _checkpoint()
        emit("asset_matched", event)
        if output and record_usage:
            index_path = self.data_root / "asset-usage.json"
            index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
            last_used = datetime.now(UTC).isoformat()
            if _group:
                for logical_name in {hit["logical_name"] for hit in output}:
                    index[logical_name] = {
                        **event, "logical_name": logical_name, "last_used_at": last_used,
                        "templates": [entry for entry in attempted if entry["path"].rsplit("/", 1)[0] == logical_name],
                        "detections": [hit for hit in output if hit["logical_name"] == logical_name],
                    }
            else:
                index[name] = {**event, "last_used_at": last_used}
            atomic_write_json(index_path, index)
        return output if _regions is None else results
