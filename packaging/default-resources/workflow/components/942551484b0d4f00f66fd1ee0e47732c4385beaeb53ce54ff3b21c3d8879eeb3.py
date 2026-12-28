"""处理 This request has already been processed 弹窗：重启客户端重新与服务端同步，最多 2 次。

现场（Run 867 证据 867/1975，1280x720）：楼层饰品页（Acquire E.G.O Gift）上弹出
「This request has already been processed.」「Please restart the game to synchronize.」，居中一个 Close。
弹窗压暗下层页面但下层模板仍然命中，task.mirror 把被盖住的饰品页当成业务页，连续四轮点卡片与
Select（第 20~23 轮）后在第四次命中分支时报 workflow_branch_limit。
点 Close 只关掉提示、不消除客户端与服务端的不同步，游戏自己要求重启，因此本规则直接
control.restart_game，重启后在预算内等待标题界面（Clear all caches／清除所有缓存）回归且弹窗消失；
命中即交还主流程，标题界面推进仍由 recovery.title_to_main 负责。次数或预算耗尽只记录后交还。
中文界面文案本轮没有现场证据，暂只按英文文案识别（待补中文关键字）。
"""
from lalc import RunContext, normalize_match_text

POPUP_NAME = "This request has already been processed"
# 弹窗文案：This request has already been processed. / Please restart the game to synchronize.
# 与 OCR 原文使用同一套规范化（去空白与符号、转小写），OCR 断行或断字不影响匹配。
POPUP_KEYWORDS = (
    "thisrequesthasalreadybeenprocessed",
    "pleaserestartthegametosynchronize",
)
# 重启次数与单次等待预算：游戏启动与重新登录的耗时决定不能用 2 秒轮询
MAX_RETRIES = 2
STARTUP_WAIT_SECONDS = 120
# 等待按 5 秒分片执行（单次 observe.wait 上限 60 秒），暂停与取消仍由 observe.wait 响应
POLL_SECONDS = 5
# 就绪证据：标题界面左下角 Clear all caches（与 recovery.title_to_main 同一素材）
TITLE_ASSET = "restart/clear_all_caches"
# 中文界面同一按钮是「清除所有缓存」，英文模板带 en 标签、在中文界面不命中，需要 OCR 兜底
TITLE_TEXT_KEYWORDS = ("clearallcaches", "清除所有缓存")
# 仍压着这些弹窗就不算就绪，交给对应规则或下一轮检测处理
BLOCKING_KEYWORDS = POPUP_KEYWORDS + ("scheduledmaintenance", "cannotoperatethegame")


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，保留汉字，避免 OCR 断行影响文字匹配。"""
    return normalize_match_text(text)


def _frame_text(ctx: RunContext, *, save: bool = True) -> str:
    """
    刷新截图并对整个客户区做一次 OCR，返回规范化文本。

    save=False 时只更新内存帧、不落盘，供有界等待期间轮询以减少证据占用；
    同一帧的文字只识别一次，弹窗与标题界面都用这份结果判定。
    """
    ctx.action("observe.capture_screen", save=save)
    result = ctx.action("observe.ocr") or {}
    items = result.get("items") or []
    return _norm(" ".join(str(item.get("text", "")) for item in items if item.get("text")))


def _popup_visible(text: str) -> bool:
    """当前帧文字里是否出现本弹窗的文案。"""
    return any(keyword in text for keyword in POPUP_KEYWORDS)


def _title_visible(ctx: RunContext, text: str) -> bool:
    """
    当前帧是否已回到标题界面：英文模板 restart/clear_all_caches 优先，
    不命中时用同一按钮的中文文案兜底。只读当前内存帧，不重新截图。
    """
    if ctx.action("observe.match_asset", asset=TITLE_ASSET):
        return True
    return any(keyword in text for keyword in TITLE_TEXT_KEYWORDS)


def _wait_title_ready(ctx: RunContext) -> bool:
    """
    重启后有界等待：弹窗再次出现时提前返回 False（交给下一次重启处理），
    标题界面回归且没有阻挡弹窗时返回 True；预算耗尽只记录后返回 False。
    每轮先等待再刷新截图，不在同一帧上重复判断。
    """
    waited = 0
    while waited < STARTUP_WAIT_SECONDS:
        ctx.action("observe.wait", seconds=POLL_SECONDS)
        waited += POLL_SECONDS
        text = _frame_text(ctx, save=False)
        if _popup_visible(text):
            ctx.log(f"重启后约{waited}秒又出现同一弹窗提示，客户端仍未同步")
            return False
        if _title_visible(ctx, text):
            ctx.log(f"重启后约{waited}秒已回到标题界面且弹窗消失")
            return True
    ctx.log(
        f"重启后等到 {STARTUP_WAIT_SECONDS} 秒仍未回到可识别的标题界面",
        level="warning",
        screenshot=True,
    )
    return False


def detect(ctx: RunContext) -> bool:
    """只观察弹窗文案，不在检测阶段点击或重启。"""
    text = _frame_text(ctx)
    found = _popup_visible(text)
    ctx.log(f"检测 {POPUP_NAME} 弹窗：{found}")
    return found


def recover(ctx: RunContext) -> None:
    """
    先复查弹窗是否还在，之后最多重启 2 次，每次在预算内等标题界面回归且弹窗消失；
    命中即交还主流程（标题界面推进由 recovery.title_to_main 负责），
    次数或预算耗尽只记录当前情况后交还，不在旧帧上循环点击。
    """
    if not _popup_visible(_frame_text(ctx)):
        ctx.log(f"{POPUP_NAME} 弹窗已消失，无需重启")
        return

    for attempt in range(1, MAX_RETRIES + 1):
        ctx.log(
            f"第{attempt}/{MAX_RETRIES}次处理 {POPUP_NAME} 弹窗，"
            f"重启游戏重新与服务端同步（点 Close 不会消除不同步）"
        )
        ctx.action("control.restart_game")
        if _wait_title_ready(ctx):
            ctx.log("重启后已回到干净的标题界面，交还主流程重新观察")
            return
        ctx.log(
            f"第{attempt}/{MAX_RETRIES}次重启后仍未回到干净的标题界面，客户端可能仍不同步",
            level="warning",
            screenshot=True,
        )

    ctx.log(
        f"{POPUP_NAME} 弹窗 {MAX_RETRIES} 次重启后仍未恢复，交还主流程继续观察",
        level="error",
        screenshot=True,
    )
