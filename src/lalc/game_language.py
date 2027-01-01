"""主桌面和子会话共用的零协语言配置。只在游戏退出后提交。"""

import json
import os
from pathlib import Path

from .focused import WindowError
from .work_files import work_file

CHINESE = "LLC_zh-CN"
LANGUAGES = {"en": "-", "zh_CN": CHINESE}


def native_english():
    """关闭自定义语言只会还原游戏原生选项，不能假定它一定是英语。"""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\ProjectMoon\LimbusCompany") as key:
        raw, _ = winreg.QueryValueEx(key, "LocalSave.LocalGameOptionData_h467498167")
    if not isinstance(raw, bytes):
        return False
    options = json.loads(raw.rstrip(b"\0"))
    return isinstance(options, dict) and options.get("_language") == 1 and options.get("_isLangSaved") is True


def config_path(game):
    path = Path(game) / "LimbusCompany_Data" / "Lang" / "config.json"
    if path.resolve() != path.absolute():
        raise WindowError("游戏语言配置路径已被重定向。")
    return path


def read_config(game):
    raw = config_path(game).read_bytes()
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict) or data.get("lang") not in LANGUAGES.values():
        raise WindowError("无法识别游戏语言配置，请选择「保持当前语言」或检查零协安装。")
    return raw, data


def check_target(game, target):
    if target not in LANGUAGES:
        raise WindowError("无效的游戏启动语言。")
    if target == "en":
        if not native_english():
            raise WindowError("请先在游戏内将原生语言设置为英语，或选择保持当前语言。")
    else:
        pack = config_path(game).parent / CHINESE
        if not (pack / "Info/version.json").is_file() or not any(
                (pack / "Font/Context").glob("*.?tf")):
            raise WindowError("零协会汉化包或字体不完整，请先用官方工具箱安装。")
    return read_config(game)[1]["lang"] != LANGUAGES[target]


def replace_checked(path, previous, content):
    with work_file(dir=path.parent, prefix="lalc-lang-") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
        stream.close()
        if path.read_bytes() != previous:
            raise WindowError("配置已被其他程序更改，请重试。")
        Path(stream.name).replace(path)


def launch_with_language(game, target, launch):
    """启动调用本身失败时恢复配置，避免覆盖并发的工具箱修改。"""
    if not target or not check_target(game, target):
        return launch()
    path = config_path(game)
    raw, data = read_config(game)
    data["lang"] = LANGUAGES[target]
    updated = json.dumps(data, ensure_ascii=False, indent=4).encode()
    replace_checked(path, raw, updated)
    try:
        return launch()
    except Exception:
        if path.read_bytes() == updated:
            replace_checked(path, updated, raw)
        raise


def request_close(platform, hwnd, pid):
    from ctypes import wintypes
    info = platform.window_info(hwnd)
    if not info["valid"] or info["process_id"] != pid:
        raise WindowError("游戏窗口已变化，取消语言切换。")
    if not platform.user32.PostMessageW(wintypes.HWND(hwnd), 0x0010, 0, 0):
        raise WindowError("无法请求游戏正常退出。")


def prepare_language(data_root, platform, target, restart_pid, checkpoint, emit):
    """只查窗口身份、切换配置并等待启动。此时不聚焦、不监听或发送键鼠输入。"""
    from .game_version import installation, load_steam_root
    from .game_restart import START_SECONDS, POLL_SECONDS
    import time

    def log(message):
        emit("component_log", {"logical_name": "control.start_game", "level": "info", "message": message})

    def wait_for(test, seconds, message):
        deadline = time.monotonic() + seconds
        while True:
            checkpoint()
            if result := test():
                return result
            if time.monotonic() >= deadline:
                raise WindowError(message)
            time.sleep(POLL_SECONDS)

    def identify():
        matches = platform.find_windows()
        if len(matches) > 1:
            raise WindowError("检测到多个游戏窗口，取消语言切换。")
        if not matches:
            return
        info = platform.window_info(matches[0])
        if not info["valid"] or not info["visible"] or (not info["minimized"] and
                (info["width"] <= 0 or info["height"] <= 0)):
            return
        process = platform.open_game_process(info["process_id"])
        try:
            if process.path.resolve() != executable or process.exited():
                raise WindowError("游戏窗口不属于指定的 Steam 安装。")
            return matches[0], process.pid
        finally:
            process.close()

    try:
        checkpoint()
        root = load_steam_root(data_root)
        if not root:
            raise WindowError("请先在通用设置中指定 Steam 目录。")
        _, game, _ = installation(root)
        executable = (game / "LimbusCompany.exe").resolve(strict=True)
        if not executable.is_file() or executable.parent != game:
            raise WindowError("无效的游戏安装目录。")
        mismatch = check_target(game, target)
        pids = platform.find_game_processes()
        if len(pids) > 1:
            raise WindowError("存在其他游戏实例，取消语言切换。")
        if pids:
            hwnd, pid = wait_for(identify, START_SECONDS, "等待已有游戏窗口超时。")
            if not mismatch:
                return pid
            if pid != restart_pid or pids != [pid]:
                raise WindowError("游戏语言或进程已变化，请确认重启提示后重新执行。")
            process = platform.open_game_process(pid)
            try:
                checkpoint()
                if process.exited() or process.path.resolve() != executable or platform.find_game_processes() != [pid]:
                    raise WindowError("游戏实例已变化，取消语言切换。")
                log("切换游戏语言，正在请求原游戏正常退出。")
                request_close(platform, hwnd, pid)
                wait_for(process.exited, 20, "游戏未正常退出，已停止切换。")
            finally:
                process.close()
        checkpoint()
        if platform.find_game_processes() or platform.find_windows():
            raise WindowError("启动前检测到其他游戏实例。")
        log(f"按指定语言启动游戏：{target}")
        launch_with_language(game, target, lambda: platform.start_game(executable))
        _, pid = wait_for(identify, START_SECONDS, "等待新游戏窗口超时。")
        if check_target(game, target):
            raise WindowError("游戏语言配置已变化。")
        return pid
    except ValueError as exc:
        raise WindowError("游戏语言配置或 Steam 路径无效。") from exc
