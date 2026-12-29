"""镜牢商店融合：关闭 Fuse E.G.O Gift 弹窗（以及叠在上面的关键词弹窗），回到商店页。

现场（1280x720，Run 503~512）实测：
- 融合页底部左侧 Close 按钮中心 (493,585)；
- Fusion - Keyword Selection 弹窗底部左侧 Cancel 中心 (492,566)，Close 被它盖住；
- 关闭融合弹窗不会融合任何饰品：只有点 Fuse 才会真正消耗材料，本步绝不点 Fuse。
先处理关键词弹窗（Cancel），再点融合页 Close；仍关不掉时补按一次 Esc（游戏里通用的回退键）。
关闭后清掉本次融合会话的运行时标记，下一楼层重新开始。
"""
import re
import unicodedata

from lalc import ocr_condition_args, RunContext, step

# 融合页标识（开发者要求：判据只保留一份）：标题区域与中英文关键词统一由
# sub_workflow.mirror_shop_fuse.condition 维护，本步只查那一个 condition。
# 关键词弹窗：标题与底部 Cancel／取消 按钮
FUSE_KEYWORD_TITLE_REGION = {"x": 380, "y": 70, "width": 520, "height": 60}
FUSE_KEYWORD_TITLE_KEYWORD = "fusionkeywordselection"
# 中文标题是「合成 - 关键词选择」（Run 713 现场文字中心 (641,101)）
FUSE_KEYWORD_TITLE_KEYWORDS_ZH = ("关键词",)
KEYWORD_CANCEL_REGION = {"x": 420, "y": 535, "width": 230, "height": 65}
KEYWORD_CANCEL_FALLBACK = (492, 566)
# 融合页底部 Close 按钮
FUSE_CLOSE_REGION = {"x": 400, "y": 555, "width": 230, "height": 60}
FUSE_CLOSE_FALLBACK = (493, 585)
# 本次融合会话的运行时标记：关闭后一起清掉
RUNTIME_KEY = "mirror.runtime"
KEYWORD_SELECTED_KEY = "fuse_keyword_selected"
USED_KEY = "fuse_used"
WAIT_SECONDS = 1.2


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
    """去掉空白和符号并转小写，保留所有语言的字母，避免中文 OCR 断字影响文字匹配。"""
    return normalize_match_text(text)


def _region_text(ctx: RunContext, frame_ocr: dict, region: dict[str, int]) -> str:
    """对当前帧指定区域做一次局部 OCR，返回规范化小写文本；不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, region) or {}
    items = result.get("items") or []
    joined = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    return _norm(joined)


def _fuse_popup_open(ctx: RunContext, frame_ocr: dict) -> bool:
    """融合页判据只由 sub_workflow.mirror_shop_fuse.condition 提供，本步不复制标题区域与关键词。"""
    return bool(ctx.condition("sub_workflow.mirror_shop_fuse", **ocr_condition_args(_frame_ocr(ctx, frame_ocr))))


def _keyword_popup_open(ctx: RunContext, frame_ocr: dict) -> bool:
    """当前帧是否叠着 Fusion - Keyword Selection 弹窗（英文或用中文「关键词」判定）。"""
    title = _region_text(ctx, frame_ocr, FUSE_KEYWORD_TITLE_REGION)
    if FUSE_KEYWORD_TITLE_KEYWORD in title:
        return True
    return any(word in title for word in FUSE_KEYWORD_TITLE_KEYWORDS_ZH)


def _button_point(ctx: RunContext, frame_ocr: dict, region: dict[str, int], words: tuple[str, ...]):
    """在指定区域找包含任一关键词（英文／中文）的文字中心；找不到返回 None。"""
    result = _frame_ocr(ctx, frame_ocr, region) or {}
    for item in result.get("items") or []:
        text = _norm(item.get("text", ""))
        if not any(word in text for word in words):
            continue
        center = item.get("centerxy")
        if center:
            return (int(center[0]), int(center[1]))
    return None


def _clear_session(ctx: RunContext) -> None:
    """清掉本次融合会话的流派/耗材记录；写不进去只记 warning。"""
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        return
    runtime[KEYWORD_SELECTED_KEY] = False
    runtime[USED_KEY] = []
    settings[RUNTIME_KEY] = runtime


@step
def execute(ctx: RunContext) -> dict[str, str]:
    """
    按当前画面关闭融合相关弹窗：
    - 关键词弹窗开着 → 点一次 Cancel；
    - 融合页还开着 → 点一次底部 Close，等待后仍在时补按一次 Esc；
    - 已经不在融合页 → 零输入返回。
    只关闭、不融合：本步不会点击 Fuse，也不会选择任何礼物。
    """
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if _keyword_popup_open(ctx, frame_ocr):
        point = _button_point(ctx, frame_ocr, KEYWORD_CANCEL_REGION, ("cancel", "取消")) or KEYWORD_CANCEL_FALLBACK
        ctx.log(f"关键词弹窗还开着，点击取消 {point} 关闭（不做任何融合输入）")
        ctx.action("control.click", x=point[0], y=point[1])
        ctx.action("observe.wait", seconds=WAIT_SECONDS)
        frame_ocr.clear()
        ctx.action("observe.capture_screen")

    if not _fuse_popup_open(ctx, frame_ocr):
        _clear_session(ctx)
        ctx.log("当前已经不在 Fuse E.G.O Gift 弹窗上，无需关闭")
        return {"action": "not_open"}

    point = _button_point(ctx, frame_ocr, FUSE_CLOSE_REGION, ("close", "关闭")) or FUSE_CLOSE_FALLBACK
    ctx.log(f"点击融合页底部关闭 {point} 关闭弹窗（不点合成，不融合）")
    ctx.action("control.click", x=point[0], y=point[1])
    ctx.action("observe.wait", seconds=WAIT_SECONDS)
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if _fuse_popup_open(ctx, frame_ocr):
        ctx.log("点击 Close 后融合弹窗仍在，补按一次 Esc", level="warning", screenshot=True)
        ctx.action("control.key_press", key="esc")
        ctx.action("observe.wait", seconds=WAIT_SECONDS)
        frame_ocr.clear()
        ctx.action("observe.capture_screen")
    closed = not _fuse_popup_open(ctx, frame_ocr)
    _clear_session(ctx)
    if not closed:
        ctx.log("融合弹窗仍然开着，交上层重新观察后再关", level="warning", screenshot=True)
        return {"action": "still_open"}
    ctx.log("Fuse E.G.O Gift 弹窗已关闭，回到商店页")
    return {"action": "closed"}
