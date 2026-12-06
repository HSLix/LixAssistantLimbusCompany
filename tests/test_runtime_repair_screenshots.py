"""覆盖 Run 截图的序号去重和缩略图浏览。运行：uv run --frozen pytest -q tests/test_runtime_repair_screenshots.py"""

import json
from pathlib import Path
import sys

from PIL import Image
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiments.runtime_repair.screenshots import screenshot_sequence
from experiments.runtime_repair.screenshot_view import ScreenshotDialog


def test_screenshot_sequence_deduplicates_reused_evidence(tmp_path: Path):
    traces = tmp_path / "traces"
    evidence = tmp_path / "evidence" / "7"
    traces.mkdir()
    evidence.mkdir(parents=True)
    Image.new("RGB", (80, 45), "blue").save(evidence / "1.avif")
    Image.new("RGB", (80, 45), "blue").save(evidence / "2.png")
    records = [
        {"event": "run_started", "run_id": 7, "sequence": 1},
        {"event": "component_started", "logical_name": "step.enter_mirror", "call_id": 4, "sequence": 1},
        {"event": "trusted_action_returned", "logical_name": "observe.capture_screen", "sequence": 2,
         "parent_call_id": 4, "return_value": {"evidence_id": "7/1"}},
        {"event": "trusted_action_returned", "logical_name": "observe.ocr", "sequence": 3,
         "debug_image": {"evidence_id": "7/1"}},
        {"event": "trusted_action_returned", "logical_name": "observe.capture_screen", "sequence": 4,
         "return_value": {"evidence_id": "7/2"}},
    ]
    (traces / "7.jsonl").write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
    sequence = screenshot_sequence(tmp_path, 7)
    assert [item["sequence"] for item in sequence] == [2, 4]
    assert [item["evidence_id"] for item in sequence] == ["7/1", "7/2"]
    assert sequence[0]["step"] == "step.enter_mirror"
    app = QApplication.instance() or QApplication([])
    dialog = ScreenshotDialog(tmp_path, [("修复 Run 7", 7)])
    assert dialog.list.count() == 2
    dialog.list.setCurrentRow(1)
    assert "事件 #4" in dialog.caption.text()
    dialog.close()
    assert app is not None
