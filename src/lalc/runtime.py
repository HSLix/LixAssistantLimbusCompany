from __future__ import annotations

import hashlib
import inspect
import json
import math
import threading
import time
import traceback
import types
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Literal, Union, get_args, get_origin, get_type_hints

from .actions import ACTION_ACCESS, ASSET_MATCH_ACTIONS, START_GAME_ACTION
from .run_context import RunContext as RunContext, RunState as RunState

if TYPE_CHECKING:
    from .manifest import LoadedComponent, LoadedManifest, ManifestManager
    from .page_resources import PageJsonResources


class UserInterruption(Exception):
    """用户控制信号；保留取消、暂停或接管意图，不进入任务恢复。"""

    def __init__(
        self, message: str = "Run cancelled by user.", *,
        reason: Literal["cancel", "pause", "takeover", "focus"] = "cancel",
    ) -> None:
        super().__init__(message)
        self.reason = reason


class InputValidationError(ValueError):
    """调用参数不能满足已发布的 Python 类型契约。"""


class OutputValidationError(ValueError):
    """Component 返回值不能满足其声明的结果契约。"""


class TraceWriteError(RuntimeError):
    """Trace 持久化失败；继续执行会丢失必要证据。"""
    code = "trace_write_failed"


class WorkingManifestWriteError(TraceWriteError):
    """Working Manifest 持久化失败；禁止继续执行新 Component。"""
    code = "working_manifest_write_failed"


class ExecutionFailure(RuntimeError):
    """Executor 已分类的运行失败。"""

    def __init__(self, code: str, message: str | None = None, *, cause: Exception | None = None) -> None:
        if message is None:
            code, message = "execution_failed", code
        super().__init__(message)
        self.code = code
        if cause is not None:
            self.__cause__ = cause


class RecoveryTerminated(ExecutionFailure):
    """下层恢复已结束；穿过调用者时不得再当成外层自身调度失败。"""


class EnvironmentFailure(ExecutionFailure):
    """游戏环境无法继续；不得降为可继续的 Task 失败。"""


class GameWindowUnavailable(EnvironmentFailure):
    """目标窗口缺失，可由 Manifest 专用规则恢复。"""


class GameProcessExited(GameWindowUnavailable):
    """输入会话已确认原游戏进程退出，可由内置规则恢复当前 Step。"""

    def __init__(self) -> None:
        super().__init__("game_process_exited", "Limbus Company process exited.")


class InputReleaseFailure(EnvironmentFailure):
    """无法确认输入释放，必须终止整个 Run，不能再恢复控制。"""

    def __init__(self, message: str) -> None:
        super().__init__("input_release_failed", message)


def _mark_role(function: Callable[..., Any], role: str) -> Callable[..., Any]:
    function.__lalc_role__ = role
    return function


def automation_plan(function: Callable[..., Any]) -> Callable[..., Any]:
    """标记 Manifest 唯一的正式 Python 调度入口。"""
    return _mark_role(function, "automation_plan")


def task_workflow(function: Callable[..., Any]) -> Callable[..., Any]:
    return _mark_role(function, "task_workflow")


def sub_workflow(function: Callable[..., Any]) -> Callable[..., Any]:
    return _mark_role(function, "sub_workflow")


def step(function: Callable[..., Any]) -> Callable[..., Any]:
    return _mark_role(function, "step")


class RunGate:
    """在 Component 与 Trusted Action 边界实施协作式暂停和取消。"""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._paused = False
        self._stopped = False

    def checkpoint(self) -> None:
        with self._condition:
            self._condition.wait_for(lambda: not self._paused or self._stopped)
            if self._stopped:
                raise UserInterruption

    def pause(self) -> bool:
        with self._condition:
            if self._stopped or self._paused:
                return False
            self._paused = True
            return True

    def resume(self) -> bool:
        with self._condition:
            if self._stopped or not self._paused:
                return False
            self._paused = False
            self._condition.notify_all()
            return True

    def stop(self) -> bool:
        with self._condition:
            if self._stopped:
                return False
            self._stopped = True
            self._paused = False
            self._condition.notify_all()
            return True

    @property
    def paused(self) -> bool:
        with self._condition:
            return self._paused

    @property
    def stopped(self) -> bool:
        with self._condition:
            return self._stopped


@dataclass(frozen=True)
class _Frame:
    logical_name: str
    component_id: str
    role: str
    phase: str
    call_id: int


class WorkflowExecutor:
    """同步执行 Component；各入口处理自身失败，共享一次 Run 的状态。"""

    def __init__(
        self,
        manifest: LoadedManifest,
        gate: RunGate,
        emit: Callable[[str, dict[str, Any]], None],
        *,
        capture_screen: Callable[..., dict[str, Any]] | None = None,
        control_input: Callable[[str, dict[str, Any]], None] | None = None,
        check_input: Callable[[], None] | None = None,
        game_process_exited: Callable[[], bool] | None = None,
        prepare_resume: Callable[[bool], None] | None = None,
        manifest_manager: ManifestManager | None = None,
        choose_manifest: Callable[[str, str, tuple[str, ...]], str | None] | None = None,
        select_manifest: Callable[[LoadedManifest], None] | None = None,
        game_language: str = "en",
        match_asset: Callable[..., Any] | None = None,
        color_ratio: Callable[..., float] | None = None,
        ocr: Callable[..., dict[str, Any]] | None = None,
        crop_asset: Callable[..., dict[str, Any]] | None = None,
        stage_asset_crop: Callable[[dict[str, int]], str] | None = None,
        finish_asset_crop: Callable[..., dict[str, Any] | None] | None = None,
        asset_metadata: Callable[..., dict[str, Any]] | None = None,
        save_screenshot: Callable[[], dict[str, Any]] | None = None,
        debug_screenshot: Callable[[], dict[str, Any]] | None = None,
        observation_evidence: Callable[[], dict[str, Any]] | None = None,
        task_finished: Callable[[dict[str, Any], dict[str, Any], float], None] | None = None,
        run_state: RunState | None = None,
        page_resources: PageJsonResources | None = None,
        recovery_limit: int = 10,
        repair: Callable[[dict[str, Any]], str | dict | None] | None = None,
    ) -> None:
        self.task_results: list[dict[str, Any]] = []
        self.component_timings: dict[str, tuple[int, int]] = {}
        self.task_finished = task_finished
        self.manifest = manifest
        self.gate = gate
        self.emit = emit
        self._save_screenshot = save_screenshot
        self._debug_screenshot = debug_screenshot
        self._observation_evidence = observation_evidence
        self._capture_screen = capture_screen
        self._control_input = control_input
        self._check_input = check_input
        self._game_process_exited = game_process_exited
        self.run_state = run_state if run_state is not None else RunState()
        self._page_resources = page_resources
        self.recovery_limit = recovery_limit
        self.repair = repair
        self._recovery_key: int | None = None
        self._prepare_resume = prepare_resume
        self._active_action: str | None = None
        self.context = RunContext(self)
        self._frames: list[_Frame] = []
        self._next_call_id = 1
        self._root_call_id: int | None = None
        self.manifest_manager = manifest_manager
        self.choose_manifest = choose_manifest
        self.select_manifest = select_manifest
        self.game_language = game_language
        self._match_asset = match_asset
        self._color_ratio = color_ratio
        self._ocr = ocr
        self._crop_asset = crop_asset
        self._stage_asset_crop = stage_asset_crop
        self._finish_asset_crop = finish_asset_crop
        self._asset_metadata = asset_metadata
        self.attempted_manifest_ids = [manifest.manifest_id]
        self._game_window_recovered = False

    @staticmethod
    def prepare_inputs(component: LoadedComponent, arguments: dict[str, Any]) -> dict[str, Any]:
        """绑定默认值并按 execute 注解生成独立的 JSON 输入副本。"""

        return _bind_and_normalize(component.module.execute, arguments)

    def run(
        self, logical_name: str, component: LoadedComponent, inputs: dict[str, Any]
    ) -> dict[str, Any]:
        """执行一个直接入口，并把所有终止归一为公开 Run Result。"""

        self._root_call_id = None
        try:
            output = self._invoke_entry(logical_name, component, inputs, None)
            return {
                "status": "success",
                "logical_name": logical_name,
                "component_id": component.component_id,
                "role": component.role,
                "output": _json_copy(output),
            }
        except UserInterruption as error:
            if error.reason != "cancel":
                raise
            return self._failure(logical_name, component, "user_cancelled", "Run cancelled by user.")
        except OutputValidationError as error:
            return {**self._failure(logical_name, component, "invalid_output", str(error)), **_exception_fields(error)}
        except ExecutionFailure as error:
            return {**self._failure(logical_name, component, error.code, str(error)), **_exception_fields(error)}
        except TraceWriteError:
            raise
        except Exception as error:
            return {**self._failure(logical_name, component, "execution_failed", str(error)), **_exception_fields(error)}

    @staticmethod
    def _failure(
        logical_name: str,
        component: LoadedComponent | None,
        code: str,
        message: str,
    ) -> dict[str, Any]:
        return {
            "status": "failure",
            "logical_name": logical_name,
            "component_id": component.component_id if component else None,
            "role": component.role if component else "task_workflow",
            "failure_code": code,
            "failure_message": message,
        }

    def call(self, logical_name: str, arguments: dict[str, Any]) -> Any:
        """从当前 Task/Subworkflow 帧调用一个合法的 Subworkflow 或 Step。"""

        if not self._frames or self._frames[-1].phase != "execute":
            raise ExecutionFailure("execution_failed", "ctx.call is unavailable outside execute().")
        caller = self._frames[-1]
        if caller.role == "automation_plan":
            return self._call_task(logical_name, arguments, caller.call_id)
        if caller.role not in {"task_workflow", "sub_workflow"}:
            raise ExecutionFailure("execution_failed", f"{caller.role} cannot call a Component.")
        component = self.manifest.components.get(logical_name)
        if component is None:
            raise ExecutionFailure("execution_failed", f"Unknown Component: {logical_name}")
        if component.role not in {"sub_workflow", "step"} or (
            caller.role == "sub_workflow" and component.role != "step"
        ):
            raise ExecutionFailure("execution_failed", f"Illegal Component target role: {component.role}")
        return self._invoke_entry(logical_name, component, arguments, caller.call_id)

    def condition(self, logical_name: str, arguments: dict[str, Any]) -> Any:
        """按当前 Working Manifest 查询观察函数，异常交给实际调用方。"""

        self.gate.checkpoint()
        caller = self._frames[-1] if self._frames else None
        if caller is None or caller.role not in {"task_workflow", "sub_workflow", "step"} or (
            caller.phase not in {"execute", "condition"}
        ):
            raise ExecutionFailure("execution_failed", "ctx.condition is unavailable in this call phase.")
        component = self.manifest.components.get(logical_name)
        function = getattr(component.module, "condition", None) if component else None
        if component is None or component.role not in {"sub_workflow", "step"} or not callable(function):
            raise ExecutionFailure("execution_failed", f"Component has no public condition: {logical_name}")
        active = [frame.logical_name for frame in self._frames if frame.phase == "condition"]
        if logical_name in active:
            cycle = " -> ".join([*active[active.index(logical_name):], logical_name])
            raise ExecutionFailure("condition_cycle", f"Circular condition call: {cycle}")

        inputs = _bind_and_normalize(function, arguments)
        identity = {
            "call_id": self._allocate_call_id(),
            "parent_call_id": caller.call_id,
            "manifest_id": self.manifest.manifest_id,
            "logical_name": logical_name,
            "component_id": component.component_id,
            "role": component.role,
            "inputs": _json_copy(inputs),
        }

        def invoke() -> Any:
            return _normalize_output(function(self.context, **inputs), get_type_hints(function)["return"])

        return self._invoke(invoke, identity, phase="condition", event="condition", returned="condition_evaluated")

    def _call_task(self, name: str, arguments: dict[str, Any], parent_call_id: int) -> dict[str, Any]:
        """Plan 的 Task 结果边界；环境故障和用户控制信号始终向外传播。"""
        from datetime import UTC, datetime
        self.gate.checkpoint()
        component = self.manifest.components.get(name)
        if component is not None and component.role != "task_workflow":
            component = None
        started = time.monotonic()
        event = {"logical_name": name, "component_id": component.component_id if component else None,
                 "manifest_id": self.manifest.manifest_id, "inputs": _json_copy(arguments),
                 "recorded_at": datetime.now(UTC).isoformat()}
        terminal = None
        next_call_id = self._next_call_id
        try:
            if component is None:
                raise ExecutionFailure("working_manifest_incompatible", f"Task unavailable: {name}")
            output = self._invoke_entry(name, component, arguments, parent_call_id)
            self.gate.checkpoint()
            result = {"status": "success", "output": _json_copy(output)}
        except (UserInterruption, TraceWriteError, EnvironmentFailure) as error:
            if isinstance(error, UserInterruption) and self._next_call_id == next_call_id:
                raise
            terminal = error
            code = "user_cancelled" if isinstance(error, UserInterruption) else error.code
            result = {**self._failure(name, component, code, str(error)), **_exception_fields(error)}
        except Exception as error:
            code = error.code if isinstance(error, ExecutionFailure) else (
                "working_manifest_incompatible" if isinstance(error, InputValidationError) else "execution_failed")
            result = {**self._failure(name, component, code, str(error)), **_exception_fields(error)}
        duration = _duration_ms(started)
        item = {"index": len(self.task_results), "task": name, "inputs": event["inputs"],
                "result": result["status"], "duration_ms": duration, **result}
        # items 的 status 属于 Task；Plan 的遍历状态在应用服务单独汇总。
        self.task_results.append(_json_copy(item))
        event["ended_at"] = datetime.now(UTC).isoformat()
        if self.task_finished is not None:
            self.task_finished(event, result, duration)
        if not isinstance(terminal, TraceWriteError):
            self.emit("plan_item_finished", {"index": item["index"], "task": name, "result": result})
        if terminal is not None:
            raise terminal
        return _json_copy(result)

    def _invoke_step(self, logical_name, component, arguments, parent_call_id):
        """保留手动恢复路径使用的 Step 入口。"""
        return self._invoke_entry(logical_name, component, arguments, parent_call_id)

    def _invoke_entry(self, logical_name, component, arguments, parent_call_id):
        """仅在所属调用边界修复；仍在等待的调用者帧不退出。"""
        call_id = self._next_call_id
        try:
            result = self._invoke_component(logical_name, component, arguments, parent_call_id=parent_call_id)
        except (RecoveryTerminated, TraceWriteError):
            raise
        except UserInterruption as error:
            if error.reason == "cancel" or component.role != "step":
                raise
            try:
                result = self._resume_step(logical_name, self.manifest.components[logical_name],
                                           arguments, parent_call_id, error)
            except GameWindowUnavailable as exited:
                result = self._recover_call(logical_name, component, arguments, parent_call_id, exited, call_id)
        except GameWindowUnavailable as error:
            result = self._recover_call(logical_name, component, arguments, parent_call_id, error, call_id)
        except EnvironmentFailure:
            raise
        except (ExecutionFailure, InputValidationError) as error:
            result = self._recover_call(logical_name, component, arguments, parent_call_id, error, call_id)
        if component.role == "step":
            self.run_state._recovery_count = 0
        return result

    def _recover_game(self, step_name: str, parent_call_id: int | None) -> None:
        """优先执行内置崩溃规则，额度由统一连续恢复计数控制。"""
        fields = {"logical_name": "builtin.game_crash", "role": "recovery_rule",
                  "parent_call_id": parent_call_id, "step": step_name}

        def recover():
            self.log("已确认游戏进程退出，执行内置崩溃恢复。", level="warning")
            self.trusted_action("control.restart_game", {})
            self.log("游戏已重启并重新绑定窗口，重新调用当前 Step。")

        try:
            detected = self._invoke(
                lambda: self._game_process_exited is not None and self._game_process_exited(),
                {**fields, "call_id": self._allocate_call_id()}, phase="detect", event="recovery_rule",
            )
            if not detected:
                raise EnvironmentFailure("game_restart_failed", "Game exit could not be confirmed.")
            self._invoke(recover, {**fields, "call_id": self._allocate_call_id()},
                         phase="recover", event="recovery_rule")
        except (UserInterruption, TraceWriteError, EnvironmentFailure):
            raise
        except Exception as error:
            raise EnvironmentFailure("game_restart_failed", str(error), cause=error) from error
        self.emit("step_reinvocation_started", {"logical_name": step_name, "reason": "game_restart"})

    def recover_sequence_start(self, logical_name: str, component: LoadedComponent) -> None:
        """整条序列只预检一轮普通恢复规则，人工中断后重新观察现场。"""
        if self.run_state.recovery_count >= self.recovery_limit:
            return
        while True:
            self.gate.checkpoint()
            try:
                recovered, problem = self._recover_rules()
                break
            except UserInterruption as error:
                if error.reason == "cancel":
                    raise
                if error.reason != "focus":
                    self._wait_input_resume(logical_name, component, error, recovering=True)
        if problem is not None:
            code = getattr(problem, "code", "sequence_recovery_failed")
            raise EnvironmentFailure(code, str(problem), cause=problem) from problem
        if recovered:
            self.run_state._recovery_count += 1
        self.emit("sequence_recovery_checked", {"logical_name": logical_name, "recovered": recovered})

    def has_game_window_recovery(self) -> bool:
        """当前 Working Manifest 是否登记了游戏窗口恢复。"""
        return any(rule.game_window_recovery for rule in self.manifest.recovery_rules.values())

    def recover_game_window(self, error: GameWindowUnavailable, **fields: Any) -> None:
        """只检测窗口规则，要求唯一匹配并实际完成窗口恢复。"""
        if self.run_state.recovery_count >= self.recovery_limit:
            raise EnvironmentFailure("game_recovery_exhausted", "游戏窗口恢复达到上限。", cause=error) from error
        self.emit("game_window_recovery_started", {**fields, "failure_code": error.code, **_exception_fields(error)})
        self._game_window_recovered = False
        recovered, problem = self._recover_rules(game_window=True)
        if problem is not None:
            code = getattr(problem, "code", "game_start_failed")
            raise EnvironmentFailure(code, str(problem), cause=problem) from problem
        if not recovered:
            raise EnvironmentFailure(error.code, str(error), cause=error) from error
        if not self._game_window_recovered:
            raise EnvironmentFailure("game_start_failed", "窗口恢复规则未建立游戏会话。", cause=error) from error
        self.gate.checkpoint()
        self.run_state._recovery_count += 1
        self.emit("game_window_recovery_returned", fields)

    def _wait_input_resume(
        self, logical_name: str, component: LoadedComponent, error: UserInterruption,
        *, recovering: bool = False,
    ) -> str:
        """接管等空闲，显式暂停等人工，随后恢复调用方。"""

        reason = str(error)
        diagnostic = _exception_fields(error)
        restart_step = component.role == "step" and not recovering
        automatic = error.reason == "takeover"
        while True:
            if not automatic:
                self.gate.pause()
                self.emit("paused_by_user", {
                    "logical_name": logical_name,
                    "description": (
                        inspect.getdoc(component.module.execute) or inspect.getdoc(component.module) or logical_name
                    ) if restart_step else (
                        "恢复规则已中断；继续后重新检测恢复规则。" if recovering else
                        "尚未进入下一 Step；恢复后重新观察并继续 Workflow 调度。"
                    ),
                    "restart_step": restart_step,
                    "reason": reason, **diagnostic,
                })
                self.gate.checkpoint()
            try:
                if self._prepare_resume is None:
                    raise ExecutionFailure("execution_failed", "Input Resume is unavailable.")
                self._prepare_resume(automatic)
            except UserInterruption as pause_error:
                if pause_error.reason == "cancel":
                    raise
                reason = str(pause_error)
                diagnostic = _exception_fields(pause_error)
                automatic = automatic and pause_error.reason == "takeover"
                continue
            except (TraceWriteError, EnvironmentFailure):
                raise
            except Exception as check_error:
                reason = str(check_error)
                diagnostic = _exception_fields(check_error)
                automatic = False
                self.emit("input_resume_rejected", {"logical_name": logical_name, **diagnostic})
                continue
            self.emit("input_resumed", {"logical_name": logical_name, "automatic": automatic})
            return "takeover_idle" if automatic else "manual_resume"

    def _resume_step(
        self, logical_name: str, component: LoadedComponent, inputs: dict[str, Any],
        parent_call_id: int | None, error: UserInterruption,
    ) -> Any:
        """释放后按中断原因重调 Step，保留调用者帧。"""

        while True:
            self.emit("step_interrupted", {"logical_name": logical_name,
                      "component_id": component.component_id, "outcome": "unknown", **_exception_fields(error)})
            focus_loss = error.reason == "focus"
            try:
                if focus_loss:
                    reason = "focus"
                    if self._check_input is not None:
                        self._check_input()
                else:
                    reason = self._wait_input_resume(logical_name, component, error)
            except UserInterruption as next_error:
                if next_error.reason == "cancel":
                    raise
                error = next_error
                continue
            self.emit("step_reinvocation_started", {"logical_name": logical_name,
                      "component_id": component.component_id, "reason": reason})
            try:
                try:
                    result = self._invoke_component(logical_name, component, inputs,
                                                    parent_call_id=parent_call_id)
                except UserInterruption:
                    raise
                except EnvironmentFailure:
                    raise
                except ExecutionFailure as interrupted:
                    self.emit("step_interrupted", {"logical_name": logical_name,
                              "component_id": component.component_id, **_exception_fields(interrupted)})
                    result = self._invoke_step_recovery(logical_name, component, inputs, parent_call_id, interrupted)
            except UserInterruption as next_error:
                if next_error.reason == "cancel":
                    raise
                error = next_error
                continue
            self.emit("step_reinvocation_returned", {"logical_name": logical_name,
                      "component_id": component.component_id, "reason": reason})
            return result

    def _invoke_step_recovery(self, logical_name, component, inputs, parent_call_id, error):
        """手动恢复后普通错误继续使用同一入口恢复流程。"""
        return self._recover_call(logical_name, component, inputs, parent_call_id, error)

    def _recover_call(self, logical_name, original, inputs, parent_call_id, error, call_id=None):
        """规则与 Agent 串行交接；失败尝试不回滚 RunState 或已选择版本。"""
        outermost = self._recovery_key is None
        if outermost:
            self._recovery_key = self._allocate_call_id()
        recheck = False
        must_agent = False
        interrupted_call_id = call_id
        try:
            self.emit("step_interrupted" if original.role == "step" else "workflow_interrupted",
                      {"logical_name": logical_name, "component_id": original.component_id,
                       "recovery_id": self._recovery_key, **_exception_fields(error)})
            while True:
                self.gate.checkpoint()
                execute = False
                target, arguments = logical_name, inputs
                if isinstance(error, GameWindowUnavailable) and self.has_game_window_recovery():
                    self.recover_game_window(error, logical_name=logical_name, failed_call_id=call_id)
                    execute = True
                elif not must_agent and self.run_state.recovery_count < self.recovery_limit:
                    try:
                        if isinstance(error, GameProcessExited):
                            self._recover_game(logical_name, parent_call_id)
                            recovered, problem = True, None
                        else:
                            recovered, problem = self._recover_rules()
                    except UserInterruption as interrupted:
                        if interrupted.reason == "cancel":
                            raise
                        if interrupted.reason != "focus":
                            self._wait_input_resume(logical_name, original, interrupted, recovering=True)
                        continue
                    if recovered:
                        self.run_state._recovery_count += 1
                        execute = True
                    elif problem is None and recheck:
                        execute = True
                    elif problem is not None:
                        error = problem
                if not execute:
                    if self.repair is None and self.choose_manifest is None:
                        self._end_recovery(logical_name, error)
                    if self.repair is None:
                        self.run_state._recovery_count = 0
                    context = {"recovery_id": self._recovery_key, "logical_name": logical_name,
                               "role": original.role, "parent_call_id": parent_call_id,
                               "interrupted_call_id": interrupted_call_id, "failed_call_id": call_id,
                               "inputs": _json_copy(inputs), "manifest_id": self.manifest.manifest_id,
                               "attempted_manifest_ids": list(self.attempted_manifest_ids),
                               **_exception_fields(error)}
                    try:
                        manifest_id = (self.repair(context) if self.repair is not None else
                                       self.choose_manifest(str(error), logical_name, tuple(self.attempted_manifest_ids)))
                    except (UserInterruption, TraceWriteError, EnvironmentFailure):
                        raise
                    except Exception as failure:
                        self.emit("recovery_choice_failed", {"logical_name": logical_name, **_exception_fields(failure)})
                        if isinstance(error, GameProcessExited):
                            raise EnvironmentFailure("game_recovery_exhausted", str(failure), cause=failure) from failure
                        raise RecoveryTerminated("execution_failed", str(failure), cause=failure) from failure
                    if manifest_id is None:
                        self._end_recovery(logical_name, error)
                    decision = manifest_id if isinstance(manifest_id, dict) else {}
                    if decision:
                        manifest_id = decision.get("manifest_id") or self.manifest.manifest_id
                        target = decision.get("logical_name", logical_name)
                        arguments = decision.get("inputs", inputs)
                    direct = decision.get("action") == "return"
                    loaded = self.manifest_manager.load(manifest_id)
                    candidate = loaded.loaded
                    replacement = candidate.components.get(target) if candidate else None
                    if not loaded.ok or not direct and (replacement is None or replacement.role != original.role):
                        error = ExecutionFailure("manifest_selection_rejected", "; ".join(e.message for e in loaded.errors)
                                                 or "恢复目标必须存在且与原组件角色相同。")
                        self.emit("manifest_selection_rejected", {"manifest_id": manifest_id, "reason": str(error)})
                        must_agent = True
                        continue
                    try:
                        if direct:
                            output = self._resume_output(original, decision.get("value"))
                        elif decision:
                            self.prepare_inputs(replacement, arguments)
                    except (InputValidationError, OutputValidationError) as invalid:
                        self.emit("resume_rejected", {"logical_name": target, "reason": str(invalid)})
                        error, must_agent = invalid, True
                        continue
                    self.select_manifest(candidate)
                    self.manifest = candidate
                    if manifest_id not in self.attempted_manifest_ids:
                        self.attempted_manifest_ids.append(manifest_id)
                    self.emit("working_manifest_selected", {"manifest_id": manifest_id,
                              "recovery_id": self._recovery_key})
                    if direct:
                        self.gate.checkpoint()
                        self.emit("agent_returned", {"logical_name": logical_name, "recovery_id": self._recovery_key,
                                                     "manifest_id": manifest_id, "return_value": _trace_value(output)})
                        return output
                    recheck, must_agent = True, False
                    if not decision:
                        continue
                current = self.manifest.components[target]
                fields = {"logical_name": target, "interrupted_entry": logical_name, "component_id": current.component_id,
                          "recovery_id": self._recovery_key, "parent_call_id": parent_call_id,
                          "attempt_call_id": self._next_call_id}
                self.emit("step_reinvocation_started" if current.role == "step" else "workflow_reinvocation_started", fields)
                try:
                    call_id = self._next_call_id
                    result = self._invoke_component(
                        target, current, _json_copy(arguments), parent_call_id=parent_call_id,
                        agent_recheck=recheck and self.repair is not None,
                    )
                    if recheck and self.repair is not None:
                        result = self._resume_output(original, result)
                    self.emit("step_reinvocation_returned" if current.role == "step" else "workflow_reinvocation_returned", fields)
                    if current.role == "step":
                        self.run_state._recovery_count = 0
                    return result
                except (RecoveryTerminated, TraceWriteError):
                    raise
                except UserInterruption as interrupted:
                    if interrupted.reason == "cancel" or current.role != "step":
                        raise
                    try:
                        return self._resume_step(target, current, arguments, parent_call_id, interrupted)
                    except GameWindowUnavailable as exited:
                        error = exited
                except GameWindowUnavailable as interrupted:
                    error = interrupted
                except EnvironmentFailure:
                    raise
                except (ExecutionFailure, InputValidationError, OutputValidationError) as interrupted:
                    error = interrupted
                self.emit("step_reinvocation_failed" if current.role == "step" else "workflow_reinvocation_failed",
                          {**fields, **_exception_fields(error)})
                self.emit("step_interrupted" if current.role == "step" else "workflow_interrupted",
                          {**fields, **_exception_fields(error)})
                must_agent = recheck and self.repair is not None
                recheck = False
        finally:
            if outermost:
                self._recovery_key = None

    @staticmethod
    def _resume_output(original, value):
        """以等待中的旧调用者契约校验交接值，不能只信任新组件的签名。"""
        return _normalize_output(value, get_type_hints(original.module.execute)["return"])

    def _end_recovery(self, logical_name, error):
        """无 Agent 可接续时保留失败归属；重启耗尽终止整个 Run。"""
        if isinstance(error, GameProcessExited):
            raise EnvironmentFailure("game_recovery_exhausted", "重启恢复达到上限且 Agent 无法继续。", cause=error) from error
        if isinstance(error, GameWindowUnavailable):
            raise EnvironmentFailure(error.code, str(error), cause=error) from error
        self._terminate_anomaly(str(error), logical_name)
        code = getattr(error, "code", "working_manifest_incompatible" if isinstance(error, InputValidationError) else "execution_failed")
        raise RecoveryTerminated(code, str(error), cause=error) from error

    def _recover_rules(self, *, game_window: bool = False):
        """完整检测一轮；零匹配不伪称已恢复，多匹配或规则错误交 Agent。"""
        from .ocr import recovery_ocr

        shared_ocr = None

        def global_ocr():
            """在首个需要文字的 detect 调用帧内截图，给每条规则独立副本。"""
            nonlocal shared_ocr
            if shared_ocr is None:
                shared_ocr = recovery_ocr(self.context)
            return deepcopy(shared_ocr)

        matches = []
        for name, rule in sorted(self.manifest.recovery_rules.items()):
            if rule.game_window_recovery != game_window:
                continue
            try:
                matched = self._invoke_recovery_rule(name, rule, "detect", global_ocr)
                if type(matched) is not bool:
                    raise ExecutionFailure(f"Recovery Rule {name} detect did not return bool.")
            except (UserInterruption, TraceWriteError, EnvironmentFailure):
                raise
            except Exception as error:
                return False, error
            if matched:
                matches.append((name, rule))
        if len(matches) > 1:
            return False, ExecutionFailure("recovery_rule_ambiguous", "Multiple Recovery Rules matched: " +
                                           ", ".join(name for name, _ in matches))
        if not matches:
            return False, None
        name, rule = matches[0]
        try:
            result = self._invoke_recovery_rule(name, rule, "recover")
            if result is not None:
                raise ExecutionFailure(f"Recovery Rule {name} recover did not return None.")
            return True, None
        except (UserInterruption, TraceWriteError, EnvironmentFailure):
            raise
        except Exception as error:
            return False, error

    def _invoke_recovery_rule(
        self, name: str, rule: LoadedComponent, phase: str, global_ocr: Callable[[], dict] | None = None,
    ) -> Any:
        def invoke():
            handler = getattr(rule.module, phase)
            if global_ocr is not None and "global_ocr" in inspect.signature(handler).parameters:
                return handler(self.context, global_ocr=global_ocr())
            return handler(self.context)

        self.gate.checkpoint()
        call_id = self._allocate_call_id()
        fields = {"call_id": call_id, "logical_name": name, "component_id": rule.component_id, "manifest_id": self.manifest.manifest_id, "phase": phase}
        fields.update(role="recovery_rule", parent_call_id=self._frames[-1].call_id if self._frames else None)
        with self._time_dispatch(name):
            return self._invoke(invoke, fields, phase=phase, event="recovery_rule")

    @contextmanager
    def _time_dispatch(self, logical_name: str):
        """按逻辑名累计实际进入的调度次数和单调时钟纳秒，覆盖异常退出。"""
        started = time.monotonic_ns()
        try:
            yield
        finally:
            count, total = self.component_timings.get(logical_name, (0, 0))
            self.component_timings[logical_name] = count + 1, total + time.monotonic_ns() - started

    def _terminate_anomaly(self, reason: str, logical_name: str) -> None:
        self.emit("execution_anomaly", {"logical_name": logical_name, "reason": reason})
        self.emit("safe_task_termination", {"logical_name": logical_name, "reason": reason})

    def trusted_action(self, logical_name: str, arguments: dict[str, Any]) -> Any:
        """校验调用角色并执行应用注册的 Trusted Action。"""

        if not self._frames:
            raise ExecutionFailure("execution_failed", "Trusted Action called without a Component frame.")
        if self._active_action is not None:
            raise ExecutionFailure("execution_failed", "Trusted Actions cannot call another Trusted Action.")
        caller = self._frames[-1]
        action = self.manifest_manager.actions.get(logical_name) if self.manifest_manager else None
        if action is None:
            raise ExecutionFailure("execution_failed", f"Unknown Trusted Action: {logical_name}")
        allowed = ACTION_ACCESS.get((caller.role, caller.phase), set())
        rule = self.manifest.recovery_rules.get(caller.logical_name) if caller.role == "recovery_rule" else None
        game_window = rule is not None and rule.game_window_recovery
        if (
            action.classification not in allowed
            or (logical_name == START_GAME_ACTION and not game_window)
            or (game_window and logical_name != START_GAME_ACTION)
        ):
            raise ExecutionFailure(
                "execution_failed",
                f"{caller.role}.{caller.phase} cannot call {action.classification} Trusted Action "
                f"{logical_name!r}; caller={caller.logical_name!r}, component_id={caller.component_id}.",
            )

        owner = next(frame for frame in reversed(self._frames) if frame.phase != "condition")
        self.gate.checkpoint()
        if (self._check_input is not None and logical_name not in {"control.restart_game", START_GAME_ACTION}
                and action.classification != "page_resource"):
            try:
                self._check_input()
            except UserInterruption as error:
                if error.reason == "cancel":
                    raise
                if owner.role in {"recovery_rule", "step"}:
                    raise
                # 没有活动 Step 时保留当前观察调用，不重启已经返回的 Step。
                component = self.manifest.components[owner.logical_name]
                self._wait_input_resume(owner.logical_name, component, error)
        inputs = _bind_and_normalize(action.execute, arguments)
        call_id = self._allocate_call_id()
        fields = {
            "call_id": call_id,
            "parent_call_id": caller.call_id,
            "manifest_id": self.manifest.manifest_id,
            "logical_name": logical_name,
            "role": "trusted_action",
            "classification": action.classification,
            "inputs": _json_copy(inputs),
        }
        return_fields: dict[str, Any] = {}

        def invoke() -> Any:
            self._active_action = action.classification
            try:
                result = action.execute(self.context, **deepcopy(inputs))
                if logical_name == "observe.ocr" and type(result) is dict and "ocr_backend" in result:
                    result = result.copy()
                    return_fields["ocr_backend"] = result.pop("ocr_backend")
                return _normalize_output(result, get_type_hints(
                    action.execute, globalns=action.execute.__globals__
                )["return"])
            finally:
                self._active_action = None

        while True:
            self.gate.checkpoint()
            try:
                if logical_name in {"control.click", "control.drag", "control.scroll"}:
                    fields = {**fields, "debug_image": self._debug_screenshot() if self._debug_screenshot
                              else {"image_unavailable": True}}
                elif logical_name in ASSET_MATCH_ACTIONS or logical_name in {"observe.ocr", "observe.color_ratio", "observe.stage_asset_crop"}:
                    fields = {**fields, "debug_image": self._observation_evidence()
                              if self._observation_evidence else {"image_unavailable": True}}
                if logical_name == START_GAME_ACTION and self._game_window_recovered:
                    raise ExecutionFailure("game_start_failed", "窗口恢复规则只能调用一次游戏启动动作。")
                result = self._invoke(invoke, fields, phase="execute", event="trusted_action",
                                      return_fields=return_fields)
                if logical_name == START_GAME_ACTION:
                    self._game_window_recovered = True
                return result
            except UserInterruption as error:
                if error.reason == "cancel" or owner.role in {"recovery_rule", "step"}:
                    raise
                # 只重做无副作用的观察；在这里等待可保留 Workflow 调用栈。
                component = self.manifest.components[owner.logical_name]
                self._wait_input_resume(owner.logical_name, component, error)
                fields = {**fields, "call_id": self._allocate_call_id()}


    def log(self, message: str, *, level: str = "info", screenshot: bool = False) -> None:
        """校验并统一日志级别，将语义和可选截图引用写入当前调用的 Trace。"""
        if type(message) is not str or type(screenshot) is not bool:
            raise ValueError("log requires a string message and a bool screenshot")
        if type(level) is not str or level.lower() not in {"debug", "info", "warning", "error"}:
            raise ValueError("log level must be debug, info, warning or error (case-insensitive)")
        if not self._frames or self._active_action is not None:
            raise ExecutionFailure("execution_failed", "ctx.log requires a Component invocation")
        self.gate.checkpoint()
        frame = self._frames[-1]
        fields = {"logical_name": frame.logical_name, "component_id": frame.component_id,
                  "call_id": frame.call_id, "role": frame.role, "phase": frame.phase,
                  "manifest_id": self.manifest.manifest_id, "message": message, "level": level.lower()}
        if screenshot:
            if self._save_screenshot is None:
                raise ExecutionFailure("execution_failed", "No current screenshot to attach")
            try:
                fields.update(self._save_screenshot())
            except UserInterruption as error:
                # Workflow 记录证据时也可能发生接管。Step 和恢复规则沿用各自的重入边界。
                owner = next(owner for owner in reversed(self._frames) if owner.phase != "condition")
                if error.reason == "cancel" or owner.role in {"step", "recovery_rule"}:
                    raise
                component = self.manifest.components[owner.logical_name]
                self._wait_input_resume(owner.logical_name, component, error)
                # 恢复时已换帧，不能把恢复后的画面附在先前的日志上。
                fields["screenshot_skipped"] = "input_interrupted"
        self.emit("component_log", fields)

    def _log_trusted_action(self, message: str, *, level: str = "info") -> None:
        """把内置动作的进度写入当前动作的 Trace，供运行日志实时显示。"""
        if self._active_action is None or not self._frames or self._frames[-1].role != "trusted_action":
            raise ExecutionFailure("execution_failed", "Action log requires a Trusted Action invocation")
        frame = self._frames[-1]
        # 取消后的清理日志也需要落盘，取消仍由动作自身处理。
        self.emit("component_log", {
            "logical_name": frame.logical_name, "call_id": frame.call_id, "role": frame.role,
            "phase": frame.phase, "manifest_id": self.manifest.manifest_id, "message": message, "level": level,
        })

    def capture_screen(self, save: bool, *, auto_park_cursor: bool = True) -> dict[str, Any]:
        """将原始像素留在会话中，仅返回可写入 Trace 的信息。"""

        if self._active_action != "observe" or self._capture_screen is None:
            raise ExecutionFailure("execution_failed", "Screenshot capture requires an observe Trusted Action.")
        return self._capture_screen(save, auto_park_cursor=auto_park_cursor)

    def match_asset(self, logical_name: str, options: dict[str, Any]) -> Any:
        if self._active_action != "observe" or self._match_asset is None:
            raise ExecutionFailure("execution_failed", "Asset matching requires an observe Trusted Action.")
        return self._match_asset(logical_name, **options)

    def match_feature(self, logical_name: str, options: dict[str, Any]) -> list[dict[str, Any]]:
        """复用素材观察门禁和正式会话回调，仅切换检测算法。"""
        options = dict(options)
        common = {key: options.pop(key) for key in ("region", "nms", "nms_iou_threshold")}
        return self.match_asset(logical_name, {**common, "_feature_options": options})

    def color_ratio(self, color, region, tolerance) -> float:
        """颜色判断沿用观察动作权限，不向工作流暴露像素。"""
        if self._active_action != "observe" or self._color_ratio is None:
            raise ExecutionFailure("execution_failed", "Color checks require an observe Trusted Action.")
        return self._color_ratio(color, region, tolerance)

    def ocr(self, *, region: dict[str, int] | tuple[float, float, float, float] | None = None, min_score: float = 0.0,
            det_options: dict[str, Any] | None = None) -> dict[str, Any]:
        """保持 OCR 的 observe 权限边界，原始失败交由现有执行路径处理。"""
        if self._active_action != "observe" or self._ocr is None:
            raise ExecutionFailure("execution_failed", "OCR requires an observe Trusted Action.")
        return self._ocr(region=region, min_score=min_score, det_options=det_options)

    def crop_asset(self, logical_name: str, region: dict[str, int], tags: list[str] | None = None) -> dict[str, Any]:
        if self._active_action != "observe" or self._crop_asset is None:
            raise ExecutionFailure("execution_failed", "Asset cropping requires an observe Trusted Action.")
        return self._crop_asset(logical_name, region, tags)

    def stage_asset_crop(self, region: dict[str, int]) -> str:
        if self._active_action != "observe" or self._stage_asset_crop is None:
            raise ExecutionFailure("execution_failed", "Staging a crop requires an observe Trusted Action.")
        return self._stage_asset_crop(region)

    def finish_asset_crop(self, crop_id: str, logical_name: str | None, tags: list[str] | None,
                          initial_alias: str | None = None) -> dict[str, Any] | None:
        if self._active_action != "observe" or self._finish_asset_crop is None:
            raise ExecutionFailure("execution_failed", "Finishing a crop requires an observe Trusted Action.")
        if initial_alias is None:
            return self._finish_asset_crop(crop_id, logical_name, tags)
        return self._finish_asset_crop(crop_id, logical_name, tags, initial_alias)

    def asset_metadata(self, operation: str, *args: str) -> dict[str, Any]:
        if self._active_action != "observe" or self._asset_metadata is None:
            raise ExecutionFailure("execution_failed", "Asset metadata requires an observe Trusted Action.")
        return self._asset_metadata(operation, *args)

    def control_input(self, operation: str, arguments: dict[str, Any]) -> None:
        """原生输入仅允许 control Action；observe Action 只可复用无输入的等待。"""

        allowed = self._active_action == "control" or (self._active_action == "observe" and operation == "wait")
        if not allowed or self._control_input is None:
            raise ExecutionFailure("execution_failed", "Input requires a control Trusted Action.")
        self._control_input(operation, arguments)

    def _invoke_component(
        self,
        logical_name: str,
        component: LoadedComponent,
        arguments: dict[str, Any],
        *,
        parent_call_id: int | None,
        agent_recheck: bool = False,
    ) -> Any:
        self.gate.checkpoint()
        inputs = self.prepare_inputs(component, arguments)
        call_id = self._allocate_call_id()
        if self._root_call_id is None:
            self._root_call_id = call_id
        identity = {
            "call_id": call_id,
            "parent_call_id": parent_call_id,
            "manifest_id": self.manifest.manifest_id,
            "logical_name": logical_name,
            "component_id": component.component_id,
            "role": component.role,
            "inputs": _json_copy(inputs),
        }
        def invoke() -> Any:
            result = component.module.execute(self.context, **_json_copy(inputs))
            if component.role == "step" and self._check_input is not None:
                self._check_input()
            if component.role == "automation_plan":
                self.gate.checkpoint()
                if get_type_hints(component.module.execute)["return"] is Any:
                    try:
                        return _strict_json(result)
                    except (TypeError, ValueError) as error:
                        raise OutputValidationError(str(error)) from error
            return _normalize_output(result, get_type_hints(
                component.module.execute, globalns=component.module.execute.__globals__
            )["return"])

        with self._time_dispatch(logical_name):
            if agent_recheck:
                self.gate.checkpoint()
                self.emit("agent_recheck_started", {
                    "logical_name": logical_name, "manifest_id": self.manifest.manifest_id,
                    "recovery_id": self._recovery_key, "call_id": call_id,
                })
            return self._invoke(invoke, identity, phase="execute", event="component")

    def _invoke(
        self, invoke: Callable[[], Any], fields: dict[str, Any], *,
        phase: str, event: str, returned: str | None = None, return_fields: dict[str, Any] | None = None,
    ) -> Any:
        """统一记录调用、耗时和完整异常；保留已归一错误，只有原始错误需包装。"""

        fields = {"manifest_id": self.manifest.manifest_id, "inputs": {}, **fields, "phase": phase}
        if event == "trusted_action":
            fields = {**fields, "level": "debug"}
        self.emit(f"{event}_started", fields)
        started = time.monotonic()
        self._frames.append(_Frame(
            fields["logical_name"], fields.get("component_id", ""), fields["role"], phase, fields["call_id"],
        ))
        try:
            result = invoke()
            self.emit(returned or f"{event}_returned", {
                **fields, **(return_fields or {}), "return_value": _trace_value(result),
                "duration_ms": _duration_ms(started),
            })
            return result
        except UserInterruption as error:
            self.emit(f"{event}_interrupted", {
                **fields, "reason": error.reason, "message": str(error),
                "duration_ms": _duration_ms(started),
            })
            raise
        except TraceWriteError:
            raise
        except Exception as error:
            from .focused import WindowError
            if isinstance(error, WindowError):
                error = EnvironmentFailure("environment_unavailable", str(error), cause=error)
            self.emit(f"{event}_failed", {
                **fields, **_exception_fields(error), "duration_ms": _duration_ms(started),
            })
            if isinstance(error, ExecutionFailure):
                raise error
            code = "invalid_output" if isinstance(error, OutputValidationError) else "execution_failed"
            raise ExecutionFailure(code, str(error), cause=error) from error
        finally:
            self._frames.pop()

    def _allocate_call_id(self) -> int:
        call_id = self._next_call_id
        self._next_call_id += 1
        return call_id


def _bind_and_normalize(function: Callable[..., Any], arguments: dict[str, Any]) -> dict[str, Any]:
    if type(arguments) is not dict or any(type(name) is not str for name in arguments):
        raise InputValidationError("inputs must be a dictionary with string keys")
    try:
        bound = inspect.signature(function).bind(object(), **arguments)
    except TypeError as error:
        raise InputValidationError(str(error)) from error
    bound.apply_defaults()
    hints = get_type_hints(function, globalns=function.__globals__)
    return {
        name: _normalize_value(value, hints[name], name)
        for name, value in list(bound.arguments.items())[1:]
    }


def _normalize_value(value: Any, annotation: Any, path: str) -> Any:
    """按已校验注解执行严格、递归且无别名的 JSON 规范化。"""

    if annotation is str and type(value) is str:
        return value
    if annotation is bool and type(value) is bool:
        return value
    if annotation is int and type(value) is int:
        return value
    if annotation is float and type(value) in {int, float}:
        normalized = float(value)
        if math.isfinite(normalized):
            return normalized
    if annotation in {None, type(None)} and value is None:
        return None
    if annotation == dict[str, Any] and type(value) is dict:
        try:
            return _strict_json(value)
        except (TypeError, ValueError) as error:
            raise InputValidationError(f"{path}: {error}") from error

    origin = get_origin(annotation)
    arguments = get_args(annotation)
    if origin is Literal:
        for choice in arguments:
            if type(value) is type(choice) and value == choice:
                return value
    elif origin in {types.UnionType, Union}:
        for option in arguments:
            try:
                return _normalize_value(value, option, path)
            except InputValidationError:
                pass
    elif origin is list and type(value) is list:
        return [_normalize_value(item, arguments[0], f"{path}[{index}]") for index, item in enumerate(value)]
    elif origin is tuple and type(value) is tuple and len(value) == len(arguments):
        return tuple(_normalize_value(item, item_type, f"{path}[{index}]")
                     for index, (item, item_type) in enumerate(zip(value, arguments)))
    elif origin is dict and type(value) is dict and all(type(key) is str for key in value):
        return {
            key: _normalize_value(item, arguments[1], f"{path}.{key}")
            for key, item in value.items()
        }
    raise InputValidationError(f"{path} does not match {annotation!r}")


def _normalize_output(value: Any, annotation: Any) -> Any:
    try:
        return _normalize_value(value, annotation, "return")
    except InputValidationError as error:
        raise OutputValidationError(str(error)) from error


def _strict_json(value: Any) -> Any:
    """复制 Plan 混合配置，拒绝非 JSON 类型、循环引用及非有限数值。"""
    json.dumps(value, allow_nan=False)
    def copy(item):
        if item is None or type(item) in {str, bool, int}:
            return item
        if type(item) is float and math.isfinite(item):
            return item
        if type(item) is list:
            return [copy(v) for v in item]
        if type(item) is dict and all(type(k) is str for k in item):
            return {k: copy(v) for k, v in item.items()}
        raise ValueError("settings must contain only JSON values and string object keys")
    return copy(value)


def _json_copy(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError) as error:
        raise OutputValidationError("value is not JSON-compatible") from error


def _trace_value(value: Any) -> Any:
    return _json_copy(value)


def _duration_ms(started: float) -> float:
    return round((time.monotonic() - started) * 1000, 3)


def _exception_fields(error: BaseException) -> dict[str, Any]:
    return {
        "failure_message": str(error),
        "traceback": "".join(traceback.TracebackException.from_exception(error).format(chain=True)),
    }


def sha256_bytes(source: bytes) -> str:
    return hashlib.sha256(source).hexdigest()


def require_json(value: Any, name: str) -> None:
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name}_not_json_compatible") from error


@contextmanager
def staging_directory(parent: Path, *, prefix: str):
    """创建继承父目录权限的提交工作区，退出时清理尚未移出的内容。"""
    from .work_files import WorkDirectory

    with WorkDirectory(dir=parent, prefix=prefix) as directory:
        yield Path(directory)


def atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
