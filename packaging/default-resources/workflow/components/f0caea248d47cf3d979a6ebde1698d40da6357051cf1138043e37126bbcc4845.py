"""在事件分流最后处理命中的普通 SKIP，复查后点击一次。"""

from lalc import RunContext, step

SKIP_REGION = {"x": 1020, "y": 590, "width": 240, "height": 120}
CLICK_POINT = (1140, 650)


def condition(ctx: RunContext, *, asset: str = "event/skip") -> bool:
    """只检查当前帧窄区域内的普通 SKIP 模板。"""
    return bool(ctx.action("observe.match_asset", asset=asset, region=SKIP_REGION))


@step
def execute(ctx: RunContext, *, asset: str = "event/skip") -> None:
    """新帧仍命中 SKIP 时点击一次，随后交回上层。"""
    ctx.action("observe.capture_screen")
    if not ctx.condition("step.event_skip_narrative", asset=asset):
        ctx.log("右下角未命中普通 SKIP，本轮不点击", level="warning", screenshot=True)
        return
    ctx.log("命中普通 SKIP，点击一次后交回")
    ctx.action("control.click", centerxy=CLICK_POINT)
