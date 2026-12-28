"""正式 Agent 共用的 pi 进程启动、隔离配置和 RPC；保留模块名以稳定调用方。"""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from collections import deque
import errno
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from .work_files import WorkDirectory
from .agent_diagnostics import AgentDiagnosticError, redact


PI_VERSION = "1.5.0"
CONNECTION_RETRY_LIMIT = 999
_spawn_lock = threading.Lock()


@contextmanager
def pi_process_environment(env):
    """冻结宿主启动独立 pi 时隔离其库查找路径，随后恢复 Qt 的 DLL 路径。"""
    if not getattr(sys, "frozen", False):
        yield env
        return
    root = Path(sys._MEIPASS).resolve()
    prepared = dict(env)
    for name in ("PATH", "DYLD_LIBRARY_PATH", "LD_LIBRARY_PATH"):
        if name in prepared:
            prepared[name] = os.pathsep.join(value for value in prepared[name].split(os.pathsep)
                                            if value and not Path(value).resolve().is_relative_to(root))
    if sys.platform != "win32":
        yield prepared
        return
    import ctypes
    with _spawn_lock:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetDllDirectoryW.argtypes = [ctypes.c_uint32, ctypes.c_wchar_p]
        kernel.SetDllDirectoryW.argtypes = [ctypes.c_wchar_p]
        original = ctypes.create_unicode_buffer(kernel.GetDllDirectoryW(0, None) + 1)
        kernel.GetDllDirectoryW(len(original), original)
        if not kernel.SetDllDirectoryW(None):
            raise AgentDiagnosticError("无法隔离 pi 的 DLL 查找环境。", "pi_environment") from ctypes.WinError(ctypes.get_last_error())
        try:
            yield prepared
        finally:
            if not kernel.SetDllDirectoryW(original.value or None):
                raise AgentDiagnosticError("无法恢复应用 DLL 查找环境。", "pi_cleanup") from ctypes.WinError(ctypes.get_last_error())


class PiStartError(AgentDiagnosticError):
    """仅表示操作系统未能建立 pi 进程，区别于清理或模型错误。"""


class PiExited(RuntimeError):
    """pi 输出流结束；是否可回退由本轮是否已发送请求决定。"""


class PiVersionError(RuntimeError):
    """版本探测未给出有效输出，允许在请求前尝试环境 pi。"""


class PiStartup:
    """同一轮共享 pi 选择及请求边界；首条 prompt 发送后不重新开放回退。"""

    def __init__(self):
        self.fallback = None
        self.request_started = False
        self.env = None
        self.on_warning = None

    def select(self, requested, env, cwd, on_warning):
        self.env, self.on_warning = env, on_warning
        bundled = Path(sys.executable).resolve().parent / "pi" / "pi.exe"
        environmental = shutil.which(requested)
        if getattr(sys, "frozen", False) and requested == "pi" and bundled.is_file():
            if environmental and Path(environmental).resolve() != bundled:
                self.fallback = environmental
            executable = str(bundled)
        else:
            executable = environmental
            if getattr(sys, "frozen", False) and requested == "pi" and executable:
                self.record_fallback(str(bundled), executable, "bundled pi not found")
        if not executable:
            raise AgentDiagnosticError(f"pi executable not found: {requested}", "pi_start")
        command = [executable]
        try:
            self.version(command, env, cwd)
        except (OSError, subprocess.SubprocessError, PiVersionError, UnicodeError) as error:
            if not self.retry(command, env, cwd, error):
                raise
        return command

    def version(self, command, env, cwd):
        with pi_process_environment(env) as prepared:
            version = subprocess.run([command[0], "--version"], env=prepared, cwd=cwd,
                                     check=True, capture_output=True, text=True, encoding="utf-8", timeout=10,
                                     **({"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {})).stdout.strip()
        if not version:
            raise PiVersionError("pi --version returned no version")
        if version != PI_VERSION:
            message = f"pi 版本不匹配：已验证 {PI_VERSION}，实际 {version}；继续启动，但兼容性尚未验证。"
            logging.getLogger(__name__).warning(message)
            if sys.stderr is not None:
                print("WARNING: " + message, file=sys.stderr, flush=True)
            if self.on_warning:
                self.on_warning({"type": "pi_version_warning", "expected_version": PI_VERSION,
                                 "actual_version": version, "message": message})
        for target in (self.env, env):
            target["LALC_PI_VERSION"] = version
            target["LALC_PI_EXECUTABLE"] = command[0]
        if self.on_warning:
            self.on_warning({"type": "pi_selected", "path": command[0], "version": version})

    def retry(self, command, env, cwd, error):
        """先消费唯一回退机会，再探测另一程序；探测失败直接保留异常。"""
        if self.request_started or self.fallback is None:
            return False
        previous, command[0], self.fallback = command[0], self.fallback, None
        self.record_fallback(previous, command[0], str(error))
        self.version(command, env, cwd)
        return True

    def record_fallback(self, previous, selected, reason):
        event = {"type": "pi_fallback", "previous_path": previous, "path": selected,
                 "reason": redact(reason, [self.env.get("LALC_PI_API_KEY", "")])}
        logging.getLogger(__name__).warning("pi fallback: %s", event)
        if self.on_warning:
            self.on_warning(event)


def _model_http_failure(status: int, sent_key: bool) -> tuple[str, str]:
    """根据本次模型列表请求判断认证状态，避免把权限或代理问题误报为密钥错误。"""
    if status == 401:
        if not sent_key:
            return "api_key_missing", "当前服务商未配置 API Key。免密服务可留空。请核对服务地址，检查服务或代理是否要求认证。若需要，请单独设置密钥，其他服务商的密钥不会自动复用。"
        return "authentication_rejected", "已携带 API Key，但认证未通过。请核对密钥是否填错、已过期或与服务地址不匹配，以及代理是否转发认证头。"
    if status == 403:
        return "access_denied", "服务拒绝访问模型列表。请检查账户权限、来源 IP 限制和代理访问策略。"
    if status == 404:
        return "models_not_found", "找不到模型列表接口。请核对 Base URL 是否需要 /v1，程序会自动追加 /models。"
    if status == 429:
        return "rate_limited", "请求受限。请检查调用频率和账户额度，稍后重试。"
    if 500 <= status < 600:
        return "service_error", "模型服务或网关返回错误。请检查服务状态及代理日志。"
    return "http_error", "读取模型列表失败。请查看错误详情中的请求地址和服务响应。"


def _models(base_url: str, key: str) -> list[dict]:
    """读取指定服务的模型声明，不触发加载或自动改选供应商。"""
    request = Request(base_url + "/models", headers={} if not key or key == "lalc-no-key" else {"Authorization": f"Bearer {key}"})
    try:
        with urlopen(request, timeout=10) as response:
            value = json.load(response)
            models = value.get("data") if isinstance(value, dict) else None
            if not isinstance(models, list) or any(not isinstance(m, dict) or not isinstance(m.get("id"), str) for m in models):
                raise ValueError("响应必须包含 data 模型列表，每项必须有字符串 id")
            return models
    except HTTPError as error:
        sent_key = request.has_header("Authorization")
        code, hint = _model_http_failure(error.code, sent_key)
        with error:
            body = error.read(65536).decode("utf-8", errors="replace")
        raise AgentDiagnosticError(f"{hint}（HTTP {error.code}）", "service_check",
                                   url=request.full_url, http_status=error.code, failure_code=code,
                                   api_key_sent=sent_key, response_body=redact(body, [key]), hint=hint) from error
    except OSError as error:
        cause = error.reason if isinstance(error, URLError) else error
        if isinstance(cause, TimeoutError) or getattr(cause, "errno", None) == errno.ETIMEDOUT:
            code, message = "connection_timeout", "连接模型服务超时"
        elif isinstance(cause, socket.gaierror) and cause.errno == socket.EAI_AGAIN:
            code, message = "dns_temporary", "模型服务域名暂时无法解析"
        elif isinstance(cause, socket.gaierror) and cause.errno in {socket.EAI_NONAME, getattr(socket, "EAI_NODATA", None)}:
            code, message = "dns_not_found", "模型服务域名未解析"
        elif isinstance(cause, ConnectionResetError):
            code, message = "connection_reset", "模型服务连接被重置"
        elif isinstance(cause, ConnectionRefusedError):
            code, message = "connection_refused", "模型服务拒绝连接"
        else:
            code, message = "connection_failed", "模型服务连接失败"
        raise AgentDiagnosticError(message + "，请查看错误详情。", "service_check",
                                   url=request.full_url, failure_code=code,
                                   cause=redact(str(error) or type(error).__name__, [key]),
                                   hint="检查服务是否启动、客户端网络/Tailscale、地址和代理设置。") from error
    except (ValueError, UnicodeError) as error:
        raise AgentDiagnosticError("模型列表响应格式不正确，请检查 Base URL 和服务响应。", "service_check",
                                   url=request.full_url, cause=redact(str(error), [key])) from error


@asynccontextmanager
async def _rpc_session(command: list[str], env: dict[str, str], cwd: str, show):
    """共享 pi RPC 传输；调用者负责事件含义，取消时回收子进程。"""
    process = None
    try:
        with pi_process_environment(env) as prepared:
            process = await asyncio.create_subprocess_exec(
                *command, env=prepared, cwd=cwd,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                limit=16 * 1024 * 1024,
                **({"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}),
            )
    except BaseException as error:
        if process is not None:
            if process.returncode is None:
                process.kill()
            await process.wait()
        elif isinstance(error, OSError):
            raise PiStartError("pi 进程启动失败，请查看错误详情。", "pi_start") from error
        raise
    async def send(value) -> None:
        process.stdin.write((json.dumps(value) + "\n").encode())
        await process.stdin.drain()

    async def stderr() -> None:
        while line := await process.stderr.readline():
            show("pi stderr: " + line.decode(errors="replace").rstrip())

    async def event() -> dict:
        line = await process.stdout.readline()
        if not line:
            raise PiExited(f"pi exited before completion (exit={await process.wait()})")
        return json.loads(line)

    errors = asyncio.create_task(stderr())
    cancelling = False
    try:
        yield send, event
    except asyncio.CancelledError:
        cancelling = True
        if process.returncode is None:
            try:
                await send({"type": "abort"})
            except Exception as error:
                raise AgentDiagnosticError("取消 pi 请求失败，请查看清理详情。", "cancel_cleanup") from error
        raise
    finally:
        try:
            if process.returncode is None:
                process.stdin.close()
                try:
                    await asyncio.wait_for(process.wait(), timeout=3)
                except asyncio.TimeoutError:
                    process.terminate()
                    try:
                        await asyncio.wait_for(process.wait(), timeout=3)
                    except asyncio.TimeoutError:
                        process.kill()
                        await process.wait()
            await errors
        except Exception as error:
            raise AgentDiagnosticError("pi 进程清理失败，请查看错误详情。",
                                       "cancel_cleanup" if cancelling else "pi_cleanup") from error


async def rpc_event(event, waiting_for: str) -> dict:
    """为就绪和配置响应等待保留明确的超时阶段及原始异常。"""
    try:
        return await asyncio.wait_for(event(), timeout=30)
    except TimeoutError as error:
        raise TimeoutError(f"等待 pi {waiting_for} 超时（30 秒）；请查看 pi stderr 诊断。") from error


@asynccontextmanager
async def rpc_session(command: list[str], env: dict[str, str], cwd: str, show, *, startup=None, pool=None):
    """就绪前允许一次程序回退；清理、取消及调用者主体异常永不重试。"""
    restarted = False
    while True:
        failure = None
        buffered = deque()
        reused = pool is not None and pool.process is not None and pool.process.poll() is None
        async with AsyncExitStack() as stack:
            try:
                transport = pool.session(command, env, cwd, show) if pool is not None else _rpc_session(command, env, cwd, show)
                send, event = await stack.enter_async_context(transport)
                if startup is not None and not startup.request_started:
                    while True:
                        item = await rpc_event(event, "就绪事件 lalc_ready")
                        buffered.append(item)
                        if item.get("type") in {"lalc_ready", "extension_error"}:
                            break
            except (PiStartError, PiExited) as error:
                failure = error
            if failure is None:
                async def tracked_send(value):
                    if startup is not None and value.get("type") == "prompt":
                        startup.request_started = True
                    await send(value)

                async def buffered_event():
                    return buffered.popleft() if buffered else await event()

                yield tracked_send, buffered_event
                return
        # 离开进程作用域后再切换，避免遗留两个活动 pi；清理失败不会走到这里。
        if reused and isinstance(failure, PiExited) and not restarted and not (startup and startup.request_started):
            restarted = True
            continue
        if startup is None or not startup.retry(command, env, cwd, failure):
            raise failure


def _pi_models(args, key):
    """先拒绝无效的启动配置，再查询模型列表。"""
    if not shutil.which(args.pi) and not (getattr(sys, "frozen", False) and args.pi == "pi" and
            (Path(sys.executable).resolve().parent / "pi" / "pi.exe").is_file()):
        raise AgentDiagnosticError(f"pi executable not found: {args.pi}", "pi_start")
    if not args.model:
        raise AgentDiagnosticError("Agent model is required; supply --model 或在 Agent Settings 中填写模型。", "settings")
    return _models(args.base_url.rstrip("/"), key)


async def session_models(args, key, record):
    """仅 Session 的模型列表查询可重连；等待期间可取消当前轮。"""
    for retry in range(CONNECTION_RETRY_LIMIT + 1):
        try:
            models = await asyncio.to_thread(_pi_models, args, key)
        except AgentDiagnosticError as error:
            code = error.evidence.get("failure_code")
            if retry == CONNECTION_RETRY_LIMIT or code not in {
                "connection_timeout", "dns_temporary", "dns_not_found", "connection_reset"
            }:
                if retry:
                    error.evidence.update(retries_used=retry, retry_limit=CONNECTION_RETRY_LIMIT)
                raise
            record({"type": "lalc_connection_retry", "stage": "service_check", **error.evidence,
                    "retry": retry + 1, "retry_limit": CONNECTION_RETRY_LIMIT})
            await asyncio.sleep(1)
        else:
            if retry:
                record({"type": "lalc_connection_restored", "stage": "service_check", "retry": retry,
                        "retry_limit": CONNECTION_RETRY_LIMIT})
            return models


@contextmanager
def configured_pi(args, root: Path, key: str, system_prompt: str, *, require_image: bool = True, on_warning=None, startup=None, models=None):
    """隔离连接配置；版本差异仅警告，保留实际版本供终端、GUI 和日志检查。"""
    if models is None:
        models = _pi_models(args, key)
    base = args.base_url.rstrip("/")
    matching = [m for m in models if m["id"] == args.model]
    if len(matching) != 1:
        raise AgentDiagnosticError("Select exactly one model with --model：模型不存在或 ID 不唯一。", "model_status")
    model = matching[0]
    status = model.get("status")
    if isinstance(status, dict):
        status = status.get("value")
    if status is not None and status != "loaded":
        logging.getLogger(__name__).info("模型状态 %s，继续请求，由服务端决定加载策略。", status)
    provider = getattr(args, "provider", None) or "llama.cpp"
    if provider == "deepseek" and args.model != "deepseek-flash":
        raise AgentDiagnosticError("DeepSeek 当前仅支持 deepseek-flash", "settings")
    # 标准 /models 可只返回 id。显式声明仅支持文本时仍拒绝需要截图的请求。
    architecture = model.get("architecture")
    modalities = architecture.get("input_modalities") if isinstance(architecture, dict) else None
    if modalities is None:
        modalities = model.get("input_modalities")
    if (require_image and provider != "deepseek" and (provider == "llama.cpp" or modalities is not None)
            and "image" not in (modalities or [])):
        raise AgentDiagnosticError("Selected service model does not declare image input support", "model_preflight")
    # 优先使用当前加载窗口，不能把模型理论上限当成设备实际分配的容量。
    context_window, source = 65536, "fallback"
    if provider == "deepseek":
        context_window, source = 1000000, "deepseek"
    else:
        for field in ("context_length", "max_context_length"):
            value = str(model.get(field, "")).strip()
            if value.isascii() and value.isdecimal() and 0 < int(value) <= 2147483647:
                context_window, source = int(value), field
                break
    with WorkDirectory(prefix="lalc-pi-") as temporary:
        agent_dir = Path(temporary) / "agent"
        agent_dir.mkdir()
        (agent_dir / "settings.json").write_text(json.dumps({
            "retry": {"enabled": False, "maxRetries": 0},
            "compaction": {"enabled": False}, "cacheWarming": "off",
            "enableInstallTelemetry": False, "enableAnalytics": False,
        }), encoding="utf-8")
        env = {**os.environ, "PI_CODING_AGENT_DIR": str(agent_dir), "PI_OFFLINE": "1",
               "PI_TELEMETRY": "0", "LALC_PI_CONTEXT_WINDOW": str(context_window),
               "LALC_PI_WINDOW_SOURCE": source, "LALC_PI_API_KEY": key, "LALC_PI_BASE_URL": base,
               "LALC_PI_MODEL": model["id"], "LALC_PI_SOURCE_ROOT": str(root),
               "LALC_PI_MAX_REQUESTS": str(args.max_requests), "LALC_PI_PROVIDER": provider,
               "LALC_PI_THINKING": "1" if provider == "deepseek" and getattr(args, "thinking", None) is not False else "0"}
        # 使用系统已信任的 CA，保留显式覆盖；不关闭 TLS 证书校验。
        env.setdefault("NODE_USE_SYSTEM_CA", "1")
        env.pop("LALC_PI_REPAIR_TARGET", None)
        env.pop("LALC_PI_PAYLOAD_DIR", None)
        env.pop("LALC_PI_REPAIR_FILES", None)
        env.pop("LALC_PI_HISTORY", None)
        startup = startup or PiStartup()
        command = startup.select(args.pi, env, temporary, on_warning)
        command += ["--mode", "rpc", "--no-session", "--no-extensions",
                   "--no-skills", "--no-prompt-templates", "--no-context-files", "--no-themes",
                   "--no-approve", "--offline", "--no-builtin-tools", "--tools", "read",
                   "--extension", str(Path(__file__).with_suffix(".ts")),
                   "--provider", "lalc-probe", "--model", model["id"], "--thinking",
                   (getattr(args, "reasoning_effort", None) or "high") if env["LALC_PI_THINKING"] == "1" else "off",
                   "--system-prompt", system_prompt]
        yield command, env, temporary, model
