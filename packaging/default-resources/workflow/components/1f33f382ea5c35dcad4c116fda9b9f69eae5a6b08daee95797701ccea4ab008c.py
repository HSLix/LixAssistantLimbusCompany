"""镜牢商店「自维护饰品」辅助一步：判定右侧饰品列表的滚动条状态，必要时往下滚一屏。

滚动口径与 step.mirror_shop_fuse_scroll（饰品合成）统一（开发者要求）：把判定做进 Step、先判后滚——
1. 先截一帧，确认还在 Sell E.G.O Gift 弹窗上（ctx.condition("step.mirror_sell_gift_close")）；
2. 只在这一帧上匹配右侧滚动条滑块模板 mirror/shop/sell_gift_scroll_end（阈值 0.8）：
   - 没命中 → no_scrollbar（列表短、没有滚动块，也就没有更多屏），不滚动直接交回；
   - 命中且中心 y 到滑轨底部（466±6）→ at_bottom，不滚动；
   - 命中但还没到底 → 在格区中间往下滚 SCROLL_STEPS 格、等 0.8s → scrolled；
3. 不在弹窗上 → not_popup，零输入返回。
上层只看 action：no_scrollbar / at_bottom 都直接结束扫描，只有 scrolled 才继续观察下一屏。
本步不点任何卡片、不读价格数字，滚动效果由上层重新截图后的观察判断。
"""
from lalc import RunContext, step

# 格区中间偏下的滚动位置（1280x720 实测列表区域 x 615~1120、y 195~535）
GRID_SCROLL_POINT = (880, 365)
# 一屏往下滚的格数（与 step.mirror_shop_fuse_scroll 一致）
SCROLL_STEPS = 5
# 滚动后等待列表停稳
SCROLL_SETTLE_SECONDS = 0.8
# 右侧滚动条区域（1280x720 实测：滑块 x≈1103..1122、滑轨 y≈197..504）。
# 与 step.mirror_shop_fuse_scroll 用同一个滑块模板与阈值；这里保留售出弹窗实测的窄区域。
SCROLLBAR_REGION = {"x": 1090, "y": 190, "width": 50, "height": 330}
SCROLL_THUMB_ASSET = "mirror/shop/sell_gift_scroll_end"
SCROLL_THUMB_THRESHOLD = 0.8
# 滑块命中中心 y：实测滚 10 格到底后 466（与融合页同一套滑轨）
SCROLL_THUMB_BOTTOM_Y = 466
SCROLL_BOTTOM_TOLERANCE = 6


@step
def execute(ctx: RunContext) -> dict[str, str]:
    """
    先截屏、再用滑块模板判定滚动条状态（不做任何点击）：
    - 不在 Sell E.G.O Gift 弹窗上 → not_popup，零输入返回；
    - 没命中滑块 → no_scrollbar（列表短、没有滚动块，也就没有更多屏）并结束；
    - 命中且中心 y 到滑轨底部 → at_bottom 并结束；
    - 命中但还没到底 → 在格区中间往下滚 SCROLL_STEPS 格、等待后返回 scrolled，
      由上层重新截图观察下一屏。
    本步不点选饰品、不判断业务完成。
    """
    ctx.action("observe.capture_screen")
    if not ctx.condition("step.mirror_sell_gift_close"):
        ctx.log("当前不在 Sell E.G.O Gift 弹窗上，本步不滚动列表", level="warning", screenshot=True)
        return {"action": "not_popup"}

    # 只在这一帧上用滑块模板判断滚动块是否存在／是否到底，不做固定坐标点击
    hits = (
        ctx.action(
            "observe.match_asset",
            asset=SCROLL_THUMB_ASSET,
            region=SCROLLBAR_REGION,
            threshold=SCROLL_THUMB_THRESHOLD,
        )
        or []
    )
    ys = [int(hit["centerxy"][1]) for hit in hits if hit.get("centerxy")]
    if not ys:
        ctx.log(
            f"右侧滚动条没有匹配到滑块模板 {SCROLL_THUMB_ASSET}，按列表已无更多屏处理",
            level="info",
            screenshot=True,
        )
        return {"action": "no_scrollbar"}
    thumb_y = max(ys)
    if thumb_y >= SCROLL_THUMB_BOTTOM_Y - SCROLL_BOTTOM_TOLERANCE:
        ctx.log(f"滚动条滑块中心 y={thumb_y}，已到滑轨底部，列表到底")
        return {"action": "at_bottom", "thumb_y": str(thumb_y)}
    ctx.log(
        f"滚动条滑块中心 y={thumb_y}，还没到底，在格区 {GRID_SCROLL_POINT} "
        f"往下滚 {SCROLL_STEPS} 格"
    )
    ctx.action("control.scroll", direction="down", steps=SCROLL_STEPS, centerxy=GRID_SCROLL_POINT)
    ctx.action("observe.wait", seconds=SCROLL_SETTLE_SECONDS)
    ctx.log(f"已往下滚 {SCROLL_STEPS} 格并等待 {SCROLL_SETTLE_SECONDS}s，交上层重新观察下一屏")
    return {"action": "scrolled", "thumb_y": str(thumb_y)}
