"""镜牢商店：Keyword Refresh 一次调用走完「打开弹窗 → 选关键词 → 提交」。
在商店页点右上角第二个按钮（Keyword Refresh）打开「Shop - Keyword Refresh」弹窗后，
弹窗一出现就在同一次调用里按本队流派选关键词（固定坐标），再点弹窗底部 Refresh 提交一次（提交才扣 Cost）；
打开失败或弹窗中途关闭时零输入返回对应动作名，由上层决定退回普通 Refresh。
只用于「技能替换已经买完、饰品还有未买下的位置」的刷新；技能替换没买完时仍用普通 Refresh。
中文化适配：右上角 Keyword Refresh 按钮改成固定坐标（不再用只带 en 标签的按钮模板）；
弹窗是否打开、花费提示与底部「刷新」按钮都改成「整屏 OCR 一次 + 按区域过滤」，
中文标题「商店 - 关键词刷新」、按钮「取消」「刷新」与英文标题同一套判据（Run 828 现场）。"""
import re

from lalc import ocr_condition_args, RunContext, step

# 商店页标识（三条判据取或，任一成立就算商店页）：
# ① 右上角普通 Refresh 按钮模板命中；② Keyword Refresh 按钮模板命中；③ 左上角 Shop 标题文字。
# 单个按钮模板在遮挡／动画帧下可能只命中一个，短标题 OCR 也会偶发漏识别，取或后不再要求两个同时命中。
# 左上角 Shop 标题：1280x720 实测文字中心 (256, 122)、宽约 70；
# 区域只包标题横幅，避开下方 Shop Mirror Dungeon 海报里的 Shop 字样（y≈180 起）与右侧 Cost 数字
# 当前持有 Cost：Shop 标题右侧硬币图标后面的数字
COST_REGION = {"x": 540, "y": 100, "width": 120, "height": 60}
# 右上角两个刷新按钮：靠左是普通 Refresh、靠右是 Keyword Refresh，两个都用固定坐标点击，
# 不再依赖 mirror/shop/refresh 与 mirror/shop/keyword_refresh 模板（素材只带 en 标签，中文界面不命中）。
# 中文界面 Run 828 现场 1280x720 整屏 OCR 实测：「刷新」文字中心 (1014,122)、「关键词刷新」(1157,122)，
# 本步只点 (1157,122)，绝不点左边的普通 Refresh（那会白花 Cost 且不抬升流派概率）。
KEYWORD_REFRESH_POINT = (1157, 122)
# 关键词刷新弹窗：一次整屏 OCR 后按区域过滤，不再用标题模板 mirror/shop/shop_keyword_refresh。
# 中文标题是「商店 - 关键词刷新」（Run 828 现场文字中心 (530,128)），英文是 Shop - Keyword Refresh；
# 标题区同时含「关键词／keyword」与「刷新／refresh」即算打开，底部按钮区读到「取消 + 刷新」为后备。
# 融合页的关键词选择弹窗标题含「选择」、底部是「取消／确认」，两个判据都不命中。
KEYWORD_POPUP_TITLE_REGION = {"x": 200, "y": 95, "width": 860, "height": 70}
KEYWORD_POPUP_BUTTON_REGION = {"x": 350, "y": 535, "width": 600, "height": 65}
# 弹窗里的花费提示（读它只为区分免费关键词刷新 N=0：Cost 不会下降）：
# 中文是两行「所选关键词的E.G.O饰品出现的概率大幅增加。」「是否要使用90经费进行关键词刷新？」
# （Run 828 现场两行文字中心 y≈183／205，数字在第二行），英文是单行 Spend N Cost to Keyword Refresh?，
# 同一块区域都能覆盖；标题栏的 Cost 数字（y≈136）与关键词卡片标签（y≧335）都在区域外。
KEYWORD_POPUP_COST_REGION = {"x": 400, "y": 172, "width": 560, "height": 56}
# 弹窗中部十个流派卡片的固定点击落点（1280x720 实测标签中心，两行五列，列间距≈153、行间距≈139）：
# 行 1 BURN／BLEED／TREMOR／RUPTURE／SINKING，行 2 POISE／CHARGE／SLASH／PIERCE／BLUNT
KEYWORD_CELLS = {
    "burn": (334, 335),
    "bleed": (487, 336),
    "tremor": (641, 336),
    "rupture": (795, 335),
    "sinking": (948, 336),
    "poise": (334, 474),
    "charge": (488, 474),
    "slash": (640, 475),
    "pierce": (795, 474),
    "blunt": (949, 474),
}
# 弹窗底部「刷新」的兜底落点（1280x720 实测中文「刷新」文字中心 (783,568)，英文 Refresh 同一位置）：
# 优先用 OCR 读到的按钮文字中心，读不到才用这个固定点；只有确认弹窗仍开着才点，避免在商店页误点商品区
POPUP_REFRESH_POINT = (783, 568)
# 技能替换弹窗会盖住右上角两个刷新按钮，不能盲点
SKILL_POPUP_REGION = {"x": 175, "y": 95, "width": 570, "height": 78}
SKILL_POPUP_KEYWORDS = ("replace", "skill")
SKILL_POPUP_ACTION_REGION = {"x": 400, "y": 505, "width": 520, "height": 70}
SKILL_POPUP_ACTION_KEYWORDS = ("cancel", "confirm")
# 饰品详情弹窗盖在商店页上：此时点刷新按钮只会落到详情或商品区上。
# 标题 Purchase E.G.O Gifts 用素材 mirror/shop/purchase_ego_gifts（351x25）做模板匹配，
# 搜索区域放宽到能完整容纳模板
DETAIL_TITLE_ASSET = "mirror/shop/purchase_ego_gifts"
DETAIL_TITLE_REGION = {"x": 340, "y": 140, "width": 420, "height": 60}
DETAIL_TITLE_THRESHOLD = 0.85
# 本队流派：队伍配置页按队伍保存的初始饰品类别（gift_keyword），取值与弹窗里的关键词一致（小写）
MIRROR_PAGE_ID = "mirror.settings"
TEAM_PAGE_ID = "sinners.team_presets"
TEAMS_KEY = "teams"
KEYWORD_KEY = "gift_keyword"
DEFAULT_TEAM = 1
MAX_TEAMS = 40
KEYWORD_NONE = "none"
# 本次关键词刷新已经点过弹窗里的 Refresh 的记录：弹窗仍开着时不能再点一次（会重复扣 Cost）。
# 打开弹窗的第一段会清掉它，弹窗关闭后的下一段也会重新开始
RUNTIME_KEY = "mirror.runtime"
COMMITTED_KEY = "shop_keyword_refresh_committed"
# 本场镜牢实际使用的队伍记在 mirror.runtime.team_used 里（task.mirror 进场时写入）：
# 镜牢队伍逐场轮换，设置页的 mirror_team 只是循环里的第一支，不能代表本场队伍
TEAM_USED_KEY = "team_used"
# 固定等待秒数：打开弹窗、选中关键词、提交刷新各等一次；是否生效由上层重新观察判断
OPEN_WAIT_SECONDS = 1.2
SELECT_WAIT_SECONDS = 0.6
SUBMIT_WAIT_SECONDS = 1.5
# 点击 Keyword Refresh 后弹窗要等滑入动画：打开后在本步内有界复查几次，
# 一看到弹窗就紧接着选关键词并提交，不再交回上层等下一轮
POPUP_WAIT_SECONDS = 0.7
POPUP_WAIT_ATTEMPTS = 4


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
    """去掉空白和符号并转小写，避免 OCR 断行或断字影响文字匹配。"""
    return normalize_match_text(text)


def _region_text(ctx: RunContext, frame_ocr: dict, region: dict[str, int]) -> str:
    """对当前帧指定区域做一次局部 OCR，返回规范化小写文本；不刷新截图。"""
    result = _frame_ocr(ctx, frame_ocr, region) or {}
    items = result.get("items") or []
    joined = " ".join(str(item.get("text", "")) for item in items if item.get("text"))
    return _norm(joined)


def _skill_popup_open(ctx: RunContext, frame_ocr: dict) -> bool:
    """当前帧是否停在技能替换弹窗（它会盖住右上角刷新按钮）。"""
    text = _region_text(ctx, frame_ocr, SKILL_POPUP_REGION)
    if all(word in text for word in SKILL_POPUP_KEYWORDS):
        return True
    actions = _region_text(ctx, frame_ocr, SKILL_POPUP_ACTION_REGION)
    return all(word in actions for word in SKILL_POPUP_ACTION_KEYWORDS)


def _detail_open(ctx: RunContext) -> bool:
    """当前帧是否已打开饰品商品详情：标题用素材 mirror/shop/purchase_ego_gifts 匹配。"""
    return bool(
        ctx.action(
            "observe.match_asset",
            asset=DETAIL_TITLE_ASSET,
            region=DETAIL_TITLE_REGION,
            threshold=DETAIL_TITLE_THRESHOLD,
        )
    )


def _screen_items(ctx: RunContext, frame_ocr: dict) -> list[dict]:
    """对当前帧整屏 OCR 一次，返回全部条目；弹窗判据都从这份结果里按区域过滤。"""
    return list((_frame_ocr(ctx, frame_ocr) or {}).get("items") or [])


def _in_region(item: dict, region: dict[str, int]) -> bool:
    """该 OCR 条目的中心是否落在给定区域。"""
    center = item.get("centerxy") or (0, 0)
    x, y = int(center[0]), int(center[1])
    return (
        int(region["x"]) <= x <= int(region["x"]) + int(region["width"])
        and int(region["y"]) <= y <= int(region["y"]) + int(region["height"])
    )


def _items_text(items: list[dict], region: dict[str, int]) -> str:
    """从整屏 OCR 结果里挑出中心落在该区域的条目，返回规范化小写文本。"""
    texts = [str(item.get("text", "")) for item in items if _in_region(item, region)]
    return _norm(" ".join(text for text in texts if text))


def _keyword_popup_open(items: list[dict]) -> bool:
    """
    当前帧是否已打开关键词刷新弹窗：标题区同时含「关键词」与「刷新」（英文 keyword／refresh）为主，
    底部按钮区同时读到「取消」与「刷新」（英文 Cancel／Refresh）为后备。
    融合页的关键词选择弹窗标题含「选择」、底部是「取消／确认」，两个判据都不命中。
    """
    title = _items_text(items, KEYWORD_POPUP_TITLE_REGION)
    if ("关键词" in title and "刷新" in title) or ("keyword" in title and "refresh" in title):
        return True
    actions = _items_text(items, KEYWORD_POPUP_BUTTON_REGION)
    has_cancel = "取消" in actions or "cancel" in actions
    has_commit = "刷新" in actions or "refresh" in actions
    return has_cancel and has_commit


def _pending_cost(items: list[dict]) -> int | None:
    """
    从弹窗花费提示里读 N（免费刷新时为 0）：中文是「是否要使用N经费进行关键词刷新？」，
    英文是 Spend N Cost to Keyword Refresh?；读不到返回 None。
    """
    parts: list[str] = []
    for item in items:
        if not _in_region(item, KEYWORD_POPUP_COST_REGION):
            continue
        digits = re.sub(r"[^0-9]", "", str(item.get("text", "")))
        if digits:
            parts.append(digits)
    digits = "".join(parts)
    return int(digits) if digits.isdigit() else None


def _commit_point(items: list[dict]) -> tuple[int, int] | None:
    """
    在弹窗底部按钮区找「刷新」（英文 Refresh）的文字中心，返回可点坐标；读不到返回 None，
    由调用方用固定落点 POPUP_REFRESH_POINT（两者都在同一颗按钮内）。
    """
    centers: list[tuple[int, int]] = []
    for item in items:
        if not _in_region(item, KEYWORD_POPUP_BUTTON_REGION):
            continue
        text = _norm(item.get("text", ""))
        if "刷新" not in text and "refresh" not in text:
            continue
        center = item.get("centerxy") or (0, 0)
        centers.append((int(center[0]), int(center[1])))
    if not centers:
        return None
    centers.sort()
    return centers[0]


def _cost(ctx: RunContext, frame_ocr: dict) -> int | None:
    """读当前持有的 Cost：把硬币右侧的数字按横向顺序拼起来；读不到返回 None。"""
    result = _frame_ocr(ctx, frame_ocr, COST_REGION) or {}
    parts: list[tuple[int, str]] = []
    for item in result.get("items") or []:
        digits = re.sub(r"[^0-9]", "", str(item.get("text", "")))
        if digits:
            parts.append((int(item["centerxy"][0]), digits))
    if not parts:
        return None
    parts.sort()
    text = "".join(digits for _, digits in parts)
    return int(text) if text.isdigit() else None


def _settings(ctx: RunContext) -> dict:
    """RunState.settings；不可用时按空字典处理。"""
    settings = ctx.run_state.settings
    return settings if isinstance(settings, dict) else {}


def _team_index(ctx: RunContext) -> int:
    """本场镜牢实际使用的队伍序号：只读 mirror.runtime.team_used；缺失时按第 1 个队伍处理。"""
    runtime = _settings(ctx).get(RUNTIME_KEY)
    used = runtime.get(TEAM_USED_KEY) if isinstance(runtime, dict) else None
    if type(used) is int and 1 <= used <= MAX_TEAMS:
        return used
    ctx.log(
        f"没有可用的本场队伍记录 {TEAM_USED_KEY}={used!r}，按第{DEFAULT_TEAM}个队伍处理",
        level="warning",
    )
    return DEFAULT_TEAM


def _keyword(ctx: RunContext) -> str:
    """读取本场镜牢使用队伍（按轮换后的实际队伍）的初始饰品类别；未配置或为「不选择流派」时返回空串。"""
    settings = _settings(ctx)
    team_index = _team_index(ctx)
    teams_page = settings.get(TEAM_PAGE_ID) or {}
    teams = teams_page.get(TEAMS_KEY) if isinstance(teams_page, dict) else None
    if not isinstance(teams, list) or not 1 <= team_index <= len(teams):
        ctx.log(f"队伍配置里没有第{team_index}个队伍，本次不按流派选择关键词", level="warning")
        return ""
    entry = teams[team_index - 1]
    keyword = str(entry.get(KEYWORD_KEY) or "").strip() if isinstance(entry, dict) else ""
    return "" if keyword.casefold() == KEYWORD_NONE else _norm(keyword)


def _committed(ctx: RunContext) -> bool:
    """本次关键词刷新是否已经点过弹窗里的 Refresh。"""
    runtime = _settings(ctx).get(RUNTIME_KEY)
    return isinstance(runtime, dict) and runtime.get(COMMITTED_KEY) is True


def _mark_committed(ctx: RunContext, value: bool) -> None:
    """记录／清除「已点过弹窗 Refresh」的标记；写不进去只记 warning，不影响本步动作。"""
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log("RunState.settings 不可写，无法记录关键词刷新提交标记", level="warning")
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        runtime = {}
    runtime[COMMITTED_KEY] = value
    settings[RUNTIME_KEY] = runtime


def _open_popup(ctx: RunContext, frame_ocr: dict) -> dict[str, str]:
    """第一段：在商店页点一次 Keyword Refresh 按钮打开弹窗，只打开、不提交（不扣 Cost）。"""
    if _skill_popup_open(ctx, frame_ocr) or _detail_open(ctx):
        ctx.log(
            "技能替换弹窗或饰品详情仍开着，刷新按钮被挡住，本次不打开 Keyword Refresh 弹窗",
            level="warning",
            screenshot=True,
        )
        return {"action": "skipped"}
    if not ctx.condition("sub_workflow.mirror_shop", **ocr_condition_args(_frame_ocr(ctx, frame_ocr))):
        ctx.log("当前不是镜牢商店页，不点击 Keyword Refresh", level="warning", screenshot=True)
        return {"action": "skipped"}
    keyword = _keyword(ctx)
    if keyword not in KEYWORD_CELLS:
        ctx.log(
            f"本次队伍没有配置可用的流派关键词（读到 {keyword!r}），不打开 Keyword Refresh 弹窗",
            level="warning",
        )
        return {"action": "no_keyword", "keyword": keyword}
    before = _cost(ctx, frame_ocr)
    if before is None:
        ctx.log("没有读到当前持有的 Cost，不做盲点刷新", level="warning", screenshot=True)
        return {"action": "skipped"}

    # 新的关键词刷新从打开弹窗开始：清掉上一次的提交标记
    _mark_committed(ctx, False)
    ctx.log(
        f"按固定坐标 {KEYWORD_REFRESH_POINT} 点击一次 Keyword Refresh 打开弹窗"
        f"（点击前 Cost={before}，本步还不扣 Cost；不读按钮文字、不用模板），"
        f"弹窗一出现就在本次调用里按本队流派选关键词 {keyword} 并提交"
    )
    ctx.action("control.click", x=KEYWORD_REFRESH_POINT[0], y=KEYWORD_REFRESH_POINT[1])
    ctx.action("observe.wait", seconds=OPEN_WAIT_SECONDS)
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    # 弹窗滑入需要时间：在本步内有界复查几次，每轮整屏 OCR 一次判断弹窗，看到就立刻返回
    for attempt in range(1, POPUP_WAIT_ATTEMPTS + 1):
        if _keyword_popup_open(_screen_items(ctx, frame_ocr)):
            ctx.log(f"Keyword Refresh 弹窗已打开（点击后第{attempt}次复查命中），立即选关键词并提交")
            return {"action": "popup_opened", "keyword": keyword}
        if attempt < POPUP_WAIT_ATTEMPTS:
            ctx.action("observe.wait", seconds=POPUP_WAIT_SECONDS)
            frame_ocr.clear()
            ctx.action("observe.capture_screen")
    ctx.log(
        "点击 Keyword Refresh 后没有出现 Shop - Keyword Refresh 弹窗，交回上层按普通 Refresh 处理",
        level="warning",
        screenshot=True,
    )
    return {"action": "open_failed", "keyword": keyword}


def _commit_popup(ctx: RunContext, frame_ocr: dict) -> dict[str, str]:
    """第二段：弹窗里按本队流派点固定坐标选关键词，再点一次弹窗底部 Refresh 提交。"""
    keyword = _keyword(ctx)
    if keyword not in KEYWORD_CELLS:
        ctx.log(
            f"弹窗打开后读到本队流派 {keyword!r} 不在关键词卡片表里，本次不选关键词也不提交",
            level="warning",
            screenshot=True,
        )
        return {"action": "no_keyword", "keyword": keyword}
    if _committed(ctx):
        ctx.log(
            "本次关键词刷新已经点过弹窗里的 Refresh，弹窗仍在：不再重复点击（避免重复扣 Cost）",
            level="warning",
            screenshot=True,
        )
        return {"action": "refresh_unconfirmed", "keyword": keyword}

    center = KEYWORD_CELLS[keyword]
    ctx.log(f"在 Keyword Refresh 弹窗里按固定坐标选择流派关键词 {keyword} @ {center}")
    ctx.action("control.click", x=center[0], y=center[1])
    ctx.action("observe.wait", seconds=SELECT_WAIT_SECONDS)
    # 动作后先刷新截图再判断：弹窗是否还在、花费提示都从新截的这一帧读，不沿用点击前的旧帧；
    # 这一帧只做一次整屏 OCR，弹窗状态、花费提示与底部提交按钮都从这份结果里取
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    items = _screen_items(ctx, frame_ocr)
    if not _keyword_popup_open(items):
        ctx.log(
            "选择流派关键词后弹窗已经不在了，本次不点击 Refresh",
            level="warning",
            screenshot=True,
        )
        return {"action": "popup_closed", "keyword": keyword}
    # 提交前读一次弹窗里的花费提示：免费关键词刷新（0）不会扣 Cost，供上层选择验收方式
    pending = _pending_cost(items)
    point = _commit_point(items) or POPUP_REFRESH_POINT

    ctx.log(
        f"点击弹窗底部「刷新」{point} 提交一次关键词刷新"
        f"（弹窗显示花费 {pending if pending is not None else '未知'}，本步只点一次）"
    )
    ctx.action("control.click", x=point[0], y=point[1])
    _mark_committed(ctx, True)
    ctx.action("observe.wait", seconds=SUBMIT_WAIT_SECONDS)
    # 提交后同样先重新截一帧，再判断弹窗是否已关闭（不在旧帧上反复空检测）
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    pending_text = "" if pending is None else str(pending)
    if _keyword_popup_open(_screen_items(ctx, frame_ocr)):
        ctx.log(
            "点击 Refresh 后弹窗仍在，本次不再重复点击，交回上层重新观察是否已重掷",
            level="warning",
            screenshot=True,
        )
        return {
            "action": "refresh_unconfirmed",
            "keyword": keyword,
            "pending_cost": pending_text,
        }
    return {"action": "refresh_clicked", "keyword": keyword, "pending_cost": pending_text}


@step
def execute(ctx: RunContext) -> dict[str, str]:
    """
    按当前画面推进一次 Keyword Refresh，每次调用最多提交一次（提交即扣一次 Cost）：
    - 弹窗已打开（上一次调用留下的）→ 直接按本队流派的固定坐标选关键词，再点一次弹窗底部「刷新」；
    - 弹窗没打开 → 复查商店页与两个挡住的弹窗后，按固定坐标点一次右上角 Keyword Refresh（不扣 Cost），
      然后在本次调用里有限次复查弹窗是否滑入（每次整屏 OCR 一次），一出现就立即选关键词并提交；
    - 没有可用流派关键词、不在商店页、Cost 读不到、弹窗始终没出现 → 零输入返回对应动作名，
      由上层决定退回普通 Refresh。
    返回动作名（action）与流派关键词；刷新是否真的生效由 sub_workflow.mirror_shop 下一轮重新读 Cost 判断，
    本步不做无限轮询、不重复提交，也不自行清空商店已处理记录。
    """
    frame_ocr = {}
    frame_ocr.clear()
    ctx.action("observe.capture_screen")
    if not _keyword_popup_open(_screen_items(ctx, frame_ocr)):
        # 弹窗还没打开：点一次 Keyword Refresh，并在本步内有界等它滑入（这一步还不扣 Cost）
        opened = _open_popup(ctx, frame_ocr)
        if opened.get("action") != "popup_opened":
            return opened
        # 弹窗刚打开：不交回上层，立即在本次调用里按本队流派选关键词并提交一次
    return _commit_popup(ctx, frame_ocr)
