"""补充脑啡肽（Charge Enkephalin）弹窗里点一次「»」（最大可兑换数量），不做确认。"""
import unicodedata

from lalc import RunContext, step

# 标题同时接受英文 Charge Enkephalin 与中文「补充脑啡肽」（中文实测中心 (640,122)）
POPUP_TITLE_REGION = {"x": 500, "y": 95, "width": 280, "height": 55}
POPUP_TITLE_KEYWORDS = ("chargeenkephalin", "补充脑啡肽")
# 数量选择器最右侧的「»」按钮（1280x720 实测 x792~842、y304~354；中文弹窗同样命中，中心 (817,329)）
MAX_ASSET = "main/stamina_charge_max"
AFTER_CLICK_SECONDS = 0.8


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
    """复查弹窗与「»」按钮：都命中才点一次；返回 applied 表示是否点到了最大数量。"""
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    result = _frame_ocr(ctx, frame_ocr, POPUP_TITLE_REGION) or {}
    items = result.get("items") or []
    title = _norm("".join(str(item.get("text", "")) for item in items))
    if not any(keyword in title for keyword in POPUP_TITLE_KEYWORDS):
        ctx.log(
            "补充脑啡肽（Charge Enkephalin）弹窗不在当前画面，不点最大数量",
            level="warning",
            screenshot=True,
        )
        return {"applied": False}

    matches = ctx.action("observe.match_asset", asset=MAX_ASSET) or []
    if not matches:
        ctx.log(
            f"未匹配到最大数量按钮 {MAX_ASSET}，不点击，交回上层重新观察",
            level="warning",
            screenshot=True,
        )
        return {"applied": False}
    if len(matches) > 1:
        ctx.log(f"{MAX_ASSET} 命中{len(matches)}个，存在歧义，按第一个命中点击", level="warning")

    ctx.log(f"点击最大数量按钮 @ {matches[0]['centerxy']}，等 {AFTER_CLICK_SECONDS} 秒后交回")
    ctx.action("control.click", centerxy=matches[0]["centerxy"])
    ctx.action("observe.wait", seconds=AFTER_CLICK_SECONDS)
    return {"applied": True}
