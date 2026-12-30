"""确认奖励到账弹窗，并在签到板仍在时关闭它。"""

from lalc import RunContext, normalize_match_text, recovery_ocr


def _target(items):
    """优先处理最上层到账弹窗，缺少确认按钮时不点击底层签到板。"""
    texts = [normalize_match_text(item["text"]) for item in items]
    joined = "".join(texts)
    if "rewardsacquired" in joined or "已获得奖励" in joined:
        for text, item in zip(texts, items):
            if text in ("confirm", "确认"):
                return "confirm", item.get("centerxy") or (655, 472)
        return None

    christmas = "christmasattendancecheckevent" in joined
    if "attendancecheck" not in joined and "daysuntiltheendofevent" not in joined:
        return None
    for text, item in zip(texts, items):
        center = item.get("centerxy")
        if text == "x" and center and 900 <= center[0] < 1200 and 120 <= center[1] < 300:
            return "close", center
    # Run 1060 的圣诞签到板关闭图标未被 OCR 识别，位置与旧活动不同。
    if christmas:
        return "close", (1157, 165)
    return None


def detect(ctx: RunContext, *, global_ocr: dict | None = None) -> bool:
    """仅观察，奖励标题和确认按钮同时出现即可触发。"""
    target = _target(recovery_ocr(ctx, global_ocr)["items"])
    ctx.log(f"检测奖励弹窗或签到板：{target}")
    return target is not None


def recover(ctx: RunContext) -> None:
    """重新观察后确认奖励，等待动画结束再检查是否需要关闭签到板。"""
    target = _target(recovery_ocr(ctx)["items"])
    if target and target[0] == "confirm":
        x, y = target[1]
        ctx.log(f"确认奖励到账 @ {(x, y)}")
        ctx.action("control.click", x=x, y=y)
        ctx.action("observe.wait", seconds=1.5)
        target = _target(recovery_ocr(ctx)["items"])
    if target and target[0] == "close":
        ctx.action("control.key_press", key="enter")
        ctx.action("observe.wait", seconds=1.0)
        target = _target(recovery_ocr(ctx)["items"])
        if target and target[0] == "close":
            x, y = target[1]
            ctx.log(f"关闭活动签到板 @ {(x, y)}")
            ctx.action("control.click", x=x, y=y)
            ctx.action("observe.wait", seconds=1.5)
