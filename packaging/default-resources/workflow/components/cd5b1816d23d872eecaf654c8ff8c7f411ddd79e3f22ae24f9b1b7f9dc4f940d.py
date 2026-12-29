"""镜牢 Dungeon Progress 弹窗：只点一次 Forfeit（放弃本场探索），或点一次放弃确认弹窗的 Confirm。"""
from lalc import RunContext, step

# Dungeon Progress 弹窗（寻路页右上角齿轮打开）：标题是弹窗独有文案，
# 下缘一排按钮依次是 Progress／Forfeit／Continue／To Window／Config。
# 1280x720 现场实测标题中心 (639,228)，按钮文字中心依次
# (444,460)/(542,460)/(640,460)/(738,467)/(836,461)。这里只用来判定弹窗与定位 Forfeit 按钮。
POPUP_REGION = {"x": 330, "y": 190, "width": 580, "height": 320}
POPUP_KEYWORD = "dungeonprogress"
# Forfeit 按钮所在的下缘按钮横带：只在带内找按钮文字，
# 避免把放弃确认弹窗标题里的 Forfeit 当成按钮
BUTTON_BAND = {"x": 330, "y": 370, "width": 580, "height": 115}
FORFEIT_LABELS = ("forfeit", "quitexploring", "放弃", "退出探索")
# 放弃确认弹窗：正文含 Forfeit／Quit exploring／「放弃」「退出探索」，下方一个 Confirm／确认。
# 现场实测（1280x720）标题是 Pause Exploration、正文「Quit exploring the dungeon?」、
# 按钮 Cancel(521,488)／Confirm(778,487)，所以不能只用 Forfeit 一个词当确认弹窗的依据。
CONFIRM_LABELS = ("confirm", "确认")
# 整块弹窗区域：放弃确认弹窗也落在这里（与 step.mirror_halt 的弹窗区域一致）
SCAN_REGION = {"x": 210, "y": 90, "width": 850, "height": 510}
# 未识别到 Forfeit 文字时的回退坐标（1280x720 客户区，取按钮文字行中心）：
# 只在已确认 Dungeon Progress 弹窗打开时使用
FORFEIT_FALLBACK = (542, 460)
# 未识别到 Confirm 文字时的回退坐标（1280x720 客户区，现场实测 Confirm 中心 (778,487)）
CONFIRM_FALLBACK = (778, 487)
# 点击后让弹窗切换生效的固定等待；后续状态交给上层下一轮重新观察
AFTER_CLICK_SECONDS = 0.8


from lalc import normalize_match_text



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


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，保留汉字，避免 OCR 断行影响弹窗与按钮文字匹配。"""
    return normalize_match_text(text)


def _scaled(meta: dict, point: tuple[int, int]) -> tuple[int, int]:
    """把 1280x720 基准坐标的点按当前客户区缩放。"""
    width, height = int(meta["width"]), int(meta["height"])
    return (point[0] * width // 1280, point[1] * height // 720)


def _items_in(meta: dict, items: list[dict], region: dict[str, int]) -> list[dict]:
    """从同一份 OCR 结果里筛出中心落在 region 内的条目；region 是 1280x720 基准坐标，按客户区缩放。"""
    width, height = int(meta["width"]), int(meta["height"])
    left = region["x"] * width // 1280
    top = region["y"] * height // 720
    right = left + max(1, region["width"] * width // 1280)
    bottom = top + max(1, region["height"] * height // 720)
    picked: list[dict] = []
    for item in items:
        center = item.get("centerxy")
        if not center:
            continue
        x, y = int(center[0]), int(center[1])
        if left <= x < right and top <= y < bottom:
            picked.append(item)
    return picked


def _texts(items: list[dict]) -> str:
    """把 OCR 条目合并成规范化小写文本。"""
    return _norm(" ".join(str(item.get("text", "")) for item in items if item.get("text")))


def _center(item: dict) -> tuple[int, int] | None:
    """取 OCR 条目的中心坐标；没有 centerxy 时返回 None。"""
    center = item.get("centerxy")
    if not center:
        return None
    return (int(center[0]), int(center[1]))


def _find_containing(
    items: list[dict], labels: tuple[str, ...]
) -> tuple[tuple[int, int], str] | None:
    """找含给定标签的文字项中心；多命中取最靠下的一处（按钮行只有一个 Forfeit）。"""
    found: list[tuple[tuple[int, int], str]] = []
    for item in items:
        text = _norm(str(item.get("text", "")))
        if not any(label in text for label in labels):
            continue
        center = _center(item)
        if center is not None:
            found.append((center, str(item.get("text", ""))))
    if not found:
        return None
    return max(found, key=lambda pair: pair[0][1])


def _find_exact(
    items: list[dict], labels: tuple[str, ...]
) -> tuple[tuple[int, int], str] | None:
    """找文字正好等于给定标签的按钮中心（Confirm／确认）。"""
    for item in items:
        if _norm(str(item.get("text", ""))) not in labels:
            continue
        center = _center(item)
        if center is not None:
            return center, str(item.get("text", ""))
    return None


@step
def execute(ctx: RunContext) -> None:
    """
    先截图复查入口：既不是 Dungeon Progress 弹窗、也没有放弃确认弹窗时零输入返回。
    放弃确认弹窗在（正文含 Forfeit／Quit exploring／「放弃」「退出探索」，并且有 Confirm／确认）时点一次 Confirm；
    否则在 Dungeon Progress 弹窗的下缘按钮横带里点一次 Forfeit（文字优先，未识别到用回退坐标），
    等固定 0.8 秒后交回。是否已终止探索、落到哪个结算页由上层下一轮重新观察，本步不轮询、不重试。
    """
    frame_ocr = {}
    frame_ocr.clear()
    meta = ctx.action("observe.capture_screen")
    items = list((_frame_ocr(ctx, frame_ocr, SCAN_REGION) or {}).get("items") or [])
    text = _texts(items)
    forfeit_mentioned = any(label in text for label in FORFEIT_LABELS)

    # 【优先级】放弃确认弹窗：标题／说明里含 Forfeit／放弃，并有 Confirm／确认 按钮。
    # 它可能盖在 Dungeon Progress 弹窗之上（弹窗标题仍可读），所以必须先判它
    confirm = _find_exact(items, CONFIRM_LABELS)
    if forfeit_mentioned and confirm is not None:
        target, raw = confirm
        ctx.log(f"放弃确认弹窗在，点击一次 {raw} @ {target}")
        ctx.action("control.click", centerxy=target)
        ctx.action("observe.wait", seconds=AFTER_CLICK_SECONDS)
        return

    if POPUP_KEYWORD in text:
        band_items = _items_in(meta, items, BUTTON_BAND)
        found = _find_containing(band_items, FORFEIT_LABELS)
        if found is None:
            fallback = _scaled(meta, FORFEIT_FALLBACK)
            ctx.log(
                f"未识别到 Forfeit 按钮文字，点击回退坐标 {fallback}（已确认 Dungeon Progress 弹窗）",
                level="warning",
                screenshot=True,
            )
            ctx.action("control.click", x=fallback[0], y=fallback[1])
        else:
            target, raw = found
            ctx.log(f"点击 Dungeon Progress 弹窗的 {raw} 按钮 @ {target}，终止本场镜牢探索")
            ctx.action("control.click", centerxy=target)
        ctx.action("observe.wait", seconds=AFTER_CLICK_SECONDS)
        return

    if forfeit_mentioned:
        # 放弃确认弹窗，但按钮文字没读成 Confirm／确认：按确认弹窗的回退坐标点一次
        fallback = _scaled(meta, CONFIRM_FALLBACK)
        ctx.log(
            f"放弃确认弹窗在但未识别到 Confirm 文字，点击回退坐标 {fallback}",
            level="warning",
            screenshot=True,
        )
        ctx.action("control.click", x=fallback[0], y=fallback[1])
        ctx.action("observe.wait", seconds=AFTER_CLICK_SECONDS)
        return

    ctx.log(
        "当前既不是 Dungeon Progress 弹窗，也没有放弃确认弹窗，不做任何输入",
        level="warning",
        screenshot=True,
    )
