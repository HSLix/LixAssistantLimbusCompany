"""事件判定提示面板（右上角 Advantage／中文「有利」）：复查入口后点击一次右下角固定坐标推进，是否推进交回上层重新观察。"""
from lalc import RunContext, normalize_match_text, step

# 判定提示面板：右上角 Advantage／Disadvantage 提示条所在区域（1280x720 客户区）
ADVANTAGE_REGION = {"x": 820, "y": 100, "width": 380, "height": 100}
ADVANTAGE_KEYWORD = "advantage"
DISADVANTAGE_KEYWORD = "disadvantage"
# 中文界面：提示条写作「有利」（Run 747 现场文字中心 (943,146)「色欲/暴食有利」）。
# 英文关键字在中文界面永远读不到（_norm 只保留字母数字），必须用区域原始文字判断；
# 中文不利是「不利」，不含「有利」子串，不冲突
CN_ADVANTAGE_KEYWORD = "有利"
# 右下角固定落点：与判定结算页、（事件）结果页共用同一位置，避免依赖按钮文案；
# 这块画面右下角的 SKIP 此时不可用，只点一次固定坐标，不再按 Enter；
# 点击后不再自带尾等待：由 sub_workflow.event 循环顶部统一等待 0.5 秒并重新截图验收
ADVANTAGE_CLICK_POINT = (1140, 650)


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
    """去掉空白和符号并转小写，避免 OCR 断行或断字影响文字匹配。"""
    return normalize_match_text(text)


def _region_text(ctx: RunContext, frame_ocr: dict, region: dict[str, int]) -> str:
    """对当前帧指定区域做一次局部 OCR，返回原始文字（含中文）；不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, region) or {}
    items = result.get("items") or []
    return " ".join(str(item.get("text", "")) for item in items if item.get("text"))


def condition(ctx: RunContext, *, observed_text: str | None = None) -> bool:
    """右上角提示条是否读到 Advantage 或中文「有利」：英文 Disadvantage 含同样子串，先排除再判断。"""
    frame_ocr = {}
    raw = _region_text(ctx, frame_ocr, ADVANTAGE_REGION) if observed_text is None else observed_text
    text = _norm(raw)
    if ADVANTAGE_KEYWORD in text and DISADVANTAGE_KEYWORD not in text:
        return True
    return CN_ADVANTAGE_KEYWORD in raw


@step
def execute(ctx: RunContext) -> None:
    """
    事件判定提示面板的一次局部尝试：
    1. 先重新截图复查入口：右上角没有 Advantage／中文「有利」（含已推进到选人页、叙述页等情况）时零输入返回；
    2. 确认仍在判定提示面板时，只点击一次右下角固定坐标 ADVANTAGE_CLICK_POINT，
       不再按 Enter（面板上的 Enter 不稳定），点击后直接返回。
    是否已离开面板、是否进入判定选人页都由 sub_workflow.event 下一轮重新截图验收：
    本步不轮询、不重试，也不返回任何局部结果。
    """
    ctx.action("observe.capture_screen")
    if not ctx.condition("step.event_advantage_proceed"):
        ctx.log("右上角没有 Advantage／有利 判定提示，本步不点击", level="warning", screenshot=True)
        return

    click_x, click_y = ADVANTAGE_CLICK_POINT
    ctx.log(
        f"右上角识别到 Advantage／有利 判定提示，点击右下角固定坐标 ({click_x}, {click_y}) 一次推进判定（不按 Enter）"
    )
    ctx.action("control.click", x=click_x, y=click_y)
