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
