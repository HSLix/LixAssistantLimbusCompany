"""处理网络连接不稳定弹窗：按弹窗文案识别，重启游戏重新建立网络会话，最多 3 次。

现场（Run 803，1280x720）：标题界面上弹出「网络连接不稳定。」「请检查网络状态。」，
下方唯一按钮「确认」；英文界面同一弹窗是 Unstable Network Connection. / Please check your network status.。
点「确认」只让客户端在当前会话里重试，网络未恢复时弹窗会反复出现，因此本规则改为
control.restart_game 重启游戏重建连接；重启后以标题界面特征（Clear all caches／清除所有缓存）
回归、且弹窗文案不再出现作为就绪证据，单次最多等 2 分钟；次数或预算耗尽只记录后交还主流程。
处理顺序固定为「先尝试网络优化（control.optimize_limbus_network）→ 复查弹窗 → 重启」：
优化只负责优选并应用游戏连接，本身不启动或重启游戏，所以在最前面先做，只做一次。
"""
import re

from lalc import RunContext

POPUP_NAME = "网络连接不稳定"
# 弹窗文案（Run 803 现场 1280x720 实测：标题「网络连接不稳定。」文字中心 (631,333)、
# 说明「请检查网络状态。」(632,358)）。
# 英文界面同一弹窗是 Unstable Network Connection. / Please check your network status.，
# 两种语言都按规范化后（去空白与符号、保留汉字）的子串匹配。
# Run 867 现场（10:26，重启后的标题界面）实测到另一种英文写法：
# 「The network is unstable.」「Please check your Internet connection.」（文字中心 (639,334)/(639,359)），
# 归一化后是 thenetworkisunstable／pleasecheckyourinternetconnection，与上面的
# unstablenetwork／checkyournetwork 词序不同，旧关键字全部落空，detect 返 False，
# 本规则不介入，同一帧只剩 recovery.title_to_main 去点被弹窗挡住的标题界面，恢复链因此空转。
# 两种英文写法与两种中文写法都保留，不把同一弹窗拆成多条规则。
POPUP_KEYWORDS = (
    "网络连接不稳定",
    "请检查网络状态",
    "unstablenetwork",
    "networkconnectionisunstable",
    "checkyournetwork",
    "thenetworkisunstable",
    "pleasecheckyourinternetconnection",
)
# 3 次重启；单次等待取决于游戏启动与重新登录耗时，不能按 2 秒轮询
MAX_RETRIES = 3
STARTUP_WAIT_SECONDS = 120
# 等待按 10 秒分片执行（单次 observe.wait 上限 60 秒），暂停与取消仍由 observe.wait 响应
POLL_SECONDS = 10
# 就绪证据：标题界面左下角 Clear all caches（与 recovery.title_to_main 同一素材）
TITLE_ASSET = "restart/clear_all_caches"
# 中文界面同一按钮是「清除所有缓存」，英文模板带 en 标签、在中文界面不命中，需要 OCR 兜底
TITLE_TEXT_BOX = (150, 618, 340, 75)
TITLE_TEXT_KEYWORDS = ("clearallcaches", "清除所有缓存")


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，保留汉字，避免 OCR 断行影响文字匹配。"""
    return normalize_match_text(text)


def _ocr_items(ctx: RunContext) -> list[dict]:
    """识别当前已捕获帧，返回整屏 OCR 条目；不重新截图。"""
    result = ctx.action("observe.ocr") or {}
    return list(result.get("items") or [])


def _screen_text(items: list[dict]) -> str:
    """把整屏 OCR 条目合并成一个规范化文本，供弹窗文案匹配。"""
    return _norm(" ".join(str(item.get("text", "")) for item in items if item.get("text")))


def _popup_visible(items: list[dict]) -> bool:
    """当前帧是否出现网络连接不稳定弹窗的文案。"""
    text = _screen_text(items)
    return any(keyword in text for keyword in POPUP_KEYWORDS)


def _optimize_network(ctx: RunContext) -> None:
    """
    重启前先尝试优选并应用游戏连接：扩展页无授权或优选失败时动作只返回普通结果，
    不抛错、不启动也不重启游戏，因此可以放在处理顺序最前面；
    结果只记录（status／reason），不影响后续重启与验收。
    """
    result = ctx.action("control.optimize_limbus_network") or {}
    ctx.log(
        f"重启前先尝试游戏网络优化：status={result.get('status')}，reason={result.get('reason')}",
        level="info",
    )


def _region(meta: dict, box: tuple[int, int, int, int]) -> dict[str, int]:
    """把 1280x720 基准框换算成当前客户区像素矩形。"""
    width, height = int(meta["width"]), int(meta["height"])
    x, y, w, h = box
    return {
        "x": x * width // 1280,
        "y": y * height // 720,
        "width": max(1, w * width // 1280),
        "height": max(1, h * height // 720),
    }


def _title_visible(ctx: RunContext, meta: dict) -> bool:
    """
    当前帧是否已回到标题界面：英文模板 restart/clear_all_caches 优先，
    不命中时对左下角按钮区域 OCR，「清除所有缓存」文案命中即算标题界面。
    只读当前帧，不重新截图。
    """
    if ctx.action("observe.match_asset", asset=TITLE_ASSET):
        return True
    result = ctx.action("observe.ocr", region=_region(meta, TITLE_TEXT_BOX)) or {}
    text = _screen_text(list(result.get("items") or []))
    return any(_norm(keyword) in text for keyword in TITLE_TEXT_KEYWORDS)


def _wait_ready(ctx: RunContext) -> bool:
    """
    重启后有界等待：弹窗再次出现时提前返回 False（交给下一次重启处理），
    标题界面回归且弹窗不再出现时返回 True；预算耗尽只记录后返回 False。
    """
    waited = 0
    while waited < STARTUP_WAIT_SECONDS:
        ctx.action("observe.wait", seconds=POLL_SECONDS)
        waited += POLL_SECONDS
        meta = ctx.action("observe.capture_screen")
        if _popup_visible(_ocr_items(ctx)):
            ctx.log(f"重启后约{waited}秒又出现{POPUP_NAME}弹窗")
            return False
        if _title_visible(ctx, meta):
            ctx.log(f"重启后约{waited}秒已回到标题界面且{POPUP_NAME}弹窗消失")
            return True
    ctx.log(
        f"重启后等到 {STARTUP_WAIT_SECONDS} 秒仍未回到可识别的标题界面",
        level="warning",
        screenshot=True,
    )
    return False


def detect(ctx: RunContext) -> bool:
    """只观察弹窗文案，不在检测阶段点击。"""
    ctx.action("observe.capture_screen")
    found = _popup_visible(_ocr_items(ctx))
    ctx.log(f"检测 {POPUP_NAME} 弹窗：{found}")
    return found


def recover(ctx: RunContext) -> None:
    """
    处理顺序固定为「先优化网络、复查弹窗、再重启」：网络优化只在最前面做一次，不随重试重复；
    之后最多重启 3 次重建网络会话，每次重启后等标题界面回归且弹窗文案消失；
    次数或预算耗尽后只记录并交还主流程，不在旧帧上循环点击。
    """
    _optimize_network(ctx)
    for attempt in range(1, MAX_RETRIES + 1):
        if attempt == 1:
            ctx.action("observe.capture_screen")
            if not _popup_visible(_ocr_items(ctx)):
                ctx.log(f"{POPUP_NAME}弹窗已消失，本次不重启（网络优化已前置执行）")
                return
        ctx.log(f"第{attempt}/{MAX_RETRIES}次处理{POPUP_NAME}弹窗，重启游戏重新建立网络连接")
        ctx.action("control.restart_game")
        if _wait_ready(ctx):
            ctx.log(f"第{attempt}次重启后已回到标题界面且弹窗消失，交还主流程继续观察")
            return
        ctx.log(
            f"第{attempt}/{MAX_RETRIES}次重启后仍未回到干净的标题界面，网络可能持续异常",
            level="warning",
            screenshot=True,
        )

    ctx.log(
        f"{POPUP_NAME}弹窗 {MAX_RETRIES} 次重启后仍未恢复，交还主流程继续观察",
        level="error",
        screenshot=True,
    )
