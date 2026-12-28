"""处理 Cannot operate the game 弹窗：用 OCR 文字特征识别，避免依赖弹窗截图素材误匹配。

处理顺序：先尝试游戏网络优化（control.optimize_limbus_network，不启动也不重启游戏），
再重启客户端；网络优化只在最前面做一次，重试不重复。
"""
import re
import time

from lalc import RunContext

POPUP_NAME = "Cannot operate the game"
# 弹窗文案：Cannot operate the game. Shutting down now.
# 中文界面同一弹窗是「游戏无法运行。即将关闭游戏。」（Run 803 证据 803/3581：镜牢主循环连读四轮 unknown
# 后撞分支上限，交给本规则时弹窗仍未消失），英文文案在中文界面读不到，必须按中文兑底，
# 否则 detect 恒为 False，本规则不会介入。
POPUP_KEYWORDS = ("cannot operate", "游戏无法运行", "即将关闭游戏")
STARTUP_ASSET = "restart/clear_all_caches"
# 重启后判断游戏是否已到标题界面的 OCR 兑底文案：中文界面同一按钮是「清除所有缓存」
# （Run 803 证据 803/3610）。英文模板带 en 标签、中文界面永不命中，只靠模板会把已启动的游戏
# 当成没启动，白白重启 3 次（约 1.5 分钟）后才交还主流程。
STARTUP_KEYWORDS = ("clear all caches", "清除所有缓存", "清理所有缓存")
# 3 次重启尝试；单次等待取决于游戏启动耗时，不能按 2 秒轮询
MAX_RETRIES = 3
STARTUP_WAIT_SECONDS = 60
# 60 秒不是纯等待：每 POLL_INTERVAL_SECONDS 秒刷新一帧全屏 OCR，命中标题标志即提前结束等待。
# 轮询间隔由动作耗时（截图 + 全屏 OCR）决定，预算按截止时间计算，不用固定次数以免超出 60 秒。
POLL_INTERVAL_SECONDS = 3
# 命中标题标志后先等界面稳定，再点击屏幕中间把标题界面推过去
TITLE_SETTLE_SECONDS = 5


def _screen_text(ctx: RunContext, *, save: bool = True) -> str:
    """
    刷新截图并返回整屏 OCR 合并后的规范化小写文本。

    save=False 时只更新内存帧、不落盘，供等待期间的轮询减少证据占用。
    关键词与 OCR 原文都用同一套小写 + 空白折叠，避免 OCR 换行或多余空格拆开短语。
    """
    ctx.action("observe.capture_screen", save=save)
    result = ctx.action("observe.ocr") or {}
    items = result.get("items") or []
    merged = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    return re.sub(r"\s+", " ", merged).strip().lower()


def _game_started(ctx: RunContext, text: str) -> bool:
    """
    判断重启后游戏是否已经到标题界面：英文模板 restart/clear_all_caches 优先，
    中文界面用同一按钮的中文文案兜底。text 是同一帧的全屏 OCR 结果，不重复识别。
    素材与 OCR 都只读当前内存帧，调用方负责先刷新截图。
    """
    if ctx.action("observe.match_asset", asset=STARTUP_ASSET):
        return True
    return any(keyword in text for keyword in STARTUP_KEYWORDS)


def _optimize_network(ctx: RunContext) -> None:
    """
    重启前先尝试优选并应用游戏连接：扩展页无授权或优选失败时动作只返回普通结果，
    不抛错、不启动也不重启游戏，因此可以放在处理顺序最前面；
    结果只记录（status／reason），不影响后续重启与标题界面验收。
    """
    result = ctx.action("control.optimize_limbus_network") or {}
    ctx.log(
        f"重启前先尝试游戏网络优化：status={result.get('status')}，reason={result.get('reason')}",
        level="info",
    )


def _wait_title_flag(ctx: RunContext) -> bool:
    """
    在 STARTUP_WAIT_SECONDS 总预算内轮询标题标志，命中立即返回 True 结束等待。

    每轮先等待再刷新截图，避免在同一帧上重复判断；截图与 OCR 耗时计入预算，
    预算耗尽仍未命中返回 False。轮询次数受截止时间约束，不是无限循环。
    """
    deadline = time.monotonic() + STARTUP_WAIT_SECONDS
    max_polls = (STARTUP_WAIT_SECONDS + POLL_INTERVAL_SECONDS - 1) // POLL_INTERVAL_SECONDS
    for _ in range(max_polls):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        ctx.action("observe.wait", seconds=min(POLL_INTERVAL_SECONDS, remaining))
        text = _screen_text(ctx, save=False)
        if _game_started(ctx, text):
            return True
    return False


def detect(ctx: RunContext) -> bool:
    """只观察弹窗文字，不在检测阶段点击。"""
    text = _screen_text(ctx)
    found = any(keyword in text for keyword in POPUP_KEYWORDS)
    ctx.log(f"检测 {POPUP_NAME} 弹窗：{found}")
    return found


def recover(ctx: RunContext) -> None:
    """
    先在最前面尝试一次网络优化，再最多重启 3 次，每次在 60 秒预算内轮询标题标志；
    一旦命中就等 5 秒、点击屏幕中间并退出本规则，预算耗尽则重试，3 次都不中交还主流程。
    """
    _optimize_network(ctx)
    for attempt in range(1, MAX_RETRIES + 1):
        ctx.log(f"第{attempt}/{MAX_RETRIES}次处理 {POPUP_NAME} 弹窗，尝试重启游戏")
        ctx.action("control.restart_game")
        ctx.log(
            f"等待游戏启动，最多 {STARTUP_WAIT_SECONDS} 秒；"
            f"每 {POLL_INTERVAL_SECONDS} 秒检查一次标题标志，命中即提前结束等待"
        )
        if _wait_title_flag(ctx):
            # 保存命中标题标志的那一帧，作为点击前的现场证据
            ctx.action("observe.capture_screen")
            ctx.log(f"检测到标题界面标志，提前结束等待，{TITLE_SETTLE_SECONDS} 秒后点击屏幕中间")
            ctx.action("observe.wait", seconds=TITLE_SETTLE_SECONDS)
            meta = ctx.action("observe.capture_screen") or {}
            width = int(meta.get("width") or 0)
            height = int(meta.get("height") or 0)
            if width > 0 and height > 0:
                ctx.action("control.click", centerxy=(width // 2, height // 2))
                ctx.log("已点击屏幕中间，退出本次恢复规则，交还主流程观察", screenshot=True)
            else:
                ctx.log(
                    "未取到客户区尺寸，跳过点击屏幕中间，交还主流程观察",
                    level="warning",
                    screenshot=True,
                )
            return
        ctx.action("observe.capture_screen")
        ctx.log(
            f"第{attempt}/{MAX_RETRIES}次重启后等待 {STARTUP_WAIT_SECONDS} 秒仍未匹配到游戏启动标志",
            level="warning",
            screenshot=True,
        )

    ctx.log(
        f"{POPUP_NAME} 弹窗 {MAX_RETRIES} 次重启后仍未回到可识别界面，交还主流程继续观察",
        level="error",
        screenshot=True,
    )
