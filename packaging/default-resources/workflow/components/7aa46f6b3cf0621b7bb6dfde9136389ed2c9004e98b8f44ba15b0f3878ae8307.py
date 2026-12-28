"""处理 Server Error 弹窗，这个弹窗在需要联网的情况下可能出现。

处理顺序固定为「进入规则先做一次网络优化 → 复查弹窗 → 按冷却点重试」：
优化只优选并应用游戏连接，不启动也不重启游戏，失败时返回普通结果，
所以放在最前面执行且只做一次；点击 Retry／重试仍保持原有的五秒冷却。
"""
import re

from lalc import RunContext

POPUP_NAME = "Server Error"
# 弹窗文案随游戏语言变化，先规范化再包含匹配：
#   英文：A server error has occurred. Please try again in a moment.
#   中文：服务器发生错误。请稍后再试。
POPUP_KEYWORDS = ("servererror", "服务器发生错误")
# 弹窗按钮文案：英文 Retry / 中文 重试（两者都识别，避免只适配单一语言）
RETRY_LABELS = ("retry", "重试")
# 重试按钮在 1280x720 客户区中的回退坐标（中文弹窗实测中心 (737,467)）
RETRY_FALLBACK = (740, 465)
# 右上角的 Connecting 提示：仍在重连时不能认为恢复完成
CONNECTING_REGION = {"x": 1000, "y": 0, "width": 250, "height": 120}
CONNECTING_KEYWORDS = ("connecting", "正在连接", "连接中")
# 重试按钮有五秒冷却，点击前至少等够冷却
RETRY_COOLDOWN_SECONDS = 5
# 内部有界重试 7 次，每次点击 Retry 后先等冷却再等 2 秒；耗尽后交还主流程，
# 由外部「恢复规则→重试→恢复规则」再次介入
MAX_RETRIES = 7
POLL_SECONDS = 2


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，避免 OCR 断行或断字影响文字匹配。

    这里必须保留汉字范围（\\u4e00-\\u9fff）：早期实现只留 a-z0-9，中文界面下
    整段文案会被清空，导致中文弹窗永远识别不到。
    """
    return normalize_match_text(text)


def _ocr_items(ctx: RunContext) -> list[dict]:
    """刷新截图并返回整屏 OCR 条目。"""
    ctx.action("observe.capture_screen")
    result = ctx.action("observe.ocr") or {}
    return list(result.get("items") or [])


def _items_text(items: list[dict]) -> str:
    """把 OCR 条目合并成规范化小写文本。"""
    joined = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    return _norm(joined)


def _popup_keyword(items: list[dict]) -> str | None:
    """返回命中的弹窗关键字（英文或中文），未命中返回 None。"""
    text = _items_text(items)
    for keyword in POPUP_KEYWORDS:
        if _norm(keyword) in text:
            return keyword
    return None


def _popup_visible(items: list[dict]) -> bool:
    """OCR 文本里出现 Server Error 文案（英文或中文）即认为弹窗存在。"""
    return _popup_keyword(items) is not None


def _retry_center(items: list[dict]) -> tuple[int, int] | None:
    """找出文字为 Retry／重试 的按钮中心，识别不到时返回 None。"""
    labels = {_norm(label) for label in RETRY_LABELS}
    for item in items:
        if _norm(item.get("text", "")) not in labels:
            continue
        center = item.get("centerxy")
        if center:
            return (int(center[0]), int(center[1]))
    return None


def _connecting(ctx: RunContext) -> bool:
    """OCR 检查右上角是否仍在显示 Connecting／正在连接（中英文都识别）。"""
    ocr = ctx.action("observe.ocr", region=CONNECTING_REGION) or {}
    text = _norm(" ".join(str(item.get("text", "")) for item in ocr.get("items", [])))
    return any(_norm(keyword) in text for keyword in CONNECTING_KEYWORDS)


def _optimize_network(ctx: RunContext) -> None:
    """
    重试前先尝试优选并应用游戏连接：扩展页无授权或优选失败时动作只返回普通结果，
    不抛错、不启动也不重启游戏，因此放在处理顺序最前面；结果只记录（status／reason）。
    """
    result = ctx.action("control.optimize_limbus_network") or {}
    ctx.log(
        f"重试前先尝试游戏网络优化：status={result.get('status')}，reason={result.get('reason')}",
        level="info",
    )


def detect(ctx: RunContext) -> bool:
    """只观察弹窗文字，不在检测阶段点击。"""
    found = _popup_visible(_ocr_items(ctx))
    ctx.log(f"检测 {POPUP_NAME} 弹窗：{found}")
    return found


def recover(ctx: RunContext) -> None:
    """
    处理顺序固定为「先优化网络、复查弹窗、再按五秒冷却逐次点击 重试/Retry」：
    网络优化只在进入规则时做一次，不随重试重复；之后直到弹窗文案和
    Connecting／正在连接 都不再出现才认为恢复完成。
    """
    _optimize_network(ctx)
    for attempt in range(1, MAX_RETRIES + 1):
        items = _ocr_items(ctx)
        if not _popup_visible(items):
            if _connecting(ctx):
                ctx.log(f"{POPUP_NAME} 弹窗已消失但仍在 Connecting，继续等待重连结果")
                ctx.action("observe.wait", seconds=POLL_SECONDS)
                continue
            ctx.log(f"{POPUP_NAME} 弹窗已消失，恢复成功")
            return

        ctx.log(
            f"第{attempt}/{MAX_RETRIES}次处理 {POPUP_NAME} 弹窗，"
            f"等待 {RETRY_COOLDOWN_SECONDS} 秒冷却后点击重试/Retry"
        )
        ctx.action("observe.wait", seconds=RETRY_COOLDOWN_SECONDS)

        items = _ocr_items(ctx)
        if not _popup_visible(items):
            ctx.log("等待冷却期间弹窗已消失，交回主流程")
            return

        center = _retry_center(items)
        if center:
            ctx.log(f"点击识别到的重试/Retry @ {center}")
            ctx.action("control.click", centerxy=center)
        else:
            ctx.log(
                f"未识别到重试/Retry 文本，点击回退坐标 {RETRY_FALLBACK}",
                level="warning",
                screenshot=True,
            )
            ctx.action("control.click", x=RETRY_FALLBACK[0], y=RETRY_FALLBACK[1])
        ctx.action("observe.wait", seconds=POLL_SECONDS)

    if _popup_visible(_ocr_items(ctx)):
        ctx.log(
            f"{POPUP_NAME} 弹窗 {MAX_RETRIES} 次重试后仍未消失，交还主流程继续观察",
            level="error",
            screenshot=True,
        )
        return
    ctx.log(f"{POPUP_NAME} 弹窗已消失，恢复成功")

