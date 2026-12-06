"""队伍准备页：按队伍配置的罪人顺序选出战罪人，需要时先点 Clear Selection 清空顺序。

默认补位是队伍配置页「罪人编队」里每队一份的开关（默认关闭）：打开时人数不足 12 人
按固定 SINNERS 顺序补到 12 人；关闭时只点配置的人；队伍一个人都没配时兜底补满并记 warning。
目标人数固定 12 人，与右下角可选上限无关。
"""
import re

from lalc import RunContext, normalize_match_text, step

SELECTED_ASSET = "prepare_team/selected"
BACKUP_ASSET = "prepare_team/backup"
# Clear Selection 有亮色可点与灰色不可点两种外观，素材库都收录：既是清空按钮，
# 也是对局内队伍准备页的唯一页面判据（不再要求右侧三个页签模板，也不用 OCR 文案兜底）
CLEAR_ASSET = "prepare_team/clear_selection"
# 清空按钮的 OCR 兜底区域：中文界面文案是「重置选择」（Run 722 现场文字中心 (1165,479)），
# 英文界面文案是 Clear Selection（Run 865 现场文字中心 (1158,479)）；模板没命中时按文案找；
# 区域只包这颗按钮，避开上方「参战人数」与下方「开始战斗」
CLEAR_REGION = {"x": 1100, "y": 452, "width": 180, "height": 48}
# 文案比对前先经 normalize_match_text（去空白与符号、转小写），英文的空格不影响命中
CLEAR_TEXTS = ("clearselection", "重置选择")
# 点清空按钮后的确认弹窗：只在中部区域找整串确认按钮，不再用单字「是」这类子串，
# 避免误命中页面其他文字；区域避开右侧控制栏与上下 HUD
# Run 865 英文界面弹窗标题 Reset Deployment Order?，按钮 Cancel／Confirm（Confirm 中心 (785,497)）
CONFIRM_REGION = {"x": 200, "y": 150, "width": 860, "height": 420}
CONFIRM_TEXTS = ("confirm", "确认", "确定")
# 队伍配置页（sinners.team_presets）保存的 PAGE_ID
TEAM_PRESET_PAGE_ID = "sinners.team_presets"

MAX_TEAMS = 40
TEAM_SIZE = 12
COLUMNS = 6
# 罪人顺序与游戏配队页面中间的十二个人像框一致（左到右、上到下），也是队伍配置页的保存顺序
SINNERS = (
    "yi_sang",
    "faust",
    "don_quixote",
    "ryoshu",
    "meursault",
    "hong_lu",
    "heathcliff",
    "ishmael",
    "rodion",
    "sinclair",
    "outis",
    "gregor",
)
# 人像框中心横坐标与点击纵坐标：纵坐标取中间偏下，避开顶部会打开罪人详情的区域
COLUMN_X = (293, 426, 559, 691, 824, 957)
ROW_Y = (270, 470)
# 右下角 Participants Total 的上限数字区域（0/12 中的 12）：已选用模板命中数统计，上限只在这里找一个 1~12 的数
CAPACITY_REGION = {"x": 1180, "y": 490, "width": 50, "height": 60}
CAPACITY_PATTERN = re.compile(r"\d+")
CAPACITY_DEFAULT = TEAM_SIZE
# 点击 Clear Selection／「重置选择」后轮询等确认弹窗：每次等 0.5 秒、最多 4 次（约 2 秒），
# 每轮都重新截图再找确认按钮；确认后再等 2 秒让清空落地
CLEAR_POLL_INTERVAL = 0.5
CLEAR_POLL_ATTEMPTS = 4
ENTER_WAIT = 2.0


def _configured_team(ctx: RunContext, team_index: int) -> tuple[list[str], bool]:
    """从队伍配置页的保存结果里取出第 team_index 个队伍（1 起）的 (罪人顺序, 默认补位开关)。

    默认补位是每队一份的布尔值：缺失、非布尔值或旧配置（每队只有罪人列表）都按关闭处理。
    """
    page = (ctx.run_state.settings or {}).get(TEAM_PRESET_PAGE_ID) or {}
    teams = page.get("teams")
    if not isinstance(teams, list) or not 1 <= team_index <= len(teams):
        ctx.log(f"队伍配置里没有第{team_index}个队伍，按空队伍处理（默认补位关闭）", level="warning")
        return [], False
    entry = teams[team_index - 1]
    fill_default = False
    if isinstance(entry, dict):
        raw_fill = entry.get("fill_default")
        fill_default = raw_fill if isinstance(raw_fill, bool) else False
        entry = entry.get("sinners")
    if not isinstance(entry, list):
        return [], fill_default
    return [str(value).strip() for value in entry], fill_default


def _clear_point(ctx: RunContext) -> tuple[int, int] | None:
    """
    对当前帧右下角做一次局部 OCR，返回 Clear Selection／「重置选择」按钮中心；没命中返回 None。
    文字归一化后按文案包含匹配：英文 Clear Selection 去掉空格后比对，中文「重置选择」直接命中。
    不截图。
    """
    result = ctx.action("observe.ocr", region=CLEAR_REGION) or {}
    for item in result.get("items") or []:
        text = normalize_match_text(str(item.get("text", "")))
        if not text or not any(word in text for word in CLEAR_TEXTS):
            continue
        center = item.get("centerxy") or ()
        if len(center) >= 2:
            return int(center[0]), int(center[1])
    return None


def _confirm_point(ctx: RunContext) -> tuple[int, int] | None:
    """
    在当前帧的弹窗区域内 OCR 找确认按钮：文字归一化后整串等于或以 Confirm／确认／确定 开头才算命中，
    返回其中心；没命中返回 None。英文界面按钮是 Confirm，中文是「确认／确定」，Cancel 不会命中。
    不截图，调用方负责先刷新帧。
    """
    words = tuple(normalize_match_text(word) for word in CONFIRM_TEXTS)
    result = ctx.action("observe.ocr", region=CONFIRM_REGION) or {}
    for item in result.get("items") or []:
        text = normalize_match_text(str(item.get("text", "")))
        if not text or not any(text == word or text.startswith(word) for word in words):
            continue
        center = item.get("centerxy") or ()
        if len(center) >= 2:
            return int(center[0]), int(center[1])
    return None


def _await_confirm(ctx: RunContext) -> tuple[int, int] | None:
    """
    点击清空后轮询确认弹窗：每轮先等 CLEAR_POLL_INTERVAL 秒，再重新截图后找确认按钮，
    命中就保存当前帧并返回按钮中心；用完 CLEAR_POLL_ATTEMPTS 次仍没读到，保存最后一帧并返回 None。
    只观察，不点击；是否确认由调用方决定。
    """
    for attempt in range(1, CLEAR_POLL_ATTEMPTS + 1):
        ctx.action("observe.wait", seconds=CLEAR_POLL_INTERVAL)
        ctx.action("observe.capture_screen", save=False)
        point = _confirm_point(ctx)
        if point is None:
            continue
        # 保存证据后帧会刷新，在同一帧上重新取一次按钮中心，不沿用旧帧坐标
        ctx.action("observe.capture_screen")
        confirm = _confirm_point(ctx) or point
        ctx.log(f"第{attempt}次轮询读到确认按钮 {confirm}（累计等待约 {attempt * CLEAR_POLL_INTERVAL:.1f} 秒）")
        return confirm
    ctx.action("observe.capture_screen")
    return None


def _count(ctx: RunContext) -> int:
    """用 SELECTED 与 BACKUP 两个标识的命中数统计当前已选人数。"""
    selected = ctx.action("observe.match_asset", asset=SELECTED_ASSET) or []
    backup = ctx.action("observe.match_asset", asset=BACKUP_ASSET) or []
    return len(selected) + len(backup)


def _capacity(ctx: RunContext) -> int:
    """
    只从右下角上限数字区域（1180,490）-（1230,550）里找一个 1~12 的数字作为可选人数；
    识别不到合法的 1~12 数字时记 warning，按默认 12 人处理。
    """
    result = ctx.action("observe.ocr", region=CAPACITY_REGION) or {}
    items = sorted(
        result.get("items") or [],
        key=lambda item: (
            int((item.get("box") or {}).get("y", 0)),
            int((item.get("box") or {}).get("x", 0)),
        ),
    )
    text = "".join(str(item.get("text", "")) for item in items)
    for match in CAPACITY_PATTERN.finditer(text):
        value = int(match.group(0))
        if 1 <= value <= TEAM_SIZE:
            ctx.log(f"右下角识别到可选人数上限 {value} 人（区域文字 {text!r}）")
            return value
    ctx.log(
        f"右下角未识别到 1~{TEAM_SIZE} 的可选人数上限（区域文字 {text!r}），按默认 {CAPACITY_DEFAULT} 人处理",
        level="warning",
        screenshot=True,
    )
    return CAPACITY_DEFAULT


def _clear(ctx: RunContext) -> None:
    """
    只做一次清空尝试：找不到 Clear Selection／「重置选择」或已选 0 人时零输入返回；
    否则点一次按钮，然后轮询确认弹窗（每轮重新截图再找确认按钮）：
    读到确认按钮（英文 Confirm、中文「确认／确定」）就点它；读不到才按一次 Enter 兜底，
    并记 warning 说明这只是兜底输入。
    确认后再等 2 秒重新截图统计已选人数，只记录观察到的结果，不宣称清空成功，
    清空是否生效最终由上层重新截图判断。
    已选 0 人时按钮是灰色不可点，点击和按 Enter 都不会有响应，直接视为无需清空。
    """
    matches = ctx.action("observe.match_asset", asset=CLEAR_ASSET) or []
    text_point = None if matches else _clear_point(ctx)
    if not matches and text_point is None:
        ctx.log(
            "队伍准备页找不到 Clear Selection／「重置选择」按钮，跳过清空，交回上层",
            level="warning",
            screenshot=True,
        )
        return

    # 按钮存在但已选 0 人时它是灰色不可点的，不点击也不按 Enter，避免误触发其他操作
    if _count(ctx) == 0:
        ctx.log("当前已选 0 人，清空按钮为灰色不可点，跳过清空")
        return

    if matches:
        if len(matches) > 1:
            ctx.log(f"Clear Selection 命中{len(matches)}个，存在歧义，按第一个点击", level="warning")
        ctx.action("control.click", centerxy=matches[0]["centerxy"])
        ctx.log("点击 Clear Selection，随后轮询确认弹窗")
    else:
        ctx.action("control.click", centerxy=text_point)
        ctx.log(
            f"清空按钮模板没命中，按 OCR 文案点到 Clear Selection／「重置选择」{text_point}，随后轮询确认弹窗"
        )

    confirm = _await_confirm(ctx)
    if confirm:
        ctx.action("control.click", centerxy=confirm)
        ctx.log(f"点击确认弹窗里的按钮 {confirm} 确认清空")
    else:
        ctx.log(
            f"轮询约 {CLEAR_POLL_ATTEMPTS * CLEAR_POLL_INTERVAL:.1f} 秒仍没读到确认按钮"
            "（Confirm／确认／确定），按一次 Enter 兜底；这是兜底输入，不代表已经确认",
            level="warning",
        )
        ctx.action("control.key_press", key="enter")
    ctx.action("observe.wait", seconds=ENTER_WAIT)
    ctx.action("observe.capture_screen")
    after = _count(ctx)
    if after == 0:
        ctx.log("清空后重新截图统计已选 0 人，清空疑似生效；最终结果由上层重新截图判断")
    else:
        ctx.log(
            f"清空后重新截图仍统计到 {after} 人已选，清空可能未生效，交回上层判断",
            level="warning",
            screenshot=True,
        )


def _target_order(ctx: RunContext, configured: list[str], fill_default: bool) -> tuple[list[str], int, str]:
    """按配置顺序得到待点击的罪人顺序，返回 (顺序, 补位人数, 补位状态)。

    补位由队伍配置页「罪人编队」页签里每队一份的开关控制（默认关闭），目标人数固定 12 人，
    与右下角可选上限无关（只决定点击，不承诺最终能点上多少人）：
    - 显式选择已经够 12 人：不补位，状态 full；
    - 开关打开：按 SINNERS 固定顺序把未选罪人补到队尾，最多补到 12 人，状态 enabled；
    - 开关关闭且至少选了一个人：不补位，状态 disabled，点击人数就是配置人数；
    - 开关关闭但一个人都没选：兜底补满 12 人并记 warning，状态 empty
      （否则准备页没有可点的罪人，流程无法推进）。
    """
    order: list[str] = []
    for value in configured:
        sinner = str(value).strip()
        if sinner not in SINNERS:
            ctx.log(f"队伍配置里的 {sinner} 不是已知罪人，已忽略", level="warning")
            continue
        if sinner not in order:
            order.append(sinner)
    if len(order) > TEAM_SIZE:
        ctx.log(f"配置了 {len(order)} 人，超过队伍上限 {TEAM_SIZE} 人，只选前 {TEAM_SIZE} 人", level="warning")
        order = order[:TEAM_SIZE]
    if len(order) >= TEAM_SIZE:
        return order, 0, "full"
    if not order:
        ctx.log(
            f"队伍没有配置任何罪人，且默认补位关闭：按兜底补满 {TEAM_SIZE} 人，"
            "请在队伍配置页的「罪人编队」里选择罪人并保存",
            level="warning",
        )
        state = "empty"
    elif fill_default:
        ctx.log(f"配置只选出 {len(order)} 人，没到 {TEAM_SIZE} 人，开始默认补位")
        state = "enabled"
    else:
        ctx.log(f"配置选出 {len(order)} 人，默认补位关闭，本次不补位")
        return order, 0, "disabled"
    filled = 0
    for sinner in SINNERS:
        if len(order) >= TEAM_SIZE:
            break
        if sinner not in order:
            order.append(sinner)
            filled += 1
    ctx.log(f"默认补位 {filled} 人（{state}），本次选择顺序：{','.join(order)}")
    return order, filled, state


def _point(sinner: str) -> tuple[int, int]:
    """返回罪人人像框的点击坐标：第一行 6 人，第二行 6 人，按罪人固定顺序排列。"""
    index = SINNERS.index(sinner)
    return COLUMN_X[index % COLUMNS], ROW_Y[index // COLUMNS]


@step
def execute(
    ctx: RunContext,
    *,
    team_index: int = 1,
    team: list[str] | None = None,
    fill_default: bool | None = None,
    first_clear_selection: bool = True,
) -> None:
    """
    在队伍准备页把出战罪人调整成队伍配置的样子（只选人，不点 To Battle）。
    队伍顺序默认读队伍配置页里第 team_index 个队伍，也可用 team 直接指定。

    默认补位读队伍配置页「罪人编队」页签里该队的开关（每队一份，默认关闭）：
    开关打开时人数不足 12 人按 SINNERS 固定顺序补到 12 人；关闭时只点配置的人。
    fill_default 传 True/False 可覆盖页面配置；用 team 直接指定顺序且没传它时按关闭处理。
    例外：开关关闭但队伍一个人都没配时仍兜底补满 12 人，并记 warning（否则无兵可点）。
    目标人数固定 12 人，与右下角可选上限无关；可选上限小于点击人数时多点的罪人不会生效，
    由上层下一轮重新截图判断实际人数。

    first_clear_selection=True：先做一次 Clear Selection 清空尝试（已选 0 人时按钮灰色不可点，直接跳过），
    再按配置顺序依次点击罪人。
    first_clear_selection=False：调用方表示本场镜牢已经按配置选过出战顺序（runtime 已记录）；
    已选人数正好等于可选上限时直接交回，不重复清空与重选；
    人数少于上限（镜牢里可能有人阵亡、队伍被改动）时无法确认顺序，记 warning 后清空重选。
    跳过条件是“已选 == 可选”而不是写死的 12 人，实际人数随可选上限变化。
    已选人数用 SELECTED 与 BACKUP 两个模板的命中数统计，只用于入口判断；
    可选上限只从右下角上限数字区域找一个 1~12 的数字，识别不到时默认 12 人。
    点击罪人是一组固定动作：每个罪人只点一次，点完不观察、不补点，
    也不在这里核对最终人数，是否选好由上层下一轮重新截图分派。
    """
    if type(team_index) is not int or not 1 <= team_index <= MAX_TEAMS:
        raise ValueError(f"team_index 必须是 1~{MAX_TEAMS} 的整数")

    if team is None:
        configured, stored_fill = _configured_team(ctx, team_index)
    else:
        configured = [str(value).strip() for value in team]
        stored_fill = False
    fill = stored_fill if fill_default is None else bool(fill_default)

    ctx.action("observe.capture_screen")
    if not ctx.condition("step.confirm_team_battle"):
        ctx.log("当前不是队伍准备页面，本 Step 不点击，交回上层", level="warning")
        return

    # 队伍列表中点击新队伍后，中间阵容会重新加载：固定等 1 秒后重新截图取人数
    ctx.action("observe.wait", seconds=1.0)
    ctx.action("observe.capture_screen")
    if not ctx.condition("step.confirm_team_battle"):
        ctx.log("等待后已不在战斗准备页，本轮不选人", level="warning")
        return

    capacity = _capacity(ctx)
    before = _count(ctx)
    ctx.log(
        f"第{team_index}个队伍的配置顺序：{configured}；默认补位{'开启' if fill else '关闭'}；"
        f"可选上限 {capacity} 人，当前已选 {before} 人"
    )

    if not first_clear_selection and before == capacity:
        ctx.log(
            f"本场镜牢已记录选过出战顺序，且已选 {before} 人正好等于可选上限 {capacity} 人，本次不清空、不重选"
        )
        return

    if not first_clear_selection:
        ctx.log(
            f"已选 {before} 人与可选上限 {capacity} 人不同（镜牢里可能有人阵亡或队伍被改动），"
            "无法确认顺序，改为清空后按配置重选",
            level="warning",
        )

    _clear(ctx)

    order, filled, fill_state = _target_order(ctx, configured, fill)
    if not order:
        ctx.log("没有可点击的罪人，队伍无法配置，交回上层", level="warning", screenshot=True)
        return

    # 逐个点出按配置顺序的罪人：这是一组固定动作，每个罪人只点一次，点完不观察、不补点，
    # 是否生效由上层下一轮重新截图分派
    for position, sinner in enumerate(order, start=1):
        x, y = _point(sinner)
        ctx.action("control.click", x=x, y=y)
        ctx.log(f"点击第{position}个罪人 {sinner} ({x}, {y})")
    fill_text = {
        "enabled": "开启",
        "disabled": "关闭",
        "empty": "关闭，但空队伍兜底补满",
        "full": "未启用（已满 12 人）",
    }[fill_state]
    ctx.log(
        f"已按配置顺序点击 {len(order)} 个罪人（配置 {len(order) - filled} 人、补位 {filled} 人；"
        f"默认补位{fill_text}，可选上限 {capacity} 人）：{','.join(order)}"
    )
