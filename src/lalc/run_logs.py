"""执行日志的快照、双向分块读取和完整正文搜索；不修改原始 Trace。"""

from __future__ import annotations

import json
from pathlib import Path
from threading import Event

from .actions import ASSET_MATCH_ACTIONS
from .file_content import FileContent, open_image, require_memory


ACTION_ENDS = {"trusted_action_returned", "trusted_action_failed", "trusted_action_interrupted"}
COMPONENT_TIMING_SUMMARY = "component_timing_summary"
AI_REPAIR_MESSAGES = {
    "agent_invoked": "AI intervened and is attempting a repair",
    "agent_recheck_started": "AI intervention ended. Retrying execution",
}
LIVE_LOG_LIMIT = 100
LIVE_STATE_EVENTS = {
    "run_started", "run_paused", "paused_by_user", "run_resumed", "input_resumed",
    "input_resume_requested", "input_resume_rejected", "run_cancel_requested",
    "component_failed", "execution_anomaly", "safe_task_termination",
    "step_reinvocation_failed", "run_finished",
    *AI_REPAIR_MESSAGES,
}


def ai_repair_message(event, translate=str) -> str | None:
    """两处运行日志共用同一份 AI 修复文案。"""
    message = AI_REPAIR_MESSAGES.get(event)
    return translate(message) if message is not None else None


def is_live_log(record: dict) -> bool:
    """仅筛选运行弹窗可见事件，完整 Trace 的存储不受此过滤影响。"""
    event = record.get("event")
    if event == "component_log":
        return record.get("level", "info").lower() in {"info", "warning", "error"}
    return event in LIVE_STATE_EVENTS


def component_timing_text(timings: dict[str, tuple[int, int]]) -> str:
    """用未舍入的耗时排序，正文同时展示调度次数、总耗时和平均耗时。"""
    def duration(nanoseconds: float) -> str:
        seconds, milliseconds = divmod(round(nanoseconds / 1_000_000), 1000)
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        prefix = f"{hours}时{minutes}分" if hours else f"{minutes}分" if minutes else ""
        return f"{prefix}{seconds}秒{milliseconds:03d}毫秒"

    rows = [(name, count, total, total / count) for name, (count, total) in timings.items()]
    lines = ["组件运行耗时"]
    for heading, index in (("按平均耗时降序", 3), ("按总耗时降序", 2)):
        lines.extend(("", heading))
        for name, count, total, average in sorted(rows, key=lambda row: (-row[index], row[0])):
            lines.append(f"{name} · {count}次 · 总耗时 {duration(total)} · 平均耗时 {duration(average)}")
        if not rows:
            lines.append("无组件调度")
    return "\n".join(lines)


def trace_path(root: Path, run_id: int) -> Path:
    """只访问数据目录内的正式数字 Run 文件，拒绝链接越界。"""
    if type(run_id) is not int or run_id < 1:
        raise ValueError("Invalid Run ID")
    path = root / "traces" / f"{run_id}.jsonl"
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError("Run log unavailable")
    return path


def snapshot(root: Path, run_id: int) -> tuple:
    """固定完整换行记录的末尾，不将正在追加的半行纳入本次阅读。"""
    path = trace_path(root, run_id)
    with path.open("rb") as stream:
        import os
        stat = os.fstat(stream.fileno())
        end = stat.st_size
        while end:
            start = max(0, end - 65536)
            stream.seek(start)
            chunk = stream.read(end - start)
            newline = chunk.rfind(b"\n")
            if newline >= 0:
                end = start + newline + 1
                break
            end = start
    return stat.st_dev, stat.st_ino, end, stat.st_mtime_ns, stat.st_size


def image_metadata(record: dict) -> dict:
    """截图动作的证据随返回值写入，其他记录沿用原有字段。"""
    if record.get("logical_name") == "observe.capture_screen":
        result = record.get("return_value")
        if isinstance(result, dict):
            return result
    return record.get("debug_image", record)


def image_path(root: Path, run_id: int, record: dict) -> Path | None:
    """仅解析当前 Run 的证据 ID，不信任历史绝对路径。"""
    metadata = image_metadata(record)
    identity = metadata.get("evidence_id", "") if isinstance(metadata, dict) else ""
    prefix, _, number = str(identity).partition("/")
    if prefix != str(run_id) or not number.isdecimal():
        return None
    for extension in ("avif", "png"):
        path = root / "evidence" / str(run_id) / f"{number}.{extension}"
        if (path.is_symlink() or path.parent.is_symlink() or (root / "evidence").is_symlink()
                or not path.resolve().is_relative_to(root.resolve())):
            return None
        if path.is_file() or extension == "png":
            return path


def display_json(value, depth=0):
    """保留 JSON 层次；短标量数组单行显示，字符串内容不做文本替换。"""
    compact = json.dumps(value, ensure_ascii=False)
    if not isinstance(value, (dict, list)) or not value:
        return compact
    if isinstance(value, list) and all(not isinstance(item, (list, dict)) for item in value) and len(compact) + depth * 2 <= 80:
        return compact
    pad, child = "  " * depth, "  " * (depth + 1)
    if isinstance(value, dict):
        parts = [child + json.dumps(key, ensure_ascii=False) + ": " + display_json(item, depth + 1)
                 for key, item in value.items()]
        return "{\n" + ",\n".join(parts) + "\n" + pad + "}"
    return "[\n" + ",\n".join(child + display_json(item, depth + 1) for item in value) + "\n" + pad + "]"


def action_match_hits(record: dict) -> list[dict]:
    """按返回顺序提取匹配动作的扁平命中，供日志和原图标注共用。"""
    name, result = record.get("logical_name"), record.get("return_value")
    if name not in ASSET_MATCH_ACTIONS or not isinstance(result, list):
        return []
    if name == "observe.match_asset_group_in_regions":
        return [hit for hits in result if isinstance(hits, list) for hit in hits]
    return result


def log_text(record: dict) -> str:
    """构造完整可搜索正文；显示折叠不改变此文本。"""
    if record.get("event") not in ACTION_ENDS:
        text = str(record.get("message", ""))
        if text.lstrip().startswith(("{", "[")):
            try:
                return display_json(json.loads(text))
            except ValueError:
                pass
        return text
    status = record["event"].removeprefix("trusted_action_")
    if status in {"failed", "interrupted"}:
        status += " (attempted)"
    text = f"{record['logical_name']} · {status}\n" + json.dumps(record.get("inputs", {}), ensure_ascii=False)
    if status == "returned" and record["logical_name"] == "observe.ocr":
        backend = record.get("ocr_backend")
        if backend in ("directml", "cpu"):
            text += "\nOCR backend: " + ("GPU (DirectML)" if backend == "directml" else "CPU")
    result = record.get("return_value")
    for i, item in enumerate(action_match_hits(record), 1):
        if isinstance(item, dict) and "score" in item:
            text += f"\n#{i}: score={item['score']}"
    if result is not None:
        text += "\n" + display_json(result)
    for key in ("failure_message", "message", "traceback", "reason"):
        if record.get(key):
            text += "\n" + str(record[key])
    if record.get("debug_image", {}).get("image_unavailable"):
        text += "\n[No screenshot available]"
    return text


def lines(path: Path, start: int, end: int, reverse: bool, cancelled: Event):
    """在固定字节区间内分块扫描；暂不解析仍未换行的尾记录。"""
    with path.open("rb") as stream:
        stream.seek(max(start, end - 1))
        complete = end <= start or stream.read(1) == b"\n"
        if reverse:
            position, pending, skip = end, b"", not complete
            while position > start:
                if cancelled.is_set():
                    return
                size = min(65536, position - start)
                position -= size
                stream.seek(position)
                pending = stream.read(size) + pending
                require_memory(len(pending) * 12)
                parts = pending.split(b"\n")
                pending = parts[0]
                offset = position + len(pending) + 1
                indexed = []
                for part in parts[1:]:
                    indexed.append((offset, offset + len(part) + 1, part))
                    offset += len(part) + 1
                for a, b, part in reversed(indexed):
                    if b > end:  # split 后最后一个元素是尾片段。
                        if skip:
                            skip = False
                        continue
                    if part.strip():
                        yield a, b, part
            if pending.strip() and not skip:
                yield start, start + len(pending) + 1, pending
        else:
            stream.seek(start)
            pending, offset = b"", start
            while stream.tell() < end:
                if cancelled.is_set():
                    return
                pending += stream.read(min(65536, end - stream.tell()))
                require_memory(len(pending) * 12)
                parts = pending.split(b"\n")
                pending = parts.pop()
                for part in parts:
                    finish = offset + len(part) + 1
                    if part.strip():
                        yield offset, finish, part
                    offset = finish


def retained_runs(root):
    """列出可保留读取的本机 Run，实际访问仍经路径校验。"""
    return sorted((int(path.stem) for path in (root / "traces").glob("*.jsonl")
                   if path.stem.isdecimal() and int(path.stem) > 0 and not path.is_symlink()), reverse=True)


def trace_records(root, run_id, *, boundary=None, reverse=False, check=lambda: None):
    """按快照流式读取完整事件；损坏行交给调用者计数，不读取追加中的半行。"""
    if boundary is None:
        boundary = snapshot(root, run_id)
    for _, _, raw in lines(trace_path(root, run_id), 0, boundary[2], reverse, Event()):
        check()
        try:
            record = json.loads(raw)
            if not isinstance(record, dict):
                raise ValueError("Invalid trace record")
            yield record
        except (ValueError, UnicodeError):
            yield None


def run_log_counts(root, run_id, *, check=lambda: None):
    """统计整份 Run 快照的显式警告与错误等级，不受分页和筛选影响。"""
    counts = {"scope": "full_run", "warning": 0, "error": 0, "damaged_records": 0}
    for record in trace_records(root, run_id, check=check):
        if record is None:
            counts["damaged_records"] += 1
            continue
        level = record.get("level")
        if isinstance(level, str) and level.lower() in {"warning", "error"}:
            counts[level.lower()] += 1
    return counts


def run_summary(root, run_id, *, check=lambda: None):
    """只读首尾事件，给列表提供终态摘要，完整结果留在 Trace。"""
    boundary = snapshot(root, run_id)
    first = next((r for r in trace_records(root, run_id, boundary=boundary, check=check) if r), {})
    last = next((r for r in trace_records(root, run_id, boundary=boundary, reverse=True, check=check)
                 if r and r.get("event") != COMPONENT_TIMING_SUMMARY), {})
    start = first if first.get("event") == "run_started" else {}
    end = last if last.get("event") == "run_finished" else {}
    result = end.get("result")
    result = result if isinstance(result, dict) else {}
    trial = start.get("developer_trial")
    duration = None
    try:
        from datetime import datetime
        duration = (datetime.fromisoformat(end["recorded_at"]) - datetime.fromisoformat(start["recorded_at"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        pass
    failure = result.get("failure_message") or result.get("reason")
    if not isinstance(failure, str):
        failure = None
    elif len(failure) > 512:
        failure = failure[:511] + "…"
    summary = {}
    if isinstance(result.get("failure_code"), str):
        summary["failure_code"] = result["failure_code"][:128]
    if isinstance(result.get("items"), list):
        summary["task_count"] = len(result["items"])
    if isinstance(result.get("all_tasks_succeeded"), bool):
        summary["all_tasks_succeeded"] = result["all_tasks_succeeded"]
    return {"run_id": run_id, "started_at": start.get("recorded_at"), "finished_at": end.get("recorded_at"),
            "working_manifest_id": end.get("working_manifest_id", start.get("base_manifest_id")),
            "duration_seconds": duration, "status": result.get("status", "unknown"),
            "logical_name": start.get("logical_name"), "manifest_id": start.get("base_manifest_id"),
            "source": "agent_trial" if trial is True else "user" if trial is False else "unknown",
            "result": summary if result else None, "failure_reason": failure}


def run_manifest_ids(root, run_id, boundary, *, cancelled):
    """从相同 Trace 快照读取基础版本，只在有可信结束记录时返回最终版本。"""
    def manifest_id(record, key):
        value = record.get(key)
        return value if isinstance(value, str) and value else None

    start = next(trace_records(root, run_id, boundary=boundary), None)
    base = manifest_id(start, "base_manifest_id") if start and start.get("event") == "run_started" else None
    records = trace_records(root, run_id, boundary=boundary, reverse=True)
    end = next(records, None)
    if end and end.get("event") == COMPONENT_TIMING_SUMMARY:
        end = next(records, None)
    if not end or end.get("event") != "run_finished":
        return base, None
    final = manifest_id(end, "working_manifest_id")
    if final is not None:
        return base, final
    # 历史日志未把最终版本写入结束事件，从最后一次实际切换向前确认。
    for record in records:
        if cancelled.is_set() or record is None:
            break
        event = record.get("event")
        if event == "working_manifest_selected":
            return base, manifest_id(record, "manifest_id")
        if event == "run_started":
            return base, base
    return base, None


def query_trace(root, run_ids, *, start_sequence=1, limit=100, levels=None, logical_name=None,
                keyword="", check=lambda: None, locations=None):
    """按原始事件搜索；匹配与续读游标统一使用本机查询编号。"""
    if type(start_sequence) is not int or start_sequence < 1 or type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("start_sequence 必须为正整数，limit 必须为 1–200。")
    if levels is not None and (not isinstance(levels, list) or not levels or
                              any(not isinstance(level, str) or level not in {"debug", "info", "warning", "error"} for level in levels)):
        raise ValueError("levels 必须为非空日志级别列表。")
    if logical_name is not None and (not isinstance(logical_name, str) or not logical_name):
        raise ValueError("logical_name 必须为非空字符串。")
    if not isinstance(keyword, str):
        raise ValueError("keyword 必须为字符串。")
    matches, damaged = [], 0
    for index, run_id in enumerate(run_ids):
        trace_root, trace_id = (root, run_id) if locations is None else locations[run_id]
        for record in trace_records(trace_root, trace_id, check=check):
            if record is None or type(record.get("sequence")) is not int:
                damaged += 1
                continue
            if record["sequence"] < (start_sequence if index == 0 else 1):
                continue
            level = record.get("level", "debug" if str(record.get("event", "")).startswith("trusted_action_") else "info")
            if levels is not None and level not in levels:
                continue
            if logical_name is not None and record.get("logical_name") != logical_name:
                continue
            if keyword.casefold() not in json.dumps(record, ensure_ascii=False).casefold():
                continue
            if len(matches) == limit:
                return {"matches": matches, "next": {"start_run_id": run_id, "start_sequence": record["sequence"]},
                        "damaged_records": damaged}
            matches.append({"run_id": run_id, "sequence": record["sequence"], "record": record})
    return {"matches": matches, "next": None, "damaged_records": damaged}


def read_page(root: Path, run_id: int, boundary: tuple, *, start=0, end=None,
              reverse=True, levels=("error", "warning", "info"), keyword="", images=False,
              limit=60, cancelled=None, translate=str) -> dict:
    """读取一批匹配项；稀疏搜索可扫描全区间，但不全量保存或解码。"""
    cancelled = cancelled or Event()
    if cancelled.is_set():
        return {"rows": [], "damaged": 0}
    path = trace_path(root, run_id)
    current = snapshot(root, run_id)
    if current[:2] != boundary[:2] or current[2] < boundary[2]:
        raise ValueError("Run log was replaced or truncated; select it again")
    end = boundary[2] if end is None else min(end, boundary[2])
    rows, damaged = [], 0
    if not levels:
        return {"rows": rows, "damaged": damaged}
    keyword = keyword.casefold()
    for a, b, raw in lines(path, start, end, reverse, cancelled):
        if cancelled.is_set():
            return {"rows": [], "damaged": damaged}
        try:
            record = json.loads(raw)
            if not isinstance(record, dict):
                raise ValueError("Invalid record")
            event = record.get("event")
            repair_message = ai_repair_message(event, translate)
            if event not in {"component_log", COMPONENT_TIMING_SUMMARY} and event not in ACTION_ENDS and repair_message is None:
                continue
            if event in ACTION_ENDS and (not isinstance(record.get("logical_name"), str)
                                        or not isinstance(record.get("inputs", {}), dict)
                                        or not isinstance(record.get("debug_image", {}), dict)):
                raise ValueError("Invalid action record")
            level = "debug" if event in ACTION_ENDS else record.get("level", "warning" if event == "agent_invoked" else "info")
            if level not in levels:
                continue
            text = log_text(record) if repair_message is None else repair_message
            if keyword and keyword not in (str(record.get("logical_name", "")) + "\n" + text).casefold():
                continue
            image = image_path(root, run_id, record)
            if images and image is None:
                continue
            dimensions = (16, 9)
            if image is not None:
                try:
                    with open_image(FileContent.from_path(image)) as decoded:
                        dimensions = decoded.size
                except (OSError, ValueError):
                    pass
            rows.append({"offset": a, "end": b, "record": record, "text": text,
                         "image": image, "dimensions": dimensions, "level": level})
            if len(rows) == limit:
                break
        except (ValueError, KeyError, TypeError):
            damaged += 1
    if not reverse:
        rows.reverse()
    return {"rows": rows, "damaged": damaged}
