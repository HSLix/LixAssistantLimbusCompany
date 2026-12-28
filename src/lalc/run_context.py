"""正式 Component 与 Trusted Action 共用的 Run Context 接口。"""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING, Any, Callable

Region = dict[str, int] | tuple[float, float, float, float]
Predicate = str | Callable[[], object]

if TYPE_CHECKING:
    from .runtime import WorkflowExecutor


class RunState:
    """单次 Run 的共享配置；业务数据可修改，恢复计数仅由执行器维护。"""

    __slots__ = ("task_repetitions", "settings", "_recovery_count")
    task_repetitions: dict[str, int]
    settings: dict[str, Any]

    def __init__(self, task_repetitions: dict[str, int] | None = None,
                 settings: dict[str, Any] | None = None) -> None:
        from .runtime import InputValidationError, _strict_json
        repetitions = {} if task_repetitions is None else task_repetitions
        configuration = {} if settings is None else settings
        if (type(repetitions) is not dict or any(type(k) is not str or type(v) is not int or v < 0
                                               for k, v in repetitions.items())):
            raise InputValidationError("task_repetitions must map task IDs to non-negative integers")
        if (type(configuration) is not dict or any(type(k) is not str or type(v) is not dict
                                                 for k, v in configuration.items())):
            raise InputValidationError("settings must map page IDs to JSON objects")
        try:
            self.task_repetitions = _strict_json(repetitions)
            self.settings = _strict_json(configuration)
        except (TypeError, ValueError) as error:
            raise InputValidationError(str(error)) from error
        self._recovery_count = 0

    @property
    def recovery_count(self) -> int:
        return self._recovery_count

    def snapshot(self) -> dict[str, Any]:
        """返回独立的 JSON 快照，非法业务值保留诊断而不伪装为空状态。"""
        from .runtime import _strict_json
        return _strict_json({"task_repetitions": self.task_repetitions, "settings": self.settings,
                             "recovery_count": self.recovery_count})


class RunContext:
    """向正式 Component 暴露统一的 Component 与 Trusted Action 调用边界。"""

    __slots__ = ("_executor",)

    def __init__(self, executor: WorkflowExecutor) -> None:
        self._executor = executor

    def call(self, logical_name: str, **arguments: Any) -> Any:
        return self._executor.call(logical_name, arguments)

    def condition(self, logical_name: str, **arguments: Any) -> Any:
        """查询 Subworkflow 或 Step 的观察函数，由调用方解释结果。"""

        return self._executor.condition(logical_name, arguments)

    def action(self, logical_name: str, **arguments: Any) -> Any:
        return self._executor.trusted_action(logical_name, arguments)

    def capture(self, *, save: bool = False, auto_park_cursor: bool = True) -> dict[str, Any]:
        """默认只刷新内存，关键节点可显式保存。"""
        return self.action("observe.capture_screen", save=save, auto_park_cursor=auto_park_cursor)

    def match(self, asset: str, *, region: Region | None = None, threshold: float = 0.9,
              priority_tags: list[str] | None = None) -> dict[str, Any] | None:
        """当前帧最高分命中，未命中返回 None。比例区域采用左、上、右、下。"""
        hits = self.action("observe.match_asset", asset=asset, region=region, threshold=threshold,
                           priority_tags=priority_tags, best_only=True)
        return hits[0] if hits else None

    def match_all(self, asset: str, *, region: Region | None = None, threshold: float = 0.9,
                  priority_tags: list[str] | None = None, nms: bool = True,
                  nms_iou_threshold: float = 0.5) -> list[dict[str, Any]]:
        """需要计数、排序或检查歧义时返回全部匹配。"""
        return self.action("observe.match_asset", asset=asset, region=region, threshold=threshold,
                           priority_tags=priority_tags, nms=nms, nms_iou_threshold=nms_iou_threshold)

    def click(self, button: dict[str, Any] | tuple[int, int]) -> None:
        """点击命中中心或坐标，沿用输入权限检查和点击前留证。"""
        point = button["centerxy"] if isinstance(button, dict) else button
        self.action("control.click", centerxy=point)

    def color_ratio(self, color: str, *, region: Region | None = None, tolerance: int = 0) -> float:
        """当前区域内逐通道符合 #RRGGBB 及容差的像素比例。"""
        return self.action("observe.color_ratio", color=color, region=region, tolerance=tolerance)

    def wait_for_appear(self, condition: Predicate, *, timeout: float = 5, interval: float = 0.15,
                        settle: float = 0.5) -> bool:
        """等待素材或无参条件成立，成功后等待动画，超时返回 False。"""
        return self._wait_for(condition, True, timeout, interval, settle)

    def wait_for_disappear(self, condition: Predicate, *, timeout: float = 5, interval: float = 0.15,
                           settle: float = 0.5) -> bool:
        """等待素材或无参条件不成立，首次检查已消失也算成功。"""
        return self._wait_for(condition, False, timeout, interval, settle)

    def _wait_for(self, condition: Predicate, visible: bool, timeout: float, interval: float, settle: float) -> bool:
        """每轮只取一帧，检测耗时计入预算。稳定等待独立于检测超时。"""
        if not isinstance(condition, str) and not callable(condition):
            raise TypeError("Expected an asset name or callable")
        if (not all(type(v) in (int, float) and math.isfinite(v) for v in (timeout, interval, settle))
                or timeout < 0 or not 0 < interval <= 60 or not 0 <= settle <= 60):
            raise ValueError("Expected timeout >= 0, 0 < interval <= 60 and 0 <= settle <= 60")
        now = getattr(self._executor, "virtual_time", time.monotonic)
        deadline = now() + timeout
        while True:
            self.capture()
            result = self.match(condition) if isinstance(condition, str) else condition()
            if bool(result) == visible:
                if settle:
                    self.action("observe.wait", seconds=settle)
                return True
            remaining = deadline - now()
            if remaining <= 0:
                return False
            self.action("observe.wait", seconds=min(remaining, interval))
            if now() >= deadline:
                return False

    def _page_json_resources(self):
        """仅由已进入执行边界的页面资源动作使用。"""
        from .runtime import ExecutionFailure

        if self._executor._active_action != "page_resource" or self._executor._page_resources is None:
            raise ExecutionFailure("Page JSON resources are unavailable outside a registered page resource action.")
        return self._executor._page_resources

    @property
    def run_state(self) -> RunState:
        return self._executor.run_state

    def log(self, message: str, *, level: str = "info", screenshot: bool = False) -> None:
        """记录带级别的语义日志；可附上已有截图，不重新截图。"""
        self._executor.log(message, level=level, screenshot=screenshot)

    def capture_screen(self, *, save: bool = True, auto_park_cursor: bool = True) -> dict[str, Any]:
        """只供正在执行的 observe Trusted Action 刷新本次 Run 的截图。"""

        return self._executor.capture_screen(save, auto_park_cursor=auto_park_cursor)

    @property
    def game_language(self) -> str:
        return self._executor.game_language

    def ocr(self, *, region: Region | None = None, min_score: float = 0.0,
            det_options: dict[str, Any] | None = None) -> dict[str, Any]:
        """仅供 observe Action 识别当前内存截图，不隐式刷新。"""
        return self._executor.ocr(region=region, min_score=min_score, det_options=det_options)

    def match_asset(
        self, logical_name: str, *, priority_tags: list[str] | None = None, region: Region | None = None,
        threshold: float = 0.9, nms: bool = True, nms_iou_threshold: float = 0.5,
        _group: bool = False, best_only: bool = False,
    ) -> list[dict[str, Any]]:
        """仅供 observe Action 在现有内存截图中匹配语义 Asset。"""

        return self._executor.match_asset(logical_name, {
            "priority_tags": priority_tags, "region": region, "threshold": threshold, "nms": nms,
            "nms_iou_threshold": nms_iou_threshold, **({"_group": True} if _group else {}),
            **({"best_only": True} if best_only else {}),
        })

    def _color_ratio(self, color: str, region: Region | None, tolerance: int) -> float:
        return self._executor.color_ratio(color, region, tolerance)

    def _match_asset_group_in_regions(
        self, logical_name: str, *, regions: list[dict[str, int]], threshold: float,
        nms: bool, nms_iou_threshold: float,
    ) -> list[list[dict[str, Any]]]:
        """通过现有 observe 门禁在同一帧上匹配多个矩形。"""
        return self._executor.match_asset(logical_name, {
            "_group": True, "_regions": regions, "threshold": threshold,
            "nms": nms, "nms_iou_threshold": nms_iou_threshold,
        })

    def match_feature(self, logical_name: str, *, region: dict[str, int] | None = None,
                      nms: bool = True, nms_iou_threshold: float = 0.4,
                      grayscale: bool = True, scale: int = 3, clahe: bool = True,
                      nfeatures: int = 0, n_octave_layers: int = 3, contrast_threshold: float = 0.04,
                      edge_threshold: float = 10.0, sigma: float = 1.6, precise_upscale: bool = False,
                      pair_ratio: float = 0.75, ransac_threshold: float = 4 / 3, min_inliers: int = 6,
                      min_inlier_ratio: float = 0.4, min_scale: float = 0.5, max_scale: float = 2.0,
                      max_deformation: float = 2.0, min_coverage: float = 0.1) -> list[dict[str, Any]]:
        """仅供 observe Action 在已有帧中执行整组 SIFT 检测。"""
        return self._executor.match_feature(logical_name, {
            "region": region, "nms": nms, "nms_iou_threshold": nms_iou_threshold,
            "grayscale": grayscale, "scale": scale, "clahe": clahe,
            "nfeatures": nfeatures, "n_octave_layers": n_octave_layers, "contrast_threshold": contrast_threshold,
            "edge_threshold": edge_threshold, "sigma": sigma, "precise_upscale": precise_upscale,
            "pair_ratio": pair_ratio, "ransac_threshold": ransac_threshold, "min_inliers": min_inliers,
            "min_inlier_ratio": min_inlier_ratio, "min_scale": min_scale, "max_scale": max_scale,
            "max_deformation": max_deformation, "min_coverage": min_coverage,
        })

    def crop_asset(self, logical_name: str, *, region: dict[str, int], tags: list[str] | None = None) -> dict[str, Any]:
        """仅供 observe Action 请求现场截图裁剪；只新增文件，不改 Manifest。"""

        return self._executor.crop_asset(logical_name, region, tags)

    def stage_asset_crop(self, *, region: dict[str, int]) -> str:
        """仅供 observe Action 暂存当前帧的裁剪。"""
        return self._executor.stage_asset_crop(region)

    def finish_asset_crop(self, crop_id: str, logical_name: str | None, tags: list[str] | None,
                          initial_alias: str | None = None) -> dict[str, Any] | None:
        """仅供 observe Action 保存或释放暂存裁剪。"""
        return self._executor.finish_asset_crop(crop_id, logical_name, tags, initial_alias)

    def _asset_metadata(self, operation: str, *args: str) -> dict[str, Any]:
        return self._executor.asset_metadata(operation, *args)

    def control_input(self, operation: str, **arguments: Any) -> None:
        """供 control Action 进入输入会话；observe Action 仅可调用无输入的 wait。"""

        self._executor.control_input(operation, arguments)
