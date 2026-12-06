"""战斗准备确认：队伍与出战顺序已就绪后按 Enter 提交出战，不等待加载完成。"""
from lalc import RunContext, normalize_match_text, step

# 对局内战斗准备页的判据：右下角 Clear Selection 命中即算，不再要求右侧三个页签模板。
# 那三个页签是队伍／罪人选择页的标签，放在对局内准备页上会被队伍数量、贴边与皮肤影响而低于阈值
# （Run 646 三个页签模板全部空返回，只有 clear_selection 命中 0.934）；也不用 OCR 文案兜底。
CLEAR_SELECTION_ASSET = "prepare_team/clear_selection"
# 中文界面：右下角是「重置选择」（Run 722 现场文字中心 (1165,479)），
# 出击按钮是「开始战斗」（同帧文字中心 (1145,589)）。英文素材在中文界面不保证命中，
# 所以页面判据保留中文文字兜底。
CN_CLEAR_REGION = {"x": 1100, "y": 452, "width": 180, "height": 48}
CN_CLEAR_TEXT = "重置选择"
# 右下角出击按钮区域：中文「开始战斗」，英文 To Battle!（Run 865 同帧 OCR 拆成 "To"(1099,587)
# 与 "Battle!"(1166,588)）。两种文案都只作为“已到提交按钮”的证据，
# 提交动作统一按一次 Enter 处理（Run 866 英文界面按 Enter 已成功提交）。
SUBMIT_REGION = {"x": 1060, "y": 555, "width": 180, "height": 65}
SUBMIT_TEXTS = ("开始战斗", "battle")
# 按 Enter 后固定等 2 秒让画面响应；是否进入加载或战斗由上层下一轮重新截图判断
ENTER_WAIT_SECONDS = 2.0












def _cn_text_point(ctx: RunContext, region: dict[str, int], text: str) -> tuple[int, int] | None:
    """对当前帧指定区域做一次局部 OCR，返回包含指定中文文字的条目中心；没命中返回 None。不截图。"""
    result = ctx.action("observe.ocr", region=region) or {}
    for item in result.get("items") or []:
        if text not in str(item.get("text", "")):
            continue
        center = item.get("centerxy") or ()
        if len(center) >= 2:
            return int(center[0]), int(center[1])
    return None


def _submit_text(ctx: RunContext) -> str | None:
    """
    对当前帧右下角出击按钮区域做一次局部 OCR，文字归一化后包含「开始战斗」或 battle 即命中，
    返回命中的文案；没命中返回 None。英文 To Battle! 去空格后仍包含 battle，所以同样命中。
    不截图；命中只作“已到提交按钮”的证据，提交动作统一由调用方按一次 Enter 完成。
    """
    result = ctx.action("observe.ocr", region=SUBMIT_REGION) or {}
    words = tuple(normalize_match_text(word) for word in SUBMIT_TEXTS)
    for item in result.get("items") or []:
        text = normalize_match_text(str(item.get("text", "")))
        if not text:
            continue
        for word in words:
            if word in text:
                return word
    return None


def condition(ctx: RunContext, *, clear_text: str | None = None) -> bool:
    """用当前帧右下角 Clear Selection 模板或中文「重置选择」识别战斗准备页。"""
    if ctx.action("observe.match_asset", asset=CLEAR_SELECTION_ASSET):
        ctx.log(f"战斗准备页判定：{CLEAR_SELECTION_ASSET} 命中", level="debug")
        return True
    if clear_text is not None:
        return CN_CLEAR_TEXT in clear_text
    if _cn_text_point(ctx, CN_CLEAR_REGION, CN_CLEAR_TEXT) is not None:
        ctx.log("战斗准备页判定：中文「重置选择」按钮命中", level="debug")
        return True
    return False












@step
def execute(ctx: RunContext) -> None:
    """
    重新观察，只在战斗准备页提交一次出战后交回；是否进入加载或战斗由上层重新截图判断。
    提交动作统一是“按一次 Enter”：右下角读到中文「开始战斗」或英文 Battle 文案都只算读到提交按钮，
    两种界面走同一条 Enter 处理，不再点文字中心；两种文案都没读到时也仍按一次 Enter 提交并记 warning。
    """
    ctx.action("observe.capture_screen")
    if not ctx.condition("step.confirm_team_battle"):
        ctx.log("当前不在战斗准备页，本 Step 不按键，交回上层", level="warning")
        return
    submit_text = _submit_text(ctx)
    if submit_text:
        ctx.log(f"战斗准备页读到提交按钮文案「{submit_text}」，按 Enter 提交出战")
    else:
        ctx.log(
            "战斗准备页没读到「开始战斗」／Battle 文案，仍按一次 Enter 提交出战",
            level="warning",
            screenshot=True,
        )
    ctx.action("control.key_press", key="enter")
    ctx.action("observe.wait", seconds=ENTER_WAIT_SECONDS)
