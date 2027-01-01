"""零协官方发行包。只覆盖已安装的汉化数据，不下载程序或字体。"""

import ctypes
from hashlib import sha256
from io import BytesIO
import json
import logging
from pathlib import Path
import re
import shutil
from urllib.request import Request, urlopen
from uuid import uuid4
from zipfile import ZipFile

from .framework_update import _json
from .game_language import CHINESE, config_path
from .process_lock import ProcessLock
from .work_files import WorkDirectory

REPO = "LocalizeLimbusCompany"
TOOL = "LLC_MOD_Toolbox"
PREFIX = f"LimbusCompany_Data/Lang/{CHINESE}/"
MAX_DOWNLOAD = 32 * 1024 * 1024


def installed(game):
    pack = config_path(game).parent / CHINESE
    if pack.is_symlink() or pack.is_junction():
        raise ValueError("汉化目录被重定向")
    version = json.loads((pack / "Info/version.json").read_text("utf-8-sig"))["version"]
    if type(version) is not int or version <= 0:
        raise ValueError("本地汉化版本无效")
    return version


def release(name):
    return _json(f"https://api.github.com/repos/{REPO}/{name}/releases/latest")


def toolbox_version(path):
    from ctypes import wintypes
    api = ctypes.WinDLL("version", use_last_error=True)
    size = api.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        raise ValueError("无法读取工具箱版本")
    buf = ctypes.create_string_buffer(size)
    ptr = ctypes.POINTER(wintypes.DWORD)()
    length = wintypes.UINT()
    if not (api.GetFileVersionInfoW(str(path), 0, size, buf)
            and api.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length))
            and length.value >= 16 and ptr[0] == 0xFEEF04BD):
        raise ValueError("无效的工具箱版本")
    return ptr[2] >> 16, ptr[2] & 65535, ptr[3] >> 16, ptr[3] & 65535


def toolbox_update(path):
    current = toolbox_version(path)
    tag = release(TOOL)["tag_name"]
    if not re.fullmatch(r"[vV]?\d+(?:\.\d+){1,3}", tag):
        raise ValueError("工具箱版本格式未知")
    parts = tuple(map(int, tag.lstrip("vV").split(".")))
    return tag if parts + (0,) * (4 - len(parts)) > current else ""


def download(metadata, version):
    name = f"LimbusLocalize_{version}.zip"
    asset = next((a for a in metadata["assets"] if a["name"] == name), None)
    url = f"https://github.com/{REPO}/{REPO}/releases/download/{version}/{name}"
    if not asset or asset["browser_download_url"] != url or not 0 < asset["size"] <= MAX_DOWNLOAD:
        raise ValueError("官方发行包地址或大小无效")
    with urlopen(Request(url, headers={"User-Agent": "LALC"}), timeout=15) as response:
        content = response.read(MAX_DOWNLOAD + 1)
    if len(content) != asset["size"] or "sha256:" + sha256(content).hexdigest() != asset.get("digest"):
        raise ValueError("汉化包 SHA-256 校验失败")
    return content


def extract(content, stage, version):
    seen = set()
    total = 0
    with ZipFile(BytesIO(content)) as archive:
        for item in archive.infolist():
            relative = item.filename.removeprefix(PREFIX)
            parts = relative.split("/")
            total += item.file_size
            if item.is_dir() and item.filename.startswith(PREFIX):
                continue
            if (relative == item.filename or total > 128 * 1024 * 1024 or len(seen) >= 12000
                    or relative.casefold() in seen or parts[0].casefold() in {"font", "backupfont"}
                    or any(not part or part.endswith((" ", ".")) or "\\" in part or ":" in part
                           or Path(part).is_reserved() for part in parts)):
                raise ValueError("汉化包路径或大小无效")
            if not relative.endswith(".json") and relative != "Info/LICENSE":
                raise ValueError("汉化包含有非数据文件")
            seen.add(relative.casefold())
            dest = stage.joinpath(*parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(archive.read(item))
    if ("info/version.json" not in seen or len(seen) < 2 or
            json.loads((stage / "Info/version.json").read_bytes())["version"] != version):
        raise ValueError("汉化包版本不匹配")


def busy():
    from .child_agent import process_sessions
    return bool(process_sessions({"limbuscompany.exe", "llc_mod_toolbox.exe"}))


def install(game, current, version, content):
    pack = config_path(game).parent / CHINESE
    if version <= current or installed(game) != current:
        raise ValueError("本地汉化版本已变化")
    with WorkDirectory(dir=pack.parent, prefix=".lalc-stage-") as directory:
        stage = Path(directory)
        # 保留用户的字体、备份及其他自定义文件。拒绝链接，避免写到安装目录之外。
        for path in pack.rglob("*"):
            if path.is_symlink() or path.is_junction():
                raise ValueError("汉化目录含有重定向文件")
        shutil.copytree(pack, stage, dirs_exist_ok=True)
        extract(content, stage, version)
        with ProcessLock("game"), ProcessLock("llc-install"):
            if busy() or installed(game) != current:
                return False
            backup = pack.with_name(".lalc-backup-" + uuid4().hex)
            pack.rename(backup)
            try:
                stage.rename(pack)
            except Exception:
                backup.rename(pack)
                raise
            try:
                shutil.rmtree(backup)
            except OSError:
                logging.getLogger(__name__).warning("旧版汉化备份保留在 %s", backup)
    return True


def update(game):
    with ProcessLock("llc-update"):
        current = installed(game)
        metadata = release(REPO)
        tag = metadata["tag_name"]
        if not re.fullmatch(r"\d{10}", tag):
            raise ValueError("零协发行版本格式未知")
        version = int(tag)
        if version <= current:
            return "latest", current
        if busy() or not install(game, current, version, download(metadata, version)):
            return "deferred", version
        return "updated", version
