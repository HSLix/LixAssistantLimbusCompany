"""用户诊断包：按本地日期包含应用日志，余量从最新一次执行向前填充。"""

from datetime import date, datetime
import errno
import json
from threading import Event
from pathlib import Path
import re
import stat
import uuid
import zipfile

from .file_content import checkpoint, require_disk
from .page_packages import real_directory
from .run_logs import lines, retained_runs, snapshot, trace_path
from .run_log_sharing import LOG_PART_LIMIT, _part_size, _record_images, export_log, export_log_parts
from .work_files import WorkDirectory

MAGIC = b"lalc-diagnostics-v1"
DAILY = re.compile(r"lalc-(\d{4}-\d{2}-\d{2})\.log")


def daily_files(folder):
    """仅接受程序自己定义的文件名，拒绝目录链接和非普通文件。"""
    for path in sorted(real_directory(folder).glob("lalc-*.log"), reverse=True):
        match = DAILY.fullmatch(path.name)
        if match and not path.is_symlink() and path.is_file():
            try:
                date.fromisoformat(match[1])
            except ValueError:
                continue
            yield path


def _copy(source, target, count):
    while count:
        checkpoint()
        chunk = source.read(min(count, 128 * 1024))
        if not chunk:
            raise ValueError("Log changed during export")
        target.write(chunk)
        count -= len(chunk)


def _daily_zip(path, files, keep):
    """固定追加前的长度。超限时从最旧的一端裁剪并跳过不完整行。"""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.comment = MAGIC
        for source, size in files:
            if keep <= 0:
                break
            with source.open("rb") as stream:
                if size > keep:
                    stream.seek(size - keep - 1)
                    if stream.read(1) != b"\n":
                        while stream.tell() < size:
                            checkpoint()
                            if stream.readline(min(65536, size - stream.tell())).endswith(b"\n"):
                                break
                if stream.tell() < size:
                    with archive.open(source.name, "w", force_zip64=True) as out:
                        _copy(stream, out, size - stream.tell())
            keep -= size
    return path.stat().st_size


def _daily_snapshot(root, archive, limit):
    files = [(p, p.stat().st_size) for p in daily_files(root / "logs")]
    total = sum(n for _, n in files)
    if _daily_zip(archive, files, total) < limit or limit == 0:
        return
    low, high = 0, total
    while high - low > 1:
        mid = (low + high) // 2
        if _daily_zip(archive, files, mid) < limit:
            low = mid
        else:
            high = mid
    _daily_zip(archive, files, low)


class ScreenshotLimitError(ValueError):
    """最近的截图和对应事件无法一起放进限额。"""


def _member_overhead(member):
    # 外层使用未压缩的 ASCII 文件名，本地头和中央目录分别为 30、46 字节。
    return 76 + 2 * len(member)


def _reserve_image(root, runs, limit):
    """保留从最新事件回溯到第一张可用截图的连续区间，避免应用文本挤掉全部截图。"""
    evidence = real_directory(root / "evidence")
    candidates = {key for key, _ in runs if (evidence / str(key)).is_dir()}
    if not candidates:
        return 0
    reserve = 0
    for key, boundary in runs:
        path = trace_path(root, key)
        end = boundary[2]
        start, images = 0, {}
        if key in candidates:
            for offset, _, raw in lines(path, 0, end, True, Event()):
                checkpoint()
                try:
                    record = json.loads(raw)
                except (ValueError, UnicodeError):
                    continue
                images = {name: p.stat().st_size for name, p in _record_images(root, key, record)}
                if images:
                    start = offset
                    break
            candidates.remove(key)
            if not candidates and not images:
                return 0
        part = dict(export_id="0" * 32, index=1, trace_end=end)
        with path.open("rb") as source:
            reserve += _part_size(source, key, part, start, end, images) + _member_overhead(f"run-{key}.zip")
        if images:
            if reserve + 22 + len(MAGIC) >= limit:
                raise ScreenshotLimitError()
            return reserve
    return 0


def export_bundle(root, folder, *, limited=True, limit=LOG_PART_LIMIT):
    """在目标盘暂存并原子提交一个 ZIP。只从本机读取，导入副本永不参与。"""
    if not 0 < limit <= LOG_PART_LIMIT:
        raise ValueError("Invalid diagnostic limit")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    folder = real_directory(folder)
    root = real_directory(root)
    real_directory(root / "traces")
    name = f"LALC-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:8]}.zip"
    with WorkDirectory(dir=folder, prefix=".lalc-export-") as work:
        archive = Path(work) / name
        runs = [(key, boundary) for key in retained_runs(root) if (boundary := snapshot(root, key))[2]]
        reserve = _reserve_image(root, runs, limit) if limited else 0
        _daily_snapshot(root, archive, limit - reserve if limited else 0)
        used = archive.stat().st_size
        has_image = False
        with zipfile.ZipFile(archive, "a", compression=zipfile.ZIP_STORED) as bundle:
            if reserve and not bundle.namelist() and any(p.stat().st_size for p in daily_files(root / "logs")):
                raise ScreenshotLimitError()
            for identity, boundary in runs:
                checkpoint()
                member = f"run-{identity}.zip"
                overhead = _member_overhead(member)
                budget = limit - used - overhead
                if limited and budget <= 0:
                    break
                with WorkDirectory(dir=work) as part_dir:
                    if limited:
                        try:
                            part, = export_log_parts(root, identity, part_dir, boundary, limit=budget)
                        except ValueError as error:
                            if not str(error).startswith("No log records fit"):
                                raise
                            break
                        with zipfile.ZipFile(part) as inner:
                            has_image |= any(name.startswith("evidence/") for name in inner.namelist())
                            partial = inner.getinfo(f"traces/{identity}.jsonl").file_size < boundary[2]
                    else:
                        part = Path(part_dir) / member
                        export_log(root, identity, part, boundary)
                        partial = False
                    size = part.stat().st_size
                    if limited and size >= budget:
                        break
                    with part.open("rb") as source, bundle.open(member, "w", force_zip64=size >= zipfile.ZIP64_LIMIT) as out:
                        _copy(source, out, size)
                    used += size + overhead
                    if partial:
                        break
            if reserve and not has_image:
                raise ScreenshotLimitError()
            if not bundle.namelist():
                raise ValueError("No logs to export")
        if limited and archive.stat().st_size >= limit:
            raise ValueError("Diagnostic bundle exceeds the size limit")
        checkpoint()
        target = folder / name
        if target.exists() or target.is_symlink():
            raise FileExistsError(target)
        archive.rename(target)
        return target


def disk_full(error):
    return (error.errno in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}
            or getattr(error, "winerror", None) in {39, 112} or str(error).startswith("磁盘空间不足"))


def unpack_bundle(path, stage):
    """仅解开一层诊断包。内层单次运行仍由原有索引、哈希及路径校验处理。"""
    from .file_content import require_memory
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("ZIP must be a regular file.")
    with path.open("rb") as stream:
        ending = zipfile._EndRecData(stream)
        if ending is None:
            raise ValueError("Invalid ZIP index.")
        if ending[zipfile._ECD_COMMENT] != MAGIC:
            return [path], None
        require_memory(ending[zipfile._ECD_SIZE] * 12)
    daily = stage / "application"
    runs = []
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        if not members or len(set(archive.namelist())) != len(members):
            raise ValueError("Invalid diagnostic bundle")
        require_disk([(stage, sum(m.file_size + 4096 for m in members))])
        for info in members:
            name = info.filename
            if (info.flag_bits & 1 or stat.S_IFMT(info.external_attr >> 16) not in {0, stat.S_IFREG}
                    or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                raise ValueError("Unsupported diagnostic member")
            if match := DAILY.fullmatch(name):
                date.fromisoformat(match[1])
                daily.mkdir(exist_ok=True)
                dest = daily / name
            elif re.fullmatch(r"run-[1-9][0-9]*\.zip", name) and info.compress_type == zipfile.ZIP_STORED:
                dest = stage / name
                runs.append(dest)
            else:
                raise ValueError("Unexpected diagnostic member")
            with archive.open(info) as source, dest.open("xb") as out:
                _copy(source, out, info.file_size)
                if source.read(1):
                    raise ValueError("Invalid member size")
    return runs, daily if daily.exists() else None
