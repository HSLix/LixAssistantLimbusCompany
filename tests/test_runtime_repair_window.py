"""覆盖独立实验窗口的结果行与 Run 详情。运行：uv run --frozen pytest -q tests/test_runtime_repair_window.py"""

from pathlib import Path
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiments.runtime_repair.batch import create_batch, record_attempt
from experiments.runtime_repair.batch import load_plan
from experiments.runtime_repair.window import EvaluationWindow, _NewBatchDialog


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


def test_new_batch_selects_published_manifests_without_changing_default(tmp_path: Path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    ids = [f"00000000-0000-4000-8000-{number:012d}" for number in range(1, 5)]
    versions = [{"manifest_id": identity, "AdditionalMessage": summary}
                for identity, summary in zip(ids, ("正常基线", "评测案例 C01", "评测案例 C02", "专用恢复"))]
    monkeypatch.setattr("experiments.runtime_repair.window.ManifestManager.list_manifests", lambda self: versions)
    window = EvaluationWindow(tmp_path)

    def fill_dialog():
        dialog = app.activeModalWidget()
        assert isinstance(dialog, _NewBatchDialog)
        dialog.name.setText("night")
        dialog.recovery.setCurrentIndex(3)
        for index in (1, 2):
            dialog.cases.item(index).setCheckState(Qt.CheckState.Checked)
        dialog._accept()

    QTimer.singleShot(0, fill_dialog)
    window._new_batch()
    plan = load_plan(window.root)
    assert plan["baseline_manifest_id"] == ids[0]
    assert plan["recovery_manifest_id"] == ids[3]
    assert [case["id"] for case in plan["cases"]] == ["C01", "C02"]
    assert not (tmp_path / "manifests" / "default.json").exists()
    assert window.table.rowCount() == 10
    window.close()


def test_long_manifest_summary_stays_inside_dialog(tmp_path: Path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    summary = "评测案例 C01 " + "很长的发布摘要" * 100
    identity = "00000000-0000-4000-8000-000000000001"
    monkeypatch.setattr("experiments.runtime_repair.window.ManifestManager.list_manifests",
                        lambda self: [{"manifest_id": identity, "AdditionalMessage": summary}])
    dialog = _NewBatchDialog(tmp_path)
    dialog.show()
    app.processEvents()
    assert dialog.width() <= 760
    assert "…" in dialog.baseline.currentText()
    dialog.baseline.showPopup()
    app.processEvents()
    assert dialog.baseline.view().window().width() == dialog.baseline.width()
    dialog.baseline.hidePopup()
    assert dialog.baseline.toolTip() == f"{summary} · {identity}"
    assert dialog.cases.item(0).toolTip() == f"{summary} · {identity}"
    dialog.cases.setCurrentRow(0)
    assert summary in dialog.manifest_details.toPlainText()
    dialog.close()
