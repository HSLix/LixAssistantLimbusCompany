"""序列定时配置与 Windows 计划任务。任务参数只携带本地序列编号。"""

from datetime import date, datetime, time, timedelta
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4


def valid_id(value):
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{32}", value))


def validate_schedule(config):
    """损坏的定时数据不能隐式开启自动执行或关闭游戏。"""
    try:
        if (not isinstance(config, dict) or not isinstance(config["times"], list)
                or not all(type(config[k]) is bool for k in ("enabled", "wake", "catch_up", "close"))
                or not isinstance(config["days"], list)
                or any(type(d) is not int or d not in range(7) for d in config["days"])):
            raise ValueError
        date.fromisoformat(config["date"])
        occurrences(config, datetime.now())
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("自动触发设置无效") from exc


def occurrences(config, now):
    """每个时刻只生成第一个未来触发点，已过去的指定日期不重放。"""
    kind = config["kind"]
    times = config["times"]
    if kind not in ("daily", "weekly", "date") or not times or len(times) > 48:
        raise ValueError("无效的定时配置")
    if len(set(times)) != len(times):
        raise ValueError("执行时间不能重复")
    if kind == "weekly" and (not config["days"] or any(d not in range(7) for d in config["days"])):
        raise ValueError("请至少选择一天")
    result = []
    for value in sorted(times):
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError("无效的执行时间")
        day = date.fromisoformat(config["date"]) if kind == "date" else now.date()
        point = datetime.combine(day, time.fromisoformat(value))
        if kind == "date":
            if point > now:
                result.append(point)
            continue
        if point <= now:
            point += timedelta(days=1)
        if kind == "weekly":
            point += timedelta(days=min((d - point.weekday()) % 7 for d in config["days"]))
        result.append(point)
    return sorted(result)


def command(identity):
    """成品直接启动自身，源码使用当前环境的无终端 Python。"""
    if not valid_id(identity):
        raise ValueError("无效的序列编号")
    executable = Path(sys.executable)
    args = ["--scheduled-sequence", identity]
    if getattr(sys, "frozen", False):
        cwd = executable.parent
    else:
        executable = executable.with_name("pythonw.exe")
        cwd = Path(__file__).resolve().parents[2]
        args[:0] = ["-m", "lalc"]
    if not executable.is_file():
        raise FileNotFoundError(str(executable))
    return str(executable), subprocess.list2cmdline(args), str(cwd)


def definition(service, user, identity, config, now):
    """一个序列共用一条任务。并发请求由 GUI 去重，常驻实例不阻塞下一次触发。"""
    points = occurrences(config, now)
    if not points:
        raise ValueError("请设置未来的执行时间")
    task = service.NewTask(0)
    task.Principal.UserId = user
    task.Principal.LogonType = 3  # 仅在当前用户已登录时运行
    task.Principal.RunLevel = 1  # 与 GUI 的管理员权限一致
    settings = task.Settings
    settings.MultipleInstances = 0
    settings.ExecutionTimeLimit = "PT0S"
    settings.DisallowStartIfOnBatteries = False
    settings.StopIfGoingOnBatteries = False
    settings.StartWhenAvailable = config["catch_up"]
    settings.WakeToRun = config["wake"]
    for point in points:
        kind = config["kind"]
        trigger = task.Triggers.Create({"date": 1, "daily": 2, "weekly": 3}[kind])
        trigger.StartBoundary = point.isoformat()
        if kind == "weekly":
            trigger.WeeksInterval = 1
            trigger.DaysOfWeek = sum(1 << ((d + 1) % 7) for d in set(config["days"]))
        elif kind == "daily":
            trigger.DaysInterval = 1
        elif config["catch_up"]:
            trigger.EndBoundary = "9999-12-31T23:59:59"
    action = task.Actions.Create(0)
    action.Path, action.Arguments, action.WorkingDirectory = command(identity)
    return task


def register(identity, config):
    """只增改或移除本序列的任务，不保存登录凭据。"""
    import comtypes.client
    if not valid_id(identity):
        raise ValueError("无效的序列编号")
    service = comtypes.client.CreateObject("Schedule.Service", dynamic=True)
    service.Connect()
    folder = service.GetFolder("\\")
    name = "LALC-Sequence-" + identity
    if not config or not config["enabled"]:
        try:
            folder.DeleteTask(name, 0)
        except comtypes.COMError as exc:
            if exc.hresult & 0xffffffff != 0x80070002:
                raise
        return
    user = f"{service.ConnectedDomain}\\{service.ConnectedUser}"
    task = definition(service, user, identity, config, datetime.now())
    folder.RegisterTaskDefinition(name, task, 6, user, None, 3)


def update_schedule(store, index, config):
    """先原子保存序列，系统注册失败时恢复原配置。传入 None 时删除序列。"""
    plans = store.data["plans"]
    plan = plans[index]
    identity = plan.get("schedule_id") or uuid4().hex
    if config is None:
        plans.pop(index)
    else:
        validate_schedule(config)
        plans[index] = dict(plan, schedule_id=identity, schedule=config)
    saved = False
    try:
        store.save()
        saved = True
        if config is not None or plan.get("schedule_id"):
            register(identity, config)
    except Exception:
        if config is None:
            plans.insert(index, plan)
        else:
            plans[index] = plan
        if saved:
            store.save()
        raise
