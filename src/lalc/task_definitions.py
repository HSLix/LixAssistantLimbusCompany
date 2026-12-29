"""页面与 Plan 共用的任务声明校验。"""
from copy import deepcopy


def validate_tasks(tasks):
    """校验任务声明；ID 全局唯一性由注册检查负责。"""
    if type(tasks) is not list:
        raise ValueError("TASKS 必须为列表。")
    ids = set()
    for task in tasks:
        if (type(task) is not dict or not {"id", "name", "show_task_count"} <= task.keys()
                or task.keys() - {"id", "name", "show_task_count", "names"}
                or any(type(task[key]) is not str or not task[key].strip() for key in ("id", "name"))
                or type(task["show_task_count"]) is not bool):
            raise ValueError("TASKS 项必须声明 id、name 和布尔 show_task_count。")
        names = task.get("names", {})
        if (type(names) is not dict or any(key not in {"zh_CN", "en_US"} or
                type(value) is not str or not value.strip() for key, value in names.items())):
            raise ValueError("TASKS names 必须为中英文非空名称映射。")
        if task["id"] in ids:
            raise ValueError("TASKS 任务 ID 重复。")
        ids.add(task["id"])
    return deepcopy(tasks)
