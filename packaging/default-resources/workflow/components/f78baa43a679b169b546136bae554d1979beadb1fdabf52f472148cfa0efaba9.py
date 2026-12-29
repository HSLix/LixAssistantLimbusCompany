from lalc import RunContext, step

WIN_RATE_SELECTED_ASSET = "battle/win_rate_selected"
# 未选中状态下的 Win Rate 按钮文字模板：P 键无效时按它的 centerxy 用鼠标点一次
WIN_RATE_ASSET = "battle/win_rate"
# 中文界面：这颗按钮是「胜率」（Run 723 现场文字中心 (1006,546)，下方是「伤害」(1007,585)）。
# 英文素材 battle/win_rate 与 battle/win_rate_selected 在中文界面都不命中，旧实现只会反复按 P、
# 从不按 Enter 开战，战斗子流程连续第四次命中同一分支后失败。区域只包右侧这两颗按钮。
CN_WIN_RATE_REGION = {"x": 940, "y": 505, "width": 140, "height": 110}
CN_WIN_RATE_TEXT = "胜率"
# 中文界面点完「胜率」再按 Enter 后的等待：取 1.5 秒而不是 0.5 秒，让选技能阶段真正结束、
# 右侧两颗按钮在下一帧已经不在了——否则战斗子流程下一轮又把同一帧判成可推进，
# 连续第四次命中 step.battle_select_winrate 会在输入前报分支上限
CN_TURN_WAIT_SECONDS = 1.5
# 按 P 后等待选中状态刷新，以及点击后交回上层前的短暂等待
KEY_WAIT_SECONDS = 0.5
CLICK_WAIT_SECONDS = 0.5
# 确认 win rate 已选中后立即按 Enter 开战，再短暂等待让开战画面刷新
ENTER_WAIT_SECONDS = 0.5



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


def _hit(ctx: RunContext, assets: list[str]) -> list[str]:
    """按同一截图统计命中素材，返回命中名称。"""
    return [asset for asset in assets if ctx.action("observe.match_asset", asset=asset)]


def _selected(ctx: RunContext) -> bool:
    """当前内存帧是否已出现 win rate 选中标记；不刷新截图。"""
    return bool(ctx.action("observe.match_asset", asset=WIN_RATE_SELECTED_ASSET))


def _cn_win_rate_point(ctx: RunContext, frame_ocr: dict) -> tuple[int, int] | None:
    """对当前帧右侧按钮区做一次局部 OCR，返回中文「胜率」按钮中心；没命中返回 None。不截图。"""
    result = _frame_ocr(ctx, frame_ocr, CN_WIN_RATE_REGION) or {}
    for item in result.get("items") or []:
        if CN_WIN_RATE_TEXT not in str(item.get("text", "")):
            continue
        center = item.get("centerxy") or ()
        if len(center) >= 2:
            return int(center[0]), int(center[1])
    return None


def _in_battle(ctx: RunContext, frame_ocr: dict, continue_battle_assets: list[str]) -> bool:
    """是否在可推进的战斗画面：英文战斗素材任一命中，或右侧读到中文「胜率」按钮。不截图。"""
    if _hit(ctx, continue_battle_assets):
        return True
    return _cn_win_rate_point(ctx, frame_ocr) is not None


@step
def execute(ctx: RunContext, *, continue_battle_assets: list[str]) -> None:
    """截图复查入口条件，未选中 win rate 时先按一次 P；按键后复查仍未选中就点一次 Win Rate 按钮。

    只做这一组固定尝试（一次按键 + 至多一次点击），不在本步内轮询或重试业务输入。
    按键后已用新截图确认 win rate 选中时，直接按一次 Enter 开战，不再交回上层等下一轮
    重新截图后再走 step.start_battle_until；鼠标点击兜底是否选中仍由上层用新画面验收。
    """

    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")

    if not _in_battle(ctx, frame_ocr, continue_battle_assets):
        ctx.log("未在 可选winrate 的页面，本轮不操作", level="warning", screenshot=True)
        return

    if _selected(ctx):
        ctx.log("win rate 已选中，本轮不操作")
        return

    # 中文界面：没有可用的选中态素材，改成一维固定动作：点一次「胜率」按钮选择最大胜率自动选技能，
    # 再按一次 Enter 开战。两个动作合并在同一次调用内，避免下一轮重复派发同一分支而从不按 Enter
    cn_point = _cn_win_rate_point(ctx, frame_ocr)
    if cn_point is not None:
        ctx.log(f"中文界面：点击「胜率」{cn_point}，再按一次 Enter 开战")
        ctx.action("control.click", centerxy=cn_point)
        ctx.action("observe.wait", seconds=CLICK_WAIT_SECONDS)
        ctx.action("control.key_press", key="enter")
        ctx.action("observe.wait", seconds=CN_TURN_WAIT_SECONDS)
        ctx.log("已按 Enter 开战，是否进入下一回合／战斗结束由上层重新截图验收")
        return

    ctx.log("未选中 win rate，按一次 P")
    ctx.action("control.key_press", key="p")
    ctx.action("observe.wait", seconds=KEY_WAIT_SECONDS)

    # 按键后必须重新截图再判：部分战斗画面里 P 键无效（会命中，选中状态不变化），
    # 沿用按键前的帧无法发现没生效，也就不会走到鼠标点击兜底
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if _selected(ctx):
        # P 键生效即在同一帧证据下开战，省掉“下一轮重新截图再分派 start_battle_until”的一次循环
        ctx.log("P 键已生效，win rate 处于选中状态，立即按一次 Enter 开战")
        ctx.action("control.key_press", key="enter")
        ctx.action("observe.wait", seconds=ENTER_WAIT_SECONDS)
        return

    matches = ctx.action("observe.match_asset", asset=WIN_RATE_ASSET)
    if not matches:
        ctx.log(
            f"P 键未生效且当前帧未匹配到 {WIN_RATE_ASSET} 按钮，不输入，交回上层",
            level="warning",
            screenshot=True,
        )
        return
    if len(matches) > 1:
        ctx.log(f"{WIN_RATE_ASSET} 命中{len(matches)}个，存在歧义，按第一个命中点击", level="warning")

    ctx.action("control.click", centerxy=matches[0]["centerxy"])
    ctx.log(
        f"P 键未生效，已改用鼠标点击 Win Rate 按钮 @ {matches[0]['centerxy']}，是否选中由上层重新截图验收"
    )
    ctx.action("observe.wait", seconds=CLICK_WAIT_SECONDS)
