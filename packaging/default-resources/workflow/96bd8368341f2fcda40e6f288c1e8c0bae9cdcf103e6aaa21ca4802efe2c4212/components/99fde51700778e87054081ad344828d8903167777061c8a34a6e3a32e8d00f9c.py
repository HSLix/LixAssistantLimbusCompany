"""处理每日重置后弹出的活动签到板及其 Rewards Acquired 到账弹窗。

游戏在每日重置（06:00 KST）后回到主界面时，会先弹出活动签到板（DAY 1…DAY 14 方格、
右上角 X），随后在签到板上方弹出 Rewards Acquired 到账弹窗。镜牢等任务的业务入口
不认识这两层画面，会连续判为 unknown 并终止任务，所以作为外部中断交给恢复规则。

识别依据签到板的独特特征（多个 DAY n 方格，或活动剩余天数文案加关闭 X），不只看
Rewards Acquired 标题：镜牢结算页同样会出现 Rewards Acquired，那里由
step.mirror_rewards_acquired 负责，本规则不应匹配。

每次 recover 只推进一层：有到账弹窗时点 Confirm；签到板本身先按一次 Enter（签到板滑入
动画期间 X 还在移动，按键不会点偏），等待 1 秒后重新观察，仍在签到板且能看到 X 时才用
鼠标点击。执行器会重新调用业务入口验证，仍在签到板时再次检测本规则。
"""
import re

from lalc import RunContext, normalize_match_text

POPUP_NAME = "活动签到板"
# 签到方格文字，规范化后形如 day3、day10；至少识别到这么多个才认定签到板在场
DAY_TILE = re.compile(r"^day\d{1,2}$")
MIN_DAY_TILES = 3
# 签到板动画未播完时方格可能只识别到一两个，用活动剩余天数文案加关闭 X 兜底
# 英文：★22 Days until the end of Event；中文界面文案尚未在现场确认
BOARD_KEYWORDS = ("daysuntiltheendofevent",)
# 签到板右上角关闭 X 的位置范围与回退坐标（1280x720 客户区，实测中心约 (1019, 207)）
CLOSE_REGION = {"x": 900, "y": 120, "width": 240, "height": 180}
CLOSE_FALLBACK = (1019, 207)
# Rewards Acquired 弹窗：OCR 可能把标题切成两段，按两个词分别匹配；中文标题按「已获得奖励」
REWARD_WORDS = ("rewards", "acquired")
REWARD_WORDS_ZH = ("已获得奖励",)
CONFIRM_LABELS = ("confirm", "确认")
# Confirm 按钮回退坐标，与 step.mirror_rewards_acquired 相同
CONFIRM_FALLBACK = (655, 472)
# 按 Enter 后留给画面响应的时间；1 秒后仍在签到板且能看到 X 时才用鼠标点击
ENTER_WAIT_SECONDS = 1.0
# 点击后留给界面变化的时间
SETTLE_SECONDS = 1.5


def _ocr_items(ctx: RunContext) -> list[dict]:
    """刷新截图并返回整屏 OCR 条目。"""
    ctx.action("observe.capture_screen")
    result = ctx.action("observe.ocr") or {}
    return list(result.get("items") or [])


def _texts(items: list[dict]) -> list[str]:
    """逐条规范化 OCR 文字，去掉空白和符号并转小写。"""
    return [normalize_match_text(str(item.get("text", ""))) for item in items]


def _inside(center, region: dict) -> bool:
    """判断 OCR 中心点是否落在给定区域内。"""
    x, y = center
    return region["x"] <= x < region["x"] + region["width"] and region["y"] <= y < region["y"] + region["height"]


def _close_center(items: list[dict]) -> tuple[int, int] | None:
    """返回签到板右上角识别为 X 的条目中心，识别不到时返回 None。"""
    for item in items:
        center = item.get("centerxy")
        if center and normalize_match_text(str(item.get("text", ""))) == "x" and _inside(center, CLOSE_REGION):
            return (int(center[0]), int(center[1]))
    return None


def _tiles_visible(items: list[dict]) -> bool:
    """签到方格已显示出足够多个，说明签到板已停稳。"""
    return sum(1 for text in _texts(items) if DAY_TILE.match(text)) >= MIN_DAY_TILES


def _board_visible(items: list[dict]) -> bool:
    """签到板在场：多个 DAY n 方格，或活动剩余天数文案且右上角有关闭 X。"""
    if _tiles_visible(items):
        return True
    joined = "".join(_texts(items))
    return any(keyword in joined for keyword in BOARD_KEYWORDS) and _close_center(items) is not None


def _reward_popup_visible(items: list[dict]) -> bool:
    """当前帧是否有 Rewards Acquired／已获得奖励 到账弹窗。"""
    joined = "".join(_texts(items))
    return all(word in joined for word in REWARD_WORDS) or any(word in joined for word in REWARD_WORDS_ZH)


def _confirm_center(items: list[dict]) -> tuple[int, int] | None:
    """返回文字为 Confirm／确认 的按钮中心，识别不到时返回 None。"""
    labels = set(CONFIRM_LABELS)
    for item in items:
        center = item.get("centerxy")
        if center and normalize_match_text(str(item.get("text", ""))) in labels:
            return (int(center[0]), int(center[1]))
    return None


def _click_confirm(ctx: RunContext, items: list[dict]) -> None:
    """点掉 Rewards Acquired 到账弹窗：优先点击识别到的 Confirm，识别不到时用回退坐标。"""
    center = _confirm_center(items) or CONFIRM_FALLBACK
    ctx.log(f"{POPUP_NAME}上有 Rewards Acquired 弹窗，点击 Confirm @ {center}")
    ctx.action("control.click", x=center[0], y=center[1])


def _click_close(ctx: RunContext, items: list[dict]) -> None:
    """点击签到板右上角的关闭 X；识别不到 X 时记录 warning 并点回退坐标。"""
    center = _close_center(items)
    if center is None:
        center = CLOSE_FALLBACK
        ctx.log(f"未识别到签到板关闭 X，点击回退坐标 {center}", level="warning", screenshot=True)
    else:
        ctx.log(f"关闭{POPUP_NAME}，点击 X @ {center}")
    ctx.action("control.click", x=center[0], y=center[1])


def detect(ctx: RunContext) -> bool:
    """只观察签到板特征，不在检测阶段按键或点击。"""
    found = _board_visible(_ocr_items(ctx))
    ctx.log(f"检测 {POPUP_NAME}：{found}")
    return found


def recover(ctx: RunContext) -> None:
    """有到账弹窗先点 Confirm；否则按一次 Enter，1 秒后仍看到 X 再鼠标点击。每次只推进一层。

    签到板滑入动画期间方格尚未出现、X 位置还在移动，先按 Enter 尝试关闭（按键不存在点偏
    移动目标的问题），等待 1 秒后重新观察：签到板已消失就交回主流程，仍能看到 X 才用鼠标
    点击；到账弹窗在等待后叠上来时改点 Confirm，不点击被它挡住的 X。
    """
    items = _ocr_items(ctx)
    if not _board_visible(items):
        ctx.log(f"{POPUP_NAME} 已消失，交回主流程")
        return
    if _reward_popup_visible(items):
        _click_confirm(ctx, items)
        ctx.action("observe.wait", seconds=SETTLE_SECONDS)
        return

    ctx.log(f"在{POPUP_NAME}上按 Enter，等待 {ENTER_WAIT_SECONDS} 秒后重新观察")
    ctx.action("control.key_press", key="enter")
    ctx.action("observe.wait", seconds=ENTER_WAIT_SECONDS)
    items = _ocr_items(ctx)
    if not _board_visible(items):
        ctx.log(f"按 Enter 后{POPUP_NAME}已消失，交回主流程")
        return
    if _reward_popup_visible(items):
        _click_confirm(ctx, items)
    else:
        _click_close(ctx, items)
    ctx.action("observe.wait", seconds=SETTLE_SECONDS)
