"""信封红点判定：只在右上角信封按钮的右上小区域匹配 ui/red_exclamation_point，不点击。

判定区域按 1280x720 现场固定：信封按钮中心约 (1124,112)，红点中心约 (1147,95)。
区域只包信封右上角，避开右侧季票卡片上的红点（约 (1198,190)）与齿轮按钮。
"""
from lalc import RunContext, step

BADGE_ASSET = "ui/red_exclamation_point"
BADGE_REGION = {"x": 1128, "y": 80, "width": 44, "height": 44}
# 红点是固定像素的小图，0.85 留出少量缩放与抗锯齿余量
BADGE_THRESHOLD = 0.85
DESIGN_WIDTH = 1280
DESIGN_HEIGHT = 720


def _scaled(region: dict[str, int], width: int, height: int) -> dict[str, int]:
    """把 1280x720 设计区域换算到当前客户区。"""
    return {
        "x": region["x"] * width // DESIGN_WIDTH,
        "y": region["y"] * height // DESIGN_HEIGHT,
        "width": max(1, region["width"] * width // DESIGN_WIDTH),
        "height": max(1, region["height"] * height // DESIGN_HEIGHT),
    }


def _matches(ctx: RunContext, *, width: int, height: int) -> list[dict]:
    """当前帧信封右上角区域的红点命中；不截图。"""
    return list(
        ctx.action(
            "observe.match_asset",
            asset=BADGE_ASSET,
            region=_scaled(BADGE_REGION, width, height),
            threshold=BADGE_THRESHOLD,
        )
        or []
    )


def condition(ctx: RunContext, *, width: int = 1280, height: int = 720) -> bool:
    """信封按钮右上角出现红点时为 True；调用方负责先截图。"""
    matches = _matches(ctx, width=width, height=height)
    if not matches:
        return False
    best = max(matches, key=lambda item: float(item.get("score", 0.0)))
    ctx.log(
        f"信封红点命中 {BADGE_ASSET}：score={float(best['score']):.3f}，位置 {best['centerxy']}"
    )
    return True


@step
def execute(ctx: RunContext) -> dict[str, str | bool]:
    """重新截图后做一次红点判定，只观察不点击。"""
    meta = ctx.action("observe.capture_screen")
    matched = ctx.condition(
        "step.mail_badge_check", width=meta["width"], height=meta["height"]
    )
    if not matched:
        ctx.log("信封按钮右上角没有命中红点")
    return {"matched": matched}
