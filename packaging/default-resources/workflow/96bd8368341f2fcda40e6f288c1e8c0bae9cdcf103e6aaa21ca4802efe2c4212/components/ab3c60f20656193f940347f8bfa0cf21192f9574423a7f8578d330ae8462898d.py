"""处理标题界面询问是否下载数据的弹窗；判定改用整屏 OCR 正文文案，中英文都覆盖。

模板 popup/download_data_notice 在共享库里只有一张英文截图（没有带 zh 标签的第二张），
中文界面永远匹配不到，所以本规则、recovery.downloading、recovery.title_to_main 与
step.check_game_ready 的弹窗判定统一改成同一组正文文案关键字。
处理顺序与重启类规则一致：先尝试一次网络优化（control.optimize_limbus_network），再点 Confirm。
"""
from lalc import RunContext, normalize_match_text

POPUP_NAME = "Download data notice"
# 弹窗正文文案标识（已按 normalize_match_text 规则规范化：小写、去空格与标点，保留汉字），
# 命中任一即认为弹窗存在。
# 英文：You will be returned to the title screen if your device has insufficient storage space
#       A direct Internet connection (Wi-Fi) is recommended
# 中文：当设备空间不足时，将会返回标题界面
#       推荐在Wi-Fi环境下进行下载（规范化后 Wi-Fi → wifi）
POPUP_TEXT_KEYWORDS = (
    "youwillbereturnedtothetitlescreen",
    "insufficientstoragespace",
    "directinternetconnection",
    "wifiisrecommended",
    "当设备空间不足时",
    "将会返回标题界面",
    "推荐在wifi环境下进行下载",
)
# Confirm 按钮在 1280x720 客户区中的固定坐标（中英文弹窗布局一致，按钮文字不入判据）
CONFIRM_X = 747
CONFIRM_Y = 457
# 3 次 × 2 秒；耗尽后交还主流程，由外部「恢复规则→重试→恢复规则」再次介入
MAX_RETRIES = 3
POLL_SECONDS = 2
# 弹窗消失后，最多再观察 10 次×2 秒，确认下载中状态已经出现
START_POLLS = 10


def _popup_text(ctx: RunContext) -> str:
    """对当前帧整屏 OCR 一次，返回全部条目合并后的规范化文本；不刷新截图。"""
    result = ctx.action("observe.ocr") or {}
    items = result.get("items") or []
    return normalize_match_text(
        " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    )


def _hits(ctx: RunContext) -> list[str]:
    """对当前帧判定下载询问弹窗，返回命中的正文关键字；不刷新截图。"""
    text = _popup_text(ctx)
    return [keyword for keyword in POPUP_TEXT_KEYWORDS if keyword in text]


def _optimize_network(ctx: RunContext) -> None:
    """
    点 Confirm 前先尝试优选并应用游戏连接（与 recovery.popup_unstable_network 等重启类规则同一做法）：
    扩展页无授权或优选失败时动作只返回普通结果，不抛错、不启动也不重启游戏，
    因此可以放在处理顺序最前面，只做一次；结果只记录（status／reason），不影响后续点击与下载。
    """
    result = ctx.action("control.optimize_limbus_network") or {}
    ctx.log(
        f"点 Confirm 前先尝试游戏网络优化：status={result.get('status')}，reason={result.get('reason')}",
        level="info",
    )


def _download_started(ctx: RunContext) -> bool:
    """OCR 找下载中特征：Download／下载字样或独立百分比，用于确认点击 Confirm 后真的开始下载。"""
    ctx.action("observe.capture_screen")
    ocr = ctx.action("observe.ocr") or {}
    for item in ocr.get("items", []):
        text = str(item.get("text", "")).strip()
        if not text:
            continue
        if "download" in text.casefold() or "下载" in text:
            return True
        if text.endswith("%") and any(char.isdigit() for char in text):
            return True
    return False


def detect(ctx: RunContext) -> bool:
    """只观察弹窗正文文案，不在检测阶段点击。"""
    ctx.action("observe.capture_screen")
    hits = _hits(ctx)
    ctx.log(f"检测 {POPUP_NAME} 弹窗：命中正文文案 {hits}，判定 {bool(hits)}")
    return bool(hits)


def recover(ctx: RunContext) -> None:
    """先做一次网络优化，再点 Confirm 让游戏开始下载；确认下载中状态出现后交给下载中的恢复规则。"""
    _optimize_network(ctx)
    for attempt in range(1, MAX_RETRIES + 1):
        ctx.action("observe.capture_screen")
        hits = _hits(ctx)

        if not hits:
            ctx.log(f"{POPUP_NAME} 弹窗已消失，开始确认下载中状态")
            for _ in range(START_POLLS):
                if _download_started(ctx):
                    ctx.log("已观察到下载中特征，剩余的下载等待交给下载中的恢复规则")
                    return
                ctx.action("observe.wait", seconds=POLL_SECONDS)
            ctx.log("弹窗已消失，但暂未观察到下载中特征，下载中的恢复规则会继续观察", level="warning")
            return

        ctx.log(
            f"{POPUP_NAME} 弹窗存在（命中正文文案 {hits}），点击 Confirm 开始下载（第{attempt}次）"
        )
        ctx.action("control.click", x=CONFIRM_X, y=CONFIRM_Y)
        ctx.action("observe.wait", seconds=POLL_SECONDS)

    ctx.log(
        f"{POPUP_NAME} 弹窗 {MAX_RETRIES} 次点击 Confirm 后仍未消失，交还主流程继续观察",
        level="error",
        screenshot=True,
    )
