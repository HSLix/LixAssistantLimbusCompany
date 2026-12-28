import re

from lalc import RunContext, step, ExecutionFailure


def _hit(ctx: RunContext, assets: list[str]) -> list[str]:
    """按同一截图统计命中素材，返回命中名称。"""
    return [asset for asset in assets if ctx.action("observe.match_asset", asset=asset)]


# 战斗结束信号：镜牢战斗后可能直接进入 Select Encounter Reward Card 奖励卡片页，
# 此时没有战果页素材可用，用标题条的独有文案（与 step.mirror_reward_card_probe 保持一致）
REWARD_CARD_TITLE_REGION = {"x": 270, "y": 100, "width": 540, "height": 70}
REWARD_CARD_TITLE_KEYWORD = "encounterrewardcard"
# 中文界面同一页的标题是「选择遭遇战奖励卡」（Run 994 call 3670 的现场帧文字中心 (534,134)）。
# _norm 会去掉中文，所以中文判据用保留原文的区域文本单独比较；关键词与 sub_workflow.mirror_reward_card
# 的 TITLE_KEYWORDS_ZH 一致，避免只有英文界面能识别、中文界面一路空转到预算耗尽。
REWARD_CARD_TITLE_KEYWORDS_ZH = ("遭遇战奖励卡",)
# 事件进入信号：战斗结束后可能直接进入事件节点（选项页／结果页标题模板，或叙述页右下角的 SKIP 按钮）。
# 素材名由 plan 统一定义、作为参数传入（event_assets／event_skip_assets），本步只保留按钮区域；
# 叙述页用普通与灰化 SKIP 两种模板匹配，与 sub_workflow.event 一致。
# 灰化 SKIP 模板是整颗按钮的裁剪（240x95），宽度与原来的按钮区域相同；区域没有横向余量时模板只有
# 唯一位置可放，按钮偏移几个像素就匹配不到（Run 540 第 40~43 轮的事件叙述页即为此），
# 因此用带余量的右下角区域，让普通／灰化两个模板都能按实际位置滑动
EVENT_SKIP_REGION = {"x": 980, "y": 560, "width": 300, "height": 160}
# 楼层通关后的 Acquire E.G.O Gift 选择页（floor E.G.O gift select）：战斗结束后可能直接落到该页，
# 每张饰品卡各有一个手形图标，漏识别时用三张卡上方的标题文字兜底
# （与 step.mirror_floor_gift_select 的识别保持一致）
FLOOR_GIFT_ASSET = "mirror/acquire_ego_gift_hand"
FLOOR_GIFT_TITLE_REGION = {"x": 350, "y": 140, "width": 700, "height": 50}
FLOOR_GIFT_TITLE_KEYWORD = "acquireegogift"
# 战斗被暂停（自动战斗被关掉）时，右上角这排按钮里的第一个会显示暂停／继续图标，战斗画面停在原地不再推进：
# 这种画面没有战果页、过渡标识或可推进素材可命中，只靠轮询会一路空转到预算耗尽。
# 该按钮与战斗中的 battle/pause（另一状态的同一按钮）、battle/setting（右侧齿轮）是同一排按钮，
# 因此只在右上角按钮区域内匹配，避免与其他页面里的同类按钮混淆；识别到就点一次让战斗继续推进。
PAUSE_BUTTON_ASSET = "battle/pause_button"
# 只搜右上角这一小块（1280x720 基准，按实际客户区缩放），覆盖暂停按钮及右侧齿轮
PAUSE_BUTTON_REGION = {"x": 1100, "y": 0, "width": 180, "height": 90}
# 同一次进入最多点几次暂停按钮：点完仍停在同一画面就不再重放点击，交给连续未知画面预算收尾
MAX_PAUSE_BUTTON_CLICKS = 3
# 点击后留一点时间让游戏恢复推进，再回到循环顶部重新截图
PAUSE_BUTTON_SETTLE_SECONDS = 0.5
# 队伍全灭后的战斗失败弹窗（左侧 Floor in Progress 进度卡 + 右侧三个 Stage 选项 + 下方 Confirm）：
# 该弹窗会一直停在画面上等玩家选择，没有任何战果素材、停战标识或加载标识可命中，只靠轮询会一路空转到预算耗尽。
# 识别特征与选项处理与 step.mirror_battle_defeat 保持一致：只选最下方的 Accept results（放弃本场战斗），
# 不点 Return to Stage Select 与 Retry Stage；点击后交回上层，由上层用新画面验收失败结算页
DEFEAT_PROMPT_REGION = {"x": 320, "y": 205, "width": 690, "height": 365}
# 同一弹窗按客户端语言显示不同文案（Run 825 call 12482 的现场帧为中文界面）：
# 英文 Floor In Progress／Accept results／Retry Stage／Confirm，
# 中文「参加战斗的全体罪人已经死亡」／「接受结果」／「重试关卡」／「确认」。
# 只认英文时中文界面永远命中不到，弹窗会一直停在画面上直到连续未知画面预算耗尽。
# 「接受结果」只出现在选项标题「接受结果并前往关卡入场界面」里，说明文字是
# 「接受罪人死亡等当前的战斗结果…」，不含该串，因此不会把说明文字当成选项。
DEFEAT_FLOOR_LABELS = ("floorinprogress", "参加战斗的全体罪人已经死亡")
DEFEAT_ACCEPT_LABELS = ("acceptresults", "接受结果")
DEFEAT_RETRY_LABELS = ("retrystage", "重试关卡")
DEFEAT_CONFIRM_LABELS = ("confirm", "确认")
# 未识别到文本时的回退坐标（1280x720 客户区，与 step.mirror_battle_defeat 一致），使用时按实际客户区缩放
DEFEAT_ACCEPT_FALLBACK = (790, 441)
DEFEAT_CONFIRM_FALLBACK = (664, 527)
# 点选选项后游戏会播放选中动画，点 Confirm 前先等它生效
DEFEAT_SELECT_SETTLE_SECONDS = 1.0
# 同一入口最多点几轮 Accept results + Confirm；点击后仍停留在弹窗就判定需要人工确认，不在弹窗上无限重放点击
MAX_DEFEAT_PROMPT_CLICKS = 3
# 本场镜牢「队伍全灭待终止」标记在 RunState.settings 中的位置（键名与 task.mirror 的同名常量一致）：
# 镜牢的队伍可以不全选，本场队伍全灭后游戏不会自动走到 Defeat 结算，而是先弹这个失败弹窗、
# 接受结果后回到寻路页继续，带着已经全灭的队伍重新进战斗。镜牢入口（terminate_on_team_wipe=True）
# 需要把「全灭」记进 RunState，交给 task.mirror 在寻路页主动终止本场探索；
# 标记在读到 Defeat 结算（step.mirror_defeat_confirm）或下一场镜牢开始时复位。
RUNTIME_KEY = "mirror.runtime"
TEAM_WIPE_KEY = "team_wipe"


def _mark_team_wipe(ctx: RunContext) -> None:
    """把本场镜牢「队伍全灭待终止」写进 RunState.settings；不改变本步的点击流程。"""
    settings = ctx.run_state.settings
    if not isinstance(settings, dict):
        ctx.log("RunState.settings 不可写，无法记录队伍全灭待终止标记", level="warning")
        return
    runtime = settings.get(RUNTIME_KEY)
    if not isinstance(runtime, dict):
        runtime = {}
    runtime[TEAM_WIPE_KEY] = True
    settings[RUNTIME_KEY] = runtime
    ctx.log(
        f"记录本场镜牢队伍全灭待终止标记 {TEAM_WIPE_KEY}=True"
        "（交 task.mirror 在寻路页终止本场探索）"
    )
# 通用等待判定统一走 step.wait_normal_transition 的 condition，本步不再复制区域与关键词：
# 命中原有三处正常加载（Connecting／Combat Tips／Now Loading）或 Could Not Load Notice 弹窗时
# 立即返回、把等待交回上层；condition 对 Server Error／网络连接不稳定／下载中画面直接抛错，
# 本步不吞掉这些 ExecutionFailure，交恢复规则处理。condition 是只读观察，
# 传入本帧已有的全屏 OCR 条目（ocr_condition_args），不额外截图或重复识别。
# 每个轮次只做一次全屏 OCR（observe.ocr 不传 region），本步所有文字判据都改为按各自区域从
# 同一份 items 中筛选，不再逐个区域重复识别；模板匹配仍按当前帧各自 match_asset。
# 全屏分框与局部识别不完全等价：若现场证据显示某个区域被漏检，可对该区域单独补做一次局部 OCR。


from lalc import normalize_match_text, ocr_condition_args


def _norm(text: str) -> str:
    """去掉空白和符号并转小写，避免 OCR 断行或断字影响文字匹配。"""
    return normalize_match_text(text)


def _join_texts(items: list[dict]) -> str:
    """按原顺序用空格拼接文字项，保留 OCR 原文，不做归一化。"""
    return " ".join(str(item.get("text", "")) for item in items if item.get("text"))


def _reward_card_here(meta: dict, ocr_items: list[dict]) -> bool:
    """
    从本帧全屏 OCR 结果中筛出奖励卡片页标题条的文字，判断是否已进入 Select Encounter Reward Card 页面。
    英文标题按归一化文本匹配，中文标题用保留原文的区域文本匹配，两种界面都能识别。
    """
    items = _items_in_region(meta, ocr_items, REWARD_CARD_TITLE_REGION)
    if REWARD_CARD_TITLE_KEYWORD in _norm(_join_texts(items)):
        return True
    raw_text = _join_texts(items)
    return any(keyword in raw_text for keyword in REWARD_CARD_TITLE_KEYWORDS_ZH)


def _event_here(ctx: RunContext, event_assets: list[str], event_skip_assets: list[str]) -> bool:
    """当前帧是否已进入事件页面：选项／结果页标题模板，或叙述页右下角的普通／灰化 SKIP 按钮模板。"""
    if any(ctx.action("observe.match_asset", asset=asset) for asset in event_assets):
        return True
    return any(
        ctx.action("observe.match_asset", asset=asset, region=EVENT_SKIP_REGION)
        for asset in event_skip_assets
    )


def _floor_gift_here(ctx: RunContext, meta: dict, ocr_items: list[dict]) -> bool:
    """当前帧是否已在楼层通关后的 Acquire E.G.O Gift 选择页：手形模板优先，本帧 OCR 的标题文字兜底。"""
    if ctx.action("observe.match_asset", asset=FLOOR_GIFT_ASSET):
        return True
    items = _items_in_region(meta, ocr_items, FLOOR_GIFT_TITLE_REGION)
    return FLOOR_GIFT_TITLE_KEYWORD in _norm(_join_texts(items))


def _scaled(meta: dict, region: dict[str, int]) -> dict[str, int]:
    """把 1280x720 基准坐标的观察区域按当前客户区缩放，避免换分辨率后区域错位。"""
    width, height = int(meta["width"]), int(meta["height"])
    return {
        "x": region["x"] * width // 1280,
        "y": region["y"] * height // 720,
        "width": max(1, region["width"] * width // 1280),
        "height": max(1, region["height"] * height // 720),
    }


def _scaled_point(meta: dict, point: tuple[int, int]) -> tuple[int, int]:
    """把 1280x720 基准坐标的点按当前客户区缩放。"""
    width, height = int(meta["width"]), int(meta["height"])
    return (point[0] * width // 1280, point[1] * height // 720)


def _fullpage_items(ctx: RunContext) -> list[dict]:
    """
    对当前已捕获帧做一次全屏 OCR（不传 region），返回全部文字项。
    本帧的通用过渡、失败弹窗、奖励卡片、楼层饰品四处文字判据都只筛选这份结果，不重复识别。
    """
    result = ctx.action("observe.ocr") or {}
    return list(result.get("items") or [])


def _items_in_region(meta: dict, ocr_items: list[dict], region: dict[str, int]) -> list[dict]:
    """
    从同一份全屏 OCR 结果中筛出中心点落在 region 内的文字项。region 为 1280x720 基准坐标，
    按当前客户区缩放后与 items 的原图 centerxy 比较；条目本身保留原图坐标，可直接用于点击。
    """
    area = _scaled(meta, region)
    left, top = area["x"], area["y"]
    right, bottom = left + area["width"], top + area["height"]
    picked: list[dict] = []
    for item in ocr_items:
        center = item.get("centerxy")
        if not center:
            continue
        x, y = int(center[0]), int(center[1])
        if left <= x < right and top <= y < bottom:
            picked.append(item)
    return picked


def _defeat_prompt(meta: dict, ocr_items: list[dict]) -> list[dict] | None:
    """
    从本帧全屏 OCR 结果中筛出战斗失败弹窗区域的条目；命中「失败弹窗标题与
    接受结果／重试关卡选项同时出现」时返回该区域条目，否则返回 None。中英文文案都识别，不点任何按钮。
    """
    items = _items_in_region(meta, ocr_items, DEFEAT_PROMPT_REGION)
    text = _norm(_join_texts(items))
    floor_here = any(label in text for label in DEFEAT_FLOOR_LABELS)
    option_here = any(label in text for label in DEFEAT_ACCEPT_LABELS + DEFEAT_RETRY_LABELS)
    if floor_here and option_here:
        return items
    return None


def _defeat_accept_center(ctx: RunContext, items: list[dict]) -> tuple[int, int] | None:
    """
    找出标题行含 Accept results／接受结果 的选项中心。描述文字里没有这两个串，因此不会把说明文字当成选项；
    多命中时记 warning 并取最下方一处，不自动认定点击对象。
    """
    centers: list[tuple[int, int]] = []
    for item in items:
        text = _norm(str(item.get("text", "")))
        if not any(label in text for label in DEFEAT_ACCEPT_LABELS):
            continue
        center = item.get("centerxy")
        if center:
            centers.append((int(center[0]), int(center[1])))
    if not centers:
        return None
    if len(centers) > 1:
        ctx.log(f"Accept results 选项命中 {len(centers)} 处，按最下方一处点击", level="warning")
    return max(centers, key=lambda point: point[1])


def _defeat_confirm_center(items: list[dict]) -> tuple[int, int] | None:
    """找出文字正好是 Confirm／确认 的按钮中心，识别不到时返回 None。"""
    for item in items:
        if _norm(str(item.get("text", ""))) not in DEFEAT_CONFIRM_LABELS:
            continue
        center = item.get("centerxy")
        if center:
            return (int(center[0]), int(center[1]))
    return None


def _resolve_defeat_prompt(ctx: RunContext, meta: dict, items: list[dict]) -> None:
    """
    队伍全灭的战斗失败弹窗：按当前帧选最下方的 Accept results（放弃本场战斗），
    等选中动画生效后在新画面上点 Confirm。只做一组固定动作，是否已离开由上层用新画面验收。
    """
    target = _defeat_accept_center(ctx, items)
    if target is None:
        fallback = _scaled_point(meta, DEFEAT_ACCEPT_FALLBACK)
        ctx.log(
            f"未识别到 Accept results 文本，点击右侧最下面选项的回退坐标 {fallback}",
            level="warning",
            screenshot=True,
        )
        ctx.action("control.click", x=fallback[0], y=fallback[1])
    else:
        ctx.log(f"点击战斗失败弹窗右侧最下方的 Accept results 选项 @ {target}")
        ctx.action("control.click", centerxy=target)
    ctx.action("observe.wait", seconds=DEFEAT_SELECT_SETTLE_SECONDS)

    # 新画面重新截图并做一次全屏 OCR，后续判断同样只筛选这一份结果
    fresh_meta = ctx.action("observe.capture_screen")
    fresh_items = _defeat_prompt(fresh_meta, _fullpage_items(ctx))
    if fresh_items is None:
        ctx.log("选择 Accept results 后战斗失败弹窗已消失，交回上层验收新画面")
        return
    confirm = _defeat_confirm_center(fresh_items)
    if confirm is not None:
        ctx.log(f"点击战斗失败弹窗的 Confirm @ {confirm}")
        ctx.action("control.click", centerxy=confirm)
    else:
        fallback = _scaled_point(fresh_meta, DEFEAT_CONFIRM_FALLBACK)
        ctx.log(f"未识别到 Confirm 文本，点击回退坐标 {fallback}", level="warning", screenshot=True)
        ctx.action("control.click", x=fallback[0], y=fallback[1])


def _pause_button_center(ctx: RunContext, meta: dict) -> tuple[int, int] | None:
    """
    在右上角按钮区域内匹配暂停／继续按钮；命中多处时记 warning 并取匹配分数最高的一处。
    不刷新截图，也不点击。
    """
    hits = ctx.action(
        "observe.match_asset",
        asset=PAUSE_BUTTON_ASSET,
        region=_scaled(meta, PAUSE_BUTTON_REGION),
    ) or []
    centers = [
        (int(hit["centerxy"][0]), int(hit["centerxy"][1]))
        for hit in hits
        if hit.get("centerxy")
    ]
    if not centers:
        return None
    if len(centers) > 1:
        ctx.log(
            f"右上角暂停按钮命中 {len(centers)} 处，按匹配分数最高的一处点击",
            level="warning",
        )
    return centers[0]


# 本步确实需要很长的轮次预算：战斗动画、技能与 EGO 播放期间画面可能长时间没有可用标识，
# 连续 60 轮未知画面是动画等待而不是业务轮询；总等待预算 999 轮覆盖长战斗的动画播放，
# 且不会被持续战斗信号重置。这两个上限按现场证据保留，不压缩为短轮询。
# 轮次之间只保留 0.1 秒最小间隔：每轮检测本身耗时已足够，原因见循环末尾。
# 连续未知画面的等待上限：连续 60 轮没有可用标识就判定等待失败
MAX_RETRIES = 60
# 总轮询预算不会被持续战斗信号重置；999 轮由开发者指定。
MAX_TOTAL_WAITS = 999


@step
def execute(
    ctx: RunContext,
    *,
    continue_battle_assets: list[str],
    battleing_signal_assets: list[str],
    result_assets: list[str],
    path_assets: list[str] | None = None,
    event_assets: list[str] | None = None,
    event_skip_assets: list[str] | None = None,
    terminate_on_team_wipe: bool = False,
) -> dict[str, str]:
    """战斗页面中，负责等待战斗部分动画播放完毕，由于 EGO 播放期间可能会有相当长时间没有可用标识物，需要一定的冗余空循环以及及时退出的标识。

    result_assets 之外的退出标识：path_assets 传入镜牢寻路页特征（如 mirror/train_head），
    战斗结束后直接回到寻路页时也能正常返回，不把这类正常落点拖到轮询耗尽后抛异常。
    另外，Select Encounter Reward Card 奖励卡片页（标题条 OCR）也视为战斗结束信号：
    镜牢战斗后可能直接进入该页，没有任何战果素材或停战标识可命中。
    事件节点的进入信号（event 选项／结果页模板，或叙述页右下角的 SKIP 按钮模板，含灰化 SKIP）
    同样视为脱离战斗，遇到时直接返回，由上层 event 子流程接管。
    楼层通关后的 Acquire E.G.O Gift 选择页（手形图标模板，或卡片上方的标题文字）同样是脱离战斗的标识：
    战斗结束后可能直接落到该页，没有任何战果素材或停战标识可命中。
    战斗被暂停（自动战斗被关掉）时，右上角会出现暂停／继续按钮，战斗画面停在原地不再推进：
    这种情况没有任何战果页、过渡或可推进素材可命中，在右上角区域内匹配到该按钮就点一次让战斗继续，
    同一次进入最多点 MAX_PAUSE_BUTTON_CLICKS 次，之后不再重放点击，交给连续未知画面预算收尾。
    队伍全灭后的战斗失败弹窗（Floor In Progress／「参加战斗的全体罪人已经死亡」与 Stage 选项同时出现，
    中英文界面都识别）会一直停在画面上等玩家选择，
    同样没有任何战果素材或过渡标识可命中：按既有失败处理选最下方的 Accept results 放弃本场战斗并点 Confirm，
    然后交回上层用新画面验收失败结算页，不在这里等整条失败结算链结束。
    terminate_on_team_wipe=True（镜牢入口传入）时，识别到这个全灭弹窗会先把
    RunState.settings["mirror.runtime"]["team_wipe"] 记成 True，弹窗本身的点击流程不变：
    镜牢的队伍可以不全选，全灭后游戏不会自己走到 Defeat 结算，需要由 task.mirror
    在随后的寻路页主动终止本场探索；其它入口（经验本／线本）保持默认 False，行为不变。
    通用等待优先级最高：这里直接调用 step.wait_normal_transition 的 condition（把本帧已有的
    OCR 条目经 ocr_condition_args 传入，不重复识别），命中正常加载或 Could Not Load Notice
    就立即返回，由上层统一等待，不把加载／Notice 当成未知画面耗尽预算；condition 对
    Server Error、网络连接不稳定与下载中画面直接抛错，本步不吞掉，交恢复规则处理。
    每轮只做一次全屏 OCR：通用过渡、失败弹窗、奖励卡片、楼层饰品四处文字判据都按各自区域
    从同一份 items 中筛选，不逐个区域重复识别；模板匹配（战斗／战果／继续／寻路／暂停／事件）
    仍按当前帧各自 match_asset。全屏分框与局部识别不完全等价，漏检时可对该区域补做局部 OCR。
    连续 60 轮没有可用标识时抛失败，总轮询预算 999 轮不随持续战斗信号重置。
    退出时返回 {"reason", "detail"}：transition（通用等待：正常加载或 Could Not Load Notice）、
    result（战果页）、continue（可推进战斗页）、
    path（镜牢寻路页）、reward_card（奖励卡片页）、floor_gift（楼层饰品页）、event（事件进入信号）；
    子流程据此决定退出还是继续推进，不再由子流程自己复制这些判据。
    """
    wait_circle = 0
    continue_battle = False
    defeat_clicks = 0
    pause_clicks = 0
    pause_give_up = False
    event_assets = event_assets or []
    event_skip_assets = event_skip_assets or []
    for _ in range(MAX_TOTAL_WAITS):
        meta = ctx.action("observe.capture_screen")
        # 每轮只做一次全屏 OCR，本帧所有文字判据都只筛选这一份 items
        ocr_items = _fullpage_items(ctx)
        wait_circle += 1

        # 通用等待与错误弹窗判定统一交给 step.wait_normal_transition 的 condition，不再本地复制判据：
        # 命中正常加载或 Could Not Load Notice 就交回上层等待，Server Error／网络不稳定／下载中
        # 由 condition 直接抛错交恢复规则；本帧 OCR 条目直接传入，不额外截图或重复识别。
        transition = ctx.condition(
            "step.wait_normal_transition",
            width=int(meta["width"]),
            height=int(meta["height"]),
            **ocr_condition_args({"items": ocr_items}),
        )
        if transition:
            # 通用等待标识优先于战斗落点：加载／Notice 等待交回上层，不在这里继续空轮询
            ctx.log(f"第{wait_circle}轮等待后出现通用等待标识：{transition}，战斗已结束并交回上层等待")
            return {"reason": "transition", "detail": transition}
        if len(battleing_signal := _hit(ctx, battleing_signal_assets)) > 1: # 这里面大于一是为了避免误识别 pause
            if not continue_battle:
                ctx.log(f"发现持续战斗信号：{battleing_signal}，等待战斗结束")
                continue_battle = True
            else:
                ctx.log(f"发现持续战斗信号：{battleing_signal}，继续等待战斗结束", level="debug")
            wait_circle = 0
        elif result := _hit(ctx, result_assets):
            ctx.log(f"第{wait_circle}轮战斗后出现脱离战斗标识：{result}")
            return {"reason": "result", "detail": ",".join(result)}
        elif continue_battle_signal := _hit(ctx, continue_battle_assets):
            ctx.log(f"发现继续战斗信号：{continue_battle_signal}，终止轮询等待，继续下一轮战斗")
            return {"reason": "continue", "detail": ",".join(continue_battle_signal)}
        elif path_signal := _hit(ctx, path_assets or []):
            # 镜牢战斗结束后可能不经过战果页直接回到寻路页，这里把它作为脱离战斗的标识
            ctx.log(f"第{wait_circle}轮等待后出现镜牢寻路标识：{path_signal}，战斗已结束并回到寻路页")
            return {"reason": "path", "detail": ",".join(path_signal)}
        elif (pause_center := _pause_button_center(ctx, meta)) is not None:
            # 右上角出现暂停／继续按钮说明战斗已经停下（自动战斗被关掉），点它让战斗继续推进
            if pause_clicks >= MAX_PAUSE_BUTTON_CLICKS:
                if not pause_give_up:
                    pause_give_up = True
                    ctx.log(
                        f"右上角暂停按钮已点击 {MAX_PAUSE_BUTTON_CLICKS} 次仍停留在同一画面，"
                        "停止重复点击，交给连续未知画面预算收尾",
                        level="warning",
                        screenshot=True,
                    )
            else:
                pause_clicks += 1
                ctx.log(
                    f"第{wait_circle}轮识别到右上角暂停按钮 @ {pause_center}，点击让战斗继续"
                    f"（第{pause_clicks}次）",
                    screenshot=True,
                )
                ctx.action("control.click", centerxy=pause_center)
                ctx.action("observe.wait", seconds=PAUSE_BUTTON_SETTLE_SECONDS)
                wait_circle = 0
                continue_battle = False
                continue
        elif (defeat_items := _defeat_prompt(meta, ocr_items)) is not None:
            # 队伍全灭后的战斗失败弹窗会一直停在画面上，不处理就会在未知画面里一路空转到预算耗尽
            if terminate_on_team_wipe:
                # 镜牢入口：先记标记，弹窗仍按既定方式接受结果；本场探索由 task.mirror 在寻路页终止
                _mark_team_wipe(ctx)
            if defeat_clicks >= MAX_DEFEAT_PROMPT_CLICKS:
                ctx.log(
                    f"连续点击战斗失败弹窗 {defeat_clicks} 次后仍停留在该弹窗，请人工确认游戏状态",
                    level="error",
                    screenshot=True,
                )
                raise ExecutionFailure("battle_defeat_prompt_stuck", "战斗失败弹窗点击后仍停留")
            defeat_clicks += 1
            ctx.log(
                f"第{wait_circle}轮识别到队伍全灭的战斗失败弹窗，选择最下方的 Accept results 放弃本场战斗"
                f"（第{defeat_clicks}次）"
            )
            _resolve_defeat_prompt(ctx, meta, defeat_items)
            wait_circle = 0
            continue_battle = False
            continue
        elif _reward_card_here(meta, ocr_items):
            # 镜牢战斗结束后可能直接进入 Select Encounter Reward Card 奖励卡片页，作为脱离战斗的标识
            ctx.log(f"第{wait_circle}轮等待后出现 Select Encounter Reward Card 奖励卡片页，战斗已结束")
            return {"reason": "reward_card", "detail": "encounter reward card"}
        elif _floor_gift_here(ctx, meta, ocr_items):
            # 战斗结束后可能直接进入楼层通关的 Acquire E.G.O Gift 选择页，作为脱离战斗的标识
            ctx.log(f"第{wait_circle}轮等待后出现楼层 E.G.O Gift 选择页，战斗已结束")
            return {"reason": "floor_gift", "detail": "acquire ego gift"}
        elif _event_here(ctx, event_assets, event_skip_assets):
            # 战斗结束后可能直接进入事件节点，作为脱离战斗的标识，交回上层 event 子流程处理
            ctx.log(f"第{wait_circle}轮等待后出现事件进入信号，战斗已结束并进入事件")
            return {"reason": "event", "detail": "event entry"}
        else:
            ctx.log(f"没有检测到可用标识，还有{MAX_RETRIES - wait_circle}次等待机会，继续等待战斗结束")
            continue_battle = False

        if wait_circle >= MAX_RETRIES:
            raise ExecutionFailure("battle_unknown_wait_exhausted", "连续未知画面的等待预算耗尽")
        # 轮次之间只保留 0.1 秒的极短间隔：本步每轮都要 capture_screen、一次全屏 OCR（四处文字判据
        # 共用同一份 items）和多组 match_asset，单轮检测本身耗时已经比较久，天然起到轮询节流作用；
        # 这里只补一个最小间隔让画面推进，
        # 不再使用 0.5 秒这类较长固定等待，避免把长战斗的空转时间成倍拉长。
        # 整体节奏仍由轮次预算（MAX_RETRIES／MAX_TOTAL_WAITS）约束。
        ctx.action("observe.wait", seconds=0.1)

    ctx.log("战斗总等待预算 999 轮耗尽", level="error", screenshot=True)
    raise ExecutionFailure("battle_total_wait_exhausted", "战斗总等待预算耗尽")
