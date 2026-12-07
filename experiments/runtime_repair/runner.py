"""串行运行独立评测，按单元恢复环境并持久化每次尝试。"""

from dataclasses import replace
from itertools import chain
from pathlib import Path
from threading import Event, Lock
from time import monotonic
from types import SimpleNamespace
from uuid import UUID

from lalc.agent_log import read_events
from lalc.agent_metrics import summarize_agent_events
from lalc.agent_policy import RunAgentPolicy
from lalc.agent_settings import load_settings, resolve_key, settings_document
from lalc.application import ApplicationService
from lalc.process_lock import ProcessLock
from lalc.run_logs import trace_records
from lalc.user_pages import UserSettings

from .batch import CONDITIONS, GAME_SKILL, SKILL_GROUP, load_attempts, load_plan, record_attempt, schedule
from .snapshot import _files, _restore_snapshot, _snapshot_index


REQUEST_LIMIT = 100
RETRYABLE = {"pending", "running", "interrupted", "environment_failed", "recovery_failed"}


class BatchStopped(Exception):
    """记录停批原因并保留现场。"""

    def __init__(self, outcome, message):
        super().__init__(message)
        self.outcome = outcome


def condition_policy(policy, condition):
    """五种条件共享历史隔离，仅改变两组 Skills 和知识库。"""
    workflow, game, knowledge = CONDITIONS[condition]
    excluded = (() if workflow else SKILL_GROUP) + (() if game else (GAME_SKILL,))
    return replace(policy, isolated=True, excluded_skills=frozenset(excluded), options={
        **policy.options, "manifest_reference_enabled": False, "history_enabled": False,
        "other_run_logs_enabled": False, "knowledge_enabled": knowledge,
    })


def _success(result, task=None):
    """Plan 已结束且任务均成功；评测还必须实际调用镜牢任务。"""
    return (result.get("status") == "completed" and result.get("all_tasks_succeeded") is True
            and (task is None or any(item["task"] == task for item in result.get("items", ()))))


def _sessions(records):
    """从父 Run 的介入事件取得规范的 Session ID。"""
    return list(dict.fromkeys(
        str(UUID(record["session_id"])) for record in records if record["event"] == "agent_invoked"))


class EvaluationRunner:
    """同一批次一次只操作一个游戏；停止后从单元起点重新运行。"""

    def __init__(self, root, data_root, progress=lambda _message: None):
        self.root = Path(root)
        self.data_root = Path(data_root)
        self.progress = progress
        self.cancelled = Event()
        self.launch_lock = Lock()
        self.service = None

    def stop(self):
        """阻止后续启动，并将停止请求交给当前正式 Run。"""
        self.cancelled.set()
        with self.launch_lock:
            if self.service is not None:
                self.service.stop()

    def _checkpoint(self):
        if self.cancelled.is_set():
            raise BatchStopped("interrupted", "已停止。再次继续时会从当前单元的原始故障版开始。")

    def run(self, selected=None):
        """继续待跑单元，或单独重跑选中的单元。"""
        with ProcessLock("game") as game_lock:
            plan = load_plan(self.root)
            attempts = load_attempts(self.root)
            order = schedule(plan)
            if selected is not None and selected not in order:
                raise ValueError("未知的评测单元。")
            targets = [selected] if selected is not None else [
                cell for cell in order if not (history := attempts.get(":".join(cell)))
                or history[-1].get("outcome", "pending") in RETRYABLE]
            if not targets:
                return "批次已完成。可选择表格中的单元单独重跑。"
            self.snapshot_files = _snapshot_index(self.root)["files"]
            if self.cancelled.is_set():
                return "已停止。"
            self.service = ApplicationService(self.data_root, _batch_game_lock=game_lock)
            try:
                return self._run_targets(plan, targets, attempts)
            finally:
                self.service.shutdown()
                with self.launch_lock:
                    self.service = None

    def _run_targets(self, plan, targets, attempts):
        cases = {item["id"]: item["manifest_id"] for item in plan["cases"]}
        self.recovery_id = plan["recovery_manifest_id"]
        baseline = self.service._loaded_manifest(plan["baseline_manifest_id"])
        tasks = [name for name, component in baseline.components.items() if component.role == "task_workflow"]
        mirror_tasks = [name for name in tasks if name == "task.mirror_roundtrip"] or tasks
        if len(mirror_tasks) != 1:
            raise ValueError("无法确定基线中用于验收的镜牢任务。")
        self.mirror_task = mirror_tasks[0]
        for identity in dict.fromkeys((baseline.manifest_id, self.recovery_id, *(cases[case] for case, _ in targets))):
            manifest = baseline if identity == baseline.manifest_id else self.service._loaded_manifest(identity)
            if sum(component.role == "automation_plan" for component in manifest.components.values()) != 1:
                raise ValueError(f"评测 Manifest 必须有且只有一个 Plan：{identity}")
            if identity != self.recovery_id and self.mirror_task not in manifest.components:
                raise ValueError(f"评测 Manifest 缺少镜牢任务 {self.mirror_task}：{identity}")

        settings = load_settings(self.data_root, {"max_requests": REQUEST_LIMIT}, side="user")
        key = resolve_key(SimpleNamespace(ask_api_key=False), settings, self.data_root)
        options = settings_document(self.data_root)
        self.recovery_policy = RunAgentPolicy(True, settings, key, {**options, "runtime_feedback_enabled": False,
                                               "manifest_reference_enabled": True, "history_enabled": True,
                                               "other_run_logs_enabled": True, "knowledge_enabled": True})
        self.saved = UserSettings(self.data_root).value
        for index, (case, condition) in enumerate(targets):
            try:
                self._checkpoint()
            except BatchStopped as error:
                return str(error)
            prior = attempts.get(f"{case}:{condition}", [])
            if prior and prior[-1].get("outcome") == "running":
                record_attempt(self.root, case, condition, {"outcome": "interrupted"}, current=len(prior))
            number = record_attempt(self.root, case, condition, {
                "outcome": "running", "budget": REQUEST_LIMIT,
                "model": settings["model"], "provider": settings["provider"],
            })

            def save(**fields):
                record_attempt(self.root, case, condition, fields, current=number)

            try:
                if index == 0:
                    self._restore(save, "resources_before")
                    self._recover(save, "recovery_before")
                    self._restore(save, "resources_after_preparation")
                policy = condition_policy(self.recovery_policy, condition)
                self._cell(case, condition, cases[case], policy, save)
            except BatchStopped as error:
                save(outcome=error.outcome, error=str(error))
                return f"{case} · {condition}：{error}"
            except Exception as error:
                save(outcome="environment_failed", error=str(error))
                raise
        return f"已完成 {len(targets)} 个单元。页面进度可查看截图序列。"

    def _cell(self, case, condition, manifest_id, policy, save):
        self.progress(f"{case} · {condition}：运行中修复")
        state, result, metrics, sessions, elapsed = self._run_plan(manifest_id, policy, save, "repair")
        final = state["working_manifest_id"]
        save(final_manifest_id=final, repair_seconds=elapsed, metrics=metrics, repair_sessions=sessions)
        self._check_run(state, result)
        outcome = "repair_failed"
        if _success(result, self.mirror_task):
            if final != manifest_id and sessions:
                self.progress(f"{case} · {condition}：复位并独立重跑")
                self._recover(save, "recovery_before_verify")
                state, result, _, _, elapsed = self._run_plan(final, replace(policy, enabled=False), save, "verify")
                save(verify_seconds=elapsed)
                self._check_run(state, result)
                outcome = "independent_completed" if _success(result, self.mirror_task) else "independent_failed"
            elif not sessions:
                outcome = "repair_not_triggered"
        self.progress(f"{case} · {condition}：复位并归档资源")
        self._recover(save, "recovery_after")
        self._restore(save, "resource_archive")
        save(outcome=outcome, phase="finished")

    def _recover(self, save, phase):
        state, result, metrics, sessions, elapsed = self._run_plan(self.recovery_id, self.recovery_policy, save, phase)
        save(**{phase: {"manifest_id": state["working_manifest_id"], "metrics": metrics,
                       "sessions": sessions, "seconds": elapsed}})
        self._check_run(state, result)
        if not _success(result):
            raise BatchStopped("recovery_failed", "恢复未确认回到主菜单，已停批并保留现场。")

    def _restore(self, save, phase):
        self._checkpoint()
        save(phase=phase)
        links = set()
        actual = _files(self.data_root, excluded_links=links)
        if links or actual != self.snapshot_files:
            archive = _restore_snapshot(self.root, self.data_root, expected=self.snapshot_files)
            if archive is not None:
                save(**{phase: archive.relative_to(self.root).as_posix()})

    def _run_plan(self, manifest_id, policy, save, phase):
        save(phase=phase)
        started = monotonic()
        with self.launch_lock:
            self._checkpoint()
            run_id = self.service.start_plan(manifest_id=manifest_id, _agent_policy=policy, use_saved_config=False,
                                             task_repetitions={name: task["count"] if task["enabled"] else 0
                                                               for name, task in self.saved["tasks"].items()},
                                             settings=self.saved["pages"])
        save(**{f"{phase}_run_id": run_id})
        state = self.service.wait_for_run(run_id)
        records = [record for record in trace_records(self.data_root, run_id) if record is not None
                   and record.get("event") in {"agent_invoked", "runtime_agent_result", "recovery_choice_failed"}]
        sessions = _sessions(records)
        save(**{f"{phase}_sessions": sessions})
        result = state["result"]
        for record in records:
            reply = record.get("result", {})
            if record["event"] == "recovery_choice_failed":
                result = {**result, "environment_failure": True, "failure_message": record.get("failure_message")}
            elif reply.get("status") == "incomplete" and reply.get("reason") not in {"request_limit", "output_limit"}:
                result = {**result, "environment_failure": True,
                          "failure_message": reply.get("error") or reply.get("reason")}
        rows = chain.from_iterable(read_events(self.data_root / "developer-sessions" / identity / "log" / "events.jsonl")
                                   for identity in sessions)
        metrics = summarize_agent_events(rows)
        return state, result, metrics, sessions, round(monotonic() - started, 3)

    def _check_run(self, state, result):
        self._checkpoint()
        reason = result.get("reason") or result.get("failure_code")
        if reason == "user_cancelled":
            raise BatchStopped("interrupted", "Run 已停止，保留本次记录。")
        if (result.get("fatal") or result.get("environment_failure") or
                reason in {"trace_write_failed", "ledger_write_failed", "working_manifest_write_failed"}):
            raise BatchStopped("environment_failed", f"Run {state['run_id']} 环境故障："
                               f"{result.get('failure_message') or reason}。已停批。")
