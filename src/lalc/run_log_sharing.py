"""单次运行日志的只读快照、ZIP 传输及隔离导入。"""

from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import uuid
import zipfile

from .work_files import WorkDirectory, work_file
from .file_content import (FileContent, checkpoint, copy_content, require_disk, require_memory,
                           content_hash, file_transfers, transfer_file, write_content)
from .page_packages import real_directory
from .process_lock import ProcessLock
from .run_logs import image_path, lines, snapshot, trace_path
from .runtime import atomic_write_json
from .sharing import strict_json, json_bytes
from threading import Event


AI_REPAIR_SUMMARY = 'ai-repair-summary.json'
LOG_PART_LIMIT = 20_000_000
_VOLUMES_COMMENT = b'lalc-run-log-volumes-v1'


def run_id_lock(root):
    """本机执行、导入提交及旧副本补号共用短时编号锁。"""
    return ProcessLock('run-id:' + os.path.normcase(str(root.resolve())), blocking=True)


def reserve_run_ids(root, count=1):
    """持有编号锁时持久预留一段编号；写入失败后的空号允许保留。"""
    path = root / 'run-sequence.json'
    if path.exists():
        value = json.loads(path.read_text(encoding='utf-8'))
        if (type(value) is not dict or set(value) != {'last_run_id'}
                or type(value['last_run_id']) is not int or value['last_run_id'] < 0):
            raise ValueError('run-sequence.json is invalid')
        last = value['last_run_id']
    else:
        last = max((data.get('local_run_id', 0) for _, data in _import_metadata(root)), default=0)
    existing = (int(item.stem) for folder, pattern in (('traces', '*.jsonl'), ('run-usage', '*.json'))
                for item in (root / folder).glob(pattern) if item.stem.isdecimal())
    last = max(last, max(existing, default=0))
    atomic_write_json(path, {'last_run_id': last + count})
    return range(last + 1, last + count + 1)


def _import_metadata(root, *, keys=None, check=lambda: None):
    """只枚举可定位到真实 Trace 的已提交副本。"""
    imported = real_directory(root / 'imported-run-logs')
    for folder in imported.iterdir() if imported.is_dir() else ():
        if folder.name.startswith('.') or (keys is not None and folder.name not in keys):
            continue
        check()
        try:
            real_directory(folder)
            data = strict_json(FileContent.from_path(folder / 'run.json'))
            original, local = data['run_id'], data.get('local_run_id', 0)
            if type(original) is not int or original < 1:
                continue
            if 'local_run_id' in data and (type(local) is not int or local < 1):
                continue
            trace_path(folder, original)
        except (OSError, ValueError, KeyError, TypeError):
            continue
        yield folder, data


def imported_logs(root, *, keys=None, assign_missing=True, check=lambda: None):
    """为旧导入副本补号，原始 Trace、截图和副本路径保留。"""
    entries = dict(_import_metadata(root, keys=keys, check=check))
    missing = {folder for folder, data in entries.items() if 'local_run_id' not in data}
    if assign_missing and missing:
        with run_id_lock(root):
            current = dict(_import_metadata(root, keys={folder.name for folder in missing}, check=check))
            pending = sorted(folder for folder, data in current.items() if 'local_run_id' not in data)
            if pending:
                for folder, identity in zip(pending, reserve_run_ids(root, len(pending))):
                    check()
                    data = {**current[folder], 'local_run_id': identity}
                    try:
                        with work_file(dir=folder, prefix='.run-id-') as stream:
                            stream.write(json_bytes(data))
                            stream.close()
                            Path(stream.name).replace(folder / 'run.json')
                    except FileNotFoundError:
                        # 数据清理可能已移走副本，不能重新创建目录。
                        current.pop(folder)
                    else:
                        current[folder] = data
            for folder in missing:
                entries.pop(folder)
            entries.update(current)
    return [dict(key=folder.name, root=folder, run_id=data.get('local_run_id'),
                 original_run_id=data['run_id'], imported=True) for folder, data in entries.items()]


def _run_start(root, run_id, environment=None):
    """从开头读取启动版本与首个有效事件时间，兼容没有启动事件的片段。"""
    base_manifest_id = None
    first_record = True
    with trace_path(root, run_id).open('rb') as stream:
        for raw in stream:
            checkpoint()
            require_memory(len(raw) * 12)
            if not raw.strip():
                continue
            try:
                record = json.loads(raw)
                if first_record and raw.endswith(b'\n') and record.get('event') == 'run_started':
                    if environment is not None and isinstance(record.get("environment"), dict):
                        environment.update(record["environment"])
                    identity = record.get('base_manifest_id')
                    if isinstance(identity, str) and identity:
                        base_manifest_id = identity
                value = record.get('recorded_at')
                stamp = datetime.fromisoformat(value)
                if stamp.tzinfo is not None:
                    return value, base_manifest_id
            except (ValueError, TypeError, AttributeError):
                pass
            first_record = False
    return None, base_manifest_id


def start_time(root, run_id):
    """使用首条有效事件时间；缺失时不伪造运行时间。"""
    return _run_start(root, run_id)[0]


def list_logs(root, *, keys=None, read_start=True, assign_missing=True):
    """枚举本机与隔离导入日志，按首个可用的事件时间排序。"""
    result = []
    for path in (root / 'traces').glob('*.jsonl'):
        if re.fullmatch(r'[1-9][0-9]*', path.stem) and not path.is_symlink():
            identity = int(path.stem)
            if keys is not None and identity not in keys:
                continue
            try:
                environment = {}
                started_at, base = _run_start(root, identity, environment) if read_start else (None, None)
            except (FileNotFoundError, ValueError):
                # 另一窗口可能刚提交清理，重新枚举时不保留已消失的行。
                continue
            result.append(dict(key=identity, root=root, run_id=identity, imported=False,
                               started_at=started_at, base_manifest_id=base, environment=environment))
    for entry in imported_logs(root, keys=keys, assign_missing=assign_missing):
        try:
            started_at, base = _run_start(entry['root'], entry['original_run_id']) if read_start else (None, None)
            result.append({**entry, 'started_at': started_at, 'base_manifest_id': base})
        except (OSError, ValueError):
            continue
    def order(item):
        value = item['started_at']
        return (datetime.fromisoformat(value).timestamp() if value else float('-inf'), str(item['key']))
    return sorted(result, key=order, reverse=True) if read_start else result


def _evidence(value):
    if isinstance(value, dict):
        if isinstance(value.get('evidence_id'), str):
            yield value['evidence_id']
        for item in value.values():
            yield from _evidence(item)
    elif isinstance(value, list):
        for item in value:
            yield from _evidence(item)


def _repair_round(record):
    """提取可分享的统计字段，旧日志缺失值保留为 null。"""
    result = record.get('result')
    if not isinstance(result, dict):
        result = {}
    row = {}
    for field in ('requests', 'compaction_requests', 'reported_tokens', 'requests_with_token_usage'):
        value = result.get(field)
        row[field] = value if type(value) is int and value >= 0 else None
    if row['requests'] is None or row['compaction_requests'] is None:
        row['total_requests'] = None
    else:
        row['total_requests'] = row['requests'] + row['compaction_requests']
    for field in ('provider', 'model', 'status'):
        value = result.get(field)
        row[field] = value if isinstance(value, str) and value else None
    duration = result.get('duration_seconds')
    try:
        duration = float(duration) if type(duration) in (int, float) else None
    except OverflowError:
        duration = None
    row['duration_seconds'] = duration if duration is not None and 0 <= duration < math.inf else None
    return {**row, 'session_id': record.get('session_id') if isinstance(record.get('session_id'), str) else None,
            'round': record.get('round') if type(record.get('round')) is int else None}


def _repair_summary(run_id, rounds, invoked, run_finished):
    """按同一 Trace 快照汇总已返回的轮次，明确缺失的用量和结果。"""
    unreported = max(0, invoked - len(rounds))
    totals = {}
    for field in ('duration_seconds', 'total_requests', 'requests', 'compaction_requests',
                  'reported_tokens', 'requests_with_token_usage'):
        values = [row[field] for row in rounds if row[field] is not None]
        totals[field] = sum(values) if values else None
    if totals['duration_seconds'] is not None and not math.isfinite(totals['duration_seconds']):
        totals['duration_seconds'] = None
    usage_complete = not unreported and all(
        row['total_requests'] is not None
        and row['reported_tokens'] is not None
        and row['requests_with_token_usage'] == row['total_requests']
        for row in rounds
    )
    return dict(run_id=run_id, run_finished=run_finished, unreported_rounds=unreported,
                totals=totals, token_usage_complete=usage_complete, rounds=rounds)


def export_log(root, run_id, destination, boundary=None):
    """在同一完整记录边界内压缩正文、原图和 AI 修复汇总。"""
    root, destination = Path(root), Path(destination)
    boundary = boundary or snapshot(root, run_id)
    _export_range(root, run_id, destination, boundary, 0, boundary[2])


def _record_images(root, run_id, record):
    """只收录当前 Run 中存在且可安全读取的引用截图。"""
    for identity in dict.fromkeys(_evidence(record)):
        if re.fullmatch(fr'{run_id}/[0-9]+', identity):
            image = image_path(root, run_id, {'evidence_id': identity})
            if image is None:
                raise ValueError('Invalid evidence path.')
            real_directory(image.parent)
            if image.is_file():
                yield 'evidence/' + identity + image.suffix, image


def _copy_trace_range(source, target, start, end, *, sizing=False):
    """流式复制固定区间，保留取消及截断检查。"""
    source.seek(start)
    remaining = end - start
    # 分享不携带本机硬件组合。等长留白保留分卷边界，首条日志仍为有效 JSON。
    if start == 0 and remaining:
        first = source.readline(remaining)
        remaining -= len(first)
        if b'"environment"' in first:
            record = json.loads(first)
            if record.get("event") == "run_started" and "environment" in record:
                record.pop("environment")
                safe = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf8")
                if len(safe) >= len(first):
                    raise ValueError("无法保留首条日志边界。")
                first = safe.ljust(len(first) - 1) + b"\n"
        target.write(first)
    while remaining:
        if sizing:
            checkpoint()
        else:
            checkpoint(end - start - remaining, end - start, 'Trace')
        chunk = source.read(min(65536, remaining))
        if not chunk:
            raise ValueError('Run log was truncated during export.')
        target.write(chunk)
        remaining -= len(chunk)


def _zip_index(run_id, files, part, start, end):
    """试算和正式写入共用索引结构与编码。"""
    version = 2 if AI_REPAIR_SUMMARY in files else 1
    metadata = dict(format='lalc-run-log', version=version, run_id=run_id, files=files)
    if part is not None:
        metadata.update(version=3, part={**part, 'start': start, 'end': end})
    return json_bytes(metadata)


def _export_range(root, run_id, destination, boundary, start, end, part=None, limit=None):
    """写入完整记录区间，只有最终 ZIP 符合大小限制才替换目标。"""
    require_disk([(destination.parent, end - start)])
    with WorkDirectory(dir=destination.parent) as directory:
        stage = Path(directory)
        trace = stage / 'trace.jsonl'
        with trace_path(root, run_id).open('rb') as source, trace.open('wb') as target:
            _copy_trace_range(source, target, start, end)
        current = snapshot(root, run_id)
        if current[:2] != boundary[:2] or current[2] < boundary[2]:
            raise ValueError('Run log was replaced during export.')
        files = {f'traces/{run_id}.jsonl': FileContent.from_path(trace)}
        rounds, invoked, run_finished = [], 0, False
        for _, _, raw in lines(trace, 0, end - start, False, Event()):
            checkpoint()
            try:
                record = json.loads(raw)
            except (ValueError, UnicodeError):
                continue
            if part is None and isinstance(record, dict):
                event = record.get('event')
                if event == 'agent_invoked':
                    invoked += 1
                elif event == 'runtime_agent_result':
                    rounds.append(_repair_round(record))
                elif event == 'run_finished':
                    run_finished = True
            for name, image in _record_images(root, run_id, record):
                if name not in files:
                    files[name] = FileContent.from_path(image)
        if invoked or rounds:
            summary = _repair_summary(run_id, rounds, invoked, run_finished)
            files[AI_REPAIR_SUMMARY] = json.dumps(summary, indent=2, allow_nan=False).encode('ascii') + b'\n'
        index = {name: dict(size=len(content), sha256=content_hash(content)) for name, content in files.items()}
        require_disk([(destination.parent, sum(len(content) + 1024 for content in files.values()))])
        pending = stage / 'log.zip'
        with file_transfers("Writing ZIP", len(files)) as progress:
            with zipfile.ZipFile(pending, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr('run.json', _zip_index(run_id, index, part, start, end),
                                 compress_type=zipfile.ZIP_STORED if part else zipfile.ZIP_DEFLATED)
                for number, (name, content) in enumerate(files.items()):
                    checkpoint(number, len(files), name)
                    if part and name.startswith('evidence/'):
                        info = zipfile.ZipInfo(name)
                    else:
                        info = name
                    with archive.open(info, 'w', force_zip64=True) as stream:
                        copy_content(content, stream, name=name)
                    progress.complete()
                    if limit is not None and archive.fp.tell() >= limit:
                        return False
            checkpoint(len(files), len(files), 'ZIP')
            if limit is not None and pending.stat().st_size >= limit:
                return False
            if destination.is_symlink():
                raise ValueError('ZIP destination must not be a link.')
            progress.update(phase="Finishing…")
            pending.replace(destination)
    progress.update(finished=True)
    return True


class _ZipSize:
    """供 ZipFile 计算压缩结果及格式开销，无需保存试算数据。"""

    def __init__(self):
        self.position = 0

    def tell(self):
        return self.position

    def seek(self, position):
        self.position = position

    def write(self, data):
        self.position += len(data)
        return len(data)

    def flush(self):
        pass


def _part_fits(source, run_id, part, start, end, images, records, limit):
    """只压缩正文来测大小，已压缩截图按原大小计入 ZIP。"""
    sizes = {name: size for name, (first, size) in images.items() if first <= records}
    image_bytes = sum(sizes.values())
    if image_bytes >= limit:
        return False
    return _part_size(source, run_id, part, start, end, sizes) < limit


def _part_size(source, run_id, part, start, end, images):
    """按实际 ZIP 结构计算一段 Trace 及其关联原图的归档字节数。"""
    sizes = dict(images)
    image_bytes = sum(sizes.values())
    trace = f'traces/{run_id}.jsonl'
    sizes[trace] = end - start
    index = {name: dict(size=size, sha256='0' * 64) for name, size in sizes.items()}
    target = _ZipSize()
    with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('run.json', _zip_index(run_id, index, part, start, end), compress_type=zipfile.ZIP_STORED)
        with archive.open(trace, 'w', force_zip64=True) as stream:
            _copy_trace_range(source, stream, start, end, sizing=True)
        # 能通过大小上限的分卷不会因省略截图内容而改变 ZIP64 偏移字段。
        for name in sizes.keys() - {trace}:
            checkpoint()
            with archive.open(zipfile.ZipInfo(name), 'w', force_zip64=True):
                pass
    return target.tell() + image_bytes


def export_log_parts(root, run_id, directory, boundary=None, *, max_parts=1, limit=LOG_PART_LIMIT):
    """从最新完整记录向前分卷，返回工作目录内可独立导入的连续 ZIP。"""
    if type(max_parts) is not int or max_parts < 1 or not 0 < limit <= LOG_PART_LIMIT:
        raise ValueError('Invalid log volume limit.')
    root, directory = Path(root), Path(directory)
    boundary = boundary or snapshot(root, run_id)
    path = trace_path(root, run_id)
    export_id, end = uuid.uuid4().hex, boundary[2]
    parts = []
    with path.open('rb') as source:
        for index in range(1, max_parts + 1):
            target = directory / f'{export_id}-part-{index:04}.zip'
            part = dict(export_id=export_id, index=index, trace_end=boundary[2])
            start = _part_start(path, source, root, run_id, end, part, limit)
            if start is None:
                break
            if not _export_range(root, run_id, target, boundary, start, end, part, limit):
                raise ValueError('Log files changed during export.')
            parts.append(target)
            end = start
            if not end:
                break
    if not parts:
        raise ValueError('No log records fit in a ZIP smaller than 20 MB.')
    return parts


def _part_start(path, source, root, run_id, end, part, limit):
    """从最新事件向前找能装入本卷的记录边界。"""
    starts, images = [], {}
    known_fit, estimate, trial_size = 0, 0, limit
    for start, _, raw in lines(path, 0, end, True, Event()):
        checkpoint()
        starts.append(start)
        estimate += len(raw) + 1
        try:
            record = json.loads(raw)
        except (ValueError, UnicodeError):
            record = None
        for name, image in _record_images(root, run_id, record):
            if name not in images:
                size = image.stat().st_size
                images[name] = (len(starts), size)
                estimate += size
        if estimate >= trial_size:
            if not _part_fits(source, run_id, part, start, end, images, len(starts), limit):
                break
            known_fit = len(starts)
            trial_size = estimate * 2
    else:
        if starts:
            if starts[-1] != 0:
                starts.append(0)
            if len(starts) == known_fit or _part_fits(source, run_id, part, 0, end, images, len(starts), limit):
                return 0
    upper = len(starts)
    while known_fit + 1 < upper:
        count = (known_fit + upper) // 2
        if _part_fits(source, run_id, part, starts[count - 1], end, images, count, limit):
            known_fit = count
        else:
            upper = count
    return starts[known_fit - 1] if known_fit else None


def save_log_archive(archives, destination):
    """原子保存 ZIP，仅在有多卷时添加一层未重复压缩的容器。"""
    destination = Path(destination)
    real_directory(destination.parent)
    if destination.is_symlink():
        raise ValueError('ZIP destination must not be a link.')
    contents = [FileContent.from_path(path) for path in archives]
    if not contents:
        raise ValueError('Missing log archives.')
    size = sum(map(len, contents))
    require_disk([(destination.parent, size + (512 * len(contents) if len(contents) > 1 else 0))])
    with WorkDirectory(dir=destination.parent) as directory:
        pending = Path(directory) / 'log.zip'
        if len(contents) == 1:
            write_content(pending, contents[0])
        else:
            with file_transfers('Writing ZIP', len(contents)) as progress:
                with zipfile.ZipFile(pending, 'w', compression=zipfile.ZIP_STORED) as archive:
                    archive.comment = _VOLUMES_COMMENT
                    for number, content in enumerate(contents, 1):
                        name = f'part-{number:04}.zip'
                        with archive.open(name, 'w') as stream:
                            copy_content(content, stream, name=name)
                        progress.complete()
                progress.update(phase='Finishing…')
        checkpoint()
        pending.replace(destination)
    if len(contents) > 1:
        progress.update(finished=True)


def _extract_logs(stage, archive_path, *, volume_number=None):
    """校验 ZIP 索引、路径、范围和哈希，再解压到隔离目录。"""
    archive_path = Path(archive_path)
    if archive_path.is_symlink() or not archive_path.is_file():
        raise ValueError('ZIP must be a regular file.')
    with archive_path.open('rb') as stream:
        ending = zipfile._EndRecData(stream)
        if ending is None:
            raise ValueError('Invalid ZIP index.')
        require_memory(ending[zipfile._ECD_SIZE] * 12)
    with zipfile.ZipFile(archive_path) as archive:
        members = archive.infolist()
        names = [info.filename for info in members]
        if len(set(names)) != len(names):
            raise ValueError('Duplicate ZIP members.')
        for info in members:
            checkpoint()
            if (info.flag_bits & 1 or info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                    or stat.S_IFMT(info.external_attr >> 16) not in {0, stat.S_IFREG} or info.is_dir()):
                raise ValueError('Unsupported ZIP member.')
        if archive.comment == _VOLUMES_COMMENT and volume_number is None:
            yield from _extract_volumes(stage, archive, members)
            return
        if 'run.json' not in names:
            raise ValueError('Missing run log index.')
        require_memory(archive.getinfo('run.json').file_size * 12)
        metadata = strict_json(archive.read('run.json'))
        if type(metadata) is not dict:
            raise ValueError('Invalid run log package.')
        version = metadata.get('version')
        fields = {'format', 'version', 'run_id', 'files'}
        if version == 3:
            fields.add('part')
        if (set(metadata) != fields or metadata['format'] != 'lalc-run-log'
                or type(version) is not int or version not in (1, 2, 3)
                or type(metadata['run_id']) is not int or metadata['run_id'] < 1 or type(metadata['files']) is not dict):
            raise ValueError('Invalid run log package.')
        identity, files = metadata['run_id'], metadata['files']
        trace_name = f'traces/{identity}.jsonl'
        has_summary = version == 2
        if (trace_name not in files or set(names) != {'run.json', *files}
                or has_summary != (AI_REPAIR_SUMMARY in files)):
            raise ValueError('ZIP contents do not match index.')
        for name, record in files.items():
            if (name not in {trace_name, AI_REPAIR_SUMMARY}
                    and not re.fullmatch(fr'evidence/{identity}/[0-9]+\.(png|avif)', name)):
                raise ValueError('Unexpected ZIP path.')
            if (type(record) is not dict or set(record) != {'size', 'sha256'}
                    or type(record['size']) is not int or record['size'] < 0
                    or record['size'] != archive.getinfo(name).file_size
                    or not isinstance(record['sha256'], str) or not re.fullmatch('[0-9a-f]{64}', record['sha256'])):
                raise ValueError('Invalid ZIP size or hash.')
        if version == 3:
            _validate_part(metadata['part'], files[trace_name]['size'])
        if volume_number is not None and (version != 3 or metadata['part']['index'] != volume_number):
            raise ValueError('Invalid inner log volume.')
        require_disk([(stage, sum(info.file_size + 4096 for info in members))])
        with file_transfers("Extracting files", len(files)) as progress:
            for number, (name, record) in enumerate(files.items()):
                transfer_file(0, record["size"], name)
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                digest, size = hashlib.sha256(), 0
                with archive.open(name) as source, target.open('wb') as output:
                    while chunk := source.read(65536):
                        checkpoint(number, len(files), name)
                        digest.update(chunk)
                        size += len(chunk)
                        if size > record['size']:
                            raise ValueError('ZIP size mismatch.')
                        output.write(chunk)
                        transfer_file(size, record["size"], name)
                if size != record['size'] or digest.hexdigest() != record['sha256']:
                    raise ValueError('ZIP hash mismatch.')
                transfer_file(size, record["size"], name, finished=True)
                progress.complete()
            if snapshot(stage, identity)[2] != (stage / trace_name).stat().st_size:
                raise ValueError('Incomplete log record.')
            checkpoint(len(files), len(files), 'Import')
    yield stage, metadata, progress


def _extract_volumes(stage, archive, members):
    """逐卷校验外层成员和同源身份，只使用受控的工作路径。"""
    if len(members) < 2:
        raise ValueError('Missing log volumes.')
    for info in members:
        match = re.fullmatch(r'part-([0-9]{4,10})\.zip', info.filename)
        if (not match or info.filename != f'part-{int(match[1]):04}.zip'
                or info.compress_type != zipfile.ZIP_STORED or info.compress_size != info.file_size
                or not 0 < info.file_size < LOG_PART_LIMIT):
            raise ValueError('Invalid log volume member.')
    identity = None
    for info in members:
        number = int(info.filename[5:-4])
        target = stage / f'part-{number}'
        target.mkdir()
        require_disk([(stage, info.file_size)])
        with work_file(dir=stage, suffix='.zip') as pending:
            with archive.open(info) as source:
                while chunk := source.read(65536):
                    checkpoint()
                    pending.write(chunk)
            path = Path(pending.name)
            pending.close()
            for entry in _extract_logs(target, path, volume_number=number):
                _, metadata, _ = entry
                part = metadata['part']
                source_id = (part['export_id'], metadata['run_id'], part['trace_end'])
                if identity is not None and identity != source_id:
                    raise ValueError('Log volumes belong to different exports.')
                identity = source_id
                yield entry


def _validate_part(part, trace_size):
    """范围使用原始 Trace 的半开字节区间，卷号从最新处开始。"""
    if (type(part) is not dict or set(part) != {'export_id', 'index', 'start', 'end', 'trace_end'}
            or not isinstance(part['export_id'], str) or not re.fullmatch('[0-9a-f]{32}', part['export_id'])
            or any(type(part[key]) is not int for key in ('index', 'start', 'end', 'trace_end'))
            or part['index'] < 1 or not 0 <= part['start'] < part['end'] <= part['trace_end']
            or (part['end'] == part['trace_end']) != (part['index'] == 1)
            or part['end'] - part['start'] != trace_size):
        raise ValueError('Invalid log volume range.')


def _join_parts(group, stage):
    """以原顺序合并已核验的连续正文，重复截图须一致。"""
    first, metadata = group[0]
    metadata = {**metadata, 'version': 1}
    metadata.pop('part')
    if len(group) == 1:
        return first, metadata
    trace = f"traces/{metadata['run_id']}.jsonl"
    files = {}
    require_disk([(stage, sum(item['files'][trace]['size'] for _, item in group))])
    target_trace = stage / trace
    target_trace.parent.mkdir(parents=True)
    with target_trace.open('wb') as output:
        for folder, item in reversed(group):
            for name, info in item['files'].items():
                checkpoint()
                if name == trace:
                    copy_content(FileContent(folder / name, info['size'], info['sha256']), output)
                    continue
                if name in files:
                    if files[name] != info:
                        raise ValueError('Conflicting screenshots in log volumes.')
                    continue
                target = stage / name
                target.parent.mkdir(parents=True, exist_ok=True)
                (folder / name).rename(target)
                files[name] = info
    content = FileContent.from_path(target_trace)
    files[trace] = dict(size=len(content), sha256=content.sha256)
    return stage, {**metadata, 'files': files}


def _part_groups(entries):
    """只把同次导出的相邻卷归组，缺卷时保留可用区间。"""
    batches = {}
    for stage, metadata in entries:
        part = metadata.get('part')
        if part is None:
            continue
        batch = batches.setdefault(part['export_id'], {})
        index = part['index']
        if index in batch and batch[index][1] != metadata:
            raise ValueError('Conflicting copies of a log volume.')
        batch[index] = stage, metadata
    for batch in batches.values():
        ordered = sorted(batch)
        group = [batch[ordered[0]]]
        for index in ordered[1:]:
            previous = group[-1][1]
            current = batch[index][1]
            newer, older = previous['part'], current['part']
            consecutive = index == newer['index'] + 1
            if (previous['run_id'] != current['run_id'] or newer['trace_end'] != older['trace_end']
                    or newer['start'] < older['end'] or consecutive != (newer['start'] == older['end'])):
                raise ValueError('Conflicting ranges in log volumes.')
            if not consecutive:
                yield group
                group = []
            group.append(batch[index])
        yield group


def import_logs(root, archive_paths):
    """一次选择内拼接连续卷，再以普通隔离日志提交；失败时撤回本批次。"""
    root = real_directory(Path(root))
    folder = real_directory(root / 'imported-run-logs')
    folder.mkdir(parents=True, exist_ok=True)
    with WorkDirectory(prefix='.pending-', dir=folder) as directory:
        work = Path(directory)
        from .diagnostic_bundle import unpack_bundle
        entries, daily = [], []
        progress = None
        for number, path in enumerate(archive_paths):
            stage = work / f'input-{number}'
            stage.mkdir()
            runs, texts = unpack_bundle(path, stage)
            if texts:
                daily.append(texts)
            for index, item in enumerate(runs):
                sub = stage / f'run-{index}'
                sub.mkdir()
                for target, metadata, progress in _extract_logs(sub, item):
                    entries.append((target, metadata))
        if not entries and not daily:
            return []
        pending = [(stage, metadata) for stage, metadata in entries if 'part' not in metadata]
        for number, group in enumerate(_part_groups(entries)):
            pending.append(_join_parts(group, work / f'joined-{number}'))
        checkpoint()
        committed = []
        if progress:
            progress.update(phase='Finishing…')
        with run_id_lock(root):
            try:
                if daily:
                    imported = real_directory(root / "imported-daily-logs")
                    imported.mkdir(exist_ok=True)
                    for texts in daily:
                        target = imported / str(uuid.uuid4())
                        texts.rename(target)
                        committed.append((texts, target))
                ids = reserve_run_ids(root, len(pending)) if pending else ()
                for (stage, metadata), local_id in zip(pending, ids):
                    target = folder / str(uuid.uuid4())
                    (stage / 'run.json').write_bytes(json_bytes({**metadata, 'local_run_id': local_id}))
                    stage.rename(target)
                    committed.append((stage, target))
            except Exception:
                for stage, target in reversed(committed):
                    target.rename(stage)
                raise
    if progress:
        progress.update(finished=True)
    return [target.name for _, target in committed if target.parent == folder]


def import_log(root, archive_path):
    """保留单包调用入口，分卷独自导入时可直接阅读。"""
    return import_logs(root, [archive_path])[0]
