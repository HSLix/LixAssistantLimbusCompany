"""镜牢入口的「当前进度已过期」通知：按需点一次「取消」或「确认」，交回上层重新观察。"""
from lalc import RunContext, normalize_match_text, step

# 通知弹窗区域（1280x720 客户区）：正文与两颗按钮都在其中
POPUP_REGION = {"x": 210, "y": 90, "width": 850, "height": 510}
# 通知正文两句（Run 851 现场证据 851/75）：当前进度已过期。请领取您的奖励。
# 两句同时读到才认定是这条通知，避免其它只有一颗「确认」的弹窗被误判
NOTICE_TEXTS = ("当前进度已过期", "请领取您的奖励")
# 按钮：「×取消」实测中心 (515,495)、「✓确认」实测中心 (783,495)，识别不到文字时退回这两组坐标
CANCEL_LABELS = ("取消",)
CONFIRM_LABELS = ("确认",)
CANCEL_FALLBACK = (515, 495)
CONFIRM_FALLBACK = (783, 495)
# 点击后的固定等待秒数；通知是否关闭由上层下一轮重新观察，本步不轮询
AFTER_CLICK_SECONDS = 0.8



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
    """去掉空白与符号并转小写，避开 OCR 把按钮读成「×取消」「✓确认」这类带图标前缀的形式。"""
    return normalize_match_text(text)


def condition(ctx: RunContext, *, text: str | None = None) -> bool:
    """当前帧是否出现「当前进度已过期」通知：正文两句都读到才算，调用方可传入已有同帧文字。"""
    frame_ocr = {}
    if text is None:
        result = _frame_ocr(ctx, frame_ocr, POPUP_REGION) or {}
        items = result.get("items") or []
        text = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    normalized = _norm(text)
    return all(word in normalized for word in NOTICE_TEXTS)


def _region_items(ctx: RunContext, frame_ocr: dict) -> list[dict]:
    """对当前帧的通知区域做一次局部 OCR，返回条目；不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, POPUP_REGION) or {}
    return list(result.get("items") or [])


def _click_button(
    ctx: RunContext, items: list[dict], labels: tuple[str, ...], fallback: tuple[int, int]
) -> None:
    """点击文字包含任一 label 且最接近 fallback 的按钮；识别不到按钮文字时退回固定坐标。"""
    wanted = tuple(word for word in (_norm(label) for label in labels) if word)
    candidates = [
        item for item in items
        if any(word in _norm(str(item.get("text", ""))) for word in wanted)
    ]
    if not candidates:
        ctx.log(f"通知里未识别到 {'／'.join(labels)} 文本，点击回退坐标 {fallback}", level="warning")
        ctx.action("control.click", x=fallback[0], y=fallback[1])
        return

    def distance(item: dict) -> float:
        """候选按钮中心到回退坐标的距离。"""
        center = item.get("centerxy") or fallback
        return ((center[0] - fallback[0]) ** 2 + (center[1] - fallback[1]) ** 2) ** 0.5

    target = min(candidates, key=distance)
    ctx.log(f"通知点击 {target.get('text')!r} @ {target.get('centerxy')}")
    ctx.action("control.click", centerxy=tuple(target.get("centerxy")))


@step
def execute(ctx: RunContext, *, claim: bool = False) -> None:
    """
    处理「当前进度已过期」通知，只做一次局部尝试：
    claim=False 点一次「取消」不领取奖励（默认，与 reward_rules 对未知结果的「不领取」语义一致），
    claim=True 点一次「确认」领取（取消后通知仍在时的兜底）。
    不在该通知上时零输入返回；点完固定等 0.8 秒交回，通知是否关闭由上层下一轮重新观察。
    """
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    items = _region_items(ctx, frame_ocr)
    text = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    if not ctx.condition("step.mirror_expired_reward_notice", text=text):
        ctx.log("当前没有「当前进度已过期」通知，无需处理")
        return

    labels, fallback = (
        (CONFIRM_LABELS, CONFIRM_FALLBACK) if claim else (CANCEL_LABELS, CANCEL_FALLBACK)
    )
    _click_button(ctx, items, labels, fallback)
    ctx.log(
        f"「当前进度已过期」通知点击 {'／'.join(labels)}（claim={claim}），"
        f"等 {AFTER_CLICK_SECONDS} 秒后交回上层重新观察"
    )
    ctx.action("observe.wait", seconds=AFTER_CLICK_SECONDS)
