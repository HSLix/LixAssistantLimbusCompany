"""镜牢商店「自维护饰品」收尾一步：点弹窗左下角的 Close 关掉 Sell E.G.O Gift 弹窗。

绝不点弹窗里的 Sell 按钮（会真的卖出饰品且不可撤回）。关不掉时只记 warning 返回 still_open，
由上层再试一次，避免把弹窗留在商店页上影响后面的购买循环。
"""
import re

from lalc import ocr_condition_args, RunContext, step

# 弹窗左下角 Close 按钮（实测文字 "× Close" 中心 (492,586)），固定坐标只在 OCR 读不到时兜底
CLOSE_BUTTON = (492, 586)
POPUP_TITLE_REGION = {"x": 500, "y": 76, "width": 300, "height": 54}
POPUP_TITLE_WORDS = ("sell", "gift")
POPUP_CLOSE_REGION = {"x": 438, "y": 560, "width": 116, "height": 48}
POPUP_CLOSE_WORD = "close"
# 点完 Close 到弹窗滑出完成的固定等待
CLOSE_SETTLE_SECONDS = 0.8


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
    """去掉空白和符号并转小写，避免 OCR 断行影响按钮文字匹配。"""
    return normalize_match_text(text)


def _region_text(ctx: RunContext, frame_ocr: dict, region: dict[str, int]) -> str:
    """对当前帧指定区域做一次局部 OCR，返回规范化小写文本；不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, region) or {}
    items = result.get("items") or []
    joined = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    return _norm(joined)


def condition(ctx: RunContext, *, ocr_texts: list[str] | None = None, ocr_centers: list[list[int]] | None = None) -> bool:
    """当前帧是否还开着 Sell E.G.O Gift 弹窗：标题为主，左下角 Close 按钮为后备。"""
    frame_ocr = {}
    if ocr_texts is not None and ocr_centers is not None:
        frame_ocr["items"] = [{"text": t, "centerxy": p} for t, p in zip(ocr_texts, ocr_centers, strict=True)]
    text = _region_text(ctx, frame_ocr, POPUP_TITLE_REGION)
    if all(word in text for word in POPUP_TITLE_WORDS):
        return True
    # 中文标题不再写死一种译名：标题区里同时出现「饰品」与「卖／售」就算这个弹窗
    if "饰品" in text and ("卖" in text or "售" in text):
        return True
    close = _region_text(ctx, frame_ocr, POPUP_CLOSE_REGION)
    return POPUP_CLOSE_WORD in close or "关闭" in close


def _close_button(ctx: RunContext, frame_ocr: dict) -> tuple[tuple[int, int], str]:
    """
    定位弹窗左下角的 Close 按钮：先在 Close 区域做一次区域 OCR，找含 close／关闭 的那一条
    并按它的中心点击（英文界面的实际文字是「× Close」）；读不到时退回固定坐标。
    绝对不找 Sell 按钮：那颗会真的把饰品卖掉且不可撤回。返回 (点击坐标, 定位依据)。
    """
    result = _frame_ocr(ctx, frame_ocr, POPUP_CLOSE_REGION) or {}
    for item in result.get("items") or []:
        text = str(item.get("text", "")).strip()
        flat = _norm(text)
        center = item.get("centerxy")
        if not flat or not center:
            continue
        if POPUP_CLOSE_WORD in flat or "关闭" in flat:
            return (int(center[0]), int(center[1])), f"按钮文字 {text!r}"
    return CLOSE_BUTTON, "Close 区域 OCR 没读到按钮文字，退回固定坐标"


@step
def execute(ctx: RunContext) -> dict[str, str]:
    """
    先截一帧判断弹窗是否还开着：已经关掉就零输入返回 already_closed；
    否则点一次 Close，等 CLOSE_SETTLE_SECONDS 后重新截图确认弹窗消失。
    返回 status=already_closed/closed/still_open。
    """
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if not ctx.condition("step.mirror_sell_gift_close", **ocr_condition_args(_frame_ocr(ctx, frame_ocr))):
        ctx.log("Sell E.G.O Gift 弹窗已经关着，无需再点 Close")
        return {"status": "already_closed"}
    point, note = _close_button(ctx, frame_ocr)
    ctx.log(f"点击 Sell E.G.O Gift 弹窗的 Close 按钮 {point}（{note}；不点 Sell 按钮）")
    ctx.action("control.click", x=point[0], y=point[1])
    ctx.action("observe.wait", seconds=CLOSE_SETTLE_SECONDS)
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if ctx.condition("step.mirror_sell_gift_close", **ocr_condition_args(_frame_ocr(ctx, frame_ocr))):
        ctx.log("点过 Close 后弹窗标题仍在，本次没能关掉", level="warning", screenshot=True)
        return {"status": "still_open"}
    ctx.log("Sell E.G.O Gift 弹窗已关闭，交回商店页")
    return {"status": "closed"}
