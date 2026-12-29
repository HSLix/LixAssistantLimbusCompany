"""战斗准备确认：队伍与出战顺序已就绪后按 Enter 提交出战，不等待加载完成。"""
import re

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
# 右下角「参战人数 N/12」的计数器区域：只包数字本身，避开左侧「参战人数」标签与下方按钮。
# 参战人数为 0 时「开始战斗」是灰色不可点，按 Enter 不会开始战斗（Run 998 现场：进入战斗节点后的
# 准备页停在 0/12，上层按「本场已选过出战顺序」只做提交，连按 7 轮都不推进，直到撞分支上限）。
# 这里读到 0 就不按 Enter，交回上层重新选人。
PARTICIPANTS_REGION = {"x": 1130, "y": 496, "width": 100, "height": 52}
PARTICIPANTS_ZERO = re.compile(r"^\s*0\s*/\s*\d")
# 按 Enter 后固定等 2 秒让画面响应；是否进入加载或战斗由上层下一轮重新截图判断
ENTER_WAIT_SECONDS = 2.0
# 读不到提交按钮时的重置尝试：点击 Clear Selection／「重置选择」，再在有界轮询内找确认弹窗。
# 与 step.select_team_sinners 使用同一块弹窗区域和确认文案（Confirm／确认／确定），
# 但这里是恢复手段：弹窗不出现就跳过，不按 Enter、不重试输入。
CLEAR_TEXTS = ("clearselection", "重置选择")
RESET_CONFIRM_REGION = {"x": 200, "y": 150, "width": 860, "height": 420}
RESET_CONFIRM_TEXTS = ("confirm", "确认", "确定")
RESET_CONFIRM_POLLS = 4
RESET_CONFIRM_INTERVAL = 0.5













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


def _region_items(ctx: RunContext, frame_ocr: dict, region: dict[str, int]) -> list[dict]:
    """按当前截图中文字中心筛选。"""
    return _frame_ocr(ctx, frame_ocr, region)["items"]


def _cn_text_point(ctx: RunContext, frame_ocr: dict, region: dict[str, int], text: str) -> tuple[int, int] | None:
    """读取当前帧指定区域的 OCR 条目，返回包含指定中文文字的条目中心；没命中返回 None。不截图。"""
    for item in _region_items(ctx, frame_ocr, region):
        if text not in str(item.get("text", "")):
            continue
        center = item.get("centerxy") or ()
        if len(center) >= 2:
            return int(center[0]), int(center[1])
    return None


def _submit_text(ctx: RunContext, frame_ocr: dict) -> str | None:
    """
    对当前帧右下角出击按钮区域读一次 OCR 条目，文字归一化后包含「开始战斗」或 battle 即命中，
    返回命中的文案；没命中返回 None。英文 To Battle! 去空格后仍包含 battle，所以同样命中。
    不截图；命中只作“已到提交按钮”的证据，提交动作统一由调用方按一次 Enter 完成。
    """
    words = tuple(normalize_match_text(word) for word in SUBMIT_TEXTS)
    for item in _region_items(ctx, frame_ocr, SUBMIT_REGION):
        text = normalize_match_text(str(item.get("text", "")))
        if not text:
            continue
        for word in words:
            if word in text:
                return word
    return None


def _participants_zero(ctx: RunContext, frame_ocr: dict) -> bool:
    """
    右下角「参战人数」计数器读数为 0 时返回 True；读不到或不是 0 时返回 False（不据此做判断）。
    只看数字本身（形如 0/12），不依赖中文／英文标签，也不改业务状态。
    """
    text = "".join(str(item.get("text", "")) for item in _region_items(ctx, frame_ocr, PARTICIPANTS_REGION))
    return bool(PARTICIPANTS_ZERO.match(text))


def _clear_point(ctx: RunContext, frame_ocr: dict) -> tuple[int, int] | None:
    """读取当前帧右下角的 OCR 条目，返回 Clear Selection／「重置选择」按钮中心；没命中返回 None。"""
    for item in _region_items(ctx, frame_ocr, CN_CLEAR_REGION):
        text = normalize_match_text(str(item.get("text", "")))
        if not text or not any(word in text for word in CLEAR_TEXTS):
            continue
        center = item.get("centerxy") or ()
        if len(center) >= 2:
            return int(center[0]), int(center[1])
    return None


def _confirm_point(ctx: RunContext, frame_ocr: dict) -> tuple[int, int] | None:
    """在当前帧的弹窗区域找确认按钮：整串等于或以 Confirm／确认／确定 开头才算命中。"""
    words = tuple(normalize_match_text(word) for word in RESET_CONFIRM_TEXTS)
    for item in _region_items(ctx, frame_ocr, RESET_CONFIRM_REGION):
        text = normalize_match_text(str(item.get("text", "")))
        if not text or not any(text == word or text.startswith(word) for word in words):
            continue
        center = item.get("centerxy") or ()
        if len(center) >= 2:
            return int(center[0]), int(center[1])
    return None


def _reset_selection(ctx: RunContext, frame_ocr: dict) -> tuple[bool, str]:
    """
    读不到提交按钮时的恢复动作：点一次 Clear Selection／「重置选择」，再在有界轮询内找确认弹窗并点确认。
    找不到按钮或弹窗不出现都只记录并返回，不按 Enter 兜底（这是与 step.select_team_sinners 清空流程的差别），
    重置是否生效由上层下一轮重新截图判断。
    """
    matches = ctx.action("observe.match_asset", asset=CLEAR_SELECTION_ASSET) or []
    point = None
    if matches:
        if len(matches) > 1:
            ctx.log(f"Clear Selection 命中{len(matches)}处，存在歧义，按第一个点击", level="warning")
        center = matches[0].get("centerxy") or ()
        if len(center) >= 2:
            point = (int(center[0]), int(center[1]))
        how = "模板"
    else:
        point = _clear_point(ctx, frame_ocr)
        how = "OCR 文案"
    if point is None:
        ctx.log(
            "读不到提交按钮，也找不到 Clear Selection／「重置选择」，跳过重置",
            level="warning",
            screenshot=True,
        )
        return False, "未找到 Clear Selection"
    ctx.action("control.click", centerxy=point)
    ctx.log(
        f"点击 Clear Selection／「重置选择」{point}（{how}），随后轮询确认弹窗；"
        "弹窗不出现则跳过，不按 Enter"
    )
    for attempt in range(1, RESET_CONFIRM_POLLS + 1):
        ctx.action("observe.wait", seconds=RESET_CONFIRM_INTERVAL)
        frame_ocr.clear()
        ctx.action("observe.capture_screen", save=False)
        confirm = _confirm_point(ctx, frame_ocr)
        if confirm is None:
            continue
        # 保存证据后帧会刷新，在同一帧上重新取一次按钮中心，不沿用旧帧坐标
        frame_ocr.clear()
        ctx.action("observe.capture_screen")
        confirm = _confirm_point(ctx, frame_ocr) or confirm
        ctx.action("control.click", centerxy=confirm)
        ctx.log(f"第{attempt}次轮询读到确认按钮 {confirm}，已点击确认重置")
        return True, f"点击确认 {confirm}"
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    ctx.log(
        f"轮询约 {RESET_CONFIRM_POLLS * RESET_CONFIRM_INTERVAL:.1f} 秒仍未见确认弹窗，跳过重置（不按 Enter）",
        level="warning",
        screenshot=True,
    )
    return False, "确认弹窗未出现，跳过"


def condition(ctx: RunContext, *, clear_text: str | None = None) -> bool:
    """用当前帧右下角 Clear Selection 模板或中文「重置选择」识别战斗准备页。"""
    frame_ocr = {}
    if ctx.action("observe.match_asset", asset=CLEAR_SELECTION_ASSET):
        ctx.log(f"战斗准备页判定：{CLEAR_SELECTION_ASSET} 命中", level="debug")
        return True
    if clear_text is not None:
        return CN_CLEAR_TEXT in clear_text
    if _cn_text_point(ctx, frame_ocr, CN_CLEAR_REGION, CN_CLEAR_TEXT) is not None:
        ctx.log("战斗准备页判定：中文「重置选择」按钮命中", level="debug")
        return True
    return False












@step
def execute(ctx: RunContext) -> dict[str, str]:
    """
    重新观察，只在战斗准备页提交一次出战后交回；是否进入加载或战斗由上层重新截图判断。
    右下角读到中文「开始战斗」或英文 Battle 文案才算读到提交按钮，按一次 Enter 提交。
    参战人数为 0 时不按 Enter（灰色按钮点了也不会推进），而是返回 reason=no_participants，
    由上层复位出战顺序标记后重新选人。
    读不到提交按钮时不按 Enter，改为尝试一次 Clear Selection／「重置选择」重置：
    确认弹窗不出现就跳过（不按 Enter 兜底），是否需要重新选择罪人顺序由上层按返回结果决定。
    """
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if not ctx.condition("step.confirm_team_battle", clear_text="".join(item["text"] for item in _region_items(ctx, frame_ocr, CN_CLEAR_REGION))):
        ctx.log("当前不在战斗准备页，本 Step 不按键、不重置，交回上层", level="warning")
        return {"submitted": "false", "reason": "not_prepare", "reset": "false"}
    if _participants_zero(ctx, frame_ocr):
        ctx.log(
            "战斗准备页参战人数为 0（开始战斗按钮灰色不可点）：不按 Enter，"
            "交回上层重新选择出战罪人",
            level="warning",
            screenshot=True,
        )
        return {"submitted": "false", "reason": "no_participants", "reset": "false"}
    submit_text = _submit_text(ctx, frame_ocr)
    if not submit_text:
        ctx.log(
            "战斗准备页没读到「开始战斗」／Battle 文案：不按 Enter，改为尝试 Clear Selection 重置",
            level="warning",
            screenshot=True,
        )
        reset, detail = _reset_selection(ctx, frame_ocr)
        return {
            "submitted": "false",
            "reason": "submit_text_unreadable",
            "reset": "true" if reset else "false",
            "reset_detail": detail,
        }
    ctx.log(f"战斗准备页读到提交按钮文案「{submit_text}」，按 Enter 提交出战")
    ctx.action("control.key_press", key="enter")
    ctx.action("observe.wait", seconds=ENTER_WAIT_SECONDS)
    return {
        "submitted": "true",
        "reason": "submitted",
        "submit_text": submit_text,
        "reset": "false",
    }
