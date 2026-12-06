"""从正式 Run Trace 按事件顺序列出本地截图证据。"""

from __future__ import annotations

from pathlib import Path

from lalc.run_logs import image_metadata, image_path, trace_records


def screenshot_sequence(data_root: Path, run_id: int) -> list[dict]:
    """同一帧只列首次引用；路径始终经 LALC 原有证据校验。"""
    if type(run_id) is not int or run_id < 1:
        raise ValueError("Run ID 必须是正整数。")
    seen = set()
    calls = {}
    result = []
    for record in trace_records(Path(data_root), run_id):
        if not isinstance(record, dict):
            continue
        if record.get("event") == "component_started" and type(record.get("call_id")) is int:
            calls[record["call_id"]] = record.get("logical_name", "")
        metadata = image_metadata(record)
        identity = metadata.get("evidence_id") if isinstance(metadata, dict) else None
        if not isinstance(identity, str) or identity in seen:
            continue
        path = image_path(Path(data_root), run_id, record)
        if path is None or not path.is_file():
            continue
        seen.add(identity)
        result.append({"sequence": record.get("sequence"), "evidence_id": identity,
                       "path": path, "recorded_at": record.get("recorded_at"),
                       "logical_name": record.get("logical_name", ""),
                       "step": calls.get(record.get("parent_call_id"), "")})
    return result
