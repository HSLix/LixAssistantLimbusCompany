"""Mailbox 单次动作：open（点右上角信封）／claim_all（领全部）／close（关闭）。

每次调用只做一次动作，并在输入前复查入口条件：信封动作要求红点仍在，领取与关闭要求按钮仍被识别到。
落点与业务结果由上层重新截图判断，本步不轮询、不重试。
"""
from lalc import RunContext, normalize_match_text, step

# 信封按钮：1280x720 实测中心约 (1124,112)；红点就在该按钮右上角
ENVELOPE_POINT = (1124, 112)
# Mailbox 底部按钮行：History／Close／Claim All，实测 y≈551
BUTTON_REGION = {"x": 180, "y": 520, "width": 900, "height": 70}
CLAIM_LABELS = frozenset({"claimall", "全部领取", "领取全部"})
CLOSE_LABELS = frozenset({"close", "关闭"})
DESIGN_WIDTH = 1280
DESIGN_HEIGHT = 720
WAIT_SECONDS = 1.0


def _norm(text: str) -> str:
    """去掉空白与符号并转小写，保留中文与字母数字。"""
    return normalize_match_text(text)


def _scaled(region: dict[str, int], width: int, height: int) -> dict[str, int]:
    """把 1280x720 设计区域换算到当前客户区。"""
    return {
        "x": region["x"] * width // DESIGN_WIDTH,
        "y": region["y"] * height // DESIGN_HEIGHT,
        "width": max(1, region["width"] * width // DESIGN_WIDTH),
        "height": max(1, region["height"] * height // DESIGN_HEIGHT),
    }


def _find_label(
    items: list[dict], region: dict[str, int], labels: frozenset[str]
) -> dict | None:
    """在按钮区域内找文字正好等于给定标签的条目；找不到返回 None。"""
    for item in items:
        if not item.get("text"):
            continue
        center = item.get("centerxy") or (0, 0)
        x, y = int(center[0]), int(center[1])
        if not (
            region["x"] <= x <= region["x"] + region["width"]
            and region["y"] <= y <= region["y"] + region["height"]
        ):
            continue
        if _norm(str(item.get("text"))) in labels:
            return item
    return None


@step
def execute(ctx: RunContext, *, action: str) -> dict[str, str | bool]:
    """按 action 复查当前画面后执行一次动作；入口不成立时零输入返回。"""
    if action not in ("open", "claim_all", "close"):
        raise ValueError("action 只支持 open／claim_all／close")

    meta = ctx.action("observe.capture_screen")
    width, height = int(meta["width"]), int(meta["height"])

    if action == "open":
        if not ctx.condition("step.mail_badge_check", width=width, height=height):
            ctx.log("信封按钮右上角没有红点，不点击信封", level="warning", screenshot=True)
            return {"action": action, "done": False}
        point = (
            ENVELOPE_POINT[0] * width // DESIGN_WIDTH,
            ENVELOPE_POINT[1] * height // DESIGN_HEIGHT,
        )
        ctx.log(f"点击右上角信封 {point} 打开 Mailbox，等 {WAIT_SECONDS} 秒后交回")
        ctx.action("control.click", x=point[0], y=point[1])
        ctx.action("observe.wait", seconds=WAIT_SECONDS)
        return {"action": action, "done": True}

    items = list((ctx.action("observe.ocr") or {}).get("items") or [])
    button_region = _scaled(BUTTON_REGION, width, height)
    labels = CLAIM_LABELS if action == "claim_all" else CLOSE_LABELS
    item = _find_label(items, button_region, labels)
    if item is None:
        ctx.log(
            f"未识别到 {action} 目标按钮（{sorted(labels)}），不点击，交回上层重新观察",
            level="warning",
            screenshot=True,
        )
        return {"action": action, "done": False}

    # OCR 返回的 centerxy 是 list，control.click 需要 tuple[int, int]
    center = item.get("centerxy") or (0, 0)
    point = (int(center[0]), int(center[1]))
    ctx.log(f"点击 {action} 按钮 {item['text']} @ {point}，等 {WAIT_SECONDS} 秒后交回")
    ctx.action("control.click", centerxy=point)
    ctx.action("observe.wait", seconds=WAIT_SECONDS)
    return {"action": action, "done": True}
