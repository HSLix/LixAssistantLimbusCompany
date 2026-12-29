"""主界面之上的活动签到页（Attendance／Catch-up）：识别后点一次右上角关闭按钮回到主界面。"""
import re

from lalc import RunContext, step

# 活动签到页底部两个页签「Attendance」「Catch-up」所在区域（1280x720 客户区）：
# Run 1037 第 28~34 轮现场文字中心为 Attendance (734,570)、Catch-up (732,592)。
# 区域只包这两个页签，避开上方活动标题与左侧签到格；其它页面不会同时出现这两个词。
TABS_REGION = {"x": 660, "y": 545, "width": 170, "height": 70}
# 归一化后必须同时命中的两个页签词（现场帧原文：Attendance / Catch-up）
TAB_KEYWORDS = ("attendance", "catchup")
# 右上角红色圆形关闭按钮（X）的固定坐标（Run 1037 现场帧同一位置）
CLOSE_POINT = (1152, 162)
# 中文界面下同一页签的文案尚未现场采集（TODO：补中文页签关键词），当前只按现场英文页签识别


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
    """去掉空白与符号并转小写，避免 OCR 断行影响英文页签匹配。"""
    return normalize_match_text(text)


def _tabs_text(ctx: RunContext, frame_ocr: dict) -> str:
    """对当前帧页签区域做一次局部 OCR，返回原始文字；不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, TABS_REGION) or {}
    items = result.get("items") or []
    return " ".join(str(item.get("text", "")) for item in items if item.get("text"))


def condition(ctx: RunContext, *, observed_text: str | None = None) -> bool:
    """
    当前帧是否为活动签到页：页签区域同时读到 Attendance 与 Catch-up 即为真。
    observed_text 必须是调用方按同一块页签区域（TABS_REGION）过滤后的文字，不能传整屏 OCR 原文：
    活动页标题「Christmas Attendance Check Event」本身就含 Attendance（Run 1041 第 3~9 轮把
    被 Rewards Acquired 弹窗压暗的页签区域误判成活动签到页，本步复查又是零动作，连续撞分支上限）。
    不传时对本帧做一次页签区域的局部 OCR；只识别不点击。
    """
    frame_ocr = {}
    raw = _tabs_text(ctx, frame_ocr) if observed_text is None else observed_text
    text = _norm(raw)
    return all(word in text for word in TAB_KEYWORDS)


@step
def execute(ctx: RunContext) -> None:
    """
    活动签到页的一次局部尝试：重新截图并复查页签判据，适用时点击一次右上角关闭按钮，
    是否已回到主界面由上层下一轮重新截图验收；本步不轮询、不重复点击。
    """
    ctx.action("observe.capture_screen")
    if not ctx.condition("step.mirror_event_banner_close"):
        ctx.log(
            "页签区域没有 Attendance／Catch-up，当前不在活动签到页，本步不点击",
            level="warning",
            screenshot=True,
        )
        return
    ctx.log(
        f"活动签到页：点击右上角关闭按钮固定坐标 {CLOSE_POINT} 一次，"
        "是否回到主界面由上层重新截图判断"
    )
    ctx.action("control.click", x=CLOSE_POINT[0], y=CLOSE_POINT[1])
