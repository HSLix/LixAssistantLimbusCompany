"""从完整 Agent History 提取请求、用量和显式工具使用记录。"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path

from .agent_log import read_events


KNOWLEDGE_QUERIES = frozenset({"knowledge_search", "knowledge_search_literal", "knowledge_search_hybrid",
                               "knowledge_read", "knowledge_git"})


def summarize_agent_events(rows, *, skill_names=()):
    """只计入有完成记录的显式读取；未报告的 Token 不推算成零。"""
    requests = tokens = covered = 0
    starts = {}
    tool_calls = Counter()
    tool_successes = Counter()
    skill_reads = Counter()
    round_starts = {}
    elapsed = 0.0
    for row in rows:
        event = row.get("event", {})
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind in {"lalc_request", "lalc_compaction_request"}:
            requests += 1
        elif kind == "message_end" and isinstance(event.get("message"), dict) and event["message"].get("role") == "assistant":
            usage = event["message"].get("usage")
            amount = usage.get("totalTokens") if isinstance(usage, dict) else None
            if type(amount) is int and amount > 0:
                tokens += amount
                covered += 1
        elif kind == "lalc_compaction_usage":
            usage = event.get("usage")
            amount = usage.get("totalTokens") if isinstance(usage, dict) else None
            if type(amount) is int and amount > 0:
                tokens += amount
                covered += 1
        elif kind == "tool_execution_start":
            name = event.get("toolName")
            identity = event.get("toolCallId")
            if isinstance(name, str) and identity is not None:
                tool_calls[name] += 1
                starts[identity] = (name, event.get("args"))
        elif kind == "tool_execution_end":
            call = starts.pop(event.get("toolCallId"), None)
            if call is None or event.get("isError") is not False:
                continue
            name, args = call
            tool_successes[name] += 1
            if name == "read" and isinstance(args, dict):
                path = args.get("path") or args.get("file_path")
                if isinstance(path, str):
                    path = path.replace("\\", "/")
                    if "/skills/" in path or path.startswith("skills/") or "/lalc-skills-" in path:
                        parts = path.split("/")
                        skill = (parts[-2] if path.endswith("/SKILL.md") else
                                 parts[parts.index("references") - 1] if "references" in parts else None)
                        if skill and (not skill_names or skill in skill_names):
                            skill_reads[skill] += 1
        elif kind == "round_started":
            if isinstance(row.get("time"), str):
                round_starts[row.get("round")] = row["time"]
        elif kind == "round_finished":
            start = round_starts.pop(row.get("round"), None)
            if start and isinstance(row.get("time"), str):
                elapsed += (datetime.fromisoformat(row["time"]) - datetime.fromisoformat(start)).total_seconds()
    return {
        "requests": requests,
        "reported_tokens": tokens,
        "requests_with_token_usage": covered,
        "agent_seconds": round(elapsed, 3),
        "tool_calls": dict(tool_calls),
        "tool_successes": dict(tool_successes),
        "skill_reads": dict(skill_reads),
        "knowledge_queries": sum(tool_successes[name] for name in KNOWLEDGE_QUERIES),
    }


def summarize_agent_log(path: Path, *, skill_names=()):
    """读取一个正式 Agent History；异常日志直接报错，不伪造完整统计。"""
    return summarize_agent_events(read_events(path), skill_names=skill_names)


def main(argv=None):
    """独立查看一个 Agent History 的可观察统计。"""
    parser = argparse.ArgumentParser(description="Summarize LALC Agent History")
    parser.add_argument("events", type=Path, help="Path to log/events.jsonl")
    args = parser.parse_args(argv)
    print(json.dumps(summarize_agent_log(args.events), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
