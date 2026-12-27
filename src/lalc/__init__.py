"""Public API frozen into the LALC application bundle."""

API_VERSION = 1

from .ocr import normalize_match_text, ocr_condition_args, ocr_items_in_region, recovery_ocr
from .run_context import RunContext as RunContext, RunState as RunState
from .runtime import automation_plan, ExecutionFailure, UserInterruption, step, sub_workflow, task_workflow

__all__ = [
    "automation_plan", "API_VERSION", "RunContext", "RunState", "ExecutionFailure", "UserInterruption",
    "api_version", "normalize_match_text", "ocr_condition_args", "ocr_items_in_region", "recovery_ocr",
    "step", "sub_workflow", "task_workflow",
]


def api_version() -> int:
    return API_VERSION
