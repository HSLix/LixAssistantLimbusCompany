"""镜牢商店「自维护饰品」入口一步：点开 Sell E.G.O Gift 弹窗并确认标题出现。

弹窗已经开着（上一次没关掉）时零输入返回 already_open，避免同一次运行里重复点按钮。
本步只点商店页的 Sell Gifts 按钮，不点弹窗里的 Sell 按钮：那个会真的把饰品卖掉，且不可撤回。
按固定坐标点击在中文界面仍有风险（页签文案变长），因此先对左下角页签横带做一次区域 OCR，
按 sell／出售／售卖／销售 找到那颗页签再按它的中心点击，OCR 读不到时才退回固定坐标。
"""
import re

from lalc import ocr_condition_args, RunContext, step

# 商店页底部中间的 Sell Gifts 按钮（1280x720 实测中心 (414,385)；弹窗打开后这里被弹窗盖住）
# 固定坐标只在页签 OCR 读不到文字时兜底
SELL_GIFTS_BUTTON = (414, 385)
# 左下角三个页签（强化／融合／出售饰品）所在的横带：与 task.mirror 的 SHOP_TABS_REGION 同位置，
# 用于按页签文字定位 Sell Gifts，不把中文译名当作提前写死的判据，只用来挑出含 sell／出售类词的那一颗
SELL_TAB_REGION = {"x": 130, "y": 360, "width": 330, "height": 60}
SELL_TAB_WORDS = ("sell", "出售", "售卖", "销售")
# 弹窗标题横幅：实测标题文字 "Sell E.G.O Gift" 中心 (641,102)
POPUP_TITLE_REGION = {"x": 500, "y": 76, "width": 300, "height": 54}
POPUP_TITLE_WORDS = ("sell", "gift")
# 标题 OCR 漏识别时的后备判据：弹窗左下角的 Close 按钮，商店页没有这段文字
POPUP_CLOSE_REGION = {"x": 438, "y": 560, "width": 116, "height": 48}
POPUP_CLOSE_WORD = "close"
# 点完按钮到弹窗滑入完成的固定等待，交回后仍以本次截图为准
POPUP_SETTLE_SECONDS = 1.0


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


def _sell_button(ctx: RunContext, frame_ocr: dict) -> tuple[tuple[int, int], str]:
    """
    定位商店页左下角的 Sell Gifts 页签：在页签横带里做一次区域 OCR，找含 sell／出售／售卖／销售
    的那一条并按它的中心点击。中文页签标签宽度与英文不同，固定坐标只在 OCR 找不到时兜底。
    返回 (点击坐标, 定位依据)。
    """
    result = _frame_ocr(ctx, frame_ocr, SELL_TAB_REGION) or {}
    for item in result.get("items") or []:
        text = str(item.get("text", "")).strip()
        flat = _norm(text)
        center = item.get("centerxy")
        if not flat or not center:
            continue
        if any(word in flat for word in SELL_TAB_WORDS):
            return (int(center[0]), int(center[1])), f"页签文字 {text!r}"
    return SELL_GIFTS_BUTTON, "页签 OCR 没读到 Sell Gifts，退回固定坐标"


@step
def execute(ctx: RunContext) -> dict[str, str]:
    """
    先截一帧判断弹窗是否已经开着：开着就零输入返回 already_open；
    否则点一次商店页的 Sell Gifts 按钮，等 POPUP_SETTLE_SECONDS 后重新截图确认标题。
    返回 status=already_open/opened/not_opened，打开失败只记 warning，由上层决定是否继续。
    """
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if ctx.condition("step.mirror_sell_gift_close", **ocr_condition_args(_frame_ocr(ctx, frame_ocr))):
        ctx.log("Sell E.G.O Gift 弹窗已经开着，本次不再点 Sell Gifts 按钮")
        return {"status": "already_open"}
    point, note = _sell_button(ctx, frame_ocr)
    ctx.log(f"点击商店页的 Sell Gifts 按钮 {point}（{note}），打开 Sell E.G.O Gift 弹窗")
    ctx.action("control.click", x=point[0], y=point[1])
    ctx.action("observe.wait", seconds=POPUP_SETTLE_SECONDS)
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if ctx.condition("step.mirror_sell_gift_close", **ocr_condition_args(_frame_ocr(ctx, frame_ocr))):
        ctx.log("Sell E.G.O Gift 弹窗已打开")
        return {"status": "opened"}
    ctx.log(
        "点过 Sell Gifts 按钮后仍未读到弹窗标题与 Close 按钮，饰品自维护本次无法进行",
        level="warning",
        screenshot=True,
    )
    return {"status": "not_opened"}
