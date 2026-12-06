"""覆盖独立实验窗口的结果行与 Run 详情。运行：uv run --frozen pytest -q tests/test_runtime_repair_window.py"""

from pathlib import Path
import sys

from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiments.runtime_repair.batch import create_batch, record_attempt
from experiments.runtime_repair.window import EvaluationWindow


def test_window_shows_latest_checkpoint_result(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    root = create_batch(tmp_path, "night", "00000000-0000-4000-8000-000000000001",
                        "00000000-0000-4000-8000-000000000002",
                        [{"id": "C01", "manifest_id": "00000000-0000-4000-8000-000000000003", "fault": "KeyError"}])
    record_attempt(root, "C01", "all", {"outcome": "verified", "repair_run_id": 7, "verify_run_id": 8,
                                         "metrics": {"requests": 3, "reported_tokens": 100,
                                                     "requests_with_token_usage": 2, "knowledge_queries": 1}})
    window = EvaluationWindow(tmp_path)
    assert window.table.rowCount() == 5
    assert window.table.item(0, 2).text() == "verified"
    assert window.table.item(0, 4).text() == "100 (2/3)"
    window.table.selectRow(0)
    assert "修复 Run" in window.detail.toPlainText()
    window.close()
    assert app is not None
