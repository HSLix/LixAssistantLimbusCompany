"""镜牢队伍准备页点一次 Confirm，再关闭队伍等级提示，落点由上层重新观察。"""
import re

from lalc import RunContext, step

TEAM_ASSET = "mirror/team_select"
STAR_ASSET = "mirror/star"
# 中文界面的队伍准备页标识：右下角「星芒奖励」（英文模板 mirror/team_select 是 Starlight Bonus）
TEAM_BONUS_REGION = {"x": 1080, "y": 500, "width": 200, "height": 62}
TEAM_BONUS_KEYWORD = "星芒奖励"
# 右下角确认按钮：英文 Confirm、中文「确认」（现场文字中心 (1145,586)）；用 OCR 定位后再点，
# 读不到时回退到固定坐标
CONFIRM_BUTTON_REGION = {"x": 1080, "y": 550, "width": 190, "height": 75}
CONFIRM_LABELS = ("confirm", "确认")
# 点击 Confirm 后的固定等待秒数；只留给页面切换，不用来判定是否已到 star 页
AFTER_CLICK_SECONDS = 1.0
# 确认队伍后屏幕中间出现的队伍等级提示：Current Avg（当前平均等级）／Recommend Level（推荐等级）。
# 区域按 1280x720 基准设计，判定时按实际客户区缩放；只认屏幕中间，避免把其他位置的字当成提示
MIDDLE_REGION = {"x": 320, "y": 160, "width": 640, "height": 400}
# 提示语按规范化文本匹配：Current Avg 允许被 OCR 断成两行；
# Recommend Level 用 recommend + level 两个词判定，兼容游戏里的 Recommended Level 写法。
# 中文界面用「平均等级」「推荐等级」兑底（实际弹窗可能把前缀写成「当前队伍平均等级」）
CURRENT_AVG_KEYWORDS = ("currentavg", "平均等级")
RECOMMEND_KEYWORDS = ("recommend", "推荐等级")
LEVEL_KEYWORD = "level"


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
    """去掉空白和符号并转小写，避免 OCR 断行或断字影响文字匹配；保留中文。"""
    return normalize_match_text(text)


def _scaled(meta: dict, region: dict[str, int]) -> dict[str, int]:
    """把 1280x720 基准坐标的观察区域按当前客户区缩放，避免换分辨率后区域错位。"""
    width, height = int(meta["width"]), int(meta["height"])
    return {
        "x": region["x"] * width // 1280,
        "y": region["y"] * height // 720,
        "width": max(1, region["width"] * width // 1280),
        "height": max(1, region["height"] * height // 720),
    }


def _middle_text(items: list[dict], region: dict[str, int]) -> str:
    """从整屏 OCR 条目里挑出中心点落在屏幕中间区域的文字，合并成规范化小写文本。"""
    left = int(region["x"])
    top = int(region["y"])
    right = left + int(region["width"])
    bottom = top + int(region["height"])
    parts: list[str] = []
    for item in items:
        center = item.get("centerxy") or (0, 0)
        x, y = int(center[0]), int(center[1])
        if left <= x <= right and top <= y <= bottom:
            text = str(item.get("text", ""))
            if text:
                parts.append(text)
    return _norm(" ".join(parts))


@step
def execute(ctx: RunContext, *, confirm_x: int = 1146, confirm_y: int = 587) -> None:
    """
    先截图复查入口：已在 star 页面时零输入返回；不在镜牢队伍准备页时也不点击；
    确在队伍准备页才点击一次固定坐标的 Confirm，等固定 1 秒后重新截图做一次全屏 OCR：
    屏幕中间读到 Current Avg／Recommend Level（确认队伍后的等级提示）就按一次 Enter 关闭提示后交回；
    没有读到就零输入交回。提示是否消失、是否已进入 star 页由上层下一轮重新观察，本步不轮询。
    """
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if ctx.action("observe.match_asset", asset=STAR_ASSET):
        ctx.log("已在 star 页面，无需再次 Confirm")
        return
    team_page = bool(ctx.action("observe.match_asset", asset=TEAM_ASSET))
    if not team_page:
        # 中文界面：英文模板不命中，用右下角「星芒奖励」文字确认本页是镜牢队伍准备页
        bonus = _frame_ocr(ctx, frame_ocr, TEAM_BONUS_REGION) or {}
        raw = " ".join(
            str(item.get("text", "")) for item in (bonus.get("items") or [])
        )
        team_page = TEAM_BONUS_KEYWORD in raw
    if not team_page:
        ctx.log("当前不是镜牢队伍准备页，不点击 Confirm", level="warning", screenshot=True)
        return

    # 确认按钮位置用本轮 OCR 核对：中英界面文字固定，读不到时回退到固定坐标
    button = _frame_ocr(ctx, frame_ocr, CONFIRM_BUTTON_REGION) or {}
    target = None
    for item in button.get("items") or []:
        if str(item.get("text", "")).strip().lower() in CONFIRM_LABELS:
            target = item
            break
    if target and target.get("centerxy"):
        point = tuple(int(v) for v in target["centerxy"])
        how = f"OCR 定位「{target.get('text')}」"
    else:
        point = (confirm_x, confirm_y)
        how = "固定坐标"
    ctx.log(f"点击镜牢队伍准备页 Confirm {point}（{how}），等 {AFTER_CLICK_SECONDS} 秒后复查队伍等级提示")
    ctx.action("control.click", x=point[0], y=point[1])
    ctx.action("observe.wait", seconds=AFTER_CLICK_SECONDS)

    # 提示随页面切换出现：observe.ocr 只读当前帧，必须先重新截图；全屏识别一次后按中心点筛中间区域
    frame_ocr.clear()
    meta = ctx.action("observe.capture_screen")
    result = _frame_ocr(ctx, frame_ocr) or {}
    items = list(result.get("items") or [])
    middle = _middle_text(items, _scaled(meta, MIDDLE_REGION))
    current_avg = any(word in middle for word in CURRENT_AVG_KEYWORDS)
    recommend_level = any(word in middle for word in RECOMMEND_KEYWORDS) or (
        "recommend" in middle and LEVEL_KEYWORD in middle
    )
    if not (current_avg or recommend_level):
        ctx.log("确认队伍后屏幕中间未读到 Current Avg／Recommend Level（中英均未识别），不按 Enter", screenshot=True)
        return
    keyword = "Current Avg／平均等级" if current_avg else "Recommend Level／推荐等级"
    ctx.log(f"确认队伍后屏幕中间读到 {keyword}，按一次 Enter 关闭队伍等级提示后交回")
    ctx.action("control.key_press", key="enter")
