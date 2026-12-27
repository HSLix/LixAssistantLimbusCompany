"""应用共享的本地 OCR；固定模型、串行推理，不接收路径或网络图片。"""

from __future__ import annotations

import hashlib
import importlib.util
import logging
import math
import os
import sys
import threading
import unicodedata
from collections import deque
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any, Literal

from .application_settings import DEFAULT_OCR_BACKEND, load_application_settings

MODEL_HASHES = {
    "PP-OCRv6_det_small.onnx": "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
    "PP-OCRv6_rec_small.onnx": "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
}
_DET_OPTIONS = ("thresh", "box_thresh", "unclip_ratio", "use_dilation", "score_mode", "max_candidates")
# 单帧 OCR 的算子图很小：onnxruntime 默认按物理核开 intra 线程，多核机器上线程过度订阅只多耗 CPU。
MAX_INTRA_THREADS = 8
INTER_THREADS = 1
_CPU_SPEED_RATIO = 1.5


def normalize_match_text(
    text: str, *, form: Literal["NFKD", "NFKC"] = "NFKD", alnum_only: bool = True
) -> str:
    """生成匹配用文本；关闭过滤时保留归一化后的空白、标点和组合标记。"""
    if form not in ("NFKD", "NFKC"):
        raise ValueError("form must be NFKD or NFKC.")
    normalized = unicodedata.normalize(form, text).casefold()
    return "".join(char for char in normalized if char.isalnum()) if alnum_only else normalized


def recovery_ocr(ctx, global_ocr: dict | None = None, *, save: bool = True) -> dict:
    """优先用本轮整屏结果，未传入时才通过观察动作截图并识别。"""
    if global_ocr is not None:
        return global_ocr
    ctx.action("observe.capture_screen", save=save)
    return ctx.action("observe.ocr")


def ocr_items_in_region(result: dict, box: tuple[int, int, int, int]) -> list[dict]:
    """按 1280×720 基准框 (x, y, 宽, 高) 筛选整屏 OCR，保留原图坐标和顺序。"""
    width, height = result["region"]["width"], result["region"]["height"]
    x, y, w, h = box
    left, top = x * width // 1280, y * height // 720
    right = left + max(1, w * width // 1280)
    bottom = top + max(1, h * height // 720)
    return [
        item for item in result["items"]
        if left <= item["centerxy"][0] < right and top <= item["centerxy"][1] < bottom
    ]


def ocr_condition_args(result: dict[str, Any]) -> dict[str, list[str] | list[list[int]]]:
    """将已有 OCR 条目投影为 Condition 参数；保留顺序和原图坐标，不触发识别。"""
    texts: list[str] = []
    centers: list[list[int]] = []
    for item in result["items"]:
        center_x, center_y = item["centerxy"]
        texts.append(item["text"])
        centers.append([center_x, center_y])
    return {"ocr_texts": texts, "ocr_centers": centers}


def engine_threads(cpu_count: int | None = None) -> tuple[int, int]:
    """返回 (intra_op, inter_op) 线程上限；按核数取一半并封顶 8。

    实测（onnxruntime 1.31.1、rapidocr 3.10.0、PP-OCRv6 det/rec small、2560x1440 整屏与
    条带/局部裁剪、28 逻辑核）：默认 intra=-1 时单帧占约 24 线程、CPU 22–24 s、墙钟 0.94–1.02 s；
    intra=4 时 CPU 5.7–6.4 s、墙钟 0.99–1.18 s；intra=8 时 CPU 10–12 s、墙钟 0.80–1.07 s。
    三档识别文本逐条相同（按行排序后比较）。⇒ 限制线程后 CPU 至少降一半、墙钟不劣化，
    多核机器上同时跑 GUI 与其他识别时余量更大。
    """
    cores = os.cpu_count() if cpu_count is None else cpu_count
    cores = max(1, int(cores or 1))
    return max(1, min(MAX_INTRA_THREADS, cores // 2)), INTER_THREADS


def _check_det_options(options: dict[str, Any] | None) -> None:
    """仅放行有限范围内的检测后处理参数。"""
    if options is None:
        return
    if type(options) is not dict:
        raise ValueError("det_options must be a dictionary.")
    for name, value in options.items():
        match name:
            case "thresh" | "box_thresh":
                valid = type(value) in {int, float} and 0 <= value <= 1
            case "unclip_ratio":
                valid = type(value) in {int, float} and 0 < value <= 10
            case "use_dilation":
                valid = type(value) is bool
            case "score_mode":
                valid = type(value) is str and value in ("fast", "slow")
            case "max_candidates":
                valid = type(value) is int and 1 <= value <= 10000
            case _:
                raise ValueError(f"Unknown OCR det_options key: {name!r}.")
        if not valid:
            raise ValueError(f"Invalid OCR det_options.{name} value.")


def model_files() -> dict[str, Path]:
    """只接受固定 wheel 自带模型；识别字典内嵌在已验摘要的 rec 模型中。"""
    spec = importlib.util.find_spec("rapidocr")
    if spec is None or spec.origin is None:
        raise RuntimeError("OCR requires the automation dependencies (rapidocr and onnxruntime).")
    root = Path(spec.origin).parent / "models"
    paths = {}
    for name, expected in MODEL_HASHES.items():
        path = root / name
        with path.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != expected:
            raise ValueError(f"OCR model hash mismatch: {name}")
        paths[name] = path
    return paths


class OcrService:
    """按本机设置复用串行 OCR 实例；返回原图坐标和 JSON 数据。"""

    def __init__(self, data_root: Path | None = None, *, logger: logging.Logger | None = None) -> None:
        self._data_root = data_root
        self._logger = logger or logging.getLogger(__name__)
        self.automatic_backend = None if sys.platform == "win32" else "cpu"
        self._preference = DEFAULT_OCR_BACKEND
        self._using_directml = False
        self._directml_warning: str | None = None
        self._engine = None
        self._lock = threading.Lock()
        self._directml_times: deque[float] = deque(maxlen=10)

    @property
    def directml_warning(self) -> str | None:
        """供设置页读取已确认的回退原因，避免等待正在执行的推理。"""
        return self._directml_warning if self.automatic_backend == "cpu" else None

    def prepare_startup(self) -> None:
        """后台准备 GPU 会话；自动模式用含字样本比较两个后端。"""
        with self._lock:
            try:
                self._prepare_engine(gpu_only=True)
                if self._using_directml and self._preference == DEFAULT_OCR_BACKEND:
                    self._compare_startup()
            except Exception:
                if self.automatic_backend is None:
                    self.automatic_backend = "cpu"
                    self._directml_warning = "Could not check DirectML at startup; OCR is using CPU."
                self._logger.exception("Could not check DirectML at startup.")

    def _compare_startup(self) -> None:
        """分别预热一次，再比较三次完整 OCR 的中位数。"""
        import cv2
        import numpy as np

        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        cv2.putText(image, "OCR Performance Check 123", (95, 340), cv2.FONT_HERSHEY_SIMPLEX,
                    2, (255, 255, 255), 4, cv2.LINE_AA)

        def measure(engine):
            engine(image, use_cls=False, text_score=0.0)
            timings = []
            for _ in range(3):
                started = perf_counter()
                engine(image, use_cls=False, text_score=0.0)
                timings.append(perf_counter() - started)
            return median(timings)

        cpu_engine = self._load_engine()
        cpu_time = measure(cpu_engine)
        try:
            gpu_time = measure(self._engine)
        except Exception:
            self._logger.exception("DirectML OCR startup benchmark failed.")
            self._switch_to_cpu(cpu_engine, "DirectML OCR inference failed; OCR is using CPU.")
            return
        self._logger.info("OCR startup benchmark: DirectML %.3fs, CPU %.3fs.", gpu_time, cpu_time)
        if gpu_time > cpu_time * _CPU_SPEED_RATIO:
            self._switch_to_cpu(cpu_engine, "DirectML OCR was slower than CPU at startup; OCR is using CPU.")

    def _switch_to_cpu(self, engine, warning: str) -> None:
        """保留 CPU 实例与回退原因，不改用户设置。"""
        self._engine = engine
        self._using_directml = False
        self._directml_times.clear()
        self._directml_warning = warning
        self.automatic_backend = "cpu"

    def _prepare_engine(self, *, gpu_only: bool = False) -> None:
        """锁内读取最新偏好并缓存所需引擎；自动选择只保留在本进程。"""
        settings = load_application_settings(self._data_root) if self._data_root is not None else {}
        preference = settings.get("ocr_backend", DEFAULT_OCR_BACKEND)
        use_directml = (preference == "directml"
                        or (preference == DEFAULT_OCR_BACKEND and self.automatic_backend != "cpu"))
        if gpu_only and not use_directml:
            return
        if preference != self._preference:
            self._preference = preference
            self._directml_times.clear()
            if use_directml != self._using_directml:
                self._engine = None
                self._using_directml = False
        if self._engine is None:
            self._engine = self._load_engine(use_directml=use_directml)
            if use_directml:
                self.automatic_backend = "directml" if self._using_directml else "cpu"

    def _load_engine(self, *, use_directml: bool = False):
        """显式使用本地模型，禁用方向分类及 SDK 默认的识别分数过滤。"""
        paths = model_files()
        from rapidocr import EngineType, ModelType, OCRVersion, RapidOCR

        intra, inter = engine_threads()
        params = {
            "Global.use_cls": False,
            "Global.text_score": 0.0,
            "Global.log_level": "warning",
            # 线程上限：默认按物理核开线程，小算子图上只增加切换开销（见 engine_threads 实测）。
            "EngineConfig.onnxruntime.intra_op_num_threads": intra,
            "EngineConfig.onnxruntime.inter_op_num_threads": inter,
        }
        for stage, task in (("Det", "det"), ("Rec", "rec")):
            params.update({
                f"{stage}.engine_type": EngineType.ONNXRUNTIME,
                f"{stage}.model_type": ModelType.SMALL,
                f"{stage}.ocr_version": OCRVersion.PPOCRV6,
                f"{stage}.model_path": str(paths[f"PP-OCRv6_{task}_small.onnx"]),
            })
        engine = RapidOCR(params=params)
        if use_directml:
            self._directml_warning = None
            self._using_directml = self._try_directml(engine, paths, intra, inter)
        return engine

    def _try_directml(self, engine, paths: dict[str, Path], intra: int, inter: int) -> bool:
        """以两个实际 OCR 模型检查本机能否创建 GPU 推理会话。"""
        import onnxruntime as ort
        from omegaconf import flag_override

        provider = "DmlExecutionProvider"
        log_fallback = self._logger.error if self._preference == "directml" else self._logger.info
        if provider not in ort.get_available_providers():
            self._directml_warning = "DirectML is unavailable; OCR is using CPU."
            log_fallback(self._directml_warning)
            return False
        options = ort.SessionOptions()
        options.enable_mem_pattern = False
        options.enable_cpu_mem_arena = False
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        options.intra_op_num_threads = intra
        options.inter_op_num_threads = inter
        sessions = []
        try:
            for task in ("det", "rec"):
                session = ort.InferenceSession(str(paths[f"PP-OCRv6_{task}_small.onnx"]), sess_options=options,
                                               providers=[(provider, {"performance_preference": "high_performance",
                                                                     "device_filter": "gpu"}),
                                                          "CPUExecutionProvider"])
                if session.get_providers()[:1] != [provider]:
                    self._directml_warning = f"DirectML fell back on the OCR {task} model; OCR is using CPU."
                    log_fallback(self._directml_warning)
                    return False
                session.disable_fallback()
                sessions.append(session)
        except Exception as error:
            self._directml_warning = "DirectML OCR initialization failed; OCR is using CPU."
            log_fallback("DirectML OCR initialization failed; OCR is using CPU: %s", error)
            return False
        # RapidOCR 支持注入原生会话；配置对象默认禁止保存这类 Python 对象。
        for config, session in zip((engine.cfg.Det, engine.cfg.Rec), sessions, strict=True):
            with flag_override(config, "allow_objects", True):
                config.session = session
        self._logger.info("OCR is using DirectML.")
        return True

    def _infer(self, engine, image, det_options, checkpoint):
        """本次检测参数只作用于当前调用，推理失败后也恢复默认值。"""
        detector = None
        default_postprocess = None
        try:
            if det_options:
                detector = engine._load_det_model()
                default_postprocess = detector.postprocess_op
                settings = {key: engine.cfg.Det[key] for key in _DET_OPTIONS}
                detector.postprocess_op = type(default_postprocess)(**(settings | det_options))
            checkpoint()
            return engine(image.copy(), use_cls=False, text_score=0.0)
        finally:
            if detector is not None:
                detector.postprocess_op = default_postprocess

    def _check_directml_speed(self, crop, det_options, checkpoint, elapsed: float) -> None:
        """窗口均值过高时，才用同一裁剪实测 CPU；本帧仍返回 GPU 结果。"""
        self._directml_times.append(elapsed)
        if len(self._directml_times) < self._directml_times.maxlen:
            return
        average = sum(self._directml_times) / len(self._directml_times)
        if average <= 2.0 or elapsed <= 2.0:
            return
        checkpoint()
        try:
            cpu_engine = self._load_engine()
            started = perf_counter()
            self._infer(cpu_engine, crop, det_options, lambda: None)
            cpu_time = perf_counter() - started
        except Exception:
            self._logger.exception("Could not compare slow DirectML OCR with CPU.")
            return
        checkpoint()
        if elapsed > cpu_time * _CPU_SPEED_RATIO:
            self._switch_to_cpu(cpu_engine, "DirectML OCR slowed down during use; switching to CPU.")
            self._logger.warning("DirectML OCR switched to CPU: recent average %.3fs; same crop %.3fs vs CPU %.3fs.",
                                 average, elapsed, cpu_time)

    def recognize(self, image, *, region: dict[str, int] | None = None,
                  min_score: float = 0.0, det_options: dict[str, Any] | None = None,
                  checkpoint, include_backend: bool = False) -> dict[str, Any]:
        """识别 BGR 内存图；按需附带成功完成识别的后端供运行日志使用。"""
        import numpy as np
        from .recognition import checked_region

        if type(min_score) not in {int, float} or not math.isfinite(min_score) or not 0 <= min_score <= 1:
            raise ValueError("min_score must be finite and between 0 and 1.")
        _check_det_options(det_options)
        if image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3 or not image.size:
            raise ValueError("OCR requires a non-empty uint8 BGR image.")
        area = checked_region(region, image.shape[1], image.shape[0])
        x, y, width, height = (area[key] for key in ("x", "y", "width", "height"))
        items: list[dict[str, Any]] = []
        response: dict[str, Any] = {"region": area, "items": items}
        checkpoint()
        # SDK 会修改实例上的推理参数，同一实例不能并发使用。
        with self._lock:
            checkpoint()
            try:
                self._prepare_engine()
                crop = image[y:y + height, x:x + width]
                measure_directml = self._using_directml and self._preference == DEFAULT_OCR_BACKEND
                started = perf_counter() if measure_directml else 0.0
                try:
                    result = self._infer(self._engine, crop, det_options, checkpoint)
                except Exception as error:
                    if not self._using_directml:
                        raise
                    from rapidocr.inference_engine.onnxruntime.main import ONNXRuntimeError

                    if not isinstance(error, ONNXRuntimeError):
                        raise
                    checkpoint()
                    self._logger.error("DirectML OCR inference failed; retrying on CPU: %s", error)
                    self._switch_to_cpu(None, "DirectML OCR inference failed; OCR is using CPU.")
                    self._engine = self._load_engine()
                    result = self._infer(self._engine, crop, det_options, checkpoint)
                used_directml = self._using_directml
                if measure_directml and used_directml:
                    self._check_directml_speed(crop, det_options, checkpoint, perf_counter() - started)
                if include_backend:
                    response["ocr_backend"] = "directml" if used_directml else "cpu"
                    if not self._using_directml and self._preference != "cpu" and self._directml_warning:
                        response["ocr_warning"] = self._directml_warning
            finally:
                # 原生推理不能即时中断，返回或抛错前均先检查取消和所有权。
                checkpoint()
        if result.boxes is None and result.txts is None and result.scores is None:
            return response
        if any(value is None for value in (result.boxes, result.txts, result.scores)):
            raise ValueError("OCR returned incomplete recognition results.")
        for polygon, text, score in zip(result.boxes, result.txts, result.scores, strict=True):
            points = np.asarray(polygon, dtype=float)
            score = float(score)
            if (points.shape != (4, 2) or not np.isfinite(points).all()
                    or type(text) is not str or not math.isfinite(score) or not 0 <= score <= 1):
                raise ValueError("OCR returned invalid text, score or polygon.")
            if score < min_score:
                continue
            points = np.rint(points).astype(int)
            points[:, 0] = np.clip(points[:, 0], 0, width - 1) + x
            points[:, 1] = np.clip(points[:, 1], 0, height - 1) + y
            left, top = (int(value) for value in points.min(axis=0))
            right, bottom = (int(value) for value in points.max(axis=0))
            items.append({"text": text, "score": score,
                          "box": {"x": left, "y": top, "width": right - left + 1, "height": bottom - top + 1},
                          "polygon": points.tolist(), "centerxy": [(left + right) // 2, (top + bottom) // 2]})
        checkpoint()
        return response


ocr_service = OcrService()
