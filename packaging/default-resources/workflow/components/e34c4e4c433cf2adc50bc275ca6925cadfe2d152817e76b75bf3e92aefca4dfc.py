"""事件判定结算页：右下角出现 Continue 时尝试点击一次。"""
from lalc import RunContext, normalize_match_text, step

# 右下角 Continue 按钮区域与固定点击坐标（1280x720 客户区）
CONTINUE_REGION = {"x": 1020, "y": 590, "width": 240, "height": 120}
CONTINUE_KEYWORD = "continue"
CONTINUE_POINT = (1131, 647)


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
    """去掉空白和符号并转小写，避免 OCR 断行影响文字匹配。"""
    return normalize_match_text(text)


def condition(ctx: RunContext, *, observed_text: str | None = None) -> bool:
    """当前帧右下角是否还有 Continue 文字，作为结算页判据。"""
    frame_ocr = {}
    if observed_text is not None:
        return CONTINUE_KEYWORD in _norm(observed_text)
    result = _frame_ocr(ctx, frame_ocr, CONTINUE_REGION) or {}
    items = result.get("items") or []
    joined = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    return CONTINUE_KEYWORD in _norm(joined)


@step
def execute(ctx: RunContext) -> None:
    """复查当前操作入口，适用时仅点击一次。"""
    ctx.action("observe.capture_screen")
    if not ctx.condition("step.event_continue"):
        ctx.log("右下角没有 Continue，当前不在判定结算页", level="warning", screenshot=True)
        return

    point_x, point_y = CONTINUE_POINT
    ctx.log(f"结算页点击右下角 Continue ({point_x}, {point_y})")
    ctx.action("control.click", x=point_x, y=point_y)
