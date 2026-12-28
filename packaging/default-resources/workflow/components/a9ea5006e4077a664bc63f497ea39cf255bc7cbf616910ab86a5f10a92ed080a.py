"""从经验采光关卡页尝试进入战斗准备页。"""

from lalc import RunContext, step


def condition(ctx: RunContext) -> bool:
    """仍在采光关卡页、且未进入战斗准备页时才适用。"""
    return bool(ctx.action("observe.match_asset", asset="luxcavation/title")) and not ctx.condition(
        "step.confirm_team_battle"
    )


@step
def execute(ctx: RunContext) -> None:
    """新帧复查后点一次原有的进入坐标，随后交回上层。"""
    ctx.action("observe.capture_screen")
    if ctx.condition("step.exp_enter_level"):
        ctx.action("control.click", x=1110, y=480)
