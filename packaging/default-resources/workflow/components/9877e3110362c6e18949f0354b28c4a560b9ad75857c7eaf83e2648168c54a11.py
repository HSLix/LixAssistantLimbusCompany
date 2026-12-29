"""镜牢主题包选择页：把指定主题包卡片向下拉一次完成选择，落点由上层重新观察。

按开发者要求不再检测主题包名字：本步只做页面判断与一次下拉，卡片标题行的 OCR 与
「当前可选主题包」日志已删除。主题包名字只在上层收录时由 step.mirror_theme_pack_collect
读详情弹窗标题得到，并决定素材目录名与偏好匹配。
"""
import re

from lalc import RunContext, step

PATH_ASSET = "mirror/train_head"
# 主题包选择页标题 SELECT FLOOR n THEME PACK
HEADER_REGION = {"x": 470, "y": 92, "width": 340, "height": 56}
# 中文界面标题是「选择3层主题卡包」（Run 726 现场文字中心 (640,118)）
HEADER_KEYWORD_ZH = "主题卡包"
# 下拉卡片的持续时间与下拉后的固定等待
DRAG_SECONDS = 1.0
AFTER_DRAG_SECONDS = 1.0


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
    """去掉空白和符号并转小写，避免 OCR 断行影响标题匹配。"""
    return normalize_match_text(text)


def _region_texts(ctx: RunContext, frame_ocr: dict, region: dict[str, int]) -> str:
    """对当前帧指定区域做 OCR，返回合并后的规范化小写文本；不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, region) or {}
    items = result.get("items") or []
    joined = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    return _norm(joined)


def _theme_page(ctx: RunContext, frame_ocr: dict) -> bool:
    """主题包选择页特征：标题区域读到 SELECT FLOOR 与 THEME PACK，或中文「主题卡包」。"""
    header = _region_texts(ctx, frame_ocr, HEADER_REGION)
    if "selectfloor" in header and "themepack" in header:
        return True
    result = _frame_ocr(ctx, frame_ocr, HEADER_REGION) or {}
    raw = " ".join(str(item.get("text", "")) for item in (result.get("items") or []))
    return HEADER_KEYWORD_ZH in raw


@step
def execute(
    ctx: RunContext,
    *,
    pack_x: int = 415,
    pack_y: int = 300,
    pull_pixels: int = 220,
) -> None:
    """
    先截图复查入口：已在寻路页面时零输入返回；不在主题包选择页时也不执行动作。
    确在主题包选择页则从 pack_x／pack_y 按住向下拉一次完成选择，等固定 1 秒后交回。
    pack_x／pack_y 由上层 sub_workflow.mirror_theme_pack 按已收录模板的命中中心给出（裁出来的
    封面中心，必然落在卡片主体上）；缺省值保留旧行为，指向左边第一张卡片的卡片主体。
    下拉是否生效、是否已进入寻路页由上层重新观察：下拉未生效时上层会重新调用本步，
    因此不再做点击卡片兜底，也不轮询寻路页。
    """
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if ctx.action("observe.match_asset", asset=PATH_ASSET):
        ctx.log("已在镜牢寻路页面，无需再选择主题包")
        return
    if not _theme_page(ctx, frame_ocr):
        ctx.log("当前不是镜牢主题包选择页，不执行主题包下拉", level="warning", screenshot=True)
        return

    ctx.log(f"在主题包卡片主体 ({pack_x}, {pack_y}) 按住向下拉 {pull_pixels}px")
    ctx.action(
        "control.drag",
        x=pack_x,
        y=pack_y,
        end_x=pack_x,
        end_y=pack_y + pull_pixels,
        seconds=DRAG_SECONDS,
    )
    ctx.action("observe.wait", seconds=AFTER_DRAG_SECONDS)
