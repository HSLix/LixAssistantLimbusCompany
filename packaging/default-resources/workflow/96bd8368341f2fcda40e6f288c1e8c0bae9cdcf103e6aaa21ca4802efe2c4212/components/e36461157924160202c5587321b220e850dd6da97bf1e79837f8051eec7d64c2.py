"""临时清理探针：把镜牢合成页/流派关键词弹窗关回商店页。

上一轮观察探针验证了 Esc 在中文界面的「合成 - 关键词选择」弹窗与合成页上不生效，
这里改为按 OCR 文字点击：关键词弹窗点「取消」，合成页点「关闭」，最后记录整屏 OCR 确认回到商店。
只关闭弹窗，不点「合成」、不融合、不消耗任何材料。
"""
import unicodedata

from lalc import RunContext, step

KEYWORD_TITLE_REGION = {"x": 380, "y": 70, "width": 520, "height": 60}
FUSE_TITLE_REGION = {"x": 390, "y": 55, "width": 500, "height": 90}
SHOP_TITLE_REGION = {"x": 150, "y": 92, "width": 280, "height": 58}
BUTTON_SEARCH_REGIONS = (
    {"x": 400, "y": 535, "width": 460, "height": 70},
    {"x": 300, "y": 540, "width": 700, "height": 70},
)
# 现场实测兜底落点：关键词弹窗「×取消」(491,567)、合成页「×关闭」(492,585)
KEYWORD_CANCEL_POINT = (491, 567)
FUSE_CLOSE_POINT = (492, 585)
WAIT_SECONDS = 1.2


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，保留所有语言的字母。"""
    return normalize_match_text(text)


def _region_text(ctx: RunContext, region: dict[str, int]) -> str:
    """对当前帧指定区域做一次局部 OCR，返回规范化文本。"""
    result = ctx.action("observe.ocr", region=region) or {}
    return _norm(" ".join(str(item.get("text", "")) for item in result.get("items") or []))


def _button_point(ctx: RunContext, words: tuple[str, ...]):
    """在底部按钮区找包含任一关键词的文字中心；找不到返回 None。"""
    for region in BUTTON_SEARCH_REGIONS:
        result = ctx.action("observe.ocr", region=region) or {}
        for item in result.get("items") or []:
            text = _norm(item.get("text", ""))
            if not text or not any(word in text for word in words):
                continue
            center = item.get("centerxy")
            if center:
                return (int(center[0]), int(center[1]))
    return None


@step
def execute(ctx: RunContext) -> dict[str, str]:
    """关闭关键词弹窗与合成页，最后报告是否回到商店页。"""
    ctx.action("observe.capture_screen")
    actions: list[str] = []

    keyword_text = _region_text(ctx, KEYWORD_TITLE_REGION)
    if "关键词" in keyword_text:
        point = _button_point(ctx, ("取消", "cancel")) or KEYWORD_CANCEL_POINT
        ctx.log(f"关键词选择弹窗还开着，点击取消 {point} 关闭（不选关键词、不提交）")
        ctx.action("control.click", x=point[0], y=point[1])
        actions.append("keyword_cancelled")
        ctx.action("observe.wait", seconds=WAIT_SECONDS)
        ctx.action("observe.capture_screen")

    fuse_text = _region_text(ctx, FUSE_TITLE_REGION)
    if "合成" in fuse_text and "饰品" in fuse_text:
        point = _button_point(ctx, ("关闭", "close")) or FUSE_CLOSE_POINT
        ctx.log(f"合成页还开着，点击关闭 {point}（不点合成）")
        ctx.action("control.click", x=point[0], y=point[1])
        actions.append("fuse_closed")
        ctx.action("observe.wait", seconds=WAIT_SECONDS)
        ctx.action("observe.capture_screen")

    shop_text = _region_text(ctx, SHOP_TITLE_REGION)
    back = "商店" in shop_text or "shop" in shop_text
    ctx.log(f"清理后是否回到商店页：{back}；动作 {actions}")
    return {"action": "done" if actions else "nothing_to_close", "back_to_shop": str(back)}
