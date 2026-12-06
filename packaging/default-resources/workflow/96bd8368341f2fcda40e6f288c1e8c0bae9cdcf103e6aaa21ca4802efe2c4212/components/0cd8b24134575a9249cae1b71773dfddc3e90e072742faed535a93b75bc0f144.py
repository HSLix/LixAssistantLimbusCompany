"""在镜牢入口链复查当前页面并点击一次固定位置。"""

from lalc import RunContext, step, ocr_condition_args


def condition(ctx: RunContext, *, text: str) -> bool:
    """检查调用方从当前全屏 OCR 筛出的页面标志。"""
    return any(word in text.casefold() for word in ("inferno", "地狱"))


@step
def execute(ctx: RunContext) -> None:
    """用新帧复查等待、弹窗和目标页；匹配才点击一次。"""
    meta = ctx.action("observe.capture_screen")
    items = (ctx.action("observe.ocr") or {}).get("items") or []
    ocr = ocr_condition_args({"items": items})
    if ctx.condition("step.wait_normal_transition", width=meta["width"], height=meta["height"], **ocr):
        return
    if ctx.condition("sub_workflow.mirror_enter", **ocr) != "drive":
        ctx.log("新帧已不适用入口点击，本轮不操作", level="warning", screenshot=True)
        return
    ctx.action("control.click", centerxy=(443, 220))
