"""子桌面登录选项。密码仅写入当前用户的 Windows 凭据管理器。"""

import ctypes
from ctypes import wintypes as w
from dataclasses import dataclass
from pathlib import Path
import os
import atexit
import threading
import time

TARGET = "LALC/ChildDesktop/localhost"
APPROVAL = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
BACKUP = r"Software\LALC\ChildDesktop\PendingRestore"
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"


class Credential(ctypes.Structure):
    """与 WinCred 的 CREDENTIALW 保持字段布局一致。"""
    _fields_ = [("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR),
                ("Comment", w.LPWSTR), ("LastWritten", w.FILETIME), ("CredentialBlobSize", w.DWORD),
                ("CredentialBlob", ctypes.c_void_p), ("Persist", w.DWORD), ("AttributeCount", w.DWORD),
                ("Attributes", ctypes.c_void_p), ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR)]


def vault(action, username="", password=""):
    """仅访问 LALC 名下的通用凭据。查询界面不提取密码。"""
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    if action == "save":
        if not username.strip() or not password or "\0" in username + password:
            raise ValueError("请填写 Windows 账号和密码。")
        buffer = ctypes.create_string_buffer(password.encode("utf-16-le"))
        try:
            entry = Credential(Type=1, TargetName=TARGET, UserName=username.strip(), Persist=2,
                               CredentialBlob=ctypes.addressof(buffer), CredentialBlobSize=len(buffer)-1)
            if not api.CredWriteW(ctypes.byref(entry), 0):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            ctypes.memset(buffer, 0, len(buffer))
    elif action == "forget":
        if not api.CredDeleteW(TARGET, 1, 0) and ctypes.get_last_error() != 1168:
            raise ctypes.WinError(ctypes.get_last_error())
    elif action in ("account", "connect"):
        ptr = ctypes.POINTER(Credential)()
        if not api.CredReadW(TARGET, 1, 0, ctypes.byref(ptr)):
            if ctypes.get_last_error() == 1168:
                return None
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            entry = ptr.contents
            if action == "account":
                return entry.UserName
            secret = ctypes.string_at(entry.CredentialBlob, entry.CredentialBlobSize)
            return entry.UserName, secret.decode("utf-16-le")
        finally:
            api.CredFree(ptr)
    else:
        raise ValueError("未知凭据操作")


def apply_login(rdp):
    """仅向本机子会话控件提供显式保存的登录信息。"""
    if rdp.Server.lower() != "localhost":
        raise ValueError("仅支持本机子会话。")
    login = vault("connect")
    from PySide6.QtCore import QSettings
    account = login[0] if login else (QSettings("LALC", "ChildDesktop").value("account", "") or current_account())
    if account:
        domain, _, user = account.rpartition("\\")
        rdp.Domain = domain
        rdp.UserName = user
    if login:
        rdp.AdvancedSettings9.ClearTextPassword = login[1]




def current_account():
    """优先使用 Windows 关联的网络身份，否则使用域或计算机限定的账号。"""
    user = os.environ.get("USERNAME", "")
    host = os.environ.get("COMPUTERNAME", ".")
    domain = os.environ.get("USERDOMAIN") or host
    if not user:
        return ""
    if domain.casefold() == host.casefold():
        class Identity(ctypes.Structure):
            _fields_ = [("linked", w.BOOL), ("flags", w.DWORD), ("provider", w.LPWSTR),
                        ("principal", w.LPWSTR), ("sid", ctypes.c_void_p)]
        try:
            api = ctypes.WinDLL("netapi32")
            ptr = ctypes.POINTER(Identity)()
            if api.NetUserGetInfo(None, user, 24, ctypes.byref(ptr)) == 0 and ptr:
                try:
                    entry = ptr.contents
                    if entry.linked and entry.principal:
                        return (entry.provider or "MicrosoftAccount") + "\\" + entry.principal
                finally:
                    api.NetApiBufferFree(ptr)
        except (AttributeError, OSError):
            pass
    return domain + "\\" + user


@dataclass(frozen=True)
class StartupItem:
    """保留来源，避免不同范围下的同名条目互相覆盖。"""
    scope: str
    kind: str
    name: str
    status: str = "已启用"
    writable: bool | None = None

    @property
    def uid(self):
        return f"{self.scope}:{self.kind}:{self.name}"

    @property
    def source(self):
        return ("所有用户" if self.scope == "machine" else "当前用户") + " · " + {
            "Run": "注册表", "Run32": "32 位注册表", "StartupFolder": "启动文件夹", "Task": "登录计划任务"}[self.kind]


def values(key):
    import winreg
    return [winreg.EnumValue(key, i) for i in range(winreg.QueryInfoKey(key)[1])]


def approval_path(kind):
    return APPROVAL.rsplit("\\", 1)[0] + "\\" + kind


def startup_writable(scope, kind):
    """只申请打开权限。键不存在时检查最近父键的创建权限，不写入探测值。"""
    import winreg
    root, approval, recovery = StartupGuard.location(scope, kind)
    result = True
    for path in (approval, recovery):
        access = winreg.KEY_READ | winreg.KEY_SET_VALUE
        while path:
            try:
                with winreg.OpenKey(root, path, 0, access):
                    break
            except FileNotFoundError:
                path = path.rpartition("\\")[0]
                access = winreg.KEY_CREATE_SUB_KEY
                result = None
            except PermissionError:
                return False
            except OSError:
                result = None
                break
    return result


def startup_apps():
    """每次扫描实际启动来源，不把历史批准记录当作仍已安装的程序。"""
    import winreg
    entries = {}
    for scope, root, directory in (
        ("user", winreg.HKEY_CURRENT_USER, 7), ("machine", winreg.HKEY_LOCAL_MACHINE, 24)
    ):
        for kind in ("Run", "Run32", "StartupFolder"):
            if kind == "Run32" and scope == "user":
                continue
            try:
                if kind == "StartupFolder":
                    buf = ctypes.create_unicode_buffer(260)
                    if ctypes.windll.shell32.SHGetFolderPathW(None, directory, None, 0, buf):
                        continue
                    rows = [(p.name, str(p)) for p in Path(buf.value).iterdir()
                            if p.is_file() and p.name.lower() != "desktop.ini"]
                else:
                    view = winreg.KEY_WOW64_32KEY if kind == "Run32" else winreg.KEY_WOW64_64KEY
                    with winreg.OpenKey(root, RUN, 0, winreg.KEY_READ | view) as key:
                        rows = [(n, v) for n, v, t in values(key)
                                if n and v and t in (winreg.REG_SZ, winreg.REG_EXPAND_SZ)]
                flags = {}
                try:
                    with winreg.OpenKey(root, approval_path(kind)) as key:
                        flags = {n.casefold(): v for n, v, _ in values(key)}
                except FileNotFoundError:
                    pass
                writable = startup_writable(scope, kind) if rows else None
                for name, command in rows:
                    old = flags.get(name.casefold())
                    status = "已启用"
                    if old is not None and old != b"\x02" + bytes(11):
                        status = "已禁用" if isinstance(old, bytes) and old[:1] == b"\x03" else "系统管理"
                    if any(s in (name + " " + command).casefold() for s in (
                        "securityhealth", "windows defender", "antivirus", "kaspersky", "avpui",
                        "endpoint security", "secure client", "msmpeng", "malwarebytes")):
                        status = "系统保护"
                    item = StartupItem(scope, kind, name, status, writable)
                    entries[item.uid] = item
            except (FileNotFoundError, PermissionError):
                continue
    return entries


def read_value(key, name):
    import winreg
    try:
        return winreg.QueryValueEx(key, name)[0]
    except FileNotFoundError:
        return None


class StartupGuard:
    """备份与启动标志使用相同权限范围。只恢复本次标记，不覆盖用户并发修改。"""

    def __init__(self):
        self.lock = threading.RLock()
        self.timer = None

    @staticmethod
    def location(scope, kind):
        import winreg
        root = winreg.HKEY_LOCAL_MACHINE if scope == "machine" else winreg.HKEY_CURRENT_USER
        backup = BACKUP if kind == "Run" else BACKUP + "\\" + kind
        return root, approval_path(kind), backup

    def begin(self, names):
        import winreg
        from . import child_tasks
        selected = set(names)
        tasks = [uid[len(child_tasks.PREFIX):] for uid in selected if uid.startswith(child_tasks.PREFIX)]
        apps = [item for item in startup_apps().values() if item.status == "已启用" and
                (item.uid in selected or (item.scope == "user" and item.kind == "Run" and item.name in selected))]
        skipped = [item.name for item in apps if item.writable is False]
        apps = [item for item in apps if item.writable is not False]
        if not apps and not tasks:
            return skipped
        access = winreg.KEY_READ | winreg.KEY_SET_VALUE
        with self.lock:
            self.restore()
            atexit.register(self.restore)
            try:
                for item in apps:
                    root, path, recovery = self.location(item.scope, item.kind)
                    with winreg.CreateKeyEx(root, path, 0, access) as key, \
                            winreg.CreateKeyEx(root, recovery, 0, access) as backup:
                        old = read_value(key, item.name)
                        if old is not None and old != b"\x02" + bytes(11):
                            continue
                        stamp = int((time.time() + 11644473600) * 10000000)
                        marker = b"\x03\0\0\0" + stamp.to_bytes(8, "little")
                        winreg.SetValueEx(backup, item.name, 0, winreg.REG_BINARY, marker + (old or b""))
                        winreg.SetValueEx(key, item.name, 0, winreg.REG_BINARY, marker)
                child_tasks.suspend(tasks)
                self.timer = threading.Timer(45, self.restore)
                self.timer.daemon = True
                self.timer.start()
                return skipped
            except Exception:
                self.restore()
                raise

    def restore(self):
        """从备份枚举待恢复项，即便程序已卸载或清单改变仍可回滚。"""
        import winreg
        access = winreg.KEY_READ | winreg.KEY_SET_VALUE
        with self.lock:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            errors = []
            for scope in ("user", "machine"):
                for kind in ("Run", "Run32", "StartupFolder"):
                    root, path, recovery = self.location(scope, kind)
                    try:
                        with winreg.OpenKey(root, recovery) as source:
                            pending = values(source)
                        if not pending:
                            continue
                        with winreg.OpenKey(root, recovery, 0, access) as backup, \
                                winreg.CreateKeyEx(root, path, 0, access) as key:
                            for name, saved, typ in pending:
                                if typ != winreg.REG_BINARY or len(saved) not in (12, 24) or saved[:4] != b"\x03\0\0\0":
                                    continue
                                if read_value(key, name) == saved[:12]:
                                    if len(saved) == 12:
                                        winreg.DeleteValue(key, name)
                                    else:
                                        winreg.SetValueEx(key, name, 0, winreg.REG_BINARY, saved[12:])
                                winreg.DeleteValue(backup, name)
                    except FileNotFoundError:
                        continue
                    except OSError as exc:
                        errors.append(exc)
            from . import child_tasks
            child_tasks.restore()
            if errors:
                raise errors[0]
            atexit.unregister(self.restore)
