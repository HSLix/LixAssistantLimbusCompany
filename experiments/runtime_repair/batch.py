"""评测批次、不可覆盖的尝试历史与报告表。"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
import json
import re
import uuid

from lalc.process_lock import ProcessLock
from lalc.runtime import atomic_write_json
from lalc.work_files import work_file


CONDITIONS = {
    "all": (True, True, True),
    "none": (False, False, False),
    "no_workflow": (False, True, True),
    "no_game": (True, False, True),
    "no_knowledge": (True, True, False),
}
CONDITION_LABELS = {"all": "全部开启", "none": "全部关闭", "no_workflow": "关闭工作流 Skills",
                    "no_game": "关闭游戏知识 Skill", "no_knowledge": "关闭外部知识库"}
SKILL_GROUP = ("workflow-conventions", "workflow-development", "workflow-repair")
GAME_SKILL = "limbuscompany-knowledge"
REPORT_FIELDS = (
    "case_id", "condition", "workflow_skills_enabled", "game_skill_enabled", "knowledge_enabled",
    "outcome", "requests",
    "reported_tokens", "requests_with_token_usage", "repair_seconds", "agent_seconds", "verify_seconds",
    "workflow_skill_reads", "game_skill_reads", "knowledge_queries", "original_manifest_id",
    "final_manifest_id", "repair_run_id", "verify_run_id", "attempt",
)


def _manifest_id(value):
    if not isinstance(value, str) or str(uuid.UUID(value)) != value:
        raise ValueError("Manifest ID 必须是规范 UUID。")
    return value


def batch_root(data_root: Path, name: str) -> Path:
    """批次只进入 LALC 工作数据区，名称不允许路径穿越。"""
    if not isinstance(name, str) or not name or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for char in name):
        raise ValueError("批次名称只允许字母、数字、- 和 _。")
    return Path(data_root) / "work" / "runtime-repair-evaluation" / name


def create_batch(data_root: Path, name: str, baseline_manifest_id: str, recovery_manifest_id: str, cases: list[dict]) -> Path:
    """只登记已准备的 Manifest 身份；不修改 LALC Default。"""
    baseline_manifest_id = _manifest_id(baseline_manifest_id)
    recovery_manifest_id = _manifest_id(recovery_manifest_id)
    if not isinstance(cases, list) or not cases:
        raise ValueError("至少需要一个故障。")
    checked = []
    for item in cases:
        if (not isinstance(item, dict) or set(item) != {"id", "manifest_id", "fault"}
                or not isinstance(item["id"], str) or not re.fullmatch(r"[A-Za-z0-9_-]+", item["id"])
                or not isinstance(item["fault"], str) or not item["fault"].strip()):
            raise ValueError("故障需包含非空 id、manifest_id 和 fault。")
        checked.append({**item, "manifest_id": _manifest_id(item["manifest_id"])})
    if len({item["id"] for item in checked}) != len(checked):
        raise ValueError("故障编号不能重复。")
    root = batch_root(data_root, name)
    root.mkdir(parents=True, exist_ok=False)
    atomic_write_json(root / "plan.json", {"version": 1, "created_at": datetime.now(timezone.utc).isoformat(),
                                          "baseline_manifest_id": baseline_manifest_id,
                                          "recovery_manifest_id": recovery_manifest_id, "cases": checked})
    atomic_write_json(root / "attempts.json", {"version": 1, "cells": {}})
    return root


def load_plan(root: Path) -> dict:
    """重开批次时校验输入结构，拒绝损坏的案例清单。"""
    plan = json.loads((Path(root) / "plan.json").read_text(encoding="utf-8"))
    if (not isinstance(plan, dict) or plan.get("version") != 1 or not isinstance(plan.get("cases"), list)
            or not plan["cases"]):
        raise ValueError("批次计划无效。")
    _manifest_id(plan.get("baseline_manifest_id"))
    _manifest_id(plan.get("recovery_manifest_id"))
    for item in plan["cases"]:
        if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                or not re.fullmatch(r"[A-Za-z0-9_-]+", item["id"])
                or not isinstance(item.get("fault"), str) or not item["fault"].strip()):
            raise ValueError("故障定义无效。")
        _manifest_id(item["manifest_id"])
    if len({item["id"] for item in plan["cases"]}) != len(plan["cases"]):
        raise ValueError("故障编号重复。")
    return plan


def schedule(plan: dict) -> list[tuple[str, str]]:
    """逐故障轮换五种条件的先后，顺序固定且可复现。"""
    names = tuple(CONDITIONS)
    return [(case["id"], names[(position + offset) % len(names)])
            for position, case in enumerate(plan["cases"]) for offset in range(len(names))]


def load_attempts(root: Path) -> dict[str, list[dict]]:
    document = json.loads((Path(root) / "attempts.json").read_text(encoding="utf-8"))
    if document.get("version") != 1 or not isinstance(document.get("cells"), dict):
        raise ValueError("尝试记录无效。")
    return document["cells"]


def record_attempt(root: Path, case_id: str, condition: str, result: dict, *, current: int | None = None) -> int:
    """追加新尝试或更新同一次进行中的尝试，旧尝试仍可查询。"""
    root = Path(root)
    if (case_id, condition) not in schedule(load_plan(root)) or not isinstance(result, dict):
        raise ValueError("未知故障、条件或结果。")
    with ProcessLock("runtime-repair-evaluation:" + str(root.resolve())):
        cells = load_attempts(root)
        key = f"{case_id}:{condition}"
        attempts = cells.setdefault(key, [])
        if current is None:
            attempts.append({**result, "recorded_at": datetime.now(timezone.utc).isoformat()})
        else:
            if current != len(attempts) or current < 1:
                raise ValueError("只能更新当前尝试。")
            attempts[-1].update(result)
        atomic_write_json(root / "attempts.json", {"version": 1, "cells": cells})
        return len(attempts)


def report_rows(root: Path) -> list[dict]:
    """每个故障 × 条件固定一行；截图由 Run ID 关联而非自动页面判定。"""
    plan, cells = load_plan(root), load_attempts(root)
    manifests = {item["id"]: item["manifest_id"] for item in plan["cases"]}
    rows = []
    for case_id, condition in schedule(plan):
        enabled = CONDITIONS[condition]
        attempts = cells.get(f"{case_id}:{condition}", [])
        result = attempts[-1] if attempts else {}
        metrics = result.get("metrics") or {}
        skills = metrics.get("skill_reads") or {}
        rows.append({
            "case_id": case_id, "condition": condition,
            "workflow_skills_enabled": int(enabled[0]), "game_skill_enabled": int(enabled[1]),
            "knowledge_enabled": int(enabled[2]),
            "outcome": result.get("outcome", "pending"), "requests": metrics.get("requests", ""),
            "reported_tokens": metrics.get("reported_tokens", ""),
            "requests_with_token_usage": metrics.get("requests_with_token_usage", ""),
            "repair_seconds": result.get("repair_seconds", ""), "agent_seconds": metrics.get("agent_seconds", ""),
            "verify_seconds": result.get("verify_seconds", ""),
            "workflow_skill_reads": sum(skills.get(name, 0) for name in SKILL_GROUP) if attempts else "",
            "game_skill_reads": skills.get(GAME_SKILL, 0) if attempts else "",
            "knowledge_queries": metrics.get("knowledge_queries", ""),
            "original_manifest_id": manifests[case_id], "final_manifest_id": result.get("final_manifest_id", ""),
            "repair_run_id": result.get("repair_run_id", ""), "verify_run_id": result.get("verify_run_id", ""),
            "attempt": len(attempts) if attempts else "",
        })
    return rows


def export_csv(root: Path, destination: Path) -> Path:
    """同盘写完整报告表，再替换目标文件。"""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    content = StringIO(newline="")
    writer = csv.DictWriter(content, fieldnames=REPORT_FIELDS)
    writer.writeheader()
    writer.writerows(report_rows(root))
    temporary = None
    try:
        with work_file(dir=destination.parent, prefix=".report-", suffix=".csv", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(("\ufeff" + content.getvalue()).encode("utf-8"))
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return destination
