from __future__ import annotations

import json
import logging
import sys
import threading
import time
import uuid
from collections import deque
from copy import deepcopy
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from .process_lock import ProcessLock
from .application_settings import load_application_settings
from .focused import FocusedAutomationSession, MissingTargetWindow, WindowsWindowPlatform, WindowError, window_diagnostics
from .assets import AssetLibrary, game_language as checked_game_language
from .run_logs import ACTION_ENDS, COMPONENT_TIMING_SUMMARY, LIVE_LOG_LIMIT, component_timing_text, is_live_log
from .control import InputSession
from .ocr import OcrService
from .ledger import LedgerWriteError, WorkflowRunLedger, application_event_totals, workflow_health
from .manifest import LoadedManifest, ManifestManager, ValidationError
from .page_resources import PageJsonResources
from .runtime import (
    InputValidationError,
    EnvironmentFailure,
    GameProcessExited,
    GameWindowUnavailable,
    RunGate,
    UserInterruption,
    TraceWriteError,
    WorkingManifestWriteError,
    WorkflowExecutor,
    atomic_write_json,
    _exception_fields,
    sha256_bytes,
)
from .run_context import RunState


class StartError(RuntimeError):
    """运行建立前的结构化同步拒绝。"""

    def __init__(self, code: str, message: str, *, errors: tuple[ValidationError, ...] = ()) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.errors = [error.as_dict() for error in errors]
        self.__cause__ = next((error.cause for error in errors if error.cause is not None), None)


# 完整记录已写入磁盘；内存只保留近期。
TRACE_MEMORY_LIMIT = 2000


class ApplicationService:
    """GUI 与自动化测试共享的异步正式运行入口。"""

    def __init__(
        self,
        data_root: Path,
        *,
        manifest_manager: ManifestManager | None = None,
        on_change: Callable[[], None] | None = None,
        logger: logging.Logger | None = None,
        recovery_choice: Callable[[str, str, tuple[str, ...]], str | None] | None = None,
        window_platform: Any | None = None,
        game_language: str = "en",
        _batch_game_lock: ProcessLock | None = None,
    ) -> None:
        self.data_root = Path(data_root)
        self.page_resources = PageJsonResources(self.data_root / "page-resources")
        self.manifest_manager = manifest_manager or ManifestManager(self.data_root)
        self.on_change = on_change
        self._live_logs: deque[dict[str, Any]] = deque(maxlen=LIVE_LOG_LIMIT)
        self._live_logs_trimmed = False
        self._sequence = 0
        self._mcp_logs: deque[dict[str, Any]] = deque(maxlen=5)
        self.logger = logger or logging.getLogger(__name__)
        self.recovery_choice = recovery_choice
        self.window_platform = window_platform
        self.game_language = checked_game_language(game_language)
        self.asset_library = AssetLibrary(self.data_root)
        self.ocr_service = OcrService(self.data_root, logger=self.logger)
        self._focused_session: FocusedAutomationSession | None = None
        self._capture_evidence: dict[str, Any] | None = None
        self._staged_crops: dict[str, tuple[bytes, tuple[int, int], dict[str, int], int]] = {}
        self._input_session: InputSession | None = None
        self._fatal = False
        self._condition = threading.Condition()
        self._thread: threading.Thread | None = None
        self._run_window = None
        self._activity: str | None = None
        self._activity_lock: ProcessLock | None = None
        self._run_lock: ProcessLock | None = None
        self._batch_game_lock = _batch_game_lock
        self._gate: RunGate | None = None
        self._active_executor: WorkflowExecutor | None = None
        self._trace_path: Path | None = None
        self.save_run_logs = True
        self._ledger: WorkflowRunLedger | None = None
        self.agent_secrets: dict[str, str] = {}
        self.on_runtime_feedback = None
        self._runtime_chat = None
        self._runtime_session_key = None
        self._run_idle_seconds: int | None = None
        self._ocr_warnings: set[str] = set()
        self._state: dict[str, Any] = {
            "phase": "idle",
            "paused": False,
            "pause_info": None,
            "resume_pending": False,
            "default_manifest_id": self.manifest_manager.default_manifest_id(),
            "base_manifest_id": None,
            "working_manifest_id": None,
            "attempted_manifest_ids": [],
            "run_id": None,
            "entry": None,
            "result": None,
            "trace": deque(maxlen=TRACE_MEMORY_LIMIT),
        }

    @property
    def remote_mcp(self):
        """按需建立远程开发宿主，创建本身不监听网络或授予控制权。"""
        if not hasattr(self, "_remote_mcp"):
            from .remote_mcp import RemoteWorkbench
            self._remote_mcp = RemoteWorkbench(self)
        return self._remote_mcp

    @property
    def pi_process(self):
        """按需持有 pi，独立于窗口与每轮事件循环。"""
        if not hasattr(self, "_pi_process"):
            from .pi_process import PiProcess
            self._pi_process = PiProcess()
        return self._pi_process

    @property
    def state(self) -> dict[str, Any]:
        """返回不会与服务内部共享可变对象的公共状态快照。"""

        with self._condition:
            self._state["default_manifest_id"] = self.manifest_manager.default_manifest_id()
            self._state["activity"] = self._activity
            self._state["remote_control"] = bool(getattr(self, "_remote_mcp", None) and self._remote_mcp.owner)
            return self._state_copy_locked()

    def _state_copy_locked(self) -> dict[str, Any]:
        """内部使用有界队列，对外仍返回可直接序列化的列表。"""
        return deepcopy({**self._state, "trace": list(self._state["trace"])})

    @property
    def status(self) -> dict[str, Any]:
        """读取控制与界面状态，不复制累积的执行 Trace。"""
        with self._condition:
            self._state["default_manifest_id"] = self.manifest_manager.default_manifest_id()
            self._state["activity"] = self._activity
            self._state["remote_control"] = bool(getattr(self, "_remote_mcp", None) and self._remote_mcp.owner)
            return {**deepcopy({key: value for key, value in self._state.items() if key != "trace"}),
                    "last_sequence": self._sequence}

    def ui_snapshot(self, run_id: int | None = None, after_sequence: int = 0) -> dict[str, Any]:
        """一次取得轻量状态及最多 300 条新增可见日志，迟到的界面直接追到近期。"""
        with self._condition:
            state = self.status
            if run_id != state["run_id"]:
                after_sequence = 0
            return {**state, "log_records": deepcopy([
                record for record in self._live_logs if record["sequence"] > after_sequence
            ]), "logs_trimmed": self._live_logs_trimmed}

    @contextmanager
    def activity(self, name: str, *, runtime: bool = False):
        """共享宿主排他操作；暂停中的 Run 仍占用执行环境。"""
        remote = getattr(self, "_remote_mcp", None)
        if remote is not None and remote.owner and name in remote.LOCAL_READS and not remote.in_operation:
            yield
            return
        with self._condition:
            if remote is not None:
                remote.check_local(name)
            if runtime and (name != "Agent" or threading.current_thread() is not self._thread
                            or self._state["phase"] != "running"):
                raise StartError("runtime_not_authorized", "Runtime repair belongs to the active Run worker.")
            if self._activity or self._state["phase"] == "running" and not runtime:
                raise StartError("activity_busy", f"当前活动尚未结束：{self._activity or '运行'}")
            if not runtime and (name in {"Agent", "Data cleanup"} or name.startswith("Capture")) and not (remote and remote.game_lock):
                lock = ProcessLock("game")
                try:
                    lock.acquire()
                except OSError as error:
                    raise StartError("activity_busy", "另一进程正在使用游戏环境。") from error
                self._activity_lock = lock
            self._activity = name
            self._changed_locked()
        try:
            yield
        finally:
            with self._condition:
                if self._activity_lock is not None:
                    self._activity_lock.release()
                    self._activity_lock = None
                self._activity = None
                if remote is not None:
                    try:
                        if remote.owner and name in remote.LOCAL_ASSISTS and not remote.in_operation:
                            remote.audit("local_assist", operation=name)
                    finally:
                        remote._finish_revoke()
                self._changed_locked()

    def wait_for(self, predicate: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        """等待公共状态满足条件；等待本身不改变或终止运行。"""

        with self._condition:
            self._condition.wait_for(lambda: predicate(self._state_copy_locked()))
            return self._state_copy_locked()

    def wait_for_run(self, run_id: int) -> dict[str, Any]:
        """等待当前 Run 收尾，避免每次记录动作都复制完整 Trace。"""
        with self._condition:
            self._condition.wait_for(lambda: self._state["run_id"] != run_id or self._state["phase"] == "finished")
            if self._state["run_id"] != run_id:
                raise ValueError(f"Run {run_id} 已被替换。")
            return self.status

    def start(
        self, logical_name: str | None, inputs: dict[str, Any], *, manifest_id: str | None = None,
        _developer_trial: bool = False, _trial_session_id: str | None = None,
        use_saved_config: bool = True, task_repetitions: dict[str, int] | None = None,
        settings: dict[str, Any] | None = None, _agent_policy=None, _sequence=None, _draft=None, _single_task=False,
        _language_request=None,
    ) -> int:
        """同步校验启动请求，再在单一后台线程执行已捕获的 Manifest。"""

        with self._condition, ExitStack() as locks:
            if self._fatal:
                raise StartError("application_failed", "Application cannot continue after a fatal error.")
            remote = getattr(self, "_remote_mcp", None)
            if remote is not None:
                remote.check_local("Run")
            remote_trial = bool(remote and remote.in_operation and self._activity == "Remote MCP")
            if self._state["phase"] == "running" or (self._activity and not (
                    _developer_trial and (self._activity == "Agent" or remote_trial))):
                raise StartError("run_already_active", "Another Run is already active.")
            if _draft is not None and (not _developer_trial or manifest_id is not None):
                raise StartError("trial_not_authorized", "草稿仅限独占开发试跑。")
            if _developer_trial and (not (self._activity == "Agent" or remote_trial) or manifest_id is None and _draft is None):
                raise StartError("trial_not_authorized", "Developer trial requires Agent activity and an explicit Manifest ID.")
            if _agent_policy is not None and (_developer_trial or manifest_id is None):
                raise StartError("evaluation_not_authorized", "评测需要显式选择已发布版本。")
            try:
                locks.enter_context(self.manifest_manager.store_lock())
            except OSError as error:
                raise StartError("activity_busy", "Manifest 存储正在使用，请稍后再启动。") from error
            manifest = self.manifest_manager.load_draft(_draft) if _draft else self._loaded_manifest(manifest_id)
            from .migrations import incompatibility
            issue = incompatibility(self.data_root, manifest.manifest, running=True)
            if issue:
                raise StartError("resource_incompatible", issue)
            if logical_name is None:
                plans = [name for name, item in manifest.components.items() if item.role == "automation_plan"]
                if len(plans) != 1:
                    raise StartError("unique_plan_required", "Manifest requires exactly one Python Plan.")
                logical_name = plans[0]
            component = manifest.components.get(logical_name)
            if component is None:
                raise StartError("entry_not_found", f"Unknown runnable Component: {logical_name}")
            try:
                if type(use_saved_config) is not bool:
                    raise InputValidationError("use_saved_config must be a boolean")
                if use_saved_config:
                    from .user_pages import UserSettings
                    saved = UserSettings(self.data_root).value
                    task_repetitions = {name: item["count"] if item["enabled"] else 0
                                        for name, item in saved["tasks"].items()}
                    settings = saved["pages"]
                run_state = RunState(task_repetitions, settings)
                sequence = []
                if _sequence is not None:
                    from .sequences import freeze_steps
                    steps, pages = _sequence
                    if (use_saved_config or component.role != "automation_plan"
                            or any(item["id"] not in component.supported_task_ids for item in steps)):
                        raise ValueError("执行序列与当前工作流不匹配。")
                    sequence = freeze_steps(steps, run_state.task_repetitions, run_state.settings, pages)
                    run_state = sequence[0][0]
                normalized_inputs = WorkflowExecutor.prepare_inputs(component, inputs)
                from .agent_settings import settings_document
                options = (settings_document(self.data_root) if _agent_policy is None else
                           dict(_agent_policy.options))
                local_settings = load_application_settings(self.data_root)
                idle_seconds = local_settings.get("input_idle_seconds")
            except (InputValidationError, OSError, TypeError, ValueError) as error:
                raise StartError("inputs_invalid", str(error)) from error

            entry = {"logical_name": logical_name, "component_id": component.component_id, "role": component.role}
            if sequence:
                entry["plan_steps"] = deepcopy(steps)
            entry["developer_trial"] = _developer_trial
            if _developer_trial and _trial_session_id is not None:
                entry["trial_session_id"] = _trial_session_id
            if remote_trial:
                entry["remote_operation_id"] = remote.operation_id
            from .run_environment import collect
            environment = collect(options, _developer_trial, root=self.data_root)
            options["_language_request"] = _language_request
            environment["game_language"] = _language_request[0] if _language_request else self.game_language
            # 每次启动读取一次，父窗口、子会话和 CLI 共用同一份设置。
            self.save_run_logs = local_settings.get("save_run_logs", True)
            run_id, snapshot, gate = self._begin_run(manifest, entry, normalized_inputs, run_state, use_saved_config, environment)
            self._agent_policy = _agent_policy
            self._run_idle_seconds = idle_seconds
            self._runtime_allowed = (options["user_enabled"] and not _developer_trial
                                     if _agent_policy is None else _agent_policy.enabled)
            self._runtime_chat = None
            self._runtime_session_key = None
            self._runtime_remaining = None if _agent_policy is None else _agent_policy.settings["max_requests"]
            self._evaluation_publications = None if _agent_policy is None or not _agent_policy.isolated else set()

            options["_single_task"] = _single_task
            self._thread = threading.Thread(
                target=self._worker,
                args=(self._run, snapshot, logical_name, component.component_id, normalized_inputs, gate,
                      run_state, options, sequence),
                name=f"lalc-run-{run_id}",
                daemon=True,
            )
            self._thread.start()
            self._changed_locked()
            return run_id

    def start_plan(
        self, *, manifest_id: str | None = None,
        task_repetitions: dict[str, int] | None = None,
        settings: dict[str, Any] | None = None, _developer_trial: bool = False,
        use_saved_config: bool = True, _trial_session_id: str | None = None, _agent_policy=None, _sequence=None,
        _single_task=False, _language_request=None,
    ) -> int:
        """只启动已发布 Manifest 的唯一 Python Plan，冻结两份输入快照。"""
        return self.start(None, {}, task_repetitions=task_repetitions, settings=settings, _sequence=_sequence,
                          _single_task=_single_task, _language_request=_language_request,
                          use_saved_config=use_saved_config,
                          manifest_id=manifest_id, _developer_trial=_developer_trial,
                          _trial_session_id=_trial_session_id, _agent_policy=_agent_policy)

    def connect(self) -> dict[str, Any]:
        """检查唯一游戏窗口并留下截图与文字连接日志，不创建 Run。"""

        with self.activity("Capture 连接"):
            session = FocusedAutomationSession(self._window_platform(), lambda _event, _fields: None)
            window = session.connect()
            image = session.capture()
            identity = uuid.uuid4().hex
            directory = self.data_root / "connections"
            from .errors import append_daily
            now = datetime.now()
            image_path = directory / f"{now.date()}-{identity}.png"
            try:
                session.save(image_path)
                log_path = append_daily(
                    self.data_root, f"{now.isoformat()} INFO lalc.connection " + "\n".join((
                        f"recorded_at={datetime.now(UTC).isoformat()}",
                        f"hwnd={window['hwnd']}",
                        f"process_id={window['process_id']}",
                        f"process_path={window['process_path']}",
                        f"title={window['title']}",
                        f"class={window['class']}",
                        f"image_path={image_path}",
                        f"width={image['width']}",
                        f"height={image['height']}",
                    )), now,
                )
            except Exception:
                image_path.unlink(missing_ok=True)
                raise
            return {"window": window, "image": image, "image_path": str(image_path), "log_path": str(log_path)}

    def crop_developer_asset(
        self, name: str, region: dict[str, int], tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """现场裁剪并设置标签，独立于 Developer Candidate 和 Manifest。"""
        with self.activity("Capture"):
            from .assets import asset_name
            asset_name(name)
            self.asset_library.tags(tags)
            session = FocusedAutomationSession(self._window_platform(), lambda *_: None)
            session.capture()
            assert session.image is not None and session.size is not None
            return self.asset_library.save_crop(name, session.image, session.size, region,
                                               run_id=None, observation=session.observation, tags=tags)

    def tag_asset(self, name: str, image: Path, tags: list[str] | None = None) -> dict[str, Any]:
        """覆盖现有本地裁剪的标签，不连接游戏、不要求 Candidate。"""
        if (remote := getattr(self, "_remote_mcp", None)) is not None:
            remote.check_local("Asset 标签")
        return self.asset_library.set_tags(name, image, tags)

    def _window_platform(self) -> Any:
        if self.window_platform is not None:
            return self.window_platform
        platform = WindowsWindowPlatform(
            checkpoint=self._input_checkpoint if self._gate is not None else None,
        )
        if hasattr(platform, "configure_capture"):
            platform.configure_capture(self.data_root)
        return platform

    def _input_checkpoint(self) -> None:
        """原生聚焦等待也响应全局暂停与取消，不递归检查窗口焦点。"""
        if self._input_session is not None:
            checkpoint = self._input_session.focus_checkpoint or self._input_session.check_ownership
            checkpoint()
        elif self._gate is not None:
            self._gate.checkpoint()

    def _capture_screen(self, save: bool, *, auto_park_cursor: bool = True) -> dict[str, Any]:
        """Trusted Action 入口：刷新本次 Run 的内存图像并可显式保存。"""

        self._capture_evidence = None
        if self._focused_session is None:
            self._focused_session = FocusedAutomationSession(self._window_platform(), self._emit)
        try:
            result: dict[str, Any] = self._focused_session.capture(auto_park_cursor=auto_park_cursor)
        except WindowError:
            if self._input_session is not None:
                self._input_session.check()
            raise
        if save and self.save_run_logs:
            self._capture_evidence = self._save_screenshot()
            result.update(self._capture_evidence)
        return result

    def _save_screenshot(self) -> dict[str, Any]:
        """保存当前内存截图作为 Run 证据，不重新捕获或改变 observation。"""
        session = self._focused_session
        if session is None or session.image is None:
            raise WindowError("No current screenshot to attach; capture explicitly first.")
        if not self.save_run_logs:
            session.check()
            return {"observation": session.observation, "image_unavailable": True}
        while True:
            session.check()
            run_id = self._state["run_id"]
            assert run_id is not None
            observation = session.observation
            path = self.data_root / "evidence" / str(run_id) / f"{observation}.avif"
            evidence_id = f"{run_id}/{observation}"
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise WindowError("Screenshot evidence path is not a regular file.")
            try:
                if not path.exists():
                    session.save(path, evidence_id=evidence_id)
            except WindowError:
                if session.observation != observation:
                    continue
                raise
            return {"observation": observation, "evidence_path": str(path), "evidence_id": evidence_id,
                    "captured_at": session.captured_at}

    def _observation_evidence(self) -> dict[str, Any]:
        """只引用当前观察已有的运行证据，识别不触发编码或补拍。"""
        session = self._focused_session
        evidence = self._capture_evidence
        if evidence and session is not None and session.image is not None:
            if evidence["evidence_id"] == f"{self._state['run_id']}/{session.observation}":
                return {key: evidence[key] for key in ("observation", "evidence_id", "captured_at")}
        return {"image_unavailable": True}

    def _debug_screenshot(self) -> dict[str, Any]:
        """关联动作已有帧；无图不截图，有图则沿用正式证据写入边界。"""
        if self._focused_session is None or self._focused_session.image is None:
            return {"image_unavailable": True}
        return self._save_screenshot()

    def _match_asset(self, name: str, **options: Any) -> list[dict[str, Any]] | list[list[dict[str, Any]]]:
        """使用当前有效内存截图，匹配过程不隐式刷新或保存截图。"""

        session = self._focused_session
        if session is None or session.image is None or session.size is None:
            raise WindowError("No current screenshot for Asset matching; capture explicitly first.")
        try:
            session.check()
        except WindowError:
            if self._input_session is not None:
                self._input_session.check()
            raise
        assert session.image is not None and session.size is not None
        if options.get("_group"):
            options["_checkpoint"] = self._input_checkpoint
        return self.asset_library.match(
            name, session.image, session.size,
            run_id=self._state["run_id"], observation=session.observation, emit=self._emit, **options,
        )

    def _crop_asset(self, name: str, region: dict[str, int], tags: list[str] | None = None) -> dict[str, Any]:
        """每次重新截图，再保存哈希 Asset、标签和实际来源，不改 Manifest。"""

        observation = self._capture_screen(False)
        session = self._focused_session
        assert session is not None and session.image is not None and session.size is not None
        result = self.asset_library.save_crop(
            name, session.image, session.size, region,
            run_id=self._state["run_id"], observation=observation["observation"], tags=tags,
        )
        self._emit("asset_created", result)
        return result

    def _stage_asset_crop(self, region: dict[str, int]) -> str:
        """冻结当前区域的 PNG 和来源，后续截图可独立刷新。"""
        session = self._focused_session
        if session is None or session.image is None or session.size is None:
            raise WindowError("No current screenshot for staging a crop; capture explicitly first.")
        session.check()
        assert session.image is not None and session.size is not None
        size, observation = session.size, session.observation
        content, area = self.asset_library.crop_content(session.image, size, region)
        if (len(self._staged_crops) >= 256
                or len(content) + sum(len(crop[0]) for crop in self._staged_crops.values()) > 64 * 1024 ** 2):
            raise ValueError("Staged crop limit reached; save or discard existing crops first.")
        crop_id = uuid.uuid4().hex
        self._staged_crops[crop_id] = (content, size, area, observation)
        return crop_id

    def _finish_asset_crop(self, crop_id: str, name: str | None, tags: list[str] | None,
                           initial_alias: str | None = None) -> dict[str, Any] | None:
        """保存成功才消费暂存图；显式丢弃可重试。"""
        if name is None:
            self._staged_crops.pop(crop_id, None)
            return None
        if crop_id not in self._staged_crops:
            raise ValueError("Unknown or expired crop_id for this Run.")
        content, size, region, observation = self._staged_crops[crop_id]
        options = dict(run_id=self._state["run_id"], observation=observation, tags=tags, preserve_existing_tags=True)
        if initial_alias is None:
            result = self.asset_library.save_crop_content(name, content, size, region, **options)
        else:
            result = self.asset_library.save_initial_reference(name, initial_alias, content, size, region, **options)
        del self._staged_crops[crop_id]
        self._emit("asset_created", result)
        return result

    def _asset_metadata(self, operation: str, *args: str) -> dict[str, Any]:
        if operation == "references":
            return self.asset_library.references(*args)
        if operation == "create_reference":
            result = self.asset_library.create_reference(*args)
            self._emit("asset_alias_created", result)
            return result
        raise ValueError("Unknown Asset metadata operation.")

    def _color_ratio(self, color, region, tolerance) -> float:
        """仅读取有效的当前帧，颜色检测不刷新或保存截图。"""
        from .recognition import color_ratio

        session = self._focused_session
        if session is None or session.image is None or session.size is None:
            raise WindowError("No current screenshot for color detection; capture explicitly first.")
        session.check()
        return color_ratio(session.image, session.size, color, region, tolerance)

    def _ocr(self, *, region: dict[str, int] | tuple[float, float, float, float] | None = None, min_score: float = 0.0,
             det_options: dict[str, Any] | None = None) -> dict[str, Any]:
        """读取已有截图；推理前后核验输入所有权及窗口，不刷新或保存。"""
        from .recognition import client_image

        session = self._focused_session
        if session is None or session.image is None or session.size is None:
            raise WindowError("No current screenshot for OCR; capture explicitly first.")

        def checkpoint():
            self._check_input()
            if self._gate is not None:
                self._gate.checkpoint()
            session.check(record=False)

        while True:
            checkpoint()
            observation = session.observation
            result = self.ocr_service.recognize(
                client_image(session.image, session.size), region=region, min_score=min_score,
                det_options=det_options, checkpoint=checkpoint, include_backend=True,
            )
            checkpoint()
            if session.observation == observation:
                warning = result.pop("ocr_warning", None)
                if warning is not None and warning not in self._ocr_warnings:
                    self._emit("component_log", {
                        "logical_name": "observe.ocr", "role": "trusted_action",
                        "level": "warning", "message": warning,
                    })
                    self._ocr_warnings.add(warning)
                return {"observation": observation, **result}

    def _control_input(self, operation: str, arguments: dict[str, Any]) -> None:
        """输入和游戏重启共用本次 Run 的输入所有权与目标窗口。"""

        if self._focused_session is None:
            self._focused_session = FocusedAutomationSession(self._window_platform(), self._emit)
        if operation == "start_game":
            from .game_restart import start_game
            if self._input_session is None:
                self._input_session = self._new_input_session(bind_process=False)
            self._capture_evidence = None
            start_game(self.data_root, self._input_session, prepare_window=self._prepare_game_window)
            return
        self._ensure_input_session()
        assert self._input_session is not None
        if operation == "restart_game":
            from .game_restart import restart_game
            restart_game(self.data_root, self._input_session)
        else:
            self._input_session.execute(operation, arguments)

    def _start_session(self, *, language_request=None) -> None:
        """受控恢复并置前游戏窗口，在执行业务步骤前核验客户区尺寸。"""

        assert self._gate is not None
        self._gate.checkpoint()
        self._focused_session = FocusedAutomationSession(self._window_platform(), self._emit)
        platform = self._focused_session.platform

        expected_pid = None
        if language_request:
            from .game_language import prepare_language
            expected_pid = prepare_language(self.data_root, platform, *language_request,
                                            self._gate.checkpoint, self._emit)

        def activate(hwnd):
            info = platform.window_info(hwnd)
            if not info["valid"]:
                raise MissingTargetWindow("Target Window disappeared before startup.")
            process_id = info["process_id"]
            if expected_pid is not None and process_id != expected_pid:
                raise WindowError("游戏语言初始化后进程发生变化。")
            inputs = self._input_session = self._new_input_session(process_id=process_id)

            def startup_checkpoint():
                while True:
                    with inputs.monitor.lock:
                        hotkey = inputs.monitor.pause_requested
                        inputs.monitor.pause_requested = False
                    if hotkey:
                        self.pause()
                    self._gate.checkpoint()
                    if not inputs.monitor.pause_requested:
                        # Plan 尚未操作游戏，可吸收接管代次并继续等待物理空闲。
                        inputs.owned_generation = inputs.monitor.snapshot(acknowledge=True)[0]
                        return

            inputs.focus_checkpoint = startup_checkpoint
            try:
                inputs.focus_window(hwnd, process_id=process_id, after_takeover=True,
                                    immediate_since=inputs.monitor.started_at)
                startup_checkpoint()
                self._prepare_game_window(hwnd, process_id)
            except GameProcessExited as error:
                raise MissingTargetWindow("Target Window process exited during startup.") from error
            except WindowError as error:
                if not platform.find_windows():
                    raise MissingTargetWindow("Target Window disappeared during startup.") from error
                raise
            finally:
                inputs.focus_checkpoint = None

        info = self._focused_session.connect(focus=activate)
        assert self._input_session is not None
        if info["process_id"] != self._input_session.process.pid:
            raise WindowError("Target Window process changed during startup.")
        if getattr(platform, "capture_backend", None) in ("WGC", "PrintWindow"):
            self._emit("game_environment", {"width": info["width"], "height": info["height"],
                                            "capture": platform.capture_backend, "input": "SendInput"})

    def _prepare_game_window(self, hwnd: int, process_id: int) -> None:
        """连接或恢复后，核验窗口身份、前台和客户区尺寸。"""
        assert self._focused_session is not None
        platform = self._focused_session.platform
        before = platform.window_info(hwnd)
        self._focused_session._require_window(before)
        if before["process_id"] != process_id:
            raise WindowError("Target Window process changed before resize.")
        if (before["width"], before["height"]) != (1280, 720):
            platform.resize_client(hwnd, 1280, 720)
            after = platform.window_info(hwnd)
            self._focused_session._require_window(after)
            if after["process_id"] != process_id or (after["width"], after["height"]) != (1280, 720):
                raise WindowError("Target Window did not reach the required 1280 × 720 client area.")
            self._emit("target_window_resized", {"before": window_diagnostics(before), "after": window_diagnostics(after)})

    def completed_game(self, run_id, *, close=False):
        """仅检查或请求关闭本次执行已核验的游戏窗口，禁止跨运行、跨桌面查杀。"""
        import ctypes
        from ctypes import wintypes
        with self._condition:
            if (not self._run_window or not run_id or self._state["phase"] != "finished"
                    or self._state["run_id"] != run_id):
                return False
            hwnd, pid = self._run_window
            platform = self._window_platform()
            if hwnd not in platform.find_windows():
                return False
            info = platform.window_info(hwnd)
            if not info["valid"] or info["process_id"] != pid:
                return False
            if close and not platform.user32.PostMessageW(wintypes.HWND(hwnd), 0x0010, 0, 0):  # WM_CLOSE
                raise WindowError("游戏窗口未接受关闭请求")
            return True

    def _new_input_session(self, **options) -> InputSession:
        """共用本次执行的输入监测、空闲设置和当前 Manifest 的恢复能力。"""
        assert self._focused_session is not None and self._gate is not None
        return InputSession(
            self._focused_session, self._focused_session.platform.create_input_backend(),
            self._gate, self._emit, idle_seconds=self._run_idle_seconds,
            recover_missing_window=self._active_executor.has_game_window_recovery if self._active_executor else None,
            **options,
        )

    def _ensure_input_session(self) -> None:
        """每个 Run 开始时建立输入监测，生命周期由 worker 统一清理。"""

        assert self._focused_session is not None
        if self._input_session is None:
            assert self._gate is not None
            if self._focused_session.hwnd is None:
                self._focused_session.connect()
            self._input_session = self._new_input_session()

    def _check_input(self) -> None:
        if self._input_session is not None:
            self._input_session.check()

    def _game_process_exited(self) -> bool:
        """内置规则无窗口检测；不改变用户的暂停或接管状态。"""
        if self._input_session is None:
            return False
        return self._input_session.process.exited()

    def _prepare_input_resume(self, automatic: bool) -> None:
        assert self._input_session is not None
        self._input_session.prepare_resume(automatic=automatic)

    def ledger_records(self) -> list[dict[str, Any]]:
        """读取当前 Run 的持久化 Workflow 记录。"""

        with self._condition:
            return deepcopy(self._ledger.records) if self._ledger else []

    def workflow_health(self) -> dict[str, dict[str, Any]]:
        """从持久化记录重算各 Workflow Component 的健康统计。"""

        return workflow_health(self.data_root)

    def application_event_totals(self) -> dict[str, int]:
        """读取跨 Run 的唯一恢复和 Agent 事件计数。"""

        return application_event_totals(self.data_root)

    def _begin_run(
        self, manifest: LoadedManifest, entry: dict[str, Any], inputs: dict[str, Any],
        run_state: RunState, use_saved_config: bool, environment=None,
    ) -> tuple[int, LoadedManifest, RunGate]:
        """为直接运行与 Plan 建立同一个持久 Run 边界。"""

        remote = getattr(self, "_remote_mcp", None)
        if self._batch_game_lock is not None:
            if self._batch_game_lock.file is None:
                raise StartError("activity_busy", "评测尚未取得游戏排他权。")
        elif self._activity_lock is None and not (remote and remote.game_lock and remote.in_operation):
            lock = ProcessLock("game")
            try:
                lock.acquire()
            except OSError as error:
                raise StartError("activity_busy", "另一进程正在使用游戏环境。") from error
            self._run_lock = lock
        try:
            return self._establish_run(manifest, entry, inputs, run_state, use_saved_config, environment)
        except BaseException:
            self._release_run_lock()
            raise

    def _release_run_lock(self) -> None:
        if self._run_lock is not None:
            self._run_lock.release()
            self._run_lock = None

    def _establish_run(self, manifest, entry, inputs, run_state, use_saved_config, environment=None):
        """已获得游戏排他后建立 Run；失败由调用方释放锁。"""
        run_id = self._allocate_run_id()
        snapshot = _manifest_snapshot(manifest)
        gate = RunGate()
        trace_path = self.data_root / "traces" / f"{run_id}.jsonl"
        if self.save_run_logs and trace_path.exists():
            raise StartError("trace_conflict", f"Trace already exists for Run {run_id}.")
        self._gate = gate
        self._run_window = None
        self._focused_session = None
        self._input_session = None
        self._trace_path = trace_path
        self._ledger = WorkflowRunLedger(self.data_root, run_id, persist=self.save_run_logs)
        self._live_logs.clear()
        self._sequence = 0
        self._ocr_warnings.clear()
        self._mcp_logs.clear()
        self._live_logs_trimmed = False
        self._state.update(
            phase="running", paused=False, pause_info=None, resume_pending=False,
            default_manifest_id=self.manifest_manager.default_manifest_id(),
            base_manifest_id=snapshot.manifest_id,
            working_manifest_id=snapshot.manifest_id,
            attempted_manifest_ids=[snapshot.manifest_id], run_id=run_id,
            entry=entry, result=None, trace=deque(maxlen=TRACE_MEMORY_LIMIT), default_update=None,
        )
        try:
            self._persist_working_locked()
            self._record_locked("run_started", {**entry, "daily_log": True, "environment": environment, "base_manifest_id": snapshot.manifest_id,
                                "game_language": (environment or {}).get("game_language", self.game_language), "inputs": deepcopy(inputs),
                                "run_state": run_state.snapshot(), "use_saved_config": use_saved_config})
        except TraceWriteError as error:
            self._state.update(phase="idle", base_manifest_id=None, working_manifest_id=None, attempted_manifest_ids=[], run_id=None, entry=None, trace=deque(maxlen=TRACE_MEMORY_LIMIT))
            self._gate = None
            self._trace_path = None
            self._ledger = None
            code = "working_manifest_unavailable" if isinstance(error, WorkingManifestWriteError) else "trace_unavailable"
            raise StartError(code, str(error)) from error
        return run_id, snapshot, gate

    def pause(self) -> None:
        with self._condition:
            if self._state["phase"] != "running" or self._gate is None or not self._gate.pause():
                return
            self._state["paused"] = True
            self._record_locked("run_paused", {})

    def resume(self) -> None:
        with self._condition:
            if (self._state["phase"] != "running" or self._gate is None or
                    not self._gate.paused or self._state["resume_pending"]):
                return
            if self._state["pause_info"] is not None:
                self._state["resume_pending"] = True
                self._record_locked("input_resume_requested", {})
            else:
                self._state["paused"] = False
                self._record_locked("run_resumed", {})
            if self._input_session is not None:
                self._input_session.resume_focus = True
            self._gate.resume()

    def stop(self) -> None:
        with self._condition:
            if self._state["phase"] != "running" or self._gate is None or not self._gate.stop():
                return
            self._state["paused"] = False
            self._state["pause_info"] = None
            self._record_locked("run_cancel_requested", {})
            task = getattr(self, "_runtime_task", None)
            loop = getattr(self, "_runtime_loop", None)
            if task is not None and loop is not None:
                loop.call_soon_threadsafe(task.cancel)

    def shutdown(self) -> None:
        """应用退出时请求协作式停止，并等运行线程完成输入释放和最终记录。"""

        if (remote := getattr(self, "_remote_mcp", None)) is not None:
            remote.close()
        try:
            self.stop()
        finally:
            if self._thread is not None:
                self._thread.join()
            if (process := getattr(self, "_pi_process", None)) is not None:
                process.close()

    def _worker(self, execute: Callable[..., dict[str, Any]], *arguments: Any) -> None:
        """统一包住执行、输入清理和结果发布；未处理错误标为致命且保证唤醒观察者。"""

        result: dict[str, Any] = {}
        errors: list[dict[str, Any]] = []
        try:
            result = execute(*arguments)
        except BaseException as error:
            self.logger.exception("Unhandled execution failure")
            errors.append(_exception_fields(error))
        finally:
            self._staged_crops.clear()
            try:
                if self._input_session is not None:
                    self._input_session.close()
            except BaseException as error:
                self.logger.exception("Input session cleanup failed")
                errors.append(_exception_fields(error))
            if errors:
                result = self._fatal_result(result, errors)
            try:
                self._complete(result)
            except BaseException as error:
                self.logger.exception("Run completion failed")
                errors.append(_exception_fields(error))
                result = self._fatal_result(result, errors)
                with self._condition:
                    self._release_run_lock()
                    self._state.update(phase="finished", paused=False, pause_info=None,
                                       resume_pending=False, result=result)
                    self._focused_session = None
                    self._input_session = None
                    self._gate = None
                    self._changed_locked()

    def _fatal_result(
        self, previous: dict[str, Any], errors: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """保留原执行结果和所有收尾错误，阻止同一服务再次启动。"""

        previous = previous.get("previous_result", previous) if previous.get("fatal") else previous
        self._fatal = True
        if self._gate is not None:
            self._gate.stop()
        entry = self._state.get("entry") or {}
        result = {**entry, "fatal": True, **errors[-1],
                  "fatal_errors": list(errors), "previous_result": previous}
        if entry.get("role") == "automation_plan":
            result.update(status="interrupted", reason="fatal_error",
                          items=deepcopy(previous.get("items", [])),
                          all_tasks_succeeded=previous.get("all_tasks_succeeded", False))
        else:
            result.update(status="failure", failure_code="fatal_error")
        return result

    def _run(
        self,
        manifest: LoadedManifest,
        logical_name: str,
        component_id: str,
        inputs: dict[str, Any],
        gate: RunGate,
        run_state: RunState,
        options: dict[str, Any],
        sequence=(),
    ) -> dict[str, Any]:
        component = manifest.components[logical_name]
        assert component.component_id == component_id
        language_request = options.get("_language_request")
        executor = WorkflowExecutor(
            manifest, gate, self._emit,
            capture_screen=self._capture_screen, save_screenshot=self._save_screenshot,
            debug_screenshot=self._debug_screenshot,
            observation_evidence=self._observation_evidence,
            control_input=self._control_input, check_input=self._check_input,
            game_process_exited=self._game_process_exited,
            prepare_resume=self._prepare_input_resume,
            manifest_manager=self.manifest_manager,
            choose_manifest=self.recovery_choice,
            select_manifest=self._select_working_manifest,
            game_language=language_request[0] if language_request else self.game_language, match_asset=self._match_asset, crop_asset=self._crop_asset,
            stage_asset_crop=self._stage_asset_crop, finish_asset_crop=self._finish_asset_crop,
            asset_metadata=self._asset_metadata,
            color_ratio=self._color_ratio,
            ocr=self._ocr,
            task_finished=self._finish_plan_task,
            run_state=run_state, page_resources=self.page_resources, recovery_limit=options["recovery_limit"],
        )
        self._active_executor = executor
        if self._runtime_allowed:
            executor.repair = self._runtime_repair
        started = time.monotonic()
        started_at = datetime.now(UTC).isoformat()
        try:
            try:
                if language_request:
                    self._start_session(language_request=language_request)
                else:
                    self._start_session()
            except MissingTargetWindow as error:
                if not executor.has_game_window_recovery():
                    raise
                executor.recover_game_window(
                    GameWindowUnavailable("game_window_unavailable", str(error), cause=error),
                    logical_name=logical_name,
                )
            if sequence:
                from .sequences import StepResources
                if not options.get("_single_task"):
                    executor.recover_sequence_start(logical_name, component)
                for index, (state, order) in enumerate(sequence):
                    gate.checkpoint()
                    executor.run_state = state
                    executor._page_resources = (StepResources(self.page_resources, order)
                                                if order else self.page_resources)
                    with self._condition:
                        self._record_locked("sequence_step", {"index": index, "total": len(sequence),
                                                              "task_repetitions": state.snapshot()["task_repetitions"]})
                    result = executor.run(logical_name, executor.manifest.components[logical_name], inputs)
                    if result["status"] != "success":
                        break
            else:
                result = executor.run(logical_name, component, inputs)
            if component.role == "task_workflow":
                assert self._ledger is not None
                self._ledger.finish_task(
                    {"logical_name": logical_name, "component_id": component.component_id,
                     "manifest_id": manifest.manifest_id, "inputs": inputs,
                     "recorded_at": started_at, "ended_at": datetime.now(UTC).isoformat()},
                    result, round((time.monotonic() - started) * 1000, 3),
                )
            elif component.role == "sub_workflow":
                assert self._ledger is not None
                self._ledger.finish_direct_subworkflow(
                    result, datetime.now(UTC).isoformat(),
                    round((time.monotonic() - started) * 1000, 3),
                )
        except UserInterruption as error:
            if error.reason != "cancel":
                raise
            result = WorkflowExecutor._failure(logical_name, component, "user_cancelled", "Run cancelled.")
        except EnvironmentFailure as error:
            result = {**WorkflowExecutor._failure(logical_name, component, error.code, str(error)),
                      **_exception_fields(error)}
            if self._agent_policy is not None:
                result["environment_failure"] = True
        except (WindowError, OSError) as error:
            result = {**WorkflowExecutor._failure(logical_name, component, "execution_failed", str(error)),
                      **_exception_fields(error)}
            if self._agent_policy is not None:
                result["environment_failure"] = True
        except LedgerWriteError as error:
            result = {**WorkflowExecutor._failure(logical_name, component, "ledger_write_failed", str(error)),
                      **_exception_fields(error)}
        except WorkingManifestWriteError as error:
            result = {
                "status": "failure",
                "logical_name": logical_name,
                "component_id": component.component_id,
                "role": component.role,
                "failure_code": "working_manifest_write_failed",
                "failure_message": str(error),
                **_exception_fields(error),
            }
        except TraceWriteError as error:
            result = {
                "status": "failure",
                "logical_name": logical_name,
                "component_id": component.component_id,
                "role": component.role,
                "failure_code": "trace_write_failed",
                "failure_message": str(error),
                **_exception_fields(error),
            }

        if component.role == "automation_plan":
            success = result["status"] == "success"
            result = {**result, "status": "completed" if success else "interrupted",
                      "items": [{**item, "run_id": self._state["run_id"]} for item in executor.task_results],
                      "all_tasks_succeeded": (success or bool(executor.task_results))
                      and all(item["result"] == "success" for item in executor.task_results)}
            if not success:
                result["reason"] = result["failure_code"]
        return result

    def _runtime_repair(self, context):
        """在父 Run 的线程与活动所有权内复用标准 Repair Session。"""
        import asyncio
        from types import SimpleNamespace
        from .developer_session import DeveloperSession
        from .agent_prompts import RUNTIME_REPAIR_REQUEST
        from .agent_settings import load_settings, FIELDS
        policy = self._agent_policy
        context = {**context, "run_id": self._state["run_id"]}
        if policy is not None and self._runtime_remaining <= 0:
            return None
        if context["recovery_id"] != self._runtime_session_key:
            session = DeveloperSession.create(self, context["manifest_id"], entry="runtime", parent_run_id=context["run_id"])
            session.host.secrets = self.agent_secrets
            self._runtime_chat = session.conversation()
            self._runtime_session_key = context["recovery_id"]
            if policy is None:
                self._runtime_remaining = load_settings(self.data_root, side="user")["max_requests"]
            else:
                self._runtime_chat.tools.recheck_manifest_ids = self._evaluation_publications
        chat = self._runtime_chat
        if self._runtime_remaining <= 0:
            return None
        self._active_executor.run_state._recovery_count = 0
        self._emit("agent_invoked", {"level": "warning", "session_id": chat.session.identity, **context})
        chat.tools.run_state = self._active_executor.run_state
        chat.tools.runtime_gate = self._gate
        chat.tools.handoff = None
        chat.tools.active_manifest_id = context["manifest_id"]
        settings = load_settings(self.data_root, side="user") if policy is None else policy.settings
        arguments = SimpleNamespace(**{field: settings[field] for field in FIELDS}, ask_api_key=False, pi="pi")
        prompt = RUNTIME_REPAIR_REQUEST + json.dumps(context, ensure_ascii=False)
        evaluation_options = {} if policy is None else {"_run_policy": policy}

        async def run_round():
            self._runtime_loop = asyncio.get_running_loop()
            self._runtime_task = asyncio.current_task()
            try:
                return await chat.run(prompt, arguments, request_limit=self._runtime_remaining,
                                      on_feedback=self.on_runtime_feedback, parent_run_id=context["run_id"],
                                      **evaluation_options)
            finally:
                self._runtime_task = None

        try:
            result = asyncio.run(run_round())
        finally:
            self._runtime_loop = None
        self._runtime_remaining -= result.get("requests", 0)
        if policy is not None:
            self._runtime_remaining -= result.get("compaction_requests", 0)
        self._emit("runtime_agent_result", {"session_id": chat.session.identity,
                   "round": result.get("round"), "recovery_id": context["recovery_id"],
                   "requests_remaining": self._runtime_remaining, "result": result})
        self._gate.checkpoint()
        if result.get("status") == "resume":
            return result.get("decision") or {"action": "execute", "manifest_id": result["manifest_id"]}
        return result.get("manifest_id") if result.get("status") == "recheck" else None

    def _finish_plan_task(self, event, result, duration):
        """按实际动态 Task 调用收尾 Ledger；故障必须中断 Plan。"""
        assert self._ledger is not None
        if not any(r["workflow_kind"] == "task" for r in self._ledger.active):
            self._ledger.item_index = sum(r["workflow_kind"] == "task" for r in self._ledger.records)
        self._ledger.finish_task(event, result, duration)

    def _complete(self, result: dict[str, Any]) -> None:
        """写入最终事实并发布一次 Run 的结果。"""

        with self._condition:
            try:
                self._record_locked("run_finished", {"result": deepcopy(result),
                                                     "working_manifest_id": self._state["working_manifest_id"]})
            except TraceWriteError as error:
                self.logger.exception("Final Trace write failed")
                previous = result
                if self._state["entry"]["role"] == "automation_plan":
                    result = {**result, "status": "interrupted", "reason": "trace_write_failed",
                              "items": result.get("items", []), **_exception_fields(error)}
                    result.pop("output", None)
                else:
                    result = {**result,
                              "status": "failure", "failure_code": "trace_write_failed",
                              "failure_message": str(error), **_exception_fields(error)}
                result["previous_result"] = previous
            else:
                timings = self._active_executor.component_timings if self._active_executor is not None else {}
                try:
                    self._record_locked(COMPONENT_TIMING_SUMMARY, {
                        "level": "debug", "message": component_timing_text(timings),
                    })
                except TraceWriteError:
                    self.logger.exception("Component timing summary write failed")
            self._release_run_lock()
            self._state.update(phase="finished", paused=False, pause_info=None, resume_pending=False,
                               default_manifest_id=self.manifest_manager.default_manifest_id(), result=result)
            # 恢复流程可能已重新绑定到另一个游戏进程，只记住最后一次成功连接的窗口。
            session = self._focused_session
            if session and session.hwnd and session.process_id:
                self._run_window = (session.hwnd, session.process_id)
            self._focused_session = None
            self._input_session = None
            self._gate = None
            self._active_executor = None
            if (remote := getattr(self, "_remote_mcp", None)) is not None:
                remote._finish_revoke()
            if self._runtime_chat is not None:
                self._runtime_chat.tools.run_state = None
                self._runtime_chat.tools.runtime_gate = None
            self._changed_locked()

    def _emit(self, event: str, fields: dict[str, Any]) -> None:
        with self._condition:
            if event == "paused_by_user":
                self._state.update(paused=True, pause_info=deepcopy(fields), resume_pending=False)
            elif event == "input_resumed":
                self._state.update(paused=False, pause_info=None, resume_pending=False)
            elif event == "input_resume_rejected":
                if self._state["pause_info"] is not None:
                    self._state["pause_info"].update(reason=fields["failure_message"], traceback=fields["traceback"])
            self._record_locked(event, fields)

    def invalidate_page_settings(self, page_id: str) -> None:
        """共享设置被宿主改写后通知已打开的外置页停止提交旧快照。"""
        with self._condition:
            changes = self._state.setdefault("invalidated_page_settings", {})
            changes[page_id] = changes.get(page_id, 0) + 1
            self._changed_locked()

    def _select_working_manifest(self, manifest: LoadedManifest) -> None:
        """先持久化整份选择，再让执行器使用新 Manifest。"""

        with self._condition:
            previous = self._state["working_manifest_id"]
            attempts = self._state["attempted_manifest_ids"]
            self._state["working_manifest_id"] = manifest.manifest_id
            self._state["attempted_manifest_ids"] = list(dict.fromkeys([*attempts, manifest.manifest_id]))
            try:
                self._persist_working_locked()
            except WorkingManifestWriteError:
                self._state["working_manifest_id"] = previous
                self._state["attempted_manifest_ids"] = attempts
                raise
            self._changed_locked()

    def _persist_working_locked(self) -> None:
        """持久化当前与历史 Manifest ID，失败时阻止继续执行。"""
        if not self.save_run_logs:
            return

        try:
            atomic_write_json(
                self.data_root / "runs" / f"{self._state['run_id']}.json",
                {
                    "base_manifest_id": self._state["base_manifest_id"],
                    "working_manifest_id": self._state["working_manifest_id"],
                    "attempted_manifest_ids": self._state["attempted_manifest_ids"],
                },
            )
        except (OSError, TypeError, ValueError) as error:
            raise WorkingManifestWriteError(str(error)) from error

    def _record_locked(self, event: str, fields: dict[str, Any]) -> None:
        assert self._state["run_id"] is not None and self._trace_path is not None
        record = {
            "sequence": self._sequence + 1,
            "recorded_at": datetime.now(UTC).isoformat(),
            "run_id": self._state["run_id"],
            "event": event,
            **fields,
        }
        try:
            encoded = json.dumps(record, ensure_ascii=False, allow_nan=False)
            if self.save_run_logs:
                self._trace_path.parent.mkdir(parents=True, exist_ok=True)
                with self._trace_path.open("a", encoding="utf-8") as stream:
                    stream.write(encoded + "\n")
            record = json.loads(encoded)
        except (OSError, TypeError, ValueError) as error:
            raise TraceWriteError(str(error)) from error
        self._sequence += 1
        self._state["trace"].append(record)
        if self.save_run_logs and (is_live_log(record) or event in ACTION_ENDS or event == COMPONENT_TIMING_SUMMARY):
            # 日志目录可直接交给用户查看，避免复制输入参数、原始按键和完整运行状态。
            result = record.get("result")
            status = result.get("status", "") if isinstance(result, dict) else ""
            severity = "error" if event.endswith("_failed") else str(record.get("level", "info")).lower()
            level = {"error": logging.ERROR, "warning": logging.WARNING}.get(severity, logging.INFO)
            message = record.get("message", "")
            if event == "run_finished" and isinstance(result, dict):
                message = result.get("failure_message") or result.get("reason") or message
            logging.getLogger("lalc.run").log(
                level, "Run #%s [%s] %s %s %s", record["run_id"], event,
                record.get("logical_name") or record.get("action", ""), status, message)
        if event == "component_log" or event in ACTION_ENDS:
            self._mcp_logs.append(record)
        if is_live_log(record):
            if len(self._live_logs) == LIVE_LOG_LIMIT:
                self._live_logs_trimmed = True
            self._live_logs.append(record)
        if self._ledger is not None:
            if event == "component_started" and fields.get("role") == "task_workflow":
                self._ledger.item_index = sum(r["workflow_kind"] == "task" for r in self._ledger.records)
            self._ledger.observe(record)
        self._changed_locked()

    def _loaded_manifest(self, manifest_id: str | None) -> LoadedManifest:
        if manifest_id is not None:
            result = self.manifest_manager.load(manifest_id)
            if result.loaded is None:
                message = "; ".join(error.message for error in result.errors)
                raise StartError("manifest_unavailable", message, errors=result.errors)
            return result.loaded
        result = self.manifest_manager.load_default()
        if result.loaded is None:
            message = "; ".join(error.message for error in result.errors) or "No Default Manifest."
            raise StartError("default_manifest_unavailable", message, errors=result.errors)
        return result.loaded

    def maintain_logs(self):
        """启动及跨日空闲时清理，忙碌则留待下一次检查。"""
        today = datetime.now().date()
        if getattr(self, "_logs_checked", None) == today:
            return
        from .data_maintenance import DataMaintenance
        try:
            DataMaintenance(self).expire_local_logs(today)
        except StartError:
            return
        except Exception:
            self.logger.warning("Daily log cleanup failed", exc_info=True)
            return
        self._logs_checked = today

    def _allocate_run_id(self) -> int:
        """为正式执行从共享编号序列预留一个 Run ID。"""
        from .run_log_sharing import reserve_run_ids, run_id_lock

        try:
            with run_id_lock(self.data_root):
                return reserve_run_ids(self.data_root).start
        except (OSError, ValueError) as error:
            raise StartError("run_id_allocation_failed", str(error)) from error

    def _changed_locked(self) -> None:
        """仅通知状态已变；消费者自行合并读取，锁内不复制历史或调用 GUI。"""
        self._state["activity"] = self._activity
        self._condition.notify_all()
        callback = self.on_change
        if callback is None:
            return
        try:
            callback()
        except Exception:
            self.logger.exception("Application state callback failed")


def _manifest_snapshot(manifest: LoadedManifest) -> LoadedManifest:
    """复制 Manifest 映射，同时复用按内容寻址且不可变的已加载 Component。"""

    return LoadedManifest(
        deepcopy(manifest.manifest),
        dict(manifest.components),
        dict(manifest.recovery_rules),
    )


def default_data_root() -> Path:
    if sys.platform == "win32":
        import os

        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "LALC"
    return Path.home() / ".local" / "share" / "LALC"


def default_candidate_root(data_root: Path) -> Path:
    """成品草稿随用户数据保存，源码开发仍使用当前项目；不迁移旧草稿。"""
    return Path(data_root) / "candidate" if getattr(sys, "frozen", False) else Path.cwd() / "candidate"
