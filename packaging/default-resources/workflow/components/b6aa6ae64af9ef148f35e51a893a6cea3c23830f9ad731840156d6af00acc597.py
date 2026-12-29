"""镜牢 Exploration Complete 结算页：点右下角 Claim Rewards 打开 Exploration Reward 结算弹窗。"""
import re

from lalc import RunContext, step

# Exploration Complete 标题（左上角两行文字）与右下角 Claim Rewards 按钮的区域（1280x720 客户区）
TITLE_REGION = {"x": 140, "y": 80, "width": 200, "height": 95}
# 中文界面标题是「探索完成」（现场文字中心 (236,128)），与英文标题同一块区域
TITLE_KEYWORDS = ("explorationcomplete", "探索完成")
BUTTON_REGION = {"x": 1030, "y": 555, "width": 210, "height": 90}
BUTTON_KEYWORDS = ("claim", "rewards")
# 中文界面右下角按钮是「领取奖励」（现场文字中心 (1149,599)）
BUTTON_KEYWORDS_ZH = ("领取奖励",)
# 结算弹窗标题：弹窗已打开的证据，也是本 Step 的退出信号；中文现场为「探索结束奖励」
POPUP_TITLE_REGION = {"x": 500, "y": 90, "width": 300, "height": 60}
POPUP_TITLE_KEYWORDS = ("explorationreward", "探索结束奖励", "探索奖励")
# 右下角 Claim Rewards 按钮（含左侧对勾）的固定坐标
CLAIM_REWARDS_POINT = (1148, 598)
# 点击后的固定等待秒数；弹窗是否出现由上层下一轮重新观察
AFTER_CLICK_SECONDS = 0.6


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
    """去掉空白和符号并转小写，保留汉字，避免 OCR 断行影响中英文字匹配。"""
    return normalize_match_text(text)


def _region_text(ctx: RunContext, frame_ocr: dict, region: dict[str, int]) -> str:
    """对当前帧指定区域做一次局部 OCR，返回规范化小写文本；不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, region) or {}
    items = result.get("items") or []
    joined = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    return _norm(joined)


def _page_here(ctx: RunContext, frame_ocr: dict) -> bool:
    """当前帧是否为 Exploration Complete 结算页：标题（中／英）与右下角领取按钮都要命中。"""
    title = _region_text(ctx, frame_ocr, TITLE_REGION)
    if not any(keyword in title for keyword in TITLE_KEYWORDS):
        return False
    button = _region_text(ctx, frame_ocr, BUTTON_REGION)
    return all(word in button for word in BUTTON_KEYWORDS) or any(
        word in button for word in BUTTON_KEYWORDS_ZH
    )


def _popup_here(ctx: RunContext, frame_ocr: dict) -> bool:
    """当前帧是否已出现 Exploration Reward 结算弹窗（英文或中文标题）。"""
    text = _region_text(ctx, frame_ocr, POPUP_TITLE_REGION)
    return any(keyword in text for keyword in POPUP_TITLE_KEYWORDS)


@step
def execute(ctx: RunContext) -> None:
    """
    只负责打开结算弹窗，只做一次局部尝试：
    Exploration Reward 弹窗已打开时零动作返回；
    不在 Exploration Complete 结算页时不做任何点击；
    在结算页才点一次右下角固定坐标的 Claim Rewards，等固定 0.6 秒后交回。
    弹窗是否出现由 sub_workflow.mirror_reward_settlement 下一轮重新观察，本步不轮询。
    """
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if _popup_here(ctx, frame_ocr):
        ctx.log("Exploration Reward 结算弹窗已打开，无需再点 Claim Rewards")
        return
    if not _page_here(ctx, frame_ocr):
        ctx.log("当前不是 Exploration Complete 结算页，不点击 Claim Rewards", level="warning", screenshot=True)
        return

    ctx.log(f"Exploration Complete 结算页：点击右下角 Claim Rewards {CLAIM_REWARDS_POINT}")
    ctx.action("control.click", x=CLAIM_REWARDS_POINT[0], y=CLAIM_REWARDS_POINT[1])
    ctx.action("observe.wait", seconds=AFTER_CLICK_SECONDS)
