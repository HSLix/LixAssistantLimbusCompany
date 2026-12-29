"""镜牢寻路界面：点 Dungeon Progress 弹窗的 To Window，再按 Enter，确认已离开寻路界面。"""
import re

from lalc import RunContext, step

# 寻路界面标识：右上角齿轮下方的三个按钮，命中两个及以上就算寻路界面
# Dungeon Progress 弹窗：标题是弹窗独有文案，To Window 是弹窗里横排第四个按钮
POPUP_REGION = {"x": 350, "y": 165, "width": 580, "height": 400}
POPUP_KEYWORD = "dungeonprogress"
TO_WINDOW_POINT = (739, 452)
TO_WINDOW_WAIT = 1.5
# 按 Enter 后的固定等待秒数；是否已离开寻路界面交给上层下一轮重新观察
AFTER_ENTER_SECONDS = 1.0


from lalc import normalize_match_text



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
    """去掉空白和符号并转小写，避免 OCR 断行影响弹窗标题匹配。"""
    return normalize_match_text(text)


def _texts(ctx: RunContext, frame_ocr: dict, region: dict[str, int]) -> str:
    """对当前帧指定区域做 OCR，返回合并后的规范化小写文本；不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, region) or {}
    items = result.get("items") or []
    joined = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    return _norm(joined)


def condition(ctx: RunContext, *, popup_text: str | None = None) -> bool:
    """查 Dungeon Progress 弹窗是否仍在；已离开时不点 To Window。"""
    frame_ocr = {}
    if popup_text is None:
        popup_text = _texts(ctx, frame_ocr, POPUP_REGION)
    return POPUP_KEYWORD in _norm(popup_text)


@step
def execute(ctx: RunContext) -> None:
    """
    先截图复查入口：寻路界面标识已消失（已离开）时零输入返回；
    Dungeon Progress 弹窗不在时也不做任何输入；
    否则点一次 To Window 固定坐标、等 1.5 秒让新弹窗出现，再按一次 Enter，
    等固定 1 秒后交回。是否已离开寻路界面由 sub_workflow.mirror_exit 下一轮重新观察。
    """
    ctx.action("observe.capture_screen")
    if not ctx.condition("step.mirror_exit_leave_path"):
        ctx.log("Dungeon Progress 弹窗不在，本轮不做任何输入", level="warning", screenshot=True)
        return

    ctx.action("control.click", centerxy=TO_WINDOW_POINT)
    ctx.log(f"点击 Dungeon Progress 弹窗的 To Window 固定坐标 {TO_WINDOW_POINT}")
    ctx.action("observe.wait", seconds=TO_WINDOW_WAIT)
    ctx.action("control.key_press", key="enter")
    ctx.log(f"在新弹窗按 Enter 确认回主界面，等 {AFTER_ENTER_SECONDS} 秒后交回")
    ctx.action("observe.wait", seconds=AFTER_ENTER_SECONDS)
