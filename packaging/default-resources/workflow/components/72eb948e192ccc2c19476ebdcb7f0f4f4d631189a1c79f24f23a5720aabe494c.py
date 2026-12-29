"""镜牢寻路界面：点击最右上角的齿轮设置按钮，并确认 Dungeon Progress 弹窗出现。"""
import re

from lalc import RunContext, step

# 寻路页判定统一用 sub_workflow.mirror_pathfind 的 condition
# （右上角三颗按钮 + 齿轮命中 ≥3 个）；本步只在 condition 成立时点齿轮，不再自己数按钮
# 齿轮设置按钮；素材漏识别时退回固定坐标
SETTINGS_ASSET = "mirror/path/settings"
SETTINGS_REGION = {"x": 1190, "y": 18, "width": 84, "height": 56}
SETTINGS_FALLBACK = (1227, 46)
# Dungeon Progress 弹窗：标题是弹窗独有文案
POPUP_REGION = {"x": 350, "y": 165, "width": 580, "height": 400}
POPUP_KEYWORD = "dungeonprogress"
# 点击齿轮后的固定等待秒数；弹窗是否出现交给上层下一轮重新观察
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
    """去掉空白和符号并转小写，避免 OCR 断行影响弹窗标题匹配。"""
    return normalize_match_text(text)


def _texts(ctx: RunContext, frame_ocr: dict, region: dict[str, int]) -> str:
    """对当前帧指定区域做 OCR，返回合并后的规范化小写文本；不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, region) or {}
    items = result.get("items") or []
    joined = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    return _norm(joined)


@step
def execute(ctx: RunContext) -> None:
    """
    先截图复查入口：Dungeon Progress 弹窗已经打开时零输入返回；
    寻路页 condition（sub_workflow.mirror_pathfind：三颗按钮＋齿轮命中 ≥3 个）成立才点击；
    condition 不成立（当前不在寻路界面）时不点击；
    确在寻路界面才点击一次最右上角的齿轮（素材匹配优先，漏识别用固定坐标兜底），
    等固定 0.8 秒后交回。Dungeon Progress 弹窗是否打开由 sub_workflow.mirror_exit 下一轮重新观察。
    """
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if POPUP_KEYWORD in _texts(ctx, frame_ocr, POPUP_REGION):
        ctx.log("Dungeon Progress 弹窗已经打开，不再重复点击齿轮")
        return

    # 寻路页 condition 不成立时一个键都不按：避免在其它页面（例如战斗页右上角的齿轮／设置按钮）误点
    if not ctx.condition("sub_workflow.mirror_pathfind"):
        ctx.log(
            "寻路页 condition 未成立（右上角三颗按钮＋齿轮命中不足 3 个），"
            "当前不是寻路界面，不点齿轮",
            level="warning",
            screenshot=True,
        )
        return

    matches = ctx.action("observe.match_asset", asset=SETTINGS_ASSET, region=SETTINGS_REGION) or []
    if matches:
        center = matches[0].get("centerxy") or SETTINGS_FALLBACK
        point = (int(center[0]), int(center[1]))
        how = "素材匹配"
    else:
        point = SETTINGS_FALLBACK
        how = "固定坐标兜底"
    ctx.action("control.click", centerxy=point)
    ctx.log(f"点击寻路界面右上角齿轮 {point}（{how}），等 {AFTER_CLICK_SECONDS} 秒后交回")
    ctx.action("observe.wait", seconds=AFTER_CLICK_SECONDS)
