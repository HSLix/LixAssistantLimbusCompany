"""镜牢入口编排：识别 Drive／入口页／中央弹窗，每轮只调一次动作 Step，落点重新观察。"""
import re

from lalc import ExecutionFailure, RunContext, sub_workflow, ocr_condition_args

TEAM_ASSET = "mirror/team_select"
# 中文界面的队伍准备页标识：右下角「星芒奖励」（英文模板 mirror/team_select 是 Starlight Bonus），
# 中文界面不再命中英文模板，用这块区域的文字兜底（现场中心 (1182,538)）
TEAM_BONUS_REGION = {"x": 1080, "y": 500, "width": 200, "height": 62}
TEAM_BONUS_KEYWORD = "星芒奖励"
PATH_ASSET = "mirror/train_head"
STAR_ASSET = "mirror/star"
GIFT_ASSET = "mirror/gift_select"
# 楼层通关后的 Acquire E.G.O Gift 页面：三张带 Mounting Trials 的饰品卡 + Refuse Gift／Select 0/1，
# 背景的寻路页被压暗。Run 660 现场 660/16~660/18：从主界面经 Drive → 入口 → Dungeon Progress
# 回到一场暂停在楼层饰品选择的镜牢时，本子流程原来没有这个页面，连续四轮 unknown 撞分支上限。
# 判据与 task.mirror 的 floor_gift 分支一致：手形图标模板优先，卡片上方的 Acquire E.G.O Gift 标题兜底；
# 识别到就交回 task.mirror，由它的 floor_gift 分支调 step.mirror_floor_gift_select 选一件饰品。
FLOOR_GIFT_ASSET = "mirror/acquire_ego_gift_hand"
FLOOR_GIFT_TITLE_REGION = {"x": 350, "y": 140, "width": 700, "height": 50}
FLOOR_GIFT_TITLE_KEYWORD = "acquireegogift"
# 战斗结算页（Defeat / Victory）：从主界面经 Drive → 入口 → Dungeon Progress 回到一场进行中的镜牢时，
# 可能直接落在结算页上（Run 490：确认 Dungeon Progress 后停在 Defeat 结算页，本子流程没有这个分支，
# 连续四轮 unknown 直接失败）。两个结算页都属于镜牢内，识别到就交回 task.mirror 分派。

# 镜牢内的商店页（Run 642 现场 642/254~642/256）：从主界面经 Drive → 入口 → Dungeon Progress
# 回到一场进行中的镜牢时可能直接落在商店页上，本子流程原来没有这个页面，连续四轮 unknown 撞分支上限。
# 标识按开发者要求用左下角三个页签 Enhance Gifts／Fuse Gifts／Sell Gifts：
# 三者中心分别为 (177,385)/(296,386)/(414,385)，命中两颗以上即算商店页；
# 识别到就交回 task.mirror，由它的商店分支处理购买／自维护／离开。
SHOP_TABS_REGION = {"x": 130, "y": 360, "width": 330, "height": 60}
# 英文 Enhance／Fuse／Sell Gifts，中文 强化饰品／合成饰品／售卖饰品（现场实测中心 y≈392）
# 左上角商店标题：英文 Shop、中文「商店」（现场实测中心 (256,124)）；页签被压暗到读不出时用它兑底
SHOP_TITLE_REGION = {"x": 150, "y": 92, "width": 280, "height": 58}

# 客户区固定 1280x720：中央弹窗区域与主题包页标题
POPUP_REGION = {"x": 420, "y": 175, "width": 440, "height": 365}
# 主题包选择页标题 SELECT FLOOR n THEME PACK；中文界面是「选择N层主题卡包」
# （Run 800 现场 OCR 文字中心 (640,118)；只认英文时本子流程连续四轮 unknown 撞分支上限）
PACK_HEADER_REGION = {"x": 470, "y": 92, "width": 340, "height": 56}
PACK_HEADER_SELECT_ZH = "选择"
PACK_HEADER_PACK_ZH = "主题卡包"
ENTRY_BUTTON_REGION = {"x": 870, "y": 450, "width": 390, "height": 95}
# Drive 页只认右上角那块 inferno／地狱标题文字。旧区域 (640,0)-(1280,360) 太宽，
# 镜牢商店货架上的饰品名「地狱蝶之梦」中心 (778,342) 也落在里面，商店页因此被报成 drive
# （Run 888 第 159~161 轮：task.mirror 连续四轮重调镜牢入口子流程后撞分支上限）。
# 收窄到 (1000,100)-(1220,200)：文字从调用方本帧整屏 OCR 结果里按中心点过滤，不额外截图。
DRIVE_HEADER_REGION = {"x": 1000, "y": 100, "width": 220, "height": 100}
MAIN_ASSETS = ("main_navigate/drive", "main_navigate/window", "main_navigate/window_selected")
# 主界面底部导航条：镜牢入口流程从主界面点 Drive 开始。旧素材 main_navigate/* 含英文标签，
# 中文界面不命中；这里用中英双语标签兜底（复用本轮整屏 OCR，不额外截图）
MAIN_NAV_REGION = {"x": 770, "y": 600, "width": 510, "height": 120}
MAIN_NAV_KEYWORDS = (
    "玻璃窗", "window",
    "罪人", "sinners",
    "驾驶席", "drive",
    "放映室", "theater",
    "提取", "extract",
    "自动贩卖机", "dispense",
)
MIN_MAIN_NAV_LABELS = 3
# 镜牢内的事件叙述页（REC 黑底画面 + 右下角 SKIP）：既没有入口页右上角信息栏，也没有寻路火车头模板，
# 只用右下角按钮区的 SKIP 文字兜底，说明已经进入镜牢，交回 task.mirror 由事件子流程推进（Run 341）
BUTTON_STRIP = {"x": 860, "y": 420, "width": 420, "height": 300}
SKIP_KEYWORD = "skip"
# 上一次探索结束时留在镜牢入口页上的 Exploration Reward 结算弹窗（Run 639 现场：每周记录重置结束后，
# 入口页中央盖着 Exploration Reward 弹窗，抱 Give Up Rewards / To List / Claim 三个按钮，背景的
# Enter 与入口模板都被遮住）。本子流程只负责进副本，但这个弹窗不处理就永远进不去，连续四轮 unknown 失败。
# 识别到就交 step.mirror_exploration_reward 按 reward_rules 推进一步（last_result=unknown 时为 give_up，
# 不消费刚重置的周常加成），弹窗关闭后继续正常的入口页流程。
REWARD_POPUP_REGION = {"x": 210, "y": 90, "width": 850, "height": 520}
REWARD_TITLE_KEYWORD = "explorationreward"
REWARD_GIVE_UP_LABEL = "giveuprewards"
REWARD_CLAIM_LABEL = "claim"
# 点 Give Up Rewards 后的二次确认弹窗（End expedition without claiming rewards）也在这个区域里
REWARD_END_KEYWORD = "endexpeditionwithoutclaimingrewards"
# 中文界面同一入口上的两类奖励文字（上面的英文关键词在中文界面读不到）：
# ①「进度过期」通知（Run 851 现场证据 851/75）：标题「通知」(639,126)，正文
#   「当前进度已过期。」(633,333)／「请领取您的奖励。」(632,359)，按钮「×取消」(515,495)「确认」(783,495)。
#   这条通知盖住入口页右侧的「租借」按钮，本轮第 4~7 轮连续 unknown，第四次撞分支上限失败。
# ② Exploration Reward 结算弹窗与放弃后的二次确认的中文文案：标题「探索结束奖励」／「探索奖励」，
#   按钮「放弃奖励」「领取」，二次确认正文「不领取奖励」「结束探索」
#   （与 step.mirror_exploration_reward、sub_workflow.mirror_reward_settlement 的中文常量一致）。
REWARD_NOTICE_ZH = ("当前进度已过期", "请领取您的奖励")
REWARD_TITLE_ZH = ("探索结束奖励", "探索奖励")
REWARD_GIVE_UP_ZH = "放弃奖励"
REWARD_CLAIM_ZH = "领取"
REWARD_END_ZH = ("不领取奖励", "结束探索")
# 奖励弹窗的三种子状态各自作为分支名计数：一条正常结算链（通知 → 结算弹窗 → 放弃确认）
# 不会被同一分支的上限误拦，同一子状态仍只允许连续三次
REWARD_NOTICE = "reward_notice"
REWARD_SETTLE = "reward_settle"
REWARD_END = "reward_end"
REWARD_PAGES = (REWARD_NOTICE, REWARD_SETTLE, REWARD_END, "reward")


from lalc import normalize_match_text


def _norm(text: str) -> str:
    """去掉空白和标点并转小写，避免 OCR 把标题断行或保留句点影响关键词匹配；保留中文与数字。"""
    return normalize_match_text(text)


def _theme_page(items: list[dict]) -> bool:
    """
    主题包选择页特征：标题区域读到 SELECT FLOOR 与 THEME PACK，
    或中文标题里的「选择」＋「主题卡包」（中英任一命中即算主题包选择页）。
    """
    compact = _region_texts(items, PACK_HEADER_REGION).replace(" ", "")
    if "selectfloor" in compact and "themepack" in compact:
        return True
    return PACK_HEADER_SELECT_ZH in compact and PACK_HEADER_PACK_ZH in compact


def _reward_page(items: list[dict]) -> str | None:
    """
    入口页上的奖励相关弹窗细分：reward_end（放弃奖励后的二次确认）、
    reward_notice（中文「当前进度已过期」通知）、reward_settle（Exploration Reward 结算弹窗）或 None。
    中英文文案都参与判定；通知先于结算判据，避免正文里的「请领取…」被当成领取按钮。
    """
    text = _region_texts(items, REWARD_POPUP_REGION).replace(" ", "")
    if REWARD_END_KEYWORD in text or any(word in text for word in REWARD_END_ZH):
        return REWARD_END
    if any(word in text for word in REWARD_NOTICE_ZH):
        return REWARD_NOTICE
    if REWARD_TITLE_KEYWORD in text or any(word in text for word in REWARD_TITLE_ZH):
        return REWARD_SETTLE
    give_up = REWARD_GIVE_UP_LABEL in text or REWARD_GIVE_UP_ZH in text
    claim = REWARD_CLAIM_LABEL in text or REWARD_CLAIM_ZH in text
    return REWARD_SETTLE if give_up and claim else None


def _reward_dialog(items: list[dict]) -> bool:
    """入口页上是否盖着奖励相关弹窗（结算弹窗／放弃二次确认／中文「当前进度已过期」通知）。"""
    return _reward_page(items) is not None


def _page(ctx: RunContext, items: list[dict], entrance: str | None) -> str:
    """
    判断当前页面：reward_settle／reward_end／reward_notice（入口页上的 Exploration Reward 结算弹窗、
    放弃奖励的二次确认与中文「当前进度已过期」通知）、drive、entry、team、path、star、
    floor_gift（楼层通关后的饰品选择页）、gift、themepack（主题包选择页）、shop（镜牢内的商店页）、
    defeat、victory（战斗结算页）、event（镜牢内的节点叙述页）、main（主界面）或 unknown。
    以模板为主；饰品选择页、主题包页、商店页用模板加区域文字确认；
    入口页被弹窗遮挡或变暗时，用右上角信息栏文字兜底。
    """
    if entrance == "reward":
        # 奖励弹窗再细分（通知／结算／放弃确认）：本层按子状态分别计数并调用对应 Step
        return _reward_page(items) or REWARD_SETTLE
    if entrance == "entry":
        return entrance
    if ctx.action("observe.match_asset", asset=TEAM_ASSET) or TEAM_BONUS_KEYWORD in _region_texts(
        items, TEAM_BONUS_REGION
    ):
        return "team"
    if ctx.action("observe.match_asset", asset=PATH_ASSET):
        return "path"
    if ctx.action("observe.match_asset", asset=STAR_ASSET):
        return "star"
    # 楼层通关后的 Acquire E.G.O Gift 页面同样在镜牢内，且背景被压暗后其它模板都不命中（Run 660）
    if ctx.action("observe.match_asset", asset=FLOOR_GIFT_ASSET):
        return "floor_gift"
    if FLOOR_GIFT_TITLE_KEYWORD in _norm(_region_texts(items, FLOOR_GIFT_TITLE_REGION)):
        return "floor_gift"
    if ctx.action("observe.match_asset", asset=GIFT_ASSET):
        return "gift"
    # 结算页同样属于镜牢内：这里是刚回到一场进行中的镜牢时最先可能看到的页面
    if ctx.condition("step.mirror_defeat_confirm"):
        return "defeat"
    if ctx.condition("step.mirror_victory_confirm"):
        return "victory"
    if ctx.condition(
        "sub_workflow.mirror_shop",
        title=_region_texts(items, SHOP_TITLE_REGION),
        tabs=_region_texts(items, SHOP_TABS_REGION),
    ):
        return "shop"
    if _theme_page(items):
        return "themepack"
    # Drive 页判据只是右上区域的 inferno／地狱文字兜底，商店货架上的饰品名「地狱蝶之梦」也落在那块区域
    # （Run 888：镜牢商店页被判成 drive，连续四轮对着商店背景点入口坐标，第四次撞分支上限）。
    # 镜牢内页面的模板与区域文字先判定，都不成立时才按这块弱文字兜底，避免它压过真实页面。
    if entrance == "drive":
        return "drive"
    if entrance == "main":
        return "main"
    # 进入镜牢后的节点叙述页：只认右下角 SKIP，命中即算已在镜牢内，不再累计无效轮
    if SKIP_KEYWORD in _region_texts(items, BUTTON_STRIP):
        return "event"
    return "unknown"


def _screen_items(ctx: RunContext) -> list[dict]:
    """对当前帧整屏 OCR 一次，返回全部条目；本轮区域文字判断都从这份结果里过滤。"""
    return list((ctx.action("observe.ocr") or {}).get("items") or [])


def _in_region(item: dict, region: dict[str, int]) -> bool:
    """该 OCR 条目的中心是否落在给定区域。"""
    center = item.get("centerxy") or (0, 0)
    x, y = int(center[0]), int(center[1])
    return (
        int(region["x"]) <= x <= int(region["x"]) + int(region["width"])
        and int(region["y"]) <= y <= int(region["y"]) + int(region["height"])
    )


def _region_texts(items: list[dict], region: dict[str, int]) -> str:
    """从整屏 OCR 结果里挑出中心落在该区域的条目，返回合并后的小写文本；不刷新截图。"""
    texts = [str(item.get("text", "")) for item in items if _in_region(item, region)]
    return " ".join(text for text in texts if text).lower()


def _main_nav_labels(items: list[dict]) -> list[str]:
    """主界面底部导航命中标签：从整屏 OCR 结果里筛出导航条区域，再按中英双语词表统计。"""
    text = _region_texts(items, MAIN_NAV_REGION)
    return [label for label in MAIN_NAV_KEYWORDS if label in text]


def condition(
    ctx: RunContext, *, ocr_texts: list[str], ocr_centers: list[list[int]],
) -> str | None:
    """用调用方本帧 OCR 区分弹窗、入口、驾驶席和主页。"""
    items = [
        {"text": text, "centerxy": point}
        for text, point in zip(ocr_texts, ocr_centers, strict=True) if len(point) == 2
    ]
    popup = ctx.condition(
        "step.mirror_confirm_entry",
        popup_texts=[item["text"] for item in items if _in_region(item, POPUP_REGION)],
    )
    if popup:
        return popup
    if _reward_dialog(items):
        return "reward"
    if ctx.condition("step.mirror_open_entry", text=_region_texts(items, ENTRY_BUTTON_REGION)):
        return "entry"
    # Drive 页只按 DRIVE_HEADER_REGION 这块右上角标题区里的 inferno／地狱文字判定；
    # 文字从调用方本帧整屏 OCR 结果里过滤，不额外截图，也不再叠加其他页面条件。
    if ctx.condition(
        "step.mirror_enter_from_drive", text=_region_texts(items, DRIVE_HEADER_REGION)
    ):
        return "drive"
    if len(_main_nav_labels(items)) >= MIN_MAIN_NAV_LABELS or any(
        ctx.action("observe.match_asset", asset=asset) for asset in MAIN_ASSETS
    ):
        return "main"
    return None


# 点击 Drive 导航后，客户端切到 Drive 页可能比下一轮观察更慢（Run 625：仍停在 Window 主界面约 6 秒，
# 三次点击后第 4 次命中分支直接判失败，故障后现场已经是 Drive 页），因此点击后在分支内做一次有界等待：
# 只有看到 Drive 页／入口页特征才提前结束，等待预算用完就交回循环顶部重新观察，不叠加上一次点击。
DRIVE_WAIT_ROUNDS = 5
DRIVE_WAIT_SECONDS = 1.0


def _wait_drive_page(ctx: RunContext) -> bool:
    """点击后有界观察：切离主页或认出下一页就回到上层分流。"""
    for _ in range(DRIVE_WAIT_ROUNDS):
        ctx.action("observe.capture_screen")
        items = _screen_items(ctx)
        if ctx.condition("sub_workflow.mirror_enter", **ocr_condition_args({"items": items})) != "main":
            return True
        ctx.action("observe.wait", seconds=DRIVE_WAIT_SECONDS)
    return False


@sub_workflow
def execute(ctx: RunContext) -> dict[str, str | bool]:
    """优先等待正常过渡，再有界分派；同一分支连续第四次命中或总预算耗尽时失败。"""
    previous_branch = ""
    consecutive_hits = 0
    # 「当前进度已过期」通知先点过一次取消：取消后同一通知仍在，说明必须先领取才能进入，
    # 下一轮改为确认领取（只在本层这一次调用内升级，不写 RunState）
    notice_cancelled = False

    def hit(branch: str) -> None:
        """同一分支前三次可执行，第四次在输入前报错。"""
        nonlocal previous_branch, consecutive_hits
        consecutive_hits = consecutive_hits + 1 if branch == previous_branch else 1
        previous_branch = branch
        if consecutive_hits > 3:
            raise ExecutionFailure("workflow_branch_limit", f"连续第四次命中分支：{branch}")

    for round_index in range(1, 20 + 1):
        meta = ctx.action("observe.capture_screen")
        # 每轮只做一次整屏 OCR：中央弹窗、入口信息栏、右下角按钮区的文字都从这份结果里过滤
        items = _screen_items(ctx)
        ocr = ocr_condition_args({"items": items})
        # 正常加载／联网过渡必须先于页面分支处理：Run 637 里确认 Enter 后客户端进入 CONNECTING，
        # 但入口页模板与右上角信息栏仍在，页面分支每轮都命中 entry 并往中央点了四次，
        # 第 4 次在输入前触发分支上限失败；通用等待因此不能只在最后兜底。
        if ctx.condition(
            "step.wait_normal_transition",
            width=meta["width"],
            height=meta["height"],
            **ocr,
        ):
            # 复用本轮整屏 OCR（文字＋中心点），只清零同一分支的连续计数，不重置总预算
            previous_branch = ""
            consecutive_hits = 0
            ctx.log(f"第{round_index}轮：仍处于正常加载／联网过渡，先等待再看页面")
            ctx.call("step.wait_normal_transition")
            continue
        entrance = ctx.condition("sub_workflow.mirror_enter", **ocr)
        if entrance in ("progress", "confirm"):
            hit(entrance)
            ctx.log(f"第{round_index}轮：中央已有 {entrance} 弹窗，只执行一次确认点击")
            ctx.call("step.mirror_confirm_entry", expected_popup=entrance)
            continue
        page = _page(ctx, items, entrance)
        if page in REWARD_PAGES:
            # 入口页上的奖励弹窗：每个子状态单独计数，通知 → 结算弹窗 → 放弃确认是一条正常推进链
            hit(page)
            if page == REWARD_NOTICE:
                # 「当前进度已过期」通知只有取消／确认两颗按钮，没有放弃奖励可选：
                # 先按 reward_rules 对未知结果的「不领取」语义点一次取消，不消费周常加成；
                # 取消后通知仍在时才改为确认领取，避免卡在入口
                claim = notice_cancelled
                ctx.log(
                    f"第{round_index}轮：入口页上有「当前进度已过期」通知，"
                    + ("取消过一次仍在，改为确认领取" if claim else "点一次取消，不领取奖励")
                )
                ctx.call("step.mirror_expired_reward_notice", claim=claim)
                if not claim:
                    notice_cancelled = True
                continue
            ctx.log(f"第{round_index}轮：入口页上有奖励结算弹窗（{page}），按 reward_rules 推进一步")
            ctx.call("step.mirror_exploration_reward")
            continue
        if page == "drive":
            hit("step.mirror_enter_from_drive")
            ctx.log(f"第{round_index}轮：在 Drive 页，只点一次镜牢入口")
            ctx.call("step.mirror_enter_from_drive")
            continue
        if page == "entry":
            hit("step.mirror_open_entry")
            ctx.log(f"第{round_index}轮：在入口页，只点一次入口按钮")
            ctx.call("step.mirror_open_entry")
            continue
        if page in (
            "team",
            "star",
            "floor_gift",
            "gift",
            "left",
            "themepack",
            "path",
            "event",
            "defeat",
            "victory",
            "shop",
        ):
            return {"completed": True, "reason": "已在镜牢内", "page": page}
        if page == "main":
            hit("step.open_drive_page")
            ctx.log(f"第{round_index}轮：在主界面，点一次 Drive 导航")
            ctx.call("step.open_drive_page")
            if _wait_drive_page(ctx):
                ctx.log(f"第{round_index}轮：点击后已看到 Drive 页特征，回到循环顶部重新分派")
            else:
                ctx.log(
                    f"第{round_index}轮：点击后有界等待未出现 Drive 页特征，回到循环顶部重新观察",
                    level="warning",
                )
            continue
        hit("unknown")
        # 附上本轮截图：下次再有未识别页面时能直接看到现场，不用只靠重跑复现
        ctx.log(f"第{round_index}轮：未识别到可推进的镜牢页面，等待后重新观察", screenshot=True)
        ctx.action("observe.wait", seconds=1.0)
    raise ExecutionFailure("workflow_rounds_exhausted", "总推进预算耗尽，未完成当前流程")
