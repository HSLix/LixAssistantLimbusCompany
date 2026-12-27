"""仅处理当前用户的交互式登录计划任务，按完整路径恢复。"""

from contextlib import contextmanager
import ctypes
import hashlib
import os
from pathlib import PureWindowsPath
from xml.etree import ElementTree as ET

PREFIX = "user:Task:"
RECOVERY = r"Software\LALC\ChildDesktop\PendingRestore\Tasks"


@contextmanager
def scheduler():
    """扫描线程和超时恢复线程分别初始化 COM，不跨线程共享接口。"""
    import comtypes.client
    comtypes.CoInitialize()
    try:
        service = comtypes.client.CreateObject("Schedule.Service", dynamic=True)
        service.Connect()
        yield service.GetFolder("\\")
    except ctypes.COMError as exc:
        raise OSError("无法访问登录计划任务，请检查任务计划程序及当前账号权限。") from exc
    finally:
        comtypes.CoUninitialize()


def eligible(task):
    """排除系统目录、其他账户、提权任务、混合触发器及多动作任务。"""
    path = task.Path.casefold()
    if path.startswith(("\\microsoft\\", "\\lalc-child-")):
        return False
    definition = task.Definition
    principal = definition.Principal
    user = os.environ["USERNAME"].casefold()
    accounts = {user, *(os.environ.get(k, "").casefold() + "\\" + user
                        for k in ("USERDOMAIN", "COMPUTERNAME"))}
    if (principal.LogonType != 3 or principal.RunLevel != 0 or
            principal.UserId.casefold() not in accounts or definition.Settings.Hidden):
        return False
    triggers, actions = definition.Triggers, definition.Actions
    if triggers.Count != 1 or actions.Count != 1:
        return False
    trigger, action = triggers.Item(1), actions.Item(1)
    if (trigger.Type != 9 or not trigger.Enabled or action.Type != 0 or
            (trigger.UserId or "").casefold() not in accounts | {""}):
        return False
    exe = PureWindowsPath(os.path.expandvars(action.Path.strip('"')))
    return (exe.is_absolute() and exe.suffix.lower() == ".exe"
            and not exe.is_relative_to(os.environ["SystemRoot"])
            and not any(s in (path + str(exe).casefold()) for s in (
                "securityhealth", "defender", "antivirus", "kaspersky", "avpui",
                "endpoint security", "secure client", "msmpeng", "malwarebytes")))


def discover():
    """仅在设置页枚举，跳过不可访问的任务和目录。"""
    from .child_login import StartupItem
    entries = {}
    with scheduler() as root:
        folders = [root]
        while folders:
            folder = folders.pop()
            try:
                folders.extend(f for f in folder.GetFolders(0)
                               if f.Path.casefold() != "\\microsoft")
                for task in folder.GetTasks(0):
                    try:
                        if eligible(task):
                            item = StartupItem("user", "Task", task.Path,
                                               "已启用" if task.Enabled else "已禁用")
                            entries[item.uid] = item
                    except (OSError, ctypes.COMError, AttributeError):
                        continue
            except (OSError, ctypes.COMError):
                if folder is root:
                    raise
    return entries


def fingerprint(task):
    """仅忽略任务总开关，防止恢复时启用同名但已被替换的任务。"""
    xml = ET.fromstring(task.Xml)
    settings = xml.find("{*}Settings")
    if settings is not None:
        for node in settings.findall("{*}Enabled"):
            settings.remove(node)
    return hashlib.sha256(ET.tostring(xml)).digest()


def lookup(root, path):
    """任务被卸载时忽略，其他错误交给调用方处理。"""
    folder, _, name = path.rpartition("\\")
    try:
        return root.GetFolder(folder or "\\").GetTask(name)
    except (OSError, ctypes.COMError) as exc:
        if (exc.args[0] & 0xffff) in (2, 3):
            return None
        raise


def suspend(paths):
    """只查询勾选的任务，先持久化恢复记录再停用。"""
    import winreg
    if not paths:
        return
    with scheduler() as root, winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, RECOVERY, 0, winreg.KEY_SET_VALUE) as backup:
        for path in paths:
            task = lookup(root, path)
            if task is None or not task.Enabled or not eligible(task):
                continue
            winreg.SetValueEx(backup, task.Path, 0, winreg.REG_BINARY, fingerprint(task))
            task.Enabled = False


def restore():
    """正常结束或下次启动时恢复，失败记录保留供重试。"""
    import winreg
    from .child_login import values
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RECOVERY) as key:
            pending = values(key)
    except FileNotFoundError:
        return
    if not pending:
        return
    errors = []
    with scheduler() as root, winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RECOVERY, 0, winreg.KEY_SET_VALUE) as backup:
        for path, saved, kind in pending:
            if kind != winreg.REG_BINARY or len(saved) != 32:
                continue
            try:
                task = lookup(root, path)
                if task is not None and not task.Enabled and eligible(task) and fingerprint(task) == saved:
                    task.Enabled = True
                winreg.DeleteValue(backup, path)
            except (OSError, ctypes.COMError) as exc:
                errors.append(exc)
    if errors:
        raise OSError("部分登录计划任务未能恢复，请检查任务计划程序。") from errors[0]
