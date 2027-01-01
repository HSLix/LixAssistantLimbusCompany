"""固定游戏重启流程；保留输入所有权、阶段日志和原进程身份。"""

from __future__ import annotations

from pathlib import Path
import time

from .game_version import installation, load_steam_root
from .focused import MissingTargetWindow, WindowError
from .runtime import EnvironmentFailure, InputReleaseFailure, TraceWriteError, UserInterruption, _exception_fields


TERMINATE_SECONDS = 5.0
START_SECONDS = 180.0
POLL_SECONDS = 0.05


def restart_game(data_root: Path, inputs) -> None:
    """验证安装后关闭原进程并启动固定程序；过渡期暂停后续接，不重复启动。"""
    _transition_game(data_root, inputs, restart=True)


def start_game(data_root: Path, inputs, *, prepare_window) -> None:
    """等待在运行的游戏，确认没有实例时最多启动一次。"""
    _transition_game(data_root, inputs, restart=False, prepare_window=prepare_window)


def start_localized(data_root, inputs, prepare_window, target, restart_pid):
    """沿用启动流程核对路径和窗口；只允许重启首页已经提示的实例。"""
    from .game_language import check_target
    try:
        _transition_game(data_root, inputs, restart=False, prepare_window=prepare_window, language=target)
        game = inputs.process.path.parent
        if check_target(game, target):
            if inputs.process.pid != restart_pid:
                raise WindowError("游戏语言或进程已变化，请确认重启提示后重新执行。")
            _transition_game(data_root, inputs, restart=True, prepare_window=prepare_window, language=target)
            if check_target(game, target):
                raise WindowError("游戏语言切换未生效。")
    except ValueError as exc:
        raise WindowError("游戏语言配置无效。") from exc


def _transition_game(data_root: Path, inputs, *, restart: bool, prepare_window=None, language=None) -> None:
    """启动与重启共享控制权、等待时限、Steam 身份验证和窗口绑定。"""
    window, platform = inputs.window, inputs.window.platform
    action = "control.restart_game" if restart else "control.start_game"
    operation = "重启" if restart else "窗口恢复"
    paused_seconds = 0.0
    stage = "validate"

    def log(message, *, level="info", **fields):
        inputs.emit("component_log", {"logical_name": action, "role": "trusted_action",
                    "phase": "execute", "stage": stage, "level": level, "message": message, **fields})

    def checkpoint():
        nonlocal paused_seconds
        while True:
            try:
                inputs.check_ownership()
                return
            except UserInterruption as error:
                if error.reason == "cancel":
                    raise
                started = time.monotonic()
                if error.reason == "takeover":
                    try:
                        inputs.wait_after_takeover()
                    except UserInterruption as wait_error:
                        if wait_error.reason == "cancel":
                            raise
                    finally:
                        paused_seconds += time.monotonic() - started
                    continue
                log(f"游戏{operation}已暂停；手动恢复后继续当前阶段。", level="warning")
                inputs.gate.pause()
                inputs.emit("paused_by_user", {
                    "logical_name": action, "description": f"游戏{operation}过渡期",
                    "restart_step": False, "reason": str(error),
                    "resume_description": "恢复后继续当前阶段，不会再次启动游戏。",
                })
                inputs.gate.checkpoint()
                with inputs.monitor.lock:
                    inputs.monitor.pause_requested = False
                try:
                    inputs.owned_generation = inputs.wait_quiet()
                except UserInterruption as pause_error:
                    paused_seconds += time.monotonic() - started
                    if pause_error.reason == "cancel":
                        raise
                    continue
                inputs.resume_focus = True
                inputs.paused = False
                paused_seconds += time.monotonic() - started
                inputs.emit("input_resumed", {"logical_name": action})
                log(f"手动恢复游戏{operation}，继续当前阶段。")

    def wait_until(predicate, seconds, description):
        started = time.monotonic() - paused_seconds - (inputs.focus_wait_seconds if stage == "bind" else 0)
        log(f"等待{description}，最多 {seconds:g} 秒。", timeout_seconds=seconds)
        while True:
            checkpoint()
            if predicate():
                log(f"等待结束：{description}。")
                return True
            if time.monotonic() - paused_seconds - started - (inputs.focus_wait_seconds if stage == "bind" else 0) >= seconds:
                log(f"等待超时：{description}。", level="warning")
                return False
            time.sleep(POLL_SECONDS)

    previous_checkpoint = inputs.focus_checkpoint
    inputs.focus_checkpoint = checkpoint
    try:
        checkpoint()
        log("核验游戏窗口和进程身份。" if not restart else "验证已保存的 Steam 路径与 Limbus 可执行文件。")
        root = load_steam_root(data_root)
        if (restart or language) and root is None:
            raise ValueError("No saved Steam client directory; configure it before starting or restarting the game.")
        process = inputs.process
        executable = None
        if root is not None:
            _, game, _ = installation(root)
            executable = (game / "LimbusCompany.exe").resolve(strict=True)
            if not executable.is_file() or not executable.is_relative_to(game):
                raise ValueError("Invalid LimbusCompany.exe in the Steam installation.")
        expected_path = executable if executable is not None or process is None else process.path.resolve()
        if process is not None and process.path.resolve() != expected_path:
            raise ValueError("Bound game process does not match the saved Steam installation.")
        checkpoint()
        matches = platform.find_windows()
        if len(matches) > 1 or (restart and matches and matches != [window.hwnd]):
            raise ValueError("Ambiguous game windows; refusing to restart another instance.")
        window.image = None
        window.size = None
        window.captured_at = None
        if restart and not process.exited():
            stage = "terminate"
            checkpoint()
            if language:
                from .game_language import request_close
                if platform.find_game_processes() != [process.pid]:
                    raise WindowError("存在其他游戏实例，取消语言切换。")
                log("切换游戏语言，正在请求原游戏退出。", process_id=process.pid)
                request_close(platform, window.hwnd, process.pid)
            else:
                log("强制终止原游戏进程。", level="warning", process_id=process.pid)
                process.terminate()
            if not wait_until(process.exited, 20 if language else TERMINATE_SECONDS, "原游戏退出" if language else "强制终止完成"):
                raise TimeoutError("Game process did not exit after termination.")
        if restart:
            log("已确认原游戏进程退出。", process_id=process.pid)
        window.hwnd = None
        window.process_id = None
        launched = None

        def launch():
            nonlocal launched
            if executable is None:
                raise ValueError("No saved Steam client directory; configure it before starting the game.")
            log("启动游戏应用。", executable=str(executable))
            if language:
                from .game_language import launch_with_language
                if platform.find_game_processes():
                    raise WindowError("启动前检测到其他游戏实例。")
                log(f"按指定语言启动游戏：{language}")
                launched = launch_with_language(executable.parent, language, lambda: platform.start_game(executable))
            else:
                launched = platform.start_game(executable)
            log("已发起游戏启动。", process_id=launched.pid)

        if restart:
            stage = "start"
            checkpoint()
            if platform.find_windows():
                raise ValueError("Another game window appeared before launch.")
            launch()
        stage = "bind"
        started = time.monotonic() - paused_seconds - inputs.focus_wait_seconds
        launch_exit_code = None
        waiting_pid = None

        def bind_checkpoint():
            checkpoint()
            if time.monotonic() - paused_seconds - inputs.focus_wait_seconds - started >= START_SECONDS:
                raise TimeoutError("Timed out waiting for the new game window and foreground focus.")

        def bind():
            nonlocal expected_path, launch_exit_code, waiting_pid
            matches = platform.find_windows()
            if len(matches) > 1:
                raise ValueError("Multiple game windows appeared during recovery.")
            if not matches:
                if launched is None:
                    pids = set(platform.find_game_processes())
                    if process is not None and not process.exited():
                        pids.add(process.pid)
                    if len(pids) > 1:
                        raise ValueError("Multiple game processes found while waiting for a window.")
                    if pids:
                        pid = next(iter(pids))
                        if pid != waiting_pid:
                            existing = platform.open_game_process(pid)
                            try:
                                path = existing.path.resolve()
                                if expected_path is not None and path != expected_path:
                                    raise ValueError("Running game process does not match the saved Steam installation.")
                                expected_path = path
                            finally:
                                if existing is not process:
                                    existing.close()
                            waiting_pid = pid
                            log("游戏进程仍在运行，等待其窗口出现。", process_id=pid)
                    elif not platform.find_windows():
                        bind_checkpoint()
                        # 暂停期间可能已由用户启动，恢复后重新验证再启动。
                        if not platform.find_game_processes() and not platform.find_windows():
                            launch()
                elif launch_exit_code is None:
                    launch_exit_code = launched.poll()
                    if launch_exit_code not in (None, 0):
                        log(f"启动进程已退出（退出码 {launch_exit_code}），继续等待新游戏窗口。",
                            level="warning", process_id=launched.pid, exit_code=launch_exit_code)
                return False
            info = platform.window_info(matches[0])
            if (not info["valid"] or not info["visible"]
                    or (not info["minimized"] and (info["width"] <= 0 or info["height"] <= 0))):
                return False
            if not restart and process is not None and not process.exited() and info["process_id"] != process.pid:
                raise ValueError("A different window appeared while the original game process is still running.")
            candidate = platform.open_game_process(info["process_id"])
            try:
                if expected_path is not None and candidate.path.resolve() != expected_path:
                    raise ValueError("New game window does not match the saved Steam installation.")
                log("发现新游戏窗口，正在置前并重新绑定。", hwnd=matches[0], process_id=candidate.pid)
                def focus(hwnd, *, checkpoint):
                    if hwnd != matches[0] or platform.window_info(hwnd)["process_id"] != candidate.pid:
                        raise WindowError("Target Window changed before recovery binding.")
                    inputs.focus_window(hwnd, process_id=candidate.pid, checkpoint=checkpoint)
                    if prepare_window is not None:
                        prepare_window(hwnd, candidate.pid)
                window.connect(checkpoint=bind_checkpoint, focus=focus)
                bind_checkpoint()
                if window.process_id != candidate.pid or candidate.exited():
                    raise ValueError("New game process changed during binding.")
            except BaseException as error:
                if candidate is not process:
                    candidate.close()
                if not restart and (isinstance(error, MissingTargetWindow) or (
                        isinstance(error, (WindowError, GameProcessExited)) and not platform.find_windows()
                )):
                    window.hwnd = None
                    window.process_id = None
                    return False
                raise
            inputs.process = candidate
            if process is not None and process is not candidate:
                process.close()
            return True

        if not wait_until(bind, START_SECONDS, "新游戏窗口出现并完成绑定及置前"):
            raise TimeoutError("Timed out waiting for the new game window.")
        log(f"游戏{operation}完成，已绑定并置前新窗口；业务状态由后续 Step 判断。",
            hwnd=window.hwnd, process_id=window.process_id)
    except UserInterruption:
        log(f"游戏{operation}已取消。", level="warning")
        raise
    except TraceWriteError:
        raise
    except InputReleaseFailure:
        log(f"无法确认输入已释放，终止游戏{operation}与本次运行。", level="error")
        raise
    except Exception as error:
        log(f"游戏{operation}失败：{error}", level="error", **_exception_fields(error))
        code = "game_restart_failed" if restart else "game_start_failed"
        raise EnvironmentFailure(code, str(error), cause=error) from error
    finally:
        inputs.focus_checkpoint = previous_checkpoint
