"""覆盖评测批次的五条件轮换、重跑留史和报告导出。运行：uv run --frozen pytest -q tests/test_runtime_repair_batch.py"""

import csv
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiments.runtime_repair.batch import create_batch, export_csv, load_attempts, report_rows, schedule, record_attempt


BASE = "00000000-0000-4000-8000-000000000001"
RECOVERY = "00000000-0000-4000-8000-000000000002"
FAULT_A = "00000000-0000-4000-8000-000000000003"
FAULT_B = "00000000-0000-4000-8000-000000000004"


def test_batch_rotates_conditions_and_retains_old_attempts(tmp_path: Path):
    root = create_batch(tmp_path, "night-1", BASE, RECOVERY,
                        [{"id": "C01", "manifest_id": FAULT_A, "fault": "KeyError"},
                         {"id": "C02", "manifest_id": FAULT_B, "fault": "TypeError"}])
    from experiments.runtime_repair.batch import load_plan
    order = schedule(load_plan(root))
    assert len(order) == 10
    assert order[:5] == [("C01", value) for value in ("all", "none", "no_workflow", "no_game", "no_knowledge")]
    assert order[5] == ("C02", "none")
    assert record_attempt(root, "C01", "all", {"outcome": "interrupted"}) == 1
    assert record_attempt(root, "C01", "all", {
        "outcome": "verified", "repair_run_id": 7, "verify_run_id": 8,
        "metrics": {"requests": 12, "reported_tokens": 1200, "requests_with_token_usage": 11,
                    "skill_reads": {"workflow-repair": 2}, "knowledge_queries": 1},
        "repair_seconds": 14,
    }) == 2
    assert len(load_attempts(root)["C01:all"]) == 2
    rows = report_rows(root)
    assert rows[0]["repair_run_id"] == 7 and rows[0]["verify_run_id"] == 8
    assert rows[0]["attempt"] == 2 and rows[0]["workflow_skill_reads"] == 2
    assert rows[1]["repair_run_id"] == "" and rows[1]["outcome"] == "pending"
    target = export_csv(root, tmp_path / "results.csv")
    with target.open(encoding="utf-8-sig", newline="") as stream:
        exported = list(csv.DictReader(stream))
    assert len(exported) == 10
    assert exported[0]["requests"] == "12"
    assert exported[0]["requests_with_token_usage"] == "11"
