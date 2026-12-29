"""补充脑啡肽（Charge Enkephalin）弹窗收尾：点一次确认，通用等待后用 esc 关闭弹窗。"""
import unicodedata

from lalc import RunContext, step

# 标题与确认按钮都同时接受中英文
# （英文实测 Confirm 位于 x738~818、y520~547；中文实测「✓确认」位于 x752~802、y517~551）
POPUP_TITLE_REGION = {"x": 500, "y": 95, "width": 280, "height": 55}
POPUP_TITLE_KEYWORDS = ("chargeenkephalin", "补充脑啡肽")
# 底部按钮区：左侧 Cancel／取消、右侧 Confirm／确认
CONFIRM_REGION = {"x": 700, "y": 505, "width": 190, "height": 65}
CONFIRM_LABELS = frozenset({"confirm", "确认"})
# 确认后兑换动画与数值刷新需要时间，先做通用等待再关弹窗
WAIT_AFTER_CONFIRM_SECONDS = 1.5
WAIT_AFTER_CLOSE_SECONDS = 1.0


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
    """去掉空白、符号与勾选标记，保留各语言字母数字并转小写。"""
    return normalize_match_text(text)


@step
def execute(ctx: RunContext) -> dict[str, bool]:
    """弹窗在且识别到 Confirm／确认 时点一次→等待→esc，返回 confirmed；否则只按 esc 收起弹窗。"""
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    result = _frame_ocr(ctx, frame_ocr, POPUP_TITLE_REGION) or {}
    title = _norm("".join(str(item.get("text", "")) for item in (result.get("items") or [])))
    if not any(keyword in title for keyword in POPUP_TITLE_KEYWORDS):
        ctx.log("补充脑啡肽弹窗不在当前画面，不点确认", level="warning", screenshot=True)
        return {"confirmed": False}

    center = None
    buttons = _frame_ocr(ctx, frame_ocr, CONFIRM_REGION) or {}
    for item in buttons.get("items") or []:
        if _norm(item.get("text", "")) not in CONFIRM_LABELS:
            continue
        target = item.get("centerxy")
        if target:
            center = (int(target[0]), int(target[1]))
            break

    if not center:
        ctx.log(
            "未识别到 Confirm／确认 文本，直接 esc 收起弹窗，交回上层重新观察",
            level="warning",
            screenshot=True,
        )
        ctx.action("control.key_press", key="esc")
        ctx.action("observe.wait", seconds=WAIT_AFTER_CLOSE_SECONDS)
        return {"confirmed": False}

    ctx.log(f"点击确认按钮 @ {center}，等 {WAIT_AFTER_CONFIRM_SECONDS} 秒后 esc 关闭弹窗")
    ctx.action("control.click", centerxy=center)
    ctx.action("observe.wait", seconds=WAIT_AFTER_CONFIRM_SECONDS)
    ctx.action("control.key_press", key="esc")
    ctx.action("observe.wait", seconds=WAIT_AFTER_CLOSE_SECONDS)
    ctx.log("已确认兑换并按 esc 收起弹窗，兑换结果由上层重新截图判定")
    return {"confirmed": True}
