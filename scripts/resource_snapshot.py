"""准备和组装可审查的默认资源快照。"""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import shutil
import zipfile

from lalc.default_resources import check_default_package
from lalc.page_packages import _relative
from lalc.resource_version import parse_resource_version
from lalc.sharing import SharingPackage, strict_json
from lalc.work_files import WorkDirectory

SNAPSHOT = "default-resources"


def object_path(obj):
    """唯一的 Workflow 使用固定目录，其余对象按类别和身份定位。"""
    if obj["kind"] == "workflow":
        return Path("workflow")
    identity = sha256(obj["id"].encode("utf-8")).hexdigest()
    return Path(obj["kind"]) / identity


def prepare_snapshot(archive, destination, version):
    """验证完整导出后同盘替换快照，恢复失败时保留旧副本。"""
    destination = Path(destination)
    parse_resource_version(version)
    with closing(SharingPackage(archive, destination.parent)) as package:
        check_default_package(package)
        with WorkDirectory(dir=destination.parent, prefix=".resource-snapshot-") as work:
            work = Path(work)
            pending = work / SNAPSHOT
            pending.mkdir()
            index = {"version": version, "objects": []}
            for obj in package.objects:
                entry = {key: obj[key] for key in ("kind", "id", "files")}
                index["objects"].append(entry)
                target = pending / object_path(entry)
                for name in entry["files"]:
                    path = target / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(obj["root"] / name, path)
            (pending / "snapshot.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if (destination.is_symlink() or destination.is_junction()) or (destination.exists() and not destination.is_dir()):
                raise ValueError("资源快照目标必须是普通目录。")
            backup = destination.parent / (work.name + "-previous")
            if destination.exists():
                destination.rename(backup)
            try:
                pending.rename(destination)
            except BaseException:
                if backup.exists():
                    try:
                        backup.rename(destination)
                    except OSError as error:
                        raise RuntimeError(f"无法恢复资源快照，旧副本保留在 {backup}") from error
                raise
            if backup.exists():
                shutil.rmtree(backup)


def assemble_snapshot(snapshot, archive):
    """校验快照声明与文件，组装并验证现有分享包格式。"""
    snapshot, archive = Path(snapshot), Path(archive)
    if (snapshot.is_symlink() or snapshot.is_junction()) or not snapshot.is_dir():
        raise ValueError(f"缺少默认资源快照：{snapshot}")
    index_path = snapshot / "snapshot.json"
    if index_path.is_symlink() or not index_path.is_file():
        raise ValueError("资源快照缺少清单。")
    index = strict_json(index_path.read_bytes())
    if type(index) is not dict or set(index) != {"version", "objects"} or type(index["objects"]) is not list:
        raise ValueError("资源快照清单无效。")
    version = index["version"]
    parse_resource_version(version)
    entries = index["objects"]
    if sum(isinstance(obj, dict) and obj.get("kind") == "workflow" for obj in entries) != 1:
        raise ValueError("默认资源快照需要一个 Workflow。")
    expected = {"snapshot.json"}
    with WorkDirectory(dir=archive.parent, prefix=".resource-assemble-") as work:
        pending = Path(work) / archive.name
        with zipfile.ZipFile(pending, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            info = zipfile.ZipInfo("sharing.json")
            info.compress_type = zipfile.ZIP_DEFLATED
            bundle.writestr(info, json.dumps({"format": "lalc-sharing", "version": 1, "objects": entries}, ensure_ascii=False))
            for number, obj in enumerate(entries):
                if type(obj) is not dict or set(obj) != {"kind", "id", "files"} or not isinstance(obj["kind"], str) or not isinstance(obj["id"], str) or type(obj["files"]) is not dict:
                    raise ValueError("资源快照对象无效。")
                for name in obj["files"]:
                    _relative(obj["kind"])
                    _relative(name)
                    relative = object_path(obj) / name
                    expected.add(relative.as_posix())
                    path = snapshot / relative
                    if any((parent.is_symlink() or parent.is_junction()) for parent in (path, *path.parents) if parent != snapshot.parent) or not path.is_file():
                        raise ValueError(f"资源快照文件缺失或不是普通文件：{relative}")
                    info = zipfile.ZipInfo(f"objects/{number}/{name}")
                    info.compress_type = zipfile.ZIP_DEFLATED
                    with path.open("rb") as source, bundle.open(info, "w", force_zip64=True) as target:
                        shutil.copyfileobj(source, target)
        actual = set()
        for path in snapshot.rglob("*"):
            if path.is_symlink() or path.is_junction() or not (path.is_file() or path.is_dir()):
                raise ValueError(f"资源快照包含链接或特殊文件：{path}")
            if path.is_file():
                actual.add(path.relative_to(snapshot).as_posix())
        if actual != expected:
            raise ValueError("资源快照包含缺失或未登记的文件。")
        with closing(SharingPackage(pending, archive.parent)) as package:
            check_default_package(package)
        if archive.is_symlink():
            raise ValueError("资源包目标不能是链接。")
        pending.replace(archive)
    return version
