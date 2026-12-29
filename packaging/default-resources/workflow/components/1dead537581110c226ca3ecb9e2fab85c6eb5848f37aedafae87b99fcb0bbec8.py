"""事件「选择事件效果」页的一次局部尝试：点选一张效果卡片后再点「确认」，两组动作都在本步完成。"""
from lalc import RunContext, normalize_match_text, step

# 「选择事件效果」页的页内特征（1280x720 客户区，Run 803 现场）：
# 标题「选择事件效果」文字中心 (641,171)；两张效果卡片的名字在同一行 y≈278，说明文字在 y≈331–393；
# 两张卡片下方居中是「确认」按钮，文字中心 (654,514)。
# 该页按 Enter 完全不推进（Run 803 第 5–11 轮作为 unknown 分支连按 7 次画面不变），必须点卡片再点确认
TITLE_REGION = {"x": 500, "y": 140, "width": 300, "height": 60}
CN_TITLE_KEYWORD = "选择事件效果"
# 英文界面的同名标题按中文标题直译推断，尚未现场采集：只用于把英文界面也认成同一页，不参与中文判定
EN_TITLE_KEYWORD = "selecteventeffect"
# 效果名字行：按这一行的 OCR 结果取最左一张卡片，点击点直接取该文字中心，语言无关。
# 名字行识别不到时退回 Run 803 现场的左卡片名字位置
CARD_TITLE_REGION = {"x": 260, "y": 240, "width": 760, "height": 70}
CARD_TITLE_MIN_SCORE = 0.7
FALLBACK_CARD_POINT = (475, 278)
# 确认按钮区与文字；识别不到时退回 Run 803 现场的确认按钮位置
CONFIRM_REGION = {"x": 480, "y": 470, "width": 320, "height": 90}
CONFIRM_KEYWORDS = ("确认", "confirm")
FALLBACK_CONFIRM_POINT = (654, 514)
# 点选卡片后在同一次调用内还要重新截图确认并点「确认」，这里保留 0.5 秒等按钮变亮；
# 点确认后不再自带尾等待：由 sub_workflow.event 循环顶部统一等待 0.5 秒并重新截图验收
CARD_WAIT_SECONDS = 0.5


def _frame_ocr(ctx: RunContext, frame: dict, region: dict | None = None) -> dict:
    """仅在本次调用的同一截图内共享整屏结果。区域使用客户区像素坐标。"""
    if "items" not in frame:
        frame.update(ctx.action("observe.ocr") or {"items": []})
    if region is None:
        return frame
    x, y = region["x"], region["y"]
    return {"items": [item for item in frame["items"]
                      if x <= item["centerxy"][0] < x + region["width"]
                      and y <= item["centerxy"][1] < y + region["height"]]}


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，供英文标题与按钮文字匹配使用。"""
    return normalize_match_text(text)


def _title_text(ctx: RunContext, frame_ocr: dict) -> str:
    """标题区的原始文字（保留中文），不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, TITLE_REGION) or {}
    return " ".join(
        str(item.get("text", "")) for item in (result.get("items") or []) if item.get("text")
    )


def condition(ctx: RunContext, *, observed_text: str | None = None) -> bool:
    """标题区读到「选择事件效果」（或推断的英文标题）就认为仍在这一页。"""
    frame_ocr = {}
    text = _title_text(ctx, frame_ocr) if observed_text is None else observed_text
    return CN_TITLE_KEYWORD in text or EN_TITLE_KEYWORD in _norm(text)


def _card_point(ctx: RunContext, frame_ocr: dict) -> tuple[list[int], str]:
    """取最左一张效果卡片的名字中心作为点击点；名字行没有可用识别结果时退回固定坐标。"""
    result = _frame_ocr(ctx, frame_ocr, CARD_TITLE_REGION) or {}
    items = [
        item
        for item in (result.get("items") or [])
        if str(item.get("text") or "").strip()
        and float(item.get("score", 0.0)) >= CARD_TITLE_MIN_SCORE
    ]
    if not items:
        return list(FALLBACK_CARD_POINT), ""
    items.sort(key=lambda item: int((item.get("centerxy") or (0, 0))[0]))
    first = items[0]
    center = first.get("centerxy") or FALLBACK_CARD_POINT
    return [int(center[0]), int(center[1])], str(first.get("text"))


def _confirm_point(ctx: RunContext, frame_ocr: dict) -> tuple[list[int], bool]:
    """确认按钮文字中心；读不到时退回固定坐标，第二个返回值标明是否由 OCR 定位。"""
    result = _frame_ocr(ctx, frame_ocr, CONFIRM_REGION) or {}
    for item in result.get("items") or []:
        text = str(item.get("text", ""))
        if not text:
            continue
        if any(word in text for word in CONFIRM_KEYWORDS) or "confirm" in _norm(text):
            center = item.get("centerxy") or FALLBACK_CONFIRM_POINT
            return [int(center[0]), int(center[1])], True
    return list(FALLBACK_CONFIRM_POINT), False


@step
def execute(ctx: RunContext) -> None:
    """
    事件「选择事件效果」页的一次局部尝试，进入后只做一组固定动作，不声明该页已经结束：
    1. 先重新截图：标题区读不到「选择事件效果」就零输入返回，交回上层按页面状态处理。
    2. 点选最左一张效果卡片一次（取名字行的 OCR 中心，读不到时用现场固定坐标），
       等 CARD_WAIT_SECONDS 秒后重新截图。
    3. 仍在这一页时再点一次「确认」（按按钮文字定位，读不到时用现场固定坐标），
       点击后直接返回；点选卡片后若页面已变化，就不再点确认。
    效果是否生效、是否已退出该页，都由上层下一轮重新截图验收：
    本步不轮询、不重复点同一张卡片，也不返回任何局部结果。
    """
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if not ctx.condition("step.event_effect_pick", observed_text=_title_text(ctx, frame_ocr)):
        ctx.log(
            "标题区没有「选择事件效果」，当前不在效果选择页，本步不点击",
            level="warning",
            screenshot=True,
        )
        return

    (card_x, card_y), card_text = _card_point(ctx, frame_ocr)
    ctx.log(
        f"点选效果卡片一次 ({card_x}, {card_y})"
        + (f"：{card_text}" if card_text else "（名字行未识别，使用现场固定坐标）")
    )
    ctx.action("control.click", x=card_x, y=card_y)
    ctx.action("observe.wait", seconds=CARD_WAIT_SECONDS)
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if not ctx.condition("step.event_effect_pick", observed_text=_title_text(ctx, frame_ocr)):
        ctx.log("点选效果后已离开效果选择页，不再点确认，交回上层重新分派", screenshot=True)
        return

    (confirm_x, confirm_y), located = _confirm_point(ctx, frame_ocr)
    ctx.log(
        f"点击「确认」 ({confirm_x}, {confirm_y})"
        + ("" if located else "（按钮文字未识别，使用现场固定坐标）")
    )
    ctx.action("control.click", x=confirm_x, y=confirm_y)
