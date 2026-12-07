"""在 EXP／Thread 的胜负结算页尝试按一次 Enter。"""

from lalc import RunContext, step


def condition(ctx: RunContext) -> str | None:
    """读取当前帧的胜负横幅；没有证据时不提交结算。"""
    return next(
        (outcome for outcome in ("defeat", "victory") if ctx.action("observe.match_asset", asset=f"battle/{outcome}")),
        None,
    )


@step
def execute(ctx: RunContext) -> None:
    """复查仍有胜负标识才输入；结算验收由调用方负责。"""
    ctx.action("observe.capture_screen")
    if ctx.condition("step.luxcavation_confirm_battle_result"):
        ctx.action("control.key_press", key="enter")
