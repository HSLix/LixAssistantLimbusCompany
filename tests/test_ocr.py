"""覆盖共享 OCR 的坐标、校验、文本匹配、懒加载、串行复用、中断及正式 Action 日志，不加载真实模型。

项目根目录运行：QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/test_ocr.py
"""

import hashlib
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np
import pytest

from lalc import normalize_match_text, ocr, ocr_condition_args
from lalc.actions import application_actions
from lalc.application import ApplicationService
from lalc.focused import FocusedAutomationSession, WindowError
from lalc.manifest import ManifestManager
from lalc.ocr import OcrService, model_files
from lalc.run_logs import log_text, read_page, snapshot
from lalc.runtime import ExecutionFailure, RunGate, UserInterruption, WorkflowExecutor
from test_focused_observation import FakeWindowPlatform


def output():
    return SimpleNamespace(boxes=np.array([[[1, 2], [5, 2], [5, 4], [1, 4]],
                                            [[0, 0], [1, 0], [1, 1], [0, 1]]]),
                           txts=["战斗开始", "低分"], scores=[0.97, 0.2])


def test_ocr_condition_args_preserves_text_order_and_independent_coordinates():
    result = {"observation": 3, "items": [
        {"text": " 继续 ", "centerxy": [13, 11], "score": 0.9},
        {"text": "继续", "centerxy": [20, 30]},
        {"text": " 继续 ", "centerxy": [45, 60]},
    ]}

    arguments = ocr_condition_args(result)

    assert arguments == {"ocr_texts": [" 继续 ", "继续", " 继续 "],
                         "ocr_centers": [[13, 11], [20, 30], [45, 60]]}
    arguments["ocr_centers"][0][0] = 99
    assert result["items"][0]["centerxy"] == [13, 11]
    assert ocr_condition_args({"items": []}) == {"ocr_texts": [], "ocr_centers": []}


def test_normalize_match_text_defaults_to_accent_insensitive_alphanumeric_matching():
    assert normalize_match_text("Ｒｙōｓｈū ！租借 ９") == "ryoshu租借9"
    assert normalize_match_text(" ！ ") == ""
    assert normalize_match_text("Ｒｙōｓｈū ！租借 ９", form="NFKC") == "ryōshū租借9"


def test_normalize_match_text_can_keep_non_alphanumeric_characters():
    assert normalize_match_text(" ō／９！ ", alnum_only=False) == " o\u0304/9! "
    assert normalize_match_text(" ō／９！ ", form="NFKC", alnum_only=False) == " ō/9! "
    with pytest.raises(ValueError, match="NFKD or NFKC"):
        normalize_match_text("text", form="NFC")


def test_roi_coordinates_and_no_text_rewriting():
    service = OcrService()
    seen = []
    service._engine = lambda image, **kwargs: seen.append((image.copy(), kwargs)) or output()
    image = np.zeros((20, 30, 3), dtype=np.uint8)
    area = {"x": 10, "y": 8, "width": 10, "height": 6}
    result = service.recognize(image, region=area, min_score=0.9, checkpoint=lambda: None)
    assert result == {"region": area, "items": [{"text": "战斗开始", "score": 0.97,
        "box": {"x": 11, "y": 10, "width": 5, "height": 3},
        "polygon": [[11, 10], [15, 10], [15, 12], [11, 12]], "centerxy": [13, 11]}]}
    assert seen[0][0].shape == (6, 10, 3)
    assert seen[0][1] == {"use_cls": False, "text_score": 0.0}
    assert np.array_equal(image, np.zeros_like(image))
    assert len(service.recognize(image, checkpoint=lambda: None)["items"]) == 2
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("score", [-1, 1.1, float("nan"), float("inf"), True, "0.5"])
def test_bad_threshold_never_loads_model(score):
    service = OcrService()
    with pytest.raises(ValueError, match="min_score"):
        service.recognize(np.zeros((4, 4, 3), dtype=np.uint8), min_score=score, checkpoint=lambda: None)
    assert service._engine is None


@pytest.mark.parametrize("options, key", [
    ({"thresh": float("nan")}, "thresh"),
    ({"box_thresh": 1.1}, "box_thresh"),
    ({"unclip_ratio": 0}, "unclip_ratio"),
    ({"use_dilation": 1}, "use_dilation"),
    ({"score_mode": "unknown"}, "score_mode"),
    ({"max_candidates": True}, "max_candidates"),
    ({"model_path": "other.onnx"}, "model_path"),
])
def test_bad_detection_options_never_load_model(options, key):
    service = OcrService()
    with pytest.raises(ValueError, match=key):
        service.recognize(np.zeros((4, 4, 3), dtype=np.uint8), det_options=options, checkpoint=lambda: None)
    assert service._engine is None


def test_detection_options_are_scoped_to_one_call_even_on_error():
    class Postprocess:
        def __init__(self, **settings):
            self.settings = settings

    defaults = {"thresh": 0.3, "box_thresh": 0.5, "unclip_ratio": 1.6,
                "use_dilation": True, "score_mode": "fast", "max_candidates": 1000}
    original = Postprocess(**defaults)
    detector = SimpleNamespace(postprocess_op=original)
    overrides = {"thresh": 0.4, "unclip_ratio": 1.2, "use_dilation": False}

    class Engine:
        cfg = SimpleNamespace(Det=defaults)

        def _load_det_model(self):
            return detector

        def __call__(self, *args, **kwargs):
            if detector.postprocess_op is not original:
                assert detector.postprocess_op.settings == defaults | overrides
                raise OSError("inference failed")
            return output()

    service = OcrService()
    service._engine = Engine()
    image = np.zeros((8, 8, 3), dtype=np.uint8)
    with pytest.raises(OSError, match="inference failed"):
        service.recognize(image, det_options=overrides, checkpoint=lambda: None)
    assert detector.postprocess_op is original
    assert len(service.recognize(image, checkpoint=lambda: None)["items"]) == 2


def test_region_validation_empty_output_and_malformed_output():
    service = OcrService()
    image = np.zeros((8, 8, 3), dtype=np.uint8)
    with pytest.raises(ValueError, match="inside"):
        service.recognize(image, region={"x": 7, "y": 0, "width": 2, "height": 1}, checkpoint=lambda: None)
    service._engine = lambda *args, **kwargs: SimpleNamespace(boxes=None, txts=None, scores=None)
    assert service.recognize(image, checkpoint=lambda: None)["items"] == []
    service._engine = lambda *args, **kwargs: SimpleNamespace(boxes=[], txts=["missing"], scores=[])
    with pytest.raises(ValueError):
        service.recognize(image, checkpoint=lambda: None)


def test_engine_is_lazy_reused_and_serialized(monkeypatch):
    service = OcrService()
    loads = []
    busy = threading.Lock()
    def engine(*args, **kwargs):
        assert busy.acquire(blocking=False)
        try:
            return output()
        finally:
            busy.release()
    monkeypatch.setattr(service, "_load_engine", lambda **_: loads.append(1) or engine)
    assert not loads
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: service.recognize(np.zeros((8, 8, 3), dtype=np.uint8),
                                                           checkpoint=lambda: None), range(4)))
    assert len(loads) == 1 and len(results) == 4


@pytest.mark.parametrize("engine_fails", [False, True])
def test_takeover_during_inference_discards_success_or_error(engine_fails):
    service = OcrService()
    cancelled = False
    def checkpoint():
        if cancelled:
            raise UserInterruption("physical input", reason="takeover")
    def engine(*args, **kwargs):
        nonlocal cancelled
        cancelled = True
        if engine_fails:
            raise OSError("inference failed")
        return output()
    service._engine = engine
    with pytest.raises(UserInterruption) as caught:
        service.recognize(np.zeros((8, 8, 3), dtype=np.uint8), checkpoint=checkpoint)
    assert caught.value.reason == "takeover"


def test_missing_or_tampered_model_is_rejected_before_sdk_load(tmp_path, monkeypatch):
    import lalc.ocr as ocr
    models = tmp_path / "models"
    models.mkdir()
    monkeypatch.setattr(ocr.importlib.util, "find_spec", lambda _: SimpleNamespace(origin=str(tmp_path / "__init__.py")))
    monkeypatch.setattr(ocr, "MODEL_HASHES", {"det.onnx": hashlib.sha256(b"model").hexdigest()})
    with pytest.raises(FileNotFoundError):
        model_files()
    (models / "det.onnx").write_bytes(b"changed")
    with pytest.raises(ValueError, match="hash mismatch"):
        model_files()
    (models / "det.onnx").write_bytes(b"model")
    assert model_files() == {"det.onnx": models / "det.onnx"}


def test_application_requires_existing_valid_capture_and_checks_after_inference(tmp_path):
    service = ApplicationService(tmp_path, window_platform=FakeWindowPlatform())
    with pytest.raises(WindowError, match="capture explicitly"):
        service._ocr()
    session = FocusedAutomationSession(service.window_platform, lambda *args: None)
    service._focused_session = session
    session.capture()
    def recognize(*args, **kwargs):
        service.window_platform.foreground = False
        return {"region": {}, "items": []}
    service.ocr_service = SimpleNamespace(recognize=recognize)
    with pytest.raises(WindowError, match="foreground"):
        service._ocr()
    assert session.image is None and service.window_platform.captures == 1


@pytest.mark.parametrize(("backend", "label", "warning"), [
    ("directml", "GPU (DirectML)", None),
    ("cpu", "CPU", None),
    ("cpu", "CPU", "DirectML is unavailable; OCR is using CPU."),
])
def test_real_action_dispatch_validation_and_trace(tmp_path, backend, label, warning):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "step.py").write_text('''"""测试截图后 OCR 的正式调用。"""
from lalc import step
@step
def execute(ctx) -> list[str]:
    ctx.action("observe.capture_screen")
    result = ctx.action("observe.ocr", min_score=0.9, det_options={"unclip_ratio": 1.2})
    assert ctx.action("observe.ocr", min_score=0.9, det_options={"unclip_ratio": 1.2}) == result
    return [item["text"] for item in result["items"]]
''', encoding="utf-8")
    manifest_path = candidate / "manifest.json"
    manifest_path.write_text(json.dumps({"schema_version": 2, "components": {
        "steps.ocr": {"source_path": "step.py"}}, "recovery_rules": {}}), encoding="utf-8")
    from runtime_support import add_plan
    add_plan(manifest_path)
    manager = ManifestManager(tmp_path, actions=application_actions())
    published = manager.publish(manifest_path)
    assert published.ok, published.errors
    manager.set_default(published.loaded.manifest_id)
    service = ApplicationService(tmp_path, manifest_manager=manager, window_platform=FakeWindowPlatform())
    recognized = {"region": {"x": 0, "y": 0, "width": 2, "height": 2}, "items": [
        {"text": "战斗开始", "score": 0.97, "box": {"x": 0, "y": 0, "width": 2, "height": 2},
         "polygon": [[0, 0], [1, 0], [1, 1], [0, 1]], "centerxy": [0, 0]}]}
    def recognize(image, *, region, min_score, det_options, checkpoint, include_backend):
        assert region is None and min_score == 0.9 and det_options == {"unclip_ratio": 1.2}
        assert include_backend
        result = {**recognized, "ocr_backend": backend}
        if warning:
            result["ocr_warning"] = warning
        return result

    service.ocr_service = SimpleNamespace(recognize=recognize)
    run = service.start("steps.ocr", {})
    state = service.wait_for(lambda state: state["phase"] == "finished")
    assert state["result"]["status"] == "success", state["result"]
    events = [json.loads(line) for line in (tmp_path / "traces" / f"{run}.jsonl").read_text(encoding="utf-8").splitlines()]
    event = next(event for event in events if event["event"] == "trusted_action_returned"
                 and event["logical_name"] == "observe.ocr")
    assert event["inputs"] == {"region": None, "min_score": 0.9, "det_options": {"unclip_ratio": 1.2}}
    assert event["return_value"] == {"observation": 1, **recognized}
    assert event["level"] == "debug" and event["ocr_backend"] == backend
    assert log_text(event).splitlines().count(f"OCR backend: {label}") == 1
    assert "OCR backend:" not in log_text({key: value for key, value in event.items() if key != "ocr_backend"})
    assert "OCR backend:" not in log_text({**event, "event": "trusted_action_failed"})
    assert event["duration_ms"] >= 0 and service.window_platform.captures == 1
    expected_warnings = [warning] if warning else []
    assert [record["message"] for record in service.ui_snapshot(run)["log_records"]
            if record.get("level") == "warning"] == expected_warnings
    rows = read_page(tmp_path, run, snapshot(tmp_path, run), levels=("warning",))["rows"]
    assert [record["text"] for record in rows] == expected_warnings
    executor = WorkflowExecutor(published.loaded, RunGate(), lambda *args: None, ocr=service._ocr)
    with pytest.raises(ExecutionFailure, match="observe Trusted Action"):
        executor.context.ocr()


def test_engine_thread_cap_scales_with_cores():
    """线程上限按核数取一半并封顶 8；结果与机器核数无关地可预测。"""
    assert ocr.engine_threads(28) == (8, 1)
    assert ocr.engine_threads(16) == (8, 1)
    assert ocr.engine_threads(8) == (4, 1)
    assert ocr.engine_threads(4) == (2, 1)
    assert ocr.engine_threads(2) == (1, 1)
    assert ocr.engine_threads(1) == (1, 1)
    assert ocr.engine_threads(0) == (1, 1)
    assert ocr.engine_threads(None) == ocr.engine_threads(os.cpu_count())


def test_engine_params_limit_onnxruntime_threads(monkeypatch, tmp_path):
    """加载引擎时把线程上限写进 RapidOCR 参数；不加载真实模型。"""
    det = tmp_path / "PP-OCRv6_det_small.onnx"
    rec = tmp_path / "PP-OCRv6_rec_small.onnx"
    det.write_bytes(b"det")
    rec.write_bytes(b"rec")
    monkeypatch.setattr(ocr, "model_files", lambda: {"PP-OCRv6_det_small.onnx": det,
                                                     "PP-OCRv6_rec_small.onnx": rec})
    monkeypatch.setattr(ocr, "engine_threads", lambda cpu_count=None: (4, 1))
    seen = {}

    class FakeRapidOCR:
        def __init__(self, params):
            seen.update(params)

    fake = SimpleNamespace(EngineType=SimpleNamespace(ONNXRUNTIME="ort"),
                           ModelType=SimpleNamespace(SMALL="small"),
                           OCRVersion=SimpleNamespace(PPOCRV6="v6"),
                           RapidOCR=FakeRapidOCR)
    monkeypatch.setitem(sys.modules, "rapidocr", fake)
    ocr.OcrService()._load_engine()
    assert seen["EngineConfig.onnxruntime.intra_op_num_threads"] == 4
    assert seen["EngineConfig.onnxruntime.inter_op_num_threads"] == 1
    assert seen["Det.model_path"] == str(det) and seen["Rec.model_path"] == str(rec)


@pytest.mark.parametrize("rec_provider", ["DmlExecutionProvider", "CPUExecutionProvider"])
def test_directml_probes_both_models_before_using_gpu(monkeypatch, tmp_path, rec_provider, caplog):
    import onnxruntime as ort
    from omegaconf import OmegaConf

    paths = {f"PP-OCRv6_{task}_small.onnx": tmp_path / task for task in ("det", "rec")}
    engine = SimpleNamespace(cfg=OmegaConf.create({"Det": {}, "Rec": {}}))
    sessions = []

    class Session:
        def __init__(self, model, *, sess_options, providers):
            assert not sess_options.enable_mem_pattern
            assert providers == [
                ("DmlExecutionProvider", {"performance_preference": "high_performance", "device_filter": "gpu"}),
                "CPUExecutionProvider",
            ]
            self.provider = rec_provider if model == str(tmp_path / "rec") else "DmlExecutionProvider"
            self.fallback = True
            sessions.append(self)

        def get_providers(self):
            return [self.provider]

        def disable_fallback(self):
            self.fallback = False

    monkeypatch.setattr(ort, "get_available_providers", lambda: ["CPUExecutionProvider"])
    monkeypatch.setattr(ort, "InferenceSession", Session)
    service = OcrService()
    assert not service._try_directml(engine, paths, 2, 1)
    assert not sessions
    assert not [record for record in caplog.records if record.levelno >= 30]
    service._preference = "directml"
    assert not service._try_directml(engine, paths, 2, 1)
    assert caplog.records[-1].levelname == "ERROR"

    monkeypatch.setattr(ort, "get_available_providers", lambda: ["DmlExecutionProvider", "CPUExecutionProvider"])
    enabled = service._try_directml(engine, paths, 2, 1)
    assert len(sessions) == 2
    if rec_provider == "DmlExecutionProvider":
        assert enabled and engine.cfg.Det.session is sessions[0] and engine.cfg.Rec.session is sessions[1]
        assert not any(session.fallback for session in sessions)
    else:
        assert not enabled and "session" not in engine.cfg.Det and "session" not in engine.cfg.Rec
        assert caplog.records[-1].levelname == "ERROR"


def test_gpu_error_retries_frame_on_cpu_until_setting_changes(monkeypatch, tmp_path, caplog):
    from rapidocr.inference_engine.onnxruntime.main import ONNXRuntimeError

    from lalc.application_settings import save_application_setting

    service = OcrService(tmp_path)
    service.automatic_backend = None
    loads = []
    frames = []

    def load(*, use_directml=False):
        backend = "directml" if use_directml else "cpu"
        loads.append(backend)
        service._using_directml = backend == "directml"

        def infer(image, **_):
            frames.append(image.tolist())
            if backend == "directml":
                raise ONNXRuntimeError("device unavailable")
            return output()

        return infer

    monkeypatch.setattr(service, "_load_engine", load)
    image = np.zeros((8, 8, 3), dtype=np.uint8)
    result = service.recognize(image, checkpoint=lambda: None, include_backend=True)
    assert result["ocr_backend"] == "cpu"
    assert result["ocr_warning"] == "DirectML OCR inference failed; OCR is using CPU."
    assert loads == ["directml", "cpu"] and frames == [image.tolist()] * 2
    assert service.automatic_backend == "cpu"
    assert caplog.records[-1].levelname == "ERROR"
    service.recognize(image, checkpoint=lambda: None)
    assert loads == ["directml", "cpu"]
    save_application_setting(tmp_path, "ocr_backend", "cpu")
    assert "ocr_warning" not in service.recognize(image, checkpoint=lambda: None, include_backend=True)
    assert loads == ["directml", "cpu"]
    save_application_setting(tmp_path, "ocr_backend", "directml")
    service.recognize(image, checkpoint=lambda: None)
    assert loads == ["directml", "cpu", "directml", "cpu"]


@pytest.mark.parametrize(("gpu_time", "backend"), [(0.5, "directml"), (1.5, "directml"), (1.6, "cpu"), (None, "cpu")])
def test_startup_resolves_default_and_reuses_prepared_engine(monkeypatch, tmp_path, gpu_time, backend):
    import onnxruntime as ort

    from lalc.application_settings import load_application_settings

    service = OcrService(tmp_path)
    service.automatic_backend = None
    loads = []
    clock = 0.0
    monkeypatch.setattr(ocr, "perf_counter", lambda: clock)
    monkeypatch.setattr(ort, "get_available_providers", lambda: ["CPUExecutionProvider"])

    def load(*, use_directml=False):
        loads.append(use_directml)
        if use_directml:
            service._using_directml = gpu_time is not None or service._try_directml(None, {}, 2, 1)

        def infer(image, **_):
            nonlocal clock
            if image.shape == (720, 1280, 3):
                assert image.any()
            clock += gpu_time if use_directml and gpu_time is not None else 1.0
            return output()

        return infer

    monkeypatch.setattr(service, "_load_engine", load)
    service.prepare_startup()
    assert service.automatic_backend == backend
    assert load_application_settings(tmp_path) == {}
    result = service.recognize(np.zeros((8, 8, 3), dtype=np.uint8), checkpoint=lambda: None, include_backend=True)
    assert len(result["items"]) == 2
    assert result["ocr_backend"] == backend
    if gpu_time is None:
        assert result["ocr_warning"] == "DirectML is unavailable; OCR is using CPU."
    elif backend == "cpu":
        assert result["ocr_warning"] == "DirectML OCR was slower than CPU at startup; OCR is using CPU."
    else:
        assert "ocr_warning" not in result
    assert loads == ([True] if gpu_time is None else [True, False])


@pytest.mark.parametrize(("preference", "last_gpu_time", "cpu_time", "falls_back"), [
    ("system", 2.0, 0.1, False),
    ("system", 60.0, 50.0, False),
    ("system", 60.0, 0.1, True),
    ("directml", 60.0, 0.1, False),
])
def test_runtime_compares_only_slow_automatic_directml(monkeypatch, tmp_path, caplog,
                                                      preference, last_gpu_time, cpu_time, falls_back):
    from lalc.application_settings import save_application_setting

    save_application_setting(tmp_path, "ocr_backend", preference)
    service = OcrService(tmp_path)
    service.automatic_backend = None
    loads = []
    clock = 0.0
    gpu_time = 0.125
    monkeypatch.setattr(ocr, "perf_counter", lambda: clock)

    def load(*, use_directml=False):
        loads.append(use_directml)
        if use_directml:
            service._using_directml = True

        def infer(image, **_):
            nonlocal clock
            assert image.shape == (4, 5, 3)
            clock += gpu_time if use_directml else cpu_time
            return output()

        return infer

    monkeypatch.setattr(service, "_load_engine", load)
    image = np.zeros((8, 8, 3), dtype=np.uint8)
    for _ in range(9):
        service.recognize(image, region={"x": 1, "y": 1, "width": 5, "height": 4}, checkpoint=lambda: None)
    assert loads == [True]
    gpu_time = last_gpu_time
    result = service.recognize(image, region={"x": 1, "y": 1, "width": 5, "height": 4},
                               checkpoint=lambda: None, include_backend=True)
    assert result["ocr_backend"] == "directml"
    assert loads == ([True, False] if preference == "system" and last_gpu_time > 2 else [True])
    gpu_time = 0.125
    result = service.recognize(image, region={"x": 1, "y": 1, "width": 5, "height": 4},
                               checkpoint=lambda: None, include_backend=True)
    assert result["ocr_backend"] == ("cpu" if falls_back else "directml")
    assert ("ocr_warning" in result) == falls_back
    assert ("recent average" in caplog.text) == falls_back


def test_startup_skips_gpu_when_cpu_is_saved(monkeypatch, tmp_path):
    from lalc.application_settings import save_application_setting

    save_application_setting(tmp_path, "ocr_backend", "cpu")
    service = OcrService(tmp_path)
    service.automatic_backend = None
    monkeypatch.setattr(service, "_load_engine", lambda **_: pytest.fail("启动时不得加载 CPU 配置的模型"))
    service.prepare_startup()
    assert service.automatic_backend is None
