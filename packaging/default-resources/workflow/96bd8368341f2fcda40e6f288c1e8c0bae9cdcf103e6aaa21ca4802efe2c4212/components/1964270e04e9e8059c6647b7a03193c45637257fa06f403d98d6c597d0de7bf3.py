"""镜牢入口弹窗：复查后点击一次确认进入或继续探索。"""
from lalc import RunContext, step, ocr_condition_args

# 中央弹窗文案：英文 Will you enter／Dungeon Progress，中文「迷宫进度」（现场实测标签中心 (639,235)）。
# 进入确认弹窗的中文标题实际看到再补，按钮文字本身就是可靠判据
PROGRESS_TEXTS = ("dungeon progress", "迷宫进度")
CONFIRM_TEXTS = ("will you enter", "要进入", "进入迷宫", "是否进入")
# 弹窗按钮：英文 Resume／Enter／Cancel，中文 继续／进入／取消；只点继续与进入，不点取消
RESUME_LABELS = ("resume", "继续")
ENTER_LABELS = ("enter", "进入")
CANCEL_LABELS = ("cancel", "取消")

# 客户区固定 1280x720：中央弹窗区域
POPUP_REGION = {"x": 420, "y": 175, "width": 440, "height": 365}
# 弹窗动画稳定后重新取一次文本，再据此选择按钮，避开上一帧的位置
STABLE_WAIT_SECONDS = 0.6


def _popup_items(items: list[dict]) -> list[dict]:
    """从当前帧的全屏 OCR 筛出中央弹窗区域。"""
    return [
        item for item in items
        if (point := item.get("centerxy"))
        and POPUP_REGION["x"] <= point[0] <= POPUP_REGION["x"] + POPUP_REGION["width"]
        and POPUP_REGION["y"] <= point[1] <= POPUP_REGION["y"] + POPUP_REGION["height"]
    ]


def condition(ctx: RunContext, *, popup_texts: list[str] | None = None) -> str | None:
    """用调用方传入的同帧弹窗文字或当前帧中部 OCR 识别弹窗类型。"""
    if popup_texts is None:
        items = (ctx.action("observe.ocr") or {}).get("items") or []
        popup_texts = [str(item.get("text") or "") for item in _popup_items(items)]
    text = " ".join(popup_texts).lower()
    if any(word in text for word in PROGRESS_TEXTS):
        return "progress"
    if any(word in text for word in CONFIRM_TEXTS):
        return "confirm"
    # 标题读不到时用按钮组合兑底：进入／Enter ＋ 取消／Cancel 就是进入确认弹窗
    # （进度弹窗只有 继续／终止探索／取消，没有进入）
    if any(word in text for word in ENTER_LABELS) and any(
        word in text for word in CANCEL_LABELS
    ):
        return "confirm"
    return None


def _click_popup_button(
    ctx: RunContext, items: list[dict], labels: tuple[str, ...], fallback: tuple[int, int]
) -> None:
    """在弹窗内点击文字完全匹配任一标签且最接近 fallback 的按钮，否则退回固定坐标。"""
    candidates = [
        item for item in items
        if str(item.get("text", "")).strip().lower() in labels
    ]
    if not candidates:
        ctx.log(f"弹窗未识别到 {labels} 文本，点击回退坐标 {fallback}", level="warning")
        ctx.action("control.click", x=fallback[0], y=fallback[1])
        return

    def distance(item: dict) -> float:
        """候选按钮中心到回退坐标的距离。"""
        center = item.get("centerxy") or fallback
        return ((center[0] - fallback[0]) ** 2 + (center[1] - fallback[1]) ** 2) ** 0.5

    target = min(candidates, key=distance)
    ctx.log(f"弹窗点击 {target.get('text')} @ {target.get('centerxy')}")
    ctx.action("control.click", centerxy=tuple(target.get("centerxy")))


@step
def execute(
    ctx: RunContext, *, confirm_x: int = 779, confirm_y: int = 485,
    resume_x: int = 639, resume_y: int = 398, expected_popup: str | None = None,
) -> None:
    """等动画稳定后在新帧复查；类型未变才点击一次，随后交回上层。"""
    ctx.action("observe.wait", seconds=STABLE_WAIT_SECONDS)
    meta = ctx.action("observe.capture_screen")
    items = (ctx.action("observe.ocr") or {}).get("items") or []
    if ctx.condition(
        "step.wait_normal_transition", width=meta["width"], height=meta["height"],
        **ocr_condition_args({"items": items}),
    ):
        return
    items = _popup_items(items)
    popup = ctx.condition(
        "step.mirror_confirm_entry",
        popup_texts=[str(item.get("text") or "") for item in items],
    )
    if popup is None or (expected_popup is not None and popup != expected_popup):
        ctx.log("入口弹窗已经消失或类型发生变化，本轮不点击", level="warning", screenshot=True)
        return
    if popup == "progress":
        _click_popup_button(ctx, items, RESUME_LABELS, (resume_x, resume_y))
    elif popup == "confirm":
        _click_popup_button(ctx, items, ENTER_LABELS, (confirm_x, confirm_y))
