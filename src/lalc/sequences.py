"""执行序列的持久化、运行快照与每步独立的镜牢轮换资源。"""

from copy import deepcopy
import json

from .page_resources import PageJsonResources
from .runtime import atomic_write_json
from .run_context import RunState


def validate_step(step):
    """校验编辑器保存的参数，不允许从方案注入任意页面设置。"""
    if (type(step) is not dict or not isinstance(step.get("id"), str) or not step["id"]
            or type(step.get("count")) is not int or not 1 <= step["count"] <= 2147483647
            or step.get("difficulty") not in ("normal", "hard")
            or type(step.get("teams")) is not list or not step["teams"]
            or any(type(i) is not int or not 1 <= i <= 40 for i in step["teams"])
            or len(set(step["teams"])) != len(step["teams"])):
        raise ValueError("执行步骤配置无效。")


class Sequences:
    """方案与单个任务分开保存，避免修改已发布的页面或工作流。"""

    def __init__(self, root, *, read_only=False):
        self.read_only = read_only
        self.path = root / "run-sequences.json"
        self.data = {"plans": [], "tasks": {}}
        if not read_only and self.path.exists():
            raw = json.loads(self.path.read_text("utf-8"))
            if type(raw) is not dict or type(raw.get("plans")) is not list or type(raw.get("tasks")) is not dict:
                raise ValueError("执行方案格式错误，原文件保留。")
            scheduled = set()
            for plan in raw["plans"]:
                if (type(plan) is not dict or not isinstance(plan.get("name"), str)
                        or not plan["name"].strip() or type(plan.get("steps")) is not list):
                    raise ValueError("执行方案格式错误，原文件保留。")
                for step in plan["steps"]:
                    validate_step(step)
                if "schedule" in plan or "schedule_id" in plan:
                    from .sequence_schedule import valid_id, validate_schedule
                    identity = plan.get("schedule_id")
                    if not valid_id(identity) or identity in scheduled:
                        raise ValueError("自动触发序列编号无效或重复")
                    validate_schedule(plan.get("schedule"))
                    scheduled.add(identity)
            for key, step in raw["tasks"].items():
                validate_step(step)
                if key != step["id"]:
                    raise ValueError("任务标识不匹配。")
            self.data = raw

    def save(self):
        if self.read_only:
            raise ValueError("无法保存执行方案，请检查 run-sequences.json 后重新加载。原文件已保留。")
        atomic_write_json(self.path, self.data)


def freeze_steps(steps, repetitions, settings, pages):
    """按页面身份映射有限参数；同名任务不合并，网络授权永远不是调度次数。"""
    result = []
    for step in steps:
        validate_step(step)
        key = step["id"]
        if key not in pages or key not in repetitions or key == "limbus.network":
            raise ValueError(f"当前工作流无法执行任务 {key}")
        counts = dict.fromkeys(repetitions, 0)
        counts[key] = step["count"] if pages[key][1] else 1
        config = deepcopy(settings)
        order = None
        page = pages[key][0]
        if key == "mirror" and page == "mirror.settings":
            config.setdefault(page, {})["difficulty"] = step["difficulty"]
            order = list(step["teams"])
        elif key in ("exp", "thread") and page == "luxcavation.settings":
            config.setdefault(page, {})[key + "_team"] = step["teams"][0]
        result.append((RunState(counts, config), order))
    if not result:
        raise ValueError("请先添加执行步骤。")
    return result


class StepResources:
    """限定 team_order 的读写范围，其他资源仍由原页面服务校验和持久化。"""

    def __init__(self, shared, order):
        self.shared = shared
        self.local = PageJsonResources()
        self.local.write_json("mirror.settings", "team_order", {"teams": order})

    def _store(self, page_id, name):
        return self.local if (page_id, name) == ("mirror.settings", "team_order") else self.shared

    def read_json(self, page_id, name):
        return self._store(page_id, name).read_json(page_id, name)

    def write_json(self, page_id, name, value):
        self._store(page_id, name).write_json(page_id, name, value)
