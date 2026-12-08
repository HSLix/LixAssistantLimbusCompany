"""主界面底部导航：按中英文标签点一次 Drive（驾驶席），落点由上层重新观察。"""
import re

from lalc import RunContext, step

# 底部导航条（1280x720 实测：玻璃窗／罪人／驾驶席／放映室／提取／自动贩卖机，标签中心 y≈655）。
# 区域只包这一横条，避开左下角体力与狂气读数
NAV_REGION = {"x": 770, "y": 600, "width": 510, "height": 120}
# Drive 标签：中文「驾驶席」、英文「Drive」。旧素材 main_navigate/drive 含英文文字，
# 游戏切成中文后不再命中，所以这里按标签文字定位，语言变化时只改这份词表
DRIVE_LABELS = ("驾驶席", "drive")
# 同一横条上的其它导航标签：只用来确认当前确实在主界面，避免在别的页面盲点
NAV_LABELS = (
    "玻璃窗",
    "window",
    "罪人",
    "sinners",
    "驾驶席",
    "drive",
    "放映室",
    "theater",
    "提取",
    "extract",
    "自动贩卖机",
    "dispense",
)
MIN_NAV_LABELS = 3
# 英文界面下的模板兜底：中文界面不会命中，命中时仍按模板中心点击
DRIVE_ASSETS = ("main_navigate/drive", "main_navigate/drive_selected")
# 点击后的固定等待：只留给 Drive 页面开始切换；是否已经离开主界面由上层下一轮重新观察
AFTER_CLICK_SECONDS = 1.0


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """去掉空白与符号并转小写；中文字符原样保留。"""
    return normalize_match_text(text)


def _nav_items(ctx: RunContext) -> list[dict]:
    """从当前帧全屏 OCR 筛出底部导航条条目。"""
    items = (ctx.action("observe.ocr") or {}).get("items") or []
    return [
        item for item in items
        if (point := item.get("centerxy"))
        and NAV_REGION["x"] <= point[0] <= NAV_REGION["x"] + NAV_REGION["width"]
        and NAV_REGION["y"] <= point[1] <= NAV_REGION["y"] + NAV_REGION["height"]
    ]


def _drive_item(items: list[dict]) -> dict | None:
    """在导航条条目里找 Drive 标签（中英文任一到齐），返回该条目。"""
    for item in items:
        text = _norm(item.get("text", ""))
        if any(label in text for label in DRIVE_LABELS):
            return item
    return None


def _in_region(point: list[int], region: dict[str, int]) -> bool:
    """OCR 条目的中心点是否落在给定区域。"""
    x, y = int(point[0]), int(point[1])
    return (
        region["x"] <= x <= region["x"] + region["width"]
        and region["y"] <= y <= region["y"] + region["height"]
    )


def condition(ctx: RunContext, *, ocr_texts: list[str], ocr_centers: list[list[int]]) -> bool:
    """
    当前帧是否 Window 主界面：底部导航条读到 Drive 标签，且同一横条累计至少 MIN_NAV_LABELS 个导航标签；
    英文界面下 Drive 素材命中也算（中文界面素材不命中）。判据与本步 execute 复查使用的是同一份
    NAV_REGION／词表／素材；调用方传本帧整屏 OCR 即可，本函数不截图。
    """
    texts = [
        _norm(str(text))
        for text, point in zip(ocr_texts, ocr_centers, strict=True)
        if len(point) == 2 and _in_region(point, NAV_REGION)
    ]
    has_drive = any(any(label in text for label in DRIVE_LABELS) for text in texts)
    labels = {label for label in NAV_LABELS if any(label in text for text in texts)}
    if has_drive and len(labels) >= MIN_NAV_LABELS:
        return True
    return any(ctx.action("observe.match_asset", asset=asset) for asset in DRIVE_ASSETS)


@step
def execute(ctx: RunContext) -> None:
    """
    先截图复查入口：导航条读到 Drive 标签就点它一次；读不到时用英文素材兜底；
    两者都没有（多半根本不在主界面）时零输入返回。
    是否已经到 Drive 页面由上层下一轮重新观察，本步不轮询、不判定成败。
    """
    ctx.action("observe.capture_screen")
    items = _nav_items(ctx)
    item = _drive_item(items)
    if item is not None:
        center = item.get("centerxy") or (0, 0)
        point = (int(center[0]), int(center[1]))
        ctx.log(f"主界面底部导航读到 Drive 标签「{item.get('text')}」，点击 {point}，等 {AFTER_CLICK_SECONDS} 秒后交回")
        ctx.action("control.click", centerxy=point)
        ctx.action("observe.wait", seconds=AFTER_CLICK_SECONDS)
        return

    found = [
        text for text in NAV_LABELS
        if any(_norm(text) and text in _norm(str(it.get("text", ""))) for it in items)
    ]
    for asset in DRIVE_ASSETS:
        matches = ctx.action("observe.match_asset", asset=asset)
        if matches:
            ctx.log(
                f"导航条没读到 Drive 标签（已读到 {found}），改用英文素材 {asset} 点击 "
                f"{matches[0]['centerxy']}，等 {AFTER_CLICK_SECONDS} 秒后交回"
            )
            ctx.action("control.click", centerxy=matches[0]["centerxy"])
            ctx.action("observe.wait", seconds=AFTER_CLICK_SECONDS)
            return

    ctx.log(
        f"底部导航既没读到 Drive 标签、英文素材也没命中（已读到 {found}），"
        "判断当前不在主界面，不点击",
        level="warning",
        screenshot=True,
    )
