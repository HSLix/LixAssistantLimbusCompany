"""镜牢 Rewards Acquired 到账弹窗：识别弹窗标题后点击固定坐标的 Confirm 关闭。

优先级提醒：该弹窗会盖在 Exploration Complete 结算页之上，
所以 task.mirror 必须在 exploration_complete 分支之前判定本 Step，
否则会把被弹窗盖住的结算页当成当前业务页，误点下层的 Claim Rewards。
"""
import re

from lalc import RunContext, step

# Rewards Acquired 弹窗标题区域（1280x720 客户区）：要包住整行标题
TITLE_REGION = {"x": 480, "y": 220, "width": 320, "height": 70}
# OCR 会把标题切成 "Rewards" 与 "s Acquired" 两段，所以按两个词分别匹配，不用整句关键字；
# 中文界面标题是「已获得奖励」与「获得奖励」两种写法：Run 1019 现场（1019 的 22:20 帧，文字中心
# (639,250)）结算领取、消耗每周加成后弹的是「获得奖励」，旧实现只认「已获得奖励」，
# 该弹窗一直被漏判，上层把被它盖住的 Exploration Complete 结算页当成当前业务页反复交给结算子流程
# （已结算即零动作），连续 7 轮后撞分支上限失败。
TITLE_KEYWORDS = ("rewards", "acquired")
TITLE_KEYWORDS_ZH = ("已获得奖励", "获得奖励")
# 中文标题必须与弹窗内的确认按钮同时命中才算本弹窗：结算页自身也可能出现「获得奖励」字样，
# 只凭标题会把结算页误判成到账弹窗（区域按同一现场帧的「确认」按钮 (654,472) 取）
CONFIRM_REGION = {"x": 580, "y": 440, "width": 160, "height": 70}
CONFIRM_KEYWORDS = ("confirm", "确认")
# 弹窗内 Confirm 按钮（含左侧对勾）的固定坐标
CONFIRM_POINT = (655, 472)
# 点击后等待弹窗关闭的轮询间隔与轮数


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，保留汉字，避免 OCR 断行影响中英文字匹配。"""
    return normalize_match_text(text)


def _region_text(ctx: RunContext, region: dict[str, int]) -> str:
    """对当前帧指定区域做一次局部 OCR，返回规范化小写文本；不刷新截图。"""
    result = ctx.action("observe.ocr", region=region) or {}
    items = result.get("items") or []
    joined = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    return _norm(joined)


def condition(
    ctx: RunContext, *, title: str | None = None, confirm: str | None = None
) -> bool:
    """
    当前帧是否出现 Rewards Acquired／已获得奖励／获得奖励 到账弹窗（容忍 OCR 把标题切成多段）。
    英文标题只看标题文字；中文标题必须同时读到弹窗里的确认按钮，避免把结算页自身的
    「获得奖励」字样当成弹窗。调用方本帧已有整屏 OCR 时可传 title／confirm 复用，不重复识别。
    """
    title_text = _region_text(ctx, TITLE_REGION) if title is None else _norm(title)
    if all(word in title_text for word in TITLE_KEYWORDS):
        return True
    if not any(word in title_text for word in TITLE_KEYWORDS_ZH):
        return False
    confirm_text = _region_text(ctx, CONFIRM_REGION) if confirm is None else _norm(confirm)
    return any(word in confirm_text for word in CONFIRM_KEYWORDS)


@step
def execute(ctx: RunContext) -> None:
    """复查当前操作入口，适用时仅点击一次。"""
    ctx.action("observe.capture_screen")
    if not ctx.condition("step.mirror_rewards_acquired"):
        ctx.log("当前没有 Rewards Acquired 弹窗，无需点击 Confirm")
        return

    ctx.log(f"Rewards Acquired 弹窗：点击固定坐标的 Confirm {CONFIRM_POINT}")
    ctx.action("control.click", x=CONFIRM_POINT[0], y=CONFIRM_POINT[1])
